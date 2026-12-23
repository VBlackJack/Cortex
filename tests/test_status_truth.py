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
"""`cortex status` never says "up to date" when it is not, and does become true."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest

import chunker_pdf
import chunker_utils
import doctor
import folder_probe
import index_record
import index_status
import indexer
import lexical_index
import source_walk
import status_command
from chroma_client import create_persistent_client
from index_contract import CHUNKING_CONTRACT_VERSION, COLLECTION_NAME
from ingestion.storage import IngestionStorage
from sync_contract import SyncError
from sync_hash_aware import empty_sync_stats
from tests.test_doctor import _checks, _context
from tests.test_index_safety import _CountingEmbedding
from tests.test_index_status import (
    _counts,
    _Installation,
    _refuse_listing,
    _rows,
)
from tests.tree_tools import remove_released_tree
from user_config import load_user_config

_DAY_SECONDS = 24 * 60 * 60
_MANY_FILES = 6_000
_MANY_DOCUMENTS = 20_000
_COMPARE_BUDGET_SECONDS = 1.0


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Installation:
    made = _Installation(tmp_path, monkeypatch)
    made.note("knowledge/first.md")
    made.note("knowledge/other.md")
    made.note("projects/second.md")
    return made


def _whole_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *names: str
) -> _Installation:
    made = _Installation(tmp_path, monkeypatch, sections=())
    for name in names:
        made.note(name)
    return made


def _edit(installation: _Installation, logical: str) -> None:
    installation.note(logical, "# Edited\n\n" + "rewritten words " * 40)


def _sections(installation: _Installation) -> dict[str, str]:
    return index_record.load_record(installation.lexical).sections


def _record_folder(installation: _Installation) -> str:
    last = index_record.load_record(installation.lexical).last_update
    assert last is not None
    return str(last["folder"])


def _execute(path: Path, statement: str, *values: object) -> None:
    with contextlib.closing(sqlite3.connect(path)) as link, link:
        link.execute(statement, values)


# -- What a run could not look at ------------------------------------------------


def test_an_edit_behind_a_refused_folder_stays_to_be_updated(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.note("knowledge/locked/a.md")
    installation.note("knowledge/locked/b.md")
    installation.sync()
    _edit(installation, "knowledge/locked/a.md")

    with monkeypatch.context() as refused:
        _refuse_listing(refused, installation.kb / "knowledge" / "locked")
        installation.sync()
    report = installation.status()

    assert (report["state"], _counts(report)) == ("outdated", (0, 1, 0))


def test_an_edit_behind_a_folder_found_empty_stays_to_be_updated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _whole_folder(tmp_path, monkeypatch, "a.md", "b.md")
    installation.sync()
    covered = _sections(installation)
    _edit(installation, "a.md")
    away = tmp_path / "away"
    away.mkdir()
    for name in ("a.md", "b.md"):
        (installation.kb / name).rename(away / name)
    real = indexer.sync_section_report

    def comes_back(*args: Any, **kwargs: Any) -> Any:
        stats = real(*args, **kwargs)
        for name in ("a.md", "b.md"):
            (away / name).rename(installation.kb / name)
        return stats

    monkeypatch.setattr(indexer, "sync_section_report", comes_back)

    run = installation.sync()
    report = installation.status()

    assert [error.code for error in run.errors] == ["vault_empty"]
    assert (report["state"], _counts(report)) == ("outdated", (0, 1, 0))
    assert _sections(installation) == covered


def test_a_section_back_before_the_end_of_the_run_is_not_covered(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.note("projects/third.md")
    installation.sync()
    covered = _sections(installation)
    _edit(installation, "projects/second.md")
    section = installation.kb / "projects"
    away = installation.root / "projects-away"
    section.rename(away)
    real = indexer.sync_section_report

    def comes_back(collection: Any, root: Path, name: str, **kwargs: Any) -> Any:
        stats = real(collection, root, name, **kwargs)
        if name == "projects":
            away.rename(section)
        return stats

    monkeypatch.setattr(indexer, "sync_section_report", comes_back)

    installation.sync()
    report = installation.status()

    assert (report["state"], _counts(report)) == ("outdated", (0, 1, 0))
    assert _sections(installation)["projects"] == covered["projects"]
    assert _sections(installation)["knowledge"] > covered["knowledge"]


def test_new_settings_forget_what_a_run_could_not_look_at(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.note("knowledge/locked/a.md")
    installation.sync()
    installation.configure(exclude_files=("skip.md",))

    with monkeypatch.context() as refused:
        _refuse_listing(refused, installation.kb / "knowledge" / "locked")
        installation.sync()
    report = installation.status()

    assert (report["state"], _counts(report)) == ("outdated", (0, 1, 0))
    assert "knowledge/locked/a.md" not in _rows(installation)


# -- Dates ---------------------------------------------------------------------------


def test_a_file_replaced_by_an_older_one_is_modified(installation: _Installation) -> None:
    installation.sync()
    path = installation.kb / "knowledge" / "first.md"
    older = path.stat().st_mtime - _DAY_SECONDS
    os.utime(path, (older, older))

    changed = installation.status()
    installation.sync()

    assert (changed["state"], _counts(changed)) == ("outdated", (0, 1, 0))
    assert installation.status()["state"] == "current"


def test_a_file_dated_in_the_future_is_current_after_one_update(
    installation: _Installation,
) -> None:
    later = time.time() + _DAY_SECONDS
    os.utime(installation.kb / "knowledge" / "first.md", (later, later))

    installation.sync()

    assert installation.status()["state"] == "current"


class _AnyDatetime(type):
    def __instancecheck__(cls, value: object) -> bool:
        return isinstance(value, datetime)


class _RefusingDatetime(datetime, metaclass=_AnyDatetime):
    """A datetime type that refuses every file date, as Python does for 1601."""

    @classmethod
    def fromtimestamp(cls, *_args: Any, **_kwargs: Any) -> Any:
        raise OSError(22, "Invalid argument")


def test_a_date_python_refuses_does_not_stop_the_update(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chunker_utils, "datetime", _RefusingDatetime)

    run = installation.sync()

    assert (run.status, run.counters.published_files) == ("succeeded", 3)


def test_a_pdf_with_a_refused_date_is_indexed_without_one(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = SimpleNamespace(extract_text=lambda: "words about the printed report " * 30)
    document = SimpleNamespace(pages=[page])
    monkeypatch.setattr(
        chunker_pdf.pdfplumber, "open", lambda _stream: contextlib.nullcontext(document)
    )
    monkeypatch.setattr(chunker_pdf, "KB_PATH", str(installation.kb))
    path = installation.kb / "knowledge" / "report.pdf"
    path.write_bytes(b"%PDF")
    monkeypatch.setattr(chunker_utils, "datetime", _RefusingDatetime)

    result = chunker_pdf.chunk_pdf_file(path)

    assert result.status == "ok"
    assert "file_modified_at" not in result.chunks[0]["metadata"]


# -- Folders outside the sections -----------------------------------------------------


def _outside(kb: Path) -> list[str]:
    return chunker_utils.discover_out_of_policy_dirs(
        kb, included_sections=frozenset(), excluded_dirs=frozenset(), exclude_files=frozenset()
    )


def test_a_dropped_share_gives_no_folder_outside_the_sections(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    _drop(monkeypatch, installation.kb, lambda: True)

    assert _outside(installation.kb) == []


def test_an_entry_that_cannot_be_typed_is_left_out(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    _drop(monkeypatch, installation.kb / "knowledge", lambda: True)

    assert _outside(installation.kb) == ["projects"]


def test_a_folder_that_cannot_be_listed_gives_no_folder(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_self: Path) -> Any:
        raise OSError(22, "The network name is no longer available", str(installation.kb), 64)

    monkeypatch.setattr(Path, "iterdir", refuse)

    assert _outside(installation.kb) == []


# -- The advice of the doctor ----------------------------------------------------------


def _doctor_checks(installation: _Installation) -> list[dict[str, Any]]:
    context = _context(installation.root / "doctor")
    context.environ = installation.environ
    context.config_path = installation.config_file
    return list(_checks(doctor.run_doctor(context)).values())


def _up_to_date(checks: list[dict[str, Any]]) -> dict[str, Any]:
    return next(check for check in checks if check["id"] == "index.up_to_date")


def test_the_doctor_does_not_send_a_slow_folder_to_a_sync(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.sync()
    real = index_status._walk_sources
    monkeypatch.setattr(index_status, "_walk_sources", lambda config, _budget: real(config, 0))

    check = _up_to_date(_doctor_checks(installation))
    other = {"id": "freshness.summary", "status": "WARN", "message": "", "details": {}}

    assert doctor._fix_of(check) == "run cortex doctor again when the computer is less busy"
    # A warning that only a sync clears is not hidden behind other advice.
    assert doctor._attention([check, other]) == [check, other]


def test_the_doctor_asks_to_look_into_an_emptied_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "installation"
    home.mkdir()
    installation = _whole_folder(home, monkeypatch, "a.md")
    installation.sync()
    (installation.kb / "a.md").unlink()

    check = _up_to_date(_doctor_checks(installation))

    assert doctor._fix_of(check) == (
        "check that the folder holds your documents, "
        "or change kb_path in the configuration file"
    )


# -- Files that cannot be read --------------------------------------------------------


def test_an_indexed_file_that_became_unreadable_is_named_and_stays_current(
    installation: _Installation,
) -> None:
    installation.sync()
    path = installation.kb / "knowledge" / "first.md"
    path.write_bytes(b"\xff\xfe not utf-8 " * 40)
    installation.sync()

    report = installation.status()
    text = status_command.render_text(report).splitlines()

    assert (report["state"], _counts(report)) == ("current", (0, 0, 0))
    assert report["unreadable"] == {"count": 1, "samples": ["knowledge/first.md"]}
    named = next(i for i, line in enumerate(text) if line.startswith("Could not be read (1)"))
    assert text[named + 1].startswith("Text indexed from them before can still be found.")
    path.write_bytes(b"\xff\xfe still not utf-8 " * 40)
    assert _counts(installation.status()) == (0, 1, 0)


def test_thousands_of_files_without_text_are_current_after_one_update(
    installation: _Installation,
) -> None:
    folder = installation.kb / "knowledge" / "many"
    folder.mkdir()
    for number in range(_MANY_FILES):
        (folder / f"{number}.md").write_bytes(b"")

    installation.sync()
    report = installation.status(walk_budget=_DAY_SECONDS)

    assert (report["state"], _counts(report)) == ("current", (0, 0, 0))


# -- A share that drops ----------------------------------------------------------------


def _drop(monkeypatch: pytest.MonkeyPatch, gone: Path, down: Callable[[], bool]) -> None:
    """Make ``gone`` answer as a lost share once ``down`` says so."""
    prefix = os.path.normcase(str(gone))

    def lost(path: Any) -> bool:
        return down() and os.path.normcase(str(path)).startswith(prefix)

    real_isdir = os.path.isdir
    real_is_dir = Path.is_dir
    real_read = Path.read_bytes

    def is_dir(self: Path, *args: Any, **kwargs: Any) -> bool:
        if lost(self):
            raise OSError(22, "The network name is no longer available", str(self), 64)
        return real_is_dir(self, *args, **kwargs)

    def read_bytes(self: Path) -> bytes:
        if lost(self):
            raise OSError(22, "The network name is no longer available", str(self), 64)
        return real_read(self)

    monkeypatch.setattr(os.path, "isdir", lambda path: not lost(path) and real_isdir(path))
    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)


def test_a_section_away_from_the_start_does_not_stop_the_next_one(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.sync()
    _edit(installation, "projects/second.md")
    _drop(monkeypatch, installation.kb / "knowledge", lambda: True)

    run = installation.sync()
    report = installation.status()

    assert (run.status, run.counters.published_files) == ("partial", 1)
    assert report["last_update"]["result"] == "partial"
    assert report["sections_missing"] == ["knowledge"]
    assert (report["state"], _counts(report)) == ("unknown", (0, 0, 0))


# The folder is walked in a thread: an error there must fail the test too.
@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_lost_documents_folder_is_reported_without_a_traceback(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.sync()
    _drop(monkeypatch, installation.kb, lambda: True)

    assert indexer.discover_sections() == []
    run = installation.sync()

    assert [error.code for error in run.errors] == ["vault_unavailable"]
    assert installation.status()["state"] == "folder_missing"


def test_files_not_read_after_a_share_dropped_stay_to_be_updated(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.sync()
    for name in ("knowledge/first.md", "knowledge/other.md", "projects/second.md"):
        _edit(installation, name)
    published: list[str] = []
    real = installation.collection.upsert

    def upsert(ids: list[str], documents: list[str], metadatas: list[Any]) -> None:
        real(ids, documents, metadatas)
        published.append(metadatas[0]["path"])

    monkeypatch.setattr(installation.collection, "upsert", upsert)
    with monkeypatch.context() as share:
        _drop(share, installation.kb / "knowledge", lambda: bool(published))
        run = installation.sync()

    report = installation.status()

    assert (run.status, run.counters.published_files) == ("partial", 2)
    assert [error.code for error in run.errors] == ["extraction_failed"]
    assert (report["state"], _counts(report)) == ("outdated", (0, 1, 0))
    assert report["changes"]["samples"] == ["knowledge/other.md"]
    assert report["unreadable"]["count"] == 0


# -- A vector database that lost its passages ------------------------------------------


def test_a_deleted_or_emptied_vector_database_is_never(installation: _Installation) -> None:
    embedding = _CountingEmbedding()
    client = create_persistent_client(installation.chroma)
    try:
        installation.collection = client.create_collection(
            COLLECTION_NAME, embedding_function=embedding
        )
        installation.sync()
        full = installation.status()
    finally:
        client.close()
    remove_released_tree(installation.chroma)
    deleted = installation.status()
    client = create_persistent_client(installation.chroma)
    try:
        client.create_collection(COLLECTION_NAME, embedding_function=embedding)
        emptied = installation.status()
    finally:
        client.close()

    assert full["state"] == "current"
    for report in (deleted, emptied):
        assert (report["state"], report["last_update"]) == ("never", None)
        assert report["index"] == {"present": False, "documents": None, "passages": None}
        assert report["notices"] == []


def test_a_vector_database_that_cannot_be_read_keeps_the_answer(
    installation: _Installation,
) -> None:
    installation.sync()
    (installation.chroma / "chroma.sqlite3").write_bytes(b"being written " * 100)

    assert installation.status()["state"] == "current"


def test_documents_lost_with_the_vector_database_are_to_update_when_they_return(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.note("knowledge/locked/a.md")
    installation.sync()
    installation.collection.rows.clear()

    with monkeypatch.context() as refused:
        _refuse_listing(refused, installation.kb / "knowledge" / "locked")
        installation.sync()
    report = installation.status()

    assert (report["state"], _counts(report)) == ("outdated", (0, 1, 0))


# -- A damaged word index -----------------------------------------------------------


def _damage(path: Path) -> None:
    with path.open("r+b") as handle:
        handle.write(b"\x00garbage" * 16)


def test_one_sync_replaces_a_damaged_word_index(installation: _Installation) -> None:
    installation.sync()
    _damage(installation.lexical)

    run = installation.sync()

    assert run.status == "succeeded"
    assert installation.status()["state"] == "current"
    assert indexer.LexicalIndex(installation.lexical).search("words")


@pytest.mark.parametrize("reason", ["database is locked", "database or disk is full"])
def test_a_word_index_that_is_only_busy_or_full_is_not_deleted(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    installation.sync()
    before = installation.lexical.read_bytes()

    def refuse(*_args: Any) -> None:
        raise sqlite3.OperationalError(reason)

    monkeypatch.setattr(lexical_index.LexicalIndex, "_rebuild_tables", refuse)

    with pytest.raises(sqlite3.OperationalError):
        lexical_index.LexicalIndex(installation.lexical).rebuild(installation.collection)

    assert installation.lexical.read_bytes() == before


@pytest.mark.skipif(sys.platform != "win32", reason="Windows refuses to delete an open file")
def test_a_damaged_word_index_held_by_another_program_is_kept_and_named(
    installation: _Installation, caplog: pytest.LogCaptureFixture
) -> None:
    installation.sync()
    _damage(installation.lexical)

    with installation.lexical.open("rb"), pytest.raises(sqlite3.DatabaseError):
        lexical_index.LexicalIndex(installation.lexical).rebuild(installation.collection)

    assert installation.lexical.is_file()
    assert f"lexical_index_not_deleted path={installation.lexical}" in caplog.text


# -- Section labels of the word index -------------------------------------------------


def test_an_interrupted_change_of_mode_leaves_no_old_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _whole_folder(tmp_path, monkeypatch, "knowledge/a.md")
    installation.sync()
    installation.sections = ("knowledge",)
    installation.configure()

    def stop(*_args: Any, **_kwargs: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as interrupted:
        interrupted.setattr(lexical_index.LexicalIndex, "replace_file", stop)
        with pytest.raises(KeyboardInterrupt):
            installation.sync()
    installation.sync()

    words = indexer.LexicalIndex(installation.lexical)
    assert words.search("words", section="knowledge")


def test_a_run_after_a_failed_word_index_rebuilds_it(installation: _Installation) -> None:
    installation.sync()
    _execute(installation.lexical, "UPDATE chunks SET section = 'old'")
    installation.rewrite_record(recommendation="repair_lexical")

    installation.sync()

    words = indexer.LexicalIndex(installation.lexical)
    assert words.search("words", section="knowledge")


# -- Another folder -------------------------------------------------------------------


def _choose(installation: _Installation, name: str) -> None:
    installation.kb = installation.root / name
    installation.kb.mkdir()
    installation.configure()


def test_another_folder_still_empty_replaces_the_previous_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _whole_folder(tmp_path, monkeypatch, "a.md")
    installation.sync()
    _choose(installation, "other")

    before = installation.status()
    run = installation.sync()

    assert (_counts(before), before["notices"]) == ((0, 0, 1), [])
    assert (run.status, run.counters.removed_files) == ("succeeded", 1)
    assert installation.collection.rows == {}
    assert _record_folder(installation) == str(installation.kb)


def test_a_run_that_is_not_complete_keeps_the_recorded_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _whole_folder(tmp_path, monkeypatch, "a.md")
    installation.sync()
    first = str(installation.kb)
    _choose(installation, "other")
    installation.note("b.md")

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("backend refused the write")

    with monkeypatch.context() as failing:
        failing.setattr(installation.collection, "upsert", refuse)
        assert installation.sync().recommendation == "retry_sync"

    assert _record_folder(installation) == first


# -- Hidden and system folders ----------------------------------------------------------


def _refuse_silently(monkeypatch: pytest.MonkeyPatch, refused: Path) -> None:
    """Refuse one listing as Windows does for its hidden system folders."""
    # Without any required attribute, every folder counts as a hidden system one.
    monkeypatch.setattr(source_walk, "_PROTECTED_ATTRIBUTES", 0)
    _refuse_listing(monkeypatch, refused)


def test_documents_of_a_refused_system_folder_stay_indexed(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.note("knowledge/system/a.md")
    installation.sync()
    _refuse_silently(monkeypatch, installation.kb / "knowledge" / "system")

    run = installation.sync()
    report = installation.status()

    assert (run.status, run.counters.removed_files) == ("succeeded", 0)
    assert (report["state"], _counts(report)) == ("unknown", (0, 0, 0))
    assert report["unreadable"] == {"count": 1, "samples": ["knowledge/system"]}


def test_a_refused_system_folder_without_documents_is_silent(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    (installation.kb / "knowledge" / "system").mkdir()
    installation.sync()
    _refuse_silently(monkeypatch, installation.kb / "knowledge" / "system")

    report = installation.status()

    assert (report["state"], report["unreadable"]["count"]) == ("current", 0)


def test_a_folder_that_only_shows_a_refused_system_folder_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _whole_folder(tmp_path, monkeypatch, "a.md")
    (installation.kb / "system").mkdir()
    installation.sync()
    (installation.kb / "a.md").unlink()
    _refuse_silently(monkeypatch, installation.kb / "system")

    report = installation.status()
    run = installation.sync()

    assert [error.code for error in run.errors] == ["vault_empty"]
    assert installation.collection.rows
    assert [notice["code"] for notice in report["notices"]] == ["folder_empty"]


# -- Records ----------------------------------------------------------------------------


def test_an_index_of_a_released_version_is_current_after_one_update(
    installation: _Installation,
) -> None:
    installation.sync()
    _execute(installation.lexical, "DROP TABLE seen_files")
    _execute(
        installation.lexical,
        "DELETE FROM meta WHERE key IN ('last_update', 'sections', 'attempt_started_at')",
    )

    before = installation.status()
    installation.sync()

    assert (before["state"], before["index"]["documents"]) == ("unknown", 3)
    assert set(_rows(installation)) == {
        "knowledge/first.md",
        "knowledge/other.md",
        "projects/second.md",
    }
    assert installation.status()["state"] == "current"


def test_a_lost_table_is_not_called_current(installation: _Installation) -> None:
    installation.sync()
    _execute(installation.lexical, "DELETE FROM seen_files")

    report = installation.status()

    assert (report["state"], _counts(report)) == ("outdated", (0, 3, 0))


def test_only_rows_of_the_current_chunking_are_current(installation: _Installation) -> None:
    installation.sync()
    _execute(
        installation.lexical,
        "UPDATE seen_files SET chunking = 'v0' WHERE path = 'knowledge/first.md'",
    )

    one_old_row = installation.status()
    installation.rewrite_record(chunking_version="v0")
    old_record = installation.status()

    assert CHUNKING_CONTRACT_VERSION != "v0"
    assert (one_old_row["state"], _counts(one_old_row)) == ("outdated", (0, 1, 0))
    assert (old_record["state"], _counts(old_record)) == ("rebuild_required", (0, 0, 0))


def test_a_record_that_cannot_be_prepared_does_not_fail_the_sync(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_kwargs: Any) -> None:
        raise OSError(22, "The network name is no longer available")

    monkeypatch.setattr(indexer, "UpdateRun", refuse)

    assert installation.sync().status == "succeeded"
    assert index_record.load_record(installation.lexical).last_update is None


def _collected_pages(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    generation: str,
    code: str | None,
) -> None:
    """Give a complete run a generation of collected pages, with or without an error."""

    def index_pages(*_args: Any, **kwargs: Any) -> tuple[dict[str, int], str]:
        stats = empty_sync_stats()
        if code is not None:
            stats["errors"] = 1
            kwargs["errors"].append(SyncError(code=code, phase="publish_chroma", path="S/1.md"))
        return stats, generation

    settings = SimpleNamespace(
        data_root=installation.root / "pages", retention_generations=1, lock_timeout_seconds=5
    )
    monkeypatch.setattr(indexer, "_should_sync_ingestion_documents", lambda sec: sec is None)
    monkeypatch.setattr(indexer, "load_ingestion_settings", lambda: settings)
    monkeypatch.setattr(indexer, "sync_ingestion_documents_report", index_pages)
    monkeypatch.setattr(index_status, "_published_generation", lambda _environ: generation)


@pytest.mark.parametrize("code", ["chroma_publication_failed", "extraction_failed"])
def test_pages_indexed_with_an_error_stay_to_be_updated(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    _collected_pages(installation, monkeypatch, "generation-1", None)
    installation.sync()
    _collected_pages(installation, monkeypatch, "generation-2", code)
    installation.sync()

    installation.sync("knowledge")
    report = installation.status()

    assert report["confluence"] == {
        "published": "generation-2",
        "indexed": "generation-1",
        "pending": True,
    }
    assert report["state"] == "outdated"


# -- A folder too slow to walk -------------------------------------------------------


def test_a_folder_too_slow_to_walk_is_not_sent_to_a_sync(installation: _Installation) -> None:
    installation.sync()

    text = status_command.render_text(installation.status(walk_budget=0))

    assert text.splitlines()[0] == (
        "Cortex cannot tell whether the index is up to date: "
        "the folder answers too slowly to be checked now."
    )
    assert "Next:" not in text


@contextlib.contextmanager
def _elapsed() -> Iterator[Callable[[], float]]:
    started = time.perf_counter()
    yield lambda: time.perf_counter() - started


def test_a_missing_section_of_many_documents_is_compared_quickly(
    installation: _Installation,
) -> None:
    config = load_user_config(environ=installation.environ)
    paths = frozenset(f"projects/{number}.md" for number in range(_MANY_DOCUMENTS))
    index = index_status._Index(present=True, vault_paths=paths)
    walk = index_status._Walk(root_exists=True, missing_sections=["projects"], complete=True)

    with _elapsed() as seconds:
        changes = index_status._compare(config, index, walk)
        taken = seconds()

    assert changes is not None
    assert changes.removed == []
    assert taken < _COMPARE_BUDGET_SECONDS


# -- Names, dates and settings that cannot be read ---------------------------------


def _passages_of(installation: _Installation) -> None:
    """Let the doctor read the passages the update published, not the stand-in file."""

    def inspect(*_args: Any) -> tuple[list[Any], list[dict[str, Any]]]:
        passages = [dict(item) for item in installation.collection.get()["metadatas"]]
        status = "OK" if passages else "WARN"
        count = doctor._check("index.chunks", status, "passages", count=len(passages))
        return [count], passages

    installation.monkeypatch.setattr(doctor, "_inspect_index", inspect)
    installation.monkeypatch.setattr(doctor, "_inspect_lexical_index", lambda *_a, **_k: [])


def _report(installation: _Installation) -> dict[str, Any]:
    _passages_of(installation)
    context = _context(installation.root / "doctor")
    context.environ = installation.environ
    context.config_path = installation.config_file
    return doctor.run_doctor(context)


def _attention_lines(installation: _Installation) -> str:
    """The warnings of the doctor about the index, as a person reads them."""
    report = _report(installation)
    report["sections"] = [
        section for section in report["sections"] if section["id"] in ("configuration", "index")
    ]
    return doctor.render_summary(report)


def _settings(installation: _Installation, name: str, text: str) -> Path:
    path = installation.config_file.with_name(name)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "written", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-05:00"]
)
def test_a_date_that_cannot_be_converted_does_not_stop_the_update(
    installation: _Installation, written: str
) -> None:
    installation.note("knowledge/first.md", f"---\ncreated: {written}\n---\n\n" + "words " * 40)

    run = installation.sync()

    assert (run.status, run.counters.published_files) == ("succeeded", 3)


def test_a_filter_with_such_a_date_is_refused_like_any_other() -> None:
    with pytest.raises(indexer.SearchArgumentError):
        indexer._filter_timestamp("0001-01-01T00:00:00+01:00", field="date_from")


def test_a_file_dated_outside_the_stored_range_is_recorded(
    installation: _Installation,
) -> None:
    far = 10_500_000_000 * 1_000_000_000  # year 2302
    os.utime(installation.kb / "knowledge" / "first.md", ns=(far, far))

    run = installation.sync()

    assert run.status == "succeeded"
    assert installation.status()["state"] == "current"


def test_a_time_the_record_cannot_hold_never_stops_the_update(
    installation: _Installation,
) -> None:
    installation.sync()
    previous = index_record.load_record(installation.lexical)
    seen = index_record.SeenSources(files={"knowledge/first.md": (1, 2**63, "indexed")})
    run = index_record.UpdateRun(
        started_at=index_record.utc_now(),
        result="succeeded",
        recommendation="none",
        section=None,
        covered_sections=(),
        chunking_version=CHUNKING_CONTRACT_VERSION,
        embedding={},
        configuration="",
        ingestion_generation=None,
        folder="",
        seen=seen,
    )

    index_record.write_update(installation.lexical, previous, run)


def test_a_name_utf8_cannot_hold_keeps_the_record_and_valid_json(
    installation: _Installation,
) -> None:
    path = installation.kb / "knowledge" / "half\udc80.md"
    path.write_bytes(b"\xff\xfe not utf-8")

    run = installation.sync()
    report = installation.status()

    assert [error.code for error in run.errors] == ["extraction_failed"]
    run.model_dump_json().encode("utf-8")
    json.dumps(report, ensure_ascii=False).encode("utf-8")
    assert index_record.load_record(installation.lexical).last_update is not None
    assert report["changes"]["samples"] == ["knowledge/half?.md"]
    assert "interrupted" not in status_command.render_text(report)


@pytest.mark.parametrize("broken", ["settings", "pages"])
def test_collected_pages_that_cannot_be_checked_are_not_called_up_to_date(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    installation.sync()
    path = _settings(installation, "ingestion.toml", "")
    if broken == "settings":
        path.write_text("this is not = = toml", encoding="utf-8")
        code, named = "confluence_settings_unreadable", str(path)
    else:

        def refuse(_self: Any) -> str:
            raise OSError(5, "Access is denied")

        monkeypatch.setattr(IngestionStorage, "current_generation_id", refuse)
        code = "confluence_pages_unreadable"
        named = str(Path(installation.environ["LOCALAPPDATA"]) / "Cortex" / "ingestion")

    report = installation.status()
    text = status_command.render_text(report)
    summary = _attention_lines(installation)

    assert (report["state"], report["notices"]) == (
        "unknown",
        [{"code": code, "detail": named}],
    )
    assert "Up to date" not in text
    assert named in text
    assert "cortex sync" not in text
    assert named in summary
    assert "cortex sync" not in summary
    assert "everything works" not in summary
    assert summary.count("WARNING") == 1


def test_a_status_that_fails_is_a_warning_of_the_doctor(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.sync()

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("broken")

    monkeypatch.setattr(index_status, "build_status", fail)

    summary = _attention_lines(installation)

    assert "WARNING  Cortex could not check whether the index is up to date: broken" in summary
    assert "Fix: run cortex doctor again; if it fails again, report the message above" in summary
    assert str(installation.config_file) not in summary


def test_confluence_settings_that_cannot_be_read_are_a_warning(
    installation: _Installation,
) -> None:
    installation.sync()
    path = _settings(installation, "confluence.toml", "this is not = = toml")

    summary = _attention_lines(installation)

    assert "WARNING  The Confluence token date could not be read" in summary
    assert f"Fix: correct {path} (saved as UTF-8) or the CORTEX_CONFLUENCE_ variables" in summary
    assert "store-credential" not in summary


def test_an_expired_token_nothing_uses_is_not_reported(installation: _Installation) -> None:
    installation.sync()
    _settings(
        installation,
        "confluence.toml",
        "schema_version = 2\nspaces = []\nauth_expires_at = 2020-01-01T00:00:00Z\n",
    )

    assert "confluence.token" not in _checks(_report(installation))


def test_the_doctor_names_a_document_never_indexed_that_cannot_be_read(
    installation: _Installation,
) -> None:
    (installation.kb / "knowledge" / "damaged.pdf").write_bytes(b"not a pdf")
    installation.sync()

    summary = _attention_lines(installation)

    assert installation.status()["state"] == "current"
    assert "WARNING  Cannot be read: knowledge/damaged.pdf" in summary
    assert "open or replace these documents" in summary


def test_the_doctor_explains_a_document_that_can_no_longer_be_read(
    installation: _Installation,
) -> None:
    installation.sync()
    (installation.kb / "knowledge" / "first.md").write_bytes(b"\xff\xfe not utf-8")
    installation.sync()

    summary = _attention_lines(installation)

    assert "Cannot be read: knowledge/first.md" in summary
    assert summary.count("WARNING") == 1


def test_a_change_only_an_update_finds_stays_beside_the_unreadable_one(
    installation: _Installation,
) -> None:
    installation.sync()
    (installation.kb / "knowledge" / "first.md").write_bytes(b"\xff\xfe not utf-8")
    installation.sync()
    other = installation.kb / "knowledge" / "other.md"
    before = other.stat()
    other.write_bytes(other.read_bytes().replace(b"words", b"WORDS"))
    os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))

    summary = _attention_lines(installation)

    assert "changed since the last update" in summary
    assert "Fix: cortex sync" in summary


def test_the_doctor_names_a_folder_it_cannot_open(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.note("knowledge/locked/a.md")
    installation.sync()
    _refuse_listing(monkeypatch, installation.kb / "knowledge" / "locked")
    installation.sync()

    summary = _attention_lines(installation)
    text = status_command.render_text(installation.status())

    assert "Cannot be read: knowledge/locked" in summary
    assert "restore access" in summary
    assert summary.count("WARNING") == 1
    assert "Next:" not in text


def test_the_doctor_names_a_few_and_counts_the_rest(installation: _Installation) -> None:
    for number in range(index_status.SAMPLE_LIMIT + 2):
        (installation.kb / "knowledge" / f"damaged{number}.pdf").write_bytes(b"not a pdf")
    installation.sync()

    assert "knowledge/damaged4.pdf and 2 more" in _attention_lines(installation)


def test_a_missing_section_alone_explains_its_documents(installation: _Installation) -> None:
    installation.sync()
    shutil.rmtree(installation.kb / "projects")
    installation.sync()

    summary = _attention_lines(installation)

    assert 'Section "projects": its folder is missing' in summary
    assert "no longer on disk" not in summary


def test_an_empty_folder_asks_for_documents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _whole_folder(tmp_path, monkeypatch)
    installation.sync()

    summary = _attention_lines(installation)

    assert installation.status()["state"] == "current"
    assert "add Markdown or PDF documents to the folder" in summary
    assert "(a scanned PDF without text is not enough), then run: cortex sync" in summary


def test_an_empty_vector_database_alone_means_nothing_was_indexed(
    installation: _Installation,
) -> None:
    installation.chroma.mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(installation.chroma / "chroma.sqlite3")) as link:
        link.execute("CREATE TABLE collections (id TEXT, name TEXT)")

    report = installation.status()

    assert status_command.render_text(report).splitlines()[0] == (
        "Nothing has been indexed yet."
    )


def test_the_doctor_opens_a_network_index_without_an_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = tmp_path / "lexical.db"
    index.write_bytes(b"")
    opened: list[str] = []

    def connect(database: str, **_kwargs: Any) -> Any:
        opened.append(database)
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(Path, "as_uri", lambda _self: "file://server/share/lexical.db")
    monkeypatch.setattr(sqlite3, "connect", connect)

    doctor._inspect_lexical_index(index, expected_contract_version="1", chroma_count=0)

    assert [urlsplit(uri).netloc for uri in opened] == [""]


def test_an_update_waits_for_a_folder_that_answers_slowly(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = os.path.normcase(str(installation.kb))

    def slow(path: Any) -> None:
        if os.path.normcase(str(path)).startswith(prefix):
            time.sleep(0.2)

    real_isdir, real_is_dir = os.path.isdir, Path.is_dir
    monkeypatch.setattr(os.path, "isdir", lambda path: slow(path) or real_isdir(path))
    monkeypatch.setattr(Path, "is_dir", lambda path: slow(path) or real_is_dir(path))
    monkeypatch.setattr(folder_probe, "FOLDER_CHECK_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(folder_probe, "unanswered_folders", {})

    # The service gives this folder up, so it is slow enough to prove something.
    assert indexer.discover_sections(wait_for_folders=False) == []
    # sync.bat asks which sections to update this way.
    assert indexer.discover_sections() == ["knowledge", "projects"]

    run = installation.sync()

    assert (run.status, run.counters.published_files) == ("succeeded", 3)


def test_a_missing_section_is_sent_to_the_list_of_sections(installation: _Installation) -> None:
    installation.sync()
    shutil.rmtree(installation.kb / "projects")

    text = status_command.render_text(installation.status()).splitlines()

    assert text[-1] == "Next: cortex sections"


def test_an_emptied_folder_is_not_sent_to_a_sync_for_its_documents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "installation"
    home.mkdir()
    installation = _whole_folder(home, monkeypatch, "a.md")
    installation.sync()
    (installation.kb / "a.md").unlink()

    summary = _attention_lines(installation)

    assert "the folder is empty" in summary
    assert "no longer on disk" not in summary
    assert "cortex sync" not in summary


def test_collected_settings_saved_in_another_encoding_are_named(
    installation: _Installation,
) -> None:
    installation.sync()
    path = installation.config_file.with_name("ingestion.toml")
    path.write_bytes("# r\u00e9glages\n".encode("cp1252"))

    report = installation.status()

    assert (report["state"], report["notices"]) == (
        "unknown",
        [{"code": "confluence_settings_unreadable", "detail": str(path)}],
    )
    assert str(path) in status_command.render_text(report)
    assert str(path) in _attention_lines(installation)


# -- An index without a record of its update ---------------------------------------


def _forget_the_record(installation: _Installation) -> None:
    """Leave the index as a release that recorded no update left it."""
    for key in (index_record.LAST_UPDATE_KEY, index_record.ATTEMPT_KEY):
        _execute(installation.lexical, "DELETE FROM meta WHERE key = ?", key)


def test_a_missing_record_is_said_before_a_missing_folder(
    installation: _Installation,
) -> None:
    installation.sync()
    _forget_the_record(installation)
    shutil.rmtree(installation.kb / "projects")

    report = installation.status()
    text = status_command.render_text(report)
    summary = _attention_lines(installation)

    assert (report["state"], report["sections_missing"]) == ("unknown", ["projects"])
    assert "no complete update is on record" in text
    assert text.splitlines()[-1] == "Next: cortex sync"
    assert "no complete update is on record" in summary
    assert "Fix: cortex sync" in summary
    assert 'Section "projects": its folder is missing' in summary


def test_a_recorded_update_leaves_the_missing_folder_to_explain(
    installation: _Installation,
) -> None:
    installation.sync()
    shutil.rmtree(installation.kb / "projects")
    installation.sync()

    text = status_command.render_text(installation.status())

    assert text.splitlines()[-1] == "Next: cortex sections"
    assert "cannot tell" not in _attention_lines(installation)


def test_unreadable_collected_settings_are_the_cause_beside_a_missing_folder(
    installation: _Installation,
) -> None:
    installation.sync()
    shutil.rmtree(installation.kb / "projects")
    installation.sync()
    _settings(installation, "ingestion.toml", "this is not = = toml")

    text = status_command.render_text(installation.status())

    assert "the collected Confluence pages cannot be checked" in text
    assert text.splitlines()[-1] == "Next: cortex sections"


def test_files_no_update_recorded_are_settled_by_one_update(
    installation: _Installation,
) -> None:
    installation.sync()
    _forget_the_record(installation)
    _execute(installation.lexical, "DELETE FROM meta WHERE key = ?", index_record.SECTIONS_KEY)
    _execute(installation.lexical, f"DELETE FROM {index_record.SEEN_TABLE}")
    (installation.kb / "knowledge" / "damaged.pdf").write_bytes(b"not a pdf")
    installation.sync("knowledge")

    report = installation.status()
    text = status_command.render_text(report)

    assert (report["state"], report["unreadable"]["count"]) == ("unknown", 1)
    assert "no complete update is on record" in text
    assert text.splitlines()[-1] == "Next: cortex sync"
    installation.sync()
    assert installation.status()["state"] == "current"
