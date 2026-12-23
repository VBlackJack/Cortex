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
"""CLI for reading and mutating the Cortex user configuration.

With ``--json`` every operation speaks the versioned machine contract and a
mutation requires the hash of the file it changes. Without it the same
operation is rendered for a person, and the current hash is read just before.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from config_contract import (
    ConfigError,
    ConfigErrorCode,
    ConfigGetReport,
    ConfigRootMutationReport,
    ConfigRootsReport,
    ConfigSetReport,
    ConfigValues,
    SectionRootEntry,
    ServerConfigReport,
    ServerConfigValues,
    ServerModeSetReport,
)
from confluence_writer.constants import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_INVALID_INPUT,
    EXIT_LOCKED,
    EXIT_OK,
)
from daemon_contract import SERVER_MODES
from folder_guard import same_folder
from index_contract import ROOT_SECTION
from section_roots import locate_section
from user_config import (
    CortexConfigError,
    CortexUserConfig,
    load_user_config,
    user_config_path,
)
from user_config_mutation import (
    UserConfigConflictError,
    UserConfigInvalidBaseError,
    UserConfigLockedError,
    UserConfigMutationError,
    UserConfigMutationResult,
    UserConfigSnapshot,
    UserConfigUnreadableError,
    UserConfigValidationError,
    read_user_config_snapshot,
    write_section_root_cas,
    write_server_settings_cas,
    write_user_config_cas,
)

_OPERATION_GET = "get"
_OPERATION_SET = "set"
_OPERATION_ROOTS = "roots"
_OPERATION_SET_ROOT = "set-root"
_OPERATION_CLEAR_ROOT = "clear-root"
_OPERATION_SERVER = "server"
_OPERATION_SET_SERVER_MODE = "set-server-mode"
_ROOT_OPERATION_NAMES = {
    _OPERATION_SET_ROOT: "config_set_root",
    _OPERATION_CLEAR_ROOT: "config_clear_root",
}
# Mutations whose --json form requires the caller's hash, enforced by the parser.
# `set` accepts --expect-absent as well and answers with its own JSON refusal.
_HASH_REQUIRED_OPERATIONS = (
    _OPERATION_SET_ROOT,
    _OPERATION_CLEAR_ROOT,
    _OPERATION_SET_SERVER_MODE,
)
_KB_PATH_VARIABLE = "CORTEX_KB_PATH"
_NEXT_SYNC = "Next: cortex sync"
_NEXT_SERVER_MODE = "Restart your AI tools."
_FAILURE_TEXTS = {
    "invalid_argument": "That value is not accepted.",
    "hash_mismatch": "The settings were changed by someone else meanwhile. "
    "Nothing was written: run the command again.",
    "locked": "The settings are being changed by another process. Try again.",
    "invalid_configuration": "The settings file is absent or invalid. Fix it first: cortex setup",
    "validation_failed": "The new settings could not be checked, so they were not saved.",
    "write_failed": "The settings file could not be written.",
}


def _values(config: CortexUserConfig) -> ConfigValues:
    return ConfigValues(
        schema_version=config.schema_version,
        kb_path=config.kb_path,
        chroma_path=config.chroma_path,
        index_whole_folder=config.index_whole_folder,
        included_sections=tuple(sorted(config.included_sections)),
        excluded_dirs=tuple(sorted(config.excluded_dirs)),
        exclude_files=tuple(sorted(config.exclude_files)),
        max_markdown_file_size_bytes=config.max_markdown_file_size_bytes,
        max_pdf_size_bytes=config.max_pdf_size_bytes,
        write_lock_path=config.write_lock_path,
        write_lock_timeout_seconds=config.write_lock_timeout_seconds,
    )


def _error(code: ConfigErrorCode, phase: str) -> ConfigError:
    return ConfigError(code=code, phase=phase, path=None)


def _write_report(
    report: (
        ConfigGetReport
        | ConfigSetReport
        | ConfigRootsReport
        | ConfigRootMutationReport
        | ServerConfigReport
        | ServerModeSetReport
    ),
) -> None:
    sys.stdout.write(report.model_dump_json(indent=2) + "\n")


def _folder_warnings(kb_path: str, environ: Mapping[str, str]) -> list[str]:
    """Say why the folder just recorded may not be the one Cortex reads."""
    warnings = []
    override = environ.get(_KB_PATH_VARIABLE, "").strip().strip('"')
    if override and not same_folder(override, kb_path):
        warnings.append(
            f"{_KB_PATH_VARIABLE} is set to {override} and wins over this setting: "
            "remove the variable to use the new folder."
        )
    if not os.path.isdir(kb_path):
        warnings.append(f"This folder does not exist yet: {kb_path}")
    return warnings


def _write_mutation(
    namespace: argparse.Namespace,
    environ: Mapping[str, str],
    report: ConfigSetReport | ConfigRootMutationReport | ServerModeSetReport,
    reason: str | None = None,
    invalid_backup: Path | None = None,
) -> None:
    """Emit one mutation outcome in the form the caller asked for."""
    if namespace.json:
        _write_report(report)
        return
    if report.error is not None:
        sys.stderr.write(_FAILURE_TEXTS.get(report.error.code, "The change failed.") + "\n")
        if reason:
            sys.stderr.write(reason + "\n")
        return
    if not report.changed:
        lines = ["Nothing to change."]
        if isinstance(report, ConfigSetReport):
            lines.extend(_folder_warnings(namespace.kb_path.strip(), environ))
        sys.stdout.write("\n".join(lines) + "\n")
        return
    if isinstance(report, ConfigSetReport):
        lines = [f"Documents folder set to {namespace.kb_path.strip()}"]
        if invalid_backup is not None:
            lines.append(
                f"The previous settings file was invalid. It was rebuilt from the defaults; "
                f"the old one is kept in {invalid_backup}"
            )
        lines.extend(_folder_warnings(namespace.kb_path.strip(), environ))
        lines.append(_NEXT_SYNC)
    elif isinstance(report, ConfigRootMutationReport):
        where = report.root or "its folder of the documents folder"
        lines = [f"{report.section} is now read from {where}", _NEXT_SYNC]
    else:
        lines = [f"Server mode set to {namespace.mode}", _NEXT_SERVER_MODE]
    sys.stdout.write("\n".join(lines) + "\n")


def _write_unreadable(error: CortexConfigError) -> None:
    # The error names the settings file itself.
    sys.stderr.write(f"The settings file cannot be read: {error}\n")


def _human_snapshot(environ: Mapping[str, str]) -> UserConfigSnapshot | None:
    """Read the file for a person, or print why it cannot be used and return None."""
    target = user_config_path(environ)
    try:
        snapshot = read_user_config_snapshot(target, environ=environ)
    except CortexConfigError as exc:
        _write_unreadable(exc)
        return None
    if snapshot.config is None:
        sys.stderr.write(
            f"The settings file is invalid: {snapshot.error}\nSettings file: {target}\n"
        )
        return None
    return snapshot


def _documents_line(config: CortexUserConfig, environ: Mapping[str, str]) -> str:
    override = environ.get(_KB_PATH_VARIABLE, "").strip().strip('"')
    if override:
        return f"Documents folder: {override} (from the {_KB_PATH_VARIABLE} variable)"
    if config.kb_path:
        return f"Documents folder: {config.kb_path} (from the settings file)"
    return "Documents folder: not set"


def _server_lines(config: CortexUserConfig) -> list[str]:
    return [
        f"Server mode: {config.server_mode}",
        f"Idle delay: {config.server_idle_timeout_seconds} seconds",
    ]


def _listed(names: frozenset[str]) -> str:
    return ", ".join(sorted(names)) or "none"


def _show_get(environ: Mapping[str, str]) -> int:
    snapshot = _human_snapshot(environ)
    if snapshot is None or snapshot.config is None:
        return EXIT_INVALID_INPUT
    config = snapshot.config
    if not snapshot.present:
        sys.stdout.write(
            f"Settings file: {user_config_path(environ)} (not created yet)\n"
            f"{_documents_line(config, environ)}\n"
            "Next: cortex setup\n"
        )
        return EXIT_OK
    lines = [
        f"Settings file: {user_config_path(environ)}",
        _documents_line(config, environ),
    ]
    if config.index_whole_folder:
        lines.append("Mode: whole folder")
    else:
        lines.append("Mode: sections")
        lines.append(f"Searched folders: {_listed(config.included_sections)}")
    lines.append(f"Excluded folders: {_listed(config.excluded_dirs)}")
    lines.append(f"Excluded files: {_listed(config.exclude_files)}")
    lines.extend(_server_lines(config))
    sys.stdout.write("\n".join(lines) + "\n")
    return EXIT_OK


def _show_roots(environ: Mapping[str, str]) -> int:
    snapshot = _human_snapshot(environ)
    if snapshot is None or snapshot.config is None:
        return EXIT_INVALID_INPUT
    try:
        config = load_user_config(environ=environ)
    except CortexConfigError as exc:
        sys.stderr.write(f"{exc}\n")
        return EXIT_INVALID_INPUT
    lines = [_documents_line(snapshot.config, environ)]
    for entry in _section_entries(config):
        name = "whole folder" if entry.section == ROOT_SECTION else entry.section
        marks = ["(mounted)"] if entry.mounted else []
        if not entry.exists:
            marks.append("folder missing")
        lines.append("  " + "  ".join([name, entry.root or "no folder", *marks]))
    sys.stdout.write("\n".join(lines) + "\n")
    return EXIT_OK


def _show_server(environ: Mapping[str, str]) -> int:
    snapshot = _human_snapshot(environ)
    if snapshot is None or snapshot.config is None:
        return EXIT_INVALID_INPUT
    sys.stdout.write("\n".join(_server_lines(snapshot.config)) + "\n")
    return EXIT_OK


def _read_current_hash(namespace: argparse.Namespace, environ: Mapping[str, str]) -> int | None:
    """Give a mutation typed by a person the hash of the file as it is now.

    Return the exit code, after saying why, when the change cannot be made: the
    settings file cannot be read, or the change needs one and there is none.
    """
    if namespace.json or namespace.expected_hash is not None:
        return None
    if getattr(namespace, "expect_absent", False):
        return None
    try:
        snapshot = read_user_config_snapshot(user_config_path(environ), environ=environ)
    except CortexConfigError as exc:
        _write_unreadable(exc)
        return EXIT_ERROR
    if namespace.operation == _OPERATION_SET:
        namespace.expect_absent = snapshot.content_hash is None
    elif not snapshot.present:
        sys.stderr.write("There is no settings file yet. Next: cortex setup\n")
        return EXIT_INVALID_INPUT
    namespace.expected_hash = snapshot.content_hash
    return None


def _get(environ: Mapping[str, str]) -> int:
    target = user_config_path(environ)
    try:
        snapshot = read_user_config_snapshot(target, environ=environ)
    except CortexConfigError:
        # Not proven absent: a file that cannot be read is reported as present.
        report = ConfigGetReport(
            present=True,
            content_hash=None,
            valid=False,
            error=_error("invalid_configuration", "validate"),
            values=None,
        )
    else:
        valid = snapshot.config is not None
        report = ConfigGetReport(
            present=snapshot.present,
            content_hash=snapshot.content_hash,
            valid=valid,
            error=None if valid else _error("invalid_configuration", "validate"),
            values=_values(snapshot.config) if snapshot.config is not None else None,
        )
    _write_report(report)
    return EXIT_OK


def _set_failure(
    *,
    status: str,
    code: ConfigErrorCode,
    phase: str,
    snapshot: UserConfigSnapshot | None = None,
) -> ConfigSetReport:
    content_hash = snapshot.content_hash if snapshot is not None else None
    return ConfigSetReport(
        status=status,
        changed=False,
        previous_content_hash=content_hash,
        content_hash=content_hash,
        backup_written=False,
        rebuilt_from_defaults=False,
        restart_required=False,
        reindex_required=False,
        error=_error(code, phase),
    )


def _safe_snapshot(
    environ: Mapping[str, str],
) -> UserConfigSnapshot | None:
    try:
        return read_user_config_snapshot(user_config_path(environ), environ=environ)
    except CortexConfigError:
        return None


def _set(
    namespace: argparse.Namespace,
    environ: Mapping[str, str],
) -> int:
    has_hash = namespace.expected_hash is not None
    if namespace.expect_absent == has_hash or not namespace.kb_path.strip():
        _write_mutation(
            namespace,
            environ,
            _set_failure(
                status="failed",
                code="invalid_argument",
                phase="validate",
            ),
        )
        return EXIT_INVALID_INPUT
    reason = None
    invalid_backup = None
    expected_hash = None if namespace.expect_absent else namespace.expected_hash
    target = user_config_path(environ)
    try:
        result = write_user_config_cas(
            target,
            kb_path=namespace.kb_path,
            expected_hash=expected_hash,
            environ=environ,
        )
    except ValueError as exc:
        reason = str(exc)
        report = _set_failure(
            status="failed",
            code="invalid_argument",
            phase="validate",
        )
        exit_code = EXIT_INVALID_INPUT
    except UserConfigConflictError:
        report = _set_failure(
            status="conflict",
            code="hash_mismatch",
            phase="compare",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_CONFLICT
    except UserConfigLockedError:
        report = _set_failure(
            status="locked",
            code="locked",
            phase="lock",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_LOCKED
    except UserConfigUnreadableError as exc:
        reason = str(exc)
        report = _set_failure(status="failed", code="invalid_configuration", phase="validate")
        exit_code = EXIT_ERROR
    except UserConfigValidationError:
        report = _set_failure(
            status="failed",
            code="validation_failed",
            phase="validate",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_ERROR
    except (OSError, UserConfigMutationError):
        report = _set_failure(
            status="failed",
            code="write_failed",
            phase="write",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_ERROR
    else:
        previous_kb_path = (
            result.previous.config.kb_path if result.previous.config is not None else None
        )
        current_kb_path = (
            result.current.config.kb_path if result.current.config is not None else None
        )
        reindex_required = result.rebuilt_from_defaults or (
            result.changed and previous_kb_path != current_kb_path
        )
        report = ConfigSetReport(
            status="succeeded" if result.changed else "unchanged",
            changed=result.changed,
            previous_content_hash=result.previous.content_hash,
            content_hash=result.current.content_hash,
            backup_written=result.backup_written,
            rebuilt_from_defaults=result.rebuilt_from_defaults,
            restart_required=result.changed,
            reindex_required=reindex_required,
            error=None,
        )
        invalid_backup = result.invalid_backup
        exit_code = EXIT_OK
    _write_mutation(namespace, environ, report, reason, invalid_backup)
    return exit_code


def _section_entries(config: CortexUserConfig) -> tuple[SectionRootEntry, ...]:
    names = (
        [ROOT_SECTION] if config.index_whole_folder else sorted(config.included_sections)
    )
    entries = []
    for name in names:
        mount = config.section_roots.get(name)
        if mount is None and not config.kb_path:
            entries.append(SectionRootEntry(section=name, root=None, mounted=False, exists=False))
            continue
        location = locate_section(Path(config.kb_path or ""), name, config.section_roots)
        entries.append(
            SectionRootEntry(
                section=name,
                root=str(location.directory),
                mounted=location.mounted,
                exists=os.path.isdir(location.directory),
            )
        )
    return tuple(entries)


def _roots(environ: Mapping[str, str]) -> int:
    target = user_config_path(environ)
    try:
        snapshot = read_user_config_snapshot(target, environ=environ)
    except CortexConfigError:
        snapshot = None
    config = snapshot.config if snapshot is not None else None
    report = ConfigRootsReport(
        present=snapshot.present if snapshot is not None else True,
        content_hash=snapshot.content_hash if snapshot is not None else None,
        valid=config is not None,
        error=None if config is not None else _error("invalid_configuration", "validate"),
        kb_path=config.kb_path if config is not None else None,
        index_whole_folder=config.index_whole_folder if config is not None else None,
        sections=_section_entries(config) if config is not None else (),
    )
    _write_report(report)
    return EXIT_OK


def _root_failure(
    namespace: argparse.Namespace,
    *,
    status: str,
    code: ConfigErrorCode,
    phase: str,
    snapshot: UserConfigSnapshot | None = None,
) -> ConfigRootMutationReport:
    content_hash = snapshot.content_hash if snapshot is not None else None
    return ConfigRootMutationReport(
        operation=_ROOT_OPERATION_NAMES[namespace.operation],
        status=status,
        section=namespace.section,
        root=None,
        changed=False,
        previous_content_hash=content_hash,
        content_hash=content_hash,
        backup_written=False,
        restart_required=False,
        error=_error(code, phase),
    )


def _root_success(
    namespace: argparse.Namespace, result: UserConfigMutationResult
) -> ConfigRootMutationReport:
    current = result.current.config
    root = current.section_roots.get(namespace.section) if current is not None else None
    return ConfigRootMutationReport(
        operation=_ROOT_OPERATION_NAMES[namespace.operation],
        status="succeeded" if result.changed else "unchanged",
        section=namespace.section,
        root=root,
        changed=result.changed,
        previous_content_hash=result.previous.content_hash,
        content_hash=result.current.content_hash,
        backup_written=result.backup_written,
        restart_required=result.changed,
        error=None,
    )


def _mutate_root(namespace: argparse.Namespace, environ: Mapping[str, str]) -> int:
    clearing = namespace.operation == _OPERATION_CLEAR_ROOT
    requested_root = None if clearing else namespace.root
    blank_root = requested_root is not None and not requested_root.strip()
    if not namespace.section.strip() or blank_root:
        _write_mutation(
            namespace,
            environ,
            _root_failure(namespace, status="failed", code="invalid_argument", phase="validate"),
        )
        return EXIT_INVALID_INPUT
    reason = None
    try:
        result = write_section_root_cas(
            user_config_path(environ),
            section=namespace.section,
            root=requested_root,
            expected_hash=namespace.expected_hash,
            environ=environ,
        )
    except ValueError as exc:
        reason = str(exc)
        report = _root_failure(
            namespace, status="failed", code="invalid_argument", phase="validate"
        )
        exit_code = EXIT_INVALID_INPUT
    except UserConfigConflictError:
        report = _root_failure(
            namespace,
            status="conflict",
            code="hash_mismatch",
            phase="compare",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_CONFLICT
    except UserConfigLockedError:
        report = _root_failure(
            namespace,
            status="locked",
            code="locked",
            phase="lock",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_LOCKED
    except UserConfigInvalidBaseError as exc:
        reason = str(exc) if isinstance(exc, UserConfigUnreadableError) else None
        report = _root_failure(
            namespace,
            status="failed",
            code="invalid_configuration",
            phase="validate",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_ERROR
    except UserConfigValidationError:
        report = _root_failure(
            namespace,
            status="failed",
            code="validation_failed",
            phase="validate",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_ERROR
    except (OSError, UserConfigMutationError):
        report = _root_failure(
            namespace,
            status="failed",
            code="write_failed",
            phase="write",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_ERROR
    else:
        report = _root_success(namespace, result)
        exit_code = EXIT_OK
    _write_mutation(namespace, environ, report, reason)
    return exit_code


def _server_values(config: CortexUserConfig) -> ServerConfigValues:
    return ServerConfigValues(
        mode=config.server_mode,
        idle_timeout_seconds=config.server_idle_timeout_seconds,
    )


def _server(environ: Mapping[str, str]) -> int:
    target = user_config_path(environ)
    try:
        snapshot = read_user_config_snapshot(target, environ=environ)
    except CortexConfigError:
        snapshot = None
    config = snapshot.config if snapshot is not None else None
    report = ServerConfigReport(
        present=snapshot.present if snapshot is not None else True,
        content_hash=snapshot.content_hash if snapshot is not None else None,
        valid=config is not None,
        error=None if config is not None else _error("invalid_configuration", "validate"),
        values=_server_values(config) if config is not None else None,
    )
    _write_report(report)
    return EXIT_OK


def _server_mode_failure(
    *,
    status: str,
    code: ConfigErrorCode,
    phase: str,
    snapshot: UserConfigSnapshot | None = None,
) -> ServerModeSetReport:
    content_hash = snapshot.content_hash if snapshot is not None else None
    config = snapshot.config if snapshot is not None else None
    return ServerModeSetReport(
        status=status,
        changed=False,
        previous_content_hash=content_hash,
        content_hash=content_hash,
        backup_written=False,
        restart_required=False,
        error=_error(code, phase),
        values=_server_values(config) if config is not None else None,
    )


def _set_server_mode(namespace: argparse.Namespace, environ: Mapping[str, str]) -> int:
    reason = None
    try:
        result = write_server_settings_cas(
            user_config_path(environ),
            mode=namespace.mode,
            expected_hash=namespace.expected_hash,
            environ=environ,
        )
    except ValueError as exc:
        reason = str(exc)
        report = _server_mode_failure(status="failed", code="invalid_argument", phase="validate")
        exit_code = EXIT_INVALID_INPUT
    except UserConfigConflictError:
        report = _server_mode_failure(
            status="conflict",
            code="hash_mismatch",
            phase="compare",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_CONFLICT
    except UserConfigLockedError:
        report = _server_mode_failure(
            status="locked", code="locked", phase="lock", snapshot=_safe_snapshot(environ)
        )
        exit_code = EXIT_LOCKED
    except UserConfigInvalidBaseError as exc:
        reason = str(exc) if isinstance(exc, UserConfigUnreadableError) else None
        report = _server_mode_failure(
            status="failed",
            code="invalid_configuration",
            phase="validate",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_ERROR
    except UserConfigValidationError:
        report = _server_mode_failure(
            status="failed",
            code="validation_failed",
            phase="validate",
            snapshot=_safe_snapshot(environ),
        )
        exit_code = EXIT_ERROR
    except (OSError, UserConfigMutationError):
        report = _server_mode_failure(
            status="failed", code="write_failed", phase="write", snapshot=_safe_snapshot(environ)
        )
        exit_code = EXIT_ERROR
    else:
        current = result.current.config
        report = ServerModeSetReport(
            status="succeeded" if result.changed else "unchanged",
            changed=result.changed,
            previous_content_hash=result.previous.content_hash,
            content_hash=result.current.content_hash,
            backup_written=result.backup_written,
            restart_required=result.changed,
            error=None,
            values=_server_values(current) if current is not None else None,
        )
        exit_code = EXIT_OK
    _write_mutation(namespace, environ, report, reason)
    return exit_code


_JSON_HELP = "Emit the machine-readable JSON contract"


class _ConfigParser(argparse.ArgumentParser):
    """Root parser that keeps the hash mandatory for every JSON mutation."""

    mutation_parsers: dict[str, argparse.ArgumentParser]

    def parse_args(self, *args: Any, **kwargs: Any) -> Any:
        parsed = super().parse_args(*args, **kwargs)
        if (
            parsed.operation in _HASH_REQUIRED_OPERATIONS
            and parsed.json
            and parsed.expected_hash is None
        ):
            self.mutation_parsers[parsed.operation].error(
                "the following arguments are required: --expected-hash"
            )
        return parsed


def build_parser() -> argparse.ArgumentParser:
    """Build the configuration command line the desktop client and the proofs share."""
    parser = _ConfigParser(
        prog="cortex config",
        description="Show or change the settings. With --json, the atomic contract "
        "used by Cortex Companion. With no operation, show the settings.",
    )
    subparsers = parser.add_subparsers(dest="operation", parser_class=argparse.ArgumentParser)
    parser.set_defaults(operation=_OPERATION_GET, json=False)
    get_parser = subparsers.add_parser(_OPERATION_GET, help="Show the settings")
    get_parser.add_argument("--json", action="store_true", help=_JSON_HELP)
    set_parser = subparsers.add_parser(_OPERATION_SET, help="Change the documents folder")
    set_parser.add_argument("--json", action="store_true", help=_JSON_HELP)
    set_parser.add_argument(
        "--expected-hash",
        help="Hash returned by `get`; the write is refused when the file changed",
    )
    set_parser.add_argument(
        "--expect-absent",
        action="store_true",
        help="Require that no configuration file exists yet (first write)",
    )
    set_parser.add_argument(
        "--kb-path",
        required=True,
        help="Absolute path of the documents folder to record",
    )
    roots_parser = subparsers.add_parser(
        _OPERATION_ROOTS,
        help="Show the folder each section is read from",
    )
    roots_parser.add_argument("--json", action="store_true", help=_JSON_HELP)
    set_root_parser = subparsers.add_parser(
        _OPERATION_SET_ROOT,
        help="Read one section from a folder outside the documents folder",
    )
    set_root_parser.add_argument("section", help="Name of a searched section")
    set_root_parser.add_argument("root", help="Absolute path of the folder that holds it")
    clear_root_parser = subparsers.add_parser(
        _OPERATION_CLEAR_ROOT,
        help="Return one section to its folder under the documents folder",
    )
    clear_root_parser.add_argument("section", help="Name of the mounted section")
    server_parser = subparsers.add_parser(
        _OPERATION_SERVER,
        help="Show how `cortex serve` runs, and the idle delay",
    )
    server_parser.add_argument("--json", action="store_true", help=_JSON_HELP)
    mode_parser = subparsers.add_parser(
        _OPERATION_SET_SERVER_MODE,
        help="Choose per-client or shared serving",
    )
    mode_parser.add_argument("mode", choices=SERVER_MODES, help="Server mode to record")
    mutations = {
        _OPERATION_SET_ROOT: set_root_parser,
        _OPERATION_CLEAR_ROOT: clear_root_parser,
        _OPERATION_SET_SERVER_MODE: mode_parser,
    }
    for mutation_parser in mutations.values():
        mutation_parser.add_argument("--json", action="store_true", help=_JSON_HELP)
        mutation_parser.add_argument(
            "--expected-hash",
            help="Hash returned by `get`; required with --json, the write is refused "
            "when the file changed",
        )
    parser.mutation_parsers = mutations
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Show or change the user configuration."""
    namespace = build_parser().parse_args(argv)
    values = os.environ if environ is None else environ
    if namespace.operation == _OPERATION_GET:
        return _get(values) if namespace.json else _show_get(values)
    if namespace.operation == _OPERATION_ROOTS:
        return _roots(values) if namespace.json else _show_roots(values)
    if namespace.operation == _OPERATION_SERVER:
        return _server(values) if namespace.json else _show_server(values)
    refused = _read_current_hash(namespace, values)
    if refused is not None:
        return refused
    if namespace.operation in _ROOT_OPERATION_NAMES:
        return _mutate_root(namespace, values)
    if namespace.operation == _OPERATION_SET_SERVER_MODE:
        return _set_server_mode(namespace, values)
    return _set(namespace, values)


if __name__ == "__main__":
    raise SystemExit(main())
