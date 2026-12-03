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
"""Unit and read-only safety tests for `eval/calibrate_retrieval.py`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.calibrate_retrieval import (
    CalibrationError,
    CalibrationQuery,
    SearchObservation,
    evaluate_calibration,
    load_queries,
    main,
    render_markdown_report,
    write_reports,
)
from index_contract import RetrievalMode


def test_load_queries_validates_and_normalizes_paths(tmp_path: Path) -> None:
    query_file = tmp_path / "queries.json"
    query_file.write_text(
        json.dumps(
            {
                "queries": [
                    {
                        "id": "q1",
                        "query": "backup runbook",
                        "relevant": ["docs\\runbook.md"],
                        "section": "docs",
                        "source_kind": "doc",
                        "language": "en",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    loaded = load_queries(query_file)
    assert len(loaded) == 1
    assert loaded[0].relevant == ("docs/runbook.md",)
    assert loaded[0].section == "docs"

    dup_file = tmp_path / "dup.json"
    dup_file.write_text(
        json.dumps(
            [
                {"id": "q1", "query": "a", "relevant": ["x.md"]},
                {"id": "q1", "query": "b", "relevant": ["y.md"]},
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(CalibrationError, match="Duplicate"):
        load_queries(dup_file)


def test_evaluate_calibration_requires_disabled_metrics_and_computes_deltas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queries = (
        CalibrationQuery(
            id="q1",
            query="exact error code ERR_42",
            relevant=("ops/errors.md",),
            language="en",
        ),
        CalibrationQuery(
            id="q2",
            query="general architecture overview",
            relevant=("docs/arch.md",),
            language="en",
        ),
    )

    def _fake_search(
        item: CalibrationQuery, mode: RetrievalMode, top_k: int
    ) -> SearchObservation:
        del top_k
        if mode == "vector":
            return SearchObservation(
                paths=("noise.md", "ops/errors.md")
                if item.id == "q1"
                else ("docs/arch.md",),
                actual_mode="vector-only",
                fallback_reason=None,
                latency_ms=10.0,
            )
        if mode == "hybrid":
            return SearchObservation(
                paths=("ops/errors.md", "noise.md")
                if item.id == "q1"
                else ("docs/arch.md",),
                actual_mode="hybrid",
                fallback_reason=None,
                latency_ms=18.0,
            )
        return SearchObservation(
            paths=("ops/errors.md", "noise.md")
            if item.id == "q1"
            else ("docs/arch.md",),
            actual_mode="vector-only",
            fallback_reason="reranker_unavailable",
            latency_ms=22.0,
        )

    monkeypatch.delenv("CORTEX_METRICS_DISABLED", raising=False)
    with pytest.raises(CalibrationError, match="CORTEX_METRICS_DISABLED=1"):
        evaluate_calibration(queries, search_fn=_fake_search)

    monkeypatch.setenv("CORTEX_METRICS_DISABLED", "1")
    report = evaluate_calibration(queries, search_fn=_fake_search)

    assert report["read_only"] is True
    assert report["baseline_mode"] == "vector"
    assert report["summaries"]["vector"]["hit_at_1"] == 0.5
    assert report["summaries"]["hybrid"]["hit_at_1"] == 1.0
    assert report["summaries"]["hybrid"]["mrr"] == 1.0
    assert report["summaries"]["rerank"]["degraded_count"] == 2

    q1_hybrid_delta = next(
        row
        for row in report["per_query_deltas"]
        if row["id"] == "q1" and row["candidate_mode"] == "hybrid"
    )
    assert q1_hybrid_delta["mrr_delta"] == 0.5
    assert q1_hybrid_delta["hit_at_1_delta"] == 1.0

    md = render_markdown_report(report)
    assert "| `hybrid` | 2 | 1.0000 |" in md
    assert "| `q1` | `hybrid` | +0.5000 |" in md


def test_main_refuses_missing_chroma_directory_without_creating_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CORTEX_METRICS_DISABLED", raising=False)
    query_file = tmp_path / "queries.json"
    query_file.write_text(
        json.dumps([{"id": "q1", "query": "test", "relevant": ["a.md"]}]),
        encoding="utf-8",
    )
    absent_chroma = tmp_path / "nonexistent_chroma"

    exit_code = main(
        [
            "--queries",
            str(query_file),
            "--chroma-path",
            str(absent_chroma),
        ]
    )

    assert exit_code == 1
    assert not absent_chroma.exists()
    assert "does not exist" in capsys.readouterr().err


def test_write_reports_persists_json_and_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CORTEX_METRICS_DISABLED", "1")
    report = evaluate_calibration(
        (CalibrationQuery(id="q1", query="alpha", relevant=("a.md",)),),
        modes=("vector",),
        search_fn=lambda item, mode, top_k: SearchObservation(
            paths=("a.md",),
            actual_mode="vector-only",
            fallback_reason=None,
            latency_ms=5.0,
        ),
    )

    out_dir = tmp_path / "out"
    json_path, md_path = write_reports(report, out_dir)
    assert json_path.is_file()
    assert md_path.is_file()
    assert json.loads(json_path.read_text(encoding="utf-8"))["read_only"] is True
