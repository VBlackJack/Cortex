#!/usr/bin/env python3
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
"""Configure Cortex and register its MCP server with supported AI clients."""

from __future__ import annotations

import argparse
import codecs
import importlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Final, cast

from bounded_process import run_bounded
from data_home import (
    CortexDataHomeError,
    DataHomeConflictError,
    ensure_index_location,
    migration_state,
    move_legacy_index,
)
from dependencies import REQUIRED_PACKAGES
from folder_guard import is_link, made_by_cortex
from offline_models import MODEL_CACHE_DIRNAME
from user_config import (
    CortexConfigError,
    CortexUserConfig,
    load_user_config,
    local_data_home,
    new_file_config,
    require_kb_path,
    user_config_path,
    write_user_config_atomic,
)

logger = logging.getLogger("cortex.setup")

SCRIPT_DIR = Path(__file__).parent.resolve()
SERVER_PY = SCRIPT_DIR / "server.py"
CORTEX_CONFIG_PATH = user_config_path()
# The vector index of the data home, and the file an open index keeps held.
_INDEX_DIRNAME: Final = "chroma_db"
_INDEX_DATABASE: Final = "chroma.sqlite3"
_INDEX_IN_USE: Final = (
    "Nothing of the index or the settings was deleted. A program is using the "
    "index: close your AI tools, then try again."
)
_RESET_UNFINISHED: Final = (
    "Could not finish the reset: a part of the index may already be deleted. Close "
    "your AI tools and any program that has this file open, run: cortex daemon stop "
    "--wait, then try again. Failed path: '{path}'."
)
_INDEX_REFUSED: Final = (
    "Nothing of the index or the settings was deleted. Cannot delete '{path}': "
    "{reason}. Give your account access to this file, then try again."
)
_RESET_REFUSED: Final = (
    "Could not finish the reset: a part of the index may already be deleted. Cannot "
    "delete '{path}': {reason}. Give your account access to it, then try again."
)
# The Windows errors of a file that another program holds, and of a refused access.
_SHARING_ERRORS: Final = frozenset({32, 33})
_ACCESS_DENIED: Final = 5
# What a held file of these folders holds is no reason to stop a reset.
_HELD_FILES_STAY: Final = ("logs", "metrics")
CLIENT_NAMES = (
    "claude-desktop",
    "claude-code",
    "codex",
    "gemini",
    "antigravity",
    "lmstudio",
    "cursor",
    "windsurf",
    "vscode",
)
# Selection keywords of --clients, next to the client names.
_SELECT_ALL = "all"
_SELECT_NONE = "none"
_SELECT_REGISTERED = "registered"
_CLIENTS_HELP = "all, none, registered (only clients that already have a Cortex entry), "
# Unregistration refuses `registered`, so its help does not offer it.
_UNREGISTER_CLIENTS_HELP = "all, none, "
_NOTHING_REGISTERED = "[OK] No client has a Cortex entry; nothing to {action}."
# Codex abandons a server that takes longer than 10 s to start unless told otherwise.
CODEX_STARTUP_TIMEOUT_SECONDS: Final = 60
_NOT_INSTALLED: Final = "client not installed"
_IS_WINDOWS = os.name == "nt"
_NEEDS_TERMINAL: Final = (
    "cortex init needs a terminal to ask for the folder: run it in one, "
    "or set CORTEX_KB_PATH."
)
# One sentence for the help of each command that has its own options.
_COMMAND_DESCRIPTIONS: Final = {
    "cortex init": "Create the Cortex configuration file for your document folder.",
    "cortex register": "Add Cortex to the AI tools found on this computer.",
    "cortex unregister": "Remove Cortex from your AI tools without deleting any data.",
    "cortex check": "Verify the installation and the AI tool entries without changing anything.",
}
_NOTHING_WRITTEN_NOTES = ("; Cortex did not write anything.", " Cortex did not write anything.")


class _SetupPrompt(str, Enum):
    """Stable identifiers for centralized interactive setup guidance."""

    KNOWLEDGE_BASE = "knowledge-base"
    LEGACY_MIGRATION = "legacy-migration"
    CLIENTS = "clients"
    INDEX = "index"
    RESET = "reset"


@dataclass(frozen=True)
class _SetupPromptExplanation:
    """What one setup choice does, its default, and its concrete consequence."""

    option: str
    default: str
    consequence: str


_SETUP_PROMPT_EXPLANATIONS: Final[dict[_SetupPrompt, _SetupPromptExplanation]] = {
    _SetupPrompt.KNOWLEDGE_BASE: _SetupPromptExplanation(
        option="Choose the folder Cortex reads for Markdown and PDF source documents.",
        default=(
            "no folder is assumed; an existing CORTEX_KB_PATH is reused without prompting."
        ),
        consequence=(
            "Cortex saves only the path in %APPDATA%\\Cortex\\config.toml. Documents stay "
            "in place; generated data lives under %LOCALAPPDATA%\\Cortex."
        ),
    ),
    _SetupPrompt.LEGACY_MIGRATION: _SetupPromptExplanation(
        option="Move the existing repository-local index from {legacy} to {target}.",
        default="no, which leaves the existing index untouched.",
        consequence=(
            "Yes performs one atomic move with no copy. No is reversible, but search and sync "
            "stay blocked until the legacy index is moved or configured explicitly."
        ),
    ),
    _SetupPrompt.CLIENTS: _SetupPromptExplanation(
        option="Choose which supported client configurations receive the Cortex MCP entry.",
        default="{default_clients}.",
        consequence=(
            "Cortex changes only its user-scoped entry and preserves other settings. Choose "
            "none to leave every client unchanged; restart registered clients afterward."
        ),
    ),
    _SetupPrompt.INDEX: _SetupPromptExplanation(
        option="Choose whether Cortex indexes the knowledge base during this setup.",
        default="yes, which makes documents searchable immediately.",
        consequence=(
            "Choosing no keeps configuration and client registration, and you can build the "
            "index later with `cortex sync` or the cortex_sync MCP tool."
        ),
    ),
    _SetupPrompt.RESET: _SetupPromptExplanation(
        option="Remove the current Cortex configuration and generated data before setup.",
        default="no, which preserves the current configuration, index, models, and logs.",
        consequence=(
            "Choosing yes deletes config.toml and, in %LOCALAPPDATA%\\Cortex, what "
            "Cortex recognizes as its own: the index, the logs, the usage figures and "
            "the downloaded Confluence pages. It keeps the installed model payload, "
            "the Confluence settings, your documents and any other file."
        ),
    ),
}
_TABLE_HEADER_RE = re.compile(r"^\s*\[\s*([^\]]+)\s*\]\s*(?:#.*)?$")
# Any line whose first non-blank character is "[" opens a new table, either a
# standard table "[x]" or an array-of-tables element "[[x]]".
_TABLE_BOUNDARY_RE = re.compile(r"^\s*\[")
_CORTEX_TABLE_NAME: Final = "mcp_servers.cortex"
# A sub-table of the Cortex one: [mcp_servers.cortex.env], [[mcp_servers.cortex.x]].
_CORTEX_SUBTABLE_RE = re.compile(r"^\s*\[\[?\s*mcp_servers\s*\.\s*cortex\s*\.")
_TOML_ASSIGNMENT_RE = re.compile(r"^(\s*)(command|args)(\s*=).*$")
_TOML_BOM: Final = codecs.BOM_UTF8.decode("utf-8")
# A string, which is kept, or what VS Code also accepts around it: a comment, then
# a comma before a closing bracket.
_JSON_STRING = r'("(?:\\.|[^"\\\n])*")'
_JSON_COMMENT_RE = re.compile(_JSON_STRING + r"|//[^\n]*|/\*.*?\*/", re.DOTALL)
_JSON_TRAILING_COMMA_RE = re.compile(_JSON_STRING + r"|,(?=\s*[}\]])")
# The `claude mcp` commands that change its settings.
_CLAUDE_WRITING_ACTIONS: Final = frozenset({"add", "remove"})
# What `claude mcp remove` answers when there is nothing to remove. Any other
# failure is a failure. A second wording is accepted too.
_CLAUDE_NOT_FOUND_RE = re.compile(
    r'No (?:MCP server named "cortex"|user-scoped MCP server found with name: "?cortex\b)',
    re.IGNORECASE,
)


class ClientConfigError(RuntimeError):
    """Raised when a client configuration cannot be changed safely."""


class _CommentedFileError(ClientConfigError):
    """A client file with comments needs a change that Cortex does not make."""


@dataclass(frozen=True)
class ResetResult:
    """Paths removed by one explicit user-state reset."""

    config_removed: bool
    data_home_removed: bool
    # Files of the logs or the metrics that another program held.
    held: tuple[Path, ...] = ()


@dataclass(frozen=True)
class ClientTarget:
    """Declarative registration contract for one supported MCP client.

    When ``detect_path`` is set, detection requires that directory (the
    client's live profile) or an existing config file, instead of the
    default config-parent heuristic. This keeps clients that share a
    parent directory with another client (Antigravity under ``.gemini``)
    from being falsely detected.
    """

    name: str
    config_path: Path | None
    config_format: str
    entry: Mapping[str, Any]
    executable: str | None = None
    detect_path: Path | None = None
    # TOML keys written when missing and never overwritten.
    toml_defaults: Mapping[str, Any] = field(default_factory=dict)
    # What the tool itself reads in its JSON file beyond strict JSON.
    accepts_comments: bool = False
    accepts_trailing_commas: bool = False


@dataclass(frozen=True)
class ClientResult:
    """One client registration or validation outcome."""

    client: str
    status: str
    message: str
    changed: bool = False

    @property
    def successful(self) -> bool:
        return self.status != "FAIL"


Runner = Callable[..., subprocess.CompletedProcess[str]]
OutputFn = Callable[[str], None]


def _explain(
    prompt: _SetupPrompt,
    *,
    output_fn: OutputFn = print,
    **values: str,
) -> None:
    """Render centralized guidance immediately before an interactive prompt."""
    explanation = _SETUP_PROMPT_EXPLANATIONS[prompt]
    for label, message in (
        ("Option", explanation.option),
        ("Default", explanation.default),
        ("Consequence", explanation.consequence),
    ):
        output_fn(f"  {label}: {message.format_map(values)}")


def detect_python() -> str:
    """Return the absolute path of the running Python interpreter."""
    return sys.executable


def build_server_entry(
    *,
    frozen: bool,
    exe_path: str,
    python_exe: str,
    server_py: Path,
) -> dict[str, Any]:
    """Build the MCP command for a frozen binary or a Python installation."""
    if frozen:
        return {
            "command": str(Path(exe_path).resolve()),
            "args": ["serve"],
        }
    return {
        "command": str(Path(python_exe).resolve()),
        "args": [str(server_py)],
    }


def _resolved_entry(python_exe: str) -> dict[str, Any]:
    return build_server_entry(
        frozen=bool(getattr(sys, "frozen", False)),
        exe_path=sys.executable,
        python_exe=python_exe,
        server_py=SERVER_PY,
    )


def configured_home_value(values: Mapping[str, str]) -> str | None:
    """Return the profile folder named by the environment, if any.

    Windows programs follow USERPROFILE; HOME is set there by some shells and
    may point elsewhere, so it only comes second.
    """
    first, second = ("USERPROFILE", "HOME") if _IS_WINDOWS else ("HOME", "USERPROFILE")
    return values.get(first) or values.get(second)


def client_registry(
    python_exe: str,
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, ClientTarget]:
    """Build the supported-client registry for the current user."""
    values = os.environ if environ is None else environ
    configured_home = configured_home_value(values)
    user_home = (
        Path(configured_home) if home is None and configured_home else Path.home()
    )
    if home is not None:
        user_home = Path(home)
    appdata_value = values.get("APPDATA")
    appdata = Path(appdata_value) if appdata_value else user_home / "AppData" / "Roaming"
    entry = _resolved_entry(python_exe)
    claude_entry = {**entry, "timeout": 120000}
    vscode_entry = {"type": "stdio", **entry}
    claude_cli = which("claude")

    return {
        "claude-desktop": ClientTarget(
            name="claude-desktop",
            config_path=appdata / "Claude" / "claude_desktop_config.json",
            config_format="json",
            entry=claude_entry,
        ),
        "claude-code": ClientTarget(
            name="claude-code",
            config_path=None,
            config_format="claude-cli-user-scope",
            entry=entry,
            executable=claude_cli,
        ),
        "codex": ClientTarget(
            name="codex",
            config_path=user_home / ".codex" / "config.toml",
            config_format="toml-table:mcp_servers.cortex",
            entry=entry,
            executable=which("codex"),
            toml_defaults={"startup_timeout_sec": CODEX_STARTUP_TIMEOUT_SECONDS},
        ),
        "gemini": ClientTarget(
            name="gemini",
            config_path=user_home / ".gemini" / "settings.json",
            config_format="json",
            entry=entry,
            executable=which("gemini"),
            accepts_comments=True,
        ),
        "antigravity": ClientTarget(
            name="antigravity",
            config_path=user_home / ".gemini" / "config" / "mcp_config.json",
            config_format="json",
            entry=entry,
            detect_path=user_home / ".gemini" / "antigravity",
        ),
        "lmstudio": ClientTarget(
            name="lmstudio",
            config_path=user_home / ".lmstudio" / "mcp.json",
            config_format="json",
            entry=entry,
        ),
        "cursor": ClientTarget(
            name="cursor",
            config_path=user_home / ".cursor" / "mcp.json",
            config_format="json",
            entry=entry,
            executable=which("cursor"),
        ),
        "windsurf": ClientTarget(
            name="windsurf",
            config_path=user_home / ".codeium" / "windsurf" / "mcp_config.json",
            config_format="json",
            entry=entry,
            executable=which("windsurf"),
        ),
        "vscode": ClientTarget(
            name="vscode",
            config_path=appdata / "Code" / "User" / "mcp.json",
            config_format="json-servers",
            entry=vscode_entry,
            executable=which("code"),
            accepts_comments=True,
            accepts_trailing_commas=True,
        ),
    }


def _file_config_path(target: ClientTarget) -> Path:
    """Return the configuration file of a file-backed client target."""
    if target.config_path is None:
        raise ClientConfigError(f"Client '{target.name}' has no configuration file path.")
    return target.config_path


def _client_executable(target: ClientTarget) -> str:
    """Return the executable of a command-driven client target."""
    if target.executable is None:
        raise ClientConfigError(f"Client '{target.name}' has no executable.")
    return target.executable


def _client_is_detected(target: ClientTarget) -> bool:
    if target.name == "claude-code":
        return target.executable is not None
    config_path = _file_config_path(target)
    try:
        if target.detect_path is not None:
            return target.detect_path.is_dir() or config_path.exists()
        return (
            config_path.exists()
            or config_path.parent.exists()
            or target.executable is not None
        )
    except OSError:
        # A location that refuses says nothing: "not installed" would be a guess.
        # Reading the file then reports the refusal.
        return True


def _json_servers_key(config_format: str) -> str:
    """Map a JSON client format to its server-map key.

    VS Code stores MCP servers under a top-level 'servers' object, whereas
    Claude Desktop, Gemini, Cursor and Windsurf use 'mcpServers'.
    """
    return "servers" if config_format == "json-servers" else "mcpServers"


def _read_json_config(path: Path, key: str = "mcpServers") -> dict[str, Any]:
    try:
        if not path.exists():
            return {}
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise _unreadable_json(path, exc) from exc
    if not text.strip():
        # An existing but empty client file (for example Antigravity's global
        # mcp_config.json before any server is added) is a valid empty config.
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _unreadable_json(path, exc) from exc
    return _checked_json_config(data, path, key)


def _unreadable_json(path: Path, reason: object) -> ClientConfigError:
    return ClientConfigError(
        f"Invalid or unreadable JSON at '{path}': {reason}. Fix or restore the "
        "client configuration, then retry; Cortex did not write anything."
    )


def _shape_fault(data: object, key: str) -> str | None:
    """Name the value that keeps `data` from being a client configuration."""
    if not isinstance(data, dict):
        return "JSON root"
    servers = data.get(key)
    if servers is not None and not isinstance(servers, dict):
        return f"'{key}' value"
    return None


def _checked_json_config(data: object, path: Path, key: str) -> dict[str, Any]:
    """Return `data` when it has the shape of a client configuration."""
    fault = _shape_fault(data, key)
    if fault is not None:
        raise ClientConfigError(
            f"Invalid {fault} at '{path}': expected an object. Cortex did not "
            "write anything."
        )
    return cast("dict[str, Any]", data)


def _read_commented_config(
    path: Path, key: str, *, trailing_commas: bool
) -> dict[str, Any] | None:
    """Read a file with comments, or return None when it holds none.

    A file that is still wrong beside its comments raises, with the line and
    column of that fault. What is read this way is never written back: the
    comments would be lost.
    """
    text = _readable_text(path)
    if text is None or not any(m.group(1) is None for m in _JSON_COMMENT_RE.finditer(text)):
        return None
    # What is taken out leaves blanks, so that positions stay those of the file.
    bare = _JSON_COMMENT_RE.sub(
        lambda m: m.group(1) or re.sub(r"[^\n]", " ", m.group(0)), text
    )
    if trailing_commas:
        bare = _JSON_TRAILING_COMMA_RE.sub(lambda m: m.group(1) or " ", bare)
    try:
        data = json.loads(bare)
    except json.JSONDecodeError as exc:
        raise _unreadable_json(path, exc) from exc
    fault = _shape_fault(data, key)
    if fault is not None:
        raise _unreadable_json(path, f"invalid {fault}, expected an object")
    return cast("dict[str, Any]", data)


def _is_registered_entry(current: object, entry: Mapping[str, Any]) -> bool:
    """True when `current` starts the same server as `entry`."""
    return (
        isinstance(current, Mapping)
        and isinstance(current.get("args"), list)
        and current.get("command") == entry.get("command")
        and current["args"] == list(entry.get("args", []))
    )


def _read_toml_config(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        if not path.exists():
            return "", {}
        # The text keeps a byte order mark, so that a rewrite can put it back.
        text = path.read_bytes().decode("utf-8")
        data = tomllib.loads(text.removeprefix(_TOML_BOM))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ClientConfigError(
            f"Invalid or unreadable TOML at '{path}': {exc}. Fix or restore the "
            "client configuration, then retry; Cortex did not write anything."
        ) from exc
    if not isinstance(data, dict):  # Defensive: TOML parsers currently always return dict.
        raise ClientConfigError(f"Invalid TOML root at '{path}'.")
    servers = data.get("mcp_servers")
    if servers is not None and not isinstance(servers, dict):
        raise ClientConfigError(
            f"Invalid 'mcp_servers' value at '{path}': expected a table. Cortex "
            "did not write anything."
        )
    cortex = servers.get("cortex") if isinstance(servers, dict) else None
    if cortex is not None and not isinstance(cortex, dict):
        raise ClientConfigError(
            f"Invalid 'mcp_servers.cortex' value at '{path}': expected a table. "
            "Cortex did not write anything."
        )
    return text, data


def _backup_path(path: Path) -> Path:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    return path.with_name(f"{path.name}.{timestamp}.bak")


def _replace_atomically(path: Path, content: bytes) -> Path | None:
    """Back up an existing file and atomically replace it with content."""
    path.parent.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    temporary: Path | None = None
    replaced = False
    try:
        if path.exists():
            backup = _backup_path(path)
            shutil.copy2(path, backup)
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        replaced = True
        return backup
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
        if not replaced and backup is not None:
            _discard_backup(backup)


def _discard_backup(backup: Path) -> None:
    """Remove the copy made for a write that did not happen.

    It may hold access tokens, and one more would be left by each attempt. The
    copy carries the read-only attribute of its source, cleared first.
    """
    with suppress(OSError):
        backup.chmod(stat.S_IREAD | stat.S_IWRITE)
        backup.unlink()


def _json_with_entry(
    config: dict[str, Any], entry: Mapping[str, Any], key: str = "mcpServers"
) -> bytes | None:
    servers = config.get(key)
    if servers is None:
        servers = config[key] = {}
    existing = servers.get("cortex")
    updated = dict(existing) if isinstance(existing, dict) else {}
    for name, value in entry.items():
        # The command line and the transport type are ours; anything else the
        # user tuned (timeout, env, disabled...) is kept.
        if name in ("command", "args", "type") or name not in updated:
            updated[name] = value
    if existing == updated:
        return None
    servers["cortex"] = updated
    return (json.dumps(config, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _json_without_entry(
    config: dict[str, Any], key: str = "mcpServers"
) -> bytes | None:
    servers = config.get(key)
    if not isinstance(servers, dict) or "cortex" not in servers:
        return None
    del servers["cortex"]
    return (json.dumps(config, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _toml_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _trailing_comment(line: str) -> str:
    """Return the comment ending an assignment whose value fits on the line.

    A "#" opens a comment only when what precedes it is already a whole
    assignment: inside a string or an array, it is not.
    """
    for match in re.finditer("#", line):
        head = line[: match.start()]
        try:
            tomllib.loads(head)
        except tomllib.TOMLDecodeError:
            continue
        return line[len(head.rstrip()) :]
    return ""


def _toml_with_entry(
    text: str,
    parsed: dict[str, Any],
    entry: Mapping[str, Any],
    *,
    path: Path,
    defaults: Mapping[str, Any] | None = None,
) -> bytes | None:
    servers = parsed.get("mcp_servers", {})
    existing = servers.get("cortex") if isinstance(servers, dict) else None
    current = existing if isinstance(existing, dict) else {}
    missing = {
        key: value for key, value in (defaults or {}).items() if key not in current
    }
    entry_is_current = isinstance(existing, dict) and all(
        existing.get(key) == value for key, value in entry.items()
    )
    if entry_is_current and not missing:
        return None

    lines = text.splitlines(keepends=True)
    header_index, end_index = _cortex_table_bounds(lines)

    if header_index is None:
        if entry_is_current:
            # Correct entry in a form that cannot be extended in place.
            return None
        if existing is not None:
            raise ClientConfigError(
                f"The Cortex entry in '{path}' uses an unsupported inline or dotted "
                "TOML form. Convert it to [mcp_servers.cortex], then retry; Cortex "
                "did not write anything."
            )
        newline = "\r\n" if "\r\n" in text else "\n"
        separator = "" if not text or text.endswith(("\n", "\r")) else newline
        if text and not text.endswith((newline + newline,)):
            separator += newline
        block = (
            "[mcp_servers.cortex]" + newline
            + f"command = {_toml_value(entry['command'])}" + newline
            + f"args = {_toml_value(entry['args'])}" + newline
            + "".join(
                f"{key} = {_toml_value(value)}{newline}" for key, value in missing.items()
            )
        )
        return _verified_toml_rewrite(
            parsed, text + separator + block, {**entry, **missing}, path=path
        )

    newline = "\r\n" if any(line.endswith("\r\n") for line in lines) else "\n"
    found: set[str] = set()
    # A correct command line is not rewritten, only completed.
    rewritable = range(0) if entry_is_current else range(header_index + 1, end_index)
    for index in rewritable:
        raw = lines[index].rstrip("\r\n")
        match = _TOML_ASSIGNMENT_RE.match(raw)
        if not match:
            continue
        key = match.group(2)
        if key == "args" and "[" in raw and "]" not in raw:
            raise ClientConfigError(
                f"The '{key}' value in '{path}' spans multiple lines and cannot be "
                "updated safely. Use a single-line value, then retry."
            )
        ending = "\r\n" if lines[index].endswith("\r\n") else "\n"
        if not lines[index].endswith(("\n", "\r")):
            ending = ""
        lines[index] = (
            f"{match.group(1)}{key}{match.group(3)} {_toml_value(entry[key])}"
            f"{_trailing_comment(raw)}{ending}"
        )
        found.add(key)

    insertions = [
        f"{key} = {_toml_value(entry[key])}{newline}"
        for key in ("command", "args")
        if key not in found and not entry_is_current
    ]
    if insertions and end_index > header_index + 1 and not lines[end_index - 1].endswith(
        ("\n", "\r")
    ):
        lines[end_index - 1] += newline
    lines[end_index:end_index] = insertions
    if missing:
        # Right after the header: the one position that cannot fall inside a
        # multi-line value.
        if not lines[header_index].endswith(("\n", "\r")):
            lines[header_index] += newline
        lines[header_index + 1 : header_index + 1] = [
            f"{key} = {_toml_value(value)}{newline}" for key, value in missing.items()
        ]
    expected = {**current, **entry, **missing}
    return _verified_toml_rewrite(parsed, "".join(lines), expected, path=path)


def _toml_without_entry(
    text: str,
    parsed: dict[str, Any],
    *,
    path: Path,
) -> bytes | None:
    servers = parsed.get("mcp_servers", {})
    existing = servers.get("cortex") if isinstance(servers, dict) else None
    if existing is None:
        return None

    lines = text.splitlines(keepends=True)
    regions = _cortex_regions(lines)

    if not regions:
        raise _unremovable_entry(path)

    for start, end in reversed(regions):
        # Blank lines and comments before the next table belong to what follows.
        # Preserve them byte-for-byte with the surrounding user configuration.
        content_end = end
        while content_end > start + 1 and (
            not lines[content_end - 1].strip()
            or lines[content_end - 1].lstrip().startswith("#")
        ):
            content_end -= 1
        del lines[start:content_end]
    return _verified_toml_rewrite(parsed, "".join(lines), None, path=path)


def _is_cortex_header(line: str) -> bool:
    match = _TABLE_HEADER_RE.match(line.rstrip("\r\n"))
    if match and match.group(1).strip() == _CORTEX_TABLE_NAME:
        return True
    return _CORTEX_SUBTABLE_RE.match(line) is not None


def _cortex_regions(lines: Sequence[str]) -> list[tuple[int, int]]:
    """Return the line ranges of the Cortex table and of its sub-tables.

    Neighbouring Cortex tables form one range, which ends where another opens.
    """
    regions: list[tuple[int, int]] = []
    start: int | None = None
    for index, line in enumerate(lines):
        if not _TABLE_BOUNDARY_RE.match(line):
            continue
        if _is_cortex_header(line):
            start = index if start is None else start
        elif start is not None:
            regions.append((start, index))
            start = None
    if start is not None:
        regions.append((start, len(lines)))
    return regions


def _unremovable_entry(path: Path) -> ClientConfigError:
    return ClientConfigError(
        f"The Cortex entry in '{path}' has a form that Cortex cannot remove. "
        "Remove it by hand, then retry; Cortex did not write anything."
    )


def _cortex_table_bounds(lines: Sequence[str]) -> tuple[int | None, int]:
    """Return the Cortex table header index and the index of the next table.

    The Cortex table ends at the next line that opens any table, including an
    array-of-tables element, so neighbouring tables are never rewritten.
    """
    for index, line in enumerate(lines):
        match = _TABLE_HEADER_RE.match(line.rstrip("\r\n"))
        if match and match.group(1).strip() == _CORTEX_TABLE_NAME:
            for following in range(index + 1, len(lines)):
                if _TABLE_BOUNDARY_RE.match(lines[following]):
                    return index, following
            return index, len(lines)
    return None, len(lines)


def _without_cortex_table(parsed: Mapping[str, Any]) -> dict[str, Any]:
    remainder = dict(parsed)
    servers = remainder.get("mcp_servers")
    if isinstance(servers, dict):
        servers = {key: value for key, value in servers.items() if key != "cortex"}
        if servers:
            remainder["mcp_servers"] = servers
        else:
            remainder.pop("mcp_servers")
    return remainder


def _verified_toml_rewrite(
    original: Mapping[str, Any],
    rendered: str,
    expected_cortex: Mapping[str, Any] | None,
    *,
    path: Path,
) -> bytes:
    """Refuse a rewrite unless it changes only the Cortex table.

    The rendered text is parsed again: every table other than
    ``mcp_servers.cortex`` must be identical to the original, and the Cortex
    table must equal ``expected_cortex`` (or be absent when it is ``None``).
    """
    try:
        updated = tomllib.loads(rendered)
    except tomllib.TOMLDecodeError as exc:
        if expected_cortex is None:
            raise _unremovable_entry(path) from exc
        raise ClientConfigError(
            f"Cortex could not produce a valid update of '{path}': {exc}. The file "
            "was left unchanged; edit the Cortex entry by hand, then retry."
        ) from exc
    servers = updated.get("mcp_servers")
    actual_cortex = servers.get("cortex") if isinstance(servers, dict) else None
    expected = dict(expected_cortex) if expected_cortex is not None else None
    if (
        _without_cortex_table(updated) != _without_cortex_table(original)
        or actual_cortex != expected
    ):
        if expected_cortex is None:
            raise _unremovable_entry(path)
        raise ClientConfigError(
            f"Updating '{path}' would change TOML content outside "
            f"[{_CORTEX_TABLE_NAME}]. The file was left unchanged; edit the Cortex "
            "entry by hand, then retry."
        )
    return rendered.encode("utf-8")


def _prepare_file_target(target: ClientTarget) -> bytes | None:
    """Parse and render a prospective update without touching the filesystem."""
    config_path = _file_config_path(target)
    if target.config_format in ("json", "json-servers"):
        key = _json_servers_key(target.config_format)
        try:
            config = _read_json_config(config_path, key)
        except ClientConfigError as exc:
            if not target.accepts_comments:
                raise
            commented = _read_commented_config(
                config_path, key, trailing_commas=target.accepts_trailing_commas
            )
            if commented is None:
                raise
            servers = commented.get(key) or {}
            if _is_registered_entry(servers.get("cortex"), target.entry):
                return None
            # The member alone: braces pasted beside other servers break the file.
            entry = json.dumps({"cortex": dict(target.entry)}, ensure_ascii=False)[1:-1]
            action = (
                'Replace the command and args of the "cortex" entry'
                if "cortex" in servers
                else "Add this"
            )
            raise _CommentedFileError(
                f"Cortex does not edit a file with comments: '{config_path}'. "
                f"{action} under \"{key}\": {entry}. Cortex did not write anything."
            ) from exc
        return _json_with_entry(config, target.entry, key)
    if target.config_format.startswith("toml-table:"):
        text, parsed = _read_toml_config(config_path)
        body = text.removeprefix(_TOML_BOM)
        return _with_mark_of(
            text,
            _toml_with_entry(
                body,
                parsed,
                target.entry,
                path=config_path,
                defaults=target.toml_defaults,
            ),
        )
    raise ClientConfigError(f"Unsupported client format: {target.config_format}")


def _prepare_file_unregistration(target: ClientTarget) -> bytes | None:
    """Parse and render removal of only the Cortex entry."""
    config_path = _file_config_path(target)
    try:
        if target.config_format in ("json", "json-servers"):
            key = _json_servers_key(target.config_format)
            try:
                config = _read_json_config(config_path, key)
            except ClientConfigError as exc:
                # "Already unregistered" and "remove by hand" hold whether or not
                # the tool reads comments, so every file is read tolerantly here.
                try:
                    commented = _read_commented_config(
                        config_path, key, trailing_commas=True
                    )
                except ClientConfigError:
                    if target.accepts_comments:
                        raise
                    raise exc from None
                if commented is None:
                    raise
                if "cortex" not in (commented.get(key) or {}):
                    return None
                raise _CommentedFileError(
                    f"Cortex does not edit a file with comments: '{config_path}'. "
                    "Remove the Cortex entry by hand. Cortex did not write anything."
                ) from exc
            return _json_without_entry(config, key)
        if target.config_format.startswith("toml-table:"):
            text, parsed = _read_toml_config(config_path)
            body = text.removeprefix(_TOML_BOM)
            return _with_mark_of(
                text, _toml_without_entry(body, parsed, path=config_path)
            )
    except _CommentedFileError:
        raise
    except ClientConfigError:
        if _cannot_hold_cortex(config_path):
            return None
        raise
    raise ClientConfigError(f"Unsupported client format: {target.config_format}")


def _with_mark_of(original: str, content: bytes | None) -> bytes | None:
    """Put the byte order mark of the original text back in front of a rewrite."""
    if content is None or not original.startswith(_TOML_BOM):
        return content
    return codecs.BOM_UTF8 + content


def _readable_text(path: Path) -> str | None:
    """Return the text of a settings file, or None when it cannot be read as text."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    # A file in UTF-16 without a mark decodes, with a NUL between the letters.
    return None if "\0" in text else text


def _cannot_hold_cortex(path: Path) -> bool:
    text = _readable_text(path)
    return text is not None and "cortex" not in text.casefold()


def _register_file_target(target: ClientTarget, content: bytes | None) -> ClientResult:
    config_path = _file_config_path(target)
    if content is None:
        return ClientResult(target.name, "OK", "already registered")
    backup = _replace_atomically(config_path, content)
    detail = f"updated {config_path}"
    if backup is not None:
        detail += f" (backup: {backup.name})"
    logger.info("Registered Cortex with %s at %s", target.name, config_path)
    return ClientResult(target.name, "OK", detail, changed=True)


def _unregister_file_target(target: ClientTarget) -> ClientResult:
    config_path = _file_config_path(target)
    content = _prepare_file_unregistration(target)
    if content is None:
        return ClientResult(target.name, "OK", "already unregistered")
    backup = _replace_atomically(config_path, content)
    detail = f"updated {config_path}"
    if backup is not None:
        detail += f" (backup: {backup.name})"
    logger.info("Unregistered Cortex from %s at %s", target.name, config_path)
    return ClientResult(target.name, "OK", detail, changed=True)


def _run_claude(
    target: ClientTarget,
    args: Sequence[str],
    *,
    runner: Runner,
) -> subprocess.CompletedProcess[str]:
    executable = _client_executable(target)
    return runner(
        [executable, *args],
        capture_output=True,
        text=True,
        # Claude writes UTF-8; the Windows code page cannot read every user name.
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )


def _register_claude_code(
    target: ClientTarget, runner: Runner, *, explicit: bool = True
) -> ClientResult:
    expected = [str(target.entry["command"]), *map(str, target.entry["args"])]
    current = _run_claude(target, ["mcp", "get", "cortex"], runner=runner)
    combined = current.stdout + current.stderr
    if current.returncode == 0:
        if all(value in combined for value in expected):
            return ClientResult(target.name, "OK", "already registered at user scope")
        if not explicit:
            return ClientResult(
                target.name,
                "SKIP",
                "a different user-scope Cortex entry was left unchanged; inspect it "
                "with `claude mcp get cortex`, remove it with `claude mcp remove "
                "--scope user cortex`, then run `cortex register --clients claude-code`",
            )
        return ClientResult(
            target.name,
            "FAIL",
            "a different user-scope Cortex entry already exists; inspect it with "
            "`claude mcp get cortex` and remove it explicitly before retrying",
        )
    added = _run_claude(
        target,
        [
            "mcp",
            "add",
            "--scope",
            "user",
            "cortex",
            str(target.entry["command"]),
            *map(str, target.entry["args"]),
        ],
        runner=runner,
    )
    if added.returncode != 0:
        detail = (added.stderr or added.stdout).strip() or "unknown Claude CLI error"
        return ClientResult(target.name, "FAIL", f"claude mcp add failed: {detail}")
    logger.info("Registered Cortex with Claude Code at user scope")
    return ClientResult(target.name, "OK", "registered through claude mcp add --scope user", True)


def _unregister_claude_code(target: ClientTarget, runner: Runner) -> ClientResult:
    # No `mcp get` first: it starts the server, and it fails for other reasons
    # than a missing entry.
    removed = _run_claude(
        target,
        ["mcp", "remove", "--scope", "user", "cortex"],
        runner=runner,
    )
    if removed.returncode != 0:
        if _CLAUDE_NOT_FOUND_RE.search(removed.stdout + removed.stderr):
            return ClientResult(target.name, "OK", "already unregistered at user scope")
        detail = (removed.stderr or removed.stdout).strip() or "unknown Claude CLI error"
        return ClientResult(target.name, "FAIL", f"claude mcp remove failed: {detail}")
    logger.info("Unregistered Cortex from Claude Code at user scope")
    return ClientResult(
        target.name,
        "OK",
        "unregistered through claude mcp remove --scope user",
        True,
    )


def client_result_label(result: ClientResult) -> str:
    """Return the human label of one client outcome."""
    if result.status == "SKIP" and result.message == _NOT_INSTALLED:
        return "SKIP not installed"
    return result.status


def _format_result(result: ClientResult) -> str:
    return f"[{client_result_label(result)}] {result.client}: {result.message}"


def parse_client_selection(value: str | None, registry: Mapping[str, ClientTarget]) -> list[str]:
    """Resolve all, a comma-separated list, or the default detected clients."""
    if value is None:
        return [name for name, target in registry.items() if _client_is_detected(target)]
    requested = [item.strip().lower() for item in value.split(",") if item.strip()]
    if requested == [_SELECT_NONE]:
        return []
    if requested == [_SELECT_ALL]:
        return list(registry)
    unknown = sorted(set(requested) - set(registry))
    if unknown:
        raise ClientConfigError(
            f"Unknown client(s): {', '.join(unknown)}. Choose from: "
            f"{', '.join(registry)}, all, or none."
        )
    return list(dict.fromkeys(requested))


def _has_cortex_entry(target: ClientTarget, runner: Runner) -> bool:
    if target.name == "claude-code":
        current = _run_claude(target, ["mcp", "get", "cortex"], runner=runner)
        return current.returncode == 0
    return _entry_from_file(target) is not None


def _registered_clients(
    registry: Mapping[str, ClientTarget], runner: Runner
) -> tuple[list[str], dict[str, ClientResult]]:
    """Return the clients holding a Cortex entry, and those that could not say."""
    selected: list[str] = []
    unknown: dict[str, ClientResult] = {}
    for name, target in registry.items():
        if not _client_is_detected(target):
            continue
        try:
            if _has_cortex_entry(target, runner):
                selected.append(name)
        except (ClientConfigError, OSError, subprocess.SubprocessError) as exc:
            selected.append(name)
            unknown[name] = _skipped_client(target, exc)
    return selected, unknown


def _skipped_client(target: ClientTarget, error: Exception) -> ClientResult:
    """Describe one client left untouched while the others are processed."""
    if isinstance(error, _CommentedFileError):
        # Setup cuts a long line: one instruction, and no entry to read halfway.
        return ClientResult(
            target.name,
            "SKIP",
            "the file has comments, so Cortex does not edit it. Run "
            f"`cortex register --clients {target.name}` to see the entry to write by hand.",
        )
    reason = str(error)
    for note in _NOTHING_WRITTEN_NOTES:
        reason = reason.replace(note, ".")
    reason = f"{reason.rstrip('.')}."
    location = target.config_path or "the Claude CLI user scope"
    # A command that writes may have written before the time limit stopped it.
    outcome = (
        "may not have been updated"
        if isinstance(error, subprocess.TimeoutExpired)
        and not _CLAUDE_WRITING_ACTIONS.isdisjoint(error.cmd)
        else "was left unchanged"
    )
    return ClientResult(
        target.name,
        "SKIP",
        f"{location} {outcome}: {reason} After the repair, run "
        f"`cortex register --clients {target.name}`.",
    )


def _register_target(
    target: ClientTarget, runner: Runner, *, explicit: bool
) -> ClientResult:
    """Register one client, reading its file again just before writing it.

    The AI tool may have saved a setting since the preflight, during the Claude
    CLI call for instance: preparing from the present bytes keeps it.
    """
    try:
        if target.name == "claude-code":
            return _register_claude_code(target, runner, explicit=explicit)
        try:
            content = _prepare_file_target(target)
        except ClientConfigError as exc:
            if explicit:
                raise
            return _skipped_client(target, exc)
        return _register_file_target(target, content)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if explicit:
            return ClientResult(target.name, "FAIL", str(exc))
        return _skipped_client(target, exc)
    except (ClientConfigError, subprocess.SubprocessError) as exc:
        return ClientResult(target.name, "FAIL", str(exc))


def register_clients(
    python_exe: str,
    *,
    clients: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: Runner = run_bounded,
    quiet: bool = False,
) -> list[ClientResult]:
    """Register Cortex after a preflight of all selected files.

    Clients named explicitly are all or nothing: one unreadable file aborts
    before any write. Otherwise (default, ``all``, ``registered``) the client
    that cannot be changed is skipped and the others are registered.
    """
    registry = client_registry(
        python_exe, environ=environ, home=home, which=which
    )
    keyword = None if clients is None else clients.strip().lower()
    explicit = keyword not in (None, _SELECT_ALL, _SELECT_REGISTERED)
    skipped: dict[str, ClientResult] = {}
    if keyword == _SELECT_REGISTERED:
        selected, skipped = _registered_clients(registry, runner)
    else:
        selected = parse_client_selection(clients, registry)
    if not quiet:
        print("\n=== Cortex client registration ===")
    if not selected:
        if not quiet:
            print(
                _NOTHING_REGISTERED.format(action="update")
                if keyword == _SELECT_REGISTERED
                else "[SKIP not installed] No supported clients detected."
            )
        return []
    if not quiet:
        for name in selected:
            target = registry[name]
            destination = target.config_path or "Claude CLI user scope"
            print(f"  - {name}: {destination}")

    results: list[ClientResult] = []
    for name in selected:
        target = registry[name]
        if name in skipped:
            results.append(skipped[name])
        elif not _client_is_detected(target):
            results.append(ClientResult(name, "SKIP", _NOT_INSTALLED))
        elif target.config_path is not None:
            try:
                # A check only: the bytes written are prepared just before.
                _prepare_file_target(target)
            except ClientConfigError as exc:
                if not explicit:
                    results.append(_skipped_client(target, exc))
                    continue
                failure = ClientResult(name, "FAIL", str(exc))
                if not quiet:
                    print(_format_result(failure))
                    print(
                        "[FAIL] Registration aborted before any client "
                        "configuration was written."
                    )
                return [failure]

    for name in selected:
        if any(result.client == name for result in results):
            continue
        results.append(_register_target(registry[name], runner, explicit=explicit))
    if not quiet:
        for result in results:
            print(_format_result(result))
    return results


def render_register_json(results: Sequence[ClientResult]) -> str:
    """Render structured schema v1 JSON for client registration outcomes."""
    registered_count = sum(1 for result in results if result.status == "OK")
    failed_count = sum(1 for result in results if result.status == "FAIL")
    skipped_count = len(results) - registered_count - failed_count
    payload = {
        "schema_version": 1,
        "action": "register",
        "all_successful": all(result.successful for result in results),
        "registered_count": registered_count,
        "failed_count": failed_count,
        "skipped_count": skipped_count,
        "clients": [
            {
                "name": result.client,
                "status": result.status,
                "message": result.message,
                "successful": result.successful,
            }
            for result in results
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def unregister_clients(
    python_exe: str,
    *,
    clients: str | None = "all",
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: Runner = run_bounded,
) -> list[ClientResult]:
    """Remove only Cortex MCP entries while preserving every other setting."""
    registry = client_registry(python_exe, environ=environ, home=home, which=which)
    selected = parse_client_selection(clients, registry)
    print("\n=== Cortex client unregistration ===")
    if not selected:
        print("[SKIP not installed] No supported clients selected.")
        return []

    results: list[ClientResult] = []
    for name in selected:
        target = registry[name]
        if not _client_is_detected(target):
            result = ClientResult(name, "SKIP", "client not installed")
        else:
            try:
                result = (
                    _unregister_claude_code(target, runner)
                    if target.name == "claude-code"
                    else _unregister_file_target(target)
                )
            except (ClientConfigError, OSError, subprocess.SubprocessError) as exc:
                result = ClientResult(name, "FAIL", str(exc))
        print(_format_result(result))
        results.append(result)
    return results


def _guard_reset_paths(config_path: Path, data_home: Path) -> tuple[Path, Path]:
    """Return absolute reset targets after enforcing the product path shape."""
    config_target = Path(os.path.abspath(config_path))
    data_target = Path(os.path.abspath(data_home))
    if (
        config_target.name != "config.toml"
        or config_target.parent.name.casefold() != "cortex"
    ):
        raise CortexConfigError(
            f"Refusing to reset unexpected config path: '{config_target}'."
        )
    if data_target.name.casefold() != "cortex" or data_target == data_target.parent:
        raise CortexConfigError(
            f"Refusing to reset unexpected data home: '{data_target}'."
        )
    return config_target, data_target


def _is_linked_directory(path: Path) -> bool:
    return is_link(path)


def _held_by_a_program(error: OSError) -> bool:
    return getattr(error, "winerror", None) in _SHARING_ERRORS


def _reason(error: OSError) -> str:
    return str(error.strerror or error).rstrip(".")


def _unfinished(path: object, error: OSError) -> str:
    """Say why a reset stopped once something may already be gone."""
    # Without a Windows error nobody knows better than to look for a program.
    if getattr(error, "winerror", None) is None or _held_by_a_program(error):
        return _RESET_UNFINISHED.format(path=path)
    return _RESET_REFUSED.format(path=path, reason=_reason(error))


def _delete(path: Path, remove: Callable[[Path], object]) -> None:
    """Delete one entry of Cortex, clearing a read-only mark that stops it.

    The mark of a link, or of what it leads to, is never touched.
    """
    cleared: set[str] = set()
    while True:
        try:
            remove(path)
            return
        except OSError as exc:
            # A folder deleted whole names the file that stopped it.
            marked = str(exc.filename or path)
            if (
                getattr(exc, "winerror", None) != _ACCESS_DENIED
                or marked in cleared
                or _is_linked_directory(Path(marked))
            ):
                raise
            cleared.add(marked)
            with suppress(OSError):
                Path(marked).chmod(stat.S_IREAD | stat.S_IWRITE)


def _delete_or_leave(
    path: Path,
    remove: Callable[[Path], object],
    data_target: Path,
    held: list[Path],
) -> bool:
    """Delete one entry, leaving a log or a metrics file that a program holds."""
    try:
        _delete(path, remove)
    except OSError as exc:
        if not (
            _held_by_a_program(exc)
            and any(path.is_relative_to(data_target / name) for name in _HELD_FILES_STAY)
        ):
            raise
        held.append(path)
        return False
    return True


def _delete_index_databases(
    data_target: Path, keep: Sequence[str], also: Sequence[Path]
) -> bool:
    """Delete every database of a vector index before anything else.

    A program that has an index open holds this file, so a refusal of the first
    one leaves the index and the settings as they were.
    """
    databases = [path for path in also if path.name == _INDEX_DATABASE]
    folder = data_target / _INDEX_DIRNAME
    kept = os.path.normcase(_INDEX_DIRNAME) in map(os.path.normcase, keep)
    if not (kept or _is_linked_directory(folder)):
        databases.insert(0, folder / _INDEX_DATABASE)
    removed = False
    for database in databases:
        try:
            _delete(database, Path.unlink)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            if removed:
                raise CortexConfigError(_unfinished(database, exc)) from exc
            if _held_by_a_program(exc):
                raise CortexConfigError(_INDEX_IN_USE) from exc
            raise CortexConfigError(
                _INDEX_REFUSED.format(path=database, reason=_reason(exc))
            ) from exc
        removed = True
    return removed


def _reset_data_home(
    data_target: Path,
    held: list[Path],
    keep: Sequence[str] = (),
    also: Sequence[Path] = (),
    emptied: Sequence[Path] = (),
) -> bool:
    """Remove generated state but keep the installer-owned model payload.

    Only the files Cortex writes and what the caller names are removed: a folder
    never goes because of its name. Returns whether anything was removed. The data
    home itself is removed only when nothing remains in it. A link is removed,
    never entered. ``held`` receives the files that a program kept.
    """
    removed = _delete_index_databases(data_target, keep, also)
    spared = {os.path.normcase(name) for name in (MODEL_CACHE_DIRNAME, *keep)}
    targets = [
        child
        for child in data_target.iterdir()
        if made_by_cortex(child.name)
        and os.path.normcase(child.name) not in spared
        and (_is_linked_directory(child) or not child.is_dir())
    ]
    for child in (*targets, *also):
        # The link test comes first: asking a target that refuses raises.
        if _is_linked_directory(child):
            remove: Callable[[Path], object] = Path.unlink
        elif child.is_dir():
            remove = shutil.rmtree
        elif child.exists():
            remove = Path.unlink
        else:
            continue
        removed = _delete_or_leave(child, remove, data_target, held) or removed
    for folder in emptied:
        if not _is_linked_directory(folder) and folder.is_dir() and not any(folder.iterdir()):
            removed = _delete_or_leave(folder, Path.rmdir, data_target, held) or removed
    if not any(data_target.iterdir()):
        data_target.rmdir()
        removed = True
    return removed


def reset_user_state(
    *,
    config_path: Path | None = None,
    data_home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    keep: Sequence[str] = (),
    also: Sequence[Path] = (),
    emptied: Sequence[Path] = (),
) -> ResetResult:
    """Delete only Cortex's generated state, never the knowledge-base folder.

    ``keep`` names further entries of the data home to leave in place, ``also``
    lists files of Cortex that lie inside one of them, and ``emptied`` the folders
    to remove when nothing is left in them.
    """
    values = dict(os.environ if environ is None else environ)
    config_target, data_target = _guard_reset_paths(
        user_config_path(values) if config_path is None else Path(config_path),
        local_data_home(values) if data_home is None else Path(data_home),
    )
    if _is_linked_directory(config_target.parent):
        raise CortexConfigError(
            f"Refusing to reset linked Cortex config directory: '{config_target.parent}'."
        )
    if _is_linked_directory(data_target):
        raise CortexConfigError(
            f"Refusing to reset linked Cortex data home: '{data_target}'."
        )
    if data_target.exists() and not data_target.is_dir():
        raise CortexConfigError(
            f"Refusing to reset non-directory Cortex data home: '{data_target}'."
        )
    if config_target.exists() and not config_target.is_file():
        raise CortexConfigError(
            f"Refusing to reset non-file Cortex config: '{config_target}'."
        )

    data_home_removed = False
    config_removed = False
    held: list[Path] = []
    try:
        if data_target.exists():
            data_home_removed = _reset_data_home(data_target, held, keep, also, emptied)
        if config_target.exists() or config_target.is_symlink():
            config_target.unlink()
            config_removed = True
    except OSError as exc:
        raise CortexConfigError(_unfinished(exc.filename or "unknown", exc)) from exc
    return ResetResult(
        config_removed=config_removed,
        data_home_removed=data_home_removed,
        held=tuple(held),
    )


def full_folder_path(text: str) -> str:
    """Return the one place a folder typed in this terminal names."""
    return os.path.abspath(os.path.expanduser(text))


def resolve_new_config(
    environ: Mapping[str, str], *, config_path: Path
) -> CortexUserConfig:
    """Resolve the configuration a new file would hold, without writing anything.

    Nothing of a present ``config_path`` is read; it only names the file in the
    messages.
    """
    absent = config_path.with_name(f"{config_path.name}.{uuid.uuid4().hex}.absent")
    try:
        loaded = load_user_config(path=absent, environ=environ, script_dir=SCRIPT_DIR)
    except CortexConfigError as exc:
        raise CortexConfigError(str(exc).replace(str(absent), str(config_path))) from exc
    return new_file_config(loaded, environ)


def create_section_folders(
    config: CortexUserConfig, environ: Mapping[str, str]
) -> bool:
    """Create the folders of the sections chosen for a new configuration."""
    if environ.get("CORTEX_INDEX_MODE", "").strip().lower() != "sections":
        return False
    kb_root = Path(require_kb_path(config.kb_path))
    for section in sorted(config.included_sections):
        try:
            (kb_root / section).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CortexConfigError(
                f"The folder of the section '{section}' cannot be created: {exc}. "
                "Nothing was deleted."
            ) from exc
    return True


def init_user_config(
    path: Path | None = None,
    environ: dict[str, str] | None = None,
    input_fn: Callable[[str], str] = input,
    *,
    output_fn: OutputFn = print,
    assume_yes: bool = False,
    require_folder: bool = False,
) -> bool:
    """Create schema-v1 user config atomically without overwriting.

    ``path`` defaults to the present ``CORTEX_CONFIG_PATH``. With
    ``require_folder``, a folder that does not exist is refused and nothing is
    written.
    """
    path = CORTEX_CONFIG_PATH if path is None else path
    if path.exists():
        print(f"[OK] Cortex user config already exists: {path}")
        return False
    values = dict(os.environ if environ is None else environ)
    kb_path = values.get("CORTEX_KB_PATH", "").strip().strip('"')
    if not kb_path and not assume_yes:
        _explain(_SetupPrompt.KNOWLEDGE_BASE, output_fn=output_fn)
        kb_path = input_fn("Path to your Cortex knowledge base: ").strip().strip('"')
    if not kb_path:
        raise CortexConfigError(
            "Cannot initialize Cortex config without kb_path. Set "
            "CORTEX_KB_PATH or provide a path interactively."
        )
    kb_path = full_folder_path(kb_path)
    if require_folder and not Path(kb_path).is_dir():
        raise CortexConfigError(
            f"The folder '{kb_path}' does not exist. Nothing was written."
        )
    values["CORTEX_KB_PATH"] = kb_path
    config = new_file_config(
        load_user_config(path=path, environ=values, script_dir=SCRIPT_DIR), values
    )
    sections_mode = create_section_folders(config, values)
    created = write_user_config_atomic(path, config)
    if created:
        print(f"[OK] Created Cortex user config: {path}")
        if sections_mode:
            print(
                "[OK] Created Cortex sections: "
                + ", ".join(sorted(config.included_sections))
            )
    return created


def offer_legacy_data_migration(
    *,
    config_path: Path | None = None,
    script_dir: Path = SCRIPT_DIR,
    environ: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: OutputFn = print,
) -> bool:
    """Offer an explicit atomic move from the repository to the data home."""
    config = load_user_config(
        path=CORTEX_CONFIG_PATH if config_path is None else config_path,
        environ=environ,
        script_dir=script_dir,
    )
    legacy = Path(script_dir) / "chroma_db"
    target = Path(config.chroma_path)
    state = migration_state(legacy, target)
    if state == "conflict":
        raise DataHomeConflictError(
            f"Both legacy index '{legacy}' and configured target '{target}' exist. "
            "Migration aborted without changing either index."
        )
    if state != "required":
        return False

    output_fn("\n=== Cortex data migration required ===")
    _explain(
        _SetupPrompt.LEGACY_MIGRATION,
        output_fn=output_fn,
        legacy=str(legacy),
        target=str(target),
    )
    answer = input_fn("Move the legacy index now? [y/N] : ").strip().lower()
    if answer not in {"y", "yes"}:
        output_fn(
            "[SKIP] Legacy index kept in place. Search and sync will refuse to "
            "open a second index until migration is completed."
        )
        return False
    moved = move_legacy_index(legacy, target)
    if moved:
        output_fn(f"[OK] Moved Cortex index to {target}")
        output_fn(f"     Rollback: close all Cortex clients and move it back to {legacy}")
    return moved


def _prompt_client_selection(
    clients: str | None,
    *,
    assume_yes: bool,
    input_fn: Callable[[str], str] = input,
    output_fn: OutputFn = print,
) -> str | None:
    """Resolve registration while preserving the detected-client default."""
    if clients is not None or assume_yes:
        return clients
    _explain(
        _SetupPrompt.CLIENTS,
        output_fn=output_fn,
        default_clients="detected clients only (press Enter)",
    )
    answer = input_fn(
        f"MCP clients [detected/all/none/registered/{','.join(CLIENT_NAMES)}] "
        "(default: detected): "
    ).strip()
    return None if not answer or answer.casefold() == "detected" else answer


def check_python(python_exe: str, *, frozen: bool = False) -> bool:
    if frozen:
        executable = Path(python_exe)
        if not executable.is_file():
            print(f"[FAIL] Standalone executable does not exist: {python_exe}")
            return False
        version = ".".join(map(str, sys.version_info[:3]))
        print(f"[OK] Standalone runtime: Python {version} in {executable.resolve()}")
        return True
    try:
        result = subprocess.run(
            [python_exe, "--version"], capture_output=True, text=True, timeout=10
        )
        if result.returncode != 0:
            print(f"[FAIL] Python command failed: {python_exe}")
            return False
        print(f"[OK] Python: {(result.stdout or result.stderr).strip()}")
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[FAIL] Python not found at {python_exe}: {exc}")
        return False


def check_packages(python_exe: str, *, frozen: bool = False) -> bool:
    ok = True
    for package in REQUIRED_PACKAGES:
        import_name = package.split("[")[0]
        if frozen:
            try:
                importlib.import_module(import_name)
                print(f"[OK] Bundled package: {package}")
            except ImportError as exc:
                print(f"[FAIL] Bundled package {package} not importable: {exc}")
                ok = False
            continue
        try:
            result = subprocess.run(
                [python_exe, "-c", f"import {import_name}; print('ok')"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if result.returncode == 0 and result.stdout.strip() == "ok":
                print(f"[OK] Package: {package}")
            else:
                print(f"[FAIL] Package {package} not importable: {result.stderr.strip()}")
                ok = False
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"[FAIL] Package {package}: {exc}")
            ok = False
    return ok


def check_user_config() -> bool:
    try:
        config = load_user_config(path=CORTEX_CONFIG_PATH, script_dir=SCRIPT_DIR)
        kb_path = require_kb_path(config.kb_path, config_path=CORTEX_CONFIG_PATH)
        ensure_index_location(
            SCRIPT_DIR / "chroma_db",
            Path(config.chroma_path),
        )
    except (CortexConfigError, CortexDataHomeError) as exc:
        print(f"[FAIL] Cortex user config: {exc}")
        return False
    except OSError as exc:
        print(f"[FAIL] Cortex user config: a location it names cannot be reached: {exc}")
        return False
    print(f"[OK] Cortex user config: {CORTEX_CONFIG_PATH}")
    print(f"     kb_path: {kb_path}")
    print(f"     chroma_path: {config.chroma_path}")
    print(f"     write_lock_path: {config.write_lock_path}")
    return True


def _entry_from_file(target: ClientTarget) -> Mapping[str, Any] | None:
    config_path = _file_config_path(target)
    if target.config_format in ("json", "json-servers"):
        key = _json_servers_key(target.config_format)
        try:
            config = _read_json_config(config_path, key)
        except ClientConfigError:
            if not target.accepts_comments:
                raise
            commented = _read_commented_config(
                config_path, key, trailing_commas=target.accepts_trailing_commas
            )
            if commented is None:
                raise
            config = commented
        servers = config.get(key, {})
    else:
        _, config = _read_toml_config(config_path)
        servers = config.get("mcp_servers", {})
    return servers.get("cortex") if isinstance(servers, dict) else None


def _validate_entry_paths(entry: Mapping[str, Any] | None) -> str | None:
    if not isinstance(entry, Mapping):
        return "Cortex MCP entry is missing"
    command = entry.get("command")
    args = entry.get("args")
    try:
        if not isinstance(command, str) or not Path(command).is_file():
            return f"Server command does not exist: {command!r}"
        if not isinstance(args, list) or not args or not isinstance(args[0], str):
            return "server argument is missing"
        # The server ignores anything after "serve".
        if args[0] == "serve":
            return None
        if not Path(args[0]).is_file():
            return f"server.py does not exist: {args[0]!r}"
    except OSError as exc:
        return f"The server cannot be checked: {exc}"
    return None


def check_clients(
    python_exe: str,
    *,
    clients: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: Runner = run_bounded,
) -> list[ClientResult]:
    """Validate registration and stored executable paths for selected clients."""
    registry = client_registry(python_exe, environ=environ, home=home, which=which)
    registered_only = (
        clients is not None and clients.strip().lower() == _SELECT_REGISTERED
    )
    selected = (
        # A client that cannot say is checked too, so that its fault is reported.
        _registered_clients(registry, runner)[0]
        if registered_only
        else parse_client_selection(clients, registry)
    )
    results: list[ClientResult] = []
    for name in selected:
        target = registry[name]
        if not _client_is_detected(target):
            result = ClientResult(name, "SKIP", "client not installed")
        elif name == "claude-code":
            try:
                current = _run_claude(target, ["mcp", "get", "cortex"], runner=runner)
                combined = current.stdout + current.stderr
                expected = [
                    str(target.entry["command"]),
                    *map(str, target.entry["args"]),
                ]
                if current.returncode == 0 and all(value in combined for value in expected):
                    result = ClientResult(name, "OK", "user-scope entry and paths are valid")
                else:
                    result = ClientResult(
                        name, "FAIL", "user-scope Cortex entry is missing or stale"
                    )
            except (OSError, subprocess.SubprocessError) as exc:
                result = ClientResult(name, "FAIL", str(exc))
        else:
            try:
                error = _validate_entry_paths(_entry_from_file(target))
                result = ClientResult(
                    name,
                    "FAIL" if error else "OK",
                    error or "Cortex entry and paths are valid",
                )
            except ClientConfigError as exc:
                result = ClientResult(name, "FAIL", str(exc))
        print(_format_result(result))
        results.append(result)
    if not selected:
        print(
            _NOTHING_REGISTERED.format(action="check")
            if registered_only
            else "[SKIP not installed] No supported clients detected."
        )
    return results


def run_check(
    python_exe: str,
    *,
    clients: str | None = None,
) -> int:
    print("\n=== Cortex installation check ===\n")
    frozen = bool(getattr(sys, "frozen", False))
    base_results = [
        check_python(python_exe, frozen=frozen),
        check_packages(python_exe, frozen=frozen),
        check_user_config(),
    ]
    client_results = check_clients(python_exe, clients=clients)
    success = all(base_results) and all(result.successful for result in client_results)
    print()
    if success:
        print("=== All checks passed. Cortex is ready. ===")
        return 0
    print("=== Some checks failed. See above for details. ===")
    return 1


def _clients_help(prog: str) -> str:
    keywords = _UNREGISTER_CLIENTS_HELP if prog.endswith("unregister") else _CLIENTS_HELP
    return (
        f"{keywords}or a comma-separated list of {', '.join(CLIENT_NAMES)} "
        "(default: detected clients)"
    )


def build_parser(prog: str = "cortex register") -> argparse.ArgumentParser:
    """Build the parser of one setup command, shared with surface proofs.

    ``cortex init``, ``register``, ``unregister`` and ``check`` each accept their
    own options only. Any other ``prog`` (a direct run of this file) gets all.
    """
    description = _COMMAND_DESCRIPTIONS.get(prog)
    complete = description is None
    parser = argparse.ArgumentParser(
        prog=prog, description=description or "Cortex MCP setup helper"
    )
    parser.set_defaults(
        python=None,
        clients=None,
        check=False,
        init=False,
        unregister=False,
        migrate_data=False,
        doctor=False,
        json=False,
        yes=False,
    )

    def mode(flag: str, command: str, text: str) -> None:
        # The dispatcher adds the flag of its own command, which help hides.
        if complete or prog == command:
            parser.add_argument(
                flag, action="store_true", help=text if complete else argparse.SUPPRESS
            )

    if complete or prog != "cortex init":
        parser.add_argument(
            "--python", help="Python executable (default: current interpreter)"
        )
        parser.add_argument("--clients", help=_clients_help(prog))
    mode("--check", "cortex check", "Validate without modifying anything")
    mode("--init", "cortex init", "Create per-user Cortex config")
    mode(
        "--unregister",
        "cortex unregister",
        "Remove Cortex MCP entries without deleting user data",
    )
    if complete or prog == "cortex register":
        parser.add_argument(
            "--migrate-data",
            action="store_true",
            help="Offer migration of a legacy repository-local Chroma index",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            help=(
                "Emit the doctor or register report as stable JSON"
                if complete
                else "Emit the report as stable JSON (with --yes)"
            ),
        )
    if complete:
        parser.add_argument(
            "--doctor",
            action="store_true",
            help="Run layered strictly read-only support diagnostics",
        )
    if prog != "cortex check":
        parser.add_argument(
            "--yes",
            action="store_true",
            help=(
                "Non-interactive: no prompts. Requires CORTEX_KB_PATH for --init and "
                "never moves a legacy index (use --migrate-data explicitly)."
                if complete
                else {
                    "cortex init": "Ask nothing; the folder comes from CORTEX_KB_PATH",
                    "cortex register": "Ask nothing and never move a legacy index",
                    "cortex unregister": "Ask nothing",
                }[prog]
            ),
        )
    return parser


def _closed_input(_prompt: str) -> str:
    raise EOFError


def _init_from_command(
    input_fn: Callable[[str], str], output_fn: OutputFn, *, assume_yes: bool
) -> None:
    """Run ``init``, which needs a folder that exists and someone to name it."""
    if input_fn is input:
        if sys.stdin is None:
            input_fn = _closed_input
        elif not sys.stdin.isatty():
            # A piped path is still read; the guidance and prompt are for a person.
            input_fn, output_fn = lambda _prompt: input(), lambda _message: None
    try:
        init_user_config(
            input_fn=input_fn,
            output_fn=output_fn,
            assume_yes=assume_yes,
            require_folder=True,
        )
    except EOFError as exc:
        raise CortexConfigError(_NEEDS_TERMINAL) from exc


def main(
    argv: Sequence[str] | None = None,
    *,
    input_fn: Callable[[str], str] = input,
    output_fn: OutputFn = print,
    prog: str = "cortex setup",
) -> None:
    parser = build_parser(prog=prog)
    args = parser.parse_args(argv)
    python_exe = args.python or detect_python()
    register_json = (
        args.json
        and args.yes
        and not args.doctor
        and not args.init
        and not args.migrate_data
        and not args.unregister
        and not args.check
    )

    try:
        if args.json and not args.doctor and not register_json:
            parser.error("--json requires --doctor or --yes during register")
        if args.doctor:
            from doctor import main as doctor_main

            doctor_args = ["--python", python_exe]
            if args.json:
                doctor_args.append("--json")
            raise SystemExit(doctor_main(doctor_args))
        if args.init:
            _init_from_command(input_fn, output_fn, assume_yes=args.yes)
            raise SystemExit(0)
        if args.migrate_data:
            offer_legacy_data_migration(input_fn=input_fn, output_fn=output_fn)
            raise SystemExit(0)
        if args.unregister:
            clients = args.clients if args.clients is not None else "all"
            results = unregister_clients(python_exe, clients=clients)
            raise SystemExit(0 if all(result.successful for result in results) else 1)
        if args.check:
            raise SystemExit(run_check(python_exe, clients=args.clients))
        if not args.yes:
            offer_legacy_data_migration(input_fn=input_fn, output_fn=output_fn)
        clients = _prompt_client_selection(
            args.clients,
            assume_yes=args.yes,
            input_fn=input_fn,
            output_fn=output_fn,
        )
        results = register_clients(python_exe, clients=clients, quiet=register_json)
        if register_json:
            print(render_register_json(results))
        raise SystemExit(0 if all(result.successful for result in results) else 1)
    except (ClientConfigError, CortexConfigError, CortexDataHomeError) as exc:
        if register_json:
            sys.stderr.write(f"[FAIL] {exc}\n")
        else:
            print(f"[FAIL] {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
