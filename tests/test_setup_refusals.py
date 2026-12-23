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
"""Setup writes where it is told now, and a refused location is a readable line."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import setup_config
import setup_wizard
from folder_guard import reset_refusal
from tests.test_folder_guard import _Home
from tests.test_folder_guard import home as home  # the throwaway profile fixture


def _refuse(monkeypatch: pytest.MonkeyPatch, marker: str) -> None:
    real = os.stat

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if marker in str(path):
            raise PermissionError(13, "Access is denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)


@pytest.mark.parametrize("command", ["reset", "setup", "init", "migrate"])
def test_setup_and_reset_stay_in_the_profile_of_the_test(
    home: _Home, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    used: list[Path] = []
    write = setup_config.write_user_config_atomic
    load: Callable[..., Any] = setup_config.load_user_config

    def guarded_write(path: Path, config: Any) -> bool:
        used.append(Path(path))
        # Fails instead of writing outside what this test made.
        assert home.root in Path(path).parents, f"written outside the profile: {path}"
        return write(path, config)

    def seen_load(*args: Any, **kwargs: Any) -> Any:
        if command == "migrate":
            used.append(Path(kwargs["path"]))
        return load(*args, **kwargs)

    monkeypatch.setattr(setup_config, "write_user_config_atomic", guarded_write)
    monkeypatch.setattr(setup_config, "load_user_config", seen_load)
    monkeypatch.setenv("CORTEX_KB_PATH", str(home.outside))
    arguments = ["--yes", "--no-index", "--clients", "none"]

    if command == "reset":
        home.write(home.settings(home.outside))
        assert setup_wizard.main(["--reset", *arguments]) == 0
    elif command == "setup":
        assert setup_wizard.main(arguments) == 0
    else:
        flags = ["--init", "--yes"] if command == "init" else ["--migrate-data"]
        with pytest.raises(SystemExit) as raised:
            setup_config.main(flags, prog=f"cortex {'init' if command == 'init' else 'register'}")
        assert raised.value.code == 0

    assert used and set(used) == {home.config}


def test_check_says_that_the_index_location_cannot_be_reached(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    index = home.root / "refused-index"
    home.write(home.settings(home.outside, f"chroma_path = {json.dumps(str(index))}\n"))
    _refuse(monkeypatch, "refused-index")

    assert not setup_config.check_user_config()

    out = capsys.readouterr().out
    assert out.startswith("[FAIL] Cortex user config: ")
    assert "Access is denied" in out


@pytest.mark.parametrize("part", ["command", "script"])
def test_a_server_on_a_refused_location_fails_the_entry(
    tmp_path: Path, part: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = str(tmp_path / "refused-server")
    entry = {"command": sys.executable, "args": [refused]}
    if part == "command":
        entry = {"command": refused, "args": ["serve"]}
    _refuse(monkeypatch, "refused-server")

    error = setup_config._validate_entry_paths(entry)

    assert error is not None and "Access is denied" in error


def test_settings_that_refuse_do_not_stop_the_reset_checks(
    home: _Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.write(home.settings(home.outside))
    note = home.note(home.data_home / "my-notes")
    _refuse(monkeypatch, "config.toml")

    refusal = reset_refusal(os.environ, home.config)

    assert refusal is not None and str(note.parent) in refusal
