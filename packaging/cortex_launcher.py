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
"""PyInstaller entry point for the standalone Cortex executable."""

from __future__ import annotations

import runtime_env as runtime_env

import sys
from collections.abc import Sequence
from typing import Any

from _version import __version__
from stdio_encoding import force_utf8_stdio

_VERSION_ARGUMENT = "--version"
_EXIT_USAGE_ERROR = 2
_relay_attempted = False


def _write_version_and_exit_if_requested(arguments: Sequence[str]) -> None:
    """Return the public version without initializing packaged runtime services."""
    if list(arguments) != [_VERSION_ARGUMENT]:
        return

    sys.stdout.write(f"{__version__}\n")
    raise SystemExit(0)


def _relay_shared_serve_and_exit_if_configured(arguments: Sequence[str]) -> None:
    """Relay `cortex serve` to the shared daemon without bootstrapping ML/TLS."""
    if list(arguments) != ["serve"]:
        return

    from daemon_contract import SERVER_MODE_SHARED
    from user_config import CortexConfigError, load_user_config

    try:
        mode = load_user_config().server_mode
    except CortexConfigError:
        return
    if mode != SERVER_MODE_SHARED:
        return

    from daemon_relay import run_relay

    global _relay_attempted
    _relay_attempted = True
    if run_relay():
        raise SystemExit(0)


def _run_early_subcommand_if_requested(
    arguments: Sequence[str],
    command: str,
    module_name: str,
) -> None:
    """Run lightweight local subcommands before model payload validation or TLS bootstrap."""
    if not arguments or arguments[0] != command:
        return

    import importlib

    from confluence_writer.constants import EXIT_ERROR, EXIT_INTERRUPTED, EXIT_INVALID_INPUT

    module: Any = importlib.import_module(module_name)
    try:
        code = int(module.main(list(arguments[1:])))
    except KeyboardInterrupt:
        sys.stderr.write("Cortex: interrupted.\n")
        code = EXIT_INTERRUPTED
    except SystemExit as exc:
        if exc.code is None:
            code = 0
        elif isinstance(exc.code, int):
            code = EXIT_INVALID_INPUT if exc.code == _EXIT_USAGE_ERROR else exc.code
        else:
            code = EXIT_ERROR
    raise SystemExit(code)


def _run_daemon_control_if_requested(arguments: Sequence[str]) -> None:
    """Fast-path `cortex daemon` control subcommands while keeping `run` on full bootstrap."""
    if not arguments or arguments[0] != "daemon":
        return
    if len(arguments) >= 2 and arguments[1] == "run":
        return
    _run_early_subcommand_if_requested(arguments, "daemon", "daemon_command")


force_utf8_stdio()
_write_version_and_exit_if_requested(sys.argv[1:])
_relay_shared_serve_and_exit_if_configured(sys.argv[1:])
_run_early_subcommand_if_requested(sys.argv[1:], "purge", "purge_command")
_run_early_subcommand_if_requested(sys.argv[1:], "config", "config_command")
_run_daemon_control_if_requested(sys.argv[1:])
_run_early_subcommand_if_requested(sys.argv[1:], "profile", "profile_command")
_run_early_subcommand_if_requested(sys.argv[1:], "stats", "stats_command")
_run_early_subcommand_if_requested(sys.argv[1:], "status", "status_command")
_run_early_subcommand_if_requested(sys.argv[1:], "sections", "sections_command")

try:
    import truststore

    truststore.inject_into_ssl()
except Exception as exc:  # noqa: BLE001 -- bootstrap failure must not prevent startup.
    print(f"[cortex] truststore injection failed: {exc}", file=sys.stderr)

from confluence_writer.constants import EXIT_INVALID_INPUT  # noqa: E402
from offline_models import OfflineModelsError, activate_if_embedded  # noqa: E402

try:
    activate_if_embedded()
except OfflineModelsError as exc:
    # A rejected payload must not surface as a traceback: Companion's handshake
    # and every scripted caller read one stable line and exit code instead.
    print(f"[cortex] embedded model payload rejected: {exc}", file=sys.stderr)
    raise SystemExit(EXIT_INVALID_INPUT) from None

import cli  # noqa: E402
from cli import main  # noqa: E402

# The fast path above already spent the relay budget; do not repeat it in `cli`.
cli.relay_already_attempted = _relay_attempted

if __name__ == "__main__":
    raise SystemExit(main())
