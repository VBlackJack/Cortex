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
"""Tests for the local privacy-safe metrics JSONL store."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

import usage_metrics


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    local_app = tmp_path / "localappdata"
    local_app.mkdir(parents=True, exist_ok=True)
    return {
        "LOCALAPPDATA": str(local_app),
        "XDG_DATA_HOME": str(local_app),
    }


def test_absent_store_read_creates_nothing(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    data_file = usage_metrics.metrics_file_path(env)

    loaded = usage_metrics.load_metrics(env)

    assert loaded.exists is False
    assert loaded.bytes_size == 0
    assert loaded.records == ()
    assert loaded.skipped_malformed == 0
    assert loaded.unsafe_path is False
    assert not data_file.parent.exists()


def test_record_search_and_sync_use_strict_no_pii_schema(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    moment = datetime(2026, 12, 2, 14, 30, 0, tzinfo=UTC)

    assert usage_metrics.record_search_event(
        surface="mcp",
        mode="hybrid",
        latency_ms=42.7,
        hit_count=0,
        degraded=False,
        section_filtered=True,
        source_filtered=False,
        environ=env,
        now=moment,
    )
    assert usage_metrics.record_sync_event(
        surface="cli",
        status="partial",
        latency_ms=1250.2,
        published_files=4,
        removed_files=1,
        added_chunks=19,
        error_count=2,
        environ=env,
        now=moment,
    )

    data_file = usage_metrics.metrics_file_path(env)
    raw = data_file.read_text(encoding="utf-8")
    assert str(tmp_path) not in raw
    lines = raw.splitlines()
    assert len(lines) == 2

    search_rec = json.loads(lines[0])
    assert set(search_rec.keys()) == {
        "v",
        "ts",
        "op",
        "surface",
        "mode",
        "latency_ms",
        "hit_count",
        "zero_hit",
        "degraded",
        "section_filtered",
        "source_filtered",
    }
    assert search_rec["zero_hit"] is True
    assert search_rec["latency_ms"] == 43

    sync_rec = json.loads(lines[1])
    assert set(sync_rec.keys()) == {
        "v",
        "ts",
        "op",
        "surface",
        "status",
        "latency_ms",
        "published_files",
        "removed_files",
        "added_chunks",
        "error_count",
    }
    assert sync_rec["status"] == "partial"


def test_read_only_and_disabled_flags_prevent_recording(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)

    assert not usage_metrics.record_search_event(
        surface="mcp",
        mode="vector-only",
        latency_ms=10,
        hit_count=2,
        degraded=False,
        section_filtered=False,
        source_filtered=False,
        environ={**env, "CORTEX_DOCTOR_READ_ONLY": "1"},
    )
    assert not usage_metrics.record_search_event(
        surface="mcp",
        mode="vector-only",
        latency_ms=10,
        hit_count=2,
        degraded=False,
        section_filtered=False,
        source_filtered=False,
        environ={**env, "CORTEX_METRICS_DISABLED": "1"},
    )
    metrics_dir = usage_metrics.metrics_file_path(env).parent
    assert not metrics_dir.exists()


def test_disabled_flag_still_allows_read_and_reset(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    assert usage_metrics.record_search_event(
        surface="desktop",
        mode="vector-only",
        latency_ms=12,
        hit_count=3,
        degraded=False,
        section_filtered=False,
        source_filtered=False,
        environ=env,
    )

    disabled_env = {**env, "CORTEX_METRICS_DISABLED": "1"}
    loaded = usage_metrics.load_metrics(disabled_env)
    assert len(loaded.records) == 1

    assert usage_metrics.reset_metrics(disabled_env) is True
    assert not usage_metrics.metrics_file_path(env).exists()


def test_reset_refuses_doctor_read_only(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    usage_metrics.record_search_event(
        surface="cli",
        mode="vector-only",
        latency_ms=5,
        hit_count=1,
        degraded=False,
        section_filtered=False,
        source_filtered=False,
        environ=env,
    )

    with pytest.raises(usage_metrics.MetricsReadOnlyError):
        usage_metrics.reset_metrics({**env, "CORTEX_DOCTOR_READ_ONLY": "1"})


def test_malformed_and_invalid_type_records_are_skipped(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    data_file = usage_metrics.metrics_file_path(env)
    data_file.parent.mkdir(parents=True, exist_ok=True)
    valid = {
        "v": 1,
        "ts": "2026-12-02T10:00:00Z",
        "op": "search",
        "surface": "mcp",
        "mode": "vector-only",
        "latency_ms": 15,
        "hit_count": 2,
        "zero_hit": False,
        "degraded": False,
        "section_filtered": False,
        "source_filtered": False,
    }
    bad_bool_version = {**valid, "v": True}
    bad_bool_hits = {**valid, "hit_count": True}
    bad_naive_ts = {**valid, "ts": "2026-12-02T10:00:00"}
    bad_nan = (
        '{"v":1,"ts":"2026-12-02T10:00:00Z","op":"search","surface":"mcp",'
        '"mode":"vector-only","latency_ms":NaN,"hit_count":1,"zero_hit":false,'
        '"degraded":false,"section_filtered":false,"source_filtered":false}'
    )
    data_file.write_text(
        "\n".join(
            [
                "{not json",
                json.dumps(bad_bool_version),
                json.dumps(bad_bool_hits),
                json.dumps(bad_naive_ts),
                bad_nan,
                json.dumps(valid),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    loaded = usage_metrics.load_metrics(env)

    assert len(loaded.records) == 1
    assert loaded.skipped_malformed == 5


def test_rotation_shrinks_below_target_without_thrashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _isolated_env(tmp_path)
    monkeypatch.setattr(usage_metrics, "MAX_LOG_BYTES", 4096)
    monkeypatch.setattr(usage_metrics, "ROTATE_TARGET_BYTES", 1500)
    monkeypatch.setattr(usage_metrics, "ROTATE_KEEP_RECORDS", 20)

    data_file = usage_metrics.metrics_file_path(env)
    prev_size = 0
    rotated_size: int | None = None
    for index in range(30):
        assert usage_metrics.record_search_event(
            surface="mcp",
            mode="vector-only",
            latency_ms=10 + index,
            hit_count=index % 4,
            degraded=False,
            section_filtered=False,
            source_filtered=False,
            environ=env,
        )
        current_size = data_file.stat().st_size
        if current_size < prev_size:
            rotated_size = current_size
            break
        prev_size = current_size

    assert rotated_size is not None
    assert rotated_size <= 1500

    # One more event must NOT immediately trigger another rotation.
    assert usage_metrics.record_search_event(
        surface="mcp",
        mode="vector-only",
        latency_ms=99,
        hit_count=1,
        degraded=False,
        section_filtered=False,
        source_filtered=False,
        environ=env,
    )
    assert data_file.stat().st_size > rotated_size


def test_unsafe_symlink_or_directory_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _isolated_env(tmp_path)
    data_file = usage_metrics.metrics_file_path(env)
    data_file.parent.mkdir(parents=True, exist_ok=True)
    # Create an unexpected directory where usage.jsonl belongs to simulate hostile path.
    data_file.mkdir()

    assert not usage_metrics.record_search_event(
        surface="cli",
        mode="vector-only",
        latency_ms=5,
        hit_count=1,
        degraded=False,
        section_filtered=False,
        source_filtered=False,
        environ=env,
    )
    loaded = usage_metrics.load_metrics(env)
    assert loaded.unsafe_path is True
    with pytest.raises(usage_metrics.MetricsUnsafePathError):
        usage_metrics.reset_metrics(env)

    # Also test symlink/reparse detection on lock file without needing admin symlink privilege.
    data_file.rmdir()
    lock_file = data_file.with_name(usage_metrics.METRICS_LOCK_FILENAME)
    lock_file.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        usage_metrics,
        "_is_reparse_or_symlink",
        lambda path: os.path.normcase(str(path)) == os.path.normcase(str(lock_file)),
    )
    assert not usage_metrics.record_search_event(
        surface="cli",
        mode="vector-only",
        latency_ms=5,
        hit_count=1,
        degraded=False,
        section_filtered=False,
        source_filtered=False,
        environ=env,
    )
    assert usage_metrics.load_metrics(env).unsafe_path is True
