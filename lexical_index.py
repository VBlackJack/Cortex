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
"""Persistent SQLite FTS5 index derived exclusively from Chroma."""

from __future__ import annotations

import contextlib
import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chroma_client import iter_collection_pages
from config import (
    CHROMA_PATH,
    COLLECTION_NAME,
    LEXICAL_INDEX_CONTRACT_VERSION,
    VAULT_SOURCE_KIND,
)

LEXICAL_SCHEMA_VERSION = "2"
DEFAULT_LEXICAL_PATH = Path(CHROMA_PATH).parent / "lexical.db"
_LEXICAL_BATCH_FLUSH_OPS = 100
_TOKEN_PATTERN = re.compile(r"\w+", re.UNICODE)


def sanitize_fts5_query(query: str) -> str | None:
    """Neutralize FTS5 syntax by retaining word tokens and quoting each one."""
    tokens = _TOKEN_PATTERN.findall(query)
    if not tokens:
        return None
    return " OR ".join(f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens)


def _read_only_connection(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.execute("PRAGMA query_only = ON")
    return connection


class LexicalIndex:
    """Transactional FTS5 storage keyed by complete Chroma chunk IDs."""

    def __init__(self, path: str | Path = DEFAULT_LEXICAL_PATH) -> None:
        self.path = Path(path)
        self._batch_conn: sqlite3.Connection | None = None
        self._batch_ops = 0

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        """Yield a read connection, reusing the active batch connection if open."""
        if self._batch_conn is not None:
            yield self._batch_conn
            return
        with closing(_read_only_connection(self.path)) as connection:
            yield connection

    def _connect_write(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def batch_write(self) -> Iterator[None]:
        """Batch multiple file updates in bounded SQLite transactions."""
        if self._batch_conn is not None:
            yield
            return
        connection = self._connect_write()
        connection.isolation_level = None
        connection.execute("BEGIN IMMEDIATE")
        self._batch_conn = connection
        self._batch_ops = 0
        try:
            yield
            if connection.in_transaction:
                connection.execute("COMMIT")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
            raise
        finally:
            self._batch_conn = None
            self._batch_ops = 0
            with contextlib.suppress(sqlite3.Error):
                connection.close()

    def _run_write_op(self, operation: Callable[[sqlite3.Connection], None]) -> None:
        """Run one per-file write op, isolated via SAVEPOINT during batch writes."""
        connection = self._batch_conn
        if connection is None:
            with closing(self._connect_write()) as standalone, standalone:
                operation(standalone)
            return
        connection.execute("SAVEPOINT cortex_file_op")
        try:
            operation(connection)
            connection.execute("RELEASE SAVEPOINT cortex_file_op")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                connection.execute("ROLLBACK TO SAVEPOINT cortex_file_op")
                connection.execute("RELEASE SAVEPOINT cortex_file_op")
            raise
        self._batch_ops += 1
        if self._batch_ops >= _LEXICAL_BATCH_FLUSH_OPS:
            connection.execute("COMMIT")
            connection.execute("BEGIN IMMEDIATE")
            self._batch_ops = 0

    @staticmethod
    def _create_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            "CREATE VIRTUAL TABLE chunks USING fts5("
            "id UNINDEXED, path UNINDEXED, section UNINDEXED, "
            "source_kind UNINDEXED, author UNINDEXED, "
            "occurred_at_epoch_ms UNINDEXED, updated_at_epoch_ms UNINDEXED, text, "
            "tokenize='unicode61 remove_diacritics 2')"
        )
        connection.execute(
            "CREATE TABLE meta (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)"
        )

    @staticmethod
    def _write_meta(connection: sqlite3.Connection) -> None:
        values = {
            "schema_version": LEXICAL_SCHEMA_VERSION,
            "contract_version": LEXICAL_INDEX_CONTRACT_VERSION,
            "created_utc": datetime.now(UTC).isoformat(),
            "source_collection": COLLECTION_NAME,
        }
        connection.executemany(
            "INSERT INTO meta(key, value) VALUES (?, ?)",
            values.items(),
        )

    def metadata(self) -> dict[str, str] | None:
        if not self.path.is_file():
            return None
        try:
            with self._read() as connection:
                return dict(connection.execute("SELECT key, value FROM meta"))
        except sqlite3.Error:
            return None

    def is_compatible(self) -> bool:
        metadata = self.metadata()
        return bool(
            metadata
            and metadata.get("schema_version") == LEXICAL_SCHEMA_VERSION
            and metadata.get("contract_version") == LEXICAL_INDEX_CONTRACT_VERSION
            and metadata.get("source_collection") == COLLECTION_NAME
        )

    def count(self) -> int:
        with self._read() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])

    def ids(self) -> set[str]:
        with self._read() as connection:
            return {str(row[0]) for row in connection.execute("SELECT id FROM chunks")}

    def replace_file(self, chunks: list[dict[str, Any]]) -> None:
        if not chunks:
            raise ValueError("cannot replace a lexical file with no chunks")
        paths = {chunk["metadata"].get("path") for chunk in chunks}
        if len(paths) != 1 or not isinstance(next(iter(paths)), str):
            raise ValueError("lexical chunks must describe exactly one path")
        path = next(iter(paths))
        source_kinds = {
            chunk["metadata"].get("source_kind") or VAULT_SOURCE_KIND for chunk in chunks
        }
        if len(source_kinds) != 1:
            raise ValueError("lexical chunks must describe exactly one source kind")
        source_kind = next(iter(source_kinds))
        rows = [
            (
                chunk["id"],
                path,
                chunk["metadata"].get("section", ""),
                chunk["metadata"].get("source_kind"),
                chunk["metadata"].get("author"),
                chunk["metadata"].get("occurred_at_epoch_ms"),
                chunk["metadata"].get("updated_at_epoch_ms"),
                chunk["text"],
            )
            for chunk in chunks
        ]
        def _apply(connection: sqlite3.Connection) -> None:
            connection.execute(
                "DELETE FROM chunks WHERE path = ? AND COALESCE(source_kind, ?) = ?",
                (path, VAULT_SOURCE_KIND, source_kind),
            )
            connection.executemany(
                "INSERT INTO chunks("
                "id, path, section, source_kind, author, occurred_at_epoch_ms, "
                "updated_at_epoch_ms, text"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

        self._run_write_op(_apply)

    def delete_path(self, path: str, *, source_kind: str | None = None) -> None:
        """Delete one path only within its source domain; legacy rows belong to notes."""
        resolved_kind = source_kind or VAULT_SOURCE_KIND

        def _apply(connection: sqlite3.Connection) -> None:
            connection.execute(
                "DELETE FROM chunks WHERE path = ? AND COALESCE(source_kind, ?) = ?",
                (path, VAULT_SOURCE_KIND, resolved_kind),
            )

        self._run_write_op(_apply)

    def search(
        self,
        query: str,
        *,
        section: str | None = None,
        source_kinds: Sequence[str] | None = None,
        authors: Sequence[str] | None = None,
        occurred_at_from_ms: int | None = None,
        occurred_at_to_ms: int | None = None,
        updated_at_from_ms: int | None = None,
        updated_at_to_ms: int | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        sanitized = sanitize_fts5_query(query)
        if sanitized is None or limit <= 0:
            return []
        sql = (
            "SELECT id, path, section, source_kind, author, "
            "occurred_at_epoch_ms, updated_at_epoch_ms, text, bm25(chunks) "
            "FROM chunks "
            "WHERE chunks MATCH ?"
        )
        params: list[Any] = [sanitized]
        if section is not None:
            sql += " AND section = ?"
            params.append(section)
        for column, values in (("source_kind", source_kinds), ("author", authors)):
            if values:
                placeholders = ", ".join("?" for _value in values)
                sql += f" AND {column} IN ({placeholders})"
                params.extend(values)
        for column, operator, value in (
            ("occurred_at_epoch_ms", ">=", occurred_at_from_ms),
            ("occurred_at_epoch_ms", "<=", occurred_at_to_ms),
            ("updated_at_epoch_ms", ">=", updated_at_from_ms),
            ("updated_at_epoch_ms", "<=", updated_at_to_ms),
        ):
            if value is not None:
                sql += f" AND CAST({column} AS INTEGER) {operator} ?"
                params.append(value)
        sql += " ORDER BY bm25(chunks), id LIMIT ?"
        params.append(limit)
        with self._read() as connection:
            rows = connection.execute(sql, params).fetchall()
        hits: list[dict[str, Any]] = []
        for (
            chunk_id,
            path,
            row_section,
            source_kind,
            author,
            occurred_at_epoch_ms,
            updated_at_epoch_ms,
            text,
            score,
        ) in rows:
            metadata = {
                "path": str(path),
                "section": str(row_section),
                "source_kind": source_kind,
                "author": author,
                "occurred_at_epoch_ms": occurred_at_epoch_ms,
                "updated_at_epoch_ms": updated_at_epoch_ms,
            }
            hits.append(
                {
                    "id": str(chunk_id),
                    "path": str(path),
                    "section": str(row_section),
                    "text": str(text),
                    "bm25": float(score),
                    "metadata": {
                        key: value for key, value in metadata.items() if value is not None
                    },
                }
            )
        return hits

    def rebuild(self, collection: Any) -> None:
        with closing(self._connect_write()) as connection, connection:
            connection.execute("DROP TABLE IF EXISTS chunks")
            connection.execute("DROP TABLE IF EXISTS meta")
            self._create_schema(connection)
            self._write_meta(connection)
            for page in iter_collection_pages(
                collection,
                include=["documents", "metadatas"],
            ):
                ids = page.get("ids") or []
                documents = page.get("documents") or []
                metadatas = page.get("metadatas") or []
                rows = []
                for chunk_id, document, metadata in zip(
                    ids, documents, metadatas, strict=True
                ):
                    if not isinstance(document, str) or not isinstance(metadata, dict):
                        raise ValueError("Chroma returned an invalid lexical source row")
                    rows.append(
                        (
                            chunk_id,
                            metadata.get("path", ""),
                            metadata.get("section", ""),
                            metadata.get("source_kind"),
                            metadata.get("author"),
                            metadata.get("occurred_at_epoch_ms"),
                            metadata.get("updated_at_epoch_ms"),
                            document,
                        )
                    )
                connection.executemany(
                    "INSERT INTO chunks("
                    "id, path, section, source_kind, author, occurred_at_epoch_ms, "
                    "updated_at_epoch_ms, text"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )


def chroma_ids(collection: Any) -> set[str]:
    """Return every chunk id in the collection, reading ids only."""
    ids: set[str] = set()
    for page in iter_collection_pages(collection, include=[]):
        ids.update(str(chunk_id) for chunk_id in page.get("ids") or [])
    return ids


def prepare_lexical_index(
    collection: Any,
    path: str | Path = DEFAULT_LEXICAL_PATH,
    *,
    source_ids: set[str] | None = None,
) -> LexicalIndex:
    """Return a synchronized index, rebuilding from Chroma when necessary."""
    index = LexicalIndex(path)
    resolved_source_ids = chroma_ids(collection) if source_ids is None else source_ids
    ready = index.is_compatible()
    if ready:
        try:
            ready = index.count() == len(resolved_source_ids) and (
                not resolved_source_ids or index.ids() == resolved_source_ids
            )
        except (OSError, sqlite3.Error):
            ready = False
    if not ready:
        index.rebuild(collection)
    return index
