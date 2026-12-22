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
"""The record a sync leaves in the index: when it ran, what it covered, what it skipped.

The record lives in the ``meta`` table of the lexical index, so it is dropped with
the index it describes. It is written by the sync and read by ``cortex status``.
Writing it never fails a sync.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Collection, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from index_metadata import read_only_uri

_LOG = logging.getLogger("cortex.index_record")

RECORD_VERSION = 1
LAST_UPDATE_KEY = "last_update"
SECTIONS_KEY = "sections"
ATTEMPT_KEY = "attempt_started_at"
LEXICAL_FILE_NAME = "lexical.db"
# The files a sync indexes, and so the files a comparison looks at.
SOURCE_SUFFIXES = frozenset({".md", ".pdf"})
EMBEDDING_KEYS = ("embedding_model", "fastembed_version", "pooling")
WITHOUT_CONTENT_LIMIT = 5_000
# A run with one of these recommendations left the index behind its sources.
_UNFINISHED_RECOMMENDATIONS = frozenset({"retry_sync", "repair_lexical"})
_SQLITE_TIMEOUT_SECONDS = 5.0
_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError)


@dataclass(frozen=True)
class IndexRecord:
    """What the previous syncs wrote; empty when none did."""

    last_update: dict[str, Any] | None = None
    sections: dict[str, str] = field(default_factory=dict)
    attempt_started_at: str | None = None


@dataclass(frozen=True)
class UpdateRun:
    """The facts of one finished sync."""

    started_at: str
    result: str
    recommendation: str
    section: str | None
    covered_sections: Collection[str]
    chunking_version: str
    embedding: Mapping[str, str]
    configuration: str
    ingestion_generation: str | None
    without_content: Mapping[str, str]


def utc_now() -> str:
    """Return the current UTC time in ISO 8601, with microseconds."""
    return datetime.now(UTC).isoformat()


def parse_time(value: object) -> datetime | None:
    """Read a recorded time back, or None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _folder(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def configuration_fingerprint(
    *,
    kb_path: str,
    index_whole_folder: bool,
    included_sections: Iterable[str],
    section_roots: Mapping[str, str],
    excluded_dirs: Iterable[str],
    exclude_files: Iterable[str],
    max_markdown_file_size_bytes: int,
    max_pdf_size_bytes: int,
) -> str:
    """Hash the settings that decide what the index contains."""
    document = {
        "folder": _folder(kb_path),
        "mode": "whole_folder" if index_whole_folder else "sections",
        "sections": [] if index_whole_folder else sorted(included_sections),
        "section_roots": {name: _folder(root) for name, root in section_roots.items()},
        "excluded_dirs": sorted(excluded_dirs),
        "exclude_files": sorted(exclude_files),
        "max_markdown_file_size_bytes": max_markdown_file_size_bytes,
        "max_pdf_size_bytes": max_pdf_size_bytes,
    }
    return hashlib.sha256(json.dumps(document, sort_keys=True).encode("utf-8")).hexdigest()


def is_usable(result: object, recommendation: object) -> bool:
    """True when a run brought the index up to what it could read."""
    return result in {"succeeded", "partial"} and recommendation not in _UNFINISHED_RECOMMENDATIONS


def _versioned(value: str) -> dict[str, Any] | None:
    document = json.loads(value)
    if isinstance(document, dict) and document.get("record_version") == RECORD_VERSION:
        return document
    return None


def read_record(connection: sqlite3.Connection) -> IndexRecord:
    """Read the record through an open connection; unreadable parts are left out."""
    rows = dict(
        connection.execute(
            "SELECT key, value FROM meta WHERE key IN (?, ?, ?)",
            (LAST_UPDATE_KEY, SECTIONS_KEY, ATTEMPT_KEY),
        )
    )
    try:
        last_update = _versioned(rows[LAST_UPDATE_KEY]) if LAST_UPDATE_KEY in rows else None
        sections = _versioned(rows[SECTIONS_KEY]) if SECTIONS_KEY in rows else None
        attempt = json.loads(rows[ATTEMPT_KEY]) if ATTEMPT_KEY in rows else None
    except (ValueError, TypeError):
        _LOG.warning("index_record_unreadable")
        return IndexRecord()
    times = sections.get("sections") if sections else None
    return IndexRecord(
        last_update=last_update,
        sections=dict(times) if isinstance(times, dict) else {},
        attempt_started_at=attempt if isinstance(attempt, str) else None,
    )


def load_record(path: Path) -> IndexRecord:
    """Read the record of the index at ``path`` without creating anything."""
    if not path.is_file():
        return IndexRecord()
    try:
        uri = read_only_uri(path)
        with closing(sqlite3.connect(uri, uri=True, timeout=_SQLITE_TIMEOUT_SECONDS)) as link:
            return read_record(link)
    except _ERRORS:
        return IndexRecord()


def _store(path: Path, values: Mapping[str, object]) -> None:
    # mode=rw: a record never creates an index, it only describes an existing one.
    uri = read_only_uri(path, mode="rw")
    with closing(sqlite3.connect(uri, uri=True, timeout=_SQLITE_TIMEOUT_SECONDS)) as link, link:
        link.executemany(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            [(key, json.dumps(value)) for key, value in values.items()],
        )


def _documents(record: IndexRecord) -> dict[str, object]:
    values: dict[str, object] = {}
    if record.last_update is not None:
        values[LAST_UPDATE_KEY] = record.last_update
    if record.sections:
        values[SECTIONS_KEY] = {"record_version": RECORD_VERSION, "sections": record.sections}
    return values


def write_attempt(path: Path, previous: IndexRecord, started_at: str) -> None:
    """Note that a sync has started; ``previous`` is restored if the index was rebuilt."""
    try:
        _store(path, {**_documents(previous), ATTEMPT_KEY: started_at})
    except _ERRORS as exc:
        _LOG.warning("index_record_write_failed stage=attempt reason=%s", exc)


def _without_content(previous: IndexRecord, run: UpdateRun) -> tuple[dict[str, str], bool]:
    """Merge the files without content: a section run replaces only its own."""
    merged: dict[str, str] = {}
    truncated = False
    last = previous.last_update
    if run.section is not None and last is not None:
        stored = last.get("without_content")
        prefix = f"{run.section}/"
        if isinstance(stored, dict):
            merged = {path: why for path, why in stored.items() if not path.startswith(prefix)}
        truncated = bool(last.get("without_content_truncated"))
    merged.update(run.without_content)
    if len(merged) > WITHOUT_CONTENT_LIMIT:
        merged = dict(sorted(merged.items())[:WITHOUT_CONTENT_LIMIT])
        truncated = True
    return merged, truncated


def _updated(previous: IndexRecord, run: UpdateRun) -> IndexRecord:
    """Return the record that follows ``previous`` after ``run``."""
    last = previous.last_update or {}
    usable = is_usable(run.result, run.recommendation)
    complete = usable and run.section is None
    sections = dict(previous.sections)
    if usable:
        sections.update({name: run.started_at for name in run.covered_sections})
    without_content, truncated = _without_content(previous, run)
    # Only a complete run brings the whole index under new settings or chunking.
    kept = {} if complete else last
    return IndexRecord(
        last_update={
            "record_version": RECORD_VERSION,
            "started_at": run.started_at,
            "completed_at": utc_now(),
            "result": run.result,
            "recommendation": run.recommendation,
            "section": run.section,
            "chunking_version": kept.get("chunking_version", run.chunking_version),
            "embedding": dict(run.embedding) or last.get("embedding", {}),
            "configuration": kept.get("configuration", run.configuration),
            "ingestion_generation": run.ingestion_generation or last.get("ingestion_generation"),
            "without_content": without_content,
            "without_content_truncated": truncated,
        },
        sections=sections,
    )


def write_update(path: Path, previous: IndexRecord, run: UpdateRun) -> None:
    """Record a finished sync. A failure is logged and changes nothing for the caller."""
    try:
        _store(path, _documents(_updated(previous, run)))
    except _ERRORS as exc:
        _LOG.warning("index_record_write_failed stage=update reason=%s", exc)


__all__ = [
    "EMBEDDING_KEYS",
    "IndexRecord",
    "LEXICAL_FILE_NAME",
    "RECORD_VERSION",
    "SOURCE_SUFFIXES",
    "UpdateRun",
    "WITHOUT_CONTENT_LIMIT",
    "configuration_fingerprint",
    "is_usable",
    "load_record",
    "parse_time",
    "read_record",
    "utc_now",
    "write_attempt",
    "write_update",
]
