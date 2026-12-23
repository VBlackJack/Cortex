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
"""Stateless ONNX cross-encoder reranking with explicit degradation."""

from __future__ import annotations

import logging
import math
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Protocol

from config import RERANKER_MODEL, SEARCH_RERANK_CANDIDATES
from offline_models import activate_if_embedded

_MODEL_RUNTIME = activate_if_embedded()

from fastembed.rerank.cross_encoder import TextCrossEncoder  # noqa: E402

log = logging.getLogger("cortex.search")


class CrossEncoder(Protocol):
    """Minimal fastembed cross-encoder surface used by Cortex."""

    def rerank(
        self,
        query: str,
        documents: Sequence[str],
        batch_size: int = 64,
    ) -> Iterable[float]: ...


_model: CrossEncoder | None = None
_load_failure = "reranker is not warmed up"
# Set once a load attempt failed, so later queries degrade immediately with the
# recorded reason instead of repeating a full model load on every request.
_load_attempt_failed = False
_load_lock = threading.Lock()


def warmup_reranker() -> str | None:
    """Load the configured model once; return an explicit failure reason."""
    with _load_lock:
        return _load_reranker_once()


def _load_reranker_once() -> str | None:
    global _load_attempt_failed, _load_failure, _model
    if _model is not None:
        return None
    if _load_attempt_failed:
        return _load_failure
    try:
        _model = TextCrossEncoder(
            RERANKER_MODEL,
            cache_dir=str(_MODEL_RUNTIME.cache_dir),
            threads=None,
            cuda=False,
            local_files_only=_MODEL_RUNTIME.local_files_only,
        )
    except Exception as exc:  # noqa: BLE001 -- startup must degrade, never fail hard.
        _load_failure = f"reranker load failed: {type(exc).__name__}: {exc}"
        _load_attempt_failed = True
        log.warning("reranker_warmup_failed reason=%s", _load_failure)
        return _load_failure
    _load_failure = ""
    return None


_HEADING_PREFIX_RE = re.compile(r"^#+\s*")
_RERANK_HEADER_MAX_CHARS = 160


def _strip_heading_markers(value: str) -> str:
    return _HEADING_PREFIX_RE.sub("", value.strip()).strip()


def _format_rerank_document(hit: Mapping[str, Any]) -> str:
    """Include concise title and header context for cross-encoder scoring."""
    text = str(hit.get("text", ""))
    metadata = hit.get("metadata")
    if not isinstance(metadata, Mapping):
        return text
    clean_title = _strip_heading_markers(str(metadata.get("title") or ""))
    clean_header = _strip_heading_markers(str(metadata.get("header") or ""))
    if len(clean_header) > _RERANK_HEADER_MAX_CHARS:
        clean_header = clean_header[:_RERANK_HEADER_MAX_CHARS].rstrip()
    first_line = ""
    stripped_text = text.lstrip()
    if stripped_text:
        first_line = _strip_heading_markers(stripped_text.splitlines()[0]).lower()
    prefix_parts: list[str] = []
    if clean_title and clean_title.lower() != first_line:
        prefix_parts.append(clean_title)
    if (
        clean_header
        and clean_header.lower() != clean_title.lower()
        and clean_header.lower() != first_line
    ):
        prefix_parts.append(clean_header)
    if not prefix_parts:
        return text
    prefix = " - ".join(prefix_parts)
    return f"{prefix}\n{text}" if text else prefix


def rerank_fused_hits(
    query: str,
    hits: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str | None]:
    """Rerank one bounded fused batch, preserving RRF order on any failure."""
    if _model is None:
        return hits, _load_failure
    candidates = hits[:SEARCH_RERANK_CANDIDATES]
    if not candidates:
        return [], None
    try:
        documents = [_format_rerank_document(hit) for hit in candidates]
        scores = [
            float(score)
            for score in _model.rerank(
                query,
                documents,
                batch_size=SEARCH_RERANK_CANDIDATES,
            )
        ]
        if len(scores) != len(candidates):
            raise ValueError(
                f"reranker returned {len(scores)} scores for {len(candidates)} hits"
            )
        if not all(math.isfinite(score) for score in scores):
            raise ValueError("reranker returned a non-finite score")
    except Exception as exc:  # noqa: BLE001 -- query must degrade, never fail hard.
        reason = f"reranker query failed: {type(exc).__name__}: {exc}"
        log.warning("reranker_query_failed reason=%s", reason)
        return hits, reason

    order = sorted(range(len(candidates)), key=lambda index: (-scores[index], index))
    reranked: list[dict[str, Any]] = []
    for index in order:
        hit = dict(candidates[index])
        hit["rerank_score"] = scores[index]
        reranked.append(hit)
    return reranked, None


def _reset_for_tests() -> None:
    """Reset process state for isolated unit tests."""
    global _load_attempt_failed, _load_failure, _model
    _model = None
    _load_failure = "reranker is not warmed up"
    _load_attempt_failed = False
