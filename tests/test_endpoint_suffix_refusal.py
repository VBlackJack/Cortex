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
"""An endpoint suffix no endpoint can carry is answered in one line, not a traceback."""

from __future__ import annotations

from pathlib import Path

import pytest

import daemon_command
import daemon_contract
import daemon_relay
from confluence_writer.constants import EXIT_INVALID_INPUT


def _environment(tmp_path: Path) -> dict[str, str]:
    return {
        "APPDATA": str(tmp_path / "roaming"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        daemon_contract.ENDPOINT_SUFFIX_ENV: "bad-suffix",
    }


def _assert_one_readable_line(error: str) -> None:
    assert len(error.splitlines()) == 1
    assert daemon_contract.ENDPOINT_SUFFIX_ENV in error
    assert "1 to 32 letters, digits and underscores" in error


@pytest.mark.parametrize(
    "arguments",
    [["status"], ["status", "--json"], ["stop"], ["stop", "--wait", "--json"], ["run"]],
)
def test_daemon_operations_refuse_an_invalid_suffix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    code = daemon_command.main(arguments, environ=_environment(tmp_path))

    captured = capsys.readouterr()
    assert code == EXIT_INVALID_INPUT
    assert captured.out == ""
    _assert_one_readable_line(captured.err)


def test_shared_serve_refuses_an_invalid_suffix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        daemon_relay.run_relay(_environment(tmp_path))

    captured = capsys.readouterr()
    assert raised.value.code == EXIT_INVALID_INPUT
    assert captured.out == ""
    _assert_one_readable_line(captured.err)
