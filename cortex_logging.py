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
"""Cortex stderr and bounded rotating-file logging configuration."""

from __future__ import annotations

import logging
import sys
from contextlib import suppress
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import monotonic

from filelock import FileLock, Timeout

from config import (
    CORTEX_LOG_DIR,
    LOG_BACKUP_COUNT,
    LOG_FILE_NAME,
    LOG_LOCK_FILE_NAME,
    LOG_LOCK_TIMEOUT_SECONDS,
    LOG_MAX_BYTES,
    LOG_ROLLOVER_RETRY_SECONDS,
)
from data_home import LOG_TIMESTAMP_FORMAT

_HANDLER_MARKER = "_cortex_managed_handler"


class SharedRotatingFileHandler(RotatingFileHandler):
    """Rotating file handler safe to share between concurrent Cortex processes.

    Every record is written under a cross-process file lock and the log file is
    opened only for the duration of that write, so a long-lived process never
    keeps cortex.log open between records. Rotation happens only while the lock
    is held. When the rename still fails (a foreign process such as an antivirus
    holds the file), the failure is not reported as a logging error: rotation is
    retried after a backoff and the record is written regardless.
    """

    def __init__(
        self,
        filename: str | Path,
        *,
        max_bytes: int,
        backup_count: int,
        lock_path: str | Path,
        lock_timeout: float = LOG_LOCK_TIMEOUT_SECONDS,
        rollover_retry_seconds: float = LOG_ROLLOVER_RETRY_SECONDS,
    ) -> None:
        super().__init__(
            filename,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
            delay=True,
        )
        self._file_lock = FileLock(str(lock_path))
        self._lock_timeout = lock_timeout
        self._rollover_retry_seconds = rollover_retry_seconds
        self._retry_deadline = 0.0
        self._lock_held = False

    def emit(self, record: logging.LogRecord) -> None:
        """Write one record under the cross-process lock, then release the file."""
        try:
            self._file_lock.acquire(timeout=self._lock_timeout)
            self._lock_held = True
        except Timeout:
            self._lock_held = False
        except OSError:
            self.handleError(record)
            return
        try:
            super().emit(record)
        finally:
            self._release_stream()
            if self._lock_held:
                self._lock_held = False
                self._file_lock.release()

    def shouldRollover(self, record: logging.LogRecord) -> bool:
        """Allow rollover only under the lock and outside a failure backoff."""
        if not self._lock_held or monotonic() < self._retry_deadline:
            return False
        return bool(super().shouldRollover(record))

    def doRollover(self) -> None:
        """Rotate, deferring to a later record when the rename is refused."""
        try:
            super().doRollover()
        except OSError:
            self._retry_deadline = monotonic() + self._rollover_retry_seconds

    def _release_stream(self) -> None:
        """Close the log file so no handle outlives the record being written."""
        stream = self.stream
        setattr(self, "stream", None)
        if stream is not None:
            with suppress(OSError):
                stream.close()


def configure_logging(
    *,
    log_dir: str | Path | None = None,
    logger_name: str = "cortex",
    level: int = logging.INFO,
    max_bytes: int = LOG_MAX_BYTES,
    backup_count: int = LOG_BACKUP_COUNT,
) -> logging.Logger:
    """Configure stderr plus rotating logs without duplicating handlers.

    Callers must log operational metadata only: paths, statuses and counters,
    never document or chunk contents. The directory defaults to the module's
    CORTEX_LOG_DIR at call time, so a test can redirect it before an entry
    point runs.
    """
    target = logging.getLogger(logger_name)
    target.setLevel(level)
    target.propagate = False
    if any(getattr(handler, _HANDLER_MARKER, False) for handler in target.handlers):
        return target

    directory = Path(CORTEX_LOG_DIR if log_dir is None else log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt=LOG_TIMESTAMP_FORMAT,
    )

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)
    setattr(stderr_handler, _HANDLER_MARKER, True)

    file_handler = SharedRotatingFileHandler(
        directory / LOG_FILE_NAME,
        max_bytes=max_bytes,
        backup_count=backup_count,
        lock_path=directory / LOG_LOCK_FILE_NAME,
    )
    file_handler.setFormatter(formatter)
    setattr(file_handler, _HANDLER_MARKER, True)

    target.addHandler(stderr_handler)
    target.addHandler(file_handler)
    return target
