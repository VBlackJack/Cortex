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
import difflib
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

# Group, name and one line per public subcommand, rendered by `cortex --help` in
# this order. Keep this table and the command table in both READMEs describing the
# same surface.
_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("Start", "setup", "Choose the documents folder, connect your AI tools and build the index."),
    ("Start", "status", "Say whether the index is up to date, and what changed."),
    ("Start", "sync", "Update the index with new, changed and removed documents."),
    ("Start", "search", "Search the documents from the console."),
    ("Settings", "sections", "List, add or remove the folders that are searched."),
    ("Settings", "config", "Show or change the settings."),
    ("Settings", "register", "Connect Cortex to the AI tools of this computer."),
    ("Settings", "unregister", "Disconnect Cortex from the AI tools."),
    (
        "Settings",
        "confluence",
        "Store the Confluence access token, or download the selected pages.",
    ),
    ("Settings", "profile", "Check, export or apply team settings."),
    ("Repair", "doctor", "Check the installation and say how to fix it."),
    ("Repair", "check", "Check that the AI tools are connected to this installation."),
    ("Repair", "purge", "Delete the Cortex data of this computer."),
    ("Advanced", "serve", "Run the server that AI tools start by themselves."),
    ("Advanced", "daemon", "Run, inspect or stop the shared service."),
    ("Advanced", "ingestion", "Show the state of the Confluence download."),
    ("Advanced", "bundle", "Describe or check an encrypted archive."),
    ("Advanced", "stats", "Show local usage figures."),
    ("Advanced", "init", "Create the settings file only."),
)
_DESCRIPTION = "Search your own documents from AI tools, on this computer."
_EPILOG = "Run `cortex <command> --help` for the options of one command."
_SERVE_HELP = (
    "usage: cortex serve\n\n"
    "Run the server that gives AI tools access to your documents, over standard input and\n"
    "output. The AI tools start it by themselves once Cortex is registered with them\n"
    "(cortex register), so there is nothing to type here. It takes no option.\n"
)
_HELP_FLAGS = frozenset({"-h", "--help"})


class _RootParser(argparse.ArgumentParser):
    """Root parser whose help lists the commands by group, in the order of the table."""

    def format_help(self) -> str:
        width = max(len(name) for _group, name, _summary in _COMMANDS) + 2
        lines = [f"usage: {self.prog} [-h] [--version] <command> ...", "", _DESCRIPTION]
        current = ""
        for group, name, summary in _COMMANDS:
            if group != current:
                current = group
                lines.extend(["", f"{group}:"])
            lines.append(f"  {name:<{width}}{summary}")
        lines.extend(
            [
                "",
                "Options:",
                "  -h, --help  Show this help.",
                "  --version   Show the version.",
                "",
                _EPILOG,
            ]
        )
        return "\n".join(lines) + "\n"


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


def _run_ingestion(arguments: list[str]) -> int:
    """Run `cortex ingestion`, which reads the settings once it opens its log."""
    from user_config import CortexConfigError

    try:
        from ingestion.cli import main as ingestion_main

        return ingestion_main(arguments)
    except CortexConfigError as exc:
        sys.stderr.write(f"Cortex ingestion error: {exc}\n")
        return EXIT_INVALID_INPUT


def _run_server() -> int:
    """Serve one stdio session in this process."""
    from user_config import CortexConfigError

    try:
        from server import run_stdio
    except CortexConfigError as exc:
        # Standard output belongs to the protocol.
        sys.stderr.write(f"Cortex server error: {exc}\n")
        return EXIT_INVALID_INPUT

    run_stdio()
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the root parser: the version flag and one bare entry per subcommand.

    The subcommands carry no options here; each one parses its own arguments,
    which is why callers use `parse_known_args` and forward the remainder.
    """
    parser = _RootParser(prog="cortex", description=_DESCRIPTION, epilog=_EPILOG)
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        metavar="<command>",
        parser_class=argparse.ArgumentParser,
    )
    for _group, name, summary in _COMMANDS:
        subparsers.add_parser(name, add_help=False, help=summary)
    return parser


def _unknown_command_message(command: str) -> str:
    names = [name for _group, name, _summary in _COMMANDS]
    close = difflib.get_close_matches(command, names, n=1)
    suggestion = f" Did you mean: {close[0]}?" if close else ""
    return (
        f"Unknown command: {command}.{suggestion}\n"
        "Run `cortex --help` for the list of commands.\n"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch a Cortex subcommand without duplicating domain logic."""
    force_utf8_stdio()
    given = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not given:
        sys.stdout.write(parser.format_help())
        return EXIT_INVALID_INPUT
    if not given[0].startswith("-") and given[0] not in {name for _, name, _ in _COMMANDS}:
        sys.stderr.write(_unknown_command_message(given[0]))
        return EXIT_INVALID_INPUT
    try:
        namespace, arguments = parser.parse_known_args(given)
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
    if namespace.command == "sections":
        from sections_command import main as sections_main

        return sections_main(arguments)
    if namespace.command == "serve" and arguments:
        # Answered before anything loads: serving reads its input, so a person who
        # asks for help must not start it.
        if _HELP_FLAGS.intersection(arguments):
            sys.stdout.write(_SERVE_HELP)
            return EXIT_OK
        # An AI tool entry may carry an argument that never did anything: refusing it
        # would disconnect that tool. Standard output belongs to the protocol.
        sys.stderr.write(f"Cortex serve takes no argument, ignored: {' '.join(arguments)}\n")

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
        return _run_server()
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
        return _run_ingestion(arguments)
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
