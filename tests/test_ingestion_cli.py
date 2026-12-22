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
"""Installed console routing tests for generic ingestion commands."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path

import pytest

import cli
import ingestion.cli as ingestion_cli
from confluence_writer.cli import _sync_result_exit_code
from confluence_writer.constants import EXIT_LOCKED
from ingestion.config import IngestionSettings
from ingestion.constants import ACTION_LOCKED, ERROR_LOCKED, SCHEMA_VERSION
from ingestion.locking import source_sync_lock
from ingestion.models import GenerationAttempt, HealthCounts, HealthStatus, SourceHealth
from ingestion.storage import IngestionStorage


def test_root_cli_routes_ingestion_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[str] = []

    def run(arguments: list[str]) -> int:
        received.extend(arguments)
        return 7

    monkeypatch.setattr(ingestion_cli, "main", run)

    assert cli.main(["ingestion", "status", "fixture-source"]) == 7
    assert received == ["status", "fixture-source"]


def test_confluence_source_alias_resolves_to_canonical_document_health() -> None:
    assert ingestion_cli._canonical_source_kind("doc") == "doc"
    assert ingestion_cli._canonical_source_kind("confluence") == "doc"
    assert ingestion_cli._canonical_source_kind("CONFLUENCE") == "doc"


def test_unknown_source_kind_is_rejected_before_storage_lookup() -> None:
    with pytest.raises(argparse.ArgumentTypeError, match="unsupported source kind"):
        ingestion_cli._canonical_source_kind("typo")


def test_a_locked_collection_reports_without_overwriting_the_running_one(
    tmp_path: Path,
) -> None:
    settings = IngestionSettings.model_validate(
        {"data_root": tmp_path / "state", "lock_timeout_seconds": 0.0}
    )
    storage = IngestionStorage(settings.data_root, "doc", 2)
    succeeded_at = datetime(2026, 1, 1, tzinfo=UTC)
    observed_at = datetime(2026, 1, 2, tzinfo=UTC)
    storage.write_health(
        SourceHealth(
            schema_version=SCHEMA_VERSION,
            source_kind="doc",
            last_attempt_at=succeeded_at,
            last_success_at=succeeded_at,
            remote_cursor=None,
            auth_expires_at=None,
            status=HealthStatus.OK,
            error_code=None,
            action_required=None,
            counts=HealthCounts(),
            selection_fingerprint="a" * 64,
        )
    )
    before = storage.health_path.read_bytes()

    def collect(_secret: object) -> GenerationAttempt:
        raise AssertionError("a locked collection must not collect")

    with source_sync_lock(storage, timeout_seconds=0.0):
        result = ingestion_cli.execute_scheduled_attempt(
            storage, settings, collect, now=observed_at, force=True
        )

    assert result is not None
    assert result.published is False
    assert result.health.status is HealthStatus.ERROR
    assert result.health.error_code == ERROR_LOCKED
    assert result.health.action_required == ACTION_LOCKED
    assert result.health.last_attempt_at == observed_at
    assert result.health.last_success_at == succeeded_at
    assert result.health.selection_fingerprint == "a" * 64
    assert _sync_result_exit_code(result) == EXIT_LOCKED
    assert storage.health_path.read_bytes() == before
