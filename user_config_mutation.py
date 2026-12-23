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
"""Atomic compare-and-swap mutation for the Cortex user TOML configuration."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import filelock

from confluence_writer.constants import (
    CONFIG_BACKUP_SUFFIX,
    CONFIG_MUTATION_LOCK_SUFFIX,
    DEFAULT_CONFIG_MUTATION_LOCK_TIMEOUT_SECONDS,
)
from daemon_contract import SERVER_MODES
from user_config import (
    CortexConfigError,
    CortexUserConfig,
    load_user_config,
    new_file_config,
    normalize_section_root,
    render_user_config,
    unreadable_config_error,
)

_LOG = logging.getLogger("cortex.user_config_mutation")
_LOG.addHandler(logging.NullHandler())
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CONFIG_ENV_PREFIX = "CORTEX_"
# A rebuild keeps the damaged bytes beside the file, under a name no later
# change writes again.
INVALID_BACKUP_SUFFIX = ".invalid.bak"
_INVALID_BACKUP_TIME_FORMAT = "%Y%m%dT%H%M%S%fZ"


class UserConfigMutationError(RuntimeError):
    """Raised when a validated user configuration cannot be safely persisted."""


class UserConfigConflictError(UserConfigMutationError):
    """Raised when current bytes no longer match the caller snapshot."""


class UserConfigLockedError(UserConfigMutationError):
    """Raised when another process owns the user configuration mutation lock."""


class UserConfigValidationError(UserConfigMutationError):
    """Raised when canonical TOML does not round-trip to the requested values."""


class UserConfigInvalidBaseError(UserConfigMutationError):
    """Raised when a change needs a valid existing configuration and there is none."""


class UserConfigUnreadableError(UserConfigInvalidBaseError):
    """Raised when a change meets a settings file that cannot be read."""


class UserConfigReadError(CortexConfigError, OSError):
    """The settings file is there and cannot be read.

    It stays an OSError, which is what a caller of the snapshot reader expects
    from a file system failure.
    """


@dataclass(frozen=True)
class UserConfigSnapshot:
    """Exact bytes, raw CAS hash, and configuration validity for one read."""

    present: bool
    content: bytes | None
    content_hash: str | None
    config: CortexUserConfig | None
    error: CortexConfigError | None


@dataclass(frozen=True)
class UserConfigMutationResult:
    """Before and after snapshots plus exact mutation side effects."""

    previous: UserConfigSnapshot
    current: UserConfigSnapshot
    changed: bool
    backup_written: bool
    rebuilt_from_defaults: bool
    # The dated copy of the damaged file, after a rebuild only.
    invalid_backup: Path | None = None


def user_config_mutation_lock_path(path: Path) -> Path:
    """Return the dedicated inter-process mutation lock beside the TOML file."""
    target = Path(path)
    return target.with_name(target.name + CONFIG_MUTATION_LOCK_SUFFIX)


def user_config_backup_path(path: Path) -> Path:
    """Return the exact previous-byte backup path beside the TOML file."""
    target = Path(path)
    return target.with_name(target.name + CONFIG_BACKUP_SUFFIX)


def _invalid_backup_path(target: Path) -> Path:
    stamp = datetime.now(UTC).strftime(_INVALID_BACKUP_TIME_FORMAT)
    return target.with_name(f"{target.name}.{stamp}{INVALID_BACKUP_SUFFIX}")


def _file_environment(environ: Mapping[str, str] | None) -> dict[str, str]:
    values = dict(os.environ if environ is None else environ)
    return {key: value for key, value in values.items() if not key.startswith(_CONFIG_ENV_PREFIX)}


def read_user_config_snapshot(
    path: Path,
    *,
    environ: Mapping[str, str] | None = None,
) -> UserConfigSnapshot:
    """Read raw bytes and resolve file values without runtime Cortex overrides.

    Only a file that is not there is absent. One that cannot be read raises
    CortexConfigError, so that no caller takes it for a file it may create.
    """
    source = Path(path)
    values = _file_environment(environ)
    try:
        content = source.read_bytes()
    except FileNotFoundError:
        return UserConfigSnapshot(
            present=False,
            content=None,
            content_hash=None,
            config=load_user_config(path=source, environ=values),
            error=None,
        )
    except OSError as exc:
        raise UserConfigReadError(str(unreadable_config_error(source, exc))) from exc
    try:
        config = load_user_config(path=source, environ=values)
    except CortexConfigError as exc:
        return UserConfigSnapshot(
            present=True,
            content=content,
            content_hash=hashlib.sha256(content).hexdigest(),
            config=None,
            error=exc,
        )
    return UserConfigSnapshot(
        present=True,
        content=content,
        content_hash=hashlib.sha256(content).hexdigest(),
        config=config,
        error=None,
    )


def _validate_expected_hash(expected_hash: str | None) -> None:
    if expected_hash is not None and not _SHA256.fullmatch(expected_hash):
        raise ValueError("expected_hash must be a lowercase SHA-256 hexadecimal value")


def _validate_timeout(timeout_seconds: float) -> None:
    if not math.isfinite(timeout_seconds) or timeout_seconds < 0.0:
        raise ValueError("timeout_seconds must be a finite non-negative value")


def _validate_kb_path(kb_path: str) -> str:
    normalized = kb_path.strip()
    if not normalized:
        raise ValueError("kb_path must not be empty")
    if '"' in normalized:
        raise ValueError(
            "The documents folder cannot contain a double quote. In cmd.exe, write "
            "the folder without a final backslash."
        )
    # Every program starts in another folder: only a full path names one place.
    if not Path(normalized).is_absolute():
        full = os.path.abspath(os.path.expanduser(normalized))
        raise ValueError(
            f"The documents folder must be a full path. From this terminal, "
            f"'{normalized}' is: {full}"
        )
    return normalized


def _assert_cas(current: bytes | None, expected_hash: str | None) -> None:
    if expected_hash is None:
        if current is not None:
            raise UserConfigConflictError("User configuration appeared after the caller snapshot.")
        return
    if current is None:
        raise UserConfigConflictError("User configuration disappeared after the caller snapshot.")
    if hashlib.sha256(current).hexdigest() != expected_hash:
        raise UserConfigConflictError("User configuration changed after the caller snapshot.")


def _load_defaults(environ: Mapping[str, str]) -> CortexUserConfig:
    with tempfile.TemporaryDirectory(prefix="cortex-user-config-defaults-") as directory:
        return load_user_config(
            path=Path(directory) / "config.toml",
            environ=environ,
        )


def _write_temporary(path: Path, content: bytes, *, suffix: str) -> Path:
    with tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{path.name}.",
        suffix=suffix,
        dir=path.parent,
        delete=False,
    ) as handle:
        temporary_path = Path(handle.name)
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    return temporary_path


def _validate_rendered(
    path: Path,
    requested: CortexUserConfig,
    *,
    environ: Mapping[str, str],
) -> None:
    try:
        reloaded = load_user_config(path=path, environ=environ)
    except CortexConfigError as exc:
        raise UserConfigValidationError("Canonical user TOML could not be reloaded.") from exc
    if reloaded != requested:
        raise UserConfigValidationError(
            "Canonical user TOML did not round-trip to the requested configuration."
        )


def write_user_config_cas(
    path: Path,
    *,
    kb_path: str,
    expected_hash: str | None,
    environ: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_CONFIG_MUTATION_LOCK_TIMEOUT_SECONDS,
) -> UserConfigMutationResult:
    """Create or replace user config when its exact bytes match the caller snapshot."""
    normalized_kb_path = _validate_kb_path(kb_path)
    return _mutate_user_config_cas(
        path,
        lambda base: replace(base, kb_path=normalized_kb_path),
        expected_hash=expected_hash,
        environ=environ,
        timeout_seconds=timeout_seconds,
        rebuild_invalid=True,
    )


def write_section_root_cas(
    path: Path,
    *,
    section: str,
    root: str | None,
    expected_hash: str,
    environ: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_CONFIG_MUTATION_LOCK_TIMEOUT_SECONDS,
) -> UserConfigMutationResult:
    """Mount ``section`` on ``root``, or unmount it when ``root`` is None.

    The existing file must be valid: a mount only makes sense next to the
    kb_path and section list it refers to, so an invalid file is refused with
    UserConfigInvalidBaseError instead of being rebuilt from defaults. A rule
    violation (whole-folder mode, unknown section, relative path) raises
    ValueError before anything is written.
    """

    def transform(base: CortexUserConfig) -> CortexUserConfig:
        roots = dict(base.section_roots)
        if root is None:
            roots.pop(section, None)
        else:
            roots[section] = normalize_section_root(
                section,
                root,
                included_sections=base.included_sections,
                index_whole_folder=base.index_whole_folder,
            )
        return replace(base, section_roots=dict(sorted(roots.items())))

    return _mutate_user_config_cas(
        path,
        transform,
        expected_hash=expected_hash,
        environ=environ,
        timeout_seconds=timeout_seconds,
        rebuild_invalid=False,
    )


def write_section_list_cas(
    path: Path,
    *,
    add: str | None = None,
    remove: str | None = None,
    root: str | None = None,
    expected_hash: str,
    environ: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_CONFIG_MUTATION_LOCK_TIMEOUT_SECONDS,
) -> UserConfigMutationResult:
    """Add one searched section, or remove one together with its mount.

    ``root`` mounts the added section outside the knowledge base. The existing
    file must be valid. Whole-folder mode, an unknown section, the removal of
    the last section and a relative root raise ValueError before anything is
    written.
    """
    if (add is None) == (remove is None):
        raise ValueError("exactly one section must be added or removed")

    def transform(base: CortexUserConfig) -> CortexUserConfig:
        if base.index_whole_folder:
            raise ValueError("The whole documents folder is searched; there is no section list.")
        sections = set(base.included_sections)
        roots = dict(base.section_roots)
        if remove is not None:
            if remove not in sections:
                raise ValueError(f"'{remove}' is not a searched section.")
            sections.remove(remove)
            if not sections:
                raise ValueError("The last searched section cannot be removed.")
            roots.pop(remove, None)
        if add is not None:
            sections.add(add)
            if root is not None:
                roots[add] = normalize_section_root(
                    add,
                    root,
                    included_sections=frozenset(sections),
                    index_whole_folder=False,
                )
        return replace(
            base,
            included_sections=frozenset(sections),
            section_roots=dict(sorted(roots.items())),
        )

    return _mutate_user_config_cas(
        path,
        transform,
        expected_hash=expected_hash,
        environ=environ,
        timeout_seconds=timeout_seconds,
        rebuild_invalid=False,
    )


def write_server_settings_cas(
    path: Path,
    *,
    mode: str | None = None,
    idle_timeout_seconds: int | None = None,
    expected_hash: str,
    environ: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_CONFIG_MUTATION_LOCK_TIMEOUT_SECONDS,
) -> UserConfigMutationResult:
    """Change the ``[server]`` table: the mode, the idle delay, or both.

    The existing file must be valid and record a kb_path, otherwise
    UserConfigInvalidBaseError is raised: serving needs an index to serve. An
    unknown mode or a negative delay raises ValueError before anything is written.
    """
    if mode is None and idle_timeout_seconds is None:
        raise ValueError("at least one [server] value must change")
    if mode is not None and mode not in SERVER_MODES:
        raise ValueError(f"server mode must be one of: {', '.join(SERVER_MODES)}")
    if idle_timeout_seconds is not None and (
        type(idle_timeout_seconds) is not int or idle_timeout_seconds < 0
    ):
        raise ValueError("idle_timeout_seconds must be an integer of zero or more")

    def transform(base: CortexUserConfig) -> CortexUserConfig:
        if base.kb_path is None:
            raise UserConfigInvalidBaseError(
                "User configuration records no kb_path; set it before the server mode."
            )
        updated = base
        if mode is not None:
            updated = replace(updated, server_mode=mode)
        if idle_timeout_seconds is not None:
            updated = replace(updated, server_idle_timeout_seconds=idle_timeout_seconds)
        return updated

    return _mutate_user_config_cas(
        path,
        transform,
        expected_hash=expected_hash,
        environ=environ,
        timeout_seconds=timeout_seconds,
        rebuild_invalid=False,
    )


def _check_section_roots_compatibility(
    section_roots: Mapping[str, str],
    index_whole_folder: bool,
    included_sections: frozenset[str],
) -> None:
    if not section_roots:
        return
    if index_whole_folder:
        mounted = ", ".join(sorted(section_roots))
        raise UserConfigValidationError(
            "Profile sets index_whole_folder = true, which conflicts with mounted "
            f"[section_roots]: {mounted}."
        )
    missing = sorted(sec for sec in section_roots if sec not in included_sections)
    if missing:
        raise UserConfigValidationError(
            "Profile omits mounted [section_roots] section(s) from included_sections: "
            + ", ".join(missing)
        )


def profile_index_whole_folder(
    current: bool,
    requested: bool | None,
    included_sections: Sequence[str] | frozenset[str] | None,
) -> bool:
    """Return the index mode one profile asks for.

    A profile that lists sections without naming a mode means sections mode:
    the list would otherwise be ignored by a whole-folder configuration.
    """
    if requested is not None:
        return requested
    return current if included_sections is None else False


def write_profile_user_settings_cas(
    path: Path,
    *,
    index_whole_folder: bool | None = None,
    included_sections: Sequence[str] | frozenset[str] | None = None,
    excluded_dirs: Sequence[str] | frozenset[str] | None = None,
    exclude_files: Sequence[str] | frozenset[str] | None = None,
    server_mode: str | None = None,
    server_idle_timeout_seconds: int | None = None,
    expected_hash: str,
    environ: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_CONFIG_MUTATION_LOCK_TIMEOUT_SECONDS,
) -> UserConfigMutationResult:
    """Atomically apply non-secret ``[knowledge_base]`` and ``[server]`` profile fields."""
    if server_mode is not None and server_mode not in SERVER_MODES:
        raise ValueError(f"server mode must be one of: {', '.join(SERVER_MODES)}")
    if server_idle_timeout_seconds is not None and (
        type(server_idle_timeout_seconds) is not int or server_idle_timeout_seconds < 0
    ):
        raise ValueError("idle_timeout_seconds must be an integer of zero or more")

    def transform(base: CortexUserConfig) -> CortexUserConfig:
        if base.kb_path is None:
            raise UserConfigInvalidBaseError(
                "User configuration records no kb_path; run `cortex setup` "
                "before applying a profile."
            )
        next_whole = profile_index_whole_folder(
            base.index_whole_folder, index_whole_folder, included_sections
        )
        next_sections = (
            base.included_sections
            if included_sections is None
            else frozenset(included_sections)
        )
        _check_section_roots_compatibility(base.section_roots, next_whole, next_sections)
        next_excluded_dirs = (
            base.excluded_dirs if excluded_dirs is None else frozenset(excluded_dirs)
        )
        next_exclude_files = (
            base.exclude_files if exclude_files is None else frozenset(exclude_files)
        )
        next_mode = base.server_mode if server_mode is None else server_mode
        next_idle = (
            base.server_idle_timeout_seconds
            if server_idle_timeout_seconds is None
            else server_idle_timeout_seconds
        )
        return replace(
            base,
            index_whole_folder=next_whole,
            included_sections=next_sections,
            excluded_dirs=next_excluded_dirs,
            exclude_files=next_exclude_files,
            server_mode=next_mode,
            server_idle_timeout_seconds=next_idle,
        )

    return _mutate_user_config_cas(
        path,
        transform,
        expected_hash=expected_hash,
        environ=environ,
        timeout_seconds=timeout_seconds,
        rebuild_invalid=False,
    )


def _mutate_user_config_cas(
    path: Path,
    transform: Callable[[CortexUserConfig], CortexUserConfig],
    *,
    expected_hash: str | None,
    environ: Mapping[str, str] | None,
    timeout_seconds: float,
    rebuild_invalid: bool,
) -> UserConfigMutationResult:
    """Apply ``transform`` to the current file under the lock, compare-and-swap."""
    _validate_expected_hash(expected_hash)
    _validate_timeout(timeout_seconds)
    values = _file_environment(environ)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = filelock.FileLock(
        user_config_mutation_lock_path(target),
        timeout=timeout_seconds,
    )
    config_temporary: Path | None = None
    backup_temporary: Path | None = None
    try:
        with lock.acquire(timeout=timeout_seconds):
            try:
                previous = read_user_config_snapshot(target, environ=values)
            except CortexConfigError as exc:
                raise UserConfigUnreadableError(str(exc)) from exc
            _assert_cas(previous.content, expected_hash)
            rebuilt_from_defaults = previous.present and previous.config is None
            if previous.config is None and not rebuild_invalid:
                raise UserConfigInvalidBaseError(
                    "User configuration is absent or invalid; fix it before this change."
                )
            base = previous.config or _load_defaults(values)
            if not previous.present:
                # An invalid file being rebuilt is not new: repairing it must
                # never widen the index silently.
                base = new_file_config(base, values)
            requested = transform(base)
            rendered = render_user_config(requested).encode("utf-8")
            if previous.content == rendered:
                return UserConfigMutationResult(
                    previous=previous,
                    current=previous,
                    changed=False,
                    backup_written=False,
                    rebuilt_from_defaults=False,
                )

            config_temporary = _write_temporary(target, rendered, suffix=".tmp")
            _validate_rendered(config_temporary, requested, environ=values)
            backup_written = previous.content is not None
            invalid_backup: Path | None = None
            if rebuilt_from_defaults and previous.content is not None:
                invalid_backup = _invalid_backup_path(target)
                backup_temporary = _write_temporary(
                    invalid_backup,
                    previous.content,
                    suffix=".tmp",
                )
                os.replace(backup_temporary, invalid_backup)
                backup_temporary = None
            if previous.content is not None:
                backup = user_config_backup_path(target)
                backup_temporary = _write_temporary(
                    backup,
                    previous.content,
                    suffix=".tmp",
                )
                os.replace(backup_temporary, backup)
                backup_temporary = None
            os.replace(config_temporary, target)
            config_temporary = None
            try:
                current = read_user_config_snapshot(target, environ=values)
            except CortexConfigError as exc:
                raise UserConfigValidationError(str(exc)) from exc
            if current.content != rendered or current.config != requested:
                raise UserConfigValidationError(
                    "Persisted user TOML did not match the validated temporary file."
                )
            _LOG.info(
                "user_config_committed path=%s operation=%s rebuilt=%s",
                target,
                "create" if previous.content is None else "update",
                rebuilt_from_defaults,
            )
            return UserConfigMutationResult(
                previous=previous,
                current=current,
                changed=True,
                backup_written=backup_written,
                rebuilt_from_defaults=rebuilt_from_defaults,
                invalid_backup=invalid_backup,
            )
    except filelock.Timeout as exc:
        _LOG.warning(
            "user_config_lock_timeout path=%s timeout_s=%s",
            target,
            timeout_seconds,
        )
        raise UserConfigLockedError("Another process is mutating the user configuration.") from exc
    finally:
        for temporary_path in (config_temporary, backup_temporary):
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()


__all__ = [
    "INVALID_BACKUP_SUFFIX",
    "UserConfigConflictError",
    "UserConfigInvalidBaseError",
    "UserConfigLockedError",
    "UserConfigMutationError",
    "UserConfigMutationResult",
    "UserConfigReadError",
    "UserConfigSnapshot",
    "UserConfigUnreadableError",
    "UserConfigValidationError",
    "read_user_config_snapshot",
    "user_config_backup_path",
    "user_config_mutation_lock_path",
    "write_profile_user_settings_cas",
    "write_section_list_cas",
    "write_section_root_cas",
    "write_user_config_cas",
    "write_server_settings_cas",
]
