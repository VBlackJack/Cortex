# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Compare the index with its sources and say whether it is up to date, and if not why.

Nothing is opened for writing and neither the vector database nor a model is loaded:
the answer comes from the lexical index, the record of the last sync and one walk of
the folder, so that it takes about a second. The vector database file is only asked
with one SQL query whether it still holds a passage.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from _version import __version__
from daemon_client import configuration_fingerprint as service_fingerprint
from data_home import refuse_absent_root
from index_contract import (
    CHUNKING_CONTRACT_VERSION,
    COLLECTION_NAME,
    ROOT_SECTION,
    build_embedding_fingerprint,
    classify_index_domain,
    is_attested_fastembed_migration,
)
from index_metadata import find_collection_id, open_read_only, read_only_uri
from index_record import (
    EMBEDDING_KEYS,
    INDEXED_OUTCOME,
    LEXICAL_FILE_NAME,
    SEEN_TABLE,
    SOURCE_SUFFIXES,
    UNREADABLE_OUTCOME,
    IndexRecord,
    SeenFile,
    configuration_fingerprint,
    is_recorded_folder,
    is_under,
    is_usable,
    parse_time,
    read_record,
    read_seen_files,
    utf8_text,
)
from section_roots import locate_section
from source_walk import walk_source_files
from user_config import (
    CortexConfigError,
    CortexUserConfig,
    load_user_config,
    local_data_home,
    user_config_path,
)

_LOG = logging.getLogger("cortex.index_status")

STATUS_CONTRACT_VERSION = 1
STATUS_WALK_BUDGET_SECONDS = 10.0
# Time left to a walk that reached its budget to stop by itself and hand over.
_WALK_STOP_GRACE_SECONDS = 1.0
SAMPLE_LIMIT = 5
# The folder holds no file any more: a sync keeps what was indexed from it.
FOLDER_EMPTY_NOTICE = "folder_empty"
INDEX_UNREAD_NOTICE = "index_unread"
UNRECORDED_FILES_NOTICE = "files_without_record"
# Collected pages that could not be checked: their settings, or what was collected.
COLLECTED_SETTINGS_NOTICE = "confluence_settings_unreadable"
COLLECTED_PAGES_NOTICE = "confluence_pages_unreadable"
COLLECTED_NOTICES = frozenset({COLLECTED_SETTINGS_NOTICE, COLLECTED_PAGES_NOTICE})
IS_WINDOWS = os.name == "nt"
_KB_PATH_VARIABLE = "CORTEX_KB_PATH"
# Where Windows keeps the private copies of the profile of packaged applications.
_PACKAGES_DIRECTORY = "Packages"
_PACKAGED_CONFIG_PATTERN = "*/LocalCache/Roaming/Cortex/config.toml"
_CHROMA_SQLITE_NAME = "chroma.sqlite3"
_SQLITE_TIMEOUT_SECONDS = 2.0
_VECTOR_PDF_SUFFIX = ".pdf"
# Where collected pages can be configured. The names repeat those of ``ingestion``,
# which costs more to import than the whole report takes.
_INGESTION_VARIABLE_PREFIX = "CORTEX_INGESTION_"
_INGESTION_CONFIG_NAME = "ingestion.toml"
_INGESTION_DIRECTORY_NAME = "ingestion"


class _CollectedUnreadable(Exception):
    """Collected pages are in use and cannot be checked."""

    def __init__(self, code: str, path: Path) -> None:
        super().__init__(code)
        self.code = code
        self.path = str(path)


@dataclass(frozen=True)
class _Index:
    """What the lexical index says, read without changing it."""

    present: bool = False
    # The location refused or cannot be reached: nothing is known of the content.
    unread: bool = False
    passages: int | None = None
    documents: int | None = None
    # Paths of the indexed notes and files; None when the index cannot list them.
    vault_paths: frozenset[str] | None = None
    record: IndexRecord = field(default_factory=IndexRecord)
    chunking_version: str | None = None
    # One row for each file the last syncs saw.
    seen: Mapping[str, SeenFile] = field(default_factory=dict)


@dataclass
class _Walk:
    """What one walk of the sources found, filled as it goes."""

    root_exists: bool = False
    # Logical path of each source file -> its size and modification time (ns).
    files: dict[str, tuple[int, int]] = field(default_factory=dict)
    unreadable: list[str] = field(default_factory=list)
    # Hidden system folders that refused the listing.
    silent: list[str] = field(default_factory=list)
    missing_sections: list[str] = field(default_factory=list)
    complete: bool = False


@dataclass(frozen=True)
class _Changes:
    added: list[str]
    modified: list[str]
    removed: list[str]
    # Indexed content that could not be compared with its source.
    unverified: bool
    # The whole folder holds no file any more, which a sync does not take as a deletion.
    folder_emptied: bool = False
    # A file of the index that no update recorded, in a section without a record.
    unrecorded: bool = False

    @property
    def total(self) -> int:
        return len(self.added) + len(self.modified) + len(self.removed)


def _timestamp(value: object) -> str | None:
    parsed = parse_time(value)
    if parsed is None:
        return None
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# -- Index ---------------------------------------------------------------------


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master")}


def _indexed_documents(connection: sqlite3.Connection) -> tuple[int, frozenset[str]]:
    """Return the number of indexed documents and the paths that come from the folder."""
    from config import INGESTION_DOCUMENT_SECTION, INGESTION_DOCUMENT_SOURCE_KIND

    rows = connection.execute(
        "SELECT path, source_kind, MIN(chunk_rowid) FROM chunk_paths GROUP BY path, source_kind"
    ).fetchall()
    vault: set[str] = set()
    for path, kind, rowid in rows:
        if kind == INGESTION_DOCUMENT_SOURCE_KIND and not path.lower().endswith(
            _VECTOR_PDF_SUFFIX
        ):
            # Collected pages live beside the folder: only their section tells them apart.
            stored = connection.execute(
                "SELECT section FROM chunks WHERE rowid = ?", (rowid,)
            ).fetchone()
            metadata = {"source_kind": kind, "section": stored[0] if stored else None}
            domain = classify_index_domain(metadata, ingestion_section=INGESTION_DOCUMENT_SECTION)
            if domain != "vault":
                continue
        vault.add(path)
    return len(rows), frozenset(vault)


def _sample_chunking_version(connection: sqlite3.Connection) -> str | None:
    row = connection.execute("SELECT id FROM chunks LIMIT 1").fetchone()
    parts = str(row[0]).rsplit("::", 3) if row else []
    return parts[2] if len(parts) == 4 else None


def _vectors_are_gone(chroma_path: Path) -> bool:
    """True when the vector database holds no passage of the collection.

    A database that cannot be read now (an update is writing, it is damaged) is
    not taken for an empty one: the word index then keeps its answer. A location
    that refuses raises OSError.
    """
    sqlite_path = chroma_path / _CHROMA_SQLITE_NAME
    try:
        if not sqlite_path.is_file():
            return True
        with closing(open_read_only(sqlite_path)) as link:
            if "collections" not in _tables(link):
                return True
            collection_id = find_collection_id(link, COLLECTION_NAME)
            if collection_id is None:
                return True
            passage = link.execute(
                "SELECT 1 FROM embeddings e JOIN segments s ON s.id = e.segment_id "
                "WHERE s.collection = ? AND s.scope = 'METADATA' LIMIT 1",
                (collection_id,),
            ).fetchone()
            return passage is None
    except sqlite3.Error as exc:
        _LOG.warning("vector_index_unreadable reason=%s", exc)
        return False


def _read_index(chroma_path: Path) -> _Index:
    lexical_path = chroma_path.parent / LEXICAL_FILE_NAME
    try:
        # A refused location raises here: the index is then there, and unread.
        if not lexical_path.is_file():
            refuse_absent_root(chroma_path)
            # A vector database without a passage is what an interrupted first run leaves.
            return _Index(present=not _vectors_are_gone(chroma_path))
        uri = read_only_uri(lexical_path)
        with closing(sqlite3.connect(uri, uri=True, timeout=_SQLITE_TIMEOUT_SECONDS)) as link:
            tables = _tables(link)
            passages = int(link.execute("SELECT COUNT(*) FROM chunks_docsize").fetchone()[0])
            # The word index of a deleted or emptied vector index answers nothing.
            if passages and _vectors_are_gone(chroma_path):
                return _Index()
            documents: int | None = None
            vault: frozenset[str] | None = None
            # An older index has no path table, and listing its paths takes too long.
            if "chunk_paths" in tables:
                documents, vault = _indexed_documents(link)
            return _Index(
                present=True,
                passages=passages,
                documents=documents,
                vault_paths=vault,
                record=read_record(link),
                chunking_version=_sample_chunking_version(link),
                seen=read_seen_files(link) if SEEN_TABLE in tables else {},
            )
    except OSError as exc:
        _LOG.warning("index_unreadable reason=%s", exc)
        return _Index(present=True, unread=True)
    except (sqlite3.Error, ValueError) as exc:
        _LOG.warning("index_unreadable reason=%s", exc)
        return _Index(present=True)


# -- Sources -------------------------------------------------------------------


def _section_names(config: CortexUserConfig) -> list[str]:
    return [ROOT_SECTION] if config.index_whole_folder else sorted(config.included_sections)


def _walk_section(
    config: CortexUserConfig, name: str, walk: _Walk, expired: Callable[[], bool]
) -> None:
    """Add one section's files to ``walk``, with the exclusion rules of the sync."""
    from chunker_utils import is_excluded_path

    location = locate_section(Path(str(config.kb_path)), name, config.section_roots)
    if not os.path.isdir(location.directory):
        walk.missing_sections.append(name)
        return

    def excluded(logical: str) -> bool:
        return is_excluded_path(
            Path(logical),
            excluded_dirs=config.excluded_dirs,
            exclude_files=config.exclude_files,
        )

    def pruned(folder: Path) -> bool:
        return expired() or excluded(f"{location.logical_path(folder)}/_probe")

    found = walk_source_files(location.directory, SOURCE_SUFFIXES, prune=pruned)
    walk.unreadable.extend(
        PurePosixPath(location.logical_path(folder)).as_posix() for folder in found.unreadable
    )
    walk.silent.extend(
        PurePosixPath(location.logical_path(folder)).as_posix() for folder in found.silent
    )
    # Computed once a folder: doing it for every file costs as much as the walk.
    folders: dict[Path, str] = {}
    for path in found.files:
        if expired():
            return
        folder = folders.get(path.parent)
        if folder is None:
            folder = folders[path.parent] = location.logical_path(path.parent)
        logical = PurePosixPath(folder, path.name).as_posix()
        if excluded(logical):
            continue
        listed = found.stats.get(path)
        if listed is None:
            walk.unreadable.append(logical)
            continue
        walk.files[logical] = listed


def _walk_sources(config: CortexUserConfig, budget: float) -> _Walk:
    """Walk the sources in a daemon thread, so that a dead folder cannot block."""
    walk = _Walk()
    deadline = time.monotonic() + budget
    # Set once the budget is spent: the walk then stops descending.
    stopped = threading.Event()

    def expired() -> bool:
        if time.monotonic() >= deadline:
            stopped.set()
        return stopped.is_set()

    def run() -> None:
        walk.root_exists = os.path.isdir(str(config.kb_path))
        if not walk.root_exists:
            return
        for name in _section_names(config):
            if expired():
                return
            _walk_section(config, name, walk, expired)
        walk.complete = not stopped.is_set()

    thread = threading.Thread(target=run, name="cortex-status-walk", daemon=True)
    thread.start()
    thread.join(budget + _WALK_STOP_GRACE_SECONDS)
    # The thread may still be running: copy what it has found so far.
    return _Walk(
        root_exists=walk.root_exists,
        files=dict(walk.files),
        unreadable=sorted(walk.unreadable),
        silent=sorted(walk.silent),
        missing_sections=list(walk.missing_sections),
        complete=walk.complete and not thread.is_alive(),
    )


# -- Comparison ----------------------------------------------------------------


def _section_of(path: str, config: CortexUserConfig) -> str | None:
    """Return the configured section that owns a logical path, None when none does."""
    if config.index_whole_folder:
        return ROOT_SECTION
    head, separator, _ = path.partition("/")
    return head if separator and head in config.included_sections else None


def _is_to_update(
    listed: tuple[int, int], row: SeenFile, in_index: bool, check_chunking: bool
) -> bool:
    """True when a file is not, or no longer, what its row says was processed."""
    return (
        listed != (row.size, row.mtime_ns)
        or (check_chunking and row.chunking != CHUNKING_CONTRACT_VERSION)
        # Its passages were lost since: the vector index was deleted, for one.
        or (row.outcome == INDEXED_OUTCOME and not in_index)
    )


def _compare_files(
    config: CortexUserConfig, index: _Index, walk: _Walk, indexed: set[str]
) -> tuple[list[str], list[str], bool]:
    """Return the added and modified files, and whether one could not be compared."""
    last = index.record.last_update
    # A record of another chunking already asks to index everything again.
    check_chunking = last is not None and last.get("chunking_version") == CHUNKING_CONTRACT_VERSION
    added: list[str] = []
    modified: list[str] = []
    unverified = False
    for path, listed in walk.files.items():
        row = index.seen.get(path)
        in_index = path in indexed
        if row is not None:
            if _is_to_update(listed, row, in_index, check_chunking):
                known = in_index or row.outcome == INDEXED_OUTCOME
                (modified if known else added).append(path)
        elif not in_index:
            added.append(path)
        elif _section_of(path, config) in index.record.sections:
            modified.append(path)
        else:
            unverified = True
    return added, modified, unverified


def _compare(config: CortexUserConfig, index: _Index, walk: _Walk) -> _Changes | None:
    if index.vault_paths is None and index.present:
        return None
    indexed = {
        path for path in index.vault_paths or () if _section_of(path, config) is not None
    }
    added, modified, unverified = _compare_files(config, index, walk, indexed)
    absent = [path for path in indexed if path not in walk.files]
    # The rule of the sync: a drive that is not mounted often shows as an empty
    # folder, so a whole folder that vanishes at once keeps what was indexed.
    emptied = bool(
        config.index_whole_folder
        and walk.complete
        and not walk.files
        and not walk.unreadable
        and indexed
        and is_recorded_folder(index.record, str(config.kb_path))
    )
    # A path that could not be looked at is not known to be gone.
    unseen = [*walk.unreadable, *walk.silent]
    hidden = {
        path
        for path in absent
        if emptied
        or is_under(path, unseen)
        or _section_of(path, config) in walk.missing_sections
    }
    removed = [path for path in absent if path not in hidden] if walk.complete else []
    uncovered = index.record.last_update is not None and any(
        _section_of(path, config) not in index.record.sections for path in indexed
    )
    return _Changes(
        added=sorted(added),
        modified=sorted(modified),
        removed=sorted(removed),
        unverified=unverified or bool(hidden) or uncovered,
        folder_emptied=emptied,
        # Seen, indexed, and in a section no update recorded: one update settles it.
        unrecorded=unverified,
    )


def _unreadable(index: _Index, walk: _Walk) -> list[str]:
    """Return the locations and files that could not be read.

    A file that is still indexed is listed too: the search gives its previous text.
    """
    indexed = index.vault_paths or frozenset()
    files = [
        path
        for path, listed in walk.files.items()
        if (row := index.seen.get(path)) is not None
        and row.outcome == UNREADABLE_OUTCOME
        and listed == (row.size, row.mtime_ns)
    ]
    # A silent folder is only worth naming when documents came from it.
    silent = [
        folder for folder in walk.silent if any(is_under(path, [folder]) for path in indexed)
    ]
    return sorted({*walk.unreadable, *silent, *files})


def _runtime_embedding() -> dict[str, str] | None:
    import importlib.metadata

    try:
        return build_embedding_fingerprint(importlib.metadata.version("fastembed"))
    except importlib.metadata.PackageNotFoundError:
        return None


def _rebuild_reasons(index: _Index) -> list[str]:
    """Return why the index cannot be updated in place."""
    if not index.present:
        return []
    last = index.record.last_update
    if last is None:
        older = index.chunking_version not in {None, CHUNKING_CONTRACT_VERSION}
        return ["chunking"] if older else []
    reasons = []
    if last.get("chunking_version") != CHUNKING_CONTRACT_VERSION:
        reasons.append("chunking")
    stored = last.get("embedding")
    runtime = _runtime_embedding()
    if isinstance(stored, dict) and stored and runtime is not None:
        different = [key for key in EMBEDDING_KEYS if stored.get(key) != runtime[key]]
        attested = different == ["fastembed_version"] and is_attested_fastembed_migration(
            stored.get("fastembed_version"), runtime["fastembed_version"]
        )
        if different and not attested:
            reasons.append("embedding")
    return reasons


def _published_generation(environ: Mapping[str, str]) -> str | None:
    """Return the generation the sync would index, None without collected pages.

    Raises _CollectedUnreadable when there are some and they cannot be checked.
    """
    data_folder = local_data_home(environ) / _INGESTION_DIRECTORY_NAME
    try:
        configured = (
            any(name.startswith(_INGESTION_VARIABLE_PREFIX) for name in environ)
            or user_config_path(environ).with_name(_INGESTION_CONFIG_NAME).exists()
            or data_folder.exists()
        )
    except OSError as exc:
        _LOG.warning("ingestion_state_unreadable reason=%s", exc)
        raise _CollectedUnreadable(COLLECTED_PAGES_NOTICE, data_folder) from exc
    if not configured:
        return None
    from config import INGESTION_DOCUMENT_SOURCE_KIND
    from ingestion.config import (
        IngestionConfigError,
        ingestion_config_path,
        load_ingestion_settings,
    )
    from ingestion.storage import IngestionStorage, IngestionStorageError

    try:
        settings = load_ingestion_settings(environ=environ)
    except (IngestionConfigError, OSError) as exc:
        _LOG.warning("ingestion_settings_unreadable reason=%s", exc)
        raise _CollectedUnreadable(
            COLLECTED_SETTINGS_NOTICE, ingestion_config_path(environ)
        ) from exc
    try:
        storage = IngestionStorage(
            settings.data_root,
            INGESTION_DOCUMENT_SOURCE_KIND,
            settings.retention_generations,
        )
        return storage.current_generation_id()
    except (IngestionStorageError, OSError) as exc:
        _LOG.warning("ingestion_state_unreadable reason=%s", exc)
        raise _CollectedUnreadable(COLLECTED_PAGES_NOTICE, settings.data_root) from exc


# -- Notices -------------------------------------------------------------------


def _notice(code: str, detail: str) -> dict[str, str]:
    return {"code": code, "detail": detail}


def _same_folder(first: str, second: str) -> bool:
    return os.path.normcase(os.path.normpath(first)) == os.path.normcase(os.path.normpath(second))


def _read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _real_path(path: Path) -> str:
    """Resolve ``path``, or keep it as written where its location refuses."""
    try:
        return os.path.realpath(path)
    except OSError:
        return os.path.abspath(path)


def _private_config_copy(config_file: Path, environ: Mapping[str, str]) -> str | None:
    """Return the private copy a packaged application made of the configuration."""
    if not IS_WINDOWS:
        return None
    marker = f"{os.sep}{_PACKAGES_DIRECTORY}{os.sep}".lower()
    real = _real_path(config_file)
    if os.path.isfile(config_file) and marker in real.lower():
        return real
    local = environ.get("LOCALAPPDATA")
    if not local:
        return None
    content = _read_bytes(config_file)
    for copy in sorted((Path(local) / _PACKAGES_DIRECTORY).glob(_PACKAGED_CONFIG_PATTERN)):
        if not _same_folder(_real_path(copy), real) and _read_bytes(copy) != content:
            return str(copy)
    return None


def _file_folder(environ: Mapping[str, str], config_file: Path) -> str | None:
    """Return the folder written in the configuration file, ignoring the environment."""
    values = {key: value for key, value in environ.items() if key != _KB_PATH_VARIABLE}
    try:
        return load_user_config(path=config_file, environ=values).kb_path
    except (CortexConfigError, OSError, UnicodeDecodeError):
        return None


# -- Report --------------------------------------------------------------------


def _empty_report(now: datetime) -> dict[str, Any]:
    return {
        "contract_version": STATUS_CONTRACT_VERSION,
        "operation": "status",
        "state": "configuration_invalid",
        "checked_at": _timestamp(now.isoformat()),
        "cortex_version": __version__,
        "knowledge_base": {
            "path": None,
            "exists": False,
            "origin": "none",
            "mode": "whole_folder",
            "sections": [],
        },
        "index": {"present": False, "documents": None, "passages": None},
        "last_update": None,
        "last_usable_update_at": None,
        "update_in_progress": False,
        "changes": None,
        "unreadable": {"count": 0, "samples": []},
        "sections_missing": [],
        "configuration_changed": False,
        "rebuild": {"required": False, "reasons": [], "documents": 0},
        "confluence": None,
        "service_configuration": None,
        "notices": [],
    }


def _describe_folder(
    report: dict[str, Any],
    config: CortexUserConfig,
    environ: Mapping[str, str],
    config_file: Path,
) -> None:
    file_folder = _file_folder(environ, config_file)
    from_environment = bool(environ.get(_KB_PATH_VARIABLE, "").strip().strip('"'))
    origin = "environment" if from_environment else "config" if config.kb_path else "none"
    report["knowledge_base"] = {
        "path": config.kb_path,
        "exists": False,
        "origin": origin,
        "mode": "whole_folder" if config.index_whole_folder else "sections",
        "sections": [] if config.index_whole_folder else sorted(config.included_sections),
    }
    if (
        from_environment
        and file_folder
        and config.kb_path
        and not _same_folder(file_folder, config.kb_path)
    ):
        report["notices"].append(_notice("environment_override", file_folder))


def _describe_record(
    report: dict[str, Any], config: CortexUserConfig, record: IndexRecord
) -> None:
    last = record.last_update
    if last is not None:
        report["last_update"] = {
            "started_at": _timestamp(last.get("started_at")),
            "completed_at": _timestamp(last.get("completed_at")),
            "result": last.get("result"),
            "section": last.get("section"),
            "recommendation": last.get("recommendation"),
        }
        report["configuration_changed"] = bool(config.kb_path) and last.get(
            "configuration"
        ) != configuration_fingerprint(
            kb_path=str(config.kb_path),
            index_whole_folder=config.index_whole_folder,
            included_sections=config.included_sections,
            section_roots=config.section_roots,
            excluded_dirs=config.excluded_dirs,
            exclude_files=config.exclude_files,
            max_markdown_file_size_bytes=config.max_markdown_file_size_bytes,
            max_pdf_size_bytes=config.max_pdf_size_bytes,
        )
    usable = [time_ for time_ in map(parse_time, record.sections.values()) if time_]
    if usable:
        report["last_usable_update_at"] = _timestamp(max(usable).isoformat())


def _interrupted_at(record: IndexRecord) -> str | None:
    """Return the start of a sync that never recorded its end."""
    attempt = parse_time(record.attempt_started_at)
    if attempt is None:
        return None
    last = record.last_update or {}
    finished = parse_time(last.get("started_at"))
    if finished is not None and attempt <= finished:
        return None
    return _timestamp(record.attempt_started_at)


def _collected_unreadable(report: Mapping[str, Any]) -> bool:
    return any(item["code"] in COLLECTED_NOTICES for item in report["notices"])


def _describe_collected(
    report: dict[str, Any], record: IndexRecord, environ: Mapping[str, str]
) -> None:
    """Say whether collected pages wait to be indexed, or that it cannot be told."""
    try:
        published = _published_generation(environ)
    except _CollectedUnreadable as exc:
        report["notices"].append(_notice(exc.code, exc.path))
        return
    if published is None:
        return
    last = record.last_update
    indexed = last.get("ingestion_generation") if last else None
    report["confluence"] = {
        "published": published,
        "indexed": indexed,
        "pending": last is not None and published != indexed,
    }


def _state(
    report: dict[str, Any], index: _Index, walk: _Walk, changes: _Changes | None
) -> str:
    """Return the state of a configured and reachable folder; the first match wins."""
    record = index.record
    never_updated = record.last_update is None and record.attempt_started_at is None
    if not index.present or (index.passages == 0 and never_updated):
        return "never"
    if report["rebuild"]["required"]:
        return "rebuild_required"
    last = record.last_update
    confluence = report["confluence"]
    interrupted = any(item["code"] == "update_interrupted" for item in report["notices"])
    if (
        (changes is not None and changes.total)
        or (confluence is not None and confluence["pending"])
        or report["configuration_changed"]
        or interrupted
        or (last is not None and not is_usable(last.get("result"), last.get("recommendation")))
    ):
        return "outdated"
    if (
        last is None
        or changes is None
        or changes.unverified
        or not walk.complete
        or _collected_unreadable(report)
    ):
        return "unknown"
    return "current"


def _describe_sources(
    report: dict[str, Any],
    config: CortexUserConfig,
    index: _Index,
    environ: Mapping[str, str],
    walk_budget: float,
    unreadable_paths: list[str] | None,
) -> None:
    """Walk the folder and fill everything that depends on what is in it."""
    walk = _walk_sources(config, walk_budget)
    report["knowledge_base"]["exists"] = walk.root_exists
    if not walk.root_exists:
        report["state"] = "folder_missing"
        return
    changes = _compare(config, index, walk) if index.present else None
    if changes is not None:
        if changes.unrecorded:
            report["notices"].append(_notice(UNRECORDED_FILES_NOTICE, str(config.kb_path)))
        if changes.folder_emptied:
            report["notices"].append(_notice(FOLDER_EMPTY_NOTICE, str(config.kb_path)))
        samples = [*changes.added, *changes.modified, *changes.removed]
        report["changes"] = {
            "complete": walk.complete,
            "added": len(changes.added),
            "modified": len(changes.modified),
            "removed": len(changes.removed),
            "samples": [utf8_text(path) for path in samples[:SAMPLE_LIMIT]],
        }
    unreadable = _unreadable(index, walk)
    if unreadable_paths is not None:
        unreadable_paths.extend(unreadable)
    report["unreadable"] = {
        "count": len(unreadable),
        "samples": [utf8_text(path) for path in unreadable[:SAMPLE_LIMIT]],
    }
    report["sections_missing"] = walk.missing_sections
    reasons = _rebuild_reasons(index)
    if reasons:
        report["rebuild"] = {"required": True, "reasons": reasons, "documents": len(walk.files)}
    _describe_collected(report, index.record, environ)
    report["state"] = _state(report, index, walk, changes)


def build_status(
    environ: Mapping[str, str],
    *,
    config_path: Path | None = None,
    walk_budget: float = STATUS_WALK_BUDGET_SECONDS,
    lock_probe: Callable[[Path], tuple[str, int | None, str | None]] | None = None,
    unreadable_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Return the status report of the index for ``environ``. Writes nothing.

    ``unreadable_paths`` receives every location that could not be read, of which
    the report only holds a few.
    """
    report = _empty_report(datetime.now(UTC))
    config_file = user_config_path(environ) if config_path is None else config_path
    copy = _private_config_copy(config_file, environ)
    if copy is not None:
        report["notices"].append(_notice("private_config_copy", copy))
    try:
        config = load_user_config(path=config_file, environ=environ)
    except (CortexConfigError, OSError, UnicodeDecodeError) as exc:
        _LOG.warning("configuration_invalid reason=%s", exc)
        return report
    report["service_configuration"] = service_fingerprint(environ)
    _describe_folder(report, config, environ, config_file)
    from doctor import _default_lock_probe

    probe = lock_probe or _default_lock_probe
    report["update_in_progress"] = probe(Path(config.write_lock_path))[0] == "held"
    index = _read_index(Path(config.chroma_path))
    if index.unread:
        report["notices"].append(_notice(INDEX_UNREAD_NOTICE, str(config.chroma_path)))
    report["index"] = {
        "present": index.present,
        "documents": index.documents,
        "passages": index.passages,
    }
    _describe_record(report, config, index.record)
    interrupted = _interrupted_at(index.record)
    if interrupted is not None and not report["update_in_progress"]:
        report["notices"].append(_notice("update_interrupted", interrupted))
    if not config.kb_path:
        report["state"] = "no_folder"
        return report
    _describe_sources(report, config, index, environ, walk_budget, unreadable_paths)
    return report


# -- Sentences -----------------------------------------------------------------


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _outdated_sentence(report: Mapping[str, Any]) -> str:
    changes = report["changes"]
    if changes:
        parts = [
            f"{changes[key]} {label}"
            for key, label in (("added", "new"), ("modified", "changed"), ("removed", "deleted"))
            if changes[key]
        ]
        if parts:
            total = changes["added"] + changes["modified"] + changes["removed"]
            return f"{_count(total, 'document')} to update: {', '.join(parts)}."
    if report["configuration_changed"]:
        return "The settings changed since the last update."
    if any(item["code"] == "update_interrupted" for item in report["notices"]):
        return "The last update was interrupted."
    if report["confluence"] and report["confluence"]["pending"]:
        return "Collected Confluence pages are waiting to be indexed."
    return "The last update did not finish cleanly."


def folder_emptied(report: Mapping[str, Any]) -> bool:
    """True when a sync would keep what was indexed from a folder that is now empty."""
    return _has_notice(report, FOLDER_EMPTY_NOTICE)


def _has_notice(report: Mapping[str, Any], code: str) -> bool:
    return any(item["code"] == code for item in report["notices"])


def _rebuild_sentence(rebuild: Mapping[str, Any]) -> str:
    documents = _count(rebuild["documents"], "document")
    # A change of chunking alone is done by a normal update, on a working index.
    if rebuild["reasons"] == ["chunking"]:
        return (
            f"This version of Cortex must index {documents} again. "
            "Searches keep working meanwhile."
        )
    return f"The index must be rebuilt: {documents} will be indexed again."


def walk_was_cut(report: Mapping[str, Any]) -> bool:
    """True when the folder could not be walked to the end in the time allowed."""
    changes = report["changes"]
    return changes is not None and not changes["complete"]


def unknown_cause(report: Mapping[str, Any]) -> str:
    """Return why Cortex cannot tell, which also decides what to advise."""
    if walk_was_cut(report):
        return "walk_cut"
    if folder_emptied(report):
        return "folder_emptied"
    # A record that was not read is not a record that is missing.
    if _has_notice(report, INDEX_UNREAD_NOTICE):
        return "index_unread"
    # Only an update settles a missing record, whatever else is wrong.
    if report["last_update"] is None or _has_notice(report, UNRECORDED_FILES_NOTICE):
        return "no_record"
    if _collected_unreadable(report):
        return "collected"
    if report["sections_missing"] or report["unreadable"]["count"]:
        return "unreadable"
    return "no_record"


_UNKNOWN_REASONS = {
    "walk_cut": "the folder answers too slowly to be checked now",
    "folder_emptied": "the folder is empty, and what was indexed from it is kept",
    "unreadable": "some folders cannot be read",
    "collected": "the collected Confluence pages cannot be checked",
    "no_record": "no complete update is on record",
    "index_unread": "the index cannot be read",
}


def _unknown_sentence(report: Mapping[str, Any]) -> str:
    reason = _UNKNOWN_REASONS[unknown_cause(report)]
    return f"Cortex cannot tell whether the index is up to date: {reason}."


def headline(report: Mapping[str, Any]) -> str:
    """Return the answer in one sentence, shared by the command and the doctor."""
    state = report["state"]
    if state == "outdated":
        return _outdated_sentence(report)
    if state == "unknown":
        return _unknown_sentence(report)
    if state == "rebuild_required":
        return _rebuild_sentence(report["rebuild"])
    return {
        "current": "Up to date.",
        "never": "Nothing has been indexed yet.",
        "no_folder": "No folder is configured.",
        "folder_missing": "The configured folder cannot be reached.",
        "configuration_invalid": "The configuration is invalid.",
    }[state]


def notice_sentence(notice: Mapping[str, str]) -> str:
    """Return one notice in plain words."""
    detail = notice["detail"]
    return {
        "environment_override": (
            f"The CORTEX_KB_PATH variable replaces the folder of the configuration file: {detail}"
        ),
        "private_config_copy": (
            "An application keeps a private copy of the configuration, which may differ: "
            f"{detail}"
        ),
        "update_interrupted": f"The update started at {detail} did not finish.",
        INDEX_UNREAD_NOTICE: f"The index cannot be read, so it was not checked: {detail}",
        UNRECORDED_FILES_NOTICE: (
            f"Some files of this folder were never recorded by an update: {detail}"
        ),
        COLLECTED_SETTINGS_NOTICE: (
            "The settings of the collected Confluence pages cannot be read, so these "
            f"pages were not checked. Correct {detail} or the CORTEX_INGESTION_ variables."
        ),
        COLLECTED_PAGES_NOTICE: (
            f"The collected Confluence pages cannot be read, so they were not checked: {detail}"
        ),
    }.get(notice["code"], f"{notice['code']}: {detail}")


__all__ = [
    "COLLECTED_NOTICES",
    "COLLECTED_PAGES_NOTICE",
    "COLLECTED_SETTINGS_NOTICE",
    "FOLDER_EMPTY_NOTICE",
    "INDEX_UNREAD_NOTICE",
    "IS_WINDOWS",
    "SAMPLE_LIMIT",
    "STATUS_CONTRACT_VERSION",
    "STATUS_WALK_BUDGET_SECONDS",
    "UNRECORDED_FILES_NOTICE",
    "build_status",
    "folder_emptied",
    "headline",
    "notice_sentence",
    "unknown_cause",
    "walk_was_cut",
]
