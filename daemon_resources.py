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
"""Process-wide index readers for the shared daemon.

A long-lived Chroma client does not see vectors written by another process: Chroma
keeps one cached system per path, and its vector segment stays as it was loaded, while
counts and metadata, read from SQLite, already show the new rows. Measured on chromadb
1.5.7: after an external upsert, a query through the old client, and through a new
client object on the same path, still missed the new chunks; a client opened after the
system cache was dropped found them. The daemon therefore reopens its client once it
observes that another process wrote and the write lock is free again.

A write is observed through a marker: the identity of the database file and the last
logged write of each collection. Unlike the size and time of the files, the marker does
not move when a process only opens or queries the index.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import filelock

from lexical_index import DEFAULT_LEXICAL_PATH, LexicalIndex, read_only_uri

_LOG = logging.getLogger("cortex.daemon.resources")

_CHROMA_DATABASE_NAME = "chroma.sqlite3"
_LOGGED_WRITES_QUERY = (
    "SELECT s.id, m.seq_id FROM segments s LEFT JOIN max_seq_id m ON m.segment_id = s.id "
    "WHERE s.scope = 'METADATA' ORDER BY s.id"
)
_MARKER_TABLES_QUERY = (
    "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' "
    "AND name IN ('segments', 'max_seq_id')"
)
_MARKER_TABLE_COUNT = 2
# A read keeps its client rather than wait for a writer: it looks again next time.
_READ_MARKER_WAIT_SECONDS = 0.05
# A write has no next time: the client must be current before it starts.
_WRITE_MARKER_WAIT_SECONDS = 2.0

# (identity of the database file, last logged write of each collection)
_Marker = tuple[tuple[int, ...], tuple[tuple[Any, ...], ...]]
_EMPTY_MARKER: _Marker = ((), ())


class SharedIndex:
    """One Chroma client for the whole daemon, reopened after an external write.

    Each read holds reading() for as long as it uses the client, and begin_write()
    holds it while it replaces the client, so a reopen never closes a client in use.
    The tool runtime also allows one read at a time, so the reopen made by client()
    for one read never closes the client of another. A write by this process is
    bracketed, under the write lock, by begin_write() and end_write(): it goes
    through this very client and needs no reopen while it runs.

    Order of the locks: reading() first, the guard second, never the other way
    round, since a read holds reading() when it asks client() for the guard. Both
    are blocking: never take them on the event loop.
    """

    def __init__(
        self,
        *,
        chroma_path: Path,
        write_lock_path: str,
        factory: Callable[[], Any],
    ) -> None:
        self._chroma_path = chroma_path
        self._write_lock_path = write_lock_path
        self._factory = factory
        self._guard = threading.Lock()
        self._reading = threading.Lock()
        self._client: Any = None
        # None: unknown or no longer trusted, so the next known marker reopens.
        self._marker: _Marker | None = None
        self._writers = 0
        self.reopen_count = 0

    def _read_marker(self, wait_seconds: float) -> _Marker | None:
        """Return the marker of the database on disk, or None when it cannot be read."""
        database = self._chroma_path / _CHROMA_DATABASE_NAME
        try:
            status = database.stat()
            with closing(
                sqlite3.connect(read_only_uri(database), uri=True, timeout=wait_seconds)
            ) as connection:
                (tables,) = connection.execute(_MARKER_TABLES_QUERY).fetchone()
                if tables < _MARKER_TABLE_COUNT:
                    return _EMPTY_MARKER
                writes = tuple(connection.execute(_LOGGED_WRITES_QUERY).fetchall())
        except FileNotFoundError:
            return _EMPTY_MARKER
        except (OSError, sqlite3.Error):
            return None
        # Without any collection there is nothing a client could have missed.
        return ((status.st_dev, status.st_ino), writes) if writes else _EMPTY_MARKER

    def _external_writer_active(self) -> bool:
        probe = filelock.FileLock(self._write_lock_path, timeout=0)
        try:
            probe.acquire(timeout=0)
        except filelock.Timeout:
            return True
        except OSError:
            return True
        probe.release()
        return False

    def _open(self) -> None:
        # The marker is read first: a write that lands while the client opens then
        # differs from it and reopens once more, instead of going unseen.
        marker = self._read_marker(_READ_MARKER_WAIT_SECONDS)
        self._client = self._factory()
        self._marker = marker

    def _close(self) -> None:
        from chromadb.api.shared_system_client import SharedSystemClient

        client, self._client = self._client, None
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()
        # Drop every cached system so the next client loads the segments from disk.
        SharedSystemClient.clear_system_cache()

    def close(self) -> None:
        """Release the database files; the next client() would open them again."""
        with self._reading, self._guard:
            self._close()

    def client(self) -> Any:
        """Return the shared client, reopened first when another process wrote."""
        with self._guard:
            if self._client is None:
                self._open()
            elif self._writers == 0:
                marker = self._read_marker(_READ_MARKER_WAIT_SECONDS)
                if (
                    marker is not None
                    and marker != self._marker
                    and not self._external_writer_active()
                ):
                    self._reopen()
            return self._client

    def _reopen(self) -> None:
        self._close()
        self._open()
        self.reopen_count += 1
        _LOG.info("daemon_index_reopened count=%s", self.reopen_count)

    @contextmanager
    def reading(self) -> Iterator[None]:
        """Keep the client of this read from being replaced by a write."""
        with self._reading:
            yield

    def begin_write(self) -> None:
        """Catch up with other writers, then mark a write by this process.

        The caller holds the write lock, so no other writer can be active and the
        lock is not probed: the probe would see the caller's own lock. Every read
        is waited for before the client is replaced. An unknown marker reopens too:
        a write through a client that is behind the disk corrupts the vectors.
        Nothing stays marked when the reopen fails.
        """
        with self._reading, self._guard:
            if self._client is not None:
                marker = self._read_marker(_WRITE_MARKER_WAIT_SECONDS)
                if marker is None or marker != self._marker:
                    self._reopen()
            self._writers += 1

    def end_write(self, trusted: bool) -> None:
        """End a write by this process; never raises.

        A trusted client is current with what it wrote itself. After any other end
        the marker is forgotten, so that the next read reopens.
        """
        with self._guard:
            self._writers -= 1
            self._marker = self._read_marker(_WRITE_MARKER_WAIT_SECONDS) if trusted else None


def _shared_read_only_connection(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(read_only_uri(path), uri=True, check_same_thread=False)
    connection.execute("PRAGMA query_only = ON")
    return connection


class HeldLexicalIndex(LexicalIndex):
    """A lexical index that keeps one read-only connection for the whole process.

    The connection is reopened when the database file is replaced, and after any
    SQLite error. A lock serializes its use across worker threads.
    """

    def __init__(self, path: str | Path = DEFAULT_LEXICAL_PATH) -> None:
        super().__init__(path)
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self._identity: tuple[int, int] | None = None

    def _file_identity(self) -> tuple[int, int] | None:
        try:
            status = self.path.stat()
        except OSError:
            return None
        return status.st_dev, status.st_ino

    def _drop(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            with contextlib.suppress(sqlite3.Error):
                connection.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            identity = self._file_identity()
            if self._connection is None or identity != self._identity:
                self._drop()
                self._connection = _shared_read_only_connection(self.path)
                self._identity = identity
            try:
                yield self._connection
            except sqlite3.Error:
                self._drop()
                raise

    def close(self) -> None:
        """Close the held connection."""
        with self._lock:
            self._drop()


__all__ = ["HeldLexicalIndex", "SharedIndex"]
