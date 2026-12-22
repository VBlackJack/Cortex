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
"""Thin console dispatcher for existing Cortex command entry points."""

from __future__ import annotations

import runtime_env as runtime_env

import argparse
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING

from _version import __version__
from confluence_writer.constants import (
    EXIT_ERROR,
    EXIT_INTERRUPTED,
    EXIT_INVALID_INPUT,
    EXIT_OK,
)
from daemon_contract import SERVER_MODE_PER_CLIENT, SERVER_MODE_SHARED
from stdio_encoding import force_utf8_stdio
from sync_contract import SyncError, build_sync_failure_report

if TYPE_CHECKING:
    from user_config import CortexConfigError

# One line per public subcommand, rendered by `cortex --help`. Keep this table
# and the command table in both READMEs describing the same surface.
_COMMANDS: tuple[tuple[str, str], ...] = (
    ("serve", "Run the MCP server over stdio, or relay to the shared daemon (MCP clients)."),
    ("sync", "Incrementally index the knowledge base and the current generation."),
    ("status", "Say whether the index is up to date, and if not, why."),
    ("search", "Search the index from the console, the debugging twin of the MCP tool."),
    ("ingestion", "Report ingestion source health and whether a catch-up is due."),
    ("confluence", "Store the Confluence PAT or run the allowlisted writer."),
    ("bundle", "Describe or verify an encrypted portable archive."),
    ("config", "Read or change the configuration through the atomic JSON contract."),
    (
        "daemon",
        "Run, inspect or stop the shared per-user server (installer: shared, config: per-client).",
    ),
    ("doctor", "Diagnose the installation without writing anything."),
    ("profile", "Validate, export, or apply non-secret team configuration profiles."),
    ("purge", "Delete local Cortex indexes, snapshots, logs, config, and credentials."),
    ("stats", "Show local anonymized search and sync adoption metrics."),
    ("setup", "Initialize the config, register MCP clients, and build the index."),
    ("init", "Create the per-user configuration only."),
    ("register", "Add Cortex to the detected MCP clients."),
    ("unregister", "Remove Cortex from the detected MCP clients."),
    ("check", "Verify that the installation is usable."),
)


# argparse exits with this status on a usage error. Cortex reserves 2 for lock
# contention, so the dispatcher translates it before a machine client sees it.
_ARGPARSE_USAGE_EXIT = 2

# Set by the frozen launcher when it already tried the shared-daemon relay and fell
# back, so `serve` does not repeat the relay (a second spawn and a second wait budget).
# A module attribute, not an environment variable: the daemon config fingerprint
# hashes every CORTEX_* variable.
relay_already_attempted = False


def _exit_code_from(exc: SystemExit) -> int:
    """Translate a SystemExit raised by a subcommand into a Cortex exit code."""
    code = exc.code
    if code is None:
        return EXIT_OK
    if not isinstance(code, int):
        # sys.exit accepts a message; it was already written to stderr.
        return EXIT_ERROR
    if code == _ARGPARSE_USAGE_EXIT:
        return EXIT_INVALID_INPUT
    return code


def _run_setup(arguments: list[str], *, prog: str) -> int:
    from setup_config import main as setup_main

    try:
        setup_main(arguments, prog=prog)
    except SystemExit as exc:
        return _exit_code_from(exc)
    return EXIT_OK


def _requested_sync_section(arguments: list[str]) -> str | None:
    """Read the optional section from the canonical sync argument order."""
    if arguments and not arguments[0].startswith("-"):
        return arguments[0]
    return None


def _handle_sync_configuration_error(
    arguments: list[str],
    error: CortexConfigError,
) -> int:
    """Render an import-time configuration failure for the requested output mode."""
    if "--json" not in arguments:
        sys.stderr.write(f"Cortex sync error: {error}\n")
        return EXIT_INVALID_INPUT
    report = build_sync_failure_report(
        requested_section=_requested_sync_section(arguments),
        index_whole_folder=False,
        included_ingestion_documents=False,
        error=SyncError(code="invalid_configuration", phase="validate", path=None),
        status="failed",
        recommendation="none",
    )
    sys.stdout.write(report.model_dump_json(indent=2) + "\n")
    return EXIT_INVALID_INPUT


def _serve_mode() -> str:
    """Return the configured `[server] mode`; an unreadable configuration means per-client.

    Per-client mode then reports the configuration error exactly as it always did.
    """
    from user_config import CortexConfigError, load_user_config

    try:
        return load_user_config().server_mode
    except CortexConfigError:
        return SERVER_MODE_PER_CLIENT


def build_parser() -> argparse.ArgumentParser:
    """Build the root parser: the version flag and one bare entry per subcommand.

    The subcommands carry no options here; each one parses its own arguments,
    which is why callers use `parse_known_args` and forward the remainder.
    """
    parser = argparse.ArgumentParser(
        prog="cortex",
        description="Local multi-client RAG server over the Model Context Protocol.",
        epilog="Run `cortex <command> --help` for the options of one command.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        metavar="<command>",
    )
    for name, summary in _COMMANDS:
        subparsers.add_parser(name, add_help=False, help=summary)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch a Cortex subcommand without duplicating domain logic."""
    force_utf8_stdio()
    namespace, arguments = build_parser().parse_known_args(argv)
    try:
        return _dispatch(namespace, arguments)
    except KeyboardInterrupt:
        # Ctrl+C is a request, not a fault: no traceback, a stable exit code.
        # The write lock is a context manager, so it is already released.
        sys.stderr.write("Cortex: interrupted.\n")
        return EXIT_INTERRUPTED
    except SystemExit as exc:
        # Help and explicit exits keep their status; only the usage error is
        # translated, because its raw status means lock contention to callers.
        if exc.code != _ARGPARSE_USAGE_EXIT:
            raise
        return EXIT_INVALID_INPUT


def _dispatch(namespace: argparse.Namespace, arguments: list[str]) -> int:
    """Run the selected subcommand and return its exit code."""
    if namespace.command == "bundle":
        from bundle_command import main as bundle_main

        return bundle_main(arguments)
    if namespace.command == "config":
        from config_command import main as config_main

        return config_main(arguments)
    if namespace.command == "daemon":
        from daemon_command import main as daemon_main

        return daemon_main(arguments)
    if namespace.command == "profile":
        from profile_command import main as profile_main

        return profile_main(arguments)
    if namespace.command == "purge":
        from purge_command import main as purge_main

        return purge_main(arguments)
    if namespace.command == "stats":
        from stats_command import main as stats_main

        return stats_main(arguments)
    if namespace.command == "status":
        from status_command import main as status_main

        return status_main(arguments)

    if (
        namespace.command == "serve"
        and not relay_already_attempted
        and _serve_mode() == SERVER_MODE_SHARED
    ):
        # The relay loads neither the server nor the model; it returns False,
        # having read nothing, when this process must serve per-client after all.
        from daemon_relay import run_relay

        if run_relay():
            return 0

    from offline_models import activate_if_embedded

    activate_if_embedded()

    if namespace.command == "serve":
        from server import run_stdio

        run_stdio()
        return 0
    if namespace.command == "sync":
        from user_config import CortexConfigError

        try:
            from indexer import main as sync_main
        except CortexConfigError as exc:
            return _handle_sync_configuration_error(arguments, exc)

        return sync_main(arguments, prog="cortex sync")
    if namespace.command == "search":
        from user_config import CortexConfigError

        try:
            from indexer import search_main
        except CortexConfigError as exc:
            sys.stderr.write(f"Cortex search error: {exc}\n")
            return EXIT_INVALID_INPUT

        return search_main(arguments, prog="cortex search")
    if namespace.command == "ingestion":
        from ingestion.cli import main as ingestion_main

        return ingestion_main(arguments)
    if namespace.command == "confluence":
        from confluence_writer.cli import main as confluence_main

        return confluence_main(arguments)
    if namespace.command == "doctor":
        from user_config import CortexConfigError

        try:
            from doctor import main as doctor_main

            return doctor_main(arguments)
        except CortexConfigError as exc:
            sys.stderr.write(f"Cortex doctor error: {exc}\n")
            return EXIT_INVALID_INPUT
    if namespace.command == "setup":
        from setup_wizard import main as setup_wizard_main

        return setup_wizard_main(arguments, prog="cortex setup")
    setup_flags = {
        "init": ["--init"],
        "register": [],
        "unregister": ["--unregister"],
        "check": ["--check"],
    }
    return _run_setup(
        [*setup_flags[namespace.command], *arguments],
        prog=f"cortex {namespace.command}",
    )


if __name__ == "__main__":
    raise SystemExit(main())
