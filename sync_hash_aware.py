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
"""Failure-safe, hash-aware synchronization primitives."""

from __future__ import annotations

import contextlib
import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from chromadb.errors import ChromaError

import chunker as chunker_module
import chunker_pdf as chunker_pdf_module
from chroma_client import iter_collection_pages
from chunker import chunk_markdown_file
from chunker_pdf import chunk_pdf_file
from chunker_utils import ChunkResult, is_excluded_path, sha256_bytes
from config import (
    CHUNKING_CONTRACT_VERSION,
    FRESHNESS_CONTRACT_ID,
    FRESHNESS_CONTRACT_VERSION,
    INGESTION_DOCUMENT_SECTION,
    INGESTION_DOCUMENT_SOURCE_KIND,
    INGESTION_DOCUMENT_SUFFIX,
    METADATA_SCHEMA_VERSION,
    ROOT_SECTION,
    SECTION_ROOTS,
    VAULT_SOURCE_KIND,
)
from index_contract import INGESTION_DOMAIN, classify_index_domain
from index_record import (
    INDEXED_OUTCOME,
    ROOT_LOGICAL_PATH,
    UNREADABLE_OUTCOME,
    SeenSources,
    is_under,
)
from ingestion.constants import DOCUMENTS_DIRECTORY_NAME
from ingestion.storage import IngestionStorage, IngestionStorageError
from lexical_index import LexicalIndex
from section_roots import SectionLocation, locate_section
from source_walk import walk_source_files
from sync_contract import SYNC_ERROR_SAMPLE_LIMIT, SyncError, SyncErrorLog
from write_lock import chroma_write_lock

# Receives (files processed so far, files to process) for one ownership
# domain: a section, or the current ingestion generation. The counter
# restarts for each domain; the caller labels the phase.
ProgressCallback = Callable[[int, int], None]

_LOG = logging.getLogger("cortex.sync")
_UPSERT_BATCH_SIZE = 100
_DELETE_BATCH_SIZE = 500
_GET_BATCH_SIZE = 500
_PAGE_SIZE = 5_000
# What reading stored vectors can raise, from Chroma or from a malformed page.
_VECTOR_READ_ERRORS = (ChromaError, OSError, RuntimeError, ValueError, KeyError, TypeError)

Chunker = Callable[[Path], ChunkResult]
_DEFAULT_CHUNKERS: dict[str, Chunker] = {
    ".md": chunk_markdown_file,
    ".pdf": chunk_pdf_file,
}
CHUNKERS: dict[str, Chunker] = dict(_DEFAULT_CHUNKERS)


@dataclass(frozen=True)
class CollectionSyncSnapshot:
    """Single-pass Chroma snapshot reused across sections and lexical reconciliation."""

    all_ids: set[str]
    rows: list[tuple[str, dict[str, Any] | None]]


def _file_content_hash(metadata: dict[str, Any]) -> Any:
    return metadata.get("file_content_hash", metadata.get("content_hash"))


class SyncCheckpoint:
    """Durable, idempotent completion checkpoint keyed by POSIX source path."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.completed = (
            set(json.loads(path.read_text(encoding="utf-8"))["completed"])
            if path.exists()
            else set()
        )

    def mark_completed(self, value: str) -> None:
        self.completed.add(value)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"completed": sorted(self.completed)}) + "\n",
            encoding="utf-8",
        )


def empty_sync_stats() -> dict[str, int]:
    """Return a fresh public synchronization counter set."""
    return {
        "published_files": 0,
        "added_chunks": 0,
        "deleted_chunks": 0,
        "removed_files": 0,
        "skipped_files": 0,
        "empty_files": 0,
        "errors": 0,
    }


def merge_sync_stats(target: dict[str, int], source: dict[str, int]) -> None:
    """Add one section's counters to an aggregate counter set."""
    for key in target:
        target[key] += source[key]


def _record_sync_error(
    errors: list[SyncError] | None,
    *,
    code: str,
    phase: str,
    path: str | None,
) -> None:
    """Append one ordered error sample without affecting exact counters.

    The code is always remembered when the log tracks it, even past the sample
    limit, so index health never depends on the bounded sample.
    """
    if isinstance(errors, SyncErrorLog):
        errors.note_code(code)
    if errors is not None and len(errors) < SYNC_ERROR_SAMPLE_LIMIT:
        errors.append(SyncError(code=code, phase=phase, path=path))


def _delete_ids(collection: Any, ids: set[str] | list[str]) -> int:
    ordered = sorted(ids)
    for start in range(0, len(ordered), _DELETE_BATCH_SIZE):
        collection.delete(ids=ordered[start : start + _DELETE_BATCH_SIZE])
    return len(ordered)


def _fetch_ids_and_metadata(
    collection: Any, ids: set[str]
) -> tuple[set[str], list[dict[str, Any]]]:
    found_ids: set[str] = set()
    found_metadata: list[dict[str, Any]] = []
    ordered = sorted(ids)
    for start in range(0, len(ordered), _GET_BATCH_SIZE):
        page = collection.get(
            ids=ordered[start : start + _GET_BATCH_SIZE],
            include=["metadatas"],
        )
        page_ids = page.get("ids", [])
        page_metadata = page.get("metadatas", []) or []
        found_ids.update(page_ids)
        found_metadata.extend(meta for meta in page_metadata if meta)
    return found_ids, found_metadata


def _validate_chunks(chunks: list[dict[str, Any]]) -> tuple[str, str, set[str]]:
    if not chunks:
        raise ValueError("cannot publish an empty chunk set")
    metadata = [chunk["metadata"] for chunk in chunks]
    paths = {item.get("path") for item in metadata}
    hashes = {_file_content_hash(item) for item in metadata}
    freshness_contracts = {item.get("contract_id") for item in metadata}
    freshness_versions = {
        item.get("content_hash_contract_version") for item in metadata
    }
    chunking_versions = {item.get("chunking_contract_version") for item in metadata}
    expected_counts = {item.get("expected_chunk_count") for item in metadata}
    metadata_versions = {item.get("schema_version") for item in metadata}
    expected_ids = {chunk["id"] for chunk in chunks}
    if len(expected_ids) != len(chunks):
        raise ValueError("new chunks contain duplicate IDs")
    if len(paths) != 1 or not isinstance(next(iter(paths)), str):
        raise ValueError("new chunks do not describe one source path")
    if len(hashes) != 1 or not isinstance(next(iter(hashes)), str):
        raise ValueError("new chunks do not describe one content hash")
    if freshness_contracts != {FRESHNESS_CONTRACT_ID}:
        raise ValueError("new chunks use an unexpected freshness contract")
    if freshness_versions != {FRESHNESS_CONTRACT_VERSION}:
        raise ValueError("new chunks use an unexpected freshness contract version")
    if chunking_versions != {CHUNKING_CONTRACT_VERSION}:
        raise ValueError("new chunks use an unexpected chunking contract version")
    if metadata_versions not in ({METADATA_SCHEMA_VERSION}, {None}):
        raise ValueError("new chunks use an unexpected metadata schema version")
    if expected_counts != {len(chunks)}:
        raise ValueError("new chunks contain an incoherent expected chunk count")
    return next(iter(paths)), next(iter(hashes)), expected_ids


def _stored_vectors(
    collection: Any, ids: list[str], path: str
) -> dict[str, Any]:
    """Map each text already stored under ``ids`` to its vector.

    Reuse only saves embedding time: whatever goes wrong here, the file is
    embedded in full instead of staying unpublished.
    """
    vectors: dict[str, Any] = {}
    try:
        for start in range(0, len(ids), _GET_BATCH_SIZE):
            page = collection.get(
                ids=ids[start : start + _GET_BATCH_SIZE],
                include=["documents", "embeddings"],
            )
            # Chroma returns a numpy array, which has no truth value.
            embeddings = page.get("embeddings")
            if embeddings is None:
                raise ValueError("the collection returned no embeddings")
            vectors.update(zip(page["documents"], embeddings, strict=True))
    except _VECTOR_READ_ERRORS:
        # Reuse must never block a publication.
        _LOG.warning(
            "vector_reuse_unavailable path=%s; embedding every chunk",
            path,
            exc_info=True,
        )
        return {}
    return vectors


def sync_file(
    collection: Any,
    chunks: list[dict[str, Any]],
    existing_ids_for_path: list[str],
) -> tuple[int, int]:
    """Publish, verify, then remove every ID outside the expected file version.

    Versioned IDs ensure that a failed batch cannot overwrite the previous
    complete version. A later retry upserts the complete expected set and then
    removes both superseded versions and any partial version left by a crash.
    """
    path, file_content_hash, expected_ids = _validate_chunks(chunks)
    vectors = _stored_vectors(collection, existing_ids_for_path, path)
    # Chroma takes vectors for all the rows of a call or for none of them.
    known = [chunk for chunk in chunks if chunk["text"] in vectors]
    unknown = [chunk for chunk in chunks if chunk["text"] not in vectors]
    for group, reuse in ((known, True), (unknown, False)):
        for start in range(0, len(group), _UPSERT_BATCH_SIZE):
            batch = group[start : start + _UPSERT_BATCH_SIZE]
            stored = (
                {"embeddings": [vectors[chunk["text"]] for chunk in batch]} if reuse else {}
            )
            collection.upsert(
                ids=[chunk["id"] for chunk in batch],
                documents=[chunk["text"] for chunk in batch],
                metadatas=[chunk["metadata"] for chunk in batch],
                **stored,
            )

    found_ids, found_metadata = _fetch_ids_and_metadata(collection, expected_ids)
    coherent_metadata = (
        len(found_metadata) == len(chunks)
        and all(meta.get("path") == path for meta in found_metadata)
        and all(_file_content_hash(meta) == file_content_hash for meta in found_metadata)
        and all(
            meta.get("chunking_contract_version") == CHUNKING_CONTRACT_VERSION
            for meta in found_metadata
        )
        and all(meta.get("expected_chunk_count") == len(chunks) for meta in found_metadata)
        and all(
            chunks[0]["metadata"].get("schema_version") is None
            or meta.get("schema_version") == METADATA_SCHEMA_VERSION
            for meta in found_metadata
        )
    )
    if found_ids != expected_ids or not coherent_metadata:
        raise RuntimeError(f"published file verification failed for {path}")

    obsolete_ids = set(existing_ids_for_path) - expected_ids
    deleted = _delete_ids(collection, obsolete_ids) if obsolete_ids else 0
    return len(chunks), deleted


def _existing_filters(
    section: str, source_kind: str | None
) -> tuple[dict[str, str] | None, ...]:
    """Return the metadata filters that select every chunk a section may own.

    A chunk is labelled with the section that published it: the folder name in
    sections mode, the root section in whole-folder mode. The ids ignore that
    label, so after a change of mode the same path exists under both. Reading the
    current label alone left the other generation invisible, and a file changed
    between the two modes kept a stale generation nobody removed.

    Ingestion documents are always published under their own section, so that
    domain reads that section alone and never claims a vault label.
    """
    if source_kind is not None:
        return ({"section": section},)
    if section == ROOT_SECTION:
        return (None,)
    return ({"section": section}, {"section": ROOT_SECTION})


def _section_owns(path: str, section: str) -> bool:
    return section == ROOT_SECTION or path.startswith(f"{section}/")


def _belongs_to_sync_domain(
    metadata: Mapping[str, Any], source_kind: str | None
) -> bool:
    """Decide ownership from the chunk's origin, never from its frontmatter kind."""
    is_ingestion = (
        classify_index_domain(metadata, ingestion_section=INGESTION_DOCUMENT_SECTION)
        == INGESTION_DOMAIN
    )
    return is_ingestion if source_kind is not None else not is_ingestion


def _lexical_kinds(
    source_kind: str | None, old_metadata: list[dict[str, Any]]
) -> set[str]:
    """Return the lexical source kinds a path may own, as stored by the indexer."""
    if source_kind is not None:
        return {source_kind}
    return {str(meta.get("source_kind") or VAULT_SOURCE_KIND) for meta in old_metadata} or {
        VAULT_SOURCE_KIND
    }


def _delete_lexical_path(
    lexical_index: LexicalIndex,
    rel_path: str,
    source_kind: str | None,
    old_metadata: list[dict[str, Any]],
) -> None:
    for kind in sorted(_lexical_kinds(source_kind, old_metadata)):
        lexical_index.delete_path(rel_path, source_kind=kind)


def _existing_by_path(
    collection: Any,
    section: str,
    *,
    source_kind: str | None,
) -> dict[str, tuple[list[str], list[dict[str, Any]]]]:
    existing: dict[str, tuple[list[str], list[dict[str, Any]]]] = {}
    # Two filters may return the same chunk; a set keeps the check O(1).
    seen_ids: set[str] = set()
    for where in _existing_filters(section, source_kind):
        for page in iter_collection_pages(
            collection,
            page_size=_PAGE_SIZE,
            where=where,
            include=["metadatas"],
        ):
            ids = page.get("ids", [])
            metadata = page.get("metadatas", []) or []
            for chunk_id, meta in zip(ids, metadata, strict=True):
                if not meta or not _belongs_to_sync_domain(meta, source_kind):
                    continue
                if not isinstance(meta.get("path"), str):
                    continue
                path = meta["path"].replace("\\", "/")
                # Generated documents own a source domain, not a vault folder.
                # Their configurable target need not match the synthetic section.
                if source_kind is None and not _section_owns(path, section):
                    continue
                if chunk_id in seen_ids:
                    continue
                seen_ids.add(chunk_id)
                old_ids, old_metadata = existing.setdefault(path, ([], []))
                old_ids.append(chunk_id)
                old_metadata.append(meta)
    return existing


def load_collection_sync_snapshot(collection: Any) -> CollectionSyncSnapshot:
    """Scan all IDs and metadata in Chroma once for multi-domain reconciliation."""
    all_ids: set[str] = set()
    rows: list[tuple[str, dict[str, Any] | None]] = []
    for page in iter_collection_pages(
        collection,
        page_size=_PAGE_SIZE,
        include=["metadatas"],
    ):
        ids = page.get("ids", [])
        metadatas = page.get("metadatas") or [None] * len(ids)
        for chunk_id, meta in zip(ids, metadatas, strict=True):
            chunk_id_str = str(chunk_id)
            all_ids.add(chunk_id_str)
            rows.append((chunk_id_str, meta if isinstance(meta, dict) else None))
    return CollectionSyncSnapshot(all_ids=all_ids, rows=rows)


def partition_snapshot_for_domain(
    snapshot: CollectionSyncSnapshot,
    section: str,
    *,
    source_kind: str | None,
) -> dict[str, tuple[list[str], list[dict[str, Any]]]]:
    """Project one preloaded Chroma snapshot using the exact domain filters."""
    existing: dict[str, tuple[list[str], list[dict[str, Any]]]] = {}
    seen_ids: set[str] = set()
    allowed_sections: set[str] | None
    if source_kind is not None:
        allowed_sections = {section}
    else:
        allowed_sections = None if section == ROOT_SECTION else {section, ROOT_SECTION}
    for chunk_id, meta in snapshot.rows:
        if not meta:
            continue
        if allowed_sections is not None and meta.get("section") not in allowed_sections:
            continue
        if not _belongs_to_sync_domain(meta, source_kind):
            continue
        if not isinstance(meta.get("path"), str):
            continue
        path = meta["path"].replace("\\", "/")
        if source_kind is None and not _section_owns(path, section):
            continue
        if chunk_id in seen_ids:
            continue
        seen_ids.add(chunk_id)
        old_ids, old_metadata = existing.setdefault(path, ([], []))
        old_ids.append(chunk_id)
        old_metadata.append(meta)
    return existing


def _can_skip_before_chunking(
    path: Path,
    rel_path: str,
    section: str,
    source_kind: str | None,
    old_ids: list[str],
    old_metadata: list[dict[str, Any]],
) -> bool:
    """Verify exact hash and contract completeness before running MD/PDF chunkers."""
    suffix = path.suffix.lower()
    if CHUNKERS.get(suffix) is not _DEFAULT_CHUNKERS.get(suffix):
        return False
    if not old_ids or len(old_ids) != len(old_metadata):
        return False
    size_limit = (
        int(getattr(chunker_pdf_module, "MAX_PDF_SIZE_BYTES"))
        if suffix == ".pdf"
        else int(chunker_module.MAX_FILE_SIZE_BYTES)
    )
    try:
        if path.stat().st_size > size_limit:
            return False
        raw_bytes = path.read_bytes()
    except OSError:
        return False
    if len(raw_bytes) > size_limit:
        return False
    live_hash = sha256_bytes(raw_bytes)
    expected_count = old_metadata[0].get("expected_chunk_count")
    if (
        not isinstance(expected_count, int)
        or isinstance(expected_count, bool)
        or expected_count <= 0
        or len(old_ids) != expected_count
    ):
        return False
    expected_ids = {
        f"{rel_path}::{live_hash}::{CHUNKING_CONTRACT_VERSION}::{i}"
        for i in range(expected_count)
    }
    if set(old_ids) != expected_ids:
        return False
    return all(
        meta.get("file_content_hash") == live_hash
        and meta.get("path") == rel_path
        and meta.get("section") == section
        and meta.get("contract_id") == FRESHNESS_CONTRACT_ID
        and meta.get("content_hash_contract_version") == FRESHNESS_CONTRACT_VERSION
        and meta.get("chunking_contract_version") == CHUNKING_CONTRACT_VERSION
        and meta.get("schema_version") == METADATA_SCHEMA_VERSION
        and meta.get("expected_chunk_count") == expected_count
        and (source_kind is None or meta.get("source_kind") == source_kind)
        for meta in old_metadata
    )


def _is_complete_current_version(
    chunks: list[dict[str, Any]],
    old_ids: list[str],
    old_metadata: list[dict[str, Any]],
) -> bool:
    expected_ids = {chunk["id"] for chunk in chunks}
    if set(old_ids) != expected_ids or len(old_metadata) != len(chunks):
        return False
    content_hash = _file_content_hash(chunks[0]["metadata"])
    metadata_schema_version = chunks[0]["metadata"].get("schema_version")
    # The label must match too: a version published by the other index mode has
    # the same ids and bytes but the wrong section, and skipping it would keep
    # that label out of every section-filtered read.
    section = chunks[0]["metadata"].get("section")
    return all(
        _file_content_hash(meta) == content_hash
        and meta.get("section") == section
        and meta.get("chunking_contract_version") == CHUNKING_CONTRACT_VERSION
        and (
            metadata_schema_version is None
            or meta.get("schema_version") == metadata_schema_version
        )
        and meta.get("expected_chunk_count") == len(chunks)
        for meta in old_metadata
    )


def sync_section(
    collection: Any,
    root: Path,
    section: str,
    checkpoint: SyncCheckpoint | None = None,
    verbose: bool = False,
    lexical_index: LexicalIndex | None = None,
) -> dict[str, int]:
    """Reconcile one section under the exclusive Chroma write lock."""
    return sync_section_report(
        collection,
        root,
        section,
        checkpoint=checkpoint,
        verbose=verbose,
        lexical_index=lexical_index,
        errors=[],
    )


def sync_section_report(
    collection: Any,
    root: Path,
    section: str,
    checkpoint: SyncCheckpoint | None = None,
    verbose: bool = False,
    lexical_index: LexicalIndex | None = None,
    *,
    errors: list[SyncError],
    progress: ProgressCallback | None = None,
    preloaded_existing: dict[str, tuple[list[str], list[dict[str, Any]]]] | None = None,
    seen: SeenSources | None = None,
    protect_emptied: bool = True,
) -> dict[str, int]:
    """Reconcile one section and append structured error samples.

    ``seen`` receives what became of each file and what could not be looked at.
    ``protect_emptied`` keeps the index of a whole folder that shows no file.
    """
    with chroma_write_lock():
        return _sync_section_locked(
            collection,
            root,
            section,
            checkpoint=checkpoint,
            verbose=verbose,
            lexical_index=lexical_index,
            errors=errors,
            progress=progress,
            preloaded_existing=preloaded_existing,
            seen=seen,
            protect_emptied=protect_emptied,
        )


def sync_ingestion_documents(
    collection: Any,
    ingestion_root: Path,
    *,
    retention_generations: int,
    checkpoint: SyncCheckpoint | None = None,
    verbose: bool = False,
    lexical_index: LexicalIndex | None = None,
) -> dict[str, int]:
    """Reconcile the current published document generation into both indexes."""
    return sync_ingestion_documents_report(
        collection,
        ingestion_root,
        retention_generations=retention_generations,
        checkpoint=checkpoint,
        verbose=verbose,
        lexical_index=lexical_index,
    )[0]


def sync_ingestion_documents_report(
    collection: Any,
    ingestion_root: Path,
    *,
    retention_generations: int,
    checkpoint: SyncCheckpoint | None = None,
    verbose: bool = False,
    lexical_index: LexicalIndex | None = None,
    errors: list[SyncError] | None = None,
    progress: ProgressCallback | None = None,
    preloaded_existing: dict[str, tuple[list[str], list[dict[str, Any]]]] | None = None,
) -> tuple[dict[str, int], str | None]:
    """Reconcile ingestion documents and return counters plus selected generation."""
    error_samples = [] if errors is None else errors
    with chroma_write_lock():
        return _sync_ingestion_documents_locked_report(
            collection,
            ingestion_root,
            retention_generations=retention_generations,
            checkpoint=checkpoint,
            verbose=verbose,
            lexical_index=lexical_index,
            errors=error_samples,
            progress=progress,
            preloaded_existing=preloaded_existing,
        )


def _sync_ingestion_documents_locked_report(
    collection: Any,
    ingestion_root: Path,
    *,
    retention_generations: int,
    checkpoint: SyncCheckpoint | None = None,
    verbose: bool = False,
    lexical_index: LexicalIndex | None = None,
    errors: list[SyncError],
    progress: ProgressCallback | None = None,
    preloaded_existing: dict[str, tuple[list[str], list[dict[str, Any]]]] | None = None,
) -> tuple[dict[str, int], str | None]:
    """Resolve one immutable generation and append structured error samples."""
    stats = empty_sync_stats()
    storage = IngestionStorage(
        ingestion_root,
        INGESTION_DOCUMENT_SOURCE_KIND,
        retention_generations,
    )
    if not storage.source_root.exists():
        return stats, None
    try:
        generation_id = storage.current_generation_id()
        if generation_id is None:
            return stats, None
        manifest = storage.load_manifest(generation_id)
    except IngestionStorageError:
        stats["errors"] += 1
        _LOG.exception(
            "ingestion_generation_unavailable source_kind=%s; preserving indexed content",
            INGESTION_DOCUMENT_SOURCE_KIND,
        )
        _record_sync_error(
            errors,
            code="inconsistent_generation",
            phase="resolve_generation",
            path=str(storage.source_root),
        )
        return stats, None

    documents_root = storage.generation_path(generation_id) / DOCUMENTS_DIRECTORY_NAME
    if not os.path.isdir(documents_root):
        stats["errors"] += 1
        _LOG.error(
            "ingestion_documents_unavailable source_kind=%s generation_id=%s path=%s; "
            "preserving indexed content",
            INGESTION_DOCUMENT_SOURCE_KIND,
            generation_id,
            documents_root,
        )
        _record_sync_error(
            errors,
            code="inconsistent_generation",
            phase="resolve_generation",
            path=str(documents_root),
        )
        return stats, None

    expected_paths = {document.path for document in manifest.documents}
    files = sorted(
        path
        for path in documents_root.rglob("*")
        if path.is_file()
        and path.suffix.lower() == INGESTION_DOCUMENT_SUFFIX
        and path.relative_to(documents_root).as_posix() in expected_paths
    )
    discovered_paths = {path.relative_to(documents_root).as_posix() for path in files}
    missing_paths = expected_paths - discovered_paths
    if missing_paths:
        stats["errors"] += 1
        _LOG.error(
            "ingestion_generation_incomplete source_kind=%s generation_id=%s "
            "missing_documents=%d; preserving indexed content",
            INGESTION_DOCUMENT_SOURCE_KIND,
            generation_id,
            len(missing_paths),
        )
        _record_sync_error(
            errors,
            code="inconsistent_generation",
            phase="resolve_generation",
            path=sorted(missing_paths)[0],
        )
        return stats, None

    return (
        _sync_files_locked(
            collection,
            root=documents_root,
            section=INGESTION_DOCUMENT_SECTION,
            files=files,
            source_kind=INGESTION_DOCUMENT_SOURCE_KIND,
            checkpoint=checkpoint,
            verbose=verbose,
            lexical_index=lexical_index,
            rebase_chunks=True,
            apply_exclusions=False,
            generation_id=generation_id,
            errors=errors,
            progress=progress,
            preloaded_existing=preloaded_existing,
        ),
        generation_id,
    )


def _sync_section_locked(
    collection: Any,
    root: Path,
    section: str,
    checkpoint: SyncCheckpoint | None = None,
    verbose: bool = False,
    lexical_index: LexicalIndex | None = None,
    errors: list[SyncError] | None = None,
    progress: ProgressCallback | None = None,
    *,
    section_roots: Mapping[str, str] | None = None,
    preloaded_existing: dict[str, tuple[list[str], list[dict[str, Any]]]] | None = None,
    seen: SeenSources | None = None,
    protect_emptied: bool = True,
) -> dict[str, int]:
    """Reconcile live, excluded and removed paths for one section.

    ``root`` is kb_path. A section mounted through ``section_roots`` (the
    configured table by default) is read from its mount, and its files keep the
    logical paths they would have under ``root``.
    """
    stats = empty_sync_stats()
    location = locate_section(
        root, section, SECTION_ROOTS if section_roots is None else section_roots
    )
    section_root = location.directory
    if not os.path.isdir(section_root):
        _note_uncovered(seen, section)
        stats["errors"] += 1
        _LOG.error(
            "section_unavailable section=%s path=%s; preserving indexed content",
            section,
            section_root,
        )
        _record_sync_error(
            errors,
            code="section_unavailable",
            phase="validate",
            path=str(section_root),
        )
        return stats

    def _is_pruned(folder: Path) -> bool:
        return is_excluded_path(Path(location.logical_path(folder)) / "_probe")

    walk = walk_source_files(section_root, frozenset(CHUNKERS), prune=_is_pruned)
    if seen is not None and section_root in walk.unreadable:
        seen.uncovered_sections.add(section)
    return _sync_files_locked(
        collection,
        root=location.base,
        logical_prefix=location.prefix,
        section=section,
        files=sorted(walk.files),
        unreadable_folders=sorted(walk.unreadable),
        silent_folders=sorted(walk.silent),
        listed=walk.stats,
        location=location,
        source_kind=None,
        checkpoint=checkpoint,
        verbose=verbose,
        lexical_index=lexical_index,
        rebase_chunks=False,
        apply_exclusions=True,
        errors=errors,
        progress=progress,
        preloaded_existing=preloaded_existing,
        seen=seen,
        protect_emptied=protect_emptied,
    )


def _note_uncovered(seen: SeenSources | None, section: str) -> None:
    """Note that nothing under one section could be looked at."""
    if seen is None:
        return
    seen.uncovered_sections.add(section)
    seen.unseen_folders.append(ROOT_LOGICAL_PATH if section == ROOT_SECTION else section)


def _rebase_chunks(
    chunks: list[dict[str, Any]],
    *,
    rel_path: str,
    section: str,
) -> None:
    """Rebase chunk identity from the vault root to an ingestion documents root."""
    for chunk in chunks:
        metadata = chunk.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError("ingestion chunk metadata is invalid")
        if metadata.get("source_kind") != INGESTION_DOCUMENT_SOURCE_KIND:
            raise ValueError("ingestion document does not declare source_kind=doc")
        chunk_index = metadata.get("chunk_index")
        file_content_hash = metadata.get("file_content_hash")
        if not isinstance(chunk_index, int) or not isinstance(file_content_hash, str):
            raise ValueError("ingestion chunk identity metadata is invalid")
        metadata["path"] = rel_path
        metadata["section"] = section
        chunk["id"] = (
            f"{rel_path}::{file_content_hash}::{CHUNKING_CONTRACT_VERSION}::{chunk_index}"
        )


def _logical_folder(location: SectionLocation, folder: Path) -> str:
    """Return the logical path of a folder, ``.`` for the knowledge base itself."""
    relative = PurePosixPath(folder.relative_to(location.base).as_posix())
    if location.prefix is not None:
        relative = PurePosixPath(location.prefix) / relative
    return relative.as_posix()


def _report_unreadable_folders(
    location: SectionLocation | None,
    folders: list[Path],
    *,
    section: str,
    stats: dict[str, int],
    errors: list[SyncError] | None,
) -> list[str]:
    """Record each folder the walk could not read and return their logical paths."""
    if location is None:
        return []
    logical_paths: list[str] = []
    for folder in folders:
        logical_paths.append(_logical_folder(location, folder))
        stats["errors"] += 1
        _LOG.error(
            "folder_unreadable section=%s path=%s; preserving indexed content",
            section,
            folder,
        )
        _record_sync_error(
            errors,
            code="folder_unreadable",
            phase="enumerate",
            path=str(folder),
        )
    return logical_paths


def _report_empty_vault(
    location: SectionLocation,
    indexed_count: int,
    *,
    stats: dict[str, int],
    errors: list[SyncError] | None,
) -> None:
    stats["errors"] += 1
    _LOG.error(
        "vault_empty path=%s indexed_paths=%d; preserving indexed content",
        location.directory,
        indexed_count,
    )
    _record_sync_error(
        errors,
        code="vault_empty",
        phase="enumerate",
        path=str(location.directory),
    )


def _is_emptied_folder(
    section: str,
    eligible_paths: set[str],
    unreadable_paths: list[str],
    existing: Mapping[str, object],
) -> bool:
    """True when a whole knowledge base shows no file while some are indexed.

    A drive that is not mounted often shows as an empty folder: a folder that
    vanishes at once is not taken as a deletion.
    """
    return bool(
        section == ROOT_SECTION and not eligible_paths and not unreadable_paths and existing
    )


def _reconcile_absent_paths(
    collection: Any,
    existing: dict[str, tuple[list[str], list[dict[str, Any]]]],
    eligible_paths: set[str],
    *,
    unreadable_paths: list[str],
    source_kind: str | None,
    lexical_index: LexicalIndex | None,
    checkpoint: SyncCheckpoint | None,
    stats: dict[str, int],
    errors: list[SyncError] | None,
) -> None:
    """Remove previously indexed paths no longer present or now excluded.

    A path under an unreadable folder is not known to be gone: it is kept.
    """
    for rel_path in sorted(set(existing) - eligible_paths):
        if is_under(rel_path, unreadable_paths):
            continue
        old_ids, old_metadata = existing[rel_path]
        try:
            stats["deleted_chunks"] += _delete_ids(collection, old_ids)
        except Exception:  # noqa: BLE001 -- reconciliation errors are isolated per file.
            stats["errors"] += 1
            _LOG.exception("file_reconcile_remove_error path=%s", rel_path)
            _record_sync_error(
                errors,
                code="chroma_publication_failed",
                phase="publish_chroma",
                path=rel_path,
            )
            continue
        stats["removed_files"] += 1
        _LOG.info("file_removed path=%s removed_reason=absent_or_excluded", rel_path)
        if lexical_index is not None:
            try:
                _delete_lexical_path(lexical_index, rel_path, source_kind, old_metadata)
            except Exception:  # noqa: BLE001 -- Chroma remains authoritative.
                stats["errors"] += 1
                _LOG.exception("lexical_reconcile_remove_error path=%s", rel_path)
                _record_sync_error(
                    errors,
                    code="lexical_publication_failed",
                    phase="publish_lexical",
                    path=rel_path,
                )
                continue
        if checkpoint:
            checkpoint.mark_completed(f"removed:absent_or_excluded:{rel_path}")


def _run_lexical_batch(
    lexical_index: LexicalIndex | None,
    action: Callable[[], None],
    *,
    section: str,
    stats: dict[str, int],
    errors: list[SyncError] | None,
) -> None:
    """Run sync mutations in a lexical batch transaction when supported."""
    batch_factory = getattr(lexical_index, "batch_write", None)
    if not callable(batch_factory):
        action()
        return
    import sys

    batch_cm = batch_factory()
    batch_cm.__enter__()
    try:
        action()
    except BaseException:
        exc_type, exc_val, exc_tb = sys.exc_info()
        with contextlib.suppress(Exception):
            batch_cm.__exit__(exc_type, exc_val, exc_tb)
        raise
    try:
        batch_cm.__exit__(None, None, None)
    except Exception:  # noqa: BLE001 -- Chroma remains authoritative.
        stats["errors"] += 1
        _LOG.exception("lexical_batch_commit_error section=%s", section)
        _record_sync_error(
            errors,
            code="lexical_publication_failed",
            phase="publish_lexical",
            path=str(getattr(lexical_index, "path", "")) or None,
        )


def _publish_single_file(
    collection: Any,
    rel_path: str,
    chunks: list[dict[str, Any]],
    old_ids: list[str],
    old_metadata: list[dict[str, Any]],
    *,
    lexical_index: LexicalIndex | None,
    checkpoint: SyncCheckpoint | None,
    stats: dict[str, int],
    errors: list[SyncError] | None,
) -> None:
    if _is_complete_current_version(chunks, old_ids, old_metadata):
        stats["skipped_files"] += 1
        return
    try:
        added, deleted = sync_file(collection, chunks, old_ids)
    except Exception:  # noqa: BLE001 -- preserve old version on backend failure.
        stats["errors"] += 1
        _LOG.exception("file_publish_error path=%s", rel_path)
        _record_sync_error(
            errors,
            code="chroma_publication_failed",
            phase="publish_chroma",
            path=rel_path,
        )
        return
    stats["published_files"] += 1
    stats["added_chunks"] += added
    stats["deleted_chunks"] += deleted
    if lexical_index is not None:
        try:
            new_kinds = {
                str(chunk["metadata"].get("source_kind") or VAULT_SOURCE_KIND)
                for chunk in chunks
            }
            # A frontmatter edit can change the declared kind: rows stored under
            # the previous kind would otherwise outlive the republished file.
            for stale_kind in sorted(_lexical_kinds(None, old_metadata) - new_kinds):
                if old_metadata:
                    lexical_index.delete_path(rel_path, source_kind=stale_kind)
            lexical_index.replace_file(chunks)
        except Exception:  # noqa: BLE001 -- Chroma remains authoritative.
            stats["errors"] += 1
            _LOG.exception("lexical_publish_error path=%s", rel_path)
            _record_sync_error(
                errors,
                code="lexical_publication_failed",
                phase="publish_lexical",
                path=rel_path,
            )
            return
    if checkpoint:
        checkpoint.mark_completed(rel_path)


def _remove_non_indexable_file(
    collection: Any,
    rel_path: str,
    reason: str,
    old_ids: list[str],
    old_metadata: list[dict[str, Any]],
    *,
    source_kind: str | None,
    lexical_index: LexicalIndex | None,
    checkpoint: SyncCheckpoint | None,
    stats: dict[str, int],
    errors: list[SyncError] | None,
) -> None:
    stats["empty_files"] += 1
    _LOG.info("file_not_indexable path=%s reason=%s", rel_path, reason)
    if old_ids:
        try:
            stats["deleted_chunks"] += _delete_ids(collection, old_ids)
        except Exception:  # noqa: BLE001 -- reconciliation errors are isolated.
            stats["errors"] += 1
            _LOG.exception("file_remove_error path=%s reason=%s", rel_path, reason)
            _record_sync_error(
                errors,
                code="chroma_publication_failed",
                phase="publish_chroma",
                path=rel_path,
            )
            return
        stats["removed_files"] += 1
        _LOG.info("file_removed path=%s removed_reason=%s", rel_path, reason)
        if lexical_index is not None:
            try:
                _delete_lexical_path(lexical_index, rel_path, source_kind, old_metadata)
            except Exception:  # noqa: BLE001 -- Chroma remains authoritative.
                stats["errors"] += 1
                _LOG.exception("lexical_remove_error path=%s", rel_path)
                _record_sync_error(
                    errors,
                    code="lexical_publication_failed",
                    phase="publish_lexical",
                    path=rel_path,
                )
                return
    else:
        stats["skipped_files"] += 1
    if checkpoint:
        checkpoint.mark_completed(f"removed:{reason}:{rel_path}")


def _sync_single_file(
    collection: Any,
    path: Path,
    rel_path: str,
    *,
    section: str,
    source_kind: str | None,
    old_ids: list[str],
    old_metadata: list[dict[str, Any]],
    rebase_chunks: bool,
    lexical_index: LexicalIndex | None,
    checkpoint: SyncCheckpoint | None,
    stats: dict[str, int],
    errors: list[SyncError] | None,
    section_folder: Path | None = None,
) -> str | None:
    """Publish one file and return what became of it, None when it was not looked at."""
    if _can_skip_before_chunking(
        path, rel_path, section, source_kind, old_ids, old_metadata
    ):
        stats["skipped_files"] += 1
        return INDEXED_OUTCOME
    result = CHUNKERS[path.suffix.lower()](path)
    if result.status == "ok":
        try:
            if rebase_chunks:
                _rebase_chunks(result.chunks, rel_path=rel_path, section=section)
            else:
                for chunk in result.chunks:
                    metadata = chunk.get("metadata")
                    if isinstance(metadata, dict):
                        metadata["section"] = section
        except ValueError as exc:
            result = ChunkResult(status="extraction_error", error=str(exc))

    if result.status == "ok":
        _publish_single_file(
            collection,
            rel_path,
            result.chunks,
            old_ids,
            old_metadata,
            lexical_index=lexical_index,
            checkpoint=checkpoint,
            stats=stats,
            errors=errors,
        )
        return INDEXED_OUTCOME
    if result.status in {"empty", "too_large"}:
        _remove_non_indexable_file(
            collection,
            rel_path,
            result.status,
            old_ids,
            old_metadata,
            source_kind=source_kind,
            lexical_index=lexical_index,
            checkpoint=checkpoint,
            stats=stats,
            errors=errors,
        )
        return result.status
    stats["errors"] += 1
    _LOG.error(
        "file_chunk_error path=%s status=%s reason=%s",
        rel_path,
        result.status,
        result.error or "unknown",
    )
    _record_sync_error(
        errors,
        code="extraction_failed",
        phase="extract",
        path=rel_path,
    )
    # A folder that went away during the run gives read errors for every file left:
    # the folder is only tested after one.
    lost = (
        result.status == "read_error"
        and section_folder is not None
        and not os.path.isdir(section_folder)
    )
    return None if lost else UNREADABLE_OUTCOME


def _note_seen(
    seen: SeenSources,
    rel_path: str,
    listed: tuple[int, int] | None,
    outcome: str | None,
    section: str,
) -> None:
    """Keep what one file was in the listing and what became of it."""
    if outcome is None:
        seen.uncovered_sections.add(section)
    if outcome is None or listed is None:
        seen.unseen_paths.add(rel_path)
        return
    seen.files[rel_path] = (*listed, outcome)


def _unseen_folders(
    seen: SeenSources | None,
    location: SectionLocation | None,
    unreadable_paths: list[str],
    silent_folders: list[Path],
) -> list[str]:
    """Return the logical paths of the silent folders, noting all that was not listed.

    A silent refusal is not an error, but what is under it is not known to be gone.
    """
    silent_paths = (
        [_logical_folder(location, folder) for folder in silent_folders]
        if location is not None
        else []
    )
    if seen is not None:
        seen.unseen_folders.extend([*unreadable_paths, *silent_paths])
    return silent_paths


def _sync_files_locked(
    collection: Any,
    *,
    root: Path,
    section: str,
    files: list[Path],
    source_kind: str | None,
    checkpoint: SyncCheckpoint | None,
    verbose: bool,
    lexical_index: LexicalIndex | None,
    rebase_chunks: bool,
    apply_exclusions: bool,
    generation_id: str | None = None,
    errors: list[SyncError] | None = None,
    progress: ProgressCallback | None = None,
    logical_prefix: str | None = None,
    preloaded_existing: dict[str, tuple[list[str], list[dict[str, Any]]]] | None = None,
    unreadable_folders: list[Path] | None = None,
    location: SectionLocation | None = None,
    silent_folders: list[Path] | None = None,
    listed: Mapping[Path, tuple[int, int]] | None = None,
    seen: SeenSources | None = None,
    protect_emptied: bool = True,
) -> dict[str, int]:
    """Reconcile an explicit immutable file set for one ownership domain.

    Logical paths are relative to ``root``, under ``logical_prefix`` when set
    (a mounted section).
    """
    stats = empty_sync_stats()
    existing = (
        preloaded_existing
        if preloaded_existing is not None
        else _existing_by_path(
            collection,
            section,
            source_kind=source_kind,
        )
    )
    eligible_paths: set[str] = set()
    unreadable_paths = _report_unreadable_folders(
        location, unreadable_folders or [], section=section, stats=stats, errors=errors
    )
    silent_paths = _unseen_folders(seen, location, unreadable_paths, silent_folders or [])

    if verbose:
        _LOG.info(
            "section_scan section=%s files=%d indexed_paths=%d generation_id=%s",
            section,
            len(files),
            len(existing),
            generation_id,
        )

    def _sync_all() -> None:
        total_files = len(files)
        for index, path in enumerate(files, 1):
            if progress is not None:
                progress(index - 1, total_files)
            relative = PurePosixPath(path.relative_to(root).as_posix())
            if logical_prefix is not None:
                relative = PurePosixPath(logical_prefix) / relative
            rel_path = relative.as_posix()
            if apply_exclusions and is_excluded_path(Path(relative)):
                continue
            eligible_paths.add(rel_path)
            old_ids, old_metadata = existing.get(rel_path, ([], []))
            outcome = _sync_single_file(
                collection,
                path,
                rel_path,
                section=section,
                source_kind=source_kind,
                old_ids=old_ids,
                old_metadata=old_metadata,
                rebase_chunks=rebase_chunks,
                lexical_index=lexical_index,
                checkpoint=checkpoint,
                stats=stats,
                errors=errors,
                section_folder=None if location is None else location.directory,
            )
            if seen is not None:
                _note_seen(seen, rel_path, (listed or {}).get(path), outcome, section)

        if progress is not None:
            progress(total_files, total_files)

        if (
            protect_emptied
            and location is not None
            and _is_emptied_folder(section, eligible_paths, unreadable_paths, existing)
        ):
            _report_empty_vault(location, len(existing), stats=stats, errors=errors)
            _note_uncovered(seen, section)
            return

        _reconcile_absent_paths(
            collection,
            existing,
            eligible_paths,
            unreadable_paths=[*unreadable_paths, *silent_paths],
            source_kind=source_kind,
            lexical_index=lexical_index,
            checkpoint=checkpoint,
            stats=stats,
            errors=errors,
        )

    _run_lexical_batch(
        lexical_index,
        _sync_all,
        section=section,
        stats=stats,
        errors=errors,
    )
    return stats
