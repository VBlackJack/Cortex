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
"""A settings file that cannot be read is neither absent nor writable."""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import config_command
import sections_command
from confluence_writer.constants import EXIT_ERROR, EXIT_INVALID_INPUT, EXIT_OK
from user_config import CortexConfigError
from user_config_mutation import read_user_config_snapshot

_HASH = "0" * 64


def _refusal(path: Path) -> OSError:
    return PermissionError(errno.EACCES, "Access is denied", str(path))


def _dropped_share(path: Path) -> OSError:
    # ERROR_NETNAME_DELETED: an OSError that no errno subclass stands for.
    return OSError(errno.EINVAL, "The specified network name is no longer available", str(path))


@pytest.fixture(params=[_refusal, _dropped_share], ids=["refused", "dropped_share"])
def unreadable(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, str], Path, bytes]:
    """A valid settings file that every look at it fails on."""
    environ = {
        "APPDATA": str(tmp_path / "roaming"),
        "LOCALAPPDATA": str(tmp_path / "local"),
    }
    path = Path(environ["APPDATA"]) / "Cortex" / "config.toml"
    path.parent.mkdir(parents=True)
    documents = tmp_path / "documents"
    documents.mkdir()
    path.write_text(f"schema_version = 1\nkb_path = '{documents}'\n", encoding="utf-8")
    content = path.read_bytes()
    failure: Callable[[Path], OSError] = request.param

    def guard(name: str) -> None:
        original = getattr(Path, name)

        def refuse(self: Path, *args: Any, **kwargs: Any) -> Any:
            if self == path:
                raise failure(path)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, refuse)

    guard("stat")
    guard("open")
    return environ, path, content


def _unchanged(monkeypatch: pytest.MonkeyPatch, path: Path, content: bytes) -> bool:
    monkeypatch.undo()
    return path.read_bytes() == content and sorted(
        item.name for item in path.parent.glob("config.toml*") if item.suffix != ".lock"
    ) == ["config.toml"]


def test_reading_an_unreadable_file_gives_the_configuration_error(
    unreadable: tuple[dict[str, str], Path, bytes],
) -> None:
    environ, path, _content = unreadable

    with pytest.raises(CortexConfigError) as raised:
        read_user_config_snapshot(path, environ=environ)

    assert str(path) in str(raised.value)


@pytest.mark.parametrize("operation", ["get", "roots", "server"])
def test_json_read_of_an_unreadable_file_keeps_the_invalid_shape(
    unreadable: tuple[dict[str, str], Path, bytes],
    capsys: pytest.CaptureFixture[str],
    operation: str,
) -> None:
    environ, _path, _content = unreadable

    assert config_command.main([operation, "--json"], environ=environ) == EXIT_OK

    report = json.loads(capsys.readouterr().out)
    assert report["present"] is True
    assert report["valid"] is False
    assert report["content_hash"] is None
    assert report["error"]["code"] == "invalid_configuration"


@pytest.mark.parametrize("arguments", [[], ["roots"], ["server"]])
def test_human_read_of_an_unreadable_file_names_it(
    unreadable: tuple[dict[str, str], Path, bytes],
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
) -> None:
    environ, path, _content = unreadable

    assert config_command.main(arguments, environ=environ) == EXIT_INVALID_INPUT

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot be read" in captured.err and str(path) in captured.err


@pytest.mark.parametrize(
    "arguments",
    [
        ["set", "--kb-path", "{folder}"],
        ["set-root", "knowledge", "{folder}"],
        ["clear-root", "knowledge"],
        ["set-server-mode", "shared"],
    ],
)
def test_human_change_of_an_unreadable_file_says_why_and_writes_nothing(
    unreadable: tuple[dict[str, str], Path, bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
) -> None:
    environ, path, content = unreadable
    folder = path.parents[2] / "documents"
    given = [value.format(folder=folder) for value in arguments]

    assert config_command.main(given, environ=environ) == EXIT_ERROR

    error = capsys.readouterr().err
    assert "cannot be read" in error and str(path) in error
    assert _unchanged(monkeypatch, path, content)


@pytest.mark.parametrize(
    "arguments",
    [
        ["set", "--expect-absent", "--kb-path", "{folder}"],
        ["set", "--expected-hash", _HASH, "--kb-path", "{folder}"],
        ["set-root", "knowledge", "{folder}", "--expected-hash", _HASH],
        ["clear-root", "knowledge", "--expected-hash", _HASH],
        ["set-server-mode", "shared", "--expected-hash", _HASH],
    ],
)
def test_json_change_of_an_unreadable_file_is_refused_and_writes_nothing(
    unreadable: tuple[dict[str, str], Path, bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
) -> None:
    environ, path, content = unreadable
    folder = path.parents[2] / "documents"
    given = [value.format(folder=folder) for value in arguments]

    assert config_command.main([*given, "--json"], environ=environ) == EXIT_ERROR

    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
    assert report["changed"] is False
    assert report["error"]["code"] == "invalid_configuration"
    assert _unchanged(monkeypatch, path, content)


@pytest.mark.parametrize("arguments", [[], ["add", "extra"], ["remove", "knowledge"]])
def test_sections_refuses_an_unreadable_file(
    unreadable: tuple[dict[str, str], Path, bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
) -> None:
    environ, path, content = unreadable

    assert sections_command.main(arguments, environ=environ) == EXIT_INVALID_INPUT

    assert "cannot be read" in capsys.readouterr().err
    assert _unchanged(monkeypatch, path, content)


@pytest.mark.parametrize(
    "arguments",
    [
        ["profile", "export"],
        ["profile", "export", "--json"],
        ["profile", "apply", "{profile}"],
        ["profile", "apply", "{profile}", "--json"],
        ["ingestion", "status", "doc"],
        ["ingestion", "due", "doc"],
    ],
)
def test_command_answers_an_unreadable_settings_file_in_one_line(
    tmp_path: Path, arguments: list[str]
) -> None:
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("CORTEX_")
    }
    environment.update(
        APPDATA=str(tmp_path / "roaming"),
        LOCALAPPDATA=str(tmp_path / "local"),
        USERPROFILE=str(tmp_path / "home"),
        HOME=str(tmp_path / "home"),
    )
    # A folder where the file should be: every read of it is refused.
    (tmp_path / "roaming" / "Cortex" / "config.toml").mkdir(parents=True)
    profile = tmp_path / "team.toml"
    profile.write_text(
        'schema_version = 1\nname = "team"\n[knowledge_base]\n'
        'included_sections = ["knowledge"]\n',
        encoding="utf-8",
    )

    completed = subprocess.run(
        [sys.executable, "-m", "cli", *(value.format(profile=profile) for value in arguments)],
        cwd=Path(config_command.__file__).parent,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == EXIT_INVALID_INPUT, completed.stderr
    assert completed.stdout == ""
    assert len(completed.stderr.splitlines()) == 1, completed.stderr
    assert completed.stderr.startswith(f"Cortex {arguments[0]} error: ")
