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
    Place,
    cortex_entries,
    emptied,
    is_link,
    link_target,
    made_by_cortex,
    named_folders,
    own_places,
    place_key,
    place_state,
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
_REASON_NOT_CORTEX = "it is not a folder named Cortex"
_REASON_MODELS = "inside the kept models folder"
_REASON_SETTINGS_NEEDED = (
    "still needed; to finish: resolve the other lines, then run purge again"
)
_REPARSE_POINT_FLAG = 0x400
_CRED_STATUS_FOREIGN_OWNER = "skipped_foreign_owner"
_CRED_STATUS_OWNER_UNVERIFIED = "skipped_owner_unverified"
_CONFIRM_TOKEN = "purge"
# A relay probes the service lock for an instant; only a running service keeps it.
_SERVICE_LOCK_WAIT_SECONDS = 1.0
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
    "failed": "could not be deleted",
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
    # Settings files that a variable names, with what is written beside them.
    extra_config_paths: tuple[Path, ...]
    lock_files: tuple[Path, ...]
    credential_targets: tuple[str, ...]
    system_guards: tuple[Path, ...]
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
    resolved = Path(os.path.abspath(path))
    try:
        resolved = resolved.resolve(strict=False)
    except OSError:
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


def _has_reparse_ancestor(path: Path) -> bool:
    candidate = Path(os.path.abspath(path))
    for current in (candidate, *candidate.parents):
        if current == current.parent:
            break
        if _is_reparse_or_symlink(current):
            return True
    return False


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
) -> bool:
    if _has_reparse_ancestor(candidate):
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


def _extra_config_paths(environ: Mapping[str, str]) -> list[Path]:
    """List the settings files that a variable names, wherever they are."""
    paths: list[Path] = []
    if environ.get("CORTEX_CONFLUENCE_CONFIG_PATH", "").strip():
        custom = _confluence_config_file(environ)
        paths.append(custom)
        if custom.is_absolute():
            paths.append(custom.with_name(custom.name + ".bak"))
            paths.append(custom.with_name(custom.name + ".mutation.lock"))
    # No program writes a copy or a lock beside the settings of the pages.
    if environ.get("CORTEX_INGESTION_CONFIG_PATH", "").strip():
        paths.append(_ingestion_config_file(environ))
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
    ingestion_root = next(
        (Path(place.path) for place in places if place.kind == "ingestion"),
        data_home / _INGESTION_DIRNAME,
    )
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
        ingestion_root / _INGESTION_SOURCE_DIRNAME / "sync.lock",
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
        extra_config_paths=() if keep_config else tuple(_extra_config_paths(environ)),
        lock_files=_deduplicate_paths([path for path in locks if path.is_absolute()]),
        credential_targets=_collect_credential_targets(environ, raw_confluence),
        system_guards=_system_guards(environ),
        documents=tuple(folder for folder in named_folders(cfg_file, environ) if folder),
    )


def _unlink_reparse_target(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        path.rmdir()


def _delete_tree_no_follow(directory: Path) -> None:
    for child in list(directory.iterdir()):
        if _is_reparse_or_symlink(child):
            _unlink_reparse_target(child)
        elif child.is_dir():
            _delete_tree_no_follow(child)
        else:
            child.unlink()
    directory.rmdir()


def _safe_delete_path(
    target: Path,
    system_guards: Sequence[Path],
    kb_guards: Sequence[Path],
) -> tuple[str, str | None]:
    """Delete one validated target without descending into symlinks or junctions.

    Returns ("removed" | "absent" | "skipped" | "failed", reason_or_none).
    """
    try:
        os.lstat(target)
    except (FileNotFoundError, NotADirectoryError):
        return "absent", None
    except OSError as exc:
        return "failed", str(exc)
    if not _is_safe_removable_path(target, system_guards, kb_guards):
        return "skipped", "refused by protected-path or reparse-point safety check"
    try:
        if _is_reparse_or_symlink(target):
            _unlink_reparse_target(target)
        elif target.is_dir():
            _delete_tree_no_follow(target)
        else:
            target.unlink()
    except OSError as exc:
        return "failed", str(exc)
    return "removed", None


def _remove_empty_folder(
    folder: Path,
    system_guards: Sequence[Path],
    kb_guards: Sequence[Path],
) -> str:
    """Remove a folder that the plan expects to be empty, and only if it is."""
    if not _is_safe_removable_path(folder, system_guards, kb_guards):
        return "skipped"
    try:
        os.rmdir(folder)
    except FileNotFoundError:
        return "absent"
    except OSError as exc:
        # Something came or stayed there: the last look of the run names it.
        not_empty = exc.errno == errno.ENOTEMPTY
        if not_empty or getattr(exc, "winerror", None) == _WINDOWS_FOLDER_NOT_EMPTY:
            return "absent"
        return "failed"
    return "removed"


def _remove_link(link: Path) -> str:
    """Remove a link without entering what it points to."""
    if _has_reparse_ancestor(link.parent) or not is_link(link):
        return "skipped"
    try:
        _unlink_reparse_target(link)
    except OSError:
        return "failed"
    return "removed"


def _within(path: Path, folder: Path) -> bool:
    key = place_key(path)
    root = place_key(folder)
    return key == root or key.startswith(root.rstrip(os.sep) + os.sep)


def _top_entry(plan: _PurgePlan, path: Path) -> str | None:
    """Name the entry of the data home that holds `path`, when one does."""
    key = place_key(path)
    home = place_key(plan.data_home).rstrip(os.sep) + os.sep
    return key[len(home) :].split(os.sep)[0] if key.startswith(home) else None


def _is_kept_models(plan: _PurgePlan, name: str | None) -> bool:
    return plan.models_preserved and name == os.path.normcase(_MODEL_CACHE_DIRNAME)


def _follows_an_entry(plan: _PurgePlan, path: Path) -> bool:
    """True when the step of an entry of the data home already answers for `path`."""
    top = _top_entry(plan, path)
    return top is not None and made_by_cortex(top)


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
    return _is_safe_removable_path(path, plan.system_guards, _guards_for(plan, path))


def _is_protected_folder(plan: _PurgePlan, folder: Path) -> bool:
    """True for a drive root, or a system folder or what holds one."""
    candidate = _normalize_path(folder)
    return candidate == candidate.parent or any(
        candidate == guard or _is_relative_to(guard, candidate)
        for guard in plan.system_guards
    )


def _finish(setting: str, first: str = "") -> str:
    ways = [first] if first else []
    ways.append("delete it yourself")
    if setting:
        ways.append(f"remove {setting}")
    return f"to finish: {', or '.join(ways)}, then run purge again"


def _kept(path: Path, why: str, setting: str = "", *, first: str = "") -> _Step:
    """A path of Cortex that stays: it counts and it keeps the settings."""
    reason = "; ".join(part for part in (why, _finish(setting, first)) if part)
    return _Step(path, "keep", reason=reason, blocks=True)


def _lost(path: Path, why: str = "", setting: str = "", *, relative: bool = False) -> _Step:
    """A path nobody can look at."""
    advice = _finish(setting, "" if relative else "reconnect it")
    reason = "; ".join(part for part in (why, advice) if part)
    return _Step(path, "unreachable", reason=reason, blocks=True)


def _link_step(link: Path, setting: str = "") -> _Step:
    """Decide for a link under a name of Cortex: its target tells."""
    target = link_target(link) or "an unknown place"
    state = place_state(link)
    if state == "present":
        return _kept(link, f"a link, its content is still in {target}", setting)
    if state == "unreachable":
        return _lost(link, f"a link to {target}", setting)
    return _Step(link, "delete", how="link")


def _home_verdict(plan: _PurgePlan) -> tuple[_Step | None, bool]:
    """Return the step for the data home as a whole, and whether to walk into it."""
    home = plan.data_home
    if is_link(home):
        return replace(_link_step(home), group="service"), False
    state = place_state(home)
    if state == "absent":
        return None, False
    if home.name.casefold() != "cortex":
        return _kept(home, _REASON_NOT_CORTEX), False
    if state == "unreachable":
        return _lost(home), False
    if not _is_removable(plan, home):
        if _documents_reason(home, _applicable_documents(plan, home)) is not None:
            return _kept(home, "", first="move your documents folder out of it"), False
        return _kept(home, _REASON_THROUGH_LINK), False
    try:
        os.listdir(home)
    except OSError:
        return _lost(home), False
    return None, True


def _home_steps(plan: _PurgePlan) -> tuple[list[_Step], list[Path]]:
    """Return the steps for the entries of Cortex, and the entries that are not."""
    steps: list[_Step] = []
    foreign: list[Path] = []
    service = os.path.normcase(DAEMON_DIRECTORY_NAME)
    models = os.path.normcase(_MODEL_CACHE_DIRNAME)
    for name in sorted(os.listdir(plan.data_home)):
        child = plan.data_home / name
        folded = os.path.normcase(name)
        if _is_kept_models(plan, folded):
            steps.append(_Step(child, "keep", counts=False))
        elif not made_by_cortex(name):
            foreign.append(child)
        else:
            if not is_link(child):
                step = _Step(child, "delete")
            elif folded == models:
                step = _Step(child, "delete", how="link")
            else:
                step = _link_step(child)
            steps.append(replace(step, group="service") if folded == service else step)
    return steps, foreign


def _refusal(plan: _PurgePlan, place: Place, folder: Path) -> str:
    """Say why nothing in a named folder is deleted, or return an empty text."""
    if place.kind in ("lock", "runtime"):
        return ""
    named = folder / place.index_name if place.kind == "beside" else folder
    if _is_protected_folder(plan, named):
        return _REASON_PROTECTED
    if place.kind != "beside" and _has_reparse_ancestor(folder):
        target = link_target(folder)
        return _REASON_THROUGH_LINK if target is None else f"a link to {target}"
    return ""


def _held_steps(place: Place, folder: Path, held: Sequence[Path], why: str) -> list[_Step]:
    """Name what stays: the folder a setting names, or each file elsewhere."""
    if not held:
        return []
    paths = [folder] if place.kind in ("index", "ingestion") else held
    return [_kept(path, why, place.setting) for path in paths]


def _entry_steps(
    plan: _PurgePlan, place: Place, walked: bool, places: list[Place]
) -> list[_Step]:
    """Decide for the entries of Cortex in one place.

    A copy of an index found beside it is added to `places`, to be treated as an
    index folder.
    """
    folder = Path(place.path)
    if place.relative:
        return [_lost(folder, _REASON_RELATIVE, place.setting, relative=True)]
    if _within(folder, plan.data_home):
        if not walked:
            return []
        if _is_kept_models(plan, _top_entry(plan, folder)):
            first = "run purge with --include-models"
            return [_kept(folder, _REASON_MODELS, place.setting, first=first)]
        if _follows_an_entry(plan, folder):
            return []
    state = place_state(folder)
    if state != "present":
        # The folder beside an index that cannot be reached says nothing more.
        said = place.kind == "beside" and place_state(folder / place.index_name) == state
        if state == "absent" or said:
            return []
        return [_lost(folder, setting=place.setting)]
    try:
        entries = [
            entry
            for entry in map(Path, cortex_entries(place))
            if not _follows_an_entry(plan, entry)
        ]
    except OSError:
        return [_lost(folder, setting=place.setting)]
    refusal = _refusal(plan, place, folder)
    if refusal:
        return _held_steps(place, folder, entries, refusal)
    steps: list[_Step] = []
    source = folder / _INGESTION_SOURCE_DIRNAME
    if place.kind == "ingestion" and is_link(source):
        step = _link_step(source, place.setting)
        steps.extend([step] if step.action != "delete" else [])
    if place.kind == "beside" and not _within(folder, plan.data_home):
        copies = [entry for entry in entries if entry.is_dir() and not is_link(entry)]
        places.extend(Place(str(copy), "index", place.setting) for copy in copies)
        entries = [entry for entry in entries if entry not in copies]
    held: list[Path] = []
    for entry in entries:
        if _is_removable(plan, entry):
            steps.append(_Step(entry, "delete"))
        else:
            held.append(entry)
    guarded = any(
        _documents_reason(entry, _applicable_documents(plan, entry)) for entry in held
    )
    why = "" if guarded else _REASON_THROUGH_LINK
    return [*steps, *_held_steps(place, folder, held, why)]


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
        if _within(named, plan.data_home):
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


def _left_steps(
    plan: _PurgePlan, places: Sequence[Place], walked: bool, steps: Sequence[_Step]
) -> list[_Step]:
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
        inside = _within(folder, plan.data_home)
        if inside and (
            not walked
            or _follows_an_entry(plan, folder)
            or _is_kept_models(plan, _top_entry(plan, folder))
        ):
            continue
        if _is_protected_folder(plan, folder) or not _holds_unaccounted(folder, accounted):
            continue
        ours = inside or (
            plan.config_dir is not None and _within(folder, plan.config_dir)
        )
        found.append(_Step(folder, "keep", reason=_REASON_FOREIGN, counts=ours))
        accounted.add(key)
    return found


def _data_steps(plan: _PurgePlan) -> list[_Step]:
    """Return the steps for the data home and for the places the settings name."""
    verdict, walked = _home_verdict(plan)
    steps = [] if verdict is None else [verdict]
    foreign: list[Path] = []
    if walked:
        home_steps, foreign = _home_steps(plan)
        steps.extend(home_steps)
    places = list(plan.places)
    # The list grows while it is read, with the copies found beside an index.
    for place in places:
        steps.extend(_entry_steps(plan, place, walked, places))
    gone = _absolute_keys(steps, "delete")
    for folder in _folders_to_empty(plan, places, walked):
        if emptied(folder, gone) and _is_removable(plan, folder):
            steps.append(_Step(folder, "delete", how="empty"))
            gone.add(place_key(folder))
    steps.extend(_left_steps(plan, places, walked, steps))
    if not walked:
        return steps
    accounted = _absolute_keys(steps)
    steps.extend(
        _Step(child, "keep") for child in foreign if not _is_accounted(child, accounted)
    )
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


def _custom_config_steps(plan: _PurgePlan, path: Path, blocked: bool) -> list[_Step]:
    """Decide for a settings file that a variable names outside the settings folder."""
    if not path.is_absolute():
        return [_in_settings(_lost(path, _REASON_RELATIVE, relative=True))]
    state = place_state(path)
    if state == "unreachable":
        return [_in_settings(_lost(path))]
    if state == "absent" or not path.is_file():
        return []
    if blocked:
        return [_needed(path)]
    if not _is_removable(plan, path):
        return [_in_settings(_kept(path, ""))]
    return [_Step(path, "delete", "settings")]


def _settings_folder_steps(
    plan: _PurgePlan, folder: Path, blocked: bool, custom: set[str]
) -> list[_Step]:
    state = place_state(folder)
    if state == "unreachable":
        return [_in_settings(_lost(folder))]
    if state == "absent" and not is_link(folder):
        return []
    if blocked:
        return [_needed(folder)]
    if _has_reparse_ancestor(folder):
        return [_in_settings(_kept(folder, _REASON_THROUGH_LINK))]
    try:
        names = os.listdir(folder)
    except OSError:
        return [_in_settings(_lost(folder))]
    ranked = sorted(
        (rank, name)
        for name in names
        if (rank := _settings_rank(name, custom)) is not None
        and not (folder / name).is_dir()
    )
    steps = [
        _Step(folder / name, "delete", "settings")
        if _is_removable(plan, folder / name)
        else _in_settings(_kept(folder / name, ""))
        for _rank, name in ranked
    ]
    if emptied(folder, _absolute_keys(steps, "delete")):
        steps.append(_Step(folder, "delete", "settings", how="empty"))
    elif _holds_unaccounted(folder, _absolute_keys(steps)):
        steps.append(_Step(folder, "keep", "settings", reason=_REASON_FOREIGN))
    return steps


def _settings_steps(plan: _PurgePlan, blocked: bool) -> list[_Step]:
    folder = plan.config_dir
    custom: set[str] = set()
    steps: list[_Step] = []
    for path in plan.extra_config_paths:
        if folder is not None and path.is_absolute() and _within(path, folder):
            custom.add(os.path.normcase(path.name))
        else:
            steps.extend(_custom_config_steps(plan, path, blocked))
    if folder is not None:
        steps.extend(_settings_folder_steps(plan, folder, blocked, custom))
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
        _merged([*data, *_settings_steps(plan, blocked)]),
        key=lambda step: _GROUP_ORDER.index(step.group),
    )


def _shown(steps: Sequence[_Step]) -> list[_Step]:
    """Fold what lies in a deleted folder into that folder."""
    doomed = [_step_key(step.path) + os.sep for step in steps if step.action == "delete"]
    return [
        step
        for step in steps
        if step.action != "delete"
        or not any(_step_key(step.path).startswith(folder) for folder in doomed)
    ]


def _perform(plan: _PurgePlan, step: _Step) -> str:
    if step.how == "link":
        return _remove_link(step.path)
    guards = _guards_for(plan, step.path)
    if step.how == "empty":
        return _remove_empty_folder(step.path, plan.system_guards, guards)
    status, _reason = _safe_delete_path(step.path, plan.system_guards, guards)
    return status


def _run_steps(
    plan: _PurgePlan, steps: Sequence[_Step], group: str, outcome: _Outcome
) -> None:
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
            status = _perform(plan, step)
            if status == "removed":
                outcome.removed.append(step)
            elif status == "skipped":
                outcome.kept.append(step)
            elif status == "failed":
                outcome.failed.append(step)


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
    home_folder = _documents_reason(
        plan.data_home, _applicable_documents(plan, plan.data_home)
    )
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
    """List, before the question, everything the answer would delete."""
    lines = ["Cortex purge will delete:"]
    settings_files = {str(path) for path in plan.extra_config_paths}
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
    if len(lines) == 1:
        lines.append("  nothing: no Cortex data was found")
    for label, entries in (
        ("It will keep:", preview.skipped_paths),
        ("Cannot be reached:", preview.unreachable),
    ):
        if entries:
            lines.append(label)
            lines.extend(_kept_line(preview, path) for path in entries)
    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()


def _confirm_execution() -> bool:
    try:
        answer = input(
            f"Type '{_CONFIRM_TOKEN}' to delete everything listed above: "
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
            if path not in kept and path not in failed and path not in came_back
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


def _take_service_lock(service: DaemonPaths, lock: filelock.BaseFileLock) -> bool:
    """Hold the lock of the service; False, and say so, when it cannot be had."""
    try:
        service.directory.mkdir(parents=True, exist_ok=True)
        lock.acquire(timeout=_SERVICE_LOCK_WAIT_SECONDS)
    except (OSError, filelock.Timeout):
        sys.stderr.write(
            f"Cortex purge blocked by active lock(s): {service.lock}\n"
            "Close your AI tools, then try again.\n"
        )
        return False
    return True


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
    owner_reader: CredentialOwnerReader = (
        credential_owner_reader or WindowsCredentialOwnerReader()
    )
    if not _can_ask(namespace):
        return EXIT_INVALID_INPUT, None

    plan = _plan_or_refuse(namespace, values)
    if plan is None:
        return EXIT_INVALID_INPUT, None
    answered = _preview_or_confirm(namespace, plan, deleter, owner_reader)
    if answered is not None:
        return answered

    daemon_status = stop_daemon_fn(values)
    if daemon_status == "stopped":
        sys.stderr.write(_CLOSE_TOOLS_NOTICE)
    _close_cortex_log_handlers()

    # An open AI tool starts a new service as soon as its lock is free, so the
    # lock is held from here until everything else is deleted.
    service = DaemonPaths.from_environ(values)
    holds_lock = _can_hold_service_lock(plan)
    folder_existed = holds_lock and service.directory.is_dir()
    service_lock = filelock.FileLock(str(service.lock), timeout=0)
    if holds_lock and not _take_service_lock(service, service_lock):
        return EXIT_LOCKED, None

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
            sys.stderr.write(
                f"Cortex purge blocked by active lock(s): {', '.join(held_locks)}\n"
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
    if holds_lock and not folder_existed:
        # A folder made only to hold the lock is not something the user had.
        outcome.removed = [
            step for step in outcome.removed if step.path != service.directory
        ]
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
