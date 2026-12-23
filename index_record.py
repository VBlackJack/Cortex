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
"""The record a sync leaves in the index: when it ran, what it covered, what it skipped.

The record lives in the ``meta`` table of the lexical index, so it is dropped with
the index it describes. Beside it, ``seen_files`` holds one row for each file the
sync saw: what the next comparison compares with. Both are written by the sync and
read by ``cortex status``. Writing them never fails a sync.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from index_metadata import read_only_uri

_LOG = logging.getLogger("cortex.index_record")

RECORD_VERSION = 1
LAST_UPDATE_KEY = "last_update"
SECTIONS_KEY = "sections"
ATTEMPT_KEY = "attempt_started_at"
SEEN_TABLE = "seen_files"
# The outcome of a file whose passages are in the index; any other says why not.
INDEXED_OUTCOME = "indexed"
# The only outcome of a file without content that means it could not be read.
UNREADABLE_OUTCOME = "extraction_failed"
# The logical path of the knowledge base itself.
ROOT_LOGICAL_PATH = "."
LEXICAL_FILE_NAME = "lexical.db"
# The files a sync indexes, and so the files a comparison looks at.
SOURCE_SUFFIXES = frozenset({".md", ".pdf"})
EMBEDDING_KEYS = ("embedding_model", "fastembed_version", "pooling")
# A run with one of these recommendations left the index behind its sources.
_UNFINISHED_RECOMMENDATIONS = frozenset({"retry_sync", "repair_lexical"})
_SQLITE_TIMEOUT_SECONDS = 5.0
_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError, OverflowError)
_CREATE_SEEN_TABLE = (
    f"CREATE TABLE IF NOT EXISTS {SEEN_TABLE} ("
    "path TEXT PRIMARY KEY NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, "
    "outcome TEXT NOT NULL, chunking TEXT NOT NULL) WITHOUT ROWID"
)


@dataclass(frozen=True)
class IndexRecord:
    """What the previous syncs wrote; empty when none did."""

    last_update: dict[str, Any] | None = None
    sections: dict[str, str] = field(default_factory=dict)
    attempt_started_at: str | None = None


@dataclass(frozen=True)
class SeenFile:
    """A file as the listing showed it before the sync read it, and what came of it."""

    size: int
    mtime_ns: int
    outcome: str
    # The chunking version with which the file was last processed.
    chunking: str


@dataclass
class SeenSources:
    """What one sync looked at, filled as it goes. Paths are logical paths."""

    # Path of each file handled -> (size, mtime_ns, outcome).
    files: dict[str, tuple[int, int, str]] = field(default_factory=dict)
    # Folders that could not be looked at, and everything under them.
    unseen_folders: list[str] = field(default_factory=list)
    # Single files that could not be looked at; a set, since a lost share gives thousands.
    unseen_paths: set[str] = field(default_factory=set)
    # Sections that were not covered by this run.
    uncovered_sections: set[str] = field(default_factory=set)

    def could_not_see(self, path: str) -> bool:
        return path in self.unseen_paths or is_under(path, self.unseen_folders)


def utf8_text(text: str) -> str:
    """Return ``text`` with what UTF-8 cannot encode replaced.

    A Windows file name may hold half of a surrogate pair, which neither SQLite
    nor a JSON output accepts.
    """
    return text.encode("utf-8", errors="replace").decode("utf-8")


def is_under(path: str, folders: Sequence[str]) -> bool:
    """True when a logical path is one of ``folders`` or lies inside one."""
    return any(
        folder == ROOT_LOGICAL_PATH or path == folder or path.startswith(f"{folder}/")
        for folder in folders
    )


@dataclass(frozen=True)
class UpdateRun:
    """The facts of one finished sync."""

    started_at: str
    result: str
    recommendation: str
    section: str | None
    covered_sections: Collection[str]
    chunking_version: str
    embedding: Mapping[str, str]
    configuration: str
    # The generation of collected pages this run indexed without an error, else None.
    ingestion_generation: str | None
    folder: str
    seen: SeenSources


def utc_now() -> str:
    """Return the current UTC time in ISO 8601, with microseconds."""
    return datetime.now(UTC).isoformat()


def parse_time(value: object) -> datetime | None:
    """Read a recorded time back, or None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _folder(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def is_recorded_folder(record: IndexRecord, kb_path: str) -> bool:
    """True when ``kb_path`` is the folder of the record, or when it records none."""
    stored = record.last_update.get("folder") if record.last_update else None
    return not isinstance(stored, str) or _folder(stored) == _folder(kb_path)


def configuration_fingerprint(
    *,
    kb_path: str,
    index_whole_folder: bool,
    included_sections: Iterable[str],
    section_roots: Mapping[str, str],
    excluded_dirs: Iterable[str],
    exclude_files: Iterable[str],
    max_markdown_file_size_bytes: int,
    max_pdf_size_bytes: int,
) -> str:
    """Hash the settings that decide what the index contains."""
    document = {
        "folder": _folder(kb_path),
        "mode": "whole_folder" if index_whole_folder else "sections",
        "sections": [] if index_whole_folder else sorted(included_sections),
        "section_roots": {name: _folder(root) for name, root in section_roots.items()},
        "excluded_dirs": sorted(excluded_dirs),
        "exclude_files": sorted(exclude_files),
        "max_markdown_file_size_bytes": max_markdown_file_size_bytes,
        "max_pdf_size_bytes": max_pdf_size_bytes,
    }
    return hashlib.sha256(json.dumps(document, sort_keys=True).encode("utf-8")).hexdigest()


def is_usable(result: object, recommendation: object) -> bool:
    """True when a run brought the index up to what it could read."""
    return result in {"succeeded", "partial"} and recommendation not in _UNFINISHED_RECOMMENDATIONS


def _versioned(value: str) -> dict[str, Any] | None:
    document = json.loads(value)
    if isinstance(document, dict) and document.get("record_version") == RECORD_VERSION:
        return document
    return None


def read_record(connection: sqlite3.Connection) -> IndexRecord:
    """Read the record through an open connection; unreadable parts are left out."""
    rows = dict(
        connection.execute(
            "SELECT key, value FROM meta WHERE key IN (?, ?, ?)",
            (LAST_UPDATE_KEY, SECTIONS_KEY, ATTEMPT_KEY),
        )
    )
    try:
        last_update = _versioned(rows[LAST_UPDATE_KEY]) if LAST_UPDATE_KEY in rows else None
        sections = _versioned(rows[SECTIONS_KEY]) if SECTIONS_KEY in rows else None
        attempt = json.loads(rows[ATTEMPT_KEY]) if ATTEMPT_KEY in rows else None
    except (ValueError, TypeError):
        _LOG.warning("index_record_unreadable")
        return IndexRecord()
    times = sections.get("sections") if sections else None
    return IndexRecord(
        last_update=last_update,
        sections=dict(times) if isinstance(times, dict) else {},
        attempt_started_at=attempt if isinstance(attempt, str) else None,
    )


def load_record(path: Path) -> IndexRecord:
    """Read the record of the index at ``path`` without creating anything."""
    if not path.is_file():
        return IndexRecord()
    try:
        uri = read_only_uri(path)
        with closing(sqlite3.connect(uri, uri=True, timeout=_SQLITE_TIMEOUT_SECONDS)) as link:
            return read_record(link)
    except _ERRORS:
        return IndexRecord()


def read_seen_files(connection: sqlite3.Connection) -> dict[str, SeenFile]:
    """Read every row of the files seen. The table must exist.

    Kept apart from ``read_record``, which every search calls.
    """
    rows = connection.execute(
        f"SELECT path, size, mtime_ns, outcome, chunking FROM {SEEN_TABLE}"
    )
    return {str(row[0]): SeenFile(*row[1:]) for row in rows}


@dataclass(frozen=True)
class _SeenChange:
    """The rows one usable run replaces, within its scope."""

    seen: SeenSources
    chunking_version: str
    # The path prefix of the section of a section run, empty for a complete run.
    prefix: str
    # False when the settings changed: what was not seen must then be indexed again.
    keep_unseen: bool

    def apply(self, link: sqlite3.Connection) -> None:
        gone = [
            (path,)
            for (path,) in link.execute(f"SELECT path FROM {SEEN_TABLE}")
            if path.startswith(self.prefix)
            and path not in self.seen.files
            and not (self.keep_unseen and self.seen.could_not_see(path))
        ]
        link.executemany(f"DELETE FROM {SEEN_TABLE} WHERE path = ?", gone)
        rows = []
        for path, values in self.seen.files.items():
            # One such name must not lose the record of the whole update.
            if utf8_text(path) != path:
                _LOG.warning("index_record_path_left_out path=%s", ascii(path))
                continue
            rows.append((path, *values, self.chunking_version))
        link.executemany(f"INSERT OR REPLACE INTO {SEEN_TABLE} VALUES (?, ?, ?, ?, ?)", rows)


def _store(path: Path, values: Mapping[str, object], change: _SeenChange | None = None) -> None:
    # mode=rw: a record never creates an index, it only describes an existing one.
    uri = read_only_uri(path, mode="rw")
    with closing(sqlite3.connect(uri, uri=True, timeout=_SQLITE_TIMEOUT_SECONDS)) as link:
        # An index made before the table existed gets it here.
        link.execute(_CREATE_SEEN_TABLE)
        with link:
            link.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                [(key, json.dumps(value)) for key, value in values.items()],
            )
            if change is not None:
                change.apply(link)


def _documents(record: IndexRecord) -> dict[str, object]:
    values: dict[str, object] = {}
    if record.last_update is not None:
        values[LAST_UPDATE_KEY] = record.last_update
    if record.sections:
        values[SECTIONS_KEY] = {"record_version": RECORD_VERSION, "sections": record.sections}
    return values


def write_attempt(path: Path, previous: IndexRecord, started_at: str) -> None:
    """Note that a sync has started; ``previous`` is restored if the index was rebuilt."""
    try:
        _store(path, {**_documents(previous), ATTEMPT_KEY: started_at})
    except _ERRORS as exc:
        _LOG.warning("index_record_write_failed stage=attempt reason=%s", exc)


def _updated(previous: IndexRecord, run: UpdateRun) -> IndexRecord:
    """Return the record that follows ``previous`` after ``run``."""
    last = previous.last_update or {}
    usable = is_usable(run.result, run.recommendation)
    complete = usable and run.section is None
    sections = dict(previous.sections)
    if usable:
        sections.update({name: run.started_at for name in run.covered_sections})
    # Only a complete run brings the whole index under new settings or chunking.
    kept = {} if complete else last
    generation = run.ingestion_generation if usable else None
    return IndexRecord(
        last_update={
            "record_version": RECORD_VERSION,
            "started_at": run.started_at,
            "completed_at": utc_now(),
            "result": run.result,
            "recommendation": run.recommendation,
            "section": run.section,
            "chunking_version": kept.get("chunking_version", run.chunking_version),
            "embedding": dict(run.embedding) or last.get("embedding", {}),
            "configuration": kept.get("configuration", run.configuration),
            "ingestion_generation": generation or last.get("ingestion_generation"),
            # The folder follows the settings: a run that is not complete keeps it.
            "folder": run.folder if complete else last.get("folder"),
        },
        sections=sections,
    )


def _seen_change(previous: IndexRecord, run: UpdateRun) -> _SeenChange | None:
    if not is_usable(run.result, run.recommendation):
        return None
    last = previous.last_update
    return _SeenChange(
        seen=run.seen,
        chunking_version=run.chunking_version,
        prefix="" if run.section is None else f"{run.section}/",
        keep_unseen=last is None or last.get("configuration") == run.configuration,
    )


def write_update(path: Path, previous: IndexRecord, run: UpdateRun) -> None:
    """Record a finished sync. A failure is logged and changes nothing for the caller."""
    try:
        _store(path, _documents(_updated(previous, run)), _seen_change(previous, run))
    except _ERRORS as exc:
        _LOG.warning("index_record_write_failed stage=update reason=%s", exc)


__all__ = [
    "EMBEDDING_KEYS",
    "INDEXED_OUTCOME",
    "IndexRecord",
    "LEXICAL_FILE_NAME",
    "RECORD_VERSION",
    "ROOT_LOGICAL_PATH",
    "SEEN_TABLE",
    "SOURCE_SUFFIXES",
    "SeenFile",
    "SeenSources",
    "UNREADABLE_OUTCOME",
    "UpdateRun",
    "configuration_fingerprint",
    "is_recorded_folder",
    "is_under",
    "is_usable",
    "load_record",
    "parse_time",
    "read_record",
    "read_seen_files",
    "utc_now",
    "utf8_text",
    "write_attempt",
    "write_update",
]
