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
"""Read-only SQL view of the index metadata.

This module imports the standard library only: ``cortex status`` and ``cortex
doctor`` import it, and they must load neither the vector database nor the user
configuration. The path of the index and the name of the collection are
therefore arguments.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CHROMA_SQLITE_NAME = "chroma.sqlite3"
# The metadata keys a freshness report reads. "format" and "source_system" tell
# a PDF of the documents folder from a collected document.
METADATA_KEYS = (
    "path",
    "section",
    "source_kind",
    "source_system",
    "format",
    "content_hash",
    "file_content_hash",
    "contract_id",
    "content_hash_contract_version",
)
# Passages, not metadata rows, read by one statement: a passage has one row per
# key, and between two statements a writer can take the database.
PASSAGE_SLICE_SIZE = 10_000
# How long a read waits for a database that a writer holds.
BUSY_WAIT_SECONDS = 5.0
_PRIMARY_RESULT_CODE_MASK = 0xFF
_BUSY_RESULT_CODES = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})
# Row identifiers start at 1.
_BEFORE_FIRST_PASSAGE = 0


def read_only_uri(path: Path, mode: str = "ro") -> str:
    """Return the URI that opens the SQLite database at ``path``, read-only by default."""
    uri = path.resolve().as_uri()
    if not uri.startswith("file:///"):
        # A network path gives file://server/share, and SQLite takes no authority.
        uri = "file:////" + uri.removeprefix("file://")
    return f"{uri}?mode={mode}"


def open_read_only(sqlite_path: Path, *, immutable: bool = False) -> sqlite3.Connection:
    """Open the index database for reading.

    ``immutable`` takes no lock and ignores changes, so it can read in the middle
    of a write. Only a diagnostic that must not fail on a locked index wants it.
    """
    uri = read_only_uri(sqlite_path) + ("&immutable=1" if immutable else "")
    connection = sqlite3.connect(uri, uri=True, timeout=BUSY_WAIT_SECONDS)
    connection.execute("PRAGMA query_only = ON")
    return connection


def is_busy(error: BaseException) -> bool:
    """Tell a database held by another connection from one that cannot be read."""
    code = getattr(error, "sqlite_errorcode", 0) & _PRIMARY_RESULT_CODE_MASK
    return code in _BUSY_RESULT_CODES


def find_collection_id(connection: sqlite3.Connection, name: str) -> str | None:
    row = connection.execute(
        "SELECT id FROM collections WHERE name = ?", (name,)
    ).fetchone()
    return None if row is None else str(row[0])


def _metadata_value(row: Sequence[Any]) -> Any:
    for value in row:
        if value is not None:
            return value
    return None


def read_collection_metadata(
    connection: sqlite3.Connection, collection_id: str
) -> dict[str, Any]:
    rows = connection.execute(
        "SELECT key, str_value, int_value, float_value, bool_value "
        "FROM collection_metadata WHERE collection_id = ?",
        (collection_id,),
    ).fetchall()
    return {str(row[0]): _metadata_value(row[1:]) for row in rows}


def read_passage_metadata(
    connection: sqlite3.Connection, collection_id: str
) -> list[dict[str, Any]]:
    """Return the METADATA_KEYS of every passage, in identifier order.

    Each slice is fetched whole and continues after the last identifier read, so
    no statement stays open between two slices and a passage deleted meanwhile
    cannot make the reading skip another one.
    """
    # SQLite pivots the key/value rows into one row per passage, which avoids
    # building a dictionary entry per metadata row in Python.
    # COALESCE keeps _metadata_value's order: string, int, float, bool.
    pivot_columns = ", ".join(
        "MAX(CASE WHEN m.key = ? THEN COALESCE("
        "m.string_value, m.int_value, m.float_value, m.bool_value) END)"
        for _ in METADATA_KEYS
    )
    query = (
        f"SELECT e.id, {pivot_columns} FROM embeddings e "
        "JOIN segments s ON s.id = e.segment_id "
        "JOIN embedding_metadata m ON m.id = e.id "
        "WHERE s.collection = ? AND s.scope = 'METADATA' "
        f"AND m.key IN ({','.join('?' for _ in METADATA_KEYS)}) "
        "AND e.id > ? GROUP BY e.id ORDER BY e.id LIMIT ?"
    )
    passages: list[dict[str, Any]] = []
    last_id = _BEFORE_FIRST_PASSAGE
    while True:
        rows = connection.execute(
            query,
            (*METADATA_KEYS, collection_id, *METADATA_KEYS, last_id, PASSAGE_SLICE_SIZE),
        ).fetchall()
        passages.extend(
            {
                key: value
                for key, value in zip(METADATA_KEYS, row[1:], strict=True)
                if value is not None
            }
            for row in rows
        )
        if len(rows) < PASSAGE_SLICE_SIZE:
            return passages
        last_id = rows[-1][0]


class MetadataCollection:
    """Minimal Chroma get() adapter backed by read-only SQLite metadata."""

    def __init__(self, metadatas: Sequence[dict[str, Any]]) -> None:
        self._metadatas = list(metadatas)

    def get(
        self,
        *,
        where: Mapping[str, Any] | None = None,
        limit: int = 5_000,
        offset: int = 0,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        rows = self._metadatas
        if where and "section" in where:
            rows = [item for item in rows if item.get("section") == where["section"]]
        return {"metadatas": rows[offset : offset + limit]}


@dataclass(frozen=True)
class IndexContent:
    """What one reading of an existing collection returns."""

    collection_metadata: Mapping[str, Any]
    passages: list[dict[str, Any]]


def read_index(index_path: Path, collection_name: str) -> IndexContent | None:
    """Read one collection of the index folder, creating nothing.

    None means that there is no index yet: no folder, no database file, a
    database without the table of collections, or without this collection. A
    database that is held or damaged raises ``sqlite3.Error``. The connection is
    closed on return.
    """
    sqlite_path = index_path / CHROMA_SQLITE_NAME
    if not sqlite_path.is_file():
        return None
    with closing(open_read_only(sqlite_path)) as connection:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'collections'"
        ).fetchone()
        if table is None:
            return None
        collection_id = find_collection_id(connection, collection_name)
        if collection_id is None:
            return None
        return IndexContent(
            collection_metadata=read_collection_metadata(connection, collection_id),
            passages=read_passage_metadata(connection, collection_id),
        )
