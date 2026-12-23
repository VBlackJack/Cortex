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
import io
import logging
import os
import stat
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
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
from folder_guard import foreign_entries, own_paths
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
    extra_data_paths: tuple[Path, ...]
    config_dir: Path | None
    extra_config_paths: tuple[Path, ...]
    lock_files: tuple[Path, ...]
    credential_targets: tuple[str, ...]
    system_guards: tuple[Path, ...]
    kb_guards: tuple[Path, ...]
    # The documents folders as written, to name the one that protects a path.
    documents: tuple[str, ...]
    # Where the settings put files of Cortex: never taken for someone else's.
    own_paths: tuple[str, ...]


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
        if current.exists() or _is_reparse_or_symlink(current):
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


def _collect_guards(
    environ: Mapping[str, str],
    raw_user_config: Mapping[str, Any],
) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[str, ...]]:
    system_raw: list[Path] = [Path.home()]
    for key in ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        raw = environ.get(key)
        if raw and raw.strip():
            system_raw.append(Path(raw.strip()))
    kb_raw: list[Path] = []
    kb_cfg = raw_user_config.get("kb_path")
    if isinstance(kb_cfg, str) and kb_cfg.strip():
        kb_raw.append(Path(kb_cfg.strip()))
    kb_env = (environ.get("CORTEX_KB_PATH") or "").strip().strip('"')
    if kb_env:
        kb_raw.append(Path(kb_env))
    roots = raw_user_config.get("section_roots")
    if isinstance(roots, Mapping):
        for value in roots.values():
            if isinstance(value, str) and value.strip():
                kb_raw.append(Path(value.strip()))
    return (
        _deduplicate_paths([_normalize_path(p) for p in system_raw]),
        _deduplicate_paths([_normalize_path(p) for p in kb_raw]),
        tuple(str(p) for p in kb_raw),
    )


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


def _resolve_custom_chroma_and_lexical(
    raw_user_config: Mapping[str, Any],
    data_home: Path,
) -> list[Path]:
    # The runtime never reads a chroma path from the environment, so neither does purge.
    raw_chroma = raw_user_config.get("chroma_path")
    if not isinstance(raw_chroma, str) or not raw_chroma.strip():
        return []
    chroma_path = Path(raw_chroma.strip())
    norm_chroma = _normalize_path(chroma_path)
    norm_home = _normalize_path(data_home)
    if _is_relative_to(norm_chroma, norm_home) and norm_chroma != _normalize_path(
        data_home / _MODEL_CACHE_DIRNAME
    ):
        return []
    paths = [chroma_path]
    parent = chroma_path.parent
    for suffix in ("lexical.db", "lexical.db-wal", "lexical.db-shm"):
        candidate = parent / suffix
        if candidate.exists() or _is_reparse_or_symlink(candidate):
            paths.append(candidate)
    return paths


def _resolve_ingestion_root(
    environ: Mapping[str, str],
    raw_ingestion: Mapping[str, Any],
    data_home: Path,
) -> Path | None:
    raw = environ.get("CORTEX_INGESTION_DATA_ROOT") or raw_ingestion.get("data_root")
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw.strip())
    if _is_relative_to(_normalize_path(candidate), _normalize_path(data_home)):
        return None
    return candidate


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
    ingestion_file = _ingestion_config_file(environ)
    raw_ingestion = _read_toml_mapping(ingestion_file)

    data_home = local_data_home(environ)
    models_dir = data_home / _MODEL_CACHE_DIRNAME
    models_present = models_dir.exists() or _is_reparse_or_symlink(models_dir)
    models_preserved = (not include_models) and models_present
    system_guards, kb_guards, documents = _collect_guards(environ, raw_user)
    own = tuple(own_paths(environ, raw_user, raw_ingestion))

    extra_data = _resolve_custom_chroma_and_lexical(raw_user, data_home)
    env_lock = (environ.get("CORTEX_WRITE_LOCK_PATH") or "").strip().strip('"')
    raw_lock = env_lock or raw_user.get("write_lock_path")
    write_lock = (
        Path(raw_lock.strip())
        if isinstance(raw_lock, str) and raw_lock.strip()
        else data_home / "chroma_db.write.lock"
    )
    if not _is_relative_to(_normalize_path(write_lock), _normalize_path(data_home)):
        extra_data.append(write_lock)

    ingestion_root = _resolve_ingestion_root(environ, raw_ingestion, data_home)
    if ingestion_root is not None:
        extra_data.append(ingestion_root)
    if data_home.name.casefold() == "cortex":
        # A file of Cortex inside a folder it keeps is deleted on its own.
        extra_data.extend(foreign_entries(data_home, own)[1])

    if not _is_windows():
        xdg_runtime = environ.get("XDG_RUNTIME_DIR")
        if xdg_runtime and xdg_runtime.strip():
            extra_data.append(Path(xdg_runtime.strip()) / "cortex")

    config_dir: Path | None = None
    extra_config: list[Path] = []
    if not keep_config:
        cfg_parent = cfg_file.parent
        if cfg_parent.name.casefold() == "cortex":
            config_dir = cfg_parent
        for custom_cfg in (confluence_file, ingestion_file):
            if config_dir is None or not _is_relative_to(
                _normalize_path(custom_cfg), _normalize_path(config_dir)
            ):
                for sibling in (
                    custom_cfg,
                    custom_cfg.with_name(custom_cfg.name + ".bak"),
                    custom_cfg.with_name(custom_cfg.name + ".mutation.lock"),
                ):
                    if sibling.exists() or _is_reparse_or_symlink(sibling):
                        extra_config.append(sibling)

    effective_ingestion = ingestion_root or (data_home / _INGESTION_DIRNAME)
    lock_candidates = _deduplicate_paths(
        [
            write_lock,
            effective_ingestion / "doc" / "sync.lock",
            data_home / "metrics" / "usage.jsonl.lock",
            DaemonPaths.from_environ(environ).lock,
            cfg_file.with_name(cfg_file.name + ".mutation.lock"),
            confluence_file.with_name(confluence_file.name + ".mutation.lock"),
        ]
    )
    return _PurgePlan(
        data_home=data_home,
        models_dir=models_dir,
        models_preserved=models_preserved,
        extra_data_paths=_deduplicate_paths(extra_data),
        config_dir=config_dir,
        extra_config_paths=_deduplicate_paths(extra_config),
        lock_files=lock_candidates,
        credential_targets=_collect_credential_targets(environ, raw_confluence),
        system_guards=system_guards,
        kb_guards=kb_guards,
        documents=documents,
        own_paths=own,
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
    if not (target.exists() or _is_reparse_or_symlink(target)):
        return "absent", None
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


def _data_home_refused(
    data_home: Path, system_guards: Sequence[Path], kb_guards: Sequence[Path]
) -> bool:
    """True when the data home is kept as a whole, with everything in it."""
    if data_home.name.casefold() != "cortex":
        return True
    if not (data_home.exists() or _is_reparse_or_symlink(data_home)):
        return False
    return not _is_safe_removable_path(data_home, system_guards, kb_guards)


def _clean_data_home(
    data_home: Path,
    *,
    own: Sequence[str],
    include_models: bool,
    system_guards: Sequence[Path],
    kb_guards: Sequence[Path],
    removed: list[str],
    skipped: list[str],
    failed: list[str],
) -> None:
    if _data_home_refused(data_home, system_guards, kb_guards):
        skipped.append(str(data_home))
        return
    if not data_home.exists():
        return
    foreign = foreign_entries(data_home, own)[0]
    delete_models = _deletes_whole_data_home(data_home, include_models=include_models)
    for child in sorted(data_home.iterdir()):
        # The folder of the service lock goes last, once the lock is released.
        if child.name == DAEMON_DIRECTORY_NAME:
            continue
        if child.name == _MODEL_CACHE_DIRNAME and not delete_models:
            continue
        if child in foreign:
            skipped.append(str(child))
            continue
        if delete_models and _is_reparse_or_symlink(child):
            # The whole folder goes: the link is removed, its target is not entered.
            try:
                _unlink_reparse_target(child)
            except OSError:
                failed.append(str(child))
            else:
                removed.append(str(child))
            continue
        status, _reason = _safe_delete_path(child, system_guards, kb_guards)
        if status == "removed":
            removed.append(str(child))
        elif status == "skipped":
            skipped.append(str(child))
        elif status == "failed":
            failed.append(str(child))


def _deletes_whole_data_home(data_home: Path, *, include_models: bool) -> bool:
    models = data_home / _MODEL_CACHE_DIRNAME
    return include_models or not (models.exists() or _is_reparse_or_symlink(models))


def _remove_service_folder(
    data_home: Path,
    *,
    existed: bool,
    include_models: bool,
    system_guards: Sequence[Path],
    kb_guards: Sequence[Path],
    removed: list[str],
    skipped: list[str],
    failed: list[str],
) -> None:
    """Delete the folder of the released lock, then the data home once it is empty."""
    whole = _deletes_whole_data_home(data_home, include_models=include_models)
    folder = data_home / DAEMON_DIRECTORY_NAME
    status, _reason = _safe_delete_path(folder, system_guards, kb_guards)
    # A folder made only to hold the lock is not something the user had.
    if existed and status == "removed":
        removed.append(str(folder))
    elif status == "skipped":
        skipped.append(str(folder))
    elif status == "failed":
        failed.append(str(folder))
    try:
        if data_home.exists() and not any(data_home.iterdir()):
            data_home.rmdir()
            if whole:
                removed[:] = [item for item in removed if Path(item).parent != data_home]
            removed.append(str(data_home))
    except OSError:
        failed.append(str(data_home))


def _can_hold_service_lock(plan: _PurgePlan) -> bool:
    """True when the data home is there and purge is about to delete its content."""
    return (
        plan.data_home.name.casefold() == "cortex"
        and plan.data_home.is_dir()
        and _is_safe_removable_path(plan.data_home, plan.system_guards, plan.kb_guards)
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
    held: list[str] = []
    for lock_path in lock_files:
        if not lock_path.exists():
            continue
        lock = filelock.FileLock(str(lock_path), timeout=0)
        try:
            with lock.acquire(timeout=0):
                pass
        except filelock.Timeout:
            held.append(str(lock_path))
        except OSError:
            held.append(str(lock_path))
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
    return f"  {path}" if folder is None else f"  {path}   (your documents folder is {folder})"


def _settings_targets(plan: _PurgePlan) -> tuple[Path, ...]:
    """The settings files and folder, in the order they are deleted."""
    config_dirs = () if plan.config_dir is None else (plan.config_dir,)
    return (*plan.extra_config_paths, *config_dirs)


def _kept_reasons(plan: _PurgePlan, skipped: Sequence[str]) -> dict[str, str]:
    """Name the documents folder beside each path it makes purge keep."""
    # The settings stay because the data home stays, so they share its reason.
    home_folder = _documents_reason(plan.data_home, plan.documents)
    settings = {str(path) for path in _settings_targets(plan)}
    reasons: dict[str, str] = {}
    for path in skipped:
        folder = _documents_reason(Path(path), plan.documents)
        if folder is None and path in settings:
            folder = home_folder
        if folder is not None:
            reasons[path] = folder
    return reasons


def _render_plan(preview: PurgeReport, plan: _PurgePlan, *, unregister: bool) -> None:
    """List, before the question, everything the answer would delete."""
    lines = ["Cortex purge will delete:"]
    settings_dir = None if plan.config_dir is None else str(plan.config_dir)
    settings_files = {str(path) for path in plan.extra_config_paths}
    for path in preview.removed_paths:
        is_settings = path == settings_dir or path in settings_files
        lines.append(f"  {path}   (settings)" if is_settings else f"  {path}")
    for entry in preview.credentials:
        if entry["status"] == "would_delete":
            lines.append(f"  Stored Confluence token, if any: {entry['target']}")
    if unregister:
        lines.append("  The Cortex entry of your AI tools")
    if len(lines) == 1:
        lines.append("  nothing: no Cortex data was found")
    if preview.skipped_paths:
        lines.append("It will keep:")
        lines.extend(_kept_line(preview, path) for path in preview.skipped_paths)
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
    include_models: bool,
    keep_credentials: bool,
    deleter: CredentialDeleter,
    owner_reader: CredentialOwnerReader,
) -> PurgeReport:
    planned_remove: list[str] = []
    planned_skip: list[str] = []
    data_home_targets: list[Path] = []
    home_kept = _data_home_refused(plan.data_home, plan.system_guards, plan.kb_guards)
    if home_kept:
        planned_skip.append(str(plan.data_home))
    elif plan.data_home.exists():
        foreign = foreign_entries(plan.data_home, plan.own_paths)[0]
        if plan.models_preserved or foreign:
            for child in sorted(plan.data_home.iterdir()):
                if plan.models_preserved and child.name == _MODEL_CACHE_DIRNAME:
                    continue
                if child in foreign:
                    planned_skip.append(str(child))
                else:
                    data_home_targets.append(child)
            if plan.models_preserved:
                planned_skip.append(str(plan.models_dir))
        else:
            data_home_targets.append(plan.data_home)
    settings = _settings_targets(plan)
    for candidate in (*data_home_targets, *plan.extra_data_paths, *settings):
        if not (candidate.exists() or _is_reparse_or_symlink(candidate)):
            continue
        if not (home_kept and candidate in settings) and _is_safe_removable_path(
            candidate, plan.system_guards, plan.kb_guards
        ):
            planned_remove.append(str(candidate))
        else:
            planned_skip.append(str(candidate))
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
        removed_paths=planned_remove,
        skipped_paths=planned_skip,
        failed_paths=[],
        credentials=creds,
        unregistered_clients=[],
        remaining=planned_remove,
        out_of_scope=list(_OUT_OF_SCOPE_NOTES),
        kept_for_documents=_kept_reasons(plan, planned_skip),
    )


def _remaining_targets(plan: _PurgePlan, *, include_models: bool) -> list[str]:
    leftovers: list[str] = []
    if plan.data_home.exists():
        refused = _data_home_refused(plan.data_home, plan.system_guards, plan.kb_guards)
        preserved = plan.models_preserved and not include_models
        foreign = [] if refused else foreign_entries(plan.data_home, plan.own_paths)[0]
        if refused or not (preserved or foreign):
            leftovers.append(str(plan.data_home))
        else:
            leftovers.extend(
                str(child)
                for child in sorted(plan.data_home.iterdir())
                if not (preserved and child.name == _MODEL_CACHE_DIRNAME)
            )
    for item in (*plan.extra_data_paths, *plan.extra_config_paths):
        if item.exists() or _is_reparse_or_symlink(item):
            leftovers.append(str(item))
    if plan.config_dir is not None and (
        plan.config_dir.exists() or _is_reparse_or_symlink(plan.config_dir)
    ):
        leftovers.append(str(plan.config_dir))
    return leftovers


def _render_text_report(report: PurgeReport) -> None:
    kept = list(report.skipped_paths)
    came_back: list[str] = []
    could_not = list(report.failed_paths)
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
            if path not in could_not
            and any(_is_relative_to(Path(path), Path(gone)) for gone in report.removed_paths)
        ]
        kept.extend(
            path
            for path in report.remaining
            if path not in kept and path not in could_not and path not in came_back
        )
    for label, entries in (
        (deleted_label, report.removed_paths),
        (_CAME_BACK_LABEL, came_back),
        ("Kept:", kept),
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


def _delete_targets(
    targets: Sequence[Path],
    plan: _PurgePlan,
    removed: list[str],
    skipped: list[str],
    failed: list[str],
) -> None:
    """Delete each target in order and record what happened to it."""
    for target in targets:
        status, _reason = _safe_delete_path(target, plan.system_guards, plan.kb_guards)
        if status == "removed":
            removed.append(str(target))
        elif status == "skipped":
            skipped.append(str(target))
        elif status == "failed":
            failed.append(str(target))


def _delete_settings(
    plan: _PurgePlan,
    removed: list[str],
    skipped: list[str],
    failed: list[str],
    *,
    credentials_failed: bool,
) -> None:
    """Delete the settings last, and only when the next run will not need them.

    They name the documents folder that keeps the data home, and after a failure
    they say what is left to delete.
    """
    targets = _settings_targets(plan)
    if str(plan.data_home) in skipped:
        skipped.extend(
            str(path) for path in targets if path.exists() or _is_reparse_or_symlink(path)
        )
    elif not failed and not credentials_failed:
        _delete_targets(targets, plan, removed, skipped, failed)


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
        include_models=namespace.include_models,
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
    folder_existed = service.directory.is_dir()
    service_lock = filelock.FileLock(str(service.lock), timeout=0)
    if holds_lock and not _take_service_lock(service, service_lock):
        return EXIT_LOCKED, None

    removed: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []
    try:
        held_locks = _probe_active_locks(
            [path for path in plan.lock_files if not (holds_lock and path == service.lock)]
        )
        if held_locks:
            sys.stderr.write(
                f"Cortex purge blocked by active lock(s): {', '.join(held_locks)}\n"
            )
            return EXIT_LOCKED, None

        _clean_data_home(
            plan.data_home,
            own=plan.own_paths,
            include_models=namespace.include_models,
            system_guards=plan.system_guards,
            kb_guards=plan.kb_guards,
            removed=removed,
            skipped=skipped,
            failed=failed,
        )
        _delete_targets(plan.extra_data_paths, plan, removed, skipped, failed)

        creds, cred_failed = _delete_credentials(
            plan.credential_targets,
            keep_credentials=namespace.keep_credentials,
            dry_run=False,
            deleter=deleter,
            owner_reader=owner_reader,
        )

        unregistered: list[str] = []
        unregister_failed = False
        if namespace.unregister:
            run_unreg = unregister_fn or _run_unregister_quietly
            unregistered = run_unreg(values, namespace.json)
            unregister_failed = any(entry.endswith(":FAIL") for entry in unregistered)

        _delete_settings(plan, removed, skipped, failed, credentials_failed=cred_failed)
    finally:
        if holds_lock:
            service_lock.release()

    if holds_lock:
        _remove_service_folder(
            plan.data_home,
            existed=folder_existed,
            include_models=namespace.include_models,
            system_guards=plan.system_guards,
            kb_guards=plan.kb_guards,
            removed=removed,
            skipped=skipped,
            failed=failed,
        )

    remaining = _remaining_targets(plan, include_models=namespace.include_models)
    verified_clean = not (failed or cred_failed or unregister_failed or remaining)
    report = PurgeReport(
        dry_run=False,
        verified_clean=verified_clean,
        models_preserved=plan.models_preserved,
        daemon_status=daemon_status,
        removed_paths=removed,
        skipped_paths=skipped,
        failed_paths=failed,
        credentials=creds,
        unregistered_clients=unregistered,
        remaining=remaining,
        out_of_scope=list(_OUT_OF_SCOPE_NOTES),
        kept_for_documents=_kept_reasons(plan, skipped),
    )
    return (EXIT_OK if verified_clean else EXIT_ERROR), report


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
