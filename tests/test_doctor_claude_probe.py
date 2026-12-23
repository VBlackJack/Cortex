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
"""A slow Claude Code is not reported as a missing connection."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

import doctor
from bounded_process import run_bounded
from doctor import DoctorContext, render_summary, run_doctor
from tests.test_doctor import _baseline, _checks

_GRANDCHILD_SECONDS = 15
_START_SECONDS = 60
_ENTRY = "client.claude-code.entry"
_PATHS = "client.claude-code.paths"


def _timing_out(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    raise subprocess.TimeoutExpired(command, kwargs["timeout"])


def _claude_context(tmp_path: Path, **which: str) -> DoctorContext:
    return _baseline(tmp_path, which_map={"claude": "claude", **which}, runner=_timing_out)


def _claude_report(checks: list[dict[str, Any]]) -> dict[str, Any]:
    """A report that holds the Claude Code checks alone."""
    return {
        "version": "1.0",
        "summary": {"failures": 0, "exit_code": 0},
        "sections": [{"id": "clients", "title": "Client layers", "checks": checks}],
    }


def test_a_late_claude_code_is_a_warning_and_not_a_missing_entry(tmp_path: Path) -> None:
    report = run_doctor(_claude_context(tmp_path))
    checks = _checks(report)

    assert checks[_ENTRY]["status"] == "WARN"
    assert checks[_ENTRY]["details"] == {"timeout_seconds": 20.0}
    assert checks[_PATHS]["status"] == "SKIP"
    assert checks[_PATHS]["message"] == "Entry probe failed"
    assert checks["client.claude-code.auth"]["status"] == "UNKNOWN"
    assert report["summary"]["exit_code"] == 0
    rendered = render_summary(report)
    for absent in ("missing", "stale", "cortex register", "claude mcp remove"):
        assert absent not in rendered


def test_a_late_claude_code_is_told_with_what_to_do(tmp_path: Path) -> None:
    checks = _checks(run_doctor(_claude_context(tmp_path)))
    claude = [check for key, check in checks.items() if key.startswith("client.claude-code.")]

    lines = render_summary(_claude_report(claude)).splitlines()

    assert lines[:4] == [
        "Cortex Doctor 1.0 - 1 warning",
        "",
        "WARNING  Claude Code: No answer within 20 seconds; this computer may be busy",
        "         Fix: run cortex doctor again when the computer is less busy; "
        "if there is still no answer, run: claude mcp get cortex",
    ]


def test_a_late_claude_code_does_not_mean_that_no_tool_is_connected(tmp_path: Path) -> None:
    report = run_doctor(_claude_context(tmp_path, code="code"))

    rendered = render_summary(report)

    assert report["summary"]["exit_code"] == 1
    assert "No AI tool is connected" not in rendered
    assert "Not connected to Cortex: VS Code. To connect them: cortex register" in rendered


def test_the_claude_probe_gets_the_limit_of_the_handshake(tmp_path: Path) -> None:
    observed: list[float] = []

    def runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        observed.append(kwargs["timeout"])
        return _timing_out(command, **kwargs)

    context = _claude_context(tmp_path)
    context.runner = runner
    context.handshake_timeout_seconds = 7.5

    checks = _checks(run_doctor(context))

    assert observed == [7.5]
    assert checks[_ENTRY]["message"].startswith("No answer within 7.5 seconds;")


def test_a_claude_code_that_answers_with_a_failure_has_no_entry(tmp_path: Path) -> None:
    def runner(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, "", "No MCP server found")

    context = _claude_context(tmp_path)
    context.runner = runner

    checks = _checks(run_doctor(context))

    assert checks[_ENTRY]["status"] == "FAIL"
    assert checks[_ENTRY]["message"] == doctor._CLAUDE_ENTRY_MISSING
    assert checks[_PATHS]["status"] == "FAIL"


def test_the_bounded_runner_is_the_default_one() -> None:
    assert DoctorContext.__dataclass_fields__["runner"].default is run_bounded


def test_the_bounded_runner_returns_what_the_program_wrote() -> None:
    script = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"

    result = run_bounded(
        [sys.executable, "-c", script], timeout=60, capture_output=True, text=True
    )

    assert (result.returncode, result.stdout, result.stderr) == (3, "out\n", "err\n")


def test_the_limit_holds_when_a_grandchild_keeps_the_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "child.py"
    script.write_text(
        "import pathlib, subprocess, sys, time\n"
        f"sleep = 'import time; time.sleep({_GRANDCHILD_SECONDS})'\n"
        "grandchild = subprocess.Popen(\n"
        "    [sys.executable, '-I', '-S', '-c', sleep], stdout=sys.stdout\n"
        ")\n"
        f"ready = pathlib.Path({str(pid_file)!r})\n"
        "ready.with_suffix('.tmp').write_text(str(grandchild.pid))\n"
        "ready.with_suffix('.tmp').replace(ready)\n"
        f"time.sleep({_GRANDCHILD_SECONDS})\n",
        encoding="utf-8",
    )
    started: list[float] = []
    communicate = subprocess.Popen.communicate

    def once_the_pipe_is_held(process: Any, *args: Any, **kwargs: Any) -> Any:
        # The limit is counted from here: a busy computer may start Python slowly,
        # and without a grandchild the run would prove nothing about the pipe.
        if not started:
            deadline = time.monotonic() + _START_SECONDS
            while not pid_file.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            started.append(time.monotonic())
        return communicate(process, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", once_the_pipe_is_held)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            DoctorContext.__dataclass_fields__["runner"].default(
                [sys.executable, "-I", "-S", str(script)],
                timeout=1,
                capture_output=True,
                text=True,
            )
        elapsed = time.monotonic() - started[0]
        assert pid_file.is_file()
        assert elapsed < 8
    finally:
        # Once its sleep is over, the process id may belong to another program.
        if pid_file.is_file() and time.monotonic() - started[0] < _GRANDCHILD_SECONDS:
            with suppress(OSError):
                os.kill(int(pid_file.read_text()), signal.SIGTERM)
