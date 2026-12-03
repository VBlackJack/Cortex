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
"""Read-only retrieval calibration across `vector`, `hybrid`, and `rerank`."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.retrieval_metrics import metrics, percentile  # noqa: E402
from index_contract import RetrievalMode  # noqa: E402

CALIBRATION_MODES: tuple[RetrievalMode, ...] = ("vector", "hybrid", "rerank")
DEFAULT_TOP_K = 5


@dataclass(frozen=True)
class CalibrationQuery:
    """One labeled calibration query with optional section/source filters."""

    id: str
    query: str
    relevant: tuple[str, ...]
    section: str | None = None
    source_kind: str | None = None
    language: str | None = None


@dataclass(frozen=True)
class SearchObservation:
    """Normalized output of one retrieval run for a single query and mode."""

    paths: tuple[str, ...]
    actual_mode: str
    fallback_reason: str | None
    latency_ms: float


SearchCallable = Callable[[CalibrationQuery, RetrievalMode, int], SearchObservation]


class CalibrationError(RuntimeError):
    """Raised when the calibration input or target index is invalid."""


def normalize_doc_path(raw: str) -> str:
    """Normalize slash separators and whitespace without altering path semantics."""
    return raw.strip().replace("\\", "/")


def load_queries(path: Path) -> tuple[CalibrationQuery, ...]:
    """Load and strictly validate a curated query set from JSON."""
    if not path.is_file():
        raise CalibrationError(f"Query set file not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CalibrationError(f"Could not read query set JSON '{path}': {exc}") from exc

    raw_items: Any = payload.get("queries") if isinstance(payload, dict) else payload
    if not isinstance(raw_items, list) or not raw_items:
        raise CalibrationError("Query set must be a non-empty list or contain a 'queries' list.")

    seen_ids: set[str] = set()
    parsed: list[CalibrationQuery] = []
    for index, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise CalibrationError(f"Query entry #{index} must be a JSON object.")
        qid = item.get("id")
        query_text = item.get("query")
        relevant_raw = item.get("relevant")
        if not isinstance(qid, str) or not qid.strip():
            raise CalibrationError(f"Query entry #{index} requires a non-empty string 'id'.")
        if qid in seen_ids:
            raise CalibrationError(f"Duplicate query id '{qid}' in query set.")
        seen_ids.add(qid)
        if not isinstance(query_text, str) or not query_text.strip():
            raise CalibrationError(f"Query '{qid}' requires a non-empty string 'query'.")
        if (
            not isinstance(relevant_raw, list)
            or not relevant_raw
            or not all(isinstance(entry, str) and entry.strip() for entry in relevant_raw)
        ):
            raise CalibrationError(
                f"Query '{qid}' requires a non-empty list of non-empty 'relevant' paths."
            )
        section = item.get("section")
        source_kind = item.get("source_kind")
        language = item.get("language")
        if section is not None and (not isinstance(section, str) or not section.strip()):
            raise CalibrationError(f"Query '{qid}' has invalid optional 'section'.")
        if source_kind is not None and (
            not isinstance(source_kind, str) or not source_kind.strip()
        ):
            raise CalibrationError(f"Query '{qid}' has invalid optional 'source_kind'.")
        if language is not None and (not isinstance(language, str) or not language.strip()):
            raise CalibrationError(f"Query '{qid}' has invalid optional 'language'.")

        parsed.append(
            CalibrationQuery(
                id=qid.strip(),
                query=query_text.strip(),
                relevant=tuple(normalize_doc_path(entry) for entry in relevant_raw),
                section=section.strip() if section else None,
                source_kind=source_kind.strip() if source_kind else None,
                language=language.strip() if language else None,
            )
        )
    return tuple(parsed)


def evaluate_calibration(
    queries: Sequence[CalibrationQuery],
    *,
    modes: Sequence[RetrievalMode] = CALIBRATION_MODES,
    top_k: int = DEFAULT_TOP_K,
    search_fn: SearchCallable,
) -> dict[str, Any]:
    """Compare retrieval modes without mutating indexes or recording usage telemetry."""
    if os.environ.get("CORTEX_METRICS_DISABLED") != "1":
        raise CalibrationError(
            "Calibration refuses to run unless CORTEX_METRICS_DISABLED=1 is set."
        )
    if not queries:
        raise CalibrationError("At least one calibration query is required.")
    if not modes:
        raise CalibrationError("At least one retrieval mode must be requested.")
    if top_k < 1:
        raise CalibrationError("top_k must be at least 1.")

    ordered_modes = tuple(dict.fromkeys(modes))
    trials: list[dict[str, Any]] = []
    summaries: dict[str, dict[str, Any]] = {}

    for mode in ordered_modes:
        mode_rows: list[dict[str, Any]] = []
        for item in queries:
            obs = search_fn(item, mode, top_k)
            ranked = tuple(dict.fromkeys(normalize_doc_path(path) for path in obs.paths))
            scores = metrics(ranked, item.relevant, top_k)
            hit_at_1 = 1.0 if ranked and ranked[0] in set(item.relevant) else 0.0
            degraded = obs.fallback_reason is not None
            trial_row: dict[str, Any] = {
                "id": item.id,
                "language": item.language,
                "requested_mode": mode,
                "actual_mode": obs.actual_mode,
                "degraded": degraded,
                "fallback_reason": obs.fallback_reason,
                "zero_hit": len(ranked) == 0,
                "latency_ms": round(obs.latency_ms, 3),
                "hit_at_1": hit_at_1,
                **scores,
                "paths": list(ranked[:top_k]),
            }
            trials.append(trial_row)
            mode_rows.append(trial_row)

        latencies = [float(entry["latency_ms"]) for entry in mode_rows]
        count = len(mode_rows)
        summaries[mode] = {
            "queries": count,
            "mrr": round(sum(float(entry["mrr"]) for entry in mode_rows) / count, 4),
            "ndcg": round(sum(float(entry["ndcg"]) for entry in mode_rows) / count, 4),
            "recall": round(sum(float(entry["recall"]) for entry in mode_rows) / count, 4),
            "hit_at_1": round(sum(float(entry["hit_at_1"]) for entry in mode_rows) / count, 4),
            "degraded_count": sum(1 for entry in mode_rows if bool(entry["degraded"])),
            "zero_hit_count": sum(1 for entry in mode_rows if bool(entry["zero_hit"])),
            "p50_ms": round(percentile(latencies, 0.50), 3),
            "p95_ms": round(percentile(latencies, 0.95), 3),
            "max_ms": round(max(latencies), 3),
        }

    baseline_mode: RetrievalMode = "vector" if "vector" in ordered_modes else ordered_modes[0]
    baseline_by_id: dict[str, dict[str, Any]] = {
        str(entry["id"]): entry for entry in trials if entry["requested_mode"] == baseline_mode
    }
    deltas: list[dict[str, Any]] = []
    for mode in ordered_modes:
        if mode == baseline_mode:
            continue
        for candidate in trials:
            if candidate["requested_mode"] != mode:
                continue
            base = baseline_by_id[str(candidate["id"])]
            deltas.append(
                {
                    "id": candidate["id"],
                    "baseline_mode": baseline_mode,
                    "candidate_mode": mode,
                    "mrr_delta": round(float(candidate["mrr"]) - float(base["mrr"]), 4),
                    "ndcg_delta": round(float(candidate["ndcg"]) - float(base["ndcg"]), 4),
                    "recall_delta": round(float(candidate["recall"]) - float(base["recall"]), 4),
                    "hit_at_1_delta": round(
                        float(candidate["hit_at_1"]) - float(base["hit_at_1"]), 4
                    ),
                    "latency_delta_ms": round(
                        float(candidate["latency_ms"]) - float(base["latency_ms"]), 3
                    ),
                    "degraded": bool(candidate["degraded"]),
                }
            )

    return {
        "schema_version": 1,
        "read_only": True,
        "metrics_disabled": True,
        "top_k": top_k,
        "baseline_mode": baseline_mode,
        "modes": list(ordered_modes),
        "queries": [asdict(item) for item in queries],
        "summaries": summaries,
        "per_query_deltas": deltas,
        "trials": trials,
    }


def render_markdown_report(report: dict[str, Any]) -> str:
    """Format a compact Markdown table + notable query deltas for engineering review."""
    lines = [
        "# Retrieval Calibration Report",
        "",
        f"- Read-only index evaluation (top_k = {report['top_k']}, "
        f"metrics disabled = {report['metrics_disabled']})",
        f"- Baseline mode: `{report['baseline_mode']}`",
        "",
        "## Mode Summary",
        "",
        "| Mode | Queries | MRR@k | nDCG@k | Recall@k | Hit@1 | Degraded | "
        "Zero-hit | p50 ms | p95 ms | max ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mode in report["modes"]:
        s = report["summaries"][mode]
        lines.append(
            f"| `{mode}` | {s['queries']} | {s['mrr']:.4f} | {s['ndcg']:.4f} | "
            f"{s['recall']:.4f} | {s['hit_at_1']:.4f} | {s['degraded_count']} | "
            f"{s['zero_hit_count']} | {s['p50_ms']:.2f} | {s['p95_ms']:.2f} | {s['max_ms']:.2f} |"
        )

    deltas = [
        row
        for row in report.get("per_query_deltas", [])
        if row["mrr_delta"] != 0 or row["recall_delta"] != 0 or row["degraded"]
    ]
    if deltas:
        lines.extend(
            [
                "",
                "## Per-Query Rank / Recall Deltas",
                "",
                "| Query ID | Candidate | dMRR | dnDCG | dRecall | dHit@1 | "
                "dLatency ms | Degraded |",
                "|---|---|---:|---:|---:|---:|---:|---|",
            ]
        )
        for row in deltas:
            lines.append(
                f"| `{row['id']}` | `{row['candidate_mode']}` | {row['mrr_delta']:+.4f} | "
                f"{row['ndcg_delta']:+.4f} | {row['recall_delta']:+.4f} | "
                f"{row['hit_at_1_delta']:+.4f} | {row['latency_delta_ms']:+.2f} | "
                f"{row['degraded']} |"
            )
    else:
        lines.extend(["", "No MRR, recall, or degradation differences recorded vs baseline."])
    lines.append("")
    return "\n".join(lines)


def _runtime_search_callable(
    model_cache: Path | None, chroma_path: Path | None = None
) -> SearchCallable:
    """Bind real Cortex read-only retrieval after verifying index presence."""
    import config
    import indexer
    import reranker
    from offline_models import verify_manifest

    override = os.environ.get("CORTEX_CHROMA_PATH")
    chroma_dir = (
        chroma_path
        if chroma_path is not None
        else (Path(override) if override else Path(config.CHROMA_PATH))
    )
    if not chroma_dir.is_dir():
        raise CalibrationError(
            f"Target ChromaDB directory does not exist (refusing to create an empty store): "
            f"{chroma_dir}"
        )
    if model_cache is not None:
        verify_manifest(model_cache)
        indexer._MODEL_RUNTIME = replace(
            indexer._MODEL_RUNTIME, cache_dir=model_cache, embedded=True
        )
        reranker._MODEL_RUNTIME = replace(
            reranker._MODEL_RUNTIME, cache_dir=model_cache, embedded=True
        )

    def _run_one(
        item: CalibrationQuery, mode: RetrievalMode, top_k: int
    ) -> SearchObservation:
        started = time.perf_counter()
        results = indexer.search(
            item.query,
            section=item.section,
            top_k=top_k,
            source_kinds=[item.source_kind] if item.source_kind else None,
            retrieval_mode=mode,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        paths = tuple(str(hit.get("metadata", {}).get("path", "")) for hit in results)
        return SearchObservation(
            paths=paths,
            actual_mode=results.mode,
            fallback_reason=results.fallback_reason,
            latency_ms=elapsed_ms,
        )

    return _run_one


def write_reports(report: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    """Write JSON and Markdown calibration reports to an explicit output directory."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "calibration-report.json"
    md_path = output_dir / "calibration-report.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return json_path, md_path


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser for read-only retrieval calibration."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--queries", type=Path, required=True, help="Path to labeled calibration queries JSON"
    )
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=CALIBRATION_MODES,
        default=list(CALIBRATION_MODES),
        help="Retrieval modes to compare",
    )
    parser.add_argument(
        "--top-k", type=int, default=DEFAULT_TOP_K, help="Cutoff k for ranking metrics"
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Optional directory to write calibration-report.json and calibration-report.md",
    )
    parser.add_argument(
        "--chroma-path",
        type=Path,
        help="Optional override for CORTEX_CHROMA_PATH (must already exist)",
    )
    parser.add_argument(
        "--lexical-path",
        type=Path,
        help="Optional override for CORTEX_LEXICAL_PATH",
    )
    parser.add_argument(
        "--kb-path",
        type=Path,
        help="Optional override for CORTEX_KB_PATH",
    )
    parser.add_argument(
        "--model-cache",
        type=Path,
        help="Optional verified offline fastembed model cache directory",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Execute read-only calibration against a local Cortex index."""
    tracked_keys = (
        "CORTEX_METRICS_DISABLED",
        "CORTEX_CHROMA_PATH",
        "CORTEX_LEXICAL_PATH",
        "CORTEX_KB_PATH",
    )
    previous_env = {key: os.environ.get(key) for key in tracked_keys}
    os.environ["CORTEX_METRICS_DISABLED"] = "1"
    args = build_parser().parse_args(argv)
    if args.chroma_path is not None:
        os.environ["CORTEX_CHROMA_PATH"] = str(args.chroma_path)
    if args.lexical_path is not None:
        os.environ["CORTEX_LEXICAL_PATH"] = str(args.lexical_path)
    if args.kb_path is not None:
        os.environ["CORTEX_KB_PATH"] = str(args.kb_path)

    try:
        try:
            queries = load_queries(args.queries)
            search_fn = _runtime_search_callable(args.model_cache, args.chroma_path)
            report = evaluate_calibration(
                queries,
                modes=tuple(args.modes),
                top_k=args.top_k,
                search_fn=search_fn,
            )
        except CalibrationError as exc:
            sys.stderr.write(f"Calibration aborted: {exc}\n")
            return 1

        if args.output_dir is not None:
            json_path, md_path = write_reports(report, args.output_dir)
            sys.stdout.write(f"Wrote {json_path} and {md_path}\n")
        sys.stdout.write(render_markdown_report(report))
        return 0
    finally:
        for key, previous in previous_env.items():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


if __name__ == "__main__":
    raise SystemExit(main())
