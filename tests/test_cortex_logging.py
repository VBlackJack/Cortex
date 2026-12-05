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
"""Concurrent-safe rotating log handler tests."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import pytest
from filelock import FileLock

import cortex_logging
from cortex_logging import SharedRotatingFileHandler

MAX_BYTES = 200
BACKUPS = 3
RETRY_SECONDS = 30.0
FILLER = "x" * 40


def _handler(tmp_path: Path) -> SharedRotatingFileHandler:
    handler = SharedRotatingFileHandler(
        tmp_path / "cortex.log",
        max_bytes=MAX_BYTES,
        backup_count=BACKUPS,
        lock_path=tmp_path / "cortex.lock",
        lock_timeout=0.05,
        rollover_retry_seconds=RETRY_SECONDS,
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    return handler


def _record(message: str) -> logging.LogRecord:
    return logging.LogRecord("cortex.test", logging.INFO, __file__, 1, message, None, None)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_record_is_written_and_stream_is_not_kept_open(tmp_path: Path) -> None:
    handler = _handler(tmp_path)
    handler.emit(_record("hello"))

    assert handler.stream is None
    assert (tmp_path / "cortex.log").read_text(encoding="utf-8") == "hello\n"
    handler.close()


def test_backup_count_stays_bounded(tmp_path: Path) -> None:
    handler = _handler(tmp_path)
    for index in range(100):
        handler.emit(_record(f"line {index:03d} {FILLER}"))
    handler.close()

    names = sorted(path.name for path in tmp_path.glob("cortex.log*"))
    assert names == [
        "cortex.log",
        "cortex.log.1",
        "cortex.log.2",
        "cortex.log.3",
    ]
    for path in tmp_path.glob("cortex.log*"):
        assert path.stat().st_size <= MAX_BYTES + 100


def test_failed_rename_is_not_a_logging_error_and_retries_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(tmp_path)
    clock = _Clock()
    monkeypatch.setattr(cortex_logging, "monotonic", clock)
    errors: list[logging.LogRecord] = []
    monkeypatch.setattr(handler, "handleError", errors.append)
    real_rename = os.rename
    failing = [True]
    attempts: list[object] = []

    def flaky_rename(src: str, dst: str) -> None:
        attempts.append(src)
        if failing[0]:
            raise PermissionError(32, "in use")
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", flaky_rename)

    for index in range(10):
        handler.emit(_record(f"line {index} {FILLER}"))
    log = tmp_path / "cortex.log"
    assert errors == []
    assert len(attempts) == 1
    assert log.stat().st_size > MAX_BYTES
    assert not (tmp_path / "cortex.log.1").exists()

    failing[0] = False
    handler.emit(_record(f"still backing off {FILLER}"))
    assert len(attempts) == 1
    assert not (tmp_path / "cortex.log.1").exists()

    clock.now += RETRY_SECONDS + 1
    handler.emit(_record("after backoff"))
    handler.close()

    assert errors == []
    assert (tmp_path / "cortex.log.1").exists()
    assert "after backoff" in log.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing semantics")
def test_foreign_open_handle_blocks_rotation_without_losing_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(tmp_path)
    clock = _Clock()
    monkeypatch.setattr(cortex_logging, "monotonic", clock)
    errors: list[logging.LogRecord] = []
    monkeypatch.setattr(handler, "handleError", errors.append)
    log = tmp_path / "cortex.log"
    handler.emit(_record("seed " + "x" * 190))

    with log.open("rb"):
        handler.emit(_record(f"blocked {FILLER}"))
        handler.emit(_record("still blocked"))
        assert errors == []
        assert not (tmp_path / "cortex.log.1").exists()
        assert "still blocked" in log.read_text(encoding="utf-8")

    handler.emit(_record("inside backoff"))
    assert not (tmp_path / "cortex.log.1").exists()

    clock.now += RETRY_SECONDS + 1
    handler.emit(_record("rotates now"))
    handler.close()

    assert errors == []
    assert (tmp_path / "cortex.log.1").exists()
    assert "rotates now" in log.read_text(encoding="utf-8")


def test_lock_timeout_writes_without_rotating(tmp_path: Path) -> None:
    handler = _handler(tmp_path)
    handler.emit(_record("seed " + "x" * 190))
    with FileLock(str(tmp_path / "cortex.lock")):
        handler.emit(_record(f"timed out {FILLER}"))
    handler.close()

    assert not (tmp_path / "cortex.log.1").exists()
    assert "timed out" in (tmp_path / "cortex.log").read_text(encoding="utf-8")
