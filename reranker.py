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
from collections.abc import Iterable, Sequence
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


def warmup_reranker() -> str | None:
    """Load the configured model once; return an explicit failure reason."""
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
        scores = [
            float(score)
            for score in _model.rerank(
                query,
                [str(hit.get("text", "")) for hit in candidates],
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
