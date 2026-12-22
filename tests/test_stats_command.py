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
"""Tests for `cortex stats` CLI reporting, validation, privacy, and hook wiring."""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import daemon_server
import indexer
import search_command
import server
import stats_command
import tool_runtime
import usage_metrics
from confluence_writer.constants import (
    EXIT_INVALID_INPUT,
    EXIT_OK,
)
from sync_contract import SyncIndexes, SyncIngestion, SyncScope, build_sync_report


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    local_app = tmp_path / "localappdata"
    local_app.mkdir(parents=True, exist_ok=True)
    return {
        "LOCALAPPDATA": str(local_app),
        "XDG_DATA_HOME": str(local_app),
    }


def test_stats_empty_store_json_and_privacy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = _isolated_env(tmp_path)
    fixed_now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)

    code = stats_command.main(["--json"], environ=env, now=fixed_now)
    captured = capsys.readouterr()

    assert code == EXIT_OK
    assert captured.err == ""
    assert str(tmp_path) not in captured.out
    payload = json.loads(captured.out)
    assert payload["contract_version"] == 1
    assert payload["operation"] == "stats"
    assert payload["privacy_guarantee"] == "local_only_no_content_no_pii"
    assert payload["window"]["days"] == 30
    assert payload["window"]["all_time"] is False
    assert payload["storage"]["exists"] is False
    assert payload["search"]["total"] == 0
    assert payload["search"]["zero_hit_rate"] is None
    assert payload["search"]["latency_ms"] == {"p50": None, "p95": None, "max": None}
    assert payload["sync"]["total"] == 0


def test_stats_aggregates_window_percentiles_and_rates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = _isolated_env(tmp_path)
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    old = now - timedelta(days=45)

    usage_metrics.record_search_event(
        surface="cli",
        mode="vector-only",
        latency_ms=500,
        hit_count=2,
        degraded=False,
        section_filtered=False,
        source_filtered=False,
        environ=env,
        now=old,
    )
    usage_metrics.record_search_event(
        surface="mcp",
        mode="hybrid",
        latency_ms=20,
        hit_count=4,
        degraded=False,
        section_filtered=True,
        source_filtered=False,
        environ=env,
        now=now - timedelta(days=1),
    )
    usage_metrics.record_search_event(
        surface="desktop",
        mode="vector-only",
        latency_ms=100,
        hit_count=0,
        degraded=True,
        section_filtered=False,
        source_filtered=True,
        environ=env,
        now=now - timedelta(hours=1),
    )
    usage_metrics.record_sync_event(
        surface="mcp",
        status="succeeded",
        latency_ms=250,
        published_files=3,
        removed_files=1,
        added_chunks=12,
        error_count=0,
        environ=env,
        now=now - timedelta(hours=2),
    )

    assert stats_command.main(["--days", "7", "--json"], environ=env, now=now) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["storage"]["records_total"] == 4
    assert payload["storage"]["records_in_window"] == 3
    search = payload["search"]
    assert search["total"] == 2
    assert search["per_week"] == 2.0
    assert search["zero_hit_count"] == 1
    assert search["zero_hit_rate"] == 0.5
    assert search["degraded_count"] == 1
    assert search["degraded_rate"] == 0.5
    assert search["section_filtered_count"] == 1
    assert search["source_filtered_count"] == 1
    assert search["avg_hits"] == 2.0
    assert search["by_surface"] == {"desktop": 1, "mcp": 1}
    assert search["by_mode"] == {"hybrid": 1, "vector-only": 1}
    lat = search["latency_ms"]
    assert lat["p50"] == 20
    assert lat["p95"] == 100
    assert lat["max"] == 100
    assert lat["p50"] <= lat["p95"] <= lat["max"]

    assert stats_command.main(["--all", "--json"], environ=env, now=now) == EXIT_OK
    all_payload = json.loads(capsys.readouterr().out)
    assert all_payload["window"]["all_time"] is True
    assert all_payload["window"]["days"] is None
    assert all_payload["search"]["total"] == 3


@pytest.mark.parametrize(
    "argv",
    [
        ["--reset", "--days", "7", "--yes"],
        ["--reset", "--all", "--yes"],
        ["--yes"],
        ["--reset", "--json"],
    ],
)
def test_stats_rejects_invalid_flag_combinations(
    argv: list[str], tmp_path: Path
) -> None:
    env = _isolated_env(tmp_path)
    assert stats_command.main(argv, environ=env) == EXIT_INVALID_INPUT


@pytest.mark.parametrize("argv", [["--days", "0"], ["--days", "3651"], ["--days", "7", "--all"]])
def test_stats_parser_rejects_out_of_range_and_mutually_exclusive(
    argv: list[str],
) -> None:
    with pytest.raises(SystemExit) as raised:
        stats_command.build_parser().parse_args(argv)
    assert raised.value.code == 2


def test_stats_reset_removes_file_idempotently(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = _isolated_env(tmp_path)
    usage_metrics.record_search_event(
        surface="cli",
        mode="vector-only",
        latency_ms=11,
        hit_count=1,
        degraded=False,
        section_filtered=False,
        source_filtered=False,
        environ=env,
    )

    assert stats_command.main(["--reset", "--yes", "--json"], environ=env) == EXIT_OK
    first = json.loads(capsys.readouterr().out)
    assert first == {"contract_version": 1, "operation": "stats_reset", "removed": True}

    assert stats_command.main(["--reset", "--yes", "--json"], environ=env) == EXIT_OK
    second = json.loads(capsys.readouterr().out)
    assert second == {"contract_version": 1, "operation": "stats_reset", "removed": False}


def test_server_and_cli_hooks_record_with_plain_list_mocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _isolated_env(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", env["LOCALAPPDATA"])
    monkeypatch.setenv("XDG_DATA_HOME", env["XDG_DATA_HOME"])

    monkeypatch.setattr(server, "_resolve_section", lambda section: (section, None))
    monkeypatch.setattr(server, "search", lambda **_kw: [])
    server.cortex_search(query="plan", source_kinds=["  "])

    mcp_report = build_sync_report(
        counters={
            "published_files": 2,
            "added_chunks": 5,
            "deleted_chunks": 0,
            "removed_files": 0,
            "skipped_files": 1,
            "empty_files": 0,
            "errors": 0,
        },
        scope=SyncScope(
            requested_section=None,
            resolved_sections=(),
            index_whole_folder=True,
            included_ingestion_documents=True,
        ),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        indexes=SyncIndexes(chroma="ok", lexical="ok"),
        errors=[],
    )
    monkeypatch.setattr(indexer, "sync_report", lambda **_kw: mcp_report)
    server.cortex_sync()

    monkeypatch.setattr(
        indexer,
        "search",
        lambda *_args, **_kw: [{"id": "1", "text": "x", "metadata": {}}],
    )
    assert search_command.emit_search("plan", None, 5, "doc") == 0

    sync_report = build_sync_report(
        counters={
            "published_files": 1,
            "added_chunks": 2,
            "deleted_chunks": 0,
            "removed_files": 0,
            "skipped_files": 0,
            "empty_files": 0,
            "errors": 0,
        },
        scope=SyncScope(
            requested_section=None,
            resolved_sections=(),
            index_whole_folder=True,
            included_ingestion_documents=True,
        ),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        indexes=SyncIndexes(chroma="ok", lexical="ok"),
        errors=[],
    )
    monkeypatch.setattr(indexer, "sync_report", lambda **_kw: sync_report)
    _report, exit_code = indexer._run_json_sync(None)
    assert exit_code == EXIT_OK

    loaded = usage_metrics.load_metrics(env)
    assert len(loaded.records) == 4
    ops = [(rec["op"], rec["surface"]) for rec in loaded.records]
    assert ops == [
        ("search", "mcp"),
        ("sync", "mcp"),
        ("search", "desktop"),
        ("sync", "desktop"),
    ]
    assert loaded.records[0]["zero_hit"] is True
    assert loaded.records[0]["source_filtered"] is False
    assert loaded.records[2]["source_filtered"] is True


@pytest.mark.asyncio
async def test_daemon_sync_lock_contention_records_locked_metric(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _isolated_env(tmp_path)
    cfg = tmp_path / "config.toml"
    cfg.write_text("schema_version = 1\n", encoding="utf-8")
    runtime = daemon_server.DaemonRuntime(
        environ=env,
        address="test-pipe",
        token="tok",
        idle_timeout_seconds=60,
        config_path=cfg,
    )
    release = threading.Event()
    entered = threading.Event()

    def blocked_run(*_args: object) -> tuple[str, str]:
        entered.set()
        release.wait(10)
        return "succeeded", "done"

    runtime._tools.updates = replace(
        server.SYNC_UPDATES,
        prepare=lambda section: tool_runtime.UpdateRequest(section, section, str(section)),
        run=blocked_run,
    )
    first = asyncio.create_task(runtime._tools.update("x"))
    assert await asyncio.to_thread(entered.wait, 5)
    monkeypatch.setattr(tool_runtime, "SYNC_ANSWER_SECONDS", 0.2)
    try:
        message = await asyncio.wait_for(runtime._tools.update("y"), 10)
    finally:
        release.set()
    await first

    assert message == server.SYNC_LOCKED_MESSAGE
    loaded = usage_metrics.load_metrics(env)
    assert len(loaded.records) == 1
    assert loaded.records[0]["op"] == "sync"
    assert loaded.records[0]["surface"] == "mcp"
    assert loaded.records[0]["status"] == "locked"


def test_stats_text_on_an_empty_store_is_one_sentence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert stats_command.main([], environ=_isolated_env(tmp_path)) == EXIT_OK

    assert capsys.readouterr().out == "No search has been recorded yet.\n"


def test_stats_text_gives_sentences(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = _isolated_env(tmp_path)
    for hits, latency in ((0, 100.0), (2, 300.0)):
        usage_metrics.record_search_event(
            surface="cli",
            mode="hybrid",
            degraded=False,
            section_filtered=False,
            source_filtered=False,
            hit_count=hits,
            latency_ms=latency,
            environ=env,
        )

    assert stats_command.main([], environ=env) == EXIT_OK

    assert capsys.readouterr().out.splitlines() == [
        "Searches in the last 30 days: 2 (0.5 per week).",
        "Searches without a result: 1 (50.0%).",
        "Answer time: 100 ms typically, 300 ms for the slow ones.",
        "Index updates in the last 30 days: 0, errors: 0.",
    ]
