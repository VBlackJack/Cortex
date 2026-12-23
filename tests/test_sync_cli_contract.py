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
"""Machine-facing sync CLI contract tests for Companion consumers."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import get_args

import pytest

import cortex_logging
import indexer
from confluence_writer.constants import (
    EXIT_ERROR,
    EXIT_INVALID_INPUT,
    EXIT_LOCKED,
    EXIT_OK,
)
from confluence_writer.progress import PROGRESS_PREFIX
from embedding_fingerprint import EmbeddingFingerprintMismatchError
from ingestion.config import IngestionConfigError
from ingestion.locking import IngestionLockedError
from ingestion.storage import IngestionStorageError
from sync_contract import (
    SYNC_RECOMMENDATION_ADVICE,
    SyncError,
    SyncIndexes,
    SyncIngestion,
    SyncRecommendation,
    SyncReport,
    SyncScope,
    build_sync_failure_report,
    build_sync_report,
    classify_sync_error,
)
from user_config import CortexConfigError
from write_lock import CortexWriteLockedError

SUBPROCESS_TIMEOUT_SECONDS = 120


@pytest.fixture(autouse=True)
def _disable_logging_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cortex_logging.configure_logging", lambda **_kwargs: None)


def _report(
    *,
    counters: dict[str, int] | None = None,
    indexes: SyncIndexes | None = None,
    errors: list[SyncError] | None = None,
) -> SyncReport:
    return build_sync_report(
        counters=(
            {
                "published_files": 0,
                "added_chunks": 0,
                "deleted_chunks": 0,
                "removed_files": 0,
                "skipped_files": 0,
                "empty_files": 0,
                "errors": 0,
            }
            if counters is None
            else counters
        ),
        scope=SyncScope(
            requested_section=None,
            resolved_sections=("knowledge",),
            index_whole_folder=False,
            included_ingestion_documents=False,
        ),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        indexes=SyncIndexes(chroma="ok", lexical="ok") if indexes is None else indexes,
        errors=[] if errors is None else errors,
    )


def test_sync_contract_import_survives_invalid_user_configuration(tmp_path: Path) -> None:
    appdata = tmp_path / "appdata"
    config_path = appdata / "Cortex" / "config.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("this is not valid TOML [\n", encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(appdata)}

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sync_contract; print(sync_contract.SYNC_CLI_CONTRACT_VERSION)",
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == "1\n"
    assert completed.stderr == ""


def test_json_stdout_is_exactly_one_document(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report = _report()
    monkeypatch.setattr(indexer, "sync_report", lambda **_kwargs: report)

    assert indexer.main(["--json"]) == EXIT_OK
    captured = capsys.readouterr()

    assert json.loads(captured.out)["status"] == "succeeded"
    assert captured.out == report.model_dump_json(indent=2) + "\n"
    assert captured.out.count("\n") == report.model_dump_json(indent=2).count("\n") + 1


def test_json_search_is_refused_before_search(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        indexer,
        "search",
        lambda *_args, **_kwargs: pytest.fail("JSON search must be refused"),
    )

    assert indexer.main(["--json", "--search", "x"]) == EXIT_INVALID_INPUT
    payload = json.loads(capsys.readouterr().out)

    assert payload["status"] == "failed"
    assert payload["errors"][0]["code"] == "invalid_arguments"


def test_unknown_section_is_rejected_before_index_mutation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", False)
    monkeypatch.setattr(indexer, "INCLUDED_SECTIONS", frozenset({"knowledge"}))
    monkeypatch.setattr(
        indexer,
        "ensure_index_location",
        lambda *_args: pytest.fail("invalid section must not open or migrate an index"),
    )

    assert indexer.main(["unknown", "--json"]) == EXIT_INVALID_INPUT
    payload = json.loads(capsys.readouterr().out)

    assert payload["status"] == "failed"
    assert payload["changed"] is False
    assert payload["errors"][0]["code"] == "invalid_section"


def test_chroma_lock_contention_is_locked_without_mutation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class RefusedLock:
        def __enter__(self) -> None:
            raise CortexWriteLockedError("busy")

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", False)
    monkeypatch.setattr(indexer, "INCLUDED_SECTIONS", frozenset({"knowledge"}))
    monkeypatch.setattr(indexer, "ensure_index_location", lambda *_args: None)
    monkeypatch.setattr(indexer, "chroma_write_lock", RefusedLock)
    monkeypatch.setattr(
        indexer,
        "get_client",
        lambda: pytest.fail("lock contention must stop before index mutation"),
    )

    assert indexer.main(["knowledge", "--json"]) == EXIT_LOCKED
    payload = json.loads(capsys.readouterr().out)

    assert payload["status"] == "locked"
    assert payload["changed"] is False
    assert payload["errors"][0]["code"] == "lock_unavailable"


def test_unexpected_exception_is_failed_without_traceback_on_stdout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_sync(**_kwargs: object) -> SyncReport:
        raise RuntimeError("boom")

    monkeypatch.setattr(indexer, "sync_report", fail_sync)

    assert indexer.main(["--json"]) == EXIT_ERROR
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert payload["status"] == "failed"
    assert payload["errors"][0]["code"] == "unexpected_error"
    assert "Traceback" not in captured.out
    assert "RuntimeError" not in captured.out


def test_no_change_sync_is_successful(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(indexer, "sync_report", lambda **_kwargs: _report())

    assert indexer.main(["--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)

    assert payload["status"] == "succeeded"
    assert payload["changed"] is False


def test_lexical_preparation_failure_after_chroma_success_is_partial(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = SyncError(
        code="lexical_preparation_failed",
        phase="prepare_lexical",
        path="lexical.db",
    )
    report = _report(
        counters={
            "published_files": 1,
            "added_chunks": 2,
            "deleted_chunks": 0,
            "removed_files": 0,
            "skipped_files": 0,
            "empty_files": 0,
            "errors": 1,
        },
        indexes=SyncIndexes(chroma="ok", lexical="failed"),
        errors=[error],
    )
    monkeypatch.setattr(indexer, "sync_report", lambda **_kwargs: report)

    assert indexer.main(["--json"]) == EXIT_ERROR
    payload = json.loads(capsys.readouterr().out)

    assert payload["status"] == "partial"
    assert payload["indexes"] == {"chroma": "ok", "lexical": "failed"}
    assert payload["recommendation"] == "repair_lexical"


def test_error_samples_are_truncated_without_truncating_exact_counter() -> None:
    errors = [
        SyncError(code="extraction_failed", phase="extract", path=str(index))
        for index in range(51)
    ]
    report = _report(
        counters={
            "published_files": 0,
            "added_chunks": 0,
            "deleted_chunks": 0,
            "removed_files": 0,
            "skipped_files": 0,
            "empty_files": 0,
            "errors": len(errors),
        },
        indexes=SyncIndexes(chroma="ok", lexical="ok"),
        errors=errors,
    )

    assert len(report.errors) == 50
    assert report.errors_truncated is True
    assert report.counters.errors == 51
    assert report.status == "partial"
    assert report.recommendation == "check_sources"


_NO_MUTATION_ONE_ERROR = {
    "published_files": 0,
    "added_chunks": 0,
    "deleted_chunks": 0,
    "removed_files": 0,
    "skipped_files": 3,
    "empty_files": 0,
    "errors": 1,
}


def test_unreadable_source_in_steady_state_is_partial_with_healthy_chroma(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    error = SyncError(code="extraction_failed", phase="extract", path="knowledge/bad.pdf")
    report = indexer._build_sync_report(
        section=None,
        section_names=["knowledge"],
        should_sync_documents=False,
        stats=dict(_NO_MUTATION_ONE_ERROR),
        errors=[error],
        lexical_prepared=True,
        indexed_generation_id=None,
    )
    monkeypatch.setattr(indexer, "sync_report", lambda **_kwargs: report)

    assert indexer.main(["--json"]) == EXIT_ERROR
    payload = json.loads(capsys.readouterr().out)

    assert payload["status"] == "partial"
    assert payload["indexes"] == {"chroma": "ok", "lexical": "ok"}
    assert payload["recommendation"] == "check_sources"
    assert payload["errors"] == [
        {"code": "extraction_failed", "phase": "extract", "path": "knowledge/bad.pdf"}
    ]


def test_source_error_mixed_with_index_error_stays_failed() -> None:
    errors = [
        SyncError(code="extraction_failed", phase="extract", path="knowledge/bad.pdf"),
        SyncError(code="chroma_publication_failed", phase="publish_chroma", path="k/a.md"),
    ]
    report = indexer._build_sync_report(
        section=None,
        section_names=["knowledge"],
        should_sync_documents=False,
        stats={**_NO_MUTATION_ONE_ERROR, "errors": 2},
        errors=errors,
        lexical_prepared=True,
        indexed_generation_id=None,
    )

    assert report.status == "failed"
    assert report.indexes.chroma == "failed"
    assert report.recommendation == "retry_sync"


_SECTION_MISSING = SyncError(code="section_unavailable", phase="validate", path="kb/gone")
_SOURCE_UNREADABLE = SyncError(code="extraction_failed", phase="extract", path="kb/bad.pdf")
_CHROMA_REJECTED = SyncError(code="chroma_publication_failed", phase="publish_chroma", path="a")
_LEXICAL_REJECTED = SyncError(code="lexical_publication_failed", phase="publish_lexical", path="a")
_ONE_PUBLISHED = {**_NO_MUTATION_ONE_ERROR, "published_files": 1, "added_chunks": 2}


def _built_report(errors: list[SyncError], stats: dict[str, int]) -> SyncReport:
    return indexer._build_sync_report(
        section=None,
        section_names=["knowledge", "gone"],
        should_sync_documents=False,
        stats={**stats, "errors": len(errors)},
        errors=errors,
        lexical_prepared=True,
        indexed_generation_id=None,
    )


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("extraction_failed", "source"),
        ("section_unavailable", "configuration"),
        ("vault_unavailable", "configuration"),
        ("invalid_section", "configuration"),
        ("invalid_configuration", "configuration"),
        ("chroma_publication_failed", "index"),
        ("inconsistent_generation", "index"),
        ("lexical_preparation_failed", "index"),
        ("lexical_publication_failed", "index"),
        ("a_code_no_release_has_emitted", "index"),
    ],
)
def test_sync_error_codes_have_one_kind(code: str, kind: str) -> None:
    assert classify_sync_error(code) == kind


@pytest.mark.parametrize("stats", [_NO_MUTATION_ONE_ERROR, _ONE_PUBLISHED])
def test_missing_section_root_is_partial_with_healthy_indexes(stats: dict[str, int]) -> None:
    report = _built_report([_SECTION_MISSING], stats)

    assert report.status == "partial"
    assert report.indexes == SyncIndexes(chroma="ok", lexical="ok")
    assert report.recommendation == "fix_configuration"
    assert indexer._sync_report_exit_code(report) == EXIT_ERROR


def test_missing_vault_is_partial_with_fix_configuration() -> None:
    vault_missing = SyncError(code="vault_unavailable", phase="validate", path="kb")
    report = _built_report([vault_missing], _NO_MUTATION_ONE_ERROR)

    assert report.status == "partial"
    assert report.indexes == SyncIndexes(chroma="ok", lexical="ok")
    assert report.recommendation == "fix_configuration"


def test_configuration_error_outranks_source_error() -> None:
    report = _built_report([_SOURCE_UNREADABLE, _SECTION_MISSING], _ONE_PUBLISHED)

    assert report.status == "partial"
    assert report.indexes == SyncIndexes(chroma="ok", lexical="ok")
    assert report.recommendation == "fix_configuration"


@pytest.mark.parametrize(
    ("stats", "status", "chroma"),
    [(_NO_MUTATION_ONE_ERROR, "failed", "failed"), (_ONE_PUBLISHED, "partial", "degraded")],
)
def test_index_error_outranks_configuration_and_source_errors(
    stats: dict[str, int], status: str, chroma: str
) -> None:
    report = _built_report([_SOURCE_UNREADABLE, _SECTION_MISSING, _CHROMA_REJECTED], stats)

    assert report.status == status
    assert report.indexes.chroma == chroma
    assert report.recommendation == "retry_sync"


def test_lexical_error_outranks_configuration_error() -> None:
    report = _built_report([_SECTION_MISSING, _LEXICAL_REJECTED], _ONE_PUBLISHED)

    assert report.status == "partial"
    assert report.indexes == SyncIndexes(chroma="ok", lexical="degraded")
    assert report.recommendation == "repair_lexical"


def test_invalid_configuration_keeps_the_invalid_input_exit_code() -> None:
    invalid = SyncError(code="invalid_configuration", phase="validate", path=None)
    report = _built_report([invalid], _ONE_PUBLISHED)

    assert report.status == "partial"
    assert report.recommendation == "fix_configuration"
    assert indexer._sync_report_exit_code(report) == EXIT_INVALID_INPUT


def test_every_recommendation_has_one_human_sentence() -> None:
    assert set(SYNC_RECOMMENDATION_ADVICE) == set(get_args(SyncRecommendation))


def test_human_sync_prints_the_next_step_after_the_problems(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report = _built_report([_SECTION_MISSING], _NO_MUTATION_ONE_ERROR)
    monkeypatch.setattr(indexer, "sync_report", lambda **_kwargs: report)

    assert indexer.main([]) == EXIT_ERROR
    captured = capsys.readouterr()

    advice = SYNC_RECOMMENDATION_ADVICE["fix_configuration"]
    assert f"\nNext: {advice[0].lower()}{advice[1:]}\n" in captured.out
    assert captured.err == ""


def test_human_sync_prints_no_recommendation_after_success(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report = _report(counters={**_NO_MUTATION_ONE_ERROR, "errors": 0})
    monkeypatch.setattr(indexer, "sync_report", lambda **_kwargs: report)

    assert indexer.main([]) == EXIT_OK
    captured = capsys.readouterr()
    assert "Next:" not in captured.out + captured.err


def test_human_sync_writes_its_result_on_stdout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[tuple[str | None, bool]] = []

    def successful_sync(
        *,
        section: str | None,
        verbose: bool,
        progress: Callable[[int, int], None],
    ) -> SyncReport:
        calls.append((section, verbose))
        progress(0, 0)
        return _report()

    monkeypatch.setattr(indexer, "sync_report", successful_sync)

    assert indexer.main([]) == EXIT_OK
    captured = capsys.readouterr()

    assert captured.out.startswith("No Markdown or PDF document was found")
    assert captured.err == ""
    assert calls == [(None, True)]


def test_search_main_renders_hits_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hits = [
        {
            "text": "alpha body",
            "metadata": {"title": "Alpha", "section": "knowledge", "header": "Intro"},
            "distance": 0.25,
        }
    ]
    calls: list[tuple[str, str | None, int]] = []

    def fake_search(
        query: str,
        *,
        section: str | None,
        top_k: int,
        source_kinds: list[str] | None = None,
        retrieval_mode: str = "hybrid",
    ) -> list[dict[str, object]]:
        assert source_kinds is None
        assert retrieval_mode == "hybrid"
        calls.append((query, section, top_k))
        return hits

    monkeypatch.setattr(indexer, "warmup_reranker", lambda: None)
    monkeypatch.setattr(indexer, "search", fake_search)
    monkeypatch.setattr(indexer, "INCLUDED_SECTIONS", frozenset({"knowledge"}))
    monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", False)
    monkeypatch.setattr(indexer, "_cli_index_empty", lambda _hits: False)
    monkeypatch.setattr(indexer, "_cli_search_notices", lambda _hits, _section: ([], ""))

    assert (
        indexer.search_main(["alpha", "--section", "knowledge", "--top-k", "3"])
        == EXIT_OK
    )
    rendered = capsys.readouterr().out

    assert calls == [("alpha", "knowledge", 3)]
    assert rendered == '1 result for "alpha"\n\n1. Alpha\n   Intro\n   alpha body\n'


def test_human_sync_exit_code_reports_partial_failures(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report = _report(
        counters={
            "published_files": 1,
            "added_chunks": 2,
            "deleted_chunks": 0,
            "removed_files": 0,
            "skipped_files": 0,
            "empty_files": 0,
            "errors": 1,
        },
        indexes=SyncIndexes(chroma="ok", lexical="failed"),
        errors=[
            SyncError(
                code="lexical_publication_failed",
                phase="publish_lexical",
                path="knowledge/note.md",
            )
        ],
    )
    monkeypatch.setattr(indexer, "sync_report", lambda **_kwargs: report)

    assert indexer.main([]) == EXIT_ERROR
    assert capsys.readouterr().out.startswith("Updated 1 file, ")


def test_human_sync_exit_code_reports_invalid_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = build_sync_failure_report(
        requested_section="nope",
        index_whole_folder=False,
        included_ingestion_documents=False,
        error=SyncError(code="invalid_section", phase="validate", path="nope"),
        status="failed",
        recommendation="none",
    )
    monkeypatch.setattr(indexer, "sync_report", lambda **_kwargs: report)

    assert indexer.main(["nope"]) == EXIT_INVALID_INPUT


def test_json_sync_emits_indexation_progress_on_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_sync_report(
        *,
        section: str | None,
        verbose: bool,
        progress: Callable[[int, int], None],
    ) -> SyncReport:
        progress(0, 2)
        progress(2, 2)
        return _report()

    monkeypatch.setattr(indexer, "sync_report", fake_sync_report)

    assert indexer.main(["--json"]) == EXIT_OK
    captured = capsys.readouterr()
    records = [
        json.loads(line.removeprefix(PROGRESS_PREFIX))
        for line in captured.err.splitlines()
        if line.startswith(PROGRESS_PREFIX)
    ]

    assert records == [
        {"contract_version": 1, "current": 0, "phase": "indexation", "total": 2},
        {"contract_version": 1, "current": 2, "phase": "indexation", "total": 2},
    ]
    assert json.loads(captured.out)["status"] == "succeeded"


def test_human_sync_logs_coarse_progress_without_machine_lines(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fake_sync_report(
        *,
        section: str | None,
        verbose: bool,
        progress: Callable[[int, int], None],
    ) -> SyncReport:
        for done in range(21):
            progress(done, 20)
        return _report()

    monkeypatch.setattr(indexer, "sync_report", fake_sync_report)

    with caplog.at_level(logging.INFO):
        assert indexer.main([]) == EXIT_OK
    captured = capsys.readouterr()
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("indexing_progress")
    ]

    assert PROGRESS_PREFIX not in captured.err
    assert messages == [
        f"indexing_progress files={done}/20" for done in range(0, 21, 2)
    ]


@pytest.mark.parametrize(
    ("error_factory", "expected_code", "expected_error"),
    [
        pytest.param(
            lambda: CortexConfigError("bad config"),
            EXIT_INVALID_INPUT,
            "invalid_configuration",
            id="cortex-config",
        ),
        pytest.param(
            lambda: IngestionConfigError("bad ingestion config"),
            EXIT_INVALID_INPUT,
            "invalid_configuration",
            id="ingestion-config",
        ),
        pytest.param(
            lambda: EmbeddingFingerprintMismatchError(
                {"embedding_model": "runtime"},
                {"embedding_model": "stored"},
            ),
            EXIT_INVALID_INPUT,
            "incompatible_index",
            id="embedding-fingerprint",
        ),
        pytest.param(
            lambda: IngestionLockedError("busy"),
            EXIT_LOCKED,
            "lock_unavailable",
            id="ingestion-lock",
        ),
        pytest.param(
            lambda: IngestionStorageError("bad generation"),
            EXIT_ERROR,
            "inconsistent_generation",
            id="ingestion-storage",
        ),
    ],
)
def test_json_exception_funnel_maps_known_failures(
    error_factory: Callable[[], Exception],
    expected_code: int,
    expected_error: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_sync(**_kwargs: object) -> SyncReport:
        raise error_factory()

    monkeypatch.setattr(indexer, "sync_report", fail_sync)

    assert indexer.main(["--json"]) == expected_code
    payload = json.loads(capsys.readouterr().out)

    assert payload["errors"][0]["code"] == expected_error
    assert payload["changed"] is False


_RETRY_NEXT = SYNC_RECOMMENDATION_ADVICE["retry_sync"]
_NEXT_RETRY_LINE = f"Next: {_RETRY_NEXT[0].lower()}{_RETRY_NEXT[1:]}\n"


@pytest.mark.parametrize(
    ("error", "expected_code", "expected"),
    [
        pytest.param(
            CortexWriteLockedError("index busy"),
            EXIT_LOCKED,
            "Another update or a Confluence download is running (Cortex Companion, a "
            "scheduled update or an AI tool). Nothing was changed.\n"
            "Next: run cortex sync again in a few minutes\n",
            id="write-lock",
        ),
        pytest.param(
            CortexConfigError("bad config"),
            EXIT_INVALID_INPUT,
            "The index was not updated: bad config\n",
            id="config",
        ),
        pytest.param(
            IngestionStorageError("bad generation"),
            EXIT_ERROR,
            "The index was not updated: bad generation\n" + _NEXT_RETRY_LINE,
            id="storage",
        ),
        pytest.param(
            RuntimeError("boom"),
            EXIT_ERROR,
            "The index was not updated: it stopped on an unexpected error. "
            "The details are in the Cortex log.\n" + _NEXT_RETRY_LINE + "Details: {log}\n",
            id="unexpected",
        ),
    ],
)
def test_human_sync_shares_the_exception_funnel(
    error: Exception,
    expected_code: int,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_sync(**_kwargs: object) -> SyncReport:
        raise error

    monkeypatch.setattr(indexer, "sync_report", fail_sync)

    assert indexer.main([]) == expected_code
    captured = capsys.readouterr()

    log = Path(cortex_logging.CORTEX_LOG_DIR) / cortex_logging.LOG_FILE_NAME
    assert captured.out == ""
    assert captured.err == expected.replace("{log}", str(log))


def test_mcp_sync_survives_ingestion_lock_contention(monkeypatch: pytest.MonkeyPatch) -> None:
    import server

    monkeypatch.setattr(server, "_resolve_section", lambda section: (section, None))

    def locked_sync(*_args: object, **_kwargs: object) -> object:
        raise IngestionLockedError("busy")

    monkeypatch.setattr(indexer, "sync_report", locked_sync)

    assert server.cortex_sync() == server.SYNC_LOCKED_MESSAGE
