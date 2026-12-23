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
"""Compare folders, and keep a reset away from the user's documents.

A reset deletes what the Cortex data home holds. It is refused when the
documents folder or a section folder is the data home or lies inside it, and,
when the settings cannot name those folders, when the data home holds something
Cortex did not create. Such content is never deleted, by a reset or by a purge.
Imports stay light: `cortex config` uses this module.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from daemon_contract import DAEMON_DIRECTORY_NAME, SOCKET_FALLBACK_DIRECTORY_NAME
from user_config import (
    DEFAULT_INCLUDED_SECTIONS,
    CortexConfigError,
    CortexUserConfig,
    load_user_config,
    local_data_home,
)

__all__ = [
    "CORTEX_DATA_ENTRIES",
    "documents_inside",
    "foreign_entries",
    "own_paths",
    "reset_leftovers",
    "reset_refusal",
    "same_folder",
]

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
# The word index lives beside the vector index, wherever the settings put that.
_LEXICAL_NAMES: Final = tuple(
    sorted(name for name in CORTEX_DATA_ENTRIES if name.startswith("lexical.db"))
)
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


def _real(path: str) -> str:
    try:
        real = os.path.realpath(path)
    except OSError:
        # A share can refuse to answer. Its path as written still tells whether
        # it lies in the local data folder.
        real = os.path.abspath(path)
    return os.path.normcase(real)


def documents_inside(folder: str, data_home: Path) -> str | None:
    """Return the refusal when ``folder`` is the data home or lies inside it.

    A folder that holds the data home is accepted: a reset deletes nothing of it.
    """
    home = _real(str(data_home))
    target = _real(folder)
    if target == home or target.startswith(home.rstrip(os.sep) + os.sep):
        return _REFUSAL.format(path=folder)
    return None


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
        elif not table and key == "kb_path":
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
    if not config_path.is_file():
        return False
    values = {key: value for key, value in environ.items() if not key.startswith("CORTEX_")}
    try:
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


def _named_folders(
    config_path: Path,
    environ: Mapping[str, str],
    new_config: CortexUserConfig | None,
) -> list[str]:
    """List the documents and section folders of the present and new settings."""
    settings = _read_leniently(config_path)
    documents = [settings.get("kb_path"), environ.get(_KB_PATH_VARIABLE, "").strip().strip('"')]
    folders: list[str] = []
    for folder in documents:
        if isinstance(folder, str) and folder.strip():
            folders.extend([folder, *_section_folders(folder, settings)])
    roots = settings.get("section_roots")
    if isinstance(roots, dict):
        folders.extend(root for root in roots.values() if isinstance(root, str) and root)
    if new_config is not None and new_config.kb_path:
        chosen = {
            "index_whole_folder": new_config.index_whole_folder,
            "included_sections": new_config.included_sections,
        }
        folders.extend([new_config.kb_path, *_section_folders(new_config.kb_path, chosen)])
        folders.extend(new_config.section_roots.values())
    return folders


def _made_by_cortex(name: str) -> bool:
    folded = os.path.normcase(name)
    return folded.startswith(_RETIRED_MODELS_PREFIX) or folded in map(
        os.path.normcase, CORTEX_DATA_ENTRIES
    )


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def own_paths(
    environ: Mapping[str, str],
    settings: Mapping[str, Any],
    ingestion: Mapping[str, Any],
) -> list[str]:
    """List the places the settings give Cortex for its own files."""
    chroma = _text(settings.get("chroma_path"))
    lock = environ.get(_WRITE_LOCK_VARIABLE, "").strip().strip('"')
    root = environ.get(_INGESTION_ROOT_VARIABLE, "").strip()
    paths = [
        chroma,
        lock or _text(settings.get("write_lock_path")),
        root or _text(ingestion.get("data_root")),
    ]
    if chroma:
        paths.extend(os.path.join(os.path.dirname(chroma), name) for name in _LEXICAL_NAMES)
    return [path for path in paths if path]


def foreign_entries(data_home: Path, own: Sequence[str]) -> tuple[list[Path], list[Path]]:
    """Return what Cortex did not create in the data home, and its files below that.

    The first list is what a reset or a purge keeps. The second holds the places
    of ``own`` that lie inside a kept entry: they are Cortex's and can go.
    """
    foreign: list[Path] = []
    below: list[Path] = []
    if not data_home.is_dir():
        return foreign, below
    places = [(path, _real(path)) for path in own]
    for child in sorted(data_home.iterdir()):
        if _made_by_cortex(child.name):
            continue
        real = _real(str(child))
        if any(place == real for _path, place in places):
            continue
        foreign.append(child)
        is_junction = getattr(child, "is_junction", lambda: False)
        if not (child.is_symlink() or is_junction()):
            below.extend(
                Path(os.path.abspath(path))
                for path, place in places
                if place.startswith(real + os.sep)
            )
    return foreign, below


def reset_leftovers(
    environ: Mapping[str, str], config_path: Path
) -> tuple[list[Path], list[Path]]:
    """Answer `foreign_entries` for the present settings, however damaged."""
    override = environ.get(_INGESTION_CONFIG_VARIABLE, "").strip()
    ingestion = Path(override) if override else config_path.with_name(_INGESTION_CONFIG_NAME)
    own = own_paths(environ, _read_leniently(config_path), _read_leniently(ingestion))
    return foreign_entries(local_data_home(environ), own)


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
    for folder in _named_folders(config_path, environ, new_config):
        refusal = documents_inside(folder, data_home)
        if refusal is not None:
            return refusal
    if _settings_are_valid(config_path, environ) or not data_home.is_dir():
        return None
    for child in reset_leftovers(environ, config_path)[0]:
        return _UNKNOWN_CONTENT_REFUSAL.format(path=child)
    return None
