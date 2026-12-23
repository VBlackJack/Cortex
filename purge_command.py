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
"""`cortex purge`: verifiable per-user cleanup of local Cortex state and credentials."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import io
import logging
import os
import re
import stat
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import filelock
from pydantic import BaseModel, ConfigDict, Field

from confluence_writer.constants import (
    DEFAULT_CREDENTIAL_TARGET,
    EXIT_ERROR,
    EXIT_INVALID_INPUT,
    EXIT_LOCKED,
    EXIT_OK,
)
from daemon_client import (
    PROCESS_EXIT_WAIT_SECONDS,
    DaemonPaths,
    DaemonRejectedError,
    open_daemon,
    wait_for_daemon_exit,
    wait_for_process_exit,
)
from daemon_contract import (
    DAEMON_DIRECTORY_NAME,
    FRAME_KIND_STOP,
    STOP_WAIT_TIMEOUT_SECONDS,
    DaemonFrameError,
)
from daemon_transport import EndpointForeignError, EndpointUnavailableError
from folder_guard import (
    CORTEX_DATA_ENTRIES,
    DataHomeTree,
    Place,
    cortex_entries,
    data_home_tree,
    document_sources,
    documents_inside,
    emptied,
    hollow_folders,
    is_link,
    is_retired_models,
    leftovers,
    link_target,
    made_by_cortex,
    named_folders,
    named_once,
    own_places,
    place_content,
    place_key,
    place_state,
    plain_path,
    same_folder,
)
from ingestion.credentials import (
    CORTEX_CREDENTIAL_USER_NAME,
    CredentialDeleteError,
    CredentialDeleter,
    CredentialOwnerReader,
    CredentialReadError,
    WindowsCredentialDeleter,
    WindowsCredentialOwnerReader,
)
from user_config import local_data_home, user_config_path

_MODEL_CACHE_DIRNAME = "models"
_INGESTION_DIRNAME = "ingestion"
_INGESTION_SOURCE_DIRNAME = "doc"
_SETTINGS_FILE_NAME = "config.toml"
# A run deletes the data, then the settings, then what the service lock held.
_GROUP_ORDER = ("data", "settings", "service")
# Where the system says that a folder to remove still holds something.
_WINDOWS_FOLDER_NOT_EMPTY = 145
# The files Cortex writes in its settings folder, in the order they are deleted:
# what names places goes after the copies, and the main settings file goes last.
_SETTINGS_ORDER = (
    r"\.(config\.toml|confluence\.toml)(\.bak)?\..*\.tmp",
    r"config\.toml\..*\.invalid\.bak",
    r"config\.toml\.bak",
    r"confluence\.toml\.bak",
    r"config\.toml\.mutation\.lock",
    r"confluence\.toml\.mutation\.lock",
    r"ingestion\.toml",
    r"confluence\.toml",
    r"config\.toml",
)
# Files the user's variables name inside the settings folder go before this rank.
_SETTINGS_CUSTOM_RANK = _SETTINGS_ORDER.index(r"ingestion\.toml")
_REASON_FOREIGN = "holds files that Cortex did not create"
_REASON_RELATIVE = "relative path: its place depends on the program that reads it"
_REASON_PROTECTED = "it is a drive or a system folder"
_REASON_THROUGH_LINK = "reached through a link"
_REASON_REFUSED_FOLDER = (
    "Windows refuses access to it; to finish: give your account access to this folder, "
    "then run purge again"
)
# For a path that refused a deletion.
_REASON_REFUSED = (
    "Windows refuses access; to finish: give your account access to this {kind}, "
    "then run purge again"
)
_REASON_NOT_LOCK = "not a lock file of Cortex"
_REASON_NOT_CORTEX = "it is not a folder named Cortex"
_REASON_MODELS = "inside the kept models folder"
_REASON_SETTINGS_NEEDED = "still needed; to finish: resolve the other lines, then run purge again"
_REASON_UNLISTABLE = "it cannot be listed"
_REASON_MINE = "Cortex did not create it; to finish: move it elsewhere, then run purge again"
_REASON_FOREIGN_INSIDE = f"{_REASON_FOREIGN}; to finish: move them elsewhere, then run purge again"
_INGESTION_CONFIG_VARIABLE = "CORTEX_INGESTION_CONFIG_PATH"
_REASON_BY_HAND = (
    "you wrote this file; to make Cortex forget it, remove the variable "
    f"{_INGESTION_CONFIG_VARIABLE}"
)
_CONFLUENCE_CONFIG_VARIABLE = "CORTEX_CONFLUENCE_CONFIG_PATH"
# What a line advises. It never asks to delete a folder that can hold documents.
_WAY_RECONNECT = "reconnect it"
_WAY_FILE = "delete this file"
_WAY_LINK = "delete the link, not what it points to"
_WAY_OWN_FILES = "delete only these"
_WAY_MODELS = "run purge with --include-models"
# Windows errors for a file or a part of it that another program holds.
_WINDOWS_IN_USE = frozenset({32, 33})
_WINDOWS_ACCESS_DENIED = 5
_REASON_IN_USE = (
    "a program is using it: close your AI tools and any program that has it open, "
    "then run purge again"
)
_NAMES_SHOWN = 5
_VOLUME_PREFIX = "\\\\?\\Volume{"
_REASON_VOLUME = (
    "a volume is mounted there; to finish: remove this path in Disk Management, "
    "then run purge again"
)
_KB_PATH_VARIABLE = "CORTEX_KB_PATH"
_SECTION_LOCK_NAME = "sync.lock"
# Entries of the data home that are files; a folder of that name is the user's.
_WRITE_LOCK_NAME = "chroma_db.write.lock"
_REPARSE_POINT_FLAG = 0x400
_CRED_STATUS_FOREIGN_OWNER = "skipped_foreign_owner"
_CRED_STATUS_OWNER_UNVERIFIED = "skipped_owner_unverified"
_CONFIRM_TOKEN = "purge"
# A relay probes the service lock for an instant; only a running service keeps it.
_SERVICE_LOCK_WAIT_SECONDS = 1.0
_SERVICE_FOLDER_IS_A_FILE = (
    "Cortex purge stopped: {path} is a file, and Cortex needs a folder of that name.\n"
    "Nothing was deleted. Move that file elsewhere, then run purge again.\n"
)
_SERVICE_FOLDER_UNUSABLE = (
    "Cortex purge stopped: {path} cannot be used ({reason}).\n"
    "Nothing was deleted. Give your account access to it, then run purge again.\n"
)
_UNREADABLE_SETTINGS = (
    "Cortex purge stopped: the settings file {path} cannot be read ({reason}).\n"
    "Nothing was deleted: without it, purge cannot tell what to delete and what holds "
    "your documents.\n"
    "Repair the file, then run purge again.\n"
)
_REBUILD_SETTINGS_HINT = (
    "`cortex config set --kb-path <folder>` also rewrites it, but keeps only that folder: "
    "section folders and a custom index location written in it are then unknown to purge.\n"
)
_CLOSE_TOOLS_NOTICE = (
    "A Cortex service was running. Close your AI tools: an open one starts Cortex again "
    "and recreates its folder.\n"
)
_CAME_BACK_LABEL = "Created again by an open AI tool (close it, then run purge again):"
_CRED_STATUS_TEXTS = {
    "deleted": "deleted",
    "absent": "none stored",
    "would_delete": "would be deleted",
    "failed": (
        "could not be deleted; sign in to this computer directly and run purge again, "
        "or run it with --keep-credentials and remove the token in Windows Credential "
        "Manager"
    ),
    "skipped_keep": "kept",
    "skipped_non_windows": "not handled on this system",
    _CRED_STATUS_FOREIGN_OWNER: "kept, it belongs to another program",
    _CRED_STATUS_OWNER_UNVERIFIED: "kept, its owner could not be checked",
}
_OUT_OF_SCOPE_NOTES: tuple[str, ...] = (
    "Source knowledge-base directories (kb_path and [section_roots]) are never modified.",
    "CortexCompanion desktop state and Windows Scheduled Tasks are removed separately "
    "with CortexCompanion.exe --uninstall-cleanup.",
)


class PurgeReport(BaseModel):  # type: ignore[misc]
    """`cortex purge --json`, contract version 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: Literal[1] = 1
    operation: Literal["purge"] = "purge"
    dry_run: bool
    verified_clean: bool
    models_preserved: bool
    daemon_status: str
    removed_paths: list[str]
    skipped_paths: list[str]
    failed_paths: list[str]
    credentials: list[dict[str, str]]
    unregistered_clients: list[str]
    remaining: list[str]
    out_of_scope: list[str]
    # Kept paths, each with the documents folder that protects it.
    kept_for_documents: dict[str, str] = Field(default_factory=dict)
    # For the text output only, and outside the contract: why a path is still
    # there and how to finish, and which failed paths could not be reached.
    notes: dict[str, str] = Field(default_factory=dict, exclude=True)
    unreachable: list[str] = Field(default_factory=list, exclude=True)


class _UnreadableSettingsError(RuntimeError):
    """A settings file is there and its content cannot be known."""

    def __init__(self, path: Path, reason: Exception) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class _PurgePlan:
    data_home: Path
    models_dir: Path
    models_preserved: bool
    # Where the settings put files of Cortex.
    places: tuple[Place, ...]
    config_dir: Path | None
    # The folder of the settings, whether or not this run deletes them.
    settings_home: Path
    # Settings files that a variable names, with what is written beside them, each
    # with the variable.
    extra_config_paths: tuple[tuple[Path, str], ...]
    lock_files: tuple[Path, ...]
    credential_targets: tuple[str, ...]
    system_guards: tuple[Path, ...]
    # Each documents folder a setting or a variable writes, with how to change it.
    document_sources: tuple[tuple[str, str], ...]
    # The documents folders as written, to name the one that protects a path.
    documents: tuple[str, ...]


@dataclass(frozen=True)
class _Step:
    """What purge does with one path; the preview and the run read the same steps."""

    path: Path
    action: Literal["delete", "keep", "unreachable"]
    group: Literal["data", "settings", "service"] = "data"
    reason: str = ""
    # A path that stays and counts makes the purge not clean.
    counts: bool = True
    # A path of Cortex that stays keeps the settings, which name it.
    blocks: bool = False
    how: Literal["tree", "empty", "link"] = "tree"
    # For a folder where Cortex's files stay: their names, and the reason's parts.
    names: tuple[str, ...] = ()
    why: str = ""
    ways: tuple[str, ...] = ()


@dataclass
class _Outcome:
    """What a run did with its steps."""

    removed: list[_Step] = field(default_factory=list)
    kept: list[_Step] = field(default_factory=list)
    unreachable: list[_Step] = field(default_factory=list)
    failed: list[_Step] = field(default_factory=list)


def build_parser(prog: str = "cortex purge") -> argparse.ArgumentParser:
    """Build the `cortex purge` command-line parser."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Delete local Cortex indexes, snapshots, logs, config, and credentials.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List planned removals without modifying files, locks, or credentials.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm non-interactive deletion of local Cortex state.",
    )
    parser.add_argument(
        "--keep-config",
        action="store_true",
        help="Preserve configuration files in the per-user config directory.",
    )
    parser.add_argument(
        "--keep-credentials",
        action="store_true",
        help="Preserve Confluence tokens stored in Windows Credential Manager.",
    )
    parser.add_argument(
        "--include-models",
        action="store_true",
        help="Also delete the local ONNX model cache under the data directory.",
    )
    parser.add_argument(
        "--unregister",
        action="store_true",
        help="Also remove Cortex entries from detected MCP client configurations.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the machine-readable verification report as JSON.",
    )
    return parser


def _is_windows() -> bool:
    return os.name == "nt"


def _normalize_path(path: Path) -> Path:
    path = Path(plain_path(str(path)))
    resolved = Path(os.path.abspath(path))
    try:
        resolved = resolved.resolve(strict=False)
    except (OSError, RuntimeError):
        # A link that leads back to itself raises RuntimeError before Python 3.13.
        resolved = Path(os.path.abspath(path))
    if _is_windows():
        return Path(os.path.normcase(str(resolved)))
    return resolved


def _is_relative_to(path: Path, ancestor: Path) -> bool:
    try:
        path.relative_to(ancestor)
        return True
    except ValueError:
        return False


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT_FLAG)


def _first_link(path: Path, anchors: AbstractSet[str] = frozenset()) -> Path | None:
    """Return the link that `path` is or is reached through.

    ``anchors`` are the folders that LOCALAPPDATA and APPDATA name: a profile can
    be moved to another drive behind a link, so what lies above them is not judged.
    """
    candidate = Path(os.path.abspath(path))
    for current in (candidate, *candidate.parents):
        if current == current.parent or os.path.normcase(current) in anchors:
            break
        if _is_reparse_or_symlink(current):
            return current
    return None


def _has_reparse_ancestor(path: Path, anchors: AbstractSet[str] = frozenset()) -> bool:
    return _first_link(path, anchors) is not None


def _anchors(plan: _PurgePlan) -> frozenset[str]:
    return frozenset(
        os.path.normcase(os.path.abspath(folder.parent))
        for folder in (plan.data_home, plan.settings_home)
    )


def _through_link_reason(link: Path | None) -> str:
    if link is None:
        return _REASON_THROUGH_LINK
    return f"{_REASON_THROUGH_LINK}, {link} to {link_target(link) or 'an unknown place'}"


def _read_toml_mapping(path: Path) -> dict[str, Any]:
    """Return the settings of `path`, empty when there is no such file.

    A file that is there and cannot be read is never taken for an empty one: it
    names folders that purge must delete, and folders that it must keep.
    """
    try:
        return tomllib.loads(path.read_bytes().decode("utf-8-sig"))
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise _UnreadableSettingsError(path, exc) from exc


def _confluence_config_file(environ: Mapping[str, str]) -> Path:
    override = environ.get("CORTEX_CONFLUENCE_CONFIG_PATH")
    if override and override.strip():
        return Path(override.strip())
    return user_config_path(environ).with_name("confluence.toml")


def _ingestion_config_file(environ: Mapping[str, str]) -> Path:
    override = environ.get("CORTEX_INGESTION_CONFIG_PATH")
    if override and override.strip():
        return Path(override.strip())
    return user_config_path(environ).with_name("ingestion.toml")


def _system_guards(environ: Mapping[str, str]) -> tuple[Path, ...]:
    system_raw: list[Path] = [Path.home()]
    for key in ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        raw = environ.get(key)
        if raw and raw.strip():
            system_raw.append(Path(raw.strip()))
    return _deduplicate_paths([_normalize_path(p) for p in system_raw])


def _is_safe_removable_path(
    candidate: Path,
    system_guards: Sequence[Path],
    kb_guards: Sequence[Path],
    anchors: AbstractSet[str] = frozenset(),
) -> bool:
    if _has_reparse_ancestor(candidate, *([anchors] if anchors else [])):
        return False
    norm_candidate = _normalize_path(candidate)
    if norm_candidate == norm_candidate.parent:
        return False
    for guard in system_guards:
        if norm_candidate == guard or _is_relative_to(guard, norm_candidate):
            return False
    return not any(_overlaps(norm_candidate, guard) for guard in kb_guards)


def _overlaps(path: Path, guard: Path) -> bool:
    """True when one of two normalized paths is the other or lies inside it."""
    return path == guard or _is_relative_to(path, guard) or _is_relative_to(guard, path)


def _documents_reason(path: Path, documents: Sequence[str]) -> str | None:
    """Return the documents folder that keeps `path`, if one does."""
    candidate = _normalize_path(path)
    for folder in documents:
        if _overlaps(candidate, _normalize_path(Path(folder))):
            return folder
    return None


def _collect_credential_targets(
    environ: Mapping[str, str],
    raw_confluence: Mapping[str, Any],
) -> tuple[str, ...]:
    ordered: list[str] = []
    for raw in (
        environ.get("CORTEX_CONFLUENCE_CREDENTIAL_TARGET"),
        raw_confluence.get("credential_target"),
        DEFAULT_CREDENTIAL_TARGET,
    ):
        if isinstance(raw, str) and raw.strip() and raw.strip() not in ordered:
            ordered.append(raw.strip())
    return tuple(ordered)


def _deduplicate_paths(paths: Sequence[Path]) -> tuple[Path, ...]:
    seen: set[Path] = set()
    unique: list[Path] = []
    for item in paths:
        norm = _normalize_path(item)
        if norm not in seen:
            seen.add(norm)
            unique.append(item)
    return tuple(unique)


def _extra_config_paths(environ: Mapping[str, str]) -> list[tuple[Path, str]]:
    """List the settings files that a variable names, wherever they are."""
    paths: list[tuple[Path, str]] = []
    if environ.get(_CONFLUENCE_CONFIG_VARIABLE, "").strip():
        custom = _confluence_config_file(environ)
        beside = [custom]
        if custom.is_absolute():
            beside.append(custom.with_name(custom.name + ".bak"))
            beside.append(custom.with_name(custom.name + ".mutation.lock"))
        paths.extend((path, _CONFLUENCE_CONFIG_VARIABLE) for path in beside)
    # No program writes this file, nor a copy or a lock beside it.
    if environ.get(_INGESTION_CONFIG_VARIABLE, "").strip():
        paths.append((_ingestion_config_file(environ), _INGESTION_CONFIG_VARIABLE))
    return paths


def _build_purge_plan(
    environ: Mapping[str, str],
    *,
    keep_config: bool,
    include_models: bool,
) -> _PurgePlan:
    cfg_file = user_config_path(environ)
    raw_user = _read_toml_mapping(cfg_file)
    confluence_file = _confluence_config_file(environ)
    raw_confluence = _read_toml_mapping(confluence_file)
    raw_ingestion = _read_toml_mapping(_ingestion_config_file(environ))

    data_home = local_data_home(environ)
    models_dir = data_home / _MODEL_CACHE_DIRNAME
    models_present = is_link(models_dir) or place_state(models_dir) != "absent"
    places = own_places(environ, raw_user, raw_ingestion)
    write_lock = next(
        (Path(place.path) for place in places if place.kind == "lock"),
        data_home / "chroma_db.write.lock",
    )
    page_locks = [
        Path(place.path) / _INGESTION_SOURCE_DIRNAME / "sync.lock"
        for place in places
        if place.kind == "ingestion"
    ]
    if not _is_windows():
        xdg_runtime = environ.get("XDG_RUNTIME_DIR")
        if xdg_runtime and xdg_runtime.strip():
            runtime = str(Path(xdg_runtime.strip()) / "cortex")
            places.append(Place(runtime, "runtime", "the variable XDG_RUNTIME_DIR"))

    config_dir: Path | None = None
    if not keep_config and cfg_file.parent.name.casefold() == "cortex":
        config_dir = cfg_file.parent
    locks = (
        write_lock,
        *page_locks,
        data_home / "metrics" / "usage.jsonl.lock",
        DaemonPaths.from_environ(environ).lock,
        cfg_file.with_name(cfg_file.name + ".mutation.lock"),
        confluence_file.with_name(confluence_file.name + ".mutation.lock"),
    )
    return _PurgePlan(
        data_home=data_home,
        models_dir=models_dir,
        models_preserved=(not include_models) and models_present,
        places=tuple(places),
        config_dir=config_dir,
        settings_home=cfg_file.parent,
        extra_config_paths=() if keep_config else tuple(_extra_config_paths(environ)),
        lock_files=_deduplicate_paths([path for path in locks if path.is_absolute()]),
        credential_targets=_collect_credential_targets(environ, raw_confluence),
        system_guards=_system_guards(environ),
        document_sources=document_sources(environ, raw_user, cfg_file),
        documents=tuple(folder for folder in named_folders(cfg_file, environ) if folder),
    )


def _unlink_reparse_target(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        path.rmdir()


def _insist(path: Path, operation: Callable[[], None]) -> None:
    """Delete; when Windows refuses, take the read-only mark off and try once more."""
    try:
        operation()
    except PermissionError as exc:
        refused = getattr(exc, "winerror", None) == _WINDOWS_ACCESS_DENIED
        # Changing the mode of a link would change its target.
        if not refused or _is_reparse_or_symlink(path):
            raise
        os.chmod(path, stat.S_IMODE(os.lstat(path).st_mode) | stat.S_IWRITE)
        operation()


def _delete_tree_no_follow(directory: Path) -> None:
    for child in list(directory.iterdir()):
        if _is_reparse_or_symlink(child):
            _unlink_reparse_target(child)
        elif child.is_dir():
            _delete_tree_no_follow(child)
        else:
            _insist(child, child.unlink)
    _insist(directory, directory.rmdir)


def _failure(exc: OSError, target: Path) -> str:
    """Say why a deletion failed, and what to do."""
    if getattr(exc, "winerror", None) in _WINDOWS_IN_USE:
        return _REASON_IN_USE
    if isinstance(exc, PermissionError):
        return _REASON_REFUSED.format(kind="folder" if os.path.isdir(target) else "file")
    return f"{str(exc.strerror or exc).rstrip('.')}; then run purge again"


def _safe_delete_path(
    target: Path,
    system_guards: Sequence[Path],
    kb_guards: Sequence[Path],
    anchors: AbstractSet[str] = frozenset(),
) -> tuple[str, str | None]:
    """Delete one validated target without descending into symlinks or junctions.

    Returns ("removed" | "absent" | "skipped" | "failed", reason_or_none).
    """
    try:
        os.lstat(target)
    except (FileNotFoundError, NotADirectoryError):
        return "absent", None
    except OSError as exc:
        return "failed", _failure(exc, target)
    if not _is_safe_removable_path(target, system_guards, kb_guards, anchors):
        return "skipped", "refused by protected-path or reparse-point safety check"
    try:
        if _is_reparse_or_symlink(target):
            _unlink_reparse_target(target)
        elif target.is_dir():
            _delete_tree_no_follow(target)
        else:
            _insist(target, target.unlink)
    except OSError as exc:
        return "failed", _failure(exc, target)
    return "removed", None


def _remove_empty_folder(
    folder: Path,
    system_guards: Sequence[Path],
    kb_guards: Sequence[Path],
    anchors: AbstractSet[str] = frozenset(),
) -> tuple[str, str | None]:
    """Remove a folder that the plan expects to be empty, and only if it is."""
    if not _is_safe_removable_path(folder, system_guards, kb_guards, anchors):
        return "skipped", None
    try:
        _insist(folder, lambda: os.rmdir(folder))
    except FileNotFoundError:
        return "absent", None
    except OSError as exc:
        # Something came or stayed there: the last look of the run names it.
        not_empty = exc.errno == errno.ENOTEMPTY
        if not_empty or getattr(exc, "winerror", None) == _WINDOWS_FOLDER_NOT_EMPTY:
            return "absent", None
        return "failed", _failure(exc, folder)
    return "removed", None


def _remove_link(link: Path, anchors: AbstractSet[str] = frozenset()) -> tuple[str, str | None]:
    """Remove a link without entering what it points to."""
    if _has_reparse_ancestor(link.parent, anchors) or not is_link(link):
        return "skipped", None
    try:
        _unlink_reparse_target(link)
    except OSError as exc:
        return "failed", _failure(exc, link)
    return "removed", None


def _within(path: Path, folder: Path) -> bool:
    key = place_key(path)
    root = place_key(folder)
    return key == root or key.startswith(root.rstrip(os.sep) + os.sep)


def _below_data_home(plan: _PurgePlan, path: Path) -> bool:
    """True when `path` lies in the data home, or is written as if it did.

    When the data home is itself a link, its places lie elsewhere and are still
    the ones the line of that link speaks for.
    """
    home = os.path.normcase(os.path.abspath(plan.data_home)).rstrip(os.sep) + os.sep
    written = os.path.normcase(os.path.abspath(path))
    return _within(path, plan.data_home) or written.startswith(home)


def _top_entry(plan: _PurgePlan, path: Path) -> str | None:
    """Name the entry of the data home that holds `path`, when one does."""
    key = place_key(path)
    home = place_key(plan.data_home).rstrip(os.sep) + os.sep
    return key[len(home) :].split(os.sep)[0] if key.startswith(home) else None


def _is_kept_models(plan: _PurgePlan, name: str | None) -> bool:
    return plan.models_preserved and name == os.path.normcase(_MODEL_CACHE_DIRNAME)


def _is_entry_of_cortex(plan: _PurgePlan, name: str) -> bool:
    """True when the step of this entry of the data home answers for all of it."""
    child = plan.data_home / name
    folded = os.path.normcase(name)
    # A link under a name of Cortex is judged as one, by its target.
    if is_link(child):
        return made_by_cortex(name) or folded in CORTEX_DATA_ENTRIES or is_retired_models(name)
    # A folder is read entry by entry, whatever its name.
    return made_by_cortex(name) and not child.is_dir()


def _follows_an_entry(plan: _PurgePlan, path: Path) -> bool:
    """True when the step of an entry of the data home already answers for `path`."""
    top = _top_entry(plan, path)
    return top is not None and _is_entry_of_cortex(plan, top)


def _applicable_documents(plan: _PurgePlan, path: Path) -> list[str]:
    """List the documents folders that can keep `path`.

    One that merely holds the data home or the settings folder does not protect
    what Cortex wrote in them.
    """
    folders = list(plan.documents)
    candidate = _normalize_path(path)
    for root in (plan.data_home, plan.config_dir):
        if root is None:
            continue
        top = _normalize_path(root)
        if candidate == top or _is_relative_to(candidate, top):
            folders = [
                folder
                for folder in folders
                if _normalize_path(Path(folder)) == top
                or not _is_relative_to(top, _normalize_path(Path(folder)))
            ]
    return folders


def _guards_for(plan: _PurgePlan, path: Path) -> tuple[Path, ...]:
    return tuple(_normalize_path(Path(item)) for item in _applicable_documents(plan, path))


def _is_removable(plan: _PurgePlan, path: Path) -> bool:
    guards = _guards_for(plan, path)
    return _is_safe_removable_path(path, plan.system_guards, guards, _anchors(plan))


def _is_protected_folder(plan: _PurgePlan, folder: Path) -> bool:
    """True for a drive root, or a system folder or what holds one."""
    candidate = _normalize_path(folder)
    return candidate == candidate.parent or any(
        candidate == guard or _is_relative_to(guard, candidate) for guard in plan.system_guards
    )


def _removing(setting: str) -> list[str]:
    return [f"remove {setting}"] if setting else []


def _then(*ways: str) -> str:
    return f"to finish: {', or '.join(ways)}, then run purge again"


def _stays(
    path: Path,
    why: str,
    *ways: str,
    action: Literal["keep", "unreachable"] = "keep",
) -> _Step:
    """A path of Cortex that stays: it counts and it keeps the settings."""
    reason = "; ".join(part for part in (why, _then(*ways) if ways else "") if part)
    return _Step(path, action, reason=reason, blocks=True)


def _refuses(path: Path) -> bool:
    """True when a folder is there and the system refuses access to it."""
    try:
        with os.scandir(path):
            return False
    except PermissionError:
        return True
    except OSError:
        return False


def _not_read(folder: Path, *ways: str) -> _Step:
    """A folder of Cortex that cannot be read: refused, or somewhere silent."""
    if _refuses(folder):
        return _Step(folder, "unreachable", reason=_REASON_REFUSED_FOLDER, blocks=True)
    return _stays(folder, "", _WAY_RECONNECT, *ways, action="unreachable")


def _documents_below(plan: _PurgePlan, folder: Path) -> list[str]:
    """List the documents folders that are `folder` or lie in it."""
    return [item for item in plan.documents if documents_inside(item, folder) is not None]


def _holds_documents(plan: _PurgePlan, folder: Path, documents: Sequence[str]) -> _Step:
    """A folder of Cortex that stays because the documents are in it, or are it."""
    if not any(same_folder(item, str(folder)) for item in documents):
        reason = _then(f"move your documents folder out of {folder}")
        return _Step(folder, "keep", reason=reason, blocks=True)
    changes = [
        change
        for written, change in plan.document_sources
        if documents_inside(written, folder) is not None and same_folder(written, str(folder))
    ] or ["run: cortex config set --kb-path <their new folder>"]
    reason = (
        f"to finish: move your documents out of {folder}, "
        f"{', '.join(dict.fromkeys(changes))}, then run purge again"
    )
    return _Step(folder, "keep", reason=reason, blocks=True)


def _mounted_volume(path: Path) -> bool:
    return (link_target(path) or "").startswith(_VOLUME_PREFIX)


def _link_step(link: Path, setting: str = "") -> _Step:
    """Decide for a link under a name of Cortex: its target tells."""
    target = link_target(link) or "an unknown place"
    state = place_state(link)
    if state == "absent":
        return _Step(link, "delete", how="link")
    action: Literal["keep", "unreachable"] = "keep" if state == "present" else "unreachable"
    if _mounted_volume(link):
        return _Step(link, action, reason=_REASON_VOLUME, blocks=True)
    why = f"a link to {target}"
    if state == "present":
        why = f"a link, its content is still in {target}"
    return _stays(link, why, _WAY_LINK, *_removing(setting), action=action)


def _home_verdict(plan: _PurgePlan) -> tuple[_Step | None, bool]:
    """Return the step for the data home as a whole, and whether to walk into it."""
    home = plan.data_home
    linked = is_link(home)
    state = place_state(home)
    if state == "absent" and not linked:
        return None, False
    # Documents come first: no other reason may advise deleting what holds them.
    documents = _documents_below(plan, home) if state == "present" else []
    if documents:
        step = _holds_documents(plan, home, documents)
        return replace(step, group="service") if linked else step, False
    if linked:
        return replace(_link_step(home), group="service"), False
    if state == "unreachable":
        return _not_read(home), False
    if home.name.casefold() != "cortex":
        return _Step(home, "keep", reason=_REASON_NOT_CORTEX, blocks=True), False
    if not _is_removable(plan, home):
        return _Step(home, "keep", reason=_REASON_PROTECTED, blocks=True), False
    try:
        os.listdir(home)
    except OSError:
        return _not_read(home), False
    return None, True


def _home_steps(plan: _PurgePlan) -> list[_Step]:
    """Return the steps for the entries of the data home that are Cortex's by name."""
    steps: list[_Step] = []
    service = os.path.normcase(DAEMON_DIRECTORY_NAME)
    for name in sorted(os.listdir(plan.data_home)):
        child = plan.data_home / name
        folded = os.path.normcase(name)
        if _is_kept_models(plan, folded):
            steps.append(_Step(child, "keep", counts=False))
        elif _is_entry_of_cortex(plan, name):
            step = _link_step(child) if is_link(child) else _Step(child, "delete")
            steps.append(replace(step, group="service") if folded == service else step)
    return steps


def _in_service(plan: _PurgePlan, step: _Step) -> _Step:
    """Put what lies in the service folder after the release of its lock."""
    if _within(step.path, plan.data_home / DAEMON_DIRECTORY_NAME):
        return replace(step, group="service")
    return step


def _tree_steps(plan: _PurgePlan, tree: DataHomeTree) -> list[_Step]:
    """Return the steps for the files of Cortex in its folders of the data home."""
    steps = [
        _Step(entry, "delete")
        if _is_removable(plan, entry)
        else _stays(entry, _through_link_reason(_first_link(entry, _anchors(plan))))
        for entry in tree.entries
    ]
    steps.extend(_not_read(folder) for folder in tree.silent)
    return [_in_service(plan, step) for step in steps]


def _refusal(plan: _PurgePlan, place: Place, folder: Path) -> str:
    """Say why nothing in a named folder is deleted, or return an empty text."""
    if place.kind in ("lock", "runtime"):
        return ""
    named = folder / place.index_name if place.kind == "beside" else folder
    if _is_protected_folder(plan, named):
        return _REASON_PROTECTED
    anchors = _anchors(plan)
    if place.kind != "beside" and _has_reparse_ancestor(folder, anchors):
        if _mounted_volume(folder):
            return _REASON_VOLUME
        target = link_target(folder)
        if target is None:
            return _through_link_reason(_first_link(folder, anchors))
        return f"a link to {target}"
    return ""


def _held_reason(why: str, names: Sequence[str], ways: Sequence[str]) -> str:
    """Say what stays in a folder that can hold documents, and how to finish."""
    shown = list(names)
    # A list that says what to delete is never cut.
    if _WAY_OWN_FILES not in ways and len(shown) > _NAMES_SHOWN:
        shown[_NAMES_SHOWN:] = [f"and {len(names) - _NAMES_SHOWN} more"]
    said = f"only these are Cortex's: {', '.join(shown)}"
    steps = f"to finish: {', '.join(ways)}, then run purge again" if ways else ""
    return "; ".join(part for part in (why, said, steps) if part)


def _held_folder(folder: Path, why: str, names: Sequence[str], ways: Sequence[str]) -> _Step:
    reason = _held_reason(why, names, ways)
    return _Step(
        folder,
        "keep",
        reason=reason,
        blocks=True,
        names=tuple(names),
        why=why,
        ways=tuple(ways),
    )


def _held_steps(
    place: Place, folder: Path, held: Sequence[Path], why: str, documents: bool = False
) -> list[_Step]:
    """Name what stays: the folder a setting names, or each file elsewhere.

    ``documents`` says that documents keep it there: the person deletes the files.
    """
    if not held:
        return []
    remove = _removing(place.setting)
    if why == _REASON_VOLUME:
        return [_Step(folder, "keep", reason=why, blocks=True)]
    if place.kind == "beside" and not documents:
        return [_stays(path, why, *remove) for path in held]
    if place.kind not in ("index", "ingestion", "beside"):
        return [_stays(path, why, _WAY_FILE, *remove) for path in held]
    # The folder can hold documents: say which of its entries are not theirs.
    names = named_once(str(folder), [str(path) for path in held])
    ways = [_WAY_OWN_FILES, *remove] if documents else remove
    return [_held_folder(folder, why, names, ways)]


def _models_step(plan: _PurgePlan, place: Place, folder: Path) -> list[_Step]:
    """Decide for a place inside the kept models: a line only when something is there."""
    state = place_state(folder)
    if state == "absent":
        return []
    if state == "present":
        with contextlib.suppress(OSError):
            if not cortex_entries(place):
                return []
    ways = (_WAY_MODELS, *_removing(place.setting))
    return [_stays(folder, _REASON_MODELS, *ways)]


def _entry_steps(plan: _PurgePlan, place: Place, walked: bool, places: list[Place]) -> list[_Step]:
    """Decide for the entries of Cortex in one place.

    A copy of an index found beside it is added to `places`, to be treated as an
    index folder.
    """
    folder = Path(place.path)
    remove = _removing(place.setting)
    if place.relative:
        return [_stays(folder, _REASON_RELATIVE, *remove, action="unreachable")]
    if _below_data_home(plan, folder):
        if not walked:
            return []
        if _is_kept_models(plan, _top_entry(plan, folder)):
            return _models_step(plan, place, folder)
        if _follows_an_entry(plan, folder):
            return []
    if place.kind == "lock" and _is_somebodys_file(folder):
        return [_stays(folder, _REASON_NOT_LOCK, *remove)]
    state = place_state(folder)
    if state != "present":
        # The folder beside an index that cannot be reached says nothing more.
        said = place.kind == "beside" and place_state(folder / place.index_name) == state
        if state == "absent" or said:
            return []
        if _mounted_volume(folder):
            return [_Step(folder, "unreachable", reason=_REASON_VOLUME, blocks=True)]
        return [_not_read(folder, *remove)]
    try:
        entries = [
            entry
            for entry in map(Path, cortex_entries(place))
            if not _follows_an_entry(plan, entry)
        ]
    except OSError as exc:
        refused = Path(exc.filename) if isinstance(exc.filename, str) else folder
        return [_not_read(refused, *remove)]
    refusal = _refusal(plan, place, folder)
    if refusal:
        return _held_steps(place, folder, entries, refusal)
    steps: list[_Step] = []
    source = folder / _INGESTION_SOURCE_DIRNAME
    if place.kind == "ingestion" and is_link(source):
        step = _link_step(source, place.setting)
        steps.extend([step] if step.action != "delete" else [])
    if place.kind == "beside":
        copies = [entry for entry in entries if entry.is_dir() and not is_link(entry)]
        places.extend(Place(str(copy), "index", place.setting) for copy in copies)
        entries = [entry for entry in entries if entry not in copies]
    held: list[Path] = []
    for entry in entries:
        if _is_removable(plan, entry):
            steps.append(_Step(entry, "delete"))
        else:
            held.append(entry)
    guarded = any(_documents_reason(entry, _applicable_documents(plan, entry)) for entry in held)
    why = "" if guarded else _through_link_reason(_first_link(folder, _anchors(plan)))
    return [*steps, *_held_steps(place, folder, held, why, guarded)]


def _is_somebodys_file(path: Path) -> bool:
    """True for a regular file with content, which no lock of Cortex has."""
    try:
        status = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(status.st_mode) and status.st_size > 0


def _folders_to_empty(plan: _PurgePlan, places: Sequence[Place], walked: bool) -> list[Path]:
    """List the folders that go when nothing is left in them, deepest first.

    They are the folders the settings name and, in the data home, the parents of
    every named place, whether that place is still there or not.
    """
    folders: dict[str, Path] = {}
    home = place_key(plan.data_home)
    for place in places:
        if place.relative or place.kind == "runtime":
            continue
        named = Path(place.path)
        found: list[Path] = []
        if _below_data_home(plan, named):
            if not walked or _is_kept_models(plan, _top_entry(plan, named)):
                continue
            current = named.parent if place.kind == "lock" else named
            while place_key(current) != home and _within(current, plan.data_home):
                if not _follows_an_entry(plan, current):
                    found.append(current)
                current = current.parent
        elif place.kind in ("index", "ingestion") and not _refusal(plan, place, named):
            found.append(named)
        if place.kind == "ingestion" and (found or (walked and place_key(named) == home)):
            found.append(named / _INGESTION_SOURCE_DIRNAME)
        if place.kind in ("index", "ingestion") and found:
            with contextlib.suppress(OSError):
                found.extend(map(Path, place_content(place)[1]))
        folders.update({place_key(folder): folder for folder in found})
    return [folders[key] for key in sorted(folders, key=lambda item: -item.count(os.sep))]


def _is_accounted(path: str | os.PathLike[str], accounted: set[str]) -> bool:
    """True when a step already speaks for the entry, or for all that it holds."""
    key = place_key(path)
    if key in accounted:
        return True
    if is_link(path) or not any(item.startswith(key + os.sep) for item in accounted):
        return False
    return not _holds_unaccounted(path, accounted)


def _holds_unaccounted(folder: str | os.PathLike[str], accounted: set[str]) -> bool:
    try:
        with os.scandir(folder) as entries:
            return any(not _is_accounted(entry.path, accounted) for entry in entries)
    except OSError:
        return False


def _absolute_keys(steps: Sequence[_Step], action: str | None = None) -> set[str]:
    return {
        place_key(step.path)
        for step in steps
        if step.path.is_absolute() and action in (None, step.action)
    }


def _left_steps(plan: _PurgePlan, places: Sequence[Place], steps: Sequence[_Step]) -> list[_Step]:
    """Say which named folders stay because of files that Cortex did not create."""
    accounted = _absolute_keys(steps)
    named = [
        Path(place.path)
        for place in places
        if place.kind in ("index", "ingestion") and not place.relative
    ]
    found: list[_Step] = []
    for folder in sorted(named, key=lambda item: -len(item.parts)):
        key = place_key(folder)
        if key == place_key(plan.data_home) or key in accounted:
            continue
        # The settings folder names the files of the user one by one.
        if plan.config_dir is not None and key == place_key(plan.config_dir):
            continue
        # What stays in the data home is named entry by entry.
        if _below_data_home(plan, folder):
            continue
        if _is_protected_folder(plan, folder) or not _holds_unaccounted(folder, accounted):
            continue
        ours = plan.config_dir is not None and _within(folder, plan.config_dir)
        why = _REASON_FOREIGN_INSIDE if ours else _REASON_FOREIGN
        found.append(_Step(folder, "keep", reason=why, counts=ours))
        accounted.add(key)
    return found


def _emptied_steps(plan: _PurgePlan, folders: dict[str, Path], gone: set[str]) -> list[_Step]:
    """Return the steps for the folders that nothing is left in, and add them to `gone`."""
    steps: list[_Step] = []
    for key in sorted(folders, key=lambda item: -item.count(os.sep)):
        if key in gone or not emptied(folders[key], gone):
            continue
        if _is_removable(plan, folders[key]):
            steps.append(_in_service(plan, _Step(folders[key], "delete", how="empty")))
            gone.add(key)
    return steps


def _data_steps(plan: _PurgePlan) -> list[_Step]:
    """Return the steps for the data home and for the places the settings name."""
    verdict, walked = _home_verdict(plan)
    steps = [] if verdict is None else [verdict]
    tree = DataHomeTree()
    if walked:
        tree = data_home_tree(plan.data_home, include_models=not plan.models_preserved)
    if walked:
        steps.extend(_home_steps(plan))
        steps.extend(_tree_steps(plan, tree))
    places = list(plan.places)
    # The list grows while it is read, with the copies found beside an index.
    for place in places:
        steps.extend(_entry_steps(plan, place, walked, places))
    gone = _absolute_keys(steps, "delete")
    folders = {place_key(folder): folder for folder in tree.folders}
    for folder in _folders_to_empty(plan, places, walked):
        folders.setdefault(place_key(folder), folder)
    steps.extend(_emptied_steps(plan, folders, gone))
    steps.extend(_left_steps(plan, places, steps))
    if not walked:
        return steps
    accounted = _absolute_keys(steps)
    for path in leftovers(plan.data_home, set(folders), accounted):
        hollow = [
            _in_service(plan, _Step(folder, "delete", how="empty"))
            for folder in hollow_folders(path)
            if _is_removable(plan, folder)
        ]
        if not hollow:
            steps.append(_Step(path, "keep", reason=_REASON_MINE))
            continue
        # A folder with nothing in it loses nobody anything.
        steps.extend(hollow)
        gone.update(_absolute_keys(hollow))
    # Those can have been the last things a folder of Cortex held.
    steps.extend(_emptied_steps(plan, folders, gone))
    if emptied(plan.data_home, gone):
        steps.append(_Step(plan.data_home, "delete", group="service", how="empty"))
    return steps


def _settings_rank(name: str, custom: set[str]) -> tuple[int, int, str] | None:
    """Order a file of the settings folder, or None when Cortex did not write it."""
    folded = os.path.normcase(name)
    for rank, pattern in enumerate(_SETTINGS_ORDER):
        if re.fullmatch(pattern, folded):
            return rank, 1, folded
    return (_SETTINGS_CUSTOM_RANK, 0, folded) if folded in custom else None


def _in_settings(step: _Step) -> _Step:
    return replace(step, group="settings")


def _needed(path: Path) -> _Step:
    return _Step(path, "keep", "settings", reason=_REASON_SETTINGS_NEEDED, blocks=True)


def _custom_config_steps(
    plan: _PurgePlan, path: Path, variable: str, blocked: bool
) -> list[_Step]:
    """Decide for a settings file that a variable names."""
    named = f"the variable {variable}"
    if not path.is_absolute():
        step = _stays(path, _REASON_RELATIVE, *_removing(named), action="unreachable")
        return [_in_settings(step)]
    state = place_state(path)
    if state == "unreachable":
        ways = (_WAY_RECONNECT, *_removing(named))
        return [_in_settings(_stays(path, "", *ways, action="unreachable"))]
    if state == "absent" or not path.is_file():
        return []
    if blocked:
        return [_needed(path)]
    if not _is_removable(plan, path):
        return [_in_settings(_stays(path, "", _WAY_FILE, *_removing(named)))]
    return [_Step(path, "delete", "settings")]


def _hand_written_steps(path: Path) -> list[_Step]:
    """Keep a settings file that no program writes, and say how to be rid of it."""
    if path.is_absolute() and place_state(path) == "absent":
        return []
    return [_Step(path, "keep", "settings", reason=_REASON_BY_HAND, counts=False)]


def _emptied_parents(plan: _PurgePlan, folder: Path, steps: Sequence[_Step]) -> list[_Step]:
    """Remove the folders below the settings folder that the deletions leave empty."""
    gone = _absolute_keys(steps, "delete")
    parents: dict[str, Path] = {}
    for step in steps:
        if step.action != "delete":
            continue
        current = step.path.parent
        while _within(current, folder) and place_key(current) != place_key(folder):
            parents[place_key(current)] = current
            current = current.parent
    found: list[_Step] = []
    for key in sorted(parents, key=lambda item: -item.count(os.sep)):
        if emptied(parents[key], gone) and _is_removable(plan, parents[key]):
            found.append(_Step(parents[key], "delete", "settings", how="empty"))
            gone.add(key)
    return found


def _settings_folder_steps(
    plan: _PurgePlan,
    folder: Path,
    blocked: bool,
    custom: set[str],
    before: Sequence[_Step],
) -> list[_Step]:
    """Decide for the settings folder, after the steps already taken `before`."""
    state = place_state(folder)
    if state == "unreachable":
        return [_in_settings(_not_read(folder))]
    if state == "absent" and not is_link(folder):
        return []
    if blocked:
        return [_needed(folder)]
    documents = _documents_below(plan, folder)
    linked = _has_reparse_ancestor(folder, _anchors(plan))
    try:
        names = [] if linked else os.listdir(folder)
    except OSError:
        names, unlistable = [], True
    else:
        unlistable = False
    if linked or unlistable:
        if documents:
            return [_in_settings(_holds_documents(plan, folder, documents))]
        if is_link(folder):
            return [_in_settings(_link_step(folder))]
        if linked:
            why = _through_link_reason(_first_link(folder, _anchors(plan)))
            return [_in_settings(_stays(folder, why))]
        return [_in_settings(_not_read(folder))]
    ranked = sorted(
        (rank, name)
        for name in names
        if (rank := _settings_rank(name, custom)) is not None and not (folder / name).is_dir()
    )
    steps = [
        _Step(folder / name, "delete", "settings")
        if _is_removable(plan, folder / name)
        else _in_settings(_stays(folder / name, "", _WAY_FILE))
        for _rank, name in ranked
    ]
    taken = [*before, *steps]
    spoken_for = _absolute_keys(taken)
    for name in sorted(names):
        if not _is_accounted(folder / name, spoken_for):
            steps.extend(
                _Step(hollow, "delete", "settings", how="empty")
                for hollow in hollow_folders(folder / name)
                if _is_removable(plan, hollow)
            )
    taken = [*before, *steps]
    if emptied(folder, _absolute_keys(taken, "delete")):
        steps.append(_Step(folder, "delete", "settings", how="empty"))
        return steps
    accounted = _absolute_keys(taken)
    steps.extend(
        _Step(folder / name, "keep", "settings", reason=_REASON_MINE)
        for name in sorted(names)
        if not _is_accounted(folder / name, accounted)
    )
    return steps


def _settings_steps(plan: _PurgePlan, blocked: bool, data: Sequence[_Step]) -> list[_Step]:
    folder = plan.config_dir
    custom: set[str] = set()
    steps: list[_Step] = []
    for path, variable in plan.extra_config_paths:
        inside = path.is_absolute() and _within(path, plan.settings_home)
        if inside and folder is not None and place_key(path.parent) == place_key(folder):
            custom.add(os.path.normcase(path.name))
        elif variable == _INGESTION_CONFIG_VARIABLE and not inside:
            steps.extend(_hand_written_steps(path))
        else:
            steps.extend(_custom_config_steps(plan, path, variable, blocked))
    if folder is not None:
        steps.extend(_emptied_parents(plan, folder, steps))
        before = [*data, *steps]
        steps.extend(_settings_folder_steps(plan, folder, blocked, custom, before))
    return steps


def _step_key(path: Path) -> str:
    return place_key(path) if path.is_absolute() else str(path)


def _merged(steps: Sequence[_Step]) -> list[_Step]:
    """Keep one step for each path; a path that stays wins over a deletion."""
    merged: dict[str, _Step] = {}
    for step in steps:
        key = _step_key(step.path)
        other = merged.get(key)
        if other is None:
            merged[key] = step
            continue
        first = step if other.action == "delete" else other
        if other.names and step.names:
            # The index and the pages can share a folder: one line names both.
            names = tuple(dict.fromkeys((*other.names, *step.names)))
            ways = tuple(dict.fromkeys((*other.ways, *step.ways)))
            first = _held_folder(first.path, first.why, names, ways)
        merged[key] = replace(
            first,
            counts=step.counts or other.counts,
            blocks=step.blocks or other.blocks,
        )
    return list(merged.values())


def _steps(plan: _PurgePlan, *, failed: bool = False) -> list[_Step]:
    """Return everything purge does, in the order it reports it.

    The settings stay while something of Cortex stays in a place, or after a
    failure: they say where it is.
    """
    data = _data_steps(plan)
    blocked = failed or any(step.blocks for step in data)
    # A stable sort: the order in which a run carries the groups out.
    return sorted(
        _merged([*data, *_settings_steps(plan, blocked, data)]),
        key=lambda step: _GROUP_ORDER.index(step.group),
    )


def _shown(steps: Sequence[_Step]) -> list[_Step]:
    """Fold what lies in a deleted folder into that folder.

    An index in the settings folder stays visible: the line of that folder says
    settings.
    """
    doomed: dict[str, set[str]] = {}
    for step in steps:
        if step.action == "delete":
            doomed.setdefault(_step_key(step.path), set()).add(step.group)

    def folded(step: _Step) -> bool:
        key = _step_key(step.path)
        parent = os.path.dirname(key)
        while parent != key:
            if any(
                (step.group, group) != ("data", "settings") for group in doomed.get(parent, ())
            ):
                return True
            key, parent = parent, os.path.dirname(parent)
        return False

    return [step for step in steps if step.action != "delete" or not folded(step)]


def _perform(plan: _PurgePlan, step: _Step) -> tuple[str, str | None]:
    anchors = _anchors(plan)
    if step.how == "link":
        return _remove_link(step.path, anchors)
    guards = _guards_for(plan, step.path)
    if step.how == "empty":
        return _remove_empty_folder(step.path, plan.system_guards, guards, anchors)
    return _safe_delete_path(step.path, plan.system_guards, guards, anchors)


def _run_steps(plan: _PurgePlan, steps: Sequence[_Step], group: str, outcome: _Outcome) -> None:
    """Carry out the steps of one group and record what happened."""
    failures = len(outcome.failed)
    for step in steps:
        if step.group != group:
            continue
        if step.action == "keep":
            outcome.kept.append(step)
        elif step.action == "unreachable":
            outcome.unreachable.append(step)
        elif (
            group == "settings"
            and len(outcome.failed) > failures
            and os.path.normcase(step.path.name) == _SETTINGS_FILE_NAME
        ):
            # A file that names places could not go: the main one stays with it.
            outcome.kept.append(_needed(step.path))
        else:
            status, reason = _perform(plan, step)
            if status == "removed":
                outcome.removed.append(step)
            elif status == "skipped":
                outcome.kept.append(step)
            elif status == "failed":
                outcome.failed.append(replace(step, reason=reason or ""))


def _can_hold_service_lock(plan: _PurgePlan) -> bool:
    """True when the data home is there and purge is about to delete its content."""
    return (
        plan.data_home.name.casefold() == "cortex"
        and not is_link(plan.data_home)
        # A linked service folder is judged like every link; no lock goes there.
        and not is_link(plan.data_home / DAEMON_DIRECTORY_NAME)
        and place_state(plan.data_home) == "present"
        and plan.data_home.is_dir()
        and _is_removable(plan, plan.data_home)
    )


def _default_stop_daemon(environ: Mapping[str, str]) -> str:
    async def _request_stop() -> tuple[str, object]:
        try:
            connection, reply = await open_daemon(FRAME_KIND_STOP, environ)
        except EndpointUnavailableError:
            return "not_running", None
        except (EndpointForeignError, DaemonRejectedError, DaemonFrameError, OSError):
            return "unavailable", None
        await connection.close()
        return "stopping", reply.get("pid")

    outcome, process_id = asyncio.run(_request_stop())
    if outcome != "stopping":
        return outcome
    stopped = wait_for_daemon_exit(
        DaemonPaths.from_environ(environ),
        STOP_WAIT_TIMEOUT_SECONDS,
    )
    if not stopped:
        return "unavailable"
    # The lock is free before the process ends, and it holds files until then.
    if isinstance(process_id, int):
        wait_for_process_exit(process_id, PROCESS_EXIT_WAIT_SECONDS)
    return "stopped"


def _close_cortex_log_handlers() -> None:
    manager = logging.Logger.manager
    for name, logger in list(manager.loggerDict.items()):
        if name != "cortex" and not name.startswith("cortex."):
            continue
        if not isinstance(logger, logging.Logger):
            continue
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            try:
                handler.close()
            except OSError:
                continue


def _probe_active_locks(lock_files: Sequence[Path]) -> list[str]:
    """Name the locks that another program holds, and leave every lock file there."""
    held: list[str] = []
    for lock_path in lock_files:
        if not lock_path.is_absolute() or place_state(lock_path) != "present":
            continue
        try:
            if not stat.S_ISREG(os.stat(lock_path).st_mode):
                continue
            lock = filelock.FileLock(str(lock_path), timeout=0, preserve_lock_file=True)
            with lock.acquire(timeout=0):
                pass
        except filelock.Timeout:
            held.append(str(lock_path))
        except OSError:
            # A place that refuses is not held by another program; deleting
            # there fails and says so.
            continue
    return held


def _owner_skip_status(target: str, owner_reader: CredentialOwnerReader) -> str | None:
    """Return a skip status when a non-default target is not provably Cortex-owned."""
    if target == DEFAULT_CREDENTIAL_TARGET:
        return None
    try:
        user_name = owner_reader.read_user_name(target)
    except CredentialReadError:
        return _CRED_STATUS_OWNER_UNVERIFIED
    if user_name is None or user_name == CORTEX_CREDENTIAL_USER_NAME:
        return None
    return _CRED_STATUS_FOREIGN_OWNER


def _delete_credentials(
    targets: Sequence[str],
    *,
    keep_credentials: bool,
    dry_run: bool,
    deleter: CredentialDeleter,
    owner_reader: CredentialOwnerReader,
) -> tuple[list[dict[str, str]], bool]:
    results: list[dict[str, str]] = []
    had_failure = False
    for target in targets:
        if keep_credentials:
            results.append({"target": target, "status": "skipped_keep"})
        elif not _is_windows():
            status = "would_delete" if dry_run else "skipped_non_windows"
            results.append({"target": target, "status": status})
        elif (skip_status := _owner_skip_status(target, owner_reader)) is not None:
            results.append({"target": target, "status": skip_status})
        elif dry_run:
            results.append({"target": target, "status": "would_delete"})
        else:
            try:
                deleted = deleter.delete(target)
                status = "deleted" if deleted else "absent"
            except CredentialDeleteError:
                status = "failed"
                had_failure = True
            results.append({"target": target, "status": status})
    return results, had_failure


def _run_unregister_quietly(environ: Mapping[str, str], quiet: bool) -> list[str]:
    from setup_config import unregister_clients

    def _invoke() -> list[Any]:
        return unregister_clients(sys.executable, environ=environ)

    if quiet:
        with contextlib.redirect_stdout(io.StringIO()):
            client_results = _invoke()
    else:
        client_results = _invoke()
    return [f"{item.client}:{item.status}" for item in client_results]


def _is_interactive_run(namespace: argparse.Namespace) -> bool:
    return not (namespace.dry_run or namespace.yes)


def _can_ask(namespace: argparse.Namespace) -> bool:
    if not _is_interactive_run(namespace):
        return True
    if namespace.json or not sys.stdin.isatty():
        sys.stderr.write(
            "Refusing unconfirmed purge in non-interactive mode. "
            "Pass --yes or preview with --dry-run.\n"
        )
        return False
    return True


def _kept_line(report: PurgeReport, path: str) -> str:
    folder = report.kept_for_documents.get(path)
    note = report.notes.get(path, "")
    if folder is not None:
        note = "; ".join(part for part in (f"your documents folder is {folder}", note) if part)
    return f"  {path}   ({note})" if note else f"  {path}"


def _kept_reasons(plan: _PurgePlan, kept: Sequence[_Step]) -> dict[str, str]:
    """Name the documents folder beside each path it makes purge keep."""
    # The settings stay because the data home stays, so they share its reason.
    home_folder = _documents_reason(plan.data_home, _applicable_documents(plan, plan.data_home))
    reasons: dict[str, str] = {}
    for step in kept:
        folder = None
        if step.path.is_absolute():
            folder = _documents_reason(step.path, _applicable_documents(plan, step.path))
        if folder is None and step.group == "settings":
            folder = home_folder
        if folder is not None:
            reasons[str(step.path)] = folder
    return reasons


def _paths(steps: Sequence[_Step]) -> list[str]:
    return [str(step.path) for step in steps]


def _notes(steps: Sequence[_Step]) -> dict[str, str]:
    return {str(step.path): step.reason for step in steps if step.reason}


def _render_plan(preview: PurgeReport, plan: _PurgePlan, *, unregister: bool) -> None:
    """List what stays and, just before the question, everything that goes."""
    lines: list[str] = []
    for label, entries in (
        ("It will keep:", preview.skipped_paths),
        ("Cannot be reached:", preview.unreachable),
    ):
        if entries:
            lines.append(label)
            lines.extend(_kept_line(preview, path) for path in entries)
    lines.append("Cortex purge will delete:")
    title = len(lines)
    settings_files = {str(path) for path, _variable in plan.extra_config_paths}
    for path in preview.removed_paths:
        is_settings = path in settings_files or (
            plan.config_dir is not None and _within(Path(path), plan.config_dir)
        )
        lines.append(f"  {path}   (settings)" if is_settings else f"  {path}")
    for entry in preview.credentials:
        if entry["status"] == "would_delete":
            lines.append(f"  Stored Confluence token, if any: {entry['target']}")
    if unregister:
        lines.append("  The Cortex entry of your AI tools")
    if len(lines) == title:
        lines.append("  nothing: no Cortex data was found")
    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()


def _confirm_execution() -> bool:
    try:
        answer = input(
            f"Type '{_CONFIRM_TOKEN}' to delete what is listed under 'Cortex purge will delete': "
        ).strip()
    except EOFError:
        return False
    if answer != _CONFIRM_TOKEN:
        sys.stderr.write("Purge cancelled. Nothing was deleted.\n")
        return False
    return True


def _dry_run_report(
    plan: _PurgePlan,
    *,
    keep_credentials: bool,
    deleter: CredentialDeleter,
    owner_reader: CredentialOwnerReader,
) -> PurgeReport:
    steps = _shown(_steps(plan))
    removed = _paths([step for step in steps if step.action == "delete"])
    kept = [step for step in steps if step.action == "keep"]
    lost = [step for step in steps if step.action == "unreachable"]
    creds, _ = _delete_credentials(
        plan.credential_targets,
        keep_credentials=keep_credentials,
        dry_run=True,
        deleter=deleter,
        owner_reader=owner_reader,
    )
    return PurgeReport(
        dry_run=True,
        verified_clean=False,
        models_preserved=plan.models_preserved,
        daemon_status="skipped_dry_run",
        removed_paths=removed,
        skipped_paths=_paths(kept),
        failed_paths=_paths(lost),
        credentials=creds,
        unregistered_clients=[],
        remaining=removed,
        out_of_scope=list(_OUT_OF_SCOPE_NOTES),
        kept_for_documents=_kept_reasons(plan, kept),
        notes=_notes([*kept, *lost]),
        unreachable=_paths(lost),
    )


def _render_text_report(report: PurgeReport) -> None:
    kept = list(report.skipped_paths)
    came_back: list[str] = []
    failed = list(report.failed_paths)
    could_not = [path for path in failed if path not in report.unreachable]
    if report.dry_run:
        lines = ["Cortex purge, dry run: nothing was deleted."]
        deleted_label = "Would delete:"
    else:
        done = "done." if report.verified_clean else "not everything could be deleted."
        lines = [f"Cortex purge: {done}"]
        deleted_label = "Deleted:"
        # What is still there without having failed was held back on purpose.
        came_back = [
            path
            for path in report.remaining
            if path not in failed
            and any(_is_relative_to(Path(path), Path(gone)) for gone in report.removed_paths)
        ]
        kept.extend(
            path
            for path in report.remaining
            if path not in kept
            and path not in failed
            and path not in came_back
            # What failed or stays below already says why the folder is still there.
            and not any(
                _is_relative_to(Path(item), Path(path))
                for item in (*failed, *report.skipped_paths)
            )
        )
    for label, entries in (
        (deleted_label, report.removed_paths),
        (_CAME_BACK_LABEL, came_back),
        ("Kept:", kept),
        ("Cannot be reached:", report.unreachable),
        ("Could not delete:", could_not),
    ):
        if entries:
            lines.append(label)
            lines.extend(_kept_line(report, entry) for entry in entries)
    if report.models_preserved:
        lines.append("The downloaded models are kept (--include-models deletes them).")
    for credential in report.credentials:
        status = _CRED_STATUS_TEXTS.get(credential["status"], credential["status"])
        lines.append(f"Stored Confluence token {credential['target']}: {status}")
    if report.unregistered_clients:
        lines.append("AI tools:")
        lines.extend(f"  {entry}" for entry in report.unregistered_clients)
    sys.stdout.write("\n".join(lines) + "\n")


def _plan_or_refuse(
    namespace: argparse.Namespace, environ: Mapping[str, str]
) -> _PurgePlan | None:
    """Return the plan, or None after saying which settings file cannot be read."""
    try:
        return _build_purge_plan(
            environ,
            keep_config=namespace.keep_config,
            include_models=namespace.include_models,
        )
    except _UnreadableSettingsError as exc:
        sys.stderr.write(_UNREADABLE_SETTINGS.format(path=exc.path, reason=exc.reason))
        if exc.path == user_config_path(environ):
            sys.stderr.write(_REBUILD_SETTINGS_HINT)
        return None


def _preview_or_confirm(
    namespace: argparse.Namespace,
    plan: _PurgePlan,
    deleter: CredentialDeleter,
    owner_reader: CredentialOwnerReader,
) -> tuple[int, PurgeReport | None] | None:
    """Answer a dry run or a refused confirmation; None when purge must go on."""
    if not (namespace.dry_run or _is_interactive_run(namespace)):
        return None
    preview = _dry_run_report(
        plan,
        keep_credentials=namespace.keep_credentials,
        deleter=deleter,
        owner_reader=owner_reader,
    )
    if namespace.dry_run:
        return EXIT_OK, preview
    _render_plan(preview, plan, unregister=namespace.unregister)
    if not _confirm_execution():
        return EXIT_INVALID_INPUT, None
    return None


def _take_service_lock(service: DaemonPaths, lock: filelock.BaseFileLock) -> int | None:
    """Hold the lock of the service; otherwise say why and return the exit code."""
    try:
        service.directory.mkdir(parents=True, exist_ok=True)
        lock.acquire(timeout=_SERVICE_LOCK_WAIT_SECONDS)
    except filelock.Timeout:
        sys.stderr.write(
            f"Cortex purge blocked by active lock(s): {service.lock}\n"
            "Close your AI tools, then try again.\n"
        )
        return EXIT_LOCKED
    except OSError as exc:
        if service.directory.is_file():
            sys.stderr.write(_SERVICE_FOLDER_IS_A_FILE.format(path=service.directory))
        else:
            path = exc.filename or service.directory
            reason = exc.strerror or exc
            sys.stderr.write(_SERVICE_FOLDER_UNUSABLE.format(path=path, reason=reason))
        return EXIT_ERROR
    return None


def _delete_everything(
    namespace: argparse.Namespace,
    plan: _PurgePlan,
    environ: Mapping[str, str],
    outcome: _Outcome,
    deleter: CredentialDeleter,
    owner_reader: CredentialOwnerReader,
    unregister_fn: Callable[[Mapping[str, str], bool], list[str]] | None,
) -> tuple[list[dict[str, str]], list[str], bool]:
    """Delete everything but what goes once the service lock is released.

    Returns the credential results, the client results, and whether one failed.
    """
    steps = _steps(plan)
    _run_steps(plan, steps, "data", outcome)
    creds, cred_failed = _delete_credentials(
        plan.credential_targets,
        keep_credentials=namespace.keep_credentials,
        dry_run=False,
        deleter=deleter,
        owner_reader=owner_reader,
    )
    unregistered: list[str] = []
    if namespace.unregister:
        run_unreg = unregister_fn or _run_unregister_quietly
        unregistered = run_unreg(environ, namespace.json)
    if cred_failed or outcome.failed:
        steps = _steps(plan, failed=True)
    _run_steps(plan, steps, "settings", outcome)
    failed = cred_failed or any(entry.endswith(":FAIL") for entry in unregistered)
    return creds, unregistered, failed


def _run_report(
    plan: _PurgePlan,
    outcome: _Outcome,
    *,
    daemon_status: str,
    credentials: list[dict[str, str]],
    unregistered: list[str],
    other_failure: bool,
) -> tuple[int, PurgeReport]:
    """Look once more at what is there, and report the run."""
    remaining = _paths(
        [step for step in _shown(_steps(plan)) if step.action == "delete" or step.counts]
    )
    failed = [*outcome.unreachable, *outcome.failed]
    verified_clean = not (failed or other_failure or remaining)
    report = PurgeReport(
        dry_run=False,
        verified_clean=verified_clean,
        models_preserved=plan.models_preserved,
        daemon_status=daemon_status,
        removed_paths=_paths(_shown(outcome.removed)),
        skipped_paths=_paths(outcome.kept),
        failed_paths=_paths(failed),
        credentials=credentials,
        unregistered_clients=unregistered,
        remaining=remaining,
        out_of_scope=list(_OUT_OF_SCOPE_NOTES),
        kept_for_documents=_kept_reasons(plan, outcome.kept),
        notes=_notes([*outcome.kept, *failed]),
        unreachable=_paths(outcome.unreachable),
    )
    return (EXIT_OK if verified_clean else EXIT_ERROR), report


def run_purge(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stop_daemon_fn: Callable[[Mapping[str, str]], str] = _default_stop_daemon,
    credential_deleter: CredentialDeleter | None = None,
    credential_owner_reader: CredentialOwnerReader | None = None,
    unregister_fn: Callable[[Mapping[str, str], bool], list[str]] | None = None,
) -> tuple[int, PurgeReport | None]:
    """Execute or dry-run `cortex purge` and return `(exit_code, report)`."""
    namespace = build_parser().parse_args(argv)
    values = dict(os.environ if environ is None else environ)
    deleter: CredentialDeleter = credential_deleter or WindowsCredentialDeleter()
    owner_reader: CredentialOwnerReader = credential_owner_reader or WindowsCredentialOwnerReader()
    if not _can_ask(namespace):
        return EXIT_INVALID_INPUT, None

    plan = _plan_or_refuse(namespace, values)
    if plan is None:
        return EXIT_INVALID_INPUT, None
    answered = _preview_or_confirm(namespace, plan, deleter, owner_reader)
    if answered is not None:
        return answered

    # What the service removes on its way out was still deleted by this run.
    service = DaemonPaths.from_environ(values)
    present = [path for path in (service.lock, service.token) if os.path.lexists(path)]
    daemon_status = stop_daemon_fn(values)
    if daemon_status == "stopped":
        sys.stderr.write(_CLOSE_TOOLS_NOTICE)
    _close_cortex_log_handlers()

    # An open AI tool starts a new service as soon as its lock is free, so the
    # lock is held from here until everything else is deleted.
    holds_lock = _can_hold_service_lock(plan)
    folder_existed = holds_lock and service.directory.is_dir()
    lock_existed = holds_lock and service.lock.exists()
    service_lock = filelock.FileLock(str(service.lock), timeout=0)
    if holds_lock and (code := _take_service_lock(service, service_lock)) is not None:
        return code, None

    outcome = _Outcome()
    try:
        # What the settings say and what is on disk can have changed by now.
        plan = _plan_or_refuse(namespace, values)
        if plan is None:
            return EXIT_INVALID_INPUT, None
        held_locks = _probe_active_locks(
            [path for path in plan.lock_files if not (holds_lock and path == service.lock)]
        )
        if held_locks:
            downloading = any(Path(path).name == _SECTION_LOCK_NAME for path in held_locks)
            wait = ", or wait until the download of Confluence pages ends" if downloading else ""
            sys.stderr.write(
                f"Cortex purge blocked by active lock(s): {', '.join(held_locks)}\n"
                f"Close your AI tools{wait}, then try again.\n"
            )
            return EXIT_LOCKED, None
        credentials, unregistered, other_failure = _delete_everything(
            namespace, plan, values, outcome, deleter, owner_reader, unregister_fn
        )
    finally:
        if holds_lock:
            service_lock.release()

    # The folder of the service lock and the data home go once the lock is free.
    _run_steps(plan, _steps(plan), "service", outcome)
    if holds_lock:
        # What was made only to hold the lock is not something the user had.
        made = {
            path
            for path, existed in (
                (service.directory, folder_existed),
                (service.lock, lock_existed),
            )
            if not existed
        }
        outcome.removed = [step for step in outcome.removed if step.path not in made]
    listed = {step.path for step in outcome.removed}
    outcome.removed.extend(
        _Step(path, "delete", "service")
        for path in present
        if path not in listed and not os.path.lexists(path)
    )
    return _run_report(
        plan,
        outcome,
        daemon_status=daemon_status,
        credentials=credentials,
        unregistered=unregistered,
        other_failure=other_failure,
    )


def main(argv: Sequence[str] | None = None, *, prog: str | None = None) -> int:
    """CLI entrypoint for `cortex purge`."""
    del prog
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    code, report = run_purge(raw_argv)
    if report is not None:
        if "--json" in raw_argv:
            sys.stdout.write(report.model_dump_json(indent=2) + "\n")
        else:
            _render_text_report(report)
    return code


__all__ = ["PurgeReport", "build_parser", "main", "run_purge"]
