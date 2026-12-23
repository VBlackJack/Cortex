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
"""Strict per-user configuration loading and atomic initialization."""

from __future__ import annotations

import json
import math
import os
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from daemon_contract import (
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_SERVER_MODE,
    SERVER_MODES,
    ServerMode,
)

SCHEMA_VERSION = 1
DEFAULT_INCLUDED_SECTIONS = frozenset(
    {"knowledge", "operations", "projects", "sources", "_memory", "_drafts"}
)
GENERIC_INCLUDED_SECTIONS = frozenset({"knowledge", "projects", "notes"})
DEFAULT_EXCLUDED_DIRS = frozenset(
    {
        ".datacron",
        "_archive",
        "_trash",
        "_attachments",
        "zzz_Corbeille",
        "_inbox",
        "_journal",
    }
)
# Written into new files only: folders that hold tooling or system data, never
# documents. A file without the key keeps DEFAULT_EXCLUDED_DIRS.
NEW_CONFIG_EXCLUDED_DIRS = DEFAULT_EXCLUDED_DIRS | frozenset(
    {
        "node_modules",
        "venv",
        "site-packages",
        "__pycache__",
        "$RECYCLE.BIN",
        "System Volume Information",
    }
)
# Onboarding variables that express an explicit choice of what to index.
_INDEX_CHOICE_VARIABLES = ("CORTEX_INDEX_MODE", "CORTEX_INDEX_SECTIONS")
DEFAULT_EXCLUDE_FILES = frozenset({"00_INDEX.md"})
DEFAULT_MAX_MARKDOWN_FILE_SIZE_BYTES = 1_000_000
DEFAULT_MAX_PDF_SIZE_BYTES = 50_000_000
DEFAULT_WRITE_LOCK_TIMEOUT_SECONDS = 30.0
# The optional TOML table that mounts a section outside kb_path.
SECTION_ROOTS_KEY = "section_roots"

_ALLOWED_KEYS = {
    "schema_version",
    "kb_path",
    "chroma_path",
    "index_whole_folder",
    "included_sections",
    "excluded_dirs",
    "exclude_files",
    "max_markdown_file_size_bytes",
    "max_pdf_size_bytes",
    "write_lock_path",
    "write_lock_timeout_seconds",
    SECTION_ROOTS_KEY,
    "server",
}
SERVER_TABLE = "server"
_SERVER_KEYS = {"mode", "idle_timeout_seconds"}


class CortexConfigError(RuntimeError):
    """Raised when user configuration is missing, invalid or unsupported."""


class SectionRootError(ValueError):
    """Raised when one section mount breaks a ``[section_roots]`` rule."""


@dataclass(frozen=True)
class CortexUserConfig:
    """Resolved configuration after defaults, TOML and environment overrides."""

    schema_version: int
    kb_path: str | None
    chroma_path: str
    index_whole_folder: bool
    included_sections: frozenset[str]
    excluded_dirs: frozenset[str]
    exclude_files: frozenset[str]
    max_markdown_file_size_bytes: int
    max_pdf_size_bytes: int
    write_lock_path: str
    write_lock_timeout_seconds: float
    # Section name -> absolute, normalized directory; empty when nothing is mounted.
    section_roots: Mapping[str, str] = field(default_factory=dict)
    server_mode: ServerMode = DEFAULT_SERVER_MODE
    server_idle_timeout_seconds: int = DEFAULT_IDLE_TIMEOUT_SECONDS


def normalize_section_root(
    section: str,
    root: str,
    *,
    included_sections: frozenset[str],
    index_whole_folder: bool,
) -> str:
    """Validate one section mount and return its normalized absolute directory.

    A mount needs sections mode, a section that is already included, and an
    absolute directory. The directory need not exist yet: the doctor and
    `cortex config roots` report it while it is missing.
    """
    if index_whole_folder:
        raise SectionRootError(
            f"'{SECTION_ROOTS_KEY}' requires index_whole_folder = false."
        )
    if section not in included_sections:
        raise SectionRootError(
            f"'{SECTION_ROOTS_KEY}' entry '{section}' is not in included_sections."
        )
    candidate = root.strip()
    if not candidate or not Path(candidate).is_absolute():
        raise SectionRootError(
            f"'{SECTION_ROOTS_KEY}' entry '{section}' must be an absolute directory."
        )
    return os.path.normpath(candidate)


def _section_roots(
    data: dict[str, Any],
    path: Path,
    *,
    included_sections: frozenset[str],
    index_whole_folder: bool,
) -> dict[str, str]:
    table = _require_exact_type(data, SECTION_ROOTS_KEY, dict, path)
    roots: dict[str, str] = {}
    for section, root in sorted(table.items()):
        if type(root) is not str:
            raise _error(
                f"'{SECTION_ROOTS_KEY}' entry '{section}' must be a string.", path
            )
        try:
            roots[section] = normalize_section_root(
                section,
                root,
                included_sections=included_sections,
                index_whole_folder=index_whole_folder,
            )
        except SectionRootError as exc:
            raise _error(str(exc), path) from exc
    return roots


def user_config_path(environ: Mapping[str, str] | None = None) -> Path:
    """Return the platform user configuration path."""
    values = os.environ if environ is None else environ
    appdata = values.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / ".config"
    return base / "Cortex" / "config.toml"


def local_data_home(environ: Mapping[str, str] | None = None) -> Path:
    """Return the non-roaming per-user home for Cortex's generated data."""
    values = os.environ if environ is None else environ
    local_appdata = values.get("LOCALAPPDATA")
    if local_appdata:
        return Path(local_appdata) / "Cortex"
    user_profile = values.get("USERPROFILE")
    if os.name == "nt" and user_profile:
        return Path(user_profile) / "AppData" / "Local" / "Cortex"
    xdg_data_home = values.get("XDG_DATA_HOME")
    if xdg_data_home:
        return Path(xdg_data_home) / "Cortex"
    home = Path(values["HOME"]) if values.get("HOME") else Path.home()
    return home / ".local" / "share" / "Cortex"


def _error(message: str, path: Path) -> CortexConfigError:
    return CortexConfigError(f"{message} Configuration file: '{path}'.")


def unreadable_config_error(path: Path, cause: Exception) -> CortexConfigError:
    """Return the error for a configuration file that is there and cannot be read."""
    return _error(f"Could not read valid TOML: {cause}", path)


def _require_exact_type(
    data: dict[str, Any], key: str, expected: type, path: Path
) -> Any:
    value = data[key]
    if type(value) is not expected:
        raise _error(
            f"Invalid type for '{key}': expected {expected.__name__}, "
            f"got {type(value).__name__}.",
            path,
        )
    return value


def _string_list(data: dict[str, Any], key: str, path: Path) -> frozenset[str]:
    value = _require_exact_type(data, key, list, path)
    if any(type(item) is not str or not item for item in value):
        raise _error(f"'{key}' must contain only non-empty strings.", path)
    return frozenset(value)


def _positive_int(data: dict[str, Any], key: str, path: Path) -> int:
    value = _require_exact_type(data, key, int, path)
    if value <= 0:
        raise _error(f"'{key}' must be greater than zero.", path)
    return cast(int, value)


def _positive_number(data: dict[str, Any], key: str, path: Path) -> float:
    value = data[key]
    # inf and nan both pass "value <= 0" and would make a lock wait forever.
    if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
        raise _error(f"'{key}' must be a positive finite number.", path)
    return float(value)


def _non_empty_string(data: dict[str, Any], key: str, path: Path) -> str:
    value = cast(str, _require_exact_type(data, key, str, path)).strip()
    if not value:
        raise _error(f"'{key}' must not be empty.", path)
    return value


def _boolean(data: dict[str, Any], key: str, path: Path) -> bool:
    return cast(bool, _require_exact_type(data, key, bool, path))


def _environment_index_mode(
    environ: Mapping[str, str], path: Path
) -> str | None:
    raw = environ.get("CORTEX_INDEX_MODE")
    if raw is None or not raw.strip():
        return None
    mode = raw.strip().lower()
    if mode not in {"whole", "sections"}:
        raise _error(
            "Environment variable CORTEX_INDEX_MODE must be 'whole' or 'sections'.",
            path,
        )
    return mode


def _environment_server_mode(
    environ: Mapping[str, str], path: Path
) -> str | None:
    raw = environ.get("CORTEX_SERVER_MODE")
    if raw is None or not raw.strip():
        return None
    mode = raw.strip().lower()
    if mode not in SERVER_MODES:
        raise _error(
            f"Environment variable CORTEX_SERVER_MODE must be one of: {', '.join(SERVER_MODES)}.",
            path,
        )
    return mode


def _environment_sections(
    environ: Mapping[str, str], path: Path
) -> frozenset[str] | None:
    raw = environ.get("CORTEX_INDEX_SECTIONS")
    if raw is None or not raw.strip():
        return None
    sections = [item.strip() for item in raw.split(",")]
    if any(
        not item
        or item in {".", ".."}
        or Path(item).name != item
        or "/" in item
        or "\\" in item
        for item in sections
    ):
        raise _error(
            "Environment variable CORTEX_INDEX_SECTIONS must contain comma-separated "
            "single folder names.",
            path,
        )
    return frozenset(sections)


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        # An editor may save the file with a byte order mark, which is accepted.
        data = tomllib.loads(path.read_bytes().decode("utf-8-sig"))
    except FileNotFoundError:
        return {}
    # Every other failure, a location that refuses included, is not an absent file.
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise unreadable_config_error(path, exc) from exc
    unknown = sorted(set(data) - _ALLOWED_KEYS)
    if unknown:
        raise _error(f"Unknown configuration key(s): {', '.join(unknown)}.", path)
    if "schema_version" not in data:
        raise _error("Missing required 'schema_version'.", path)
    version = _require_exact_type(data, "schema_version", int, path)
    if version > SCHEMA_VERSION:
        raise _error(
            f"Unsupported future schema_version={version}; this Cortex supports "
            f"schema_version={SCHEMA_VERSION}. Upgrade Cortex before continuing.",
            path,
        )
    if version != SCHEMA_VERSION:
        raise _error(
            f"Unsupported schema_version={version}; expected {SCHEMA_VERSION}.", path
        )
    return data


def _server_table(data: dict[str, Any], path: Path) -> dict[str, Any]:
    """Validate the optional `[server]` table; return its CortexUserConfig fields."""
    if SERVER_TABLE not in data:
        return {}
    table = data[SERVER_TABLE]
    if type(table) is not dict:
        raise _error(f"'{SERVER_TABLE}' must be a TOML table.", path)
    unknown = sorted(set(table) - _SERVER_KEYS)
    if unknown:
        raise _error(
            f"Unknown key(s) in [{SERVER_TABLE}]: {', '.join(unknown)}.",
            path,
        )
    mode: ServerMode = DEFAULT_SERVER_MODE
    if "mode" in table:
        raw_mode = table["mode"]
        if type(raw_mode) is not str or raw_mode not in SERVER_MODES:
            raise _error(
                f"[{SERVER_TABLE}] mode must be one of: {', '.join(SERVER_MODES)}.",
                path,
            )
        mode = raw_mode
    idle = DEFAULT_IDLE_TIMEOUT_SECONDS
    if "idle_timeout_seconds" in table:
        raw_idle = table["idle_timeout_seconds"]
        if type(raw_idle) is not int or raw_idle < 0:
            raise _error(
                f"[{SERVER_TABLE}] idle_timeout_seconds must be an integer of zero or more.",
                path,
            )
        idle = raw_idle
    return {"server_mode": mode, "server_idle_timeout_seconds": idle}


def _environment_int(
    environ: Mapping[str, str], key: str, path: Path
) -> int | None:
    raw = environ.get(key)
    if raw is None or not raw.strip():
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise _error(f"Environment variable {key} must be an integer.", path) from exc
    if value <= 0:
        raise _error(f"Environment variable {key} must be greater than zero.", path)
    return value


def _environment_float(
    environ: Mapping[str, str], key: str, path: Path
) -> float | None:
    raw = environ.get(key)
    if raw is None or not raw.strip():
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise _error(f"Environment variable {key} must be a number.", path) from exc
    if not math.isfinite(value) or value <= 0:
        raise _error(
            f"Environment variable {key} must be a finite number greater than zero.", path
        )
    return value


def _apply_onboarding_environment(
    values: Mapping[str, str],
    config_path: Path,
    server_settings: dict[str, Any],
) -> tuple[bool, frozenset[str], dict[str, Any]]:
    """Apply installer onboarding environment variables only when config is new."""
    index_whole_folder = False
    included_sections = DEFAULT_INCLUDED_SECTIONS
    env_index_mode = _environment_index_mode(values, config_path)
    env_sections = _environment_sections(values, config_path)
    env_server_mode = _environment_server_mode(values, config_path)
    if env_index_mode == "whole":
        index_whole_folder = True
        included_sections = GENERIC_INCLUDED_SECTIONS
    elif env_index_mode == "sections":
        index_whole_folder = False
        included_sections = env_sections or GENERIC_INCLUDED_SECTIONS
    elif env_sections is not None:
        raise _error(
            "CORTEX_INDEX_SECTIONS requires CORTEX_INDEX_MODE=sections.",
            config_path,
        )
    updated_server = (
        {**server_settings, "server_mode": env_server_mode}
        if env_server_mode is not None
        else server_settings
    )
    return index_whole_folder, included_sections, updated_server


def load_user_config(
    *,
    path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    script_dir: Path | None = None,
) -> CortexUserConfig:
    """Load strict TOML with environment > file > default precedence."""
    values = dict(os.environ if environ is None else environ)
    config_path = user_config_path(values) if path is None else Path(path)
    data = _read_toml(config_path)
    data_home = local_data_home(values)

    kb_path = (
        _non_empty_string(data, "kb_path", config_path) if "kb_path" in data else None
    )
    chroma_path = (
        _non_empty_string(data, "chroma_path", config_path)
        if "chroma_path" in data
        else str(data_home / "chroma_db")
    )
    index_whole_folder = (
        _boolean(data, "index_whole_folder", config_path)
        if "index_whole_folder" in data
        else False
    )
    included_sections = (
        _string_list(data, "included_sections", config_path)
        if "included_sections" in data
        else DEFAULT_INCLUDED_SECTIONS
    )
    excluded_dirs = (
        _string_list(data, "excluded_dirs", config_path)
        if "excluded_dirs" in data
        else DEFAULT_EXCLUDED_DIRS
    )
    exclude_files = (
        _string_list(data, "exclude_files", config_path)
        if "exclude_files" in data
        else DEFAULT_EXCLUDE_FILES
    )
    max_markdown = (
        _positive_int(data, "max_markdown_file_size_bytes", config_path)
        if "max_markdown_file_size_bytes" in data
        else DEFAULT_MAX_MARKDOWN_FILE_SIZE_BYTES
    )
    max_pdf = (
        _positive_int(data, "max_pdf_size_bytes", config_path)
        if "max_pdf_size_bytes" in data
        else DEFAULT_MAX_PDF_SIZE_BYTES
    )
    write_lock_path = str(data_home / "chroma_db.write.lock")
    if "write_lock_path" in data:
        write_lock_path = _non_empty_string(data, "write_lock_path", config_path)
    write_lock_timeout = (
        _positive_number(data, "write_lock_timeout_seconds", config_path)
        if "write_lock_timeout_seconds" in data
        else DEFAULT_WRITE_LOCK_TIMEOUT_SECONDS
    )

    env_kb_path = values.get("CORTEX_KB_PATH", "").strip().strip('"')
    if env_kb_path:
        kb_path = env_kb_path
    # Installer onboarding choices initialize a new config; they never override
    # a persisted user decision on a later setup or reinstall.
    server_settings: dict[str, Any] = _server_table(data, config_path)
    if not data:
        index_whole_folder, included_sections, server_settings = _apply_onboarding_environment(
            values,
            config_path,
            server_settings,
        )
    env_lock_path = values.get("CORTEX_WRITE_LOCK_PATH", "").strip().strip('"')
    if env_lock_path:
        write_lock_path = env_lock_path
    env_max_markdown = _environment_int(
        values, "CORTEX_MAX_MARKDOWN_FILE_SIZE_BYTES", config_path
    )
    if env_max_markdown is not None:
        max_markdown = env_max_markdown
    env_lock_timeout = _environment_float(
        values, "CORTEX_WRITE_LOCK_TIMEOUT_SECONDS", config_path
    )
    if env_lock_timeout is not None:
        write_lock_timeout = env_lock_timeout
    # Validated last, against the final mode and section list; there is no
    # environment override for mounts.
    section_roots = (
        _section_roots(
            data,
            config_path,
            included_sections=included_sections,
            index_whole_folder=index_whole_folder,
        )
        if SECTION_ROOTS_KEY in data
        else {}
    )

    return CortexUserConfig(
        schema_version=SCHEMA_VERSION,
        kb_path=kb_path,
        chroma_path=chroma_path,
        index_whole_folder=index_whole_folder,
        included_sections=included_sections,
        excluded_dirs=excluded_dirs,
        exclude_files=exclude_files,
        max_markdown_file_size_bytes=max_markdown,
        max_pdf_size_bytes=max_pdf,
        write_lock_path=write_lock_path,
        write_lock_timeout_seconds=write_lock_timeout,
        section_roots=section_roots,
        **server_settings,
    )


def new_file_config(
    config: CortexUserConfig, environ: Mapping[str, str]
) -> CortexUserConfig:
    """Return ``config`` with the defaults of a configuration file created now.

    A new file indexes the whole folder unless the environment chooses what to
    index. The loader defaults are separate: they describe files already written.
    """
    created = replace(config, excluded_dirs=NEW_CONFIG_EXCLUDED_DIRS)
    if any(environ.get(name, "").strip() for name in _INDEX_CHOICE_VARIABLES):
        return created
    return replace(
        created,
        index_whole_folder=True,
        included_sections=GENERIC_INCLUDED_SECTIONS,
    )


def require_kb_path(value: str | None, *, config_path: Path | None = None) -> str:
    """Return a configured KB path or raise an actionable typed error."""
    if value:
        return value
    path = user_config_path() if config_path is None else config_path
    raise _error(
        "Missing required 'kb_path'. Set CORTEX_KB_PATH or run "
        "`cortex setup`.",
        path,
    )


def _toml_literal(value: object) -> str:
    """Render a string or string list as a TOML-compatible JSON literal.

    ``ensure_ascii=False`` keeps characters outside the Basic Multilingual
    Plane as themselves: ASCII escaping would split them into UTF-16
    surrogate escapes, which TOML rejects.
    """
    return json.dumps(value, ensure_ascii=False)


def render_user_config(config: CortexUserConfig) -> str:
    """Serialize schema v1 using TOML-compatible JSON string/list literals."""
    lines = [
        f"schema_version = {SCHEMA_VERSION}",
        f"kb_path = {_toml_literal(require_kb_path(config.kb_path))}",
        f"chroma_path = {_toml_literal(config.chroma_path)}",
        f"index_whole_folder = {'true' if config.index_whole_folder else 'false'}",
        "included_sections = " + _toml_literal(sorted(config.included_sections)),
        "excluded_dirs = " + _toml_literal(sorted(config.excluded_dirs)),
        "exclude_files = " + _toml_literal(sorted(config.exclude_files)),
        f"max_markdown_file_size_bytes = {config.max_markdown_file_size_bytes}",
        f"max_pdf_size_bytes = {config.max_pdf_size_bytes}",
        f"write_lock_path = {_toml_literal(config.write_lock_path)}",
        f"write_lock_timeout_seconds = {_render_float(config.write_lock_timeout_seconds)}",
    ]
    if config.section_roots:
        # A TOML table closes the top-level keys, so it is always rendered last.
        lines.extend(["", f"[{SECTION_ROOTS_KEY}]"])
        lines.extend(
            f"{_toml_literal(section)} = {_toml_literal(root)}"
            for section, root in sorted(config.section_roots.items())
        )
    # The table is written only when it departs from the defaults, so a file that
    # never opted in stays readable by a Cortex that predates the table.
    if (
        config.server_mode != DEFAULT_SERVER_MODE
        or config.server_idle_timeout_seconds != DEFAULT_IDLE_TIMEOUT_SECONDS
    ):
        lines.extend(
            [
                "",
                f"[{SERVER_TABLE}]",
                f"mode = {_toml_literal(config.server_mode)}",
                f"idle_timeout_seconds = {config.server_idle_timeout_seconds}",
            ]
        )
    return "\n".join(lines) + "\n"


def _validate_rendered_config(
    rendered_path: Path, config: CortexUserConfig, *, target: Path
) -> None:
    """Refuse to commit bytes that Cortex itself could not load back.

    Environment overrides are ignored on purpose: the file alone must
    reproduce the requested configuration.
    """
    try:
        reloaded = load_user_config(path=rendered_path, environ={})
    except CortexConfigError as exc:
        raise _error(
            f"Rendered configuration could not be read back ({exc}); nothing was written.",
            target,
        ) from exc
    if reloaded != config:
        raise _error(
            "Rendered configuration did not round-trip to the requested values; "
            "nothing was written.",
            target,
        )


def _render_float(value: float) -> str:
    """Render a float compactly (``30``) when that reads back exactly, else with repr."""
    compact = format(value, "g")
    return compact if float(compact) == value else repr(value)


def write_user_config_atomic(path: Path, config: CortexUserConfig) -> bool:
    """Create config atomically; return False without writing when it exists."""
    path = Path(path)
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(render_user_config(config))
            handle.flush()
            os.fsync(handle.fileno())
        _validate_rendered_config(temporary_path, config, target=path)
        if path.exists():
            return False
        os.replace(temporary_path, path)
        return True
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
