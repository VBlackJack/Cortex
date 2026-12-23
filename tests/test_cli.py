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
"""Tests for the thin installed console dispatcher."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

import cli
from _version import __version__
from confluence_writer.constants import EXIT_INTERRUPTED, EXIT_INVALID_INPUT


@pytest.mark.parametrize(
    ("command", "arguments", "module_name", "expected_prog"),
    [
        ("sync", ["knowledge"], "indexer", "cortex sync"),
        ("doctor", ["--json"], "doctor", None),
    ],
)
def test_direct_subcommands_dispatch_existing_main(
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    arguments: list[str],
    module_name: str,
    expected_prog: str | None,
) -> None:
    received: list[str] = []
    progs: list[str | None] = []
    module = ModuleType(module_name)

    def fake_main(argv: list[str], *, prog: str | None = None) -> int:
        received.extend(argv)
        progs.append(prog)
        return 7

    module.main = fake_main  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module_name, module)

    assert cli.main([command, *arguments]) == 7
    assert received == arguments
    assert progs == [expected_prog]


def test_serve_dispatches_server_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    module = ModuleType("server")

    def fake_run_stdio() -> None:
        calls.append("serve")

    module.run_stdio = fake_run_stdio  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "server", module)

    assert cli.main(["serve"]) == 0
    assert calls == ["serve"]


def _patch_shared_serve(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    relay_module = ModuleType("daemon_relay")
    relay_module.run_relay = lambda: calls.append("relay") or False  # type: ignore[attr-defined]
    server_module = ModuleType("server")
    server_module.run_stdio = lambda: calls.append("serve")  # type: ignore[attr-defined]
    offline_module = ModuleType("offline_models")
    offline_module.activate_if_embedded = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "daemon_relay", relay_module)
    monkeypatch.setitem(sys.modules, "server", server_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_module)
    monkeypatch.setattr(cli, "_serve_mode", lambda: cli.SERVER_MODE_SHARED)


def test_shared_serve_tries_the_relay_once_when_not_attempted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    _patch_shared_serve(monkeypatch, calls)
    monkeypatch.setattr(cli, "relay_already_attempted", False)

    assert cli.main(["serve"]) == 0
    assert calls == ["relay", "serve"]


def test_shared_serve_skips_the_relay_the_launcher_already_attempted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    _patch_shared_serve(monkeypatch, calls)
    monkeypatch.setattr(cli, "relay_already_attempted", True)

    assert cli.main(["serve"]) == 0
    assert calls == ["serve"]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("init", ["--init"]),
        ("register", []),
        ("unregister", ["--unregister"]),
        ("check", ["--check"]),
    ],
)
def test_setup_subcommands_add_only_their_existing_flag(
    monkeypatch: pytest.MonkeyPatch, command: str, expected: list[str]
) -> None:
    received: list[str] = []
    progs: list[str] = []

    def fake_setup(arguments: list[str], *, prog: str) -> int:
        received.extend(arguments)
        progs.append(prog)
        return 3

    monkeypatch.setattr(cli, "_run_setup", fake_setup)

    assert cli.main([command, "--clients", "all"]) == 3
    assert received == [*expected, "--clients", "all"]
    assert progs == [f"cortex {command}"]


def test_register_forwards_non_interactive_yes_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[str] = []

    def fake_setup(arguments: list[str], *, prog: str) -> int:
        received.extend(arguments)
        assert prog == "cortex register"
        return 0

    monkeypatch.setattr(cli, "_run_setup", fake_setup)

    assert cli.main(["register", "--yes"]) == 0
    assert received == ["--yes"]


def test_version_uses_package_single_source(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["--version"])

    assert raised.value.code == 0
    assert capsys.readouterr().out.strip() == __version__


def test_root_help_describes_every_public_subcommand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`cortex --help` must explain the surface, not just list bare names."""
    with pytest.raises(SystemExit) as raised:
        cli.main(["--help"])

    assert raised.value.code == 0
    rendered = capsys.readouterr().out
    for _group, name, summary in cli._COMMANDS:
        assert name in rendered
        assert summary.split(" (")[0].split(".")[0][:40] in " ".join(rendered.split())


def test_subcommand_help_names_the_typed_subcommand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The usage line must be copy-pasteable, so it has to include the command.

    Rendering help runs the real subcommand entry point, so the Cortex logger is
    restored afterwards: a handler bound to a capture stream that pytest later
    closes would silently break logging assertions in every subsequent test.
    """
    cortex_logger = logging.getLogger("cortex")
    preserved = list(cortex_logger.handlers)
    try:
        with pytest.raises(SystemExit) as raised:
            cli.main(["sync", "--help"])
    finally:
        cortex_logger.handlers[:] = preserved

    assert raised.value.code == 0
    assert capsys.readouterr().out.startswith("usage: cortex sync")


def test_search_help_names_the_typed_subcommand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cortex_logger = logging.getLogger("cortex")
    preserved = list(cortex_logger.handlers)
    try:
        with pytest.raises(SystemExit) as raised:
            cli.main(["search", "--help"])
    finally:
        cortex_logger.handlers[:] = preserved

    assert raised.value.code == 0
    rendered = capsys.readouterr().out
    assert rendered.startswith("usage: cortex search")
    assert "--section" in rendered


def test_keyboard_interrupt_exits_quietly_with_a_stable_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def interrupted(*_args: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_dispatch", interrupted)

    assert cli.main(["doctor"]) == EXIT_INTERRUPTED
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Cortex: interrupted.\n"


def _install_exiting_doctor(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    module = ModuleType("doctor")

    def fake_main(argv: list[str]) -> int:
        raise SystemExit(code)

    module.main = fake_main  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "doctor", module)


def test_subcommand_usage_error_maps_to_invalid_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """argparse exits with 2 on a usage error, which Cortex reserves for locks."""
    _install_exiting_doctor(monkeypatch, 2)

    assert cli.main(["doctor", "--bogus"]) == EXIT_INVALID_INPUT


def test_subcommand_other_exits_keep_their_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_exiting_doctor(monkeypatch, 0)

    with pytest.raises(SystemExit) as raised:
        cli.main(["doctor", "--help"])
    assert raised.value.code == 0


def test_config_dispatches_before_activate_if_embedded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    offline_module = ModuleType("offline_models")
    offline_module.activate_if_embedded = lambda: calls.append("offline")  # type: ignore[attr-defined]
    config_module = ModuleType("config_command")
    config_module.main = lambda args: calls.append(f"config:{','.join(args)}") or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "offline_models", offline_module)
    monkeypatch.setitem(sys.modules, "config_command", config_module)

    assert cli.main(["config", "server", "--json"]) == 0
    assert calls == ["config:server,--json"]


_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_GROUPS = ["Start", "Settings", "Repair", "Advanced"]


def test_cortex_alone_prints_the_grouped_help_and_is_not_a_lock(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main([]) == EXIT_INVALID_INPUT

    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert [line.rstrip(":") for line in lines if line.rstrip(":") in _GROUPS] == _GROUPS


def test_every_command_is_listed_once_under_its_group_and_in_both_readmes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    subparsers = next(
        action for action in cli.build_parser()._actions if action.dest == "command"
    )
    commands = sorted(subparsers.choices)
    assert cli.main([]) == EXIT_INVALID_INPUT
    listed = re.findall(r"^  ([a-z]+) ", capsys.readouterr().out, re.MULTILINE)
    assert sorted(listed) == commands
    for readme in ("README.md", "README.fr.md"):
        table = (_REPOSITORY_ROOT / readme).read_text(encoding="utf-8")
        rows = [line.split("|")[1] for line in table.splitlines() if line.startswith("| `cortex ")]
        documented = [name for row in rows for name in re.findall(r"`cortex ([a-z]+)`", row)]
        assert sorted(documented) == commands, readme


@pytest.mark.parametrize(
    ("typed", "suggestion"), [("sycn", "sync"), ("statsu", "stats"), ("zzzzzz", None)]
)
def test_unknown_command_suggests_a_close_one(
    typed: str, suggestion: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([typed, "--json"]) == EXIT_INVALID_INPUT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"Unknown command: {typed}.")
    assert ("Did you mean" in captured.err) is (suggestion is not None)
    if suggestion:
        assert f"Did you mean: {suggestion}?" in captured.err
    assert "cortex --help" in captured.err


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_serve_help_starts_nothing(flag: str) -> None:
    probe = (
        "import sys, cli; "
        f"code = cli.main(['serve', '{flag}']); "
        "loaded = sorted({'server', 'daemon_relay', 'offline_models'} & set(sys.modules)); "
        "print(code, loaded)"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=_REPOSITORY_ROOT,
        env={**os.environ, "PYTHONPATH": str(_REPOSITORY_ROOT)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith("usage: cortex serve")
    assert completed.stdout.strip().endswith("0 []")


@pytest.mark.parametrize(
    ("shared", "started"), [(False, ["serve"]), (True, ["relay", "serve"])]
)
def test_serve_ignores_an_argument_and_starts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    shared: bool,
    started: list[str],
) -> None:
    calls: list[str] = []
    _patch_shared_serve(monkeypatch, calls)
    monkeypatch.setattr(cli, "relay_already_attempted", False)
    if not shared:
        monkeypatch.setattr(cli, "_serve_mode", lambda: cli.SERVER_MODE_PER_CLIENT)

    assert cli.main(["serve", "--stdio"]) == 0

    captured = capsys.readouterr()
    assert calls == started
    assert captured.out == ""
    assert captured.err == "Cortex serve takes no argument, ignored: --stdio\n"


def test_locked_status_is_still_two(monkeypatch: pytest.MonkeyPatch) -> None:
    module = ModuleType("indexer")
    monkeypatch.setattr(module, "main", lambda argv, *, prog: 2, raising=False)
    monkeypatch.setitem(sys.modules, "indexer", module)

    assert cli.main(["sync"]) == 2


@pytest.mark.parametrize("option", ["--bogus", "--json"])
def test_an_unknown_option_before_the_command_is_invalid_input(option: str) -> None:
    assert cli.main([option]) == EXIT_INVALID_INPUT


@pytest.mark.parametrize("option", ["--help", "--version"])
def test_root_help_and_version_still_exit_zero(option: str) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main([option])
    assert raised.value.code == 0


@pytest.mark.parametrize("setting", ['mode = "private"', "idle_timeout_seconds = -1"])
def test_serve_with_invalid_settings_says_so_in_one_line(tmp_path: Path, setting: str) -> None:
    roaming = tmp_path / "roaming"
    (roaming / "Cortex").mkdir(parents=True)
    (roaming / "Cortex" / "config.toml").write_text(
        f"schema_version = 1\n[server]\n{setting}\n", encoding="utf-8"
    )
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("CORTEX_")
    }
    environment.update(
        APPDATA=str(roaming),
        LOCALAPPDATA=str(tmp_path / "local"),
        USERPROFILE=str(tmp_path / "home"),
        HOME=str(tmp_path / "home"),
    )

    completed = subprocess.run(
        [sys.executable, "-m", "cli", "serve"],
        cwd=Path(cli.__file__).parent,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == EXIT_INVALID_INPUT
    assert completed.stdout == ""
    lines = completed.stderr.splitlines()
    assert len(lines) == 1, completed.stderr
    assert lines[0].startswith("Cortex server error: ")
    assert setting.split()[0] in lines[0]
