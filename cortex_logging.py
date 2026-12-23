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
import os
import sys
from contextlib import suppress
from pathlib import Path
from time import monotonic
from typing import TextIO

from filelock import FileLock

from config import (
    CORTEX_LOG_DIR,
    LOG_BACKUP_COUNT,
    LOG_FILE_NAME,
    LOG_LOCK_FILE_NAME,
    LOG_LOCK_TIMEOUT_SECONDS,
    LOG_MAX_BYTES,
    LOG_ROLLOVER_RETRY_SECONDS,
    LOG_ROTATION_TEMP_SUFFIX,
)
from data_home import LOG_TIMESTAMP_FORMAT

_HANDLER_MARKER = "_cortex_managed_handler"
_LOG_ENCODING = "utf-8"
_PDF_LIBRARY_LOGGER = "pdfminer"
# Failures a record formatter, the file system or filelock can raise (filelock
# signals a broken lock with RuntimeError or NotImplementedError).
_HANDLED_ERRORS = (
    OSError,
    ValueError,
    TypeError,
    LookupError,
    RuntimeError,
    NotImplementedError,
)

# Win32 CreateFileW flags. Sharing delete lets another process rename the file
# while this handle is open, which the CRT open() used by Python never allows.
_FILE_APPEND_DATA = 0x0004
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_DELETE = 0x00000004
_OPEN_ALWAYS = 4
_FILE_ATTRIBUTE_NORMAL = 0x00000080
_INVALID_HANDLE_VALUE = -1


def _open_append_stream(path: str) -> TextIO:
    """Open a log file for appending in a way that allows concurrent rotation.

    On Windows the file is opened with read, write and delete sharing, so any
    process can rename it while it stays open here. Elsewhere a normal open
    already has those semantics.
    """
    if sys.platform != "win32":
        return open(path, "a", encoding=_LOG_ENCODING)

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    create_file.restype = ctypes.c_void_p
    handle = create_file(
        path,
        _FILE_APPEND_DATA,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        None,
        _OPEN_ALWAYS,
        _FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle is None or handle == ctypes.c_void_p(_INVALID_HANDLE_VALUE).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_APPEND)
    except OSError:
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(handle)
        raise
    return os.fdopen(descriptor, "a", encoding=_LOG_ENCODING)


class SharedRotatingFileHandler(logging.Handler):
    """Rotating file handler safe to share between concurrent Cortex processes.

    The log file is kept open between records and opened so that other
    processes may rename it (see _open_append_stream). Rotation done by
    another process is detected the way logging.handlers.WatchedFileHandler
    does it, by comparing the open file's identity with the path, and the file
    is then reopened. A cross-process lock is taken only for the rotation
    itself. Rotation first renames the base file to a temporary name, so a
    refusal (a foreign process such as an antivirus holds the file) changes
    nothing: no backup is shifted or lost, rotation is retried after a backoff
    and the record is written to the current file regardless. Neither the lock
    nor the rotation can make emit() raise.
    """

    terminator = "\n"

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
        super().__init__()
        self.baseFilename = os.path.abspath(filename)
        self.maxBytes = max_bytes
        self.backupCount = backup_count
        self.stream: TextIO | None = None
        self._file_lock = FileLock(str(lock_path))
        self._lock_timeout = lock_timeout
        self._rollover_retry_seconds = rollover_retry_seconds
        self._retry_deadline = 0.0
        self._temp_path = Path(self.baseFilename + LOG_ROTATION_TEMP_SUFFIX)
        # Earlier versions used with_suffix(), which dropped ".log" from the name.
        self._legacy_temp_path = Path(self.baseFilename).with_suffix(LOG_ROTATION_TEMP_SUFFIX)

    def emit(self, record: logging.LogRecord) -> None:
        """Write one record, rotating first when the size threshold is reached."""
        try:
            message = self.format(record) + self.terminator
            stream = self._current_stream()
            incoming = len(message.encode(_LOG_ENCODING, "replace"))
            if self._rotation_due(stream, incoming):
                self._rotate(incoming)
                stream = self._current_stream()
            stream.write(message)
            stream.flush()
        except RecursionError:
            raise
        except _HANDLED_ERRORS:
            self.handleError(record)

    def flush(self) -> None:
        """Flush the open stream, if any."""
        self.acquire()
        try:
            if self.stream is not None:
                with suppress(OSError, ValueError):
                    self.stream.flush()
        finally:
            self.release()

    def close(self) -> None:
        """Close the stream and deregister the handler."""
        self.acquire()
        try:
            self._close_stream()
        finally:
            self.release()
        super().close()

    def _close_stream(self) -> None:
        stream = self.stream
        self.stream = None
        if stream is not None:
            with suppress(OSError, ValueError):
                stream.close()

    def _is_current(self, stream: TextIO) -> bool:
        """Tell whether the open stream is still the file found at the path."""
        try:
            on_disk = os.stat(self.baseFilename)
            opened = os.fstat(stream.fileno())
        except (OSError, ValueError):
            return False
        return (on_disk.st_dev, on_disk.st_ino) == (opened.st_dev, opened.st_ino)

    def _current_stream(self) -> TextIO:
        """Return a stream on the file now at the path, reopening if it moved."""
        stream = self.stream
        if stream is not None and not self._is_current(stream):
            self._close_stream()
            stream = None
        if stream is None:
            stream = _open_append_stream(self.baseFilename)
            self.stream = stream
        return stream

    def _rotation_due(self, stream: TextIO, incoming: int) -> bool:
        if self.maxBytes <= 0 or monotonic() < self._retry_deadline:
            return False
        try:
            size = os.fstat(stream.fileno()).st_size
        except (OSError, ValueError):
            return False
        return size + incoming >= self.maxBytes

    def _rotate(self, incoming: int) -> None:
        """Rotate under the inter-process lock; any failure only defers it."""
        acquired = False
        try:
            self._file_lock.acquire(timeout=self._lock_timeout)
            acquired = True
            self._rotate_locked(incoming)
        except _HANDLED_ERRORS:
            self._retry_deadline = monotonic() + self._rollover_retry_seconds
        finally:
            if acquired:
                with suppress(*_HANDLED_ERRORS):
                    self._file_lock.release()

    def _rotate_locked(self, incoming: int) -> None:
        for leftover in (self._legacy_temp_path, self._temp_path):
            if leftover.exists():
                # A previous rotation was interrupted after the rename: finish it.
                self._archive_temp_file(leftover)
        stream = self._current_stream()
        if os.fstat(stream.fileno()).st_size + incoming < self.maxBytes:
            return  # another process already rotated
        os.replace(self.baseFilename, self._temp_path)
        self._close_stream()
        self._archive_temp_file(self._temp_path)

    def _backup_path(self, index: int) -> str:
        return f"{self.baseFilename}.{index}"

    def _archive_temp_file(self, temp_path: Path) -> None:
        """Shift the numbered backups up and move the temporary file to slot 1."""
        if self.backupCount <= 0:
            os.remove(temp_path)
            return
        for index in range(self.backupCount - 1, 0, -1):
            source = self._backup_path(index)
            if os.path.exists(source):
                os.replace(source, self._backup_path(index + 1))
        os.replace(temp_path, self._backup_path(1))


def log_file_path() -> Path:
    """Return the log file, from the directory in effect at the time of the call."""
    return Path(CORTEX_LOG_DIR) / LOG_FILE_NAME


def configure_logging(
    *,
    log_dir: str | Path | None = None,
    logger_name: str = "cortex",
    level: int = logging.INFO,
    max_bytes: int = LOG_MAX_BYTES,
    backup_count: int = LOG_BACKUP_COUNT,
    console: bool = True,
) -> logging.Logger:
    """Configure stderr plus rotating logs without duplicating handlers.

    With ``console`` false, the lines go to the file only: a command that words
    its result for a person keeps its console for that result.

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

    handlers: list[logging.Handler] = []
    if console:
        stderr_handler = logging.StreamHandler(sys.stderr)
        stderr_handler.setFormatter(formatter)
        setattr(stderr_handler, _HANDLER_MARKER, True)
        handlers.append(stderr_handler)
    else:
        # The PDF library logs outside this logger, so its warnings would reach
        # the console through Python's last-resort handler.
        logging.getLogger(_PDF_LIBRARY_LOGGER).setLevel(logging.CRITICAL)

    file_handler = SharedRotatingFileHandler(
        directory / LOG_FILE_NAME,
        max_bytes=max_bytes,
        backup_count=backup_count,
        lock_path=directory / LOG_LOCK_FILE_NAME,
    )
    file_handler.setFormatter(formatter)
    setattr(file_handler, _HANDLER_MARKER, True)

    handlers.append(file_handler)
    for handler in handlers:
        target.addHandler(handler)
    return target
