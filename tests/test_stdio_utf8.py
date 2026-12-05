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
"""Piped standard streams must carry UTF-8 whatever the Windows ANSI code page is."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

import pytest

import stdio_encoding
from confluence_writer.constants import EXIT_OK

_REPOSITORY_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_PROBE: Final[str] = "\u00e9\u20ac"
_SUBPROCESS_TIMEOUT_SECONDS: Final[int] = 120
_ENCODING_VARIABLES: Final[tuple[str, ...]] = ("PYTHONUTF8", "PYTHONIOENCODING")


class _FakeStream:
    """Text stream double that records the reconfigure calls it receives."""

    def __init__(self, *, tty: bool, fail: bool = False) -> None:
        self._tty = tty
        self._fail = fail
        self.calls: list[dict[str, str]] = []

    def isatty(self) -> bool:
        return self._tty

    def reconfigure(self, **options: str) -> None:
        if self._fail:
            raise ValueError("I/O operation on closed file")
        self.calls.append(options)


class _NoReconfigureStream:
    """Stream double without a reconfigure method, like a plain file object."""

    def isatty(self) -> bool:
        return False


def _install(monkeypatch: pytest.MonkeyPatch, stdout: Any, stderr: Any) -> None:
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)


def test_pipes_are_reconfigured_to_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    out, err = _FakeStream(tty=False), _FakeStream(tty=False)
    _install(monkeypatch, out, err)

    stdio_encoding.force_utf8_stdio()

    assert out.calls == [{"encoding": "utf-8"}]
    assert err.calls == [{"encoding": "utf-8", "errors": "backslashreplace"}]


def test_terminals_are_left_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    out, err = _FakeStream(tty=True), _FakeStream(tty=True)
    _install(monkeypatch, out, err)

    stdio_encoding.force_utf8_stdio()

    assert out.calls == []
    assert err.calls == []


def test_stream_without_reconfigure_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _NoReconfigureStream()
    err = _FakeStream(tty=False)
    _install(monkeypatch, out, err)

    stdio_encoding.force_utf8_stdio()

    assert len(err.calls) == 1


def test_missing_streams_are_tolerated(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, None, None)

    stdio_encoding.force_utf8_stdio()


def test_closed_stream_does_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _FakeStream(tty=False, fail=True)
    err = _FakeStream(tty=False)
    _install(monkeypatch, out, err)

    stdio_encoding.force_utf8_stdio()

    assert len(err.calls) == 1


def test_json_contract_on_a_pipe_is_strict_utf8(tmp_path: Path) -> None:
    appdata = tmp_path / "appdata"
    (appdata / "Cortex").mkdir(parents=True)
    config = appdata / "Cortex" / "config.toml"
    config.write_bytes(
        f'schema_version = 1\nkb_path = "C:/kb/{_PROBE}"\n'.encode()
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("CORTEX_") and key not in _ENCODING_VARIABLES
    }
    environment["APPDATA"] = str(appdata)
    environment["LOCALAPPDATA"] = str(tmp_path / "localappdata")

    completed = subprocess.run(
        [sys.executable, "cli.py", "config", "get", "--json"],
        cwd=_REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        check=False,
        timeout=_SUBPROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode == EXIT_OK
    text = completed.stdout.decode("utf-8", errors="strict")
    assert _PROBE in text
    assert json.loads(text)["values"]["kb_path"] == f"C:/kb/{_PROBE}"
