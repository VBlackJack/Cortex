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
"""Read-only source freshness reporting for the Cortex index."""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Any

from chroma_client import iter_collection_pages
from chunker import markdown_body_is_empty
from chunker_utils import discover_out_of_policy_dirs, is_excluded_path, sha256_bytes
from config import (
    EXCLUDE_FILES,
    EXCLUDED_DIRS,
    FRESHNESS_CONTRACT_ID,
    FRESHNESS_CONTRACT_VERSION,
    INCLUDED_SECTIONS,
    INDEX_WHOLE_FOLDER,
    INGESTION_DOCUMENT_SECTION,
    INGESTION_DOCUMENT_SOURCE_KIND,
    INGESTION_DOCUMENT_SUFFIX,
    KB_PATH,
    MAX_MARKDOWN_FILE_SIZE_BYTES,
    MAX_PDF_SIZE_BYTES,
    ROOT_SECTION,
    SECTION_ROOTS,
    VAULT_SOURCE_KIND,
    CortexConfigError,
    require_kb_path,
)
from index_contract import (
    INGESTION_DOMAIN,
    VAULT_DOMAIN,
    IndexDomain,
    classify_index_domain,
)
from ingestion.config import load_ingestion_settings
from ingestion.constants import DOCUMENTS_DIRECTORY_NAME
from ingestion.storage import IngestionStorage, IngestionStorageError
from section_roots import SectionLocation, locate_section, resolve_logical_path
from source_walk import SourceWalk, walk_source_files

_LOG = logging.getLogger("cortex.freshness")
_HASH_LENGTH = 64
_SOURCE_SUFFIXES = frozenset({".md", ".pdf"})
_UNREADABLE_FOLDER_REASON = "folder is not readable"


@dataclass(frozen=True)
class FreshnessScope:
    """Explicit source-selection policy for one freshness report.

    Passing this instead of relying on module globals lets a caller (for
    example cortex doctor) run the report against a specific configuration
    without mutating this module's or chunker_utils' globals.
    """

    kb_path: str | None
    included_sections: frozenset[str]
    excluded_dirs: frozenset[str]
    exclude_files: frozenset[str]
    index_whole_folder: bool = False
    section_roots: Mapping[str, str] = field(default_factory=dict)


def _default_scope() -> FreshnessScope:
    """Build the scope from this module's config-derived globals."""
    return FreshnessScope(
        kb_path=KB_PATH,
        included_sections=INCLUDED_SECTIONS,
        excluded_dirs=EXCLUDED_DIRS,
        exclude_files=EXCLUDE_FILES,
        index_whole_folder=INDEX_WHOLE_FOLDER,
        section_roots=SECTION_ROOTS,
    )


@dataclass(frozen=True)
class FileSnapshot:
    """One exact, strict binary read of an eligible Markdown source."""

    path: str
    content_hash: str


def read_source_snapshot(
    path: Path, kb_root: Path, *, logical_prefix: str | None = None
) -> FileSnapshot:
    """Read, contain and hash one source, strictly decoding Markdown.

    ``kb_root`` is the root the source must stay inside: kb_path, or the mount
    of a mounted section, whose name is then given as ``logical_prefix``.
    """
    return _read_snapshot_within(
        path, kb_root.resolve(strict=True), logical_prefix=logical_prefix
    )


def _read_snapshot_within(
    path: Path, root: Path, *, logical_prefix: str | None = None
) -> FileSnapshot:
    """Snapshot one source against an already resolved containment root.

    A report resolves each root once instead of once per source file.
    """
    resolved = path.resolve(strict=True)
    try:
        rel_path = resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("source path escapes KB_PATH") from exc
    raw = resolved.read_bytes()
    if resolved.suffix.lower() == ".md":
        raw.decode("utf-8", errors="strict")
    logical = rel_path.as_posix()
    if logical_prefix is not None:
        logical = f"{logical_prefix}/{logical}"
    return FileSnapshot(path=logical, content_hash=sha256_bytes(raw))


def read_markdown_snapshot(path: Path, kb_root: Path) -> FileSnapshot:
    """Backward-compatible strict Markdown snapshot helper."""
    return read_source_snapshot(path, kb_root)


def cortex_freshness_report(
    collection: Any,
    section: str | None = None,
    include_entries: bool = True,
    emit_log: bool = True,
    *,
    scope: FreshnessScope | None = None,
) -> dict[str, Any]:
    """Compare live sources with index metadata without writing either system.

    The selection policy comes from ``scope`` when given, otherwise from this
    module's config-derived globals (see _default_scope). Callers that need a
    specific configuration pass ``scope`` rather than mutating globals."""
    active = scope if scope is not None else _default_scope()
    started = perf_counter()
    root = Path(require_kb_path(active.kb_path))
    indexed, invalid_paths = _indexed_metadata(
        collection,
        section,
        source_kind=VAULT_SOURCE_KIND,
    )
    entries: list[dict[str, str]] = []
    seen_paths: set[str] = set()

    for path, reason in invalid_paths.items():
        entries.append({"path": path, "status": "error", "reason": reason})

    if not os.path.isdir(root):
        return _report(
            entries,
            started,
            active,
            scope_error="KB_PATH is not a directory",
            include_entries=include_entries,
            emit_log=emit_log,
        )

    walked: dict[Path, SourceWalk] = {}
    for excluded, location in _discover_excluded(root, section, active, walked):
        rel_path = location.logical_path(excluded)
        seen_paths.add(rel_path)
        entries.append({"path": rel_path, "status": "excluded"})

    resolved_bases: dict[Path, Path] = {}
    sources = _discover_sources(root, section, active, walked)
    for source, location in sources:
        rel_path = location.logical_path(source)
        seen_paths.add(rel_path)
        try:
            if location.base not in resolved_bases:
                resolved_bases[location.base] = location.base.resolve(strict=True)
            snapshot = _read_snapshot_within(
                source, resolved_bases[location.base], logical_prefix=location.prefix
            )
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            entries.append({"path": rel_path, "status": "error", "reason": str(exc)})
            continue
        entries.append(_classify_present(snapshot, indexed.pop(rel_path, []), source))

    unreadable = _unreadable_paths(root, section, active, walked)
    for rel_path, metadata in sorted(indexed.items()):
        if rel_path in seen_paths:
            continue
        entry = {"path": rel_path, "status": "missing", "chunks": str(len(metadata))}
        if is_excluded_path(
            Path(rel_path),
            excluded_dirs=active.excluded_dirs,
            exclude_files=active.exclude_files,
        ):
            entry["status"] = "excluded"
        elif any(Path(rel_path).is_relative_to(folder) for folder in unreadable):
            entry["status"] = "error"
            entry["reason"] = _UNREADABLE_FOLDER_REASON
        entries.append(entry)

    out_of_policy = []
    if not active.index_whole_folder:
        out_of_policy = discover_out_of_policy_dirs(
            root,
            included_sections=active.included_sections,
            excluded_dirs=active.excluded_dirs,
            exclude_files=active.exclude_files,
        )
    report = _report(
        entries,
        started,
        active,
        out_of_policy_dirs=out_of_policy,
        include_entries=include_entries,
        emit_log=emit_log,
    )
    gone = _vanished_folders(root, section, active, entries)
    if gone:
        report["folders_gone"] = gone
    if active.index_whole_folder and not sources and report["summary"].get("missing"):
        report["folder_empty"] = True
    return report


def _vanished_folders(
    root: Path,
    section: str | None,
    scope: FreshnessScope,
    entries: list[dict[str, str]],
) -> list[str]:
    """Name the scanned sections whose absent folder explains "missing" documents.

    A section without a folder that owns none is not named: the section of the
    collected pages normally has no folder.
    """
    missing = [entry["path"] for entry in entries if entry["status"] == "missing"]
    return [
        location.section
        for location in _source_scan_bases(root, section, scope)
        if location.section != ROOT_SECTION
        and not os.path.isdir(location.directory)
        and any(path.startswith(f"{location.section}/") for path in missing)
    ]


def _locations(
    root: Path, names: list[str], scope: FreshnessScope
) -> list[SectionLocation]:
    return [locate_section(root, name, scope.section_roots) for name in names]


def _source_scan_bases(
    root: Path, section: str | None, scope: FreshnessScope
) -> list[SectionLocation]:
    """Bases to scan for indexable sources. Explicit section: that one
    folder, whatever its policy status (a diagnostic look is fine -
    freshness never writes). Whole vault (no section): included_sections
    only - an out-of-policy dir must not be silently scanned as if it were
    a normal section (it would get real fresh/unindexed statuses instead
    of being surfaced distinctly via out_of_policy_dirs). A mounted section
    is scanned at its mount."""
    if scope.index_whole_folder and section in {None, ROOT_SECTION}:
        return _locations(root, [ROOT_SECTION], scope)
    if section:
        return _locations(root, [section], scope)
    return _locations(root, sorted(scope.included_sections), scope)


def _excluded_scan_bases(
    root: Path, section: str | None, scope: FreshnessScope
) -> list[SectionLocation]:
    """Bases to scan for excluded content, to surface it rather than hide
    it. Explicit section: that one folder. Whole vault: included_sections
    (catches nested exclusions like _memory/_archive/) plus every
    top-level excluded_dirs entry (catches standalone excluded dirs like
    _archive/) - but never an out-of-policy dir, which is a distinct
    status, not folded into "excluded"."""
    if scope.index_whole_folder and section in {None, ROOT_SECTION}:
        return _locations(root, [ROOT_SECTION], scope)
    if section:
        return _locations(root, [section], scope)
    return _locations(root, sorted(scope.included_sections | scope.excluded_dirs), scope)


def _source_candidates(base: Path, walked: dict[Path, SourceWalk] | None) -> list[Path]:
    """Return every Markdown or PDF file under ``base``, walking it once.

    The excluded and source scans share ``walked`` so that a section is walked
    once per report.
    """
    if walked is not None and base in walked:
        return walked[base].files
    walk = walk_source_files(base, _SOURCE_SUFFIXES)
    if walked is not None:
        walked[base] = walk
    return walk.files


def _unreadable_paths(
    root: Path,
    section: str | None,
    scope: FreshnessScope,
    walked: dict[Path, SourceWalk],
) -> list[Path]:
    """Return the logical paths of the locations the source scan could not read."""
    paths: list[Path] = []
    for location in _source_scan_bases(root, section, scope):
        walk = walked.get(location.directory)
        if walk is not None:
            paths.extend(Path(location.logical_path(folder)) for folder in walk.unreadable)
    return paths


def _discover_sources(
    root: Path,
    section: str | None,
    scope: FreshnessScope,
    walked: dict[Path, SourceWalk] | None = None,
) -> list[tuple[Path, SectionLocation]]:
    paths: list[tuple[Path, SectionLocation]] = []
    for location in _source_scan_bases(root, section, scope):
        if not os.path.isdir(location.directory):
            continue
        paths.extend(
            (path, location)
            for path in _source_candidates(location.directory, walked)
            if not is_excluded_path(
                Path(location.logical_path(path)),
                excluded_dirs=scope.excluded_dirs,
                exclude_files=scope.exclude_files,
            )
        )
    return sorted(paths, key=lambda item: item[0])


def _discover_excluded(
    root: Path,
    section: str | None,
    scope: FreshnessScope,
    walked: dict[Path, SourceWalk] | None = None,
) -> list[tuple[Path, SectionLocation]]:
    paths: dict[Path, SectionLocation] = {}
    for location in _excluded_scan_bases(root, section, scope):
        if not os.path.isdir(location.directory):
            continue
        for path in _source_candidates(location.directory, walked):
            if is_excluded_path(
                Path(location.logical_path(path)),
                excluded_dirs=scope.excluded_dirs,
                exclude_files=scope.exclude_files,
            ):
                paths.setdefault(path, location)
    return sorted(paths.items(), key=lambda item: item[0])


def _index_domain(metadata: Mapping[str, Any]) -> IndexDomain:
    return classify_index_domain(metadata, ingestion_section=INGESTION_DOCUMENT_SECTION)


def _domain_of_source_kind(source_kind: str) -> IndexDomain:
    return INGESTION_DOMAIN if source_kind == INGESTION_DOCUMENT_SOURCE_KIND else VAULT_DOMAIN


def _indexed_metadata(
    collection: Any,
    section: str | None,
    *,
    source_kind: str,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, str]]:
    indexed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    invalid: dict[str, str] = {}
    domain = _domain_of_source_kind(source_kind)
    for result in iter_collection_pages(
        collection,
        where={"section": section} if section else None,
        include=["metadatas"],
    ):
        metadatas = result.get("metadatas") or []
        for metadata in metadatas:
            if not metadata:
                continue
            if _index_domain(metadata) != domain:
                continue
            raw_path = metadata.get("path")
            normalized = _normalize_index_path(raw_path)
            if normalized is None:
                invalid[str(raw_path)] = "untrusted indexed path"
                continue
            # Read-only use: the rows are never mutated, so no copy is made.
            indexed[normalized].append(metadata)
    return indexed, invalid


def cortex_ingestion_index_freshness_report(
    collection: Any,
    ingestion_root: Path,
    *,
    retention_generations: int,
    include_entries: bool,
) -> dict[str, Any]:
    """Compare the current published document generation with indexed doc chunks."""
    storage = IngestionStorage(
        ingestion_root,
        INGESTION_DOCUMENT_SOURCE_KIND,
        retention_generations,
    )
    base: dict[str, Any] = {
        "source_kind": INGESTION_DOCUMENT_SOURCE_KIND,
        "read_only": True,
    }
    if not os.path.exists(storage.source_root):
        return {**base, "status": "unavailable", "generation_id": None, "summary": {}}
    try:
        generation_id = storage.current_generation_id()
        manifest = storage.load_manifest(generation_id) if generation_id is not None else None
    except IngestionStorageError as exc:
        return {
            **base,
            "status": "error",
            "generation_id": None,
            "summary": {"error": 1},
            "error": str(exc),
        }
    if generation_id is None or manifest is None:
        return {**base, "status": "unavailable", "generation_id": None, "summary": {}}

    documents_root = storage.generation_path(generation_id) / DOCUMENTS_DIRECTORY_NAME
    entries: list[dict[str, str]] = []
    indexed, invalid_paths = _indexed_metadata(
        collection,
        INGESTION_DOCUMENT_SECTION,
        source_kind=INGESTION_DOCUMENT_SOURCE_KIND,
    )
    for path, reason in invalid_paths.items():
        entries.append({"path": path, "status": "error", "reason": reason})
    if not os.path.isdir(documents_root):
        entries.append(
            {
                "path": DOCUMENTS_DIRECTORY_NAME,
                "status": "error",
                "reason": "current generation documents directory is unavailable",
            }
        )
    else:
        expected_paths = {document.path for document in manifest.documents}
        discovered = {
            path.relative_to(documents_root).as_posix(): path
            for path in documents_root.rglob("*")
            if path.is_file() and path.suffix.lower() == INGESTION_DOCUMENT_SUFFIX
        }
        for rel_path in sorted(expected_paths):
            source = discovered.get(rel_path)
            if source is None:
                entries.append(
                    {
                        "path": rel_path,
                        "status": "error",
                        "reason": "manifest document is absent from current generation",
                    }
                )
                indexed.pop(rel_path, None)
                continue
            try:
                snapshot = read_source_snapshot(source, documents_root)
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                entries.append({"path": rel_path, "status": "error", "reason": str(exc)})
                indexed.pop(rel_path, None)
                continue
            entries.append(_classify_present(snapshot, indexed.pop(rel_path, []), source))

    for rel_path, metadata in sorted(indexed.items()):
        entries.append({"path": rel_path, "status": "missing", "chunks": str(len(metadata))})
    entries.sort(key=lambda item: item["path"])
    summary: dict[str, int] = defaultdict(int)
    for entry in entries:
        summary[entry["status"]] += 1
    status = _index_summary_status(summary)
    report: dict[str, Any] = {
        **base,
        "status": status,
        "generation_id": generation_id,
        "summary": dict(sorted(summary.items())),
    }
    if include_entries:
        report["entries"] = entries
    return report


def _index_summary_status(summary: dict[str, int]) -> str:
    if summary.get("error", 0):
        return "error"
    if any(summary.get(label, 0) for label in ("stale", "missing", "unknown", "unindexed")):
        return "degraded"
    return "ok"


def augment_ingestion_index_report(
    report: dict[str, Any],
    ingestion_index: dict[str, Any],
) -> dict[str, Any]:
    """Attach dedicated ingestion index freshness and fold it into stage status."""
    if ingestion_index.get("status") == "unavailable":
        return report
    enriched = {**report, "ingestion_index": ingestion_index}
    combined = enriched.get("two_stage_freshness")
    document_status = ingestion_index.get("status")
    if not isinstance(combined, dict):
        return enriched
    severity = {"ok": 0, "degraded": 1, "error": 2}
    if document_status not in severity:
        return enriched
    index_stage = combined.get("index_stage")
    source_stage = combined.get("source_stage")
    if not isinstance(index_stage, dict) or not isinstance(source_stage, dict):
        return enriched
    current_index_status = index_stage.get("status", "error")
    index_status = max(
        (current_index_status, document_status),
        key=lambda value: severity.get(value, severity["error"]),
    )
    index_stage["status"] = index_status
    index_stage["ingestion_sources"] = [
        {
            "source_kind": ingestion_index.get("source_kind"),
            "generation_id": ingestion_index.get("generation_id"),
            "status": document_status,
            "summary": ingestion_index.get("summary", {}),
        }
    ]
    source_status = source_stage.get("status", "error")
    combined["status"] = max(
        (source_status, index_status),
        key=lambda value: severity.get(value, severity["error"]),
    )
    return enriched


def _normalize_index_path(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    candidate = Path(value.replace("\\", "/"))
    if candidate.is_absolute() or ".." in candidate.parts:
        return None
    return candidate.as_posix()


def classify_hash(live_content_hash: str, metadata: list[dict[str, Any]]) -> str:
    """Compare a freshly computed content hash against stored chunk metadata.

    Coherent means every metadata row agrees on one valid contract hash under
    the current contract id/version. Returns "fresh", "stale", or "unknown"
    (incoherent or legacy metadata - fail-safe, never silently "fresh").
    """
    hashes = {
        item.get("file_content_hash", item.get("content_hash")) for item in metadata
    }
    contracts = {item.get("contract_id") for item in metadata}
    versions = {item.get("content_hash_contract_version") for item in metadata}
    valid_hashes = {
        value
        for value in hashes
        if isinstance(value, str) and len(value) == _HASH_LENGTH
    }
    coherent = (
        len(hashes) == 1
        and len(valid_hashes) == 1
        and contracts == {FRESHNESS_CONTRACT_ID}
        and versions == {FRESHNESS_CONTRACT_VERSION}
    )
    if not coherent:
        return "unknown"
    stored_hash = next(iter(valid_hashes))
    return "fresh" if stored_hash == live_content_hash else "stale"


def _classify_present(
    snapshot: FileSnapshot, metadata: list[dict[str, Any]], source: Path
) -> dict[str, str]:
    if not metadata:
        return _classify_unindexed(snapshot, source)
    status = classify_hash(snapshot.content_hash, metadata)
    return {"path": snapshot.path, "status": status, "chunks": str(len(metadata))}


def _classify_unindexed(snapshot: FileSnapshot, source: Path) -> dict[str, str]:
    """Tell ``unindexed`` from ``no_chunks`` without chunking the source.

    A diagnostic never extracts a PDF: a PDF is ``no_chunks`` only when it is
    empty or above the size limit, and otherwise ``unindexed`` even if a sync
    would find no text in it. A note applies the chunker's own size and body
    emptiness rules, which need no chunking.
    """
    is_pdf = source.suffix.lower() == ".pdf"
    size_limit = MAX_PDF_SIZE_BYTES if is_pdf else MAX_MARKDOWN_FILE_SIZE_BYTES
    try:
        size = source.stat().st_size
        empty = size == 0 or (
            not is_pdf
            and size <= size_limit
            and markdown_body_is_empty(source.read_bytes().decode("utf-8", errors="strict"))
        )
    except (OSError, UnicodeDecodeError) as exc:
        return {"path": snapshot.path, "status": "error", "reason": str(exc)}
    if empty or size > size_limit:
        return {"path": snapshot.path, "status": "no_chunks"}
    return {"path": snapshot.path, "status": "unindexed"}


def _hit_source_domain(metadata: Mapping[str, Any]) -> str:
    """Return the root key (vault or ingestion source kind) that owns one hit."""
    if _index_domain(metadata) == INGESTION_DOMAIN:
        return INGESTION_DOCUMENT_SOURCE_KIND
    return VAULT_SOURCE_KIND


def annotate_search_hits(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach a per-hit freshness verdict to cortex_search results, in place.

    Bounded to the unique source paths present in "hits" (one rehash per
    distinct file, not per hit). Never raises - a per-source failure
    degrades that hit's verdict to "missing"/"error"/"unavailable" and the rest continue.
    Order and every existing key are preserved; only "freshness" is added.
    """
    domains = {_hit_source_domain(hit.get("metadata") or {}) for hit in hits}
    roots: dict[str, Path | None] = {}
    if VAULT_SOURCE_KIND in domains:
        try:
            roots[VAULT_SOURCE_KIND] = Path(require_kb_path(KB_PATH))
        except CortexConfigError:
            roots[VAULT_SOURCE_KIND] = None
    if INGESTION_DOCUMENT_SOURCE_KIND in domains:
        try:
            settings = load_ingestion_settings()
            storage = IngestionStorage(
                settings.data_root,
                INGESTION_DOCUMENT_SOURCE_KIND,
                settings.retention_generations,
            )
            generation_id = storage.current_generation_id()
            documents_root = (
                storage.generation_path(generation_id) / DOCUMENTS_DIRECTORY_NAME
                if generation_id is not None
                else None
            )
            roots[INGESTION_DOCUMENT_SOURCE_KIND] = (
                documents_root
                if documents_root is not None and os.path.isdir(documents_root)
                else None
            )
        except Exception as exc:  # noqa: BLE001 - this read-only boundary must never raise
            _LOG.warning(
                "search_annotation_unavailable source_kind=%s reason=%s",
                INGESTION_DOCUMENT_SOURCE_KIND,
                exc,
            )
            roots[INGESTION_DOCUMENT_SOURCE_KIND] = None

    verdict_cache: dict[tuple[str, str], str] = {}
    for hit in hits:
        metadata = hit.get("metadata") or {}
        domain = _hit_source_domain(metadata)
        root = roots[domain]
        if root is None:
            hit["freshness"] = "unavailable"
            continue
        normalized = _normalize_index_path(metadata.get("path"))
        if normalized is None:
            hit["freshness"] = "error"
            continue
        cache_key = (domain, normalized)
        if cache_key not in verdict_cache:
            source, containment = (
                resolve_logical_path(root, normalized, SECTION_ROOTS)
                if domain == VAULT_SOURCE_KIND
                else (root / normalized, root)
            )
            verdict_cache[cache_key] = _annotate_source(
                source, containment, normalized, metadata
            )
        hit["freshness"] = verdict_cache[cache_key]
    return hits


def _annotate_source(
    source: Path, root: Path, rel_path: str, metadata: dict[str, Any]
) -> str:
    try:
        snapshot = read_markdown_snapshot(source, root)
    except FileNotFoundError:
        return "missing"
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        _LOG.warning("search_annotation_error path=%s reason=%s", rel_path, exc)
        return "error"
    return classify_hash(snapshot.content_hash, [metadata])


def _report(
    entries: list[dict[str, str]],
    started: float,
    scope: FreshnessScope,
    scope_error: str | None = None,
    out_of_policy_dirs: list[str] | None = None,
    include_entries: bool = True,
    emit_log: bool = True,
) -> dict[str, Any]:
    entries.sort(key=lambda item: item["path"])
    summary: dict[str, int] = defaultdict(int)
    for entry in entries:
        summary[entry["status"]] += 1
    report: dict[str, Any] = {
        "contract_id": FRESHNESS_CONTRACT_ID,
        "read_only": True,
        "freshness_is_not_completeness": True,
        "scope": {
            "index_whole_folder": scope.index_whole_folder,
            "included_sections": sorted(scope.included_sections),
            "excluded_dirs": sorted(scope.excluded_dirs),
            "out_of_policy_dirs": sorted(out_of_policy_dirs or []),
            "pdf": "supported_by_contract_v1",
        },
        "summary": dict(sorted(summary.items())),
        "duration_ms": round((perf_counter() - started) * 1000, 3),
    }
    if include_entries:
        report["entries"] = entries
    if scope_error:
        report["error"] = scope_error
    if emit_log:
        _LOG.info(
            "freshness_report section_entries=%d summary=%s",
            len(entries),
            report["summary"],
        )
    return report
