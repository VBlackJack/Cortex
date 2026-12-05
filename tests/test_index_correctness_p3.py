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
"""Index and search correctness regressions (audit pass P3, lot C2)."""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

import chunker as chunker_module
import freshness
import indexer
import sync_hash_aware
from bundle_contract import EmbeddingFingerprint, local_index_contracts
from bundle_format import is_compatible
from chunker import chunk_markdown_file
from chunker_utils import _first_timestamp, normalize_rfc3339
from config import INGESTION_DOCUMENT_SOURCE_KIND
from index_contract import ATTESTED_EQUIVALENT_FASTEMBED_MIGRATIONS, build_embedding_fingerprint
from indexer import CortexSearchError, _filter_timestamp
from ingestion.config import IngestionSettings
from ingestion.constants import DOCUMENTS_DIRECTORY_NAME, SCHEMA_VERSION
from ingestion.storage import IngestionStorage, IngestionStorageError
from sync_contract import SYNC_ERROR_SAMPLE_LIMIT, SyncError, SyncErrorLog

_MS_PER_DAY = 24 * 60 * 60 * 1_000
_UNREADABLE_FILES = SYNC_ERROR_SAMPLE_LIMIT + 5


class _EmptyCollection:
    """Chroma stand-in with no rows."""

    def get(self, **_kwargs: object) -> dict[str, list[Any]]:
        return {"ids": [], "documents": [], "metadatas": []}


def _configure_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_code: str
) -> None:
    kb = tmp_path / "kb"
    (kb / "knowledge").mkdir(parents=True)
    monkeypatch.setattr(chunker_module, "KB_PATH", str(kb))
    monkeypatch.setattr(indexer, "KB_PATH", str(kb))
    monkeypatch.setattr(indexer, "CHROMA_PATH", str(tmp_path / "chroma_db"))
    monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", False)
    monkeypatch.setattr(indexer, "INCLUDED_SECTIONS", frozenset({"knowledge"}))
    monkeypatch.setattr(indexer, "_should_sync_ingestion_documents", lambda _sec: False)
    monkeypatch.setattr(indexer, "get_client", object)
    monkeypatch.setattr(indexer, "get_collection", lambda _client=None: _EmptyCollection())
    monkeypatch.setattr(indexer, "prepare_lexical_index", lambda *_a, **_k: object())

    def fake_section(*_args: Any, errors: SyncErrorLog, **_kwargs: Any) -> dict[str, int]:
        for index in range(_UNREADABLE_FILES):
            sync_hash_aware._record_sync_error(
                errors, code="extraction_failed", phase="extract", path=f"f{index}.md"
            )
        sync_hash_aware._record_sync_error(
            errors, code=failure_code, phase="publish", path="late.md"
        )
        stats = sync_hash_aware.empty_sync_stats()
        stats["published_files"] = 1
        stats["errors"] = _UNREADABLE_FILES + 1
        return stats

    monkeypatch.setattr(indexer, "sync_section_report", fake_section)


def test_late_chroma_failure_beyond_the_sample_degrades_chroma(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_sync(tmp_path, monkeypatch, "chroma_publication_failed")

    report = indexer._sync_locked_report(verbose=False)

    assert len(report.errors) == SYNC_ERROR_SAMPLE_LIMIT
    assert report.errors_truncated is True
    assert all(error.code == "extraction_failed" for error in report.errors)
    assert report.indexes.chroma == "degraded"
    assert report.indexes.lexical == "ok"
    assert report.status == "partial"
    assert report.recommendation == "retry_sync"


def test_late_lexical_failure_beyond_the_sample_degrades_lexical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_sync(tmp_path, monkeypatch, "lexical_publication_failed")

    report = indexer._sync_locked_report(verbose=False)

    assert report.indexes.chroma == "ok"
    assert report.indexes.lexical == "degraded"
    assert report.recommendation == "repair_lexical"


def test_error_log_remembers_codes_past_the_sample_limit() -> None:
    log = SyncErrorLog()
    sync_hash_aware._record_sync_error(log, code="a", phase="p", path=None)
    for _ in range(SYNC_ERROR_SAMPLE_LIMIT):
        sync_hash_aware._record_sync_error(log, code="b", phase="p", path=None)
    sync_hash_aware._record_sync_error(log, code="late", phase="p", path=None)

    assert len(log) == SYNC_ERROR_SAMPLE_LIMIT
    assert log.seen_codes == {"a", "b", "late"}
    assert SyncError(code="a", phase="p", path=None) in log


def test_naive_frontmatter_timestamps_are_read_as_utc() -> None:
    expected = "2026-01-05T10:00:00Z"
    assert _first_timestamp({"created": "2026-01-05 10:00"}, "created") == expected
    assert _first_timestamp({"created": "2026-01-05T10:00:00"}, "created") == expected
    assert _first_timestamp({"created": datetime(2026, 1, 5, 10, 0)}, "created") == expected
    assert (
        _first_timestamp({"created": "2026-01-05T11:00:00+01:00"}, "created") == expected
    )
    assert _first_timestamp({"created": "not a date"}, "created") is None


def test_filter_normalization_still_refuses_naive_values() -> None:
    assert normalize_rfc3339("2026-01-05T10:00:00") is None
    with pytest.raises(CortexSearchError):
        _filter_timestamp("2026-01-05T10:00:00", field="occurred_at_from")


def test_date_only_upper_bound_covers_the_whole_day() -> None:
    start = _filter_timestamp("2026-08-03", field="occurred_at_from")
    end = _filter_timestamp("2026-08-03", field="occurred_at_to")
    assert start is not None and end is not None
    assert end - start == _MS_PER_DAY - 1
    exact = _filter_timestamp("2026-08-03T10:00:00Z", field="occurred_at_to")
    assert exact is not None
    assert start < exact < end
    assert _filter_timestamp("2026-08-03T00:00:00Z", field="updated_at_to") == start
    updated_end = _filter_timestamp("2026-08-03", field="updated_at_to")
    assert updated_end == end
    assert _filter_timestamp(None, field="occurred_at_to") is None


def test_bom_note_is_parsed_but_hashes_use_raw_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb = tmp_path / "kb"
    (kb / "knowledge").mkdir(parents=True)
    monkeypatch.setattr(chunker_module, "KB_PATH", str(kb))
    body = "---\ntitle: Quarterly Plan\n---\n" + "Body sentence for the plan. " * 5
    plain = kb / "knowledge" / "plain.md"
    bom = kb / "knowledge" / "bom.md"
    plain.write_bytes(body.encode("utf-8"))
    bom.write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))

    result = chunk_markdown_file(bom)

    assert result.status == "ok"
    first = result.chunks[0]
    assert first["metadata"]["title"] == "Quarterly Plan"
    assert "title:" not in first["text"]
    raw_hash = hashlib.sha256(bom.read_bytes()).hexdigest()
    assert raw_hash in first["id"]
    assert raw_hash != hashlib.sha256(plain.read_bytes()).hexdigest()


def test_freshness_reads_the_pointer_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = IngestionSettings(data_root=tmp_path / "ingestion")
    storage = IngestionStorage(
        settings.data_root,
        INGESTION_DOCUMENT_SOURCE_KIND,
        settings.retention_generations,
    )
    generation_id = "generation-a"
    (storage.generation_path(generation_id) / DOCUMENTS_DIRECTORY_NAME).mkdir(parents=True)
    storage.current_pointer_path.write_text(
        f'{{"schema_version": {SCHEMA_VERSION}, "generation_id": "{generation_id}"}}\n',
        encoding="utf-8",
    )
    loaded: list[str] = []

    def load_manifest(_self: IngestionStorage, requested: str) -> None:
        loaded.append(requested)
        raise IngestionStorageError("manifest unavailable")

    def forbidden(_self: IngestionStorage) -> None:
        raise AssertionError("the pointer must not be read a second time")

    monkeypatch.setattr(IngestionStorage, "load_manifest", load_manifest)
    monkeypatch.setattr(IngestionStorage, "load_current_manifest", forbidden)

    report = freshness.cortex_ingestion_index_freshness_report(
        _EmptyCollection(),
        settings.data_root,
        retention_generations=settings.retention_generations,
        include_entries=False,
    )

    assert loaded == [generation_id]
    assert report["status"] == "error"


_STORED = "0.8.0"
_RUNTIME = "0.9.1"


def _fingerprint(fastembed_version: str, **overrides: str) -> EmbeddingFingerprint:
    values = {**build_embedding_fingerprint(fastembed_version), **overrides}
    return EmbeddingFingerprint.model_validate(values)


def test_attested_migration_is_accepted_only_stored_to_runtime() -> None:
    assert (_STORED, _RUNTIME) in ATTESTED_EQUIVALENT_FASTEMBED_MIGRATIONS
    contracts = local_index_contracts()
    assert is_compatible(contracts, _fingerprint(_STORED), _RUNTIME)
    assert is_compatible(contracts, _fingerprint(_RUNTIME), _RUNTIME)
    assert not is_compatible(contracts, _fingerprint(_RUNTIME), _STORED)


def test_attested_migration_still_compares_every_other_field() -> None:
    contracts = local_index_contracts()
    assert not is_compatible(contracts, _fingerprint(_STORED, pooling="cls"), _RUNTIME)
    assert not is_compatible(
        contracts, _fingerprint(_STORED, embedding_model="other/model"), _RUNTIME
    )
    assert not is_compatible(contracts, _fingerprint("0.7.0"), _RUNTIME)
