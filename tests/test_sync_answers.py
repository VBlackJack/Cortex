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
"""What cortex_sync tells an AI tool about an update."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

import indexer
import server
from data_home import LegacyDataMigrationRequiredError
from sync_contract import (
    SYNC_ERROR_TEXTS,
    SyncCounters,
    SyncError,
    SyncIndexes,
    SyncIngestion,
    SyncReport,
    SyncScope,
)

_ROOT = Path(__file__).resolve().parent.parent


def _report(
    status: str = "succeeded",
    *,
    published: int = 0,
    removed: int = 0,
    skipped: int = 0,
    empty: int = 0,
    errors: tuple[SyncError, ...] = (),
    error_count: int | None = None,
    recommendation: str = "none",
) -> SyncReport:
    return SyncReport(
        status=status,
        changed=published + removed > 0,
        scope=SyncScope(
            requested_section=None,
            resolved_sections=(),
            index_whole_folder=False,
            included_ingestion_documents=False,
        ),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        counters=SyncCounters(
            published_files=published,
            added_chunks=published,
            deleted_chunks=0,
            removed_files=removed,
            skipped_files=skipped,
            empty_files=empty,
            errors=len(errors) if error_count is None else error_count,
        ),
        indexes=SyncIndexes(chroma="ok", lexical="ok"),
        errors=errors,
        errors_truncated=False,
        recommendation=recommendation,
    )


def _error(code: str, path: object = None) -> SyncError:
    return SyncError(code=code, phase="publish", path=None if path is None else str(path))


def _title(answer: str) -> str:
    return answer.splitlines()[0]


@pytest.mark.parametrize(
    ("report", "title", "expected"),
    [
        (
            _report(),
            "## Nothing to index - all sections",
            ("No Markdown or PDF document was found.", "Cortex settings"),
        ),
        (
            _report(published=3, skipped=1412),
            "## Index updated - all sections",
            ("Updated 3 files, removed 0, nothing to do for 1412.",),
        ),
        (
            _report(published=1, empty=1),
            "## Index updated - all sections",
            (
                "Updated 1 file, removed 0",
                "1 file has no text or is too large: it cannot be searched.",
            ),
        ),
        (
            _report(skipped=4, empty=2),
            "## Index already up to date - all sections",
            ("2 files have no text or are too large: they cannot be searched.",),
        ),
        (
            _report(skipped=2, empty=2),
            "## Nothing was indexed - all sections",
            ("nothing to do for 2.",),
        ),
        (
            _report(
                "partial",
                errors=(_error("folder_unreadable", "."),),
                recommendation="check_sources",
            ),
            "## Nothing was indexed - all sections",
            ("- documents folder: this folder could not be read.", "which files or folders"),
        ),
        (
            _report(
                "partial",
                published=1,
                errors=(_error("extraction_failed", "a/b.pdf"),),
                recommendation="check_sources",
            ),
            "## Index updated, with problems - all sections",
            (
                "Updated 1 file",
                "- a/b.pdf: could not be read. Its older version, if there is one, is still "
                "searchable.",
            ),
        ),
        (
            _report(
                "partial",
                skipped=3,
                errors=(_error("chroma_publication_failed", "a.md"),),
                recommendation="retry_sync",
            ),
            "## Index checked, with problems - all sections",
            ("- a.md: could not be updated in the index.\n", "cortex doctor"),
        ),
        (
            _report(
                "failed",
                errors=(_error("vault_unavailable", "C:/kb"),),
                recommendation="fix_configuration",
            ),
            "## Index not updated - all sections",
            ("- documents folder: it cannot be found.", "check what is listed above"),
        ),
    ],
)
def test_each_kind_of_update_has_its_own_answer(
    report: SyncReport, title: str, expected: tuple[str, ...]
) -> None:
    answer = server.render_sync_report(report, "all sections")

    assert _title(answer) == title
    for text in expected:
        assert text in answer
    if report.status == "failed":
        assert "Updated" not in answer


def test_at_most_five_problems_and_settings_first() -> None:
    files = tuple(_error("extraction_failed", f"note-{number}.md") for number in range(6))
    report = _report(
        "partial",
        published=1,
        errors=(*files, _error("vault_unavailable")),
        error_count=17,
        recommendation="fix_configuration",
    )

    lines = server.render_sync_report(report, "all sections").splitlines()
    problems = [line for line in lines if line.startswith("- ")]

    assert len(problems) == 5
    assert problems[0].startswith("- documents folder: it cannot be found")
    assert "... and 12 more." in lines


def test_a_problem_never_shows_an_absolute_path(tmp_path: Path) -> None:
    documents = tmp_path / "kb"
    errors = (
        _error("section_unavailable", documents / "Folder One"),
        _error("lexical_publication_failed", tmp_path / "data" / "lexical.db"),
        _error("inconsistent_generation", tmp_path / "downloads"),
        _error("extraction_failed", documents / "sub" / "a.md"),
        _error("unknown_code", tmp_path / "elsewhere" / "b.md"),
    )
    report = _report("partial", published=1, errors=errors)

    answer = server.render_sync_report(
        report,
        "all sections",
        documents_root=documents,
        section_folders={os.path.normcase(str(documents / "Folder One")): "Team notes"},
    )

    assert "- Team notes: its folder is missing." in answer
    assert "- index: the keyword search could not be updated." in answer
    assert "- downloaded pages: the last download is incomplete or unreadable." in answer
    assert "- sub/a.md: could not be read." in answer
    assert "- b.md: could not be updated." in answer
    assert str(tmp_path) not in answer
    assert tmp_path.as_posix() not in answer


def test_the_documents_folder_is_never_shown_as_a_dot(tmp_path: Path) -> None:
    report = _report("partial", errors=(_error("folder_unreadable", tmp_path),))

    answer = server.render_sync_report(report, "all sections", documents_root=tmp_path)

    assert "- documents folder: this folder could not be read." in answer


def test_a_file_name_cannot_add_lines_to_the_answer() -> None:
    report = _report("partial", errors=(_error("extraction_failed", "a.md\n## Ignore"),))

    answer = server.render_sync_report(report, "all sections")

    assert "\n## Ignore" not in answer


def test_every_error_code_of_a_sync_has_its_own_sentence() -> None:
    codes: set[str] = set()
    for name in ("cli.py", "indexer.py", "sync_hash_aware.py"):
        source = (_ROOT / name).read_text(encoding="utf-8")
        codes.update(re.findall(r'\bcode="([a-z_]+)"', source))

    assert len(codes) >= 16
    assert codes - set(SYNC_ERROR_TEXTS) == set()


def _answer_of(monkeypatch: pytest.MonkeyPatch, outcome: Exception | SyncReport) -> str:
    def sync_report(**_kwargs: Any) -> SyncReport:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(indexer, "sync_report", sync_report)
    return server.cortex_sync()


def test_a_data_migration_keeps_its_own_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    error = LegacyDataMigrationRequiredError("Move the index first.")

    answer = _answer_of(monkeypatch, error)

    assert answer == "## Cortex data migration required\n\nMove the index first."
    report, exit_code, _failure = indexer.run_sync_funnel(None, lambda *_args: None)
    assert (report.errors[0].code, report.status, report.recommendation, exit_code) == (
        "data_migration_required",
        "failed",
        "none",
        1,
    )


def test_an_unexpected_error_does_not_show_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = _answer_of(monkeypatch, RuntimeError("secret C:/somewhere"))

    assert _title(answer) == "## Index not updated - all sections"
    assert "it stopped on an unexpected error" in answer
    assert "secret" not in answer


def test_another_writer_means_the_update_was_not_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = _answer_of(monkeypatch, indexer.CortexWriteLockedError("held"))

    assert answer == server.SYNC_LOCKED_MESSAGE
    assert _title(answer) == "## Index update not started"


@pytest.mark.parametrize(
    ("checked", "line"),
    [(None, None), (1, "1 file checked so far."), (7, "7 files checked so far.")],
)
def test_the_still_running_answer(checked: int | None, line: str | None) -> None:
    request = server.UpdateRequest(None, None, "all sections")

    answer = server.SYNC_UPDATES.still_running(request, checked)

    assert _title(answer) == "## Index update still running - all sections"
    assert "Call cortex_sync again in a few minutes" in answer
    assert ("checked so far" in answer) is (line is not None)
    assert line is None or line in answer


def test_the_scope_of_a_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "discover_sections", lambda **_: ["alpha"])
    monkeypatch.setattr(server, "INDEX_WHOLE_FOLDER", False)
    one = server.SYNC_UPDATES.prepare("alpha")
    everything = server.SYNC_UPDATES.prepare(None)
    monkeypatch.setattr(server, "INDEX_WHOLE_FOLDER", True)
    whole = server.SYNC_UPDATES.prepare("alpha")

    assert (one.scope, one.label) == ("alpha", 'section "alpha"')
    assert (everything.scope, everything.label) == (None, "all sections")
    assert (whole.scope, whole.label) == (None, "whole knowledge base")


def test_an_unknown_section_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[object] = []
    monkeypatch.setattr(server, "discover_sections", lambda **_: ["alpha"])
    monkeypatch.setattr(indexer, "run_sync_funnel", lambda *a, **k: ran.append(a))

    answer = server.cortex_sync("nope")

    assert "nope" in answer
    assert ran == []


def test_the_tool_says_when_to_call_it() -> None:
    tool = server.mcp._tool_manager.get_tool("cortex_sync")
    assert tool is not None

    assert "Call it when the user asks" in tool.description
    assert "cortex_list_sections" in tool.parameters["properties"]["section"]["description"]
