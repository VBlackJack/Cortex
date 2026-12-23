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
"""Bounded JSON search contract for desktop clients."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from time import perf_counter
from typing import Any
from urllib.parse import urlsplit

from index_contract import (
    DEFAULT_RETRIEVAL_MODE,
    RETRIEVAL_MODES,
    SOURCE_KINDS,
    VAULT_DOMAIN,
    RetrievalMode,
    classify_index_domain,
)
from section_roots import resolve_logical_path

CONTRACT_VERSION = 1
EXCERPT_LIMIT = 1200
QUERY_LIMIT = 2000
# config.SEARCH_TOP_K_MAX, repeated here: the parser must not load the settings.
TOP_K_LIMIT = 10
DEFAULT_TOP_K = 5
DOCUMENT_EXTENSIONS = frozenset({".md", ".pdf", ".txt"})


def build_parser(prog: str = "cortex search") -> argparse.ArgumentParser:
    """Build the search command line without loading the index or the configuration.

    The desktop client builds this exact line; keeping the parser importable on
    its own lets the interoperability proof parse what the client builds.
    """
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Search the Cortex index from the console.",
    )
    parser.add_argument("query", help="Natural-language query, French or English")
    parser.add_argument(
        "--section",
        default=None,
        help="Restrict the search to one section (default: all)",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=DEFAULT_TOP_K,
        help=f"Number of results (default: {DEFAULT_TOP_K}, at most {TOP_K_LIMIT})",
    )
    parser.add_argument(
        "--json", action="store_true", help="Return the desktop search JSON contract"
    )
    parser.add_argument("--source-kind", choices=sorted(SOURCE_KINDS), help="Restrict source kind")
    parser.add_argument(
        "--retrieval-mode", choices=RETRIEVAL_MODES, default=DEFAULT_RETRIEVAL_MODE,
        help="Search strategy: hybrid (default), vector, or rerank",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="Also show the technical log lines"
    )
    return parser


def safe_document_path(
    root: Path | None,
    relative: str,
    section_roots: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve only existing documents contained in a configured source root.

    A logical path inside a mounted section resolves inside its mount, and must
    stay there; any other path must stay inside ``root``.
    """
    if root is None or not relative:
        return None
    source, containment = resolve_logical_path(root, relative, section_roots or {})
    base = containment.resolve()
    candidate = source.resolve()
    if not candidate.is_relative_to(base) or candidate.suffix.lower() not in DOCUMENT_EXTENSIONS:
        return None
    return str(candidate) if candidate.is_file() else None


def present_hit(
    hit: dict[str, Any],
    root: Path | None,
    section_roots: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Expose display fields without allowing arbitrary launch targets."""
    meta = hit.get("metadata") or {}
    path = str(meta.get("path", ""))
    url = str(meta.get("canonical_uri") or meta.get("source_url") or meta.get("url") or "")
    parsed = urlsplit(url)
    safe_url = (
        url if parsed.scheme == "https" and parsed.hostname and not parsed.username else None
    )
    return {
        "id": str(hit["id"]),
        "title": str(hit.get("display_title") or meta.get("title") or path),
        "excerpt": str(hit.get("text", ""))[:EXCERPT_LIMIT],
        "path": path,
        "section": str(meta.get("section", "")),
        "source_kind": str(meta.get("source_kind", "note")),
        "updated_at": str(meta.get("updated_at") or ""),
        "open_target": safe_url or safe_document_path(root, path, section_roots),
    }


def _normalize_search_args(
    query: str,
    section: str | None,
    top_k: int,
    source_kind: str | None,
    retrieval_mode: RetrievalMode,
) -> tuple[str, str | None, int, str | None, RetrievalMode]:
    if not isinstance(query, str) or not query.strip() or len(query) > QUERY_LIMIT:
        raise ValueError(f"query must contain between 1 and {QUERY_LIMIT} characters")
    if type(top_k) is not int or top_k < 1:
        raise ValueError("top_k must be a positive integer")
    if section is not None and not isinstance(section, str):
        raise ValueError("section must be a string or None")
    normalized_section = section.strip() or None if section is not None else None
    if source_kind is not None and not isinstance(source_kind, str):
        raise ValueError("source_kind must be a string or None")
    normalized_source = source_kind.strip() or None if source_kind is not None else None
    if normalized_source is not None and normalized_source not in SOURCE_KINDS:
        raise ValueError("unsupported source_kind")
    if retrieval_mode not in RETRIEVAL_MODES:
        raise ValueError("unsupported retrieval_mode")
    return query, normalized_section, top_k, normalized_source, retrieval_mode


def execute_search_payload(
    query: str,
    section: str | None = None,
    top_k: int = DEFAULT_TOP_K,
    source_kind: str | None = None,
    *,
    retrieval_mode: RetrievalMode = DEFAULT_RETRIEVAL_MODE,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Execute one bounded desktop search and return the versioned contract payload."""
    valid_query, valid_section, valid_top_k, valid_source, valid_mode = _normalize_search_args(
        query, section, top_k, source_kind, retrieval_mode
    )
    from config import INGESTION_DOCUMENT_SECTION, KB_PATH, SECTION_ROOTS
    from indexer import search
    from usage_metrics import record_search_event

    started = perf_counter()
    hits = search(
        valid_query,
        section=valid_section,
        top_k=valid_top_k,
        source_kinds=[valid_source] if valid_source else None,
        retrieval_mode=valid_mode,
    )
    mode = getattr(hits, "mode", "vector-only")
    degraded = getattr(hits, "fallback_reason", None) is not None
    record_search_event(
        surface="desktop",
        mode=mode,
        latency_ms=(perf_counter() - started) * 1000.0,
        hit_count=len(hits),
        degraded=degraded,
        section_filtered=valid_section is not None,
        source_filtered=valid_source is not None,
        environ=environ,
    )
    results = [
        present_hit(
            hit,
            Path(KB_PATH)
            if KB_PATH
            and classify_index_domain(
                hit.get("metadata") or {}, ingestion_section=INGESTION_DOCUMENT_SECTION
            )
            == VAULT_DOMAIN
            else None,
            SECTION_ROOTS,
        )
        for hit in hits
    ]
    return {
        "contract_version": CONTRACT_VERSION,
        "operation": "search",
        "status": "succeeded",
        "mode": mode,
        "degraded": degraded,
        "results": results,
    }


def emit_search(
    query: str, section: str | None, top_k: int, source_kind: str | None,
    *, retrieval_mode: RetrievalMode = DEFAULT_RETRIEVAL_MODE,
) -> int:
    """Write one versioned response; failures never resemble an empty successful search."""
    try:
        payload = execute_search_payload(
            query,
            section=section,
            top_k=top_k,
            source_kind=source_kind,
            retrieval_mode=retrieval_mode,
        )
        sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
        return 0
    except (RuntimeError, ValueError, OSError) as exc:
        sys.stderr.write(f"Cortex search failed ({type(exc).__name__}).\n")
        return 1
