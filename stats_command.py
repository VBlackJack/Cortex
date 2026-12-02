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
"""`cortex stats`: local privacy-safe adoption and quality summary."""

from __future__ import annotations

import argparse
import math
import os
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import filelock
from pydantic import BaseModel, ConfigDict

from confluence_writer.constants import EXIT_ERROR, EXIT_INVALID_INPUT, EXIT_LOCKED, EXIT_OK
from usage_metrics import (
    METRICS_SCHEMA_VERSION,
    LoadedMetrics,
    MetricsReadOnlyError,
    MetricsUnsafePathError,
    load_metrics,
    parse_utc_timestamp,
    reset_metrics,
)

STATS_CONTRACT_VERSION: Literal[1] = 1
DEFAULT_WINDOW_DAYS = 30
MIN_WINDOW_DAYS = 1
MAX_WINDOW_DAYS = 3650
PRIVACY_GUARANTEE: Literal["local_only_no_content_no_pii"] = "local_only_no_content_no_pii"
_SECONDS_PER_DAY = 86400.0
_DAYS_PER_WEEK = 7.0
_CONFIRM_RESET_TOKEN = "reset"


class LatencySummary(BaseModel):  # type: ignore[misc]
    """Nearest-rank latency summary in milliseconds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    p50: int | None
    p95: int | None
    max: int | None


class WindowSummary(BaseModel):  # type: ignore[misc]
    """Time window evaluated for the report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    days: int | None
    all_time: bool
    from_utc: str | None
    to_utc: str


class StorageSummary(BaseModel):  # type: ignore[misc]
    """Storage counters without disclosing local filesystem paths."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = METRICS_SCHEMA_VERSION
    exists: bool
    bytes: int
    records_total: int
    records_in_window: int
    records_skipped_malformed: int


class SearchStats(BaseModel):  # type: ignore[misc]
    """Aggregated anonymized search adoption and quality metrics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total: int
    per_week: float
    zero_hit_count: int
    zero_hit_rate: float | None
    degraded_count: int
    degraded_rate: float | None
    section_filtered_count: int
    source_filtered_count: int
    avg_hits: float | None
    latency_ms: LatencySummary
    by_surface: dict[str, int]
    by_mode: dict[str, int]


class SyncStats(BaseModel):  # type: ignore[misc]
    """Aggregated anonymized indexing metrics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total: int
    by_status: dict[str, int]
    by_surface: dict[str, int]
    published_files_total: int
    removed_files_total: int
    added_chunks_total: int
    error_total: int
    latency_ms: LatencySummary


class StatsReport(BaseModel):  # type: ignore[misc]
    """`cortex stats --json`, contract version 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: Literal[1] = STATS_CONTRACT_VERSION
    operation: Literal["stats"] = "stats"
    privacy_guarantee: Literal["local_only_no_content_no_pii"] = PRIVACY_GUARANTEE
    window: WindowSummary
    storage: StorageSummary
    search: SearchStats
    sync: SyncStats


class StatsResetReport(BaseModel):  # type: ignore[misc]
    """`cortex stats --reset --json`, contract version 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: Literal[1] = STATS_CONTRACT_VERSION
    operation: Literal["stats_reset"] = "stats_reset"
    removed: bool


def _parse_days(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if value < MIN_WINDOW_DAYS or value > MAX_WINDOW_DAYS:
        raise argparse.ArgumentTypeError(
            f"must be between {MIN_WINDOW_DAYS} and {MAX_WINDOW_DAYS}"
        )
    return value


def build_parser(prog: str = "cortex stats") -> argparse.ArgumentParser:
    """Build the `cortex stats` command-line parser."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Display local anonymized search and sync adoption metrics.",
    )
    window_group = parser.add_mutually_exclusive_group()
    window_group.add_argument(
        "--days",
        type=_parse_days,
        default=None,
        help=(
            f"Look-back window in days ({MIN_WINDOW_DAYS}..{MAX_WINDOW_DAYS}, "
            f"default: {DEFAULT_WINDOW_DAYS})."
        ),
    )
    window_group.add_argument(
        "--all",
        action="store_true",
        help="Aggregate all valid local metrics without a rolling day cutoff.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the machine-readable report as JSON.",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete the local usage metrics file.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm non-interactive deletion with --reset.",
    )
    return parser


def _latency_summary(samples: list[int]) -> LatencySummary:
    if not samples:
        return LatencySummary(p50=None, p95=None, max=None)
    ordered = sorted(samples)
    count = len(ordered)
    p50_index = max(0, math.ceil(0.50 * count) - 1)
    p95_index = max(0, math.ceil(0.95 * count) - 1)
    return LatencySummary(
        p50=ordered[p50_index],
        p95=ordered[p95_index],
        max=ordered[-1],
    )


def _format_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _filter_records(
    records: tuple[dict[str, Any], ...],
    *,
    cutoff: datetime | None,
) -> tuple[list[dict[str, Any]], datetime | None]:
    matched: list[dict[str, Any]] = []
    earliest: datetime | None = None
    for record in records:
        ts = parse_utc_timestamp(record.get("ts"))
        if ts is None:
            continue
        if cutoff is not None and ts < cutoff:
            continue
        matched.append(record)
        if earliest is None or ts < earliest:
            earliest = ts
    return matched, earliest


def _search_per_week(
    total: int,
    *,
    days: int | None,
    reference_now: datetime,
    earliest: datetime | None,
) -> float:
    if total == 0:
        return 0.0
    if days is not None:
        return round(total / (days / _DAYS_PER_WEEK), 2)
    if earliest is None:
        return 0.0
    span_days = max(1.0, (reference_now - earliest).total_seconds() / _SECONDS_PER_DAY)
    return round(total / (span_days / _DAYS_PER_WEEK), 2)


def _aggregate_search(
    records: list[dict[str, Any]],
    *,
    days: int | None,
    reference_now: datetime,
    earliest: datetime | None,
) -> SearchStats:
    total = len(records)
    zero_hits = 0
    degraded = 0
    section_filtered = 0
    source_filtered = 0
    hit_sum = 0
    latencies: list[int] = []
    by_surface: Counter[str] = Counter()
    by_mode: Counter[str] = Counter()

    for record in records:
        if record["zero_hit"]:
            zero_hits += 1
        if record["degraded"]:
            degraded += 1
        if record["section_filtered"]:
            section_filtered += 1
        if record["source_filtered"]:
            source_filtered += 1
        hit_sum += int(record["hit_count"])
        latencies.append(max(0, int(round(float(record["latency_ms"])))))
        by_surface[str(record["surface"])] += 1
        by_mode[str(record["mode"])] += 1

    return SearchStats(
        total=total,
        per_week=_search_per_week(
            total,
            days=days,
            reference_now=reference_now,
            earliest=earliest,
        ),
        zero_hit_count=zero_hits,
        zero_hit_rate=round(zero_hits / total, 4) if total else None,
        degraded_count=degraded,
        degraded_rate=round(degraded / total, 4) if total else None,
        section_filtered_count=section_filtered,
        source_filtered_count=source_filtered,
        avg_hits=round(hit_sum / total, 2) if total else None,
        latency_ms=_latency_summary(latencies),
        by_surface=dict(sorted(by_surface.items())),
        by_mode=dict(sorted(by_mode.items())),
    )


def _aggregate_sync(records: list[dict[str, Any]]) -> SyncStats:
    total = len(records)
    by_status: Counter[str] = Counter()
    by_surface: Counter[str] = Counter()
    published_files = 0
    removed_files = 0
    added_chunks = 0
    errors = 0
    latencies: list[int] = []

    for record in records:
        by_status[str(record["status"])] += 1
        by_surface[str(record["surface"])] += 1
        published_files += int(record["published_files"])
        removed_files += int(record["removed_files"])
        added_chunks += int(record["added_chunks"])
        errors += int(record["error_count"])
        latencies.append(max(0, int(round(float(record["latency_ms"])))))

    return SyncStats(
        total=total,
        by_status=dict(sorted(by_status.items())),
        by_surface=dict(sorted(by_surface.items())),
        published_files_total=published_files,
        removed_files_total=removed_files,
        added_chunks_total=added_chunks,
        error_total=errors,
        latency_ms=_latency_summary(latencies),
    )


def build_stats_report(
    loaded: LoadedMetrics,
    *,
    days: int | None,
    all_time: bool,
    now: datetime | None = None,
) -> StatsReport:
    """Compute a privacy-safe StatsReport from a LoadedMetrics snapshot."""
    reference_now = datetime.now(UTC) if now is None else now.astimezone(UTC)
    cutoff = None if all_time else reference_now - timedelta(days=days or DEFAULT_WINDOW_DAYS)
    effective_days = None if all_time else (days or DEFAULT_WINDOW_DAYS)
    in_window, earliest = _filter_records(loaded.records, cutoff=cutoff)
    search_records = [record for record in in_window if record.get("op") == "search"]
    sync_records = [record for record in in_window if record.get("op") == "sync"]

    return StatsReport(
        window=WindowSummary(
            days=effective_days,
            all_time=all_time,
            from_utc=_format_utc(cutoff) if cutoff is not None else None,
            to_utc=_format_utc(reference_now),
        ),
        storage=StorageSummary(
            exists=loaded.exists,
            bytes=loaded.bytes_size,
            records_total=len(loaded.records),
            records_in_window=len(in_window),
            records_skipped_malformed=loaded.skipped_malformed,
        ),
        search=_aggregate_search(
            search_records,
            days=effective_days,
            reference_now=reference_now,
            earliest=earliest,
        ),
        sync=_aggregate_sync(sync_records),
    )


def _format_rate(rate: float | None) -> str:
    if rate is None:
        return "n/a"
    return f"{rate:.1%}"


def _format_latency(latency: LatencySummary) -> str:
    if latency.p50 is None or latency.p95 is None or latency.max is None:
        return "n/a"
    return f"p50={latency.p50} ms, p95={latency.p95} ms, max={latency.max} ms"


def _render_human_report(report: StatsReport) -> None:
    window_label = "all time" if report.window.all_time else f"last {report.window.days} days"
    sys.stdout.write(
        f"Cortex local metrics ({window_label}, {report.privacy_guarantee})\n"
    )
    sys.stdout.write(
        f"  Store: exists={report.storage.exists}, bytes={report.storage.bytes}, "
        f"records_in_window={report.storage.records_in_window}, "
        f"records_total={report.storage.records_total}, "
        f"malformed_skipped={report.storage.records_skipped_malformed}\n"
    )
    search = report.search
    sys.stdout.write(
        f"  Search: total={search.total}, per_week={search.per_week:.2f}, "
        f"zero_hit={search.zero_hit_count} ({_format_rate(search.zero_hit_rate)}), "
        f"degraded={search.degraded_count} ({_format_rate(search.degraded_rate)}), "
        f"latency=({_format_latency(search.latency_ms)})\n"
    )
    sync = report.sync
    sys.stdout.write(
        f"  Sync: total={sync.total}, published_files={sync.published_files_total}, "
        f"removed_files={sync.removed_files_total}, errors={sync.error_total}, "
        f"latency=({_format_latency(sync.latency_ms)})\n"
    )


def _confirm_reset(args: argparse.Namespace) -> bool:
    if args.yes:
        return True
    if args.json or not sys.stdin.isatty():
        sys.stderr.write(
            "Refusing unconfirmed metrics reset in non-interactive mode. Pass --yes.\n"
        )
        return False
    try:
        answer = input(f"Type '{_CONFIRM_RESET_TOKEN}' to delete local usage metrics: ").strip()
    except EOFError:
        return False
    if answer != _CONFIRM_RESET_TOKEN:
        sys.stderr.write("Metrics reset cancelled.\n")
        return False
    return True


def _run_reset(args: argparse.Namespace, values: Mapping[str, str]) -> int:
    if args.days is not None or args.all:
        sys.stderr.write("Cortex stats error: --reset cannot be combined with --days or --all.\n")
        return EXIT_INVALID_INPUT
    if not _confirm_reset(args):
        return EXIT_INVALID_INPUT
    try:
        removed = reset_metrics(environ=values)
    except MetricsReadOnlyError:
        sys.stderr.write("Cortex stats reset refused in read-only mode.\n")
        return EXIT_INVALID_INPUT
    except MetricsUnsafePathError:
        sys.stderr.write("Cortex stats reset refused on unsafe metrics path.\n")
        return EXIT_INVALID_INPUT
    except filelock.Timeout:
        sys.stderr.write("Cortex stats reset blocked by active metrics lock.\n")
        return EXIT_LOCKED
    except OSError as exc:
        sys.stderr.write(f"Cortex stats reset failed ({type(exc).__name__}).\n")
        return EXIT_ERROR
    report = StatsResetReport(removed=removed)
    if args.json:
        sys.stdout.write(report.model_dump_json(indent=2) + "\n")
    else:
        state = "removed" if removed else "absent"
        sys.stdout.write(f"Cortex local metrics reset: {state}.\n")
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "cortex stats",
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> int:
    """Run `cortex stats` and return a standard Cortex exit code."""
    args = build_parser(prog).parse_args(argv)
    values = os.environ if environ is None else environ

    if args.reset:
        return _run_reset(args, values)
    if args.yes:
        sys.stderr.write("Cortex stats error: --yes can only be used with --reset.\n")
        return EXIT_INVALID_INPUT

    try:
        loaded = load_metrics(environ=values)
    except filelock.Timeout:
        sys.stderr.write("Cortex stats blocked by active metrics lock.\n")
        return EXIT_LOCKED
    except OSError as exc:
        sys.stderr.write(f"Cortex stats read failed ({type(exc).__name__}).\n")
        return EXIT_ERROR

    if loaded.unsafe_path:
        sys.stderr.write("Cortex stats refused on unsafe metrics path.\n")
        return EXIT_INVALID_INPUT

    report = build_stats_report(
        loaded,
        days=args.days,
        all_time=bool(args.all),
        now=now,
    )
    if args.json:
        sys.stdout.write(report.model_dump_json(indent=2) + "\n")
    else:
        _render_human_report(report)
    return EXIT_OK


__all__ = [
    "DEFAULT_WINDOW_DAYS",
    "LatencySummary",
    "MAX_WINDOW_DAYS",
    "MIN_WINDOW_DAYS",
    "PRIVACY_GUARANTEE",
    "STATS_CONTRACT_VERSION",
    "SearchStats",
    "StatsReport",
    "StatsResetReport",
    "StorageSummary",
    "SyncStats",
    "WindowSummary",
    "build_parser",
    "build_stats_report",
    "main",
]
