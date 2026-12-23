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
"""Unit tests for search bounds and typed failures."""

from __future__ import annotations

import io
from typing import Any

import pytest

import indexer
from config import SEARCH_HYBRID_CANDIDATES
from console_report import SearchAsked, SearchFacts, render_search


@pytest.fixture(autouse=True)
def isolated_reranker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(indexer, "warmup_reranker", lambda: None)


@pytest.fixture(autouse=True)
def existing_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """The collections are stubs: an index exists, and every path of theirs is served."""
    monkeypatch.setattr(indexer, "index_exists", lambda: True)
    monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", True)
    monkeypatch.setattr(indexer, "EXCLUDED_DIRS", frozenset())
    monkeypatch.setattr(indexer, "EXCLUDE_FILES", frozenset())


class Collection:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.n_results: list[int] = []

    def get(self, *, ids: list[str], include: list[str]) -> dict[str, Any]:
        return {"ids": ids, "metadatas": [{"path": "knowledge/lexical.md"} for _ in ids]}

    def query(self, *, n_results: int, **_kwargs: object) -> dict[str, Any]:
        self.n_results.append(n_results)
        if self.error:
            raise self.error
        return {"documents": [[]], "metadatas": [[]], "distances": [[]]}


class Lexical:
    def __init__(
        self,
        *,
        present: bool = True,
        compatible: bool = True,
        hits: list[dict[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.path = type("PathState", (), {"is_file": lambda _self: present})()
        self.compatible = compatible
        self.hits = hits or []
        self.error = error

    def is_compatible(self) -> bool:
        return self.compatible

    def search(self, *_args: object, **_kwargs: object) -> list[dict[str, Any]]:
        if self.error:
            raise self.error
        return self.hits


def test_vector_evaluation_does_not_touch_lexical_or_reranker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(indexer, "get_collection", Collection)

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("Vector mode must not initialize the lexical branch or reranker")

    monkeypatch.setattr(indexer, "LexicalIndex", forbidden)
    monkeypatch.setattr(indexer, "rerank_fused_hits", forbidden)
    assert indexer.search("test", retrieval_mode="vector").mode == "vector-only"
    assert indexer.search("test", retrieval_mode="vector").fallback_reason is None


def test_default_retrieval_mode_is_hybrid(monkeypatch: pytest.MonkeyPatch) -> None:
    from index_contract import DEFAULT_RETRIEVAL_MODE

    assert DEFAULT_RETRIEVAL_MODE == "hybrid"
    monkeypatch.setattr(indexer, "get_collection", Collection)
    monkeypatch.setattr(indexer, "LexicalIndex", Lexical)
    monkeypatch.setattr(
        indexer, "rerank_fused_hits", lambda *args: pytest.fail("Unexpected rerank")
    )
    results = indexer.search("test")
    assert results.mode == "hybrid"
    assert results.fallback_reason is None

    monkeypatch.setattr(indexer, "LexicalIndex", lambda: Lexical(present=False))
    fallback = indexer.search("test")
    assert fallback.mode == "vector-only"
    assert fallback.fallback_reason is not None


def test_hybrid_evaluation_skips_reranker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(indexer, "get_collection", Collection)
    monkeypatch.setattr(indexer, "LexicalIndex", Lexical)
    monkeypatch.setattr(
        indexer, "rerank_fused_hits", lambda *args: pytest.fail("Unexpected rerank")
    )
    assert indexer.search("test", retrieval_mode="hybrid").mode == "hybrid"


def test_invalid_strategy_fails_before_opening_the_index(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(indexer, "get_collection", lambda: pytest.fail("unexpected index open"))
    with pytest.raises(indexer.CortexSearchError, match="retrieval mode"):
        indexer.search("test", retrieval_mode="typo")


@pytest.mark.parametrize("unavailable", [False, True])
def test_search_never_returns_unverified_lexical_content(
    monkeypatch: pytest.MonkeyPatch,
    unavailable: bool,
) -> None:
    class AuthoritativeCollection(Collection):
        def get(self, **kwargs: Any) -> dict[str, Any]:
            if unavailable:
                raise RuntimeError("offline")
            return {"ids": [], "metadatas": []}

    monkeypatch.setattr(indexer, "get_collection", AuthoritativeCollection)
    monkeypatch.setattr(
        indexer,
        "LexicalIndex",
        lambda: Lexical(
            hits=[
                {"id": "deleted", "text": "obsolete", "metadata": {"path": "deleted.md"}},
            ]
        ),
    )
    monkeypatch.setattr(indexer, "rerank_fused_hits", lambda query, hits: (hits, None))
    results = indexer.search("obsolete", retrieval_mode="rerank")
    assert results == []
    assert results.mode == ("vector-only" if unavailable else "hybrid+rerank")
    assert bool(results.fallback_reason) is unavailable


@pytest.mark.parametrize(("requested", "expected"), [(0, 1), (1, 1), (10, 10), (99, 10)])
def test_search_clamps_top_k(
    monkeypatch: pytest.MonkeyPatch,
    requested: int,
    expected: int,
) -> None:
    collection = Collection()
    monkeypatch.setattr(indexer, "get_collection", lambda: collection)
    monkeypatch.setattr(indexer, "LexicalIndex", lambda: Lexical(present=False))

    results = indexer.search("query", top_k=requested)
    assert results == []
    assert results.mode == "vector-only"
    assert collection.n_results == [expected]


def test_search_raises_typed_error_instead_of_pseudo_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collection = Collection(RuntimeError("database unavailable"))
    monkeypatch.setattr(indexer, "get_collection", lambda: collection)
    monkeypatch.setattr(indexer, "LexicalIndex", lambda: Lexical(present=False))

    with pytest.raises(indexer.CortexSearchError, match="database unavailable"):
        indexer.search("query")


def test_rrf_known_ranks_and_deterministic_ties() -> None:
    vector = [{"id": chunk_id} for chunk_id in ("a", "b", "c")]
    lexical = [{"id": chunk_id} for chunk_id in ("b", "d", "a")]

    fused = indexer.reciprocal_rank_fusion(vector, lexical, rrf_k=60)

    assert [hit["id"] for hit in fused] == ["b", "a", "d", "c"]
    tied = indexer.reciprocal_rank_fusion([{"id": "z"}], [{"id": "y"}], rrf_k=60)
    assert [hit["id"] for hit in tied] == ["y", "z"]
    assert all("lexical_only" in hit for hit in tied)


def test_lexical_only_hit_carries_freshness_contract_metadata() -> None:
    content_hash = "a" * 64
    chunk_id = f"knowledge/note.md::{content_hash}::v3::0"

    fused = indexer.reciprocal_rank_fusion(
        [],
        [
            {
                "id": chunk_id,
                "path": "knowledge/note.md",
                "section": "knowledge",
                "text": "exact",
            }
        ],
    )

    metadata = fused[0]["metadata"]
    assert metadata["content_hash"] == content_hash
    assert metadata["contract_id"] == "freshness-contract-v1"
    assert metadata["content_hash_contract_version"] == "v1"


def test_hybrid_search_uses_candidate_budget_and_bounds_final_top_k(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class HybridCollection(Collection):
        def query(self, *, n_results: int, **_kwargs: object) -> dict[str, Any]:
            self.n_results.append(n_results)
            ids = [f"v{index}" for index in range(n_results)]
            return {
                "ids": [ids],
                "documents": [[f"vector {index}" for index in range(n_results)]],
                "metadatas": [[{"path": f"knowledge/v{index}.md"} for index in range(n_results)]],
                "distances": [[index / 100 for index in range(n_results)]],
            }

    collection = HybridCollection()
    lexical_hits = [
        {
            "id": "lexical-only",
            "path": "knowledge/lexical.md",
            "section": "knowledge",
            "text": "lexical",
            "bm25": -1.0,
            "metadata": {"path": "knowledge/lexical.md", "section": "knowledge"},
        }
    ]
    monkeypatch.setattr(indexer, "get_collection", lambda: collection)
    monkeypatch.setattr(indexer, "LexicalIndex", lambda: Lexical(hits=lexical_hits))

    results = indexer.search("query", top_k=99, retrieval_mode="rerank")

    assert results.mode == "hybrid"
    assert len(results) == 10
    assert collection.n_results == [SEARCH_HYBRID_CANDIDATES]


def test_hybrid_search_exposes_rerank_mode_and_bounds_final_top_k(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class HybridCollection(Collection):
        def query(self, *, n_results: int, **_kwargs: object) -> dict[str, Any]:
            self.n_results.append(n_results)
            ids = [f"v{index}" for index in range(n_results)]
            return {
                "ids": [ids],
                "documents": [[f"vector {index}" for index in range(n_results)]],
                "metadatas": [[{"path": f"knowledge/v{index}.md"} for index in range(n_results)]],
                "distances": [[index / 100 for index in range(n_results)]],
            }

    collection = HybridCollection()
    monkeypatch.setattr(indexer, "get_collection", lambda: collection)
    monkeypatch.setattr(indexer, "LexicalIndex", lambda: Lexical())

    observed: list[int] = []

    def rerank(_query: str, hits: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], None]:
        observed.append(len(hits))
        reranked = [dict(hit, rerank_score=1.0) for hit in reversed(hits[:10])]
        return reranked, None

    monkeypatch.setattr(indexer, "rerank_fused_hits", rerank)

    results = indexer.search("query", top_k=99, retrieval_mode="rerank")

    assert results.mode == "hybrid+rerank"
    assert len(results) == 10
    assert observed == [SEARCH_HYBRID_CANDIDATES]
    assert collection.n_results == [SEARCH_HYBRID_CANDIDATES]
    assert all("rerank_score" in hit and "rrf_score" in hit for hit in results)


def test_reranker_failure_exposes_hybrid_fallback_and_preserves_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class HybridCollection(Collection):
        def query(self, *, n_results: int, **_kwargs: object) -> dict[str, Any]:
            ids = [f"v{index}" for index in range(n_results)]
            return {
                "ids": [ids],
                "documents": [[f"vector {index}" for index in range(n_results)]],
                "metadatas": [[{"path": f"knowledge/v{index}.md"} for index in range(n_results)]],
                "distances": [[index / 100 for index in range(n_results)]],
            }

    monkeypatch.setattr(indexer, "get_collection", HybridCollection)
    monkeypatch.setattr(indexer, "LexicalIndex", lambda: Lexical())
    monkeypatch.setattr(
        indexer,
        "rerank_fused_hits",
        lambda _query, hits: (hits, "reranker query failed: ONNX unavailable"),
    )

    results = indexer.search("query", top_k=5, retrieval_mode="rerank")

    assert results.mode == "hybrid"
    assert "ONNX unavailable" in str(results.fallback_reason)
    assert [hit["id"] for hit in results] == [f"v{index}" for index in range(5)]


@pytest.mark.parametrize(
    ("lexical", "reason"),
    [
        (Lexical(present=False), "absent"),
        (Lexical(compatible=False), "incompatible"),
    ],
)
def test_vector_only_fallback_is_explicit_and_never_rebuilds(
    monkeypatch: pytest.MonkeyPatch,
    lexical: Lexical,
    reason: str,
) -> None:
    collection = Collection()
    monkeypatch.setattr(indexer, "get_collection", lambda: collection)
    monkeypatch.setattr(indexer, "LexicalIndex", lambda: lexical)
    monkeypatch.setattr(
        indexer,
        "prepare_lexical_index",
        lambda *_args, **_kwargs: pytest.fail("server search must not rebuild"),
    )

    results = indexer.search("query", retrieval_mode="rerank")

    assert results.mode == "vector-only"
    assert reason in str(results.fallback_reason)


def test_sqlite_query_error_falls_back_to_vector_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3

    collection = Collection()
    monkeypatch.setattr(indexer, "get_collection", lambda: collection)
    monkeypatch.setattr(
        indexer,
        "LexicalIndex",
        lambda: Lexical(error=sqlite3.OperationalError("broken FTS")),
    )

    results = indexer.search("query", retrieval_mode="rerank")

    assert results.mode == "vector-only"
    assert "broken FTS" in str(results.fallback_reason)


def test_search_renderer_escapes_characters_a_cp1252_console_lacks() -> None:
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252", write_through=True)
    hits = [
        {
            "metadata": {"title": "Note \U0001f9e0", "section": "s", "header": "h"},
            "distance": 0.5,
            "text": "corps \u2192 emoji \U0001f600",
        }
    ]

    result = render_search(SearchAsked("note", None, None, 5), hits, SearchFacts(), width=80)
    indexer._lossless_console(stream).write(result.text + "\n")

    stream.flush()
    rendered = buffer.getvalue().decode("cp1252").replace("\r\n", "\n")
    assert "1. Note \\U0001f9e0\n" in rendered
    assert "corps \\u2192 emoji \\U0001f600\n" in rendered
    assert "0.500" not in rendered
    assert "..." not in rendered


def test_hybrid_search_skips_chroma_get_for_vector_known_lexical_hits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_ids: list[list[str]] = []

    class TrackingCollection(Collection):
        def query(self, *, n_results: int, **_kwargs: object) -> dict[str, Any]:
            self.n_results.append(n_results)
            return {
                "ids": [["v0", "shared-id"]],
                "documents": [["vector zero", "shared content"]],
                "metadatas": [
                    [
                        {"path": "knowledge/v0.md", "section": "knowledge"},
                        {"path": "knowledge/shared.md", "section": "knowledge"},
                    ]
                ],
                "distances": [[0.1, 0.2]],
            }

        def get(self, *, ids: list[str], include: list[str]) -> dict[str, Any]:
            del include
            requested_ids.append(list(ids))
            return {
                "ids": ids,
                "metadatas": [
                    {"path": f"knowledge/{cid}.md", "section": "knowledge"} for cid in ids
                ],
            }

    collection = TrackingCollection()
    monkeypatch.setattr(indexer, "get_collection", lambda: collection)

    # First search: all lexical hits already came back from _vector_search -> 0 get() calls.
    monkeypatch.setattr(
        indexer,
        "LexicalIndex",
        lambda: Lexical(hits=[{"id": "shared-id", "text": "shared content"}]),
    )
    hits_no_extra = indexer.search("shared", top_k=5, retrieval_mode="hybrid")
    assert requested_ids == []
    assert [hit["id"] for hit in hits_no_extra] == ["shared-id", "v0"]

    # Second search: one known vector hit + one lexical-only -> get() fetches only missing IDs.
    monkeypatch.setattr(
        indexer,
        "LexicalIndex",
        lambda: Lexical(
            hits=[
                {"id": "shared-id", "text": "shared content"},
                {"id": "lex-only", "text": "lexical exclusive"},
            ]
        ),
    )
    hits_partial = indexer.search("shared", top_k=5, retrieval_mode="hybrid")
    assert requested_ids == [["lex-only"]]
    assert any(hit["id"] == "lex-only" for hit in hits_partial)
