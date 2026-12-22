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
"""Each setup command has its own options, help and behaviour without a terminal."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import cli
import doctor
import setup_config
from confluence_writer.constants import EXIT_INVALID_INPUT

_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _nothing_is_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_config, "register_clients", lambda *_a, **_k: [])
    monkeypatch.setattr(setup_config, "unregister_clients", lambda *_a, **_k: [])
    monkeypatch.setattr(setup_config, "run_check", lambda *_a, **_k: 0)


@pytest.mark.parametrize(
    "arguments",
    [
        ["register", "--unregister"],
        ["register", "--check"],
        ["register", "--init"],
        ["register", "--doctor"],
        ["unregister", "--check"],
        ["unregister", "--migrate-data"],
        ["check", "--yes"],
        ["check", "--init"],
        ["init", "--clients", "all"],
        ["init", "--unregister"],
    ],
)
def test_a_flag_of_another_command_is_refused(arguments: list[str]) -> None:
    assert cli.main(arguments) == EXIT_INVALID_INPUT


@pytest.mark.parametrize(
    "arguments",
    [
        ["register", "--yes", "--clients", "all", "--json"],
        ["unregister", "--yes", "--clients", "all"],
        ["check", "--clients", "none"],
    ],
)
def test_the_lines_programs_send_are_accepted(arguments: list[str]) -> None:
    assert cli.main(arguments) == 0


def test_a_direct_run_of_the_file_keeps_every_flag() -> None:
    with pytest.raises(SystemExit) as raised:
        setup_config.main(["--check"])

    assert raised.value.code == 0


@pytest.mark.parametrize("command", ["init", "register", "unregister", "check"])
def test_help_shows_one_sentence_and_hides_the_command_flag(command: str) -> None:
    rendered = setup_config.build_parser(f"cortex {command}").format_help()
    words = " ".join(rendered.split())

    assert setup_config._COMMAND_DESCRIPTIONS[f"cortex {command}"] in words
    for flag in ("--init", "--unregister", "--check", "--doctor"):
        assert flag not in rendered


def test_client_names_are_listed_in_the_help_and_after_a_wrong_name(tmp_path: Path) -> None:
    registry = setup_config.client_registry(
        sys.executable, environ={}, home=tmp_path, which=lambda _name: None
    )
    help_text = "".join(setup_config.build_parser("cortex register").format_help().split())

    assert ",".join(registry) in help_text
    with pytest.raises(setup_config.ClientConfigError, match=", ".join(registry)):
        setup_config.parse_client_selection("cursr", registry)


def _run_init(tmp_path: Path, typed: str, **variables: str) -> subprocess.CompletedProcess[str]:
    environment = {
        key: value for key, value in os.environ.items() if not key.upper().startswith("CORTEX_")
    }
    profile = str(tmp_path / "home")
    environment.update(
        HOME=profile,
        USERPROFILE=profile,
        APPDATA=str(tmp_path / "roaming"),
        LOCALAPPDATA=str(tmp_path / "local"),
        **variables,
    )
    return subprocess.run(
        [sys.executable, "-m", "cli", "init"],
        cwd=_ROOT,
        env=environment,
        input=typed,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _written(tmp_path: Path) -> list[Path]:
    return list(tmp_path.rglob("config.toml"))


def test_init_with_a_closed_input_says_one_sentence(tmp_path: Path) -> None:
    result = _run_init(tmp_path, "")

    assert result.returncode == 1
    lines = (result.stdout + result.stderr).strip().splitlines()
    assert len(lines) == 1, lines
    assert lines[0].startswith("[FAIL] cortex init needs a terminal")
    assert _written(tmp_path) == []


def test_init_refuses_a_folder_that_does_not_exist(tmp_path: Path) -> None:
    result = _run_init(tmp_path, "", CORTEX_KB_PATH=str(tmp_path / "nowhere"))

    assert result.returncode == 1
    assert "does not exist. Nothing was written." in result.stdout
    assert _written(tmp_path) == []
    assert not (tmp_path / "nowhere").exists()


def test_init_still_reads_a_piped_folder(tmp_path: Path) -> None:
    folder = tmp_path / "documents"
    folder.mkdir()

    result = _run_init(tmp_path, f"{folder}\n")

    assert result.returncode == 0, result.stdout + result.stderr
    assert len(_written(tmp_path)) == 1


@pytest.mark.parametrize(
    ("windows", "expected"), [(True, "profile"), (False, "shell-home")]
)
def test_the_profile_folder_of_the_system_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool, expected: str
) -> None:
    monkeypatch.setattr(setup_config, "_IS_WINDOWS", windows)
    environ = {
        "USERPROFILE": str(tmp_path / "profile"),
        "HOME": str(tmp_path / "shell-home"),
    }

    registry = setup_config.client_registry(
        sys.executable, environ=environ, which=lambda _name: None
    )
    context = doctor.default_context(environ=environ)

    assert registry["codex"].config_path == tmp_path / expected / ".codex" / "config.toml"
    assert context.home == tmp_path / expected
