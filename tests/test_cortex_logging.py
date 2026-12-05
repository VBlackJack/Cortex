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
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest
from filelock import FileLock

import cortex_logging
from cortex_logging import SharedRotatingFileHandler

MAX_BYTES = 200
BACKUPS = 3
RETRY_SECONDS = 30.0
FILLER = "x" * 40
PROCESS_COUNT = 2
LINES_PER_PROCESS = 400
PROCESS_BACKUPS = 100
PROCESS_MAX_BYTES = 2000
PROCESS_TIMEOUT_SECONDS = 120
REPO_ROOT = Path(__file__).resolve().parent.parent


def _handler(
    tmp_path: Path, *, backups: int = BACKUPS, lock_timeout: float = 0.05
) -> SharedRotatingFileHandler:
    handler = SharedRotatingFileHandler(
        tmp_path / "cortex.log",
        max_bytes=MAX_BYTES,
        backup_count=backups,
        lock_path=tmp_path / "cortex.lock",
        lock_timeout=lock_timeout,
        rollover_retry_seconds=RETRY_SECONDS,
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    return handler


def _record(message: str) -> logging.LogRecord:
    return logging.LogRecord("cortex.test", logging.INFO, __file__, 1, message, None, None)


def _all_text(directory: Path) -> str:
    return "".join(
        path.read_text(encoding="utf-8") for path in sorted(directory.glob("cortex.log*"))
    )


def _capture_errors(
    handler: SharedRotatingFileHandler, monkeypatch: pytest.MonkeyPatch
) -> list[logging.LogRecord]:
    errors: list[logging.LogRecord] = []
    monkeypatch.setattr(handler, "handleError", errors.append)
    return errors


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_record_is_written_and_stream_stays_open(tmp_path: Path) -> None:
    handler = _handler(tmp_path)
    handler.emit(_record("hello"))
    first_stream = handler.stream
    handler.emit(_record("again"))

    assert first_stream is not None
    assert handler.stream is first_stream
    assert (tmp_path / "cortex.log").read_text(encoding="utf-8") == "hello\nagain\n"
    handler.close()
    assert handler.stream is None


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
    assert not list(tmp_path.glob("*.rotating"))
    for path in tmp_path.glob("cortex.log*"):
        assert path.stat().st_size <= MAX_BYTES + 100


def test_lock_file_name_is_not_matched_by_log_discovery(tmp_path: Path) -> None:
    handler = _handler(tmp_path)
    for index in range(20):
        handler.emit(_record(f"line {index:03d} {FILLER}"))
    handler.close()

    assert "cortex.lock" not in {path.name for path in tmp_path.glob("cortex.log*")}


def test_failed_rename_loses_nothing_and_retries_after_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for index in range(1, BACKUPS + 1):
        (tmp_path / f"cortex.log.{index}").write_text(f"backup {index}\n", encoding="utf-8")
    handler = _handler(tmp_path)
    clock = _Clock()
    monkeypatch.setattr(cortex_logging, "monotonic", clock)
    errors = _capture_errors(handler, monkeypatch)
    real_replace = os.replace
    failing = [True]
    attempts: list[str] = []

    def flaky_replace(source: str | Path, target: str | Path) -> None:
        attempts.append(str(source))
        if failing[0]:
            raise PermissionError(32, "in use")
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", flaky_replace)

    for index in range(10):
        handler.emit(_record(f"line {index} {FILLER}"))
    log = tmp_path / "cortex.log"
    assert errors == []
    assert len(attempts) == 1
    assert log.stat().st_size > MAX_BYTES
    for index in range(1, BACKUPS + 1):
        assert (tmp_path / f"cortex.log.{index}").read_text(encoding="utf-8") == (
            f"backup {index}\n"
        )

    failing[0] = False
    handler.emit(_record(f"still backing off {FILLER}"))
    assert len(attempts) == 1

    clock.now += RETRY_SECONDS + 1
    handler.emit(_record("after backoff"))
    handler.close()

    assert errors == []
    assert "line 0" in (tmp_path / "cortex.log.1").read_text(encoding="utf-8")
    assert (tmp_path / "cortex.log.2").read_text(encoding="utf-8") == "backup 1\n"
    assert (tmp_path / "cortex.log.3").read_text(encoding="utf-8") == "backup 2\n"
    assert "after backoff" in log.read_text(encoding="utf-8")


def test_interrupted_rotation_is_completed_by_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(tmp_path, backups=50)
    clock = _Clock()
    monkeypatch.setattr(cortex_logging, "monotonic", clock)
    errors = _capture_errors(handler, monkeypatch)
    (tmp_path / "cortex.log.1").write_text("old backup\n", encoding="utf-8")
    real_replace = os.replace

    def fail_shift(source: str | Path, target: str | Path) -> None:
        if str(target).endswith(".2"):
            raise PermissionError(32, "in use")
        real_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_shift)
        for index in range(10):
            handler.emit(_record(f"first {index} {FILLER}"))
    assert errors == []
    assert (tmp_path / "cortex.log.rotating").exists()

    clock.now += RETRY_SECONDS + 1
    for index in range(10):
        handler.emit(_record(f"second {index} {FILLER}"))
    handler.close()

    assert not (tmp_path / "cortex.log.rotating").exists()
    text = _all_text(tmp_path)
    assert "old backup" in text
    assert "first 0" in text


def test_legacy_rotation_temp_file_is_finished_by_the_next_rotation(tmp_path: Path) -> None:
    handler = _handler(tmp_path, backups=50)
    (tmp_path / "cortex.rotating").write_text("legacy interrupted\n", encoding="utf-8")

    for index in range(10):
        handler.emit(_record(f"line {index} {FILLER}"))
    handler.close()

    assert not (tmp_path / "cortex.rotating").exists()
    assert "legacy interrupted" in _all_text(tmp_path)


def test_two_handlers_keep_every_record_across_a_rotation(tmp_path: Path) -> None:
    first = _handler(tmp_path, backups=50)
    second = _handler(tmp_path, backups=50)
    expected = ["seed", "seed from second"]
    first.emit(_record("seed"))
    second.emit(_record("seed from second"))
    for index in range(30):
        message = f"first {index:02d} {FILLER}"
        expected.append(message)
        first.emit(_record(message))
    assert (tmp_path / "cortex.log.1").exists()

    message = "second after rotation"
    expected.append(message)
    second.emit(_record(message))
    first.close()
    second.close()

    assert message in (tmp_path / "cortex.log").read_text(encoding="utf-8")
    assert sorted(_all_text(tmp_path).splitlines()) == sorted(expected)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing semantics")
def test_another_handler_holding_the_file_open_does_not_block_rotation(
    tmp_path: Path,
) -> None:
    holder = _handler(tmp_path, backups=50)
    writer = _handler(tmp_path, backups=50)
    holder.emit(_record("held open"))
    for index in range(10):
        writer.emit(_record(f"line {index} {FILLER}"))

    assert (tmp_path / "cortex.log.1").exists()
    holder.emit(_record("holder after rotation"))
    holder.close()
    writer.close()
    assert "holder after rotation" in (tmp_path / "cortex.log").read_text(encoding="utf-8")
    assert "held open" in _all_text(tmp_path)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing semantics")
def test_foreign_open_handle_blocks_rotation_without_losing_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cortex.log.1").write_text("backup 1\n", encoding="utf-8")
    handler = _handler(tmp_path)
    clock = _Clock()
    monkeypatch.setattr(cortex_logging, "monotonic", clock)
    errors = _capture_errors(handler, monkeypatch)
    log = tmp_path / "cortex.log"
    handler.emit(_record("seed " + "x" * 190))

    with log.open("rb"):
        handler.emit(_record(f"blocked {FILLER}"))
        handler.emit(_record("still blocked"))
        assert errors == []
        assert (tmp_path / "cortex.log.1").read_text(encoding="utf-8") == "backup 1\n"
        assert not (tmp_path / "cortex.log.2").exists()
        assert "still blocked" in log.read_text(encoding="utf-8")

    handler.emit(_record("inside backoff"))
    assert not (tmp_path / "cortex.log.2").exists()

    clock.now += RETRY_SECONDS + 1
    handler.emit(_record("rotates now"))
    handler.close()

    assert errors == []
    assert (tmp_path / "cortex.log.2").read_text(encoding="utf-8") == "backup 1\n"
    assert "seed" in (tmp_path / "cortex.log.1").read_text(encoding="utf-8")
    assert "rotates now" in log.read_text(encoding="utf-8")


def test_lock_timeout_writes_without_rotating(tmp_path: Path) -> None:
    handler = _handler(tmp_path)
    handler.emit(_record("seed " + "x" * 190))
    with FileLock(str(tmp_path / "cortex.lock")):
        handler.emit(_record(f"timed out {FILLER}"))
    handler.close()

    assert not (tmp_path / "cortex.log.1").exists()
    assert "timed out" in (tmp_path / "cortex.log").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("method", "error"),
    [
        ("acquire", RuntimeError("lock broken")),
        ("acquire", NotImplementedError("no lock")),
        ("acquire", OSError("lock open failed")),
        ("release", OSError("unlock failed")),
        ("release", RuntimeError("unlock broken")),
    ],
)
def test_lock_failures_never_escape_emit_and_the_record_is_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    error: Exception,
) -> None:
    handler = _handler(tmp_path)
    errors = _capture_errors(handler, monkeypatch)
    real: Callable[..., object] = getattr(handler._file_lock, method)

    def broken(*args: object, **kwargs: object) -> object:
        if method == "release":
            real(*args, **kwargs)
        raise error

    monkeypatch.setattr(handler._file_lock, method, broken)

    handler.emit(_record("seed " + "x" * 190))
    handler.emit(_record("written despite the lock"))
    handler.close()

    assert errors == []
    assert "written despite the lock" in _all_text(tmp_path)


_WRITER_SCRIPT = textwrap.dedent(
    """
    import logging
    import sys
    from pathlib import Path

    from cortex_logging import SharedRotatingFileHandler

    directory = Path(sys.argv[1])
    name = sys.argv[2]
    count = int(sys.argv[3])
    handler = SharedRotatingFileHandler(
        directory / "cortex.log",
        max_bytes=int(sys.argv[4]),
        backup_count=int(sys.argv[5]),
        lock_path=directory / "cortex.lock",
        lock_timeout=10.0,
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.getLogger("writer")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    for index in range(count):
        logger.info("%s %04d %s", name, index, "y" * 40)
    handler.close()
    """
)


def test_two_processes_rotate_concurrently_without_errors_or_lost_lines(
    tmp_path: Path,
) -> None:
    processes = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                _WRITER_SCRIPT,
                str(tmp_path),
                f"proc{number}",
                str(LINES_PER_PROCESS),
                str(PROCESS_MAX_BYTES),
                str(PROCESS_BACKUPS),
            ],
            cwd=REPO_ROOT,
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for number in range(PROCESS_COUNT)
    ]
    stderr_output = []
    for process in processes:
        _, stderr = process.communicate(timeout=PROCESS_TIMEOUT_SECONDS)
        stderr_output.append(stderr)
        assert process.returncode == 0, stderr

    assert all("Logging error" not in text for text in stderr_output)
    lines = [line for line in _all_text(tmp_path).splitlines() if line]
    assert len(lines) == PROCESS_COUNT * LINES_PER_PROCESS
    assert len(set(lines)) == len(lines)
    assert not list(tmp_path.glob("*.rotating"))
