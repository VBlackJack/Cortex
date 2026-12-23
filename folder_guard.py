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
"""Name what Cortex writes, and keep a reset away from the user's documents.

A reset deletes what the Cortex data home holds. It is refused when the
documents folder or a section folder is the data home or lies inside it, and,
when the settings cannot name those folders, when the data home holds something
Cortex did not create. Such content is never deleted, by a reset or by a purge:
in a folder the settings name, only the entries listed here are Cortex's. A place
that does not answer is never taken for a place that is not there.
Imports stay light: `cortex config` uses this module.
"""

from __future__ import annotations

import os
import re
import stat
import tomllib
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from daemon_contract import DAEMON_DIRECTORY_NAME, SOCKET_FALLBACK_DIRECTORY_NAME
from user_config import (
    DEFAULT_INCLUDED_SECTIONS,
    CortexConfigError,
    CortexUserConfig,
    load_user_config,
    local_data_home,
    user_config_path,
)

__all__ = [
    "CORTEX_DATA_ENTRIES",
    "Place",
    "DataHomeTree",
    "PlaceState",
    "ResetLeftovers",
    "cortex_entries",
    "data_home_tree",
    "documents_inside",
    "emptied",
    "is_link",
    "leftovers",
    "link_target",
    "load_write_lock",
    "made_by_cortex",
    "named_folders",
    "own_places",
    "place_key",
    "plain_path",
    "place_state",
    "reset_leftovers",
    "reset_refusal",
    "same_folder",
]

PlaceState = Literal["absent", "present", "unreachable"]
PlaceKind = Literal["index", "beside", "ingestion", "lock", "runtime"]

# Everything Cortex and its installer create directly in the data home. A test
# compares these names with the constants of the modules that write them.
CORTEX_DATA_ENTRIES: Final = frozenset(
    {
        "chroma_db",
        "chroma_db.write.lock",
        # Written by the maintenance scripts and the model probe of the repository.
        "chroma_db_rebuild",
        "chroma_probe",
        "lexical.db",
        "lexical.db-journal",
        "lexical.db-shm",
        "lexical.db-wal",
        "ingestion",
        "logs",
        "metrics",
        "migration-backups",
        "models",
        DAEMON_DIRECTORY_NAME,
        SOCKET_FALLBACK_DIRECTORY_NAME,
    }
)
# The entries of the data home that are Cortex's as a whole, besides the restore
# copies and the retired models: nobody puts documents in them. In every other
# folder, only the files that Cortex recognizes are deleted.
_WHOLE_FILES: Final = frozenset(
    {
        "chroma_db.write.lock",
        "lexical.db",
        "lexical.db-journal",
        "lexical.db-shm",
        "lexical.db-wal",
    }
)
_MODELS_NAME: Final = "models"
# The names that `cortex_logging`, `usage_metrics`, `daemon_contract`, the
# migration script and the maintenance scripts write; a test compares them.
_LOG_ENTRY: Final = re.compile(
    r"cortex\.log(\.\d+)?|cortex\.lock|cortex(\.log)?\.rotating", re.IGNORECASE
)
_METRICS_ENTRY: Final = re.compile(r"usage\.jsonl(\.lock)?|\.usage-.*\.tmp", re.IGNORECASE)
_SERVICE_ENTRY: Final = re.compile(
    r"daemon\.lock|token|\.token\..*|cortex-v\d+.*\.sock", re.IGNORECASE
)
_PROBE_ENTRY: Final = re.compile(r"lot6d-checkpoint\.(json|tmp)", re.IGNORECASE)
_BACKUP_FOLDER: Final = re.compile(r"metadata-v2-\d{8}T\d{6}Z", re.IGNORECASE)
_BACKUP_ENTRY: Final = re.compile(
    r"backup-manifest\.json|migration-report\.json|lexical\.db(-journal|-shm|-wal)?",
    re.IGNORECASE,
)
_BACKUP_INDEX_NAME: Final = "chroma"
# The installer retires the models of an earlier version beside the new ones.
_RETIRED_MODELS_PREFIX: Final = "models.retired"
_REFUSAL: Final = (
    "The documents folder is inside the Cortex data folder ({path}). Move it, "
    "then try again. Nothing was deleted."
)
_UNKNOWN_CONTENT_REFUSAL: Final = (
    "The Cortex data folder holds something Cortex did not create ({path}), and "
    "the settings do not say where your documents are. Move it, then try again. "
    "Nothing was deleted."
)
_KB_PATH_VARIABLE: Final = "CORTEX_KB_PATH"
_WRITE_LOCK_VARIABLE: Final = "CORTEX_WRITE_LOCK_PATH"
_INGESTION_ROOT_VARIABLE: Final = "CORTEX_INGESTION_DATA_ROOT"
_INGESTION_CONFIG_VARIABLE: Final = "CORTEX_INGESTION_CONFIG_PATH"
_INGESTION_CONFIG_NAME: Final = "ingestion.toml"
# The default folder of the downloaded pages. A person can put files to add
# there, so only the entries Cortex writes in it are Cortex's.
_INGESTION_DIRECTORY_NAME: Final = "ingestion"
# The word index lives beside the vector index, wherever the settings put that.
_LEXICAL_NAMES: Final = tuple(
    sorted(name for name in CORTEX_DATA_ENTRIES if name.startswith("lexical.db"))
)
# What `scripts/migrate_metadata_v2.py --restore` leaves beside a live index.
_RESTORE_COPY_SUFFIX: Final = r"\.pre-restore-\d{8}T\d{6}Z"
_RESTORE_COPIED_NAMES: Final = ("lexical.db", "lexical.db-wal", "lexical.db-shm")
_DEFAULT_INDEX_NAME: Final = "chroma_db"
# What Chroma writes in the folder of a vector index.
_CHROMA_FILES: Final = frozenset(
    {
        "chroma.sqlite3",
        "chroma.sqlite3-journal",
        "chroma.sqlite3-shm",
        "chroma.sqlite3-wal",
    }
)
_CHROMA_SEGMENT_FILES: Final = frozenset(
    {
        "data_level0.bin",
        "header.bin",
        "index_metadata.pickle",
        "length.bin",
        "link_lists.bin",
    }
)
_CHROMA_SEGMENT_NAME: Final = re.compile(
    r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE
)
# What `ingestion.storage` writes below the root of the downloaded pages; a test
# compares these names with its constants.
_INGESTION_SOURCE_NAME: Final = "doc"
_INGESTION_FOLDERS: Final = frozenset({"generations"})
_INGESTION_FILES: Final = frozenset({"current.json", "source-health.json", "sync.lock"})
_INGESTION_TEMPORARY: Final = re.compile(r"\.(current|source-health)\.json\..*\.tmp")
# The reparse tags that redirect a path; other reparse points are plain entries.
_LINK_TAGS: Final = frozenset({0xA000000C, 0xA0000003})
_MAXIMUM_LINK_HOPS: Final = 40
_EXTENDED_UNC_PREFIX: Final = "\\\\?\\UNC\\"
_EXTENDED_PREFIX: Final = "\\\\?\\"
# The long form of a drive path; other long forms name a device or a volume.
_EXTENDED_DRIVE: Final = re.compile(r"\\\\\?\\[A-Za-z]:")
_SALVAGED_KEYS: Final = frozenset({"kb_path", "chroma_path", "write_lock_path", "data_root"})
_UTF16_MARKS: Final = (b"\xff\xfe", b"\xfe\xff")
_TABLE_LINE: Final = re.compile(r"^\s*\[\s*([^\]]*?)\s*\]")
_QUOTED_ASSIGNMENT: Final = re.compile(
    r"""^\s*["']?([^"'=]+?)["']?\s*=\s*(?:"(.*)"|'(.*)')\s*(?:#.*)?$"""
)


def same_folder(left: str, right: str) -> bool:
    """Tell whether two absolute paths name one folder."""
    # A relative folder is another place for each program that reads it.
    if not (Path(left).is_absolute() and Path(right).is_absolute()):
        return False
    return _real(left) == _real(right)


def _without_long_prefix(path: str) -> str:
    if path.startswith(_EXTENDED_UNC_PREFIX):
        return "\\\\" + path[len(_EXTENDED_UNC_PREFIX) :]
    if _EXTENDED_DRIVE.match(path):
        return path[len(_EXTENDED_PREFIX) :]
    return path


def plain_path(path: str) -> str:
    """Write a path without the blanks around it or the long-path prefix."""
    return _without_long_prefix(path.strip())


def _real(path: str) -> str:
    path = plain_path(path)
    try:
        real = os.path.realpath(path)
    except OSError:
        # A share can refuse to answer. Its path as written still tells whether
        # it lies in the local data folder.
        real = os.path.abspath(path)
    return os.path.normcase(real)


def place_key(path: str | os.PathLike[str]) -> str:
    """Name one entry for comparisons, without following it when it is a link."""
    absolute = os.path.abspath(plain_path(os.fspath(path)))
    parent, name = os.path.split(absolute)
    if not name:
        return os.path.normcase(absolute)
    return os.path.normcase(os.path.join(_real(parent), name))


def _is_link_status(status: os.stat_result) -> bool:
    return stat.S_ISLNK(status.st_mode) or getattr(status, "st_reparse_tag", 0) in _LINK_TAGS


def is_link(path: str | os.PathLike[str]) -> bool:
    """Tell whether an entry is a symbolic link or a junction."""
    try:
        return _is_link_status(os.lstat(path))
    except OSError:
        return False


def _read_link(path: str) -> str:
    target = _without_long_prefix(os.readlink(path))
    # A volume or a device keeps its whole name, with its last backslash.
    if target.startswith(_EXTENDED_PREFIX):
        return target
    return os.path.normpath(os.path.join(os.path.dirname(path), target))


def link_target(path: str | os.PathLike[str]) -> str | None:
    """Return where a link points, or None when it is no link or cannot be read."""
    if not is_link(path):
        return None
    try:
        return _read_link(os.fspath(path))
    except (OSError, ValueError):
        return None


def _through_a_parent_link(path: str) -> str | None:
    """Return the path a linked parent stands for, or None when no parent is a link."""
    parent = os.path.dirname(path)
    while parent != os.path.dirname(parent):
        try:
            status = os.lstat(parent)
        except (FileNotFoundError, NotADirectoryError):
            parent = os.path.dirname(parent)
            continue
        if not _is_link_status(status):
            return None
        return os.path.join(_read_link(parent), os.path.relpath(path, parent))
    return None


def _root_answers(path: str) -> bool:
    try:
        os.stat(Path(path).anchor)
    except OSError:
        return False
    return True


def place_state(path: str | os.PathLike[str]) -> PlaceState:
    """Say whether something is at an absolute path, following links.

    A place is absent only when the system says so and its drive or share
    answers. Every other failure means that nobody knows what is there.
    """
    current = os.path.abspath(path)
    for _hop in range(_MAXIMUM_LINK_HOPS):
        try:
            try:
                status = os.lstat(current)
            except (FileNotFoundError, NotADirectoryError):
                redirected = _through_a_parent_link(current)
                if redirected is None:
                    return "absent" if _root_answers(current) else "unreachable"
                current = redirected
                continue
            if not _is_link_status(status):
                return "present"
            # The system follows links that their text cannot describe, such as
            # a volume mounted in a folder. Its answer comes first.
            with suppress(OSError):
                os.stat(current)
                return "present"
            current = _read_link(current)
            if current.startswith(_EXTENDED_PREFIX):
                return "unreachable"
        except (OSError, ValueError):
            return "unreachable"
    return "unreachable"


def documents_inside(folder: str, data_home: Path) -> str | None:
    """Return the refusal when ``folder`` is the data home or lies inside it.

    A folder that holds the data home is accepted: a reset deletes nothing of it.
    """
    if _inside_by_name(folder, data_home) or _below_by_identity(folder, data_home):
        return _REFUSAL.format(path=folder)
    return None


def _inside_by_name(folder: str, data_home: Path) -> bool:
    home = _real(str(data_home))
    target = _real(folder)
    return target == home or target.startswith(home.rstrip(os.sep) + os.sep)


def _below_by_identity(folder: str, data_home: Path) -> str | None:
    """Return the path below the data home that the system says `folder` is.

    The spelling does not count here: the folder and its parents are compared
    with the data home itself. None when it is elsewhere or cannot be asked.
    """
    path = plain_path(folder)
    if not Path(path).is_absolute() or not os.path.isdir(path):
        return None
    current = os.path.abspath(path)
    with suppress(OSError):
        current = os.path.realpath(current)
    names: list[str] = []
    while True:
        with suppress(OSError):
            if os.path.samefile(current, data_home):
                return str(data_home.joinpath(*reversed(names)))
        parent, name = os.path.split(current)
        if not name:
            return None
        names.append(name)
        current = parent


def _as_guarded(folder: str, data_home: Path) -> str:
    """Spell a documents folder so that every guard recognizes where it lies."""
    plain = plain_path(folder)
    if _inside_by_name(plain, data_home):
        return plain
    return _below_by_identity(plain, data_home) or plain


def _salvage(text: str) -> dict[str, Any]:
    """Read the folders of a file that is no longer valid TOML, line by line."""
    values: dict[str, Any] = {}
    roots: dict[str, str] = {}
    table = ""
    for line in text.splitlines():
        header = _TABLE_LINE.match(line)
        if header:
            table = header.group(1)
            continue
        match = _QUOTED_ASSIGNMENT.match(line)
        if match is None:
            continue
        key, basic, literal = match.groups()
        # A Windows path typed with single backslashes is what usually breaks
        # the file, so only doubled ones are read as an escape.
        value = literal if basic is None else basic.replace("\\\\", "\\")
        if table == "section_roots":
            roots[key] = value
        elif not table and key in _SALVAGED_KEYS:
            values[key] = value
    values["section_roots"] = roots
    return values


def _read_leniently(config_path: Path) -> dict[str, Any]:
    """Take from a settings file whatever can still be read."""
    try:
        content = config_path.read_bytes()
    except OSError:
        return {}
    encodings = ("utf-16",) if content.startswith(_UTF16_MARKS) else ("utf-8-sig", "cp1252")
    for encoding in (*encodings, "latin-1"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return _salvage(text)


def _settings_are_valid(config_path: Path, environ: Mapping[str, str]) -> bool:
    values = {key: value for key, value in environ.items() if not key.startswith("CORTEX_")}
    try:
        if not config_path.is_file():
            return False
        return load_user_config(path=config_path, environ=values).kb_path is not None
    except (CortexConfigError, OSError):
        return False


def _section_folders(folder: str, settings: Mapping[str, Any]) -> list[str]:
    if settings.get("index_whole_folder") is True:
        return []
    sections = settings.get("included_sections", DEFAULT_INCLUDED_SECTIONS)
    if not isinstance(sections, list | frozenset):
        sections = DEFAULT_INCLUDED_SECTIONS
    return [os.path.join(folder, name) for name in sorted(map(str, sections))]


def _is_gone_from_the_data_home(folder: str, data_home: Path) -> bool:
    return (
        Path(folder).is_absolute()
        and documents_inside(folder, data_home) is not None
        and place_state(folder) == "absent"
    )


def named_folders(
    config_path: Path,
    environ: Mapping[str, str],
    new_config: CortexUserConfig | None = None,
) -> list[str]:
    """List the documents and section folders of the present and new settings.

    A present folder that lay in the data home and is no longer there holds no
    document, so it protects nothing. A folder of the new settings always counts.
    """
    settings = _read_leniently(config_path)
    documents = [settings.get("kb_path"), environ.get(_KB_PATH_VARIABLE, "").strip().strip('"')]
    folders: list[str] = []
    for folder in documents:
        if isinstance(folder, str) and folder.strip():
            plain = plain_path(folder)
            folders.extend([plain, *_section_folders(plain, settings)])
    roots = settings.get("section_roots")
    if isinstance(roots, dict):
        folders.extend(root for root in roots.values() if isinstance(root, str) and root.strip())
    data_home = local_data_home(environ)
    folders = [
        _as_guarded(folder, data_home)
        for folder in folders
        if not _is_gone_from_the_data_home(folder, data_home)
    ]
    if new_config is not None and new_config.kb_path:
        chosen = {
            "index_whole_folder": new_config.index_whole_folder,
            "included_sections": new_config.included_sections,
        }
        added = [new_config.kb_path, *_section_folders(new_config.kb_path, chosen)]
        added.extend(new_config.section_roots.values())
        folders.extend(_as_guarded(folder, data_home) for folder in added)
    return folders


def made_by_cortex(name: str) -> bool:
    """Tell whether an entry of the data home is Cortex's as a whole."""
    folded = os.path.normcase(name)
    if folded.startswith(_RETIRED_MODELS_PREFIX):
        return True
    if folded == _MODELS_NAME or folded in _WHOLE_FILES:
        return True
    return _is_restore_copy(name, _DEFAULT_INDEX_NAME)


def _is_restore_copy(name: str, index_name: str) -> bool:
    copied = "|".join(
        re.escape(os.path.normcase(item)) for item in (index_name, *_RESTORE_COPIED_NAMES) if item
    )
    pattern = f"(?:{copied}){os.path.normcase(_RESTORE_COPY_SUFFIX)}"
    return re.fullmatch(pattern, os.path.normcase(name), re.IGNORECASE) is not None


def _text(value: object) -> str:
    return plain_path(value) if isinstance(value, str) else ""


@dataclass(frozen=True)
class Place:
    """A place the settings give Cortex for some of its files.

    Attributes:
        path: The folder, or the file of a write lock, as the settings write it.
        kind: Which entries in it are Cortex's.
        setting: What to remove so that Cortex forgets the place.
        index_name: For the folder beside an index, the name of that index.
    """

    path: str
    kind: PlaceKind
    setting: str
    index_name: str = ""

    @property
    def relative(self) -> bool:
        """A relative place is another one for each program that reads it."""
        return not Path(self.path).is_absolute()


def own_places(
    environ: Mapping[str, str],
    settings: Mapping[str, Any],
    ingestion: Mapping[str, Any],
) -> list[Place]:
    """List the places the settings give Cortex for its own files."""
    config_path = user_config_path(environ)
    places: list[Place] = []
    chroma = _text(settings.get("chroma_path"))
    if chroma:
        named = f"the setting chroma_path from {config_path}"
        places.append(Place(chroma, "index", named))
        if Path(chroma).is_absolute():
            index = Path(chroma)
            places.append(Place(str(index.parent), "beside", named, index.name))
    lock = environ.get(_WRITE_LOCK_VARIABLE, "").strip().strip('"')
    if lock:
        places.append(Place(lock, "lock", f"the variable {_WRITE_LOCK_VARIABLE}"))
    elif _text(settings.get("write_lock_path")):
        named = f"the setting write_lock_path from {config_path}"
        places.append(Place(_text(settings.get("write_lock_path")), "lock", named))
    places.extend(_page_places(environ, ingestion))
    return places


def _page_places(environ: Mapping[str, str], ingestion: Mapping[str, Any]) -> list[Place]:
    """List every folder that can hold downloaded pages, once each.

    The variable and the settings file can name two, and the default folder can
    still hold what was downloaded before either was set.
    """
    config_path = user_config_path(environ)
    override = environ.get(_INGESTION_CONFIG_VARIABLE, "").strip()
    source = Path(override) if override else config_path.with_name(_INGESTION_CONFIG_NAME)
    candidates = (
        (
            _text(environ.get(_INGESTION_ROOT_VARIABLE, "")),
            f"the variable {_INGESTION_ROOT_VARIABLE}",
        ),
        (_text(ingestion.get("data_root")), f"the setting data_root from {source}"),
        (str(local_data_home(environ) / _INGESTION_DIRECTORY_NAME), ""),
    )
    places: dict[str, Place] = {}
    # A setting that names the default folder adds nothing to remove.
    for folder, named in (candidates[-1], *candidates[:-1]):
        if folder:
            key = place_key(folder) if Path(folder).is_absolute() else folder
            places.setdefault(key, Place(folder, "ingestion", named))
    return list(places.values())


def _listing(folder: str) -> list[os.DirEntry[str]]:
    """List a folder; empty when there is none, OSError when it does not answer."""
    try:
        with os.scandir(folder) as entries:
            return sorted(entries, key=lambda entry: entry.name)
    except (FileNotFoundError, NotADirectoryError):
        return []


def _is_folder(entry: os.DirEntry[str]) -> bool:
    status = entry.stat(follow_symlinks=False)
    return stat.S_ISDIR(status.st_mode) and not _is_link_status(status)


def _is_chroma_segment(entry: os.DirEntry[str]) -> bool:
    if _CHROMA_SEGMENT_NAME.fullmatch(entry.name) is None or not _is_folder(entry):
        return False
    return all(
        os.path.normcase(child.name) in _CHROMA_SEGMENT_FILES and not _is_folder(child)
        for child in _listing(entry.path)
    )


def _index_entries(folder: str) -> list[str]:
    return [
        entry.path
        for entry in _listing(folder)
        if (os.path.normcase(entry.name) in _CHROMA_FILES and not _is_folder(entry))
        or _is_chroma_segment(entry)
    ]


def _beside_entries(folder: str, index_name: str) -> list[str]:
    names = {os.path.normcase(name) for name in _LEXICAL_NAMES}
    return [
        entry.path
        for entry in _listing(folder)
        if (os.path.normcase(entry.name) in names and not _is_folder(entry))
        or _is_restore_copy(entry.name, index_name)
    ]


def _ingestion_entries(folder: str) -> list[str]:
    source = os.path.join(folder, _INGESTION_SOURCE_NAME)
    if is_link(source):
        return []
    found: list[str] = []
    for entry in _listing(source):
        name = os.path.normcase(entry.name)
        if _is_folder(entry):
            if name in _INGESTION_FOLDERS:
                found.append(entry.path)
        elif name in _INGESTION_FILES or _INGESTION_TEMPORARY.fullmatch(name):
            found.append(entry.path)
    return found


def cortex_entries(place: Place) -> list[str]:
    """List what is Cortex's in one absolute place.

    Raises:
        OSError: A folder cannot be listed, so nobody knows what is in it.
    """
    if place.kind == "index":
        return _index_entries(place.path)
    if place.kind == "beside":
        return _beside_entries(place.path, place.index_name)
    if place.kind == "ingestion":
        return _ingestion_entries(place.path)
    try:
        status = os.lstat(place.path)
    except (FileNotFoundError, NotADirectoryError):
        return []
    if place.kind == "lock" and not stat.S_ISREG(status.st_mode):
        return []
    return [place.path]


def emptied(folder: str | os.PathLike[str], gone: AbstractSet[str]) -> bool:
    """Tell whether a folder is empty once the entries keyed in ``gone`` are deleted."""
    if is_link(folder):
        return False
    try:
        with os.scandir(folder) as entries:
            return all(place_key(entry.path) in gone for entry in entries)
    except OSError:
        return False


# What a folder holds of Cortex: its files, and the folders to read below it.
_Found = tuple[list[str], list[tuple[str, "_Rule"]]]
_Rule = Callable[[str], _Found]


def _files_like(folder: str, pattern: re.Pattern[str]) -> list[str]:
    return [
        entry.path
        for entry in _listing(folder)
        if pattern.fullmatch(entry.name) and not _is_folder(entry)
    ]


def _index_rule(folder: str) -> _Found:
    return _index_entries(folder), []


def _log_rule(folder: str) -> _Found:
    return _files_like(folder, _LOG_ENTRY), []


def _metrics_rule(folder: str) -> _Found:
    return _files_like(folder, _METRICS_ENTRY), []


def _service_rule(folder: str) -> _Found:
    return _files_like(folder, _SERVICE_ENTRY), []


def _probe_rule(folder: str) -> _Found:
    return [*_index_entries(folder), *_files_like(folder, _PROBE_ENTRY)], []


def _probes_rule(folder: str) -> _Found:
    return [], [(entry.path, _probe_rule) for entry in _listing(folder) if _is_folder(entry)]


def _backup_rule(folder: str) -> _Found:
    below: list[tuple[str, _Rule]] = [
        (entry.path, _index_rule)
        for entry in _listing(folder)
        if os.path.normcase(entry.name) == _BACKUP_INDEX_NAME and _is_folder(entry)
    ]
    return _files_like(folder, _BACKUP_ENTRY), below


def _backups_rule(folder: str) -> _Found:
    return [], [
        (entry.path, _backup_rule)
        for entry in _listing(folder)
        if _BACKUP_FOLDER.fullmatch(entry.name) and _is_folder(entry)
    ]


# The downloaded pages are a place of their own, which a setting can also name.
_FOLDER_RULES: Final[tuple[tuple[str, _Rule], ...]] = (
    ("chroma_db", _index_rule),
    ("chroma_db_rebuild", _index_rule),
    ("chroma_probe", _probes_rule),
    ("logs", _log_rule),
    ("metrics", _metrics_rule),
    ("migration-backups", _backups_rule),
    (DAEMON_DIRECTORY_NAME, _service_rule),
    (SOCKET_FALLBACK_DIRECTORY_NAME, _service_rule),
)


@dataclass(frozen=True)
class DataHomeTree:
    """What is Cortex's inside its folders of the data home.

    Attributes:
        entries: The files of Cortex, and the segment folders of an index.
        folders: The folders of Cortex that are there: they go once empty.
        silent: Folders that cannot be listed.
    """

    entries: tuple[Path, ...] = ()
    folders: tuple[Path, ...] = ()
    silent: tuple[Path, ...] = ()


def data_home_tree(data_home: Path) -> DataHomeTree:
    """List what is Cortex's in its folders of the data home, without entering links."""
    entries: list[Path] = []
    folders: list[Path] = []
    silent: list[Path] = []
    waiting = [(str(data_home / name), rule) for name, rule in _FOLDER_RULES]
    while waiting:
        folder, rule = waiting.pop(0)
        try:
            status = os.lstat(folder)
            if _is_link_status(status) or not stat.S_ISDIR(status.st_mode):
                continue
            found, below = rule(folder)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            silent.append(Path(folder))
            continue
        folders.append(Path(folder))
        entries.extend(map(Path, found))
        waiting.extend(below)
    return DataHomeTree(tuple(entries), tuple(folders), tuple(silent))


def leftovers(folder: Path, walked: AbstractSet[str], accounted: AbstractSet[str]) -> list[Path]:
    """Name, one by one, what stays in a folder that nothing else speaks for.

    ``walked`` keys the folders that are read entry by entry, and ``accounted``
    the entries that are deleted or already named.
    """
    try:
        children = sorted(folder.iterdir())
    except OSError:
        return []
    found: list[Path] = []
    for child in children:
        key = place_key(child)
        if key in accounted:
            continue
        if key in walked and child.is_dir() and not is_link(child):
            found.extend(leftovers(child, walked, accounted))
        else:
            found.append(child)
    return found


def load_write_lock(environ: Mapping[str, str], config_path: Path) -> str:
    """Return the write lock that the variable or the settings name, if any."""
    places = own_places(environ, _read_leniently(config_path), {})
    return next(
        (place.path for place in places if place.kind == "lock" and not place.relative), ""
    )


@dataclass(frozen=True)
class ResetLeftovers:
    """What a reset meets in the data home, and what it leaves elsewhere.

    Attributes:
        foreign: What Cortex did not create and no setting names, one by one.
        named: What Cortex did not create in an entry that a setting names.
        entries: The files and folders of Cortex to delete, besides the entries
            that are Cortex's as a whole.
        folders: Folders to remove once nothing is left in them, deepest first.
        links: Links that the reset removes, each with its target and its state.
        elsewhere: The previous index where the reset does not go.
    """

    foreign: tuple[Path, ...] = ()
    named: tuple[Path, ...] = ()
    entries: tuple[Path, ...] = ()
    folders: tuple[Path, ...] = ()
    links: tuple[tuple[Path, str, PlaceState], ...] = ()
    elsewhere: tuple[str, ...] = ()


def _steps_below(path: str | os.PathLike[str], folder: Path) -> list[str] | None:
    """Return the names leading from `folder` to `path`, or None when outside it."""
    key = place_key(path)
    root = place_key(folder)
    if key == root:
        return []
    root = root.rstrip(os.sep) + os.sep
    return key[len(root) :].split(os.sep) if key.startswith(root) else None


def _index_elsewhere(data_home: Path, places: Sequence[Place]) -> list[str]:
    """Name the index the settings put where a reset deletes nothing."""
    found: list[str] = []
    for place in places:
        if place.kind != "index":
            continue
        if place.relative:
            found.append(place.path)
            continue
        for path in (place.path, str(Path(place.path).parent / "lexical.db")):
            below = _steps_below(path, data_home)
            reached = below is not None and below[:1] != [os.path.normcase("models")]
            if not reached and place_state(path) != "absent":
                found.append(path)
    return found


def _described_link(path: Path) -> tuple[Path, str, PlaceState]:
    return path, link_target(path) or "an unknown place", place_state(path)


def _named_places(data_home: Path, places: Sequence[Place]) -> list[tuple[Place, list[str]]]:
    """List the places below the data home that no entry of Cortex covers."""
    found = []
    for place in places:
        below = None if place.relative else _steps_below(place.path, data_home)
        if below is not None and not (below and made_by_cortex(below[0])):
            found.append((place, below))
    return found


def reset_leftovers(environ: Mapping[str, str], config_path: Path) -> ResetLeftovers:
    """Sort the data home for a reset from the present settings, however damaged.

    The service folder is left out of the entries and folders: its lock is held
    while the others are deleted.
    """
    override = environ.get(_INGESTION_CONFIG_VARIABLE, "").strip()
    ingestion = Path(override) if override else config_path.with_name(_INGESTION_CONFIG_NAME)
    places = own_places(environ, _read_leniently(config_path), _read_leniently(ingestion))
    data_home = local_data_home(environ)
    elsewhere = tuple(_index_elsewhere(data_home, places))
    if not data_home.is_dir():
        return ResetLeftovers(elsewhere=elsewhere)
    tree = data_home_tree(data_home)
    service = place_key(data_home / DAEMON_DIRECTORY_NAME)
    entries = {
        place_key(entry): entry for entry in tree.entries if place_key(entry.parent) != service
    }
    folders = {place_key(folder): folder for folder in tree.folders}
    links: dict[str, Path] = {}
    named: set[str] = set()
    for place, below in _named_places(data_home, places):
        if place.setting:
            named.update(below[:1])
        _add_named(data_home, place, below, entries, folders, links)
    # The service folder's files are Cortex's, though not listed for deletion.
    accounted = set(entries) | {place_key(entry) for entry in tree.entries}
    for child in data_home.iterdir():
        key = place_key(child)
        folded = os.path.normcase(child.name)
        if is_link(child):
            if folded == _MODELS_NAME:
                accounted.add(key)
            elif made_by_cortex(folded) or folded in CORTEX_DATA_ENTRIES:
                links[key] = child
                accounted.add(key)
                # The caller of a reset handles the service folder and its link.
                if not made_by_cortex(folded) and folded != DAEMON_DIRECTORY_NAME:
                    entries[key] = child
        elif made_by_cortex(folded) and not _holds_under_a_file_name(child):
            accounted.add(key)
    walked = set(folders)
    foreign: list[Path] = []
    held: list[Path] = []
    for path in leftovers(data_home, walked, accounted):
        top = os.path.normcase(path.relative_to(data_home).parts[0])
        (held if top in named else foreign).append(path)
    folders.pop(service, None)
    return ResetLeftovers(
        foreign=tuple(foreign),
        named=tuple(held),
        entries=tuple(entries.values()),
        folders=tuple(folders[key] for key in sorted(folders, key=lambda k: -k.count(os.sep))),
        links=tuple(_described_link(link) for link in links.values()),
        elsewhere=elsewhere,
    )


def _holds_under_a_file_name(child: Path) -> bool:
    """A folder under the name of a file of Cortex, with something in it."""
    if os.path.normcase(child.name) not in _WHOLE_FILES or not child.is_dir():
        return False
    try:
        return any(child.iterdir())
    except OSError:
        return True


def _add_named(
    data_home: Path,
    place: Place,
    below: Sequence[str],
    entries: dict[str, Path],
    folders: dict[str, Path],
    links: dict[str, Path],
) -> None:
    """Add to a reset what one place below the data home holds of Cortex."""
    folder = Path(place.path)
    # Nothing is deleted through a link; the link itself can go.
    if any(is_link(parent) for parent in list(folder.parents)[: max(len(below) - 1, 0)]):
        return
    if below and is_link(folder):
        links[place_key(folder)] = entries[place_key(folder)] = folder
        return
    try:
        found = [Path(entry) for entry in cortex_entries(place)]
    except OSError:
        found = []
    for entry in found:
        steps = _steps_below(entry, data_home)
        if not (steps and made_by_cortex(steps[0])):
            entries[place_key(entry)] = entry
    current = folder.parent if place.kind == "lock" else folder
    while _steps_below(current, data_home):
        folders[place_key(current)] = current
        current = current.parent
    if place.kind == "ingestion" and not is_link(folder / _INGESTION_SOURCE_NAME):
        source = folder / _INGESTION_SOURCE_NAME
        folders[place_key(source)] = source


def reset_refusal(
    environ: Mapping[str, str],
    config_path: Path,
    *,
    new_config: CortexUserConfig | None = None,
) -> str | None:
    """Say why a reset would delete documents, or return None when it cannot.

    ``new_config`` is what the setup would write after the reset.
    """
    data_home = local_data_home(environ)
    for folder in named_folders(config_path, environ, new_config):
        refusal = documents_inside(folder, data_home)
        if refusal is not None:
            return refusal
    if _settings_are_valid(config_path, environ) or not data_home.is_dir():
        return None
    for child in reset_leftovers(environ, config_path).foreign:
        return _UNKNOWN_CONTENT_REFUSAL.format(path=child)
    return None
