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
import logging
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from chroma_client import iter_collection_pages
from config import (
    CHROMA_PATH,
    COLLECTION_NAME,
    LEXICAL_INDEX_CONTRACT_VERSION,
    VAULT_SOURCE_KIND,
)
from index_metadata import read_only_uri as read_only_uri

_LOG = logging.getLogger("cortex.lexical_index")

LEXICAL_SCHEMA_VERSION = "3"
# The primary SQLite codes of a file that cannot be used any more. A locked file or
# a full disk must never be taken for one: the index would be destroyed.
_DAMAGED_FILE_CODES = frozenset({sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT})
_PRIMARY_RESULT_CODE_MASK = 0xFF
_SIDECAR_SUFFIXES = ("-wal", "-shm")
DEFAULT_LEXICAL_PATH = Path(CHROMA_PATH).parent / "lexical.db"
_LEXICAL_BATCH_FLUSH_OPS = 100
_TOKEN_PATTERN = re.compile(r"\w+", re.UNICODE)
_SEARCH_TOKEN_PATTERN = re.compile(r"[^\W_]+", re.UNICODE)
_TEXT_NORMALIZATION_FORM: Literal["NFC"] = "NFC"
_BM25_EXPR = "bm25(chunks, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 3.0, 2.0, 1.0)"
_SELECT_COLUMNS = (
    "id, path, section, source_kind, author, occurred_at_epoch_ms, "
    "updated_at_epoch_ms, title, header, text, "
    f"{_BM25_EXPR}"
)

# All entries must stay lowercase ASCII with diacritics stripped (matching _fold_token).
_BILINGUAL_STOPWORDS: frozenset[str] = frozenset(
    {
        # French function words and common elision stems
        "a", "ai", "au", "aux", "avec", "avant", "apres", "ce", "ces", "cet",
        "cette", "comment", "dans", "de", "des", "doit", "donc", "dont", "du",
        "elle", "elles", "en", "est", "et", "etaient", "etais", "etait", "ete",
        "etre", "il", "ils", "je", "jusqu", "la", "le", "les", "leur", "leurs",
        "lorsqu", "lorsque", "lui", "ma", "mais", "me", "meme", "mes", "mon",
        "ne", "nos", "notre", "nous", "on", "ou", "par", "pas", "peut", "peuvent",
        "plus", "pour", "puisqu", "qu", "quand", "que", "quel", "quelle",
        "quelles", "quels", "qui", "quoi", "sa", "sans", "se", "ses", "si",
        "son", "sont", "sur", "ta", "te", "tes", "ton", "tout", "tous", "toute",
        "toutes", "tu", "un", "une", "vos", "votre", "vous", "y",
        # English function words and common contraction stems
        "about", "after", "all", "am", "an", "and", "any", "are", "aren", "as",
        "at", "be", "been", "before", "being", "between", "both", "but", "by",
        "can", "could", "couldn", "did", "didn", "do", "does", "doesn", "doing",
        "don", "during", "each", "for", "from", "had", "hadn", "has", "hasn",
        "have", "haven", "having", "he", "her", "here", "hers", "him", "his",
        "how", "i", "if", "in", "into", "is", "isn", "it", "its", "ll", "more",
        "most", "must", "my", "no", "nor", "not", "of", "off", "on", "once",
        "only", "or", "other", "our", "out", "over", "own", "same", "she",
        "should", "shouldn", "so", "some", "such", "than", "that", "the",
        "their", "them", "then", "there", "these", "they", "this", "those",
        "through", "to", "too", "under", "until", "up", "ve", "very", "was",
        "wasn", "we", "were", "weren", "what", "when", "where", "which",
        "while", "who", "whom", "why", "will", "with", "would", "wouldn",
        "you", "your",
    }
)


def _normalize_text(text: str) -> str:
    """Compose text to NFC so decomposed accents stay inside one word token."""
    return unicodedata.normalize(_TEXT_NORMALIZATION_FORM, text)


def _fold_token(token: str) -> str:
    """Match SQLite unicode61 remove_diacritics 2 case and accent folding."""
    return "".join(
        ch for ch in unicodedata.normalize("NFD", token) if not unicodedata.combining(ch)
    ).lower()


def _quote_fts5_token(token: str) -> str:
    return f'"{token.replace(chr(34), chr(34) * 2)}"'


def extract_search_tokens(query: str) -> list[str]:
    """Extract deduplicated non-stopword tokens aligned with FTS5 unicode61."""
    raw_tokens = _SEARCH_TOKEN_PATTERN.findall(_normalize_text(query))
    if not raw_tokens:
        return []
    deduped: list[tuple[str, str]] = []
    seen_folded: set[str] = set()
    for token in raw_tokens:
        folded = _fold_token(token)
        if not folded or folded in seen_folded:
            continue
        seen_folded.add(folded)
        deduped.append((token, folded))
    content_tokens = [
        raw
        for raw, folded in deduped
        if folded not in _BILINGUAL_STOPWORDS
        and not (len(folded) == 1 and folded.isalpha())
    ]
    if content_tokens:
        return content_tokens
    return [raw for raw, _folded in deduped]


def build_fts5_queries(query: str) -> tuple[str | None, str | None, frozenset[str]]:
    """Build strict AND and fallback OR FTS5 match expressions plus folded terms."""
    tokens = extract_search_tokens(query)
    if not tokens:
        return None, None, frozenset()
    folded = frozenset(_fold_token(token) for token in tokens)
    quoted = [_quote_fts5_token(token) for token in tokens]
    if len(quoted) == 1:
        return quoted[0], None, folded
    return " AND ".join(quoted), " OR ".join(quoted), folded


def sanitize_fts5_query(query: str) -> str | None:
    """Neutralize FTS5 syntax by retaining word tokens and quoting each one."""
    tokens = _TOKEN_PATTERN.findall(query)
    if not tokens:
        return None
    return " OR ".join(_quote_fts5_token(token) for token in tokens)


def _matches_min_coverage(
    title: object,
    header: object,
    text: object,
    query_tokens: frozenset[str],
    min_match: int,
) -> bool:
    if min_match <= 1:
        return True
    matched: set[str] = set()
    for field in (title, header, text):
        if not isinstance(field, str) or not field:
            continue
        for token in _SEARCH_TOKEN_PATTERN.findall(_normalize_text(field)):
            folded = _fold_token(token)
            if folded in query_tokens:
                matched.add(folded)
                if len(matched) >= min_match:
                    return True
    return False


def _read_only_connection(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(read_only_uri(path), uri=True)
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
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA foreign_keys = ON")
        except BaseException:
            # A connection left open would forbid deleting a damaged file.
            connection.close()
            raise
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
            "occurred_at_epoch_ms UNINDEXED, updated_at_epoch_ms UNINDEXED, "
            "title, header, text, "
            "tokenize='unicode61 remove_diacritics 2')"
        )
        connection.execute(
            "CREATE TABLE meta (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE chunk_paths ("
            "chunk_rowid INTEGER PRIMARY KEY NOT NULL, "
            "path TEXT NOT NULL, "
            "source_kind TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE INDEX idx_chunk_paths_lookup ON chunk_paths(path, source_kind)"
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

    @staticmethod
    def _delete_path_rows(
        connection: sqlite3.Connection, path: str, source_kind: str
    ) -> None:
        rowids = [
            row[0]
            for row in connection.execute(
                "SELECT chunk_rowid FROM chunk_paths WHERE path = ? AND source_kind = ?",
                (path, source_kind),
            ).fetchall()
        ]
        if rowids:
            connection.executemany(
                "DELETE FROM chunks WHERE rowid = ?",
                [(rowid,) for rowid in rowids],
            )
            connection.execute(
                "DELETE FROM chunk_paths WHERE path = ? AND source_kind = ?",
                (path, source_kind),
            )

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
                str(chunk["metadata"].get("title") or ""),
                str(chunk["metadata"].get("header") or ""),
                chunk["text"],
            )
            for chunk in chunks
        ]

        def _apply(connection: sqlite3.Connection) -> None:
            self._delete_path_rows(connection, path, source_kind)
            path_rows: list[tuple[int, str, str]] = []
            for row in rows:
                cursor = connection.execute(
                    "INSERT INTO chunks("
                    "id, path, section, source_kind, author, occurred_at_epoch_ms, "
                    "updated_at_epoch_ms, title, header, text"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
                if cursor.lastrowid is None:
                    raise sqlite3.IntegrityError("SQLite did not return an FTS5 rowid")
                path_rows.append((int(cursor.lastrowid), path, source_kind))
            connection.executemany(
                "INSERT INTO chunk_paths(chunk_rowid, path, source_kind) VALUES (?, ?, ?)",
                path_rows,
            )

        self._run_write_op(_apply)

    def delete_path(self, path: str, *, source_kind: str | None = None) -> None:
        """Delete one path only within its source domain; legacy rows belong to notes."""
        resolved_kind = source_kind or VAULT_SOURCE_KIND

        def _apply(connection: sqlite3.Connection) -> None:
            self._delete_path_rows(connection, path, resolved_kind)

        self._run_write_op(_apply)

    @staticmethod
    def _filter_clause(
        match_expr: str,
        *,
        section: str | None,
        source_kinds: Sequence[str] | None,
        authors: Sequence[str] | None,
        occurred_at_from_ms: int | None,
        occurred_at_to_ms: int | None,
        updated_at_from_ms: int | None,
        updated_at_to_ms: int | None,
    ) -> tuple[str, list[Any]]:
        where_parts = ["chunks MATCH ?"]
        params: list[Any] = [match_expr]
        if section is not None:
            where_parts.append("section = ?")
            params.append(section)
        for column, values in (("source_kind", source_kinds), ("author", authors)):
            if values:
                placeholders = ", ".join("?" for _value in values)
                where_parts.append(f"{column} IN ({placeholders})")
                params.extend(values)
        for column, operator, value in (
            ("occurred_at_epoch_ms", ">=", occurred_at_from_ms),
            ("occurred_at_epoch_ms", "<=", occurred_at_to_ms),
            ("updated_at_epoch_ms", ">=", updated_at_from_ms),
            ("updated_at_epoch_ms", "<=", updated_at_to_ms),
        ):
            if value is not None:
                where_parts.append(f"CAST({column} AS INTEGER) {operator} ?")
                params.append(value)
        sql = (
            f"SELECT {_SELECT_COLUMNS} FROM chunks "
            f"WHERE {' AND '.join(where_parts)} "
            f"ORDER BY {_BM25_EXPR}, id LIMIT ?"
        )
        return sql, params

    @staticmethod
    def _row_to_hit(row: tuple[Any, ...]) -> dict[str, Any]:
        (
            chunk_id,
            path,
            row_section,
            source_kind,
            author,
            occurred_at_epoch_ms,
            updated_at_epoch_ms,
            title,
            header,
            text,
            score,
        ) = row
        metadata: dict[str, Any] = {
            "path": str(path),
            "section": str(row_section),
            "source_kind": source_kind,
            "author": author,
            "occurred_at_epoch_ms": occurred_at_epoch_ms,
            "updated_at_epoch_ms": updated_at_epoch_ms,
            "title": str(title) if title else None,
            "header": str(header) if header else None,
        }
        return {
            "id": str(chunk_id),
            "path": str(path),
            "section": str(row_section),
            "text": str(text),
            "bm25": float(score),
            "metadata": {
                key: value for key, value in metadata.items() if value is not None
            },
        }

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
        strict_query, relaxed_query, folded_tokens = build_fts5_queries(query)
        if strict_query is None or limit <= 0:
            return []
        strict_sql, strict_params = self._filter_clause(
            strict_query,
            section=section,
            source_kinds=source_kinds,
            authors=authors,
            occurred_at_from_ms=occurred_at_from_ms,
            occurred_at_to_ms=occurred_at_to_ms,
            updated_at_from_ms=updated_at_from_ms,
            updated_at_to_ms=updated_at_to_ms,
        )
        strict_params.append(limit)
        with self._read() as connection:
            rows = connection.execute(strict_sql, strict_params).fetchall()
            if relaxed_query is not None and len(rows) < limit:
                min_match = 1 if len(folded_tokens) <= 2 else 2
                seen_ids = {str(row[0]) for row in rows}
                relaxed_sql, relaxed_params = self._filter_clause(
                    relaxed_query,
                    section=section,
                    source_kinds=source_kinds,
                    authors=authors,
                    occurred_at_from_ms=occurred_at_from_ms,
                    occurred_at_to_ms=occurred_at_to_ms,
                    updated_at_from_ms=updated_at_from_ms,
                    updated_at_to_ms=updated_at_to_ms,
                )
                relaxed_params.append(max(limit * 5, 200))
                for candidate in connection.execute(
                    relaxed_sql, relaxed_params
                ).fetchall():
                    if str(candidate[0]) in seen_ids:
                        continue
                    if not _matches_min_coverage(
                        candidate[7],
                        candidate[8],
                        candidate[9],
                        folded_tokens,
                        min_match,
                    ):
                        continue
                    rows.append(candidate)
                    seen_ids.add(str(candidate[0]))
                    if len(rows) >= limit:
                        break
        return [self._row_to_hit(row) for row in rows]

    @staticmethod
    @contextmanager
    def _explicit_transaction(connection: sqlite3.Connection) -> Iterator[None]:
        """Run DDL and inserts in one IMMEDIATE transaction, rolled back on error."""
        connection.isolation_level = None
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")

    def rebuild(self, collection: Any) -> None:
        """Rebuild every table from Chroma atomically; a failure keeps the old tables.

        A file that SQLite can no longer read is deleted and built again, once.
        """
        try:
            self._rebuild_tables(collection)
            return
        except sqlite3.DatabaseError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) & _PRIMARY_RESULT_CODE_MASK
            if code not in _DAMAGED_FILE_CODES:
                raise
            self._delete_damaged_file(exc)
        self._rebuild_tables(collection)

    def _delete_damaged_file(self, damage: sqlite3.DatabaseError) -> None:
        _LOG.warning("lexical_index_damaged path=%s reason=%s", self.path, damage)
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            # Another program holds it: its two companion files stay as they are.
            _LOG.error("lexical_index_not_deleted path=%s reason=%s", self.path, exc)
            raise damage from exc
        for suffix in _SIDECAR_SUFFIXES:
            self.path.with_name(self.path.name + suffix).unlink(missing_ok=True)

    def _rebuild_tables(self, collection: Any) -> None:
        with (
            closing(self._connect_write()) as connection,
            self._explicit_transaction(connection),
        ):
            connection.execute("DROP TABLE IF EXISTS chunks")
            connection.execute("DROP TABLE IF EXISTS chunk_paths")
            connection.execute("DROP TABLE IF EXISTS meta")
            self._create_schema(connection)
            self._write_meta(connection)
            next_rowid = 1
            for page in iter_collection_pages(
                collection,
                include=["documents", "metadatas"],
            ):
                ids = page.get("ids") or []
                documents = page.get("documents") or []
                metadatas = page.get("metadatas") or []
                chunk_rows = []
                path_rows = []
                for chunk_id, document, metadata in zip(
                    ids, documents, metadatas, strict=True
                ):
                    if not isinstance(document, str) or not isinstance(metadata, dict):
                        raise ValueError("Chroma returned an invalid lexical source row")
                    rowid = next_rowid
                    next_rowid += 1
                    path = str(metadata.get("path", ""))
                    raw_source_kind = metadata.get("source_kind")
                    chunk_rows.append(
                        (
                            rowid,
                            chunk_id,
                            path,
                            metadata.get("section", ""),
                            raw_source_kind,
                            metadata.get("author"),
                            metadata.get("occurred_at_epoch_ms"),
                            metadata.get("updated_at_epoch_ms"),
                            str(metadata.get("title") or ""),
                            str(metadata.get("header") or ""),
                            document,
                        )
                    )
                    path_rows.append(
                        (
                            rowid,
                            path,
                            str(raw_source_kind or VAULT_SOURCE_KIND),
                        )
                    )
                if chunk_rows:
                    connection.executemany(
                        "INSERT INTO chunks("
                        "rowid, id, path, section, source_kind, author, "
                        "occurred_at_epoch_ms, updated_at_epoch_ms, "
                        "title, header, text"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        chunk_rows,
                    )
                    connection.executemany(
                        "INSERT INTO chunk_paths("
                        "chunk_rowid, path, source_kind"
                        ") VALUES (?, ?, ?)",
                        path_rows,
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
    rebuild: bool = False,
) -> LexicalIndex:
    """Return a synchronized index, rebuilding from Chroma when necessary.

    ``rebuild`` asks for it even when the ids match: the labels of the passages
    may be out of date.
    """
    index = LexicalIndex(path)
    resolved_source_ids = chroma_ids(collection) if source_ids is None else source_ids
    ready = not rebuild and index.is_compatible()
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
