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
"""`cortex status`: what a sync records, and what is compared with it afterwards."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import filelock
import pytest

import chunker
import cli
import doctor
import index_record
import index_status
import indexer
import source_walk
import status_command
import sync_hash_aware
from index_contract import CHUNKING_CONTRACT_VERSION
from ingestion.constants import CONFIG_FILE_NAME, INGESTION_DIRECTORY_NAME
from ingestion.models import CurrentGenerationPointer
from ingestion.storage import IngestionStorage
from tests.test_doctor import _checks, _context, _create_index
from tests.test_sync_hash_aware import Collection, _chunks
from user_config import load_user_config

_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_TIMEOUT_SECONDS = 120
# Longer than the coarsest file and clock resolution of the supported systems.
_CLOCK_STEP_SECONDS = 0.05
_REPORT_KEYS = {
    "contract_version",
    "operation",
    "state",
    "checked_at",
    "cortex_version",
    "knowledge_base",
    "index",
    "last_update",
    "last_usable_update_at",
    "update_in_progress",
    "changes",
    "unreadable",
    "sections_missing",
    "configuration_changed",
    "rebuild",
    "confluence",
    "service_configuration",
    "notices",
}
_NESTED_KEYS = {
    "knowledge_base": {"path", "exists", "origin", "mode", "sections"},
    "index": {"present", "documents", "passages"},
    "last_update": {"started_at", "completed_at", "result", "section", "recommendation"},
    "changes": {"complete", "added", "modified", "removed", "samples"},
    "unreadable": {"count", "samples"},
    "rebuild": {"required", "reasons", "documents"},
    "confluence": {"published", "indexed", "pending"},
}


def _assert_contract(report: dict[str, Any]) -> None:
    assert set(report) == _REPORT_KEYS
    for key, members in _NESTED_KEYS.items():
        if report[key] is not None:
            assert set(report[key]) == members, key
    for notice in report["notices"]:
        assert set(notice) == {"code", "detail"}
    json.dumps(report, allow_nan=False)


def _note(folder: Path, name: str, body: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    text = f"# {name}\n\n" + f"words about {name} " * 30 if body is None else body
    path.write_text(text, encoding="utf-8")
    return path


def _vector_database(chroma: Path) -> None:
    """Stand in for the vector database, which the fake collection never writes."""
    if not (chroma / "chroma.sqlite3").exists():
        _create_index(chroma)


class _Installation:
    """One isolated profile, a folder of notes and the real sync over a fake Chroma."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        sections: tuple[str, ...] = ("knowledge", "projects"),
    ) -> None:
        self.monkeypatch = monkeypatch
        self.root = tmp_path
        self.kb = tmp_path / "kb"
        self.kb.mkdir()
        self.chroma = tmp_path / "data" / "chroma_db"
        self.lexical = self.chroma.parent / index_record.LEXICAL_FILE_NAME
        self.lock = tmp_path / "data" / "chroma_db.write.lock"
        self.environ = {
            "APPDATA": str(tmp_path / "roaming"),
            "LOCALAPPDATA": str(tmp_path / "local"),
        }
        self.config_file = tmp_path / "roaming" / "Cortex" / "config.toml"
        self.sections = sections
        self.collection = Collection()
        self.configure()
        monkeypatch.setattr(indexer, "get_client", object)
        monkeypatch.setattr(indexer, "get_collection", lambda _client=None: self.collection)
        monkeypatch.setattr(indexer, "_should_sync_ingestion_documents", lambda _sec: False)

    def configure(self, *, exclude_files: tuple[str, ...] = ()) -> None:
        """Write the configuration and give the sync the same settings."""
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "schema_version = 1",
            f"kb_path = {json.dumps(str(self.kb))}",
            f"chroma_path = {json.dumps(str(self.chroma))}",
            f"write_lock_path = {json.dumps(str(self.lock))}",
            "index_whole_folder = false" if self.sections else "index_whole_folder = true",
            f"included_sections = {json.dumps(list(self.sections))}",
            f"exclude_files = {json.dumps(list(exclude_files))}",
        ]
        self.config_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        config = load_user_config(environ=self.environ)
        for name, value in (
            ("KB_PATH", config.kb_path),
            ("CHROMA_PATH", config.chroma_path),
            ("LEGACY_CHROMA_PATH", config.chroma_path),
            ("INDEX_WHOLE_FOLDER", config.index_whole_folder),
            ("INCLUDED_SECTIONS", config.included_sections),
            ("SECTION_ROOTS", dict(config.section_roots)),
            ("EXCLUDED_DIRS", config.excluded_dirs),
            ("EXCLUDE_FILES", config.exclude_files),
            ("MAX_MARKDOWN_FILE_SIZE_BYTES", config.max_markdown_file_size_bytes),
            ("MAX_PDF_SIZE_BYTES", config.max_pdf_size_bytes),
        ):
            self.monkeypatch.setattr(indexer, name, value)
        self.monkeypatch.setattr(chunker, "KB_PATH", str(self.kb))
        self.monkeypatch.setattr(sync_hash_aware, "SECTION_ROOTS", {})

    def note(self, logical: str, body: str | None = None) -> Path:
        path = self.kb / logical
        return _note(path.parent, path.name, body)

    def sync(self, section: str | None = None) -> Any:
        report = indexer.sync_report(section, verbose=False)
        _vector_database(self.chroma)
        time.sleep(_CLOCK_STEP_SECONDS)
        return report

    def status(self, **options: Any) -> dict[str, Any]:
        report = index_status.build_status(self.environ, **options)
        _assert_contract(report)
        return report

    def rewrite_record(self, **changes: Any) -> None:
        with contextlib.closing(sqlite3.connect(self.lexical)) as link, link:
            row = link.execute("SELECT value FROM meta WHERE key = 'last_update'").fetchone()
            document = {**json.loads(row[0]), **changes}
            link.execute(
                "UPDATE meta SET value = ? WHERE key = 'last_update'", (json.dumps(document),)
            )


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Installation:
    made = _Installation(tmp_path, monkeypatch)
    made.note("knowledge/first.md")
    made.note("projects/second.md")
    return made


def _rows(installation: _Installation) -> dict[str, index_record.SeenFile]:
    with contextlib.closing(sqlite3.connect(installation.lexical)) as link:
        return index_record.read_seen_files(link)


def _counts(report: dict[str, Any]) -> tuple[int, int, int]:
    changes = report["changes"]
    return changes["added"], changes["modified"], changes["removed"]


def _snapshot(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*")}


def _refuse_listing(monkeypatch: pytest.MonkeyPatch, refused: Path) -> None:
    real_scandir = os.scandir

    def scandir(path: Any = ".") -> Any:
        if os.path.normcase(path) == os.path.normcase(refused):
            raise PermissionError(5, "Access is denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(source_walk.os, "scandir", scandir)


# -- Changes ---------------------------------------------------------------------


def test_a_new_note_is_outdated_until_the_next_sync(installation: _Installation) -> None:
    installation.sync()
    before = installation.status()
    installation.note("knowledge/new.md")

    after = installation.status()
    installation.sync()
    synced = installation.status()

    assert before["state"] == "current"
    assert (after["state"], _counts(after)) == ("outdated", (1, 0, 0))
    assert after["changes"]["samples"] == ["knowledge/new.md"]
    assert (synced["state"], _counts(synced)) == ("current", (0, 0, 0))
    assert synced["index"] == {
        "present": True,
        "documents": 3,
        "passages": len(installation.collection.rows),
    }
    assert synced["last_update"]["result"] == "succeeded"
    assert synced["last_usable_update_at"] == synced["last_update"]["started_at"]


def test_one_added_and_one_removed_file_are_both_reported(
    installation: _Installation,
) -> None:
    installation.sync()
    (installation.kb / "knowledge" / "first.md").unlink()
    installation.note("knowledge/other.md")

    report = installation.status()

    assert (report["state"], _counts(report)) == ("outdated", (1, 0, 1))


@pytest.mark.parametrize("new_content", [True, False], ids=["edited", "touched"])
def test_a_note_written_after_the_sync_is_modified_until_the_next_one(
    installation: _Installation, new_content: bool
) -> None:
    installation.sync()
    path = installation.kb / "knowledge" / "first.md"
    if new_content:
        installation.note("knowledge/first.md", "# First\n\n" + "other words " * 40)
    else:
        os.utime(path)

    changed = installation.status()
    installation.sync()

    assert (changed["state"], _counts(changed)) == ("outdated", (0, 1, 0))
    assert installation.status()["state"] == "current"


def test_files_without_content_do_not_stay_to_be_added(installation: _Installation) -> None:
    installation.note("knowledge/empty.md", "")
    (installation.kb / "knowledge" / "broken.pdf").write_bytes(b"not a pdf")
    installation.sync()

    report = installation.status()

    assert (report["state"], _counts(report)) == ("current", (0, 0, 0))
    assert report["unreadable"] == {"count": 1, "samples": ["knowledge/broken.pdf"]}
    time.sleep(_CLOCK_STEP_SECONDS)
    installation.note("knowledge/empty.md")
    assert _counts(installation.status()) == (1, 0, 0)


def test_a_section_sync_does_not_refresh_the_other_sections(
    installation: _Installation,
) -> None:
    installation.note("projects/empty.md", "")
    installation.sync()
    installation.note("knowledge/first.md", "# First\n\n" + "newer words " * 40)
    installation.note("projects/second.md", "# Second\n\n" + "newer words " * 40)
    time.sleep(_CLOCK_STEP_SECONDS)

    installation.sync("knowledge")
    report = installation.status()

    assert _counts(report) == (0, 1, 0)
    assert report["changes"]["samples"] == ["projects/second.md"]
    assert report["last_update"]["section"] == "knowledge"
    assert _rows(installation)["projects/empty.md"].outcome == "empty"


def test_a_whole_folder_index_compares_every_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _Installation(tmp_path, monkeypatch, sections=())
    installation.note("top.md")
    installation.note("deep/er/note.md")
    installation.note(".hidden/skipped.md")
    installation.sync()

    assert installation.status()["state"] == "current"
    installation.note("deep/er/new.md")
    report = installation.status()
    assert (_counts(report), report["knowledge_base"]["mode"]) == ((1, 0, 0), "whole_folder")


def test_an_emptied_folder_is_not_counted_as_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation = _Installation(tmp_path, monkeypatch, sections=())
    note = installation.note("top.md")
    installation.sync()
    note.unlink()

    report = installation.status()

    assert (report["state"], _counts(report)) == ("unknown", (0, 0, 0))
    text = status_command.render_text(report)
    assert text.splitlines()[0] == (
        "Cortex cannot tell whether the index is up to date: "
        "the folder is empty, and what was indexed from it is kept."
    )
    assert "Next:" not in text
    assert report["notices"] == [{"code": "folder_empty", "detail": str(installation.kb)}]
    # The first line says it: no notice line repeats it.
    assert "folder_empty" not in text
    assert installation.sync().errors[0].code == "vault_empty"
    installation.note("kept.md")
    assert installation.status()["notices"] == []


def test_an_emptied_section_is_counted_as_deleted(installation: _Installation) -> None:
    installation.sync()
    (installation.kb / "projects" / "second.md").unlink()

    report = installation.status()

    assert (report["state"], _counts(report)) == ("outdated", (0, 0, 1))
    assert report["notices"] == []


def test_collected_pages_are_not_compared_with_the_folder(
    installation: _Installation,
) -> None:
    installation.sync()
    pages = _chunks(path="SPACE/1.md")
    for chunk in pages:
        chunk["metadata"].update({"section": "sources", "source_kind": "doc"})
    index_record_path = installation.lexical
    indexer.LexicalIndex(index_record_path).replace_file(pages)

    report = installation.status()

    assert (report["state"], _counts(report)) == ("current", (0, 0, 0))
    assert report["index"]["documents"] == 3


def test_a_pending_confluence_generation_is_outdated(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.sync()
    monkeypatch.setattr(index_status, "_published_generation", lambda _environ: "generation-2")

    report = installation.status()

    assert report["state"] == "outdated"
    assert report["confluence"] == {"published": "generation-2", "indexed": None, "pending": True}


def test_the_published_generation_of_collected_pages_is_read(
    installation: _Installation,
) -> None:
    installation.sync()
    assert installation.status()["confluence"] is None
    source = Path(installation.environ["LOCALAPPDATA"]) / "Cortex" / INGESTION_DIRECTORY_NAME
    pointer = IngestionStorage(source, "doc", 1).current_pointer_path
    pointer.parent.mkdir(parents=True)
    pointer.write_text(
        CurrentGenerationPointer(schema_version=1, generation_id="generation-1").model_dump_json(),
        encoding="utf-8",
    )

    assert installation.status()["confluence"] == {
        "published": "generation-1",
        "indexed": None,
        "pending": True,
    }


def test_the_ingestion_names_are_those_of_ingestion() -> None:
    assert index_status._INGESTION_DIRECTORY_NAME == INGESTION_DIRECTORY_NAME
    assert index_status._INGESTION_CONFIG_NAME == CONFIG_FILE_NAME


def test_other_settings_are_outdated(installation: _Installation) -> None:
    installation.sync()
    installation.configure(exclude_files=("skip.md",))

    report = installation.status()

    assert (report["state"], report["configuration_changed"]) == ("outdated", True)
    installation.sync("knowledge")
    assert installation.status()["configuration_changed"] is True
    installation.sync()
    assert installation.status()["state"] == "current"


# -- What cannot be looked at -----------------------------------------------------


def test_an_unreadable_folder_removes_nothing(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.note("knowledge/locked/kept.md")
    installation.sync()
    _refuse_listing(monkeypatch, installation.kb / "knowledge" / "locked")

    report = installation.status()

    assert (report["state"], _counts(report)) == ("unknown", (0, 0, 0))
    assert report["unreadable"] == {"count": 1, "samples": ["knowledge/locked"]}


def test_a_missing_section_removes_nothing(installation: _Installation) -> None:
    installation.sync()
    shutil.rmtree(installation.kb / "projects")

    report = installation.status()

    assert (report["state"], _counts(report)) == ("unknown", (0, 0, 0))
    assert report["sections_missing"] == ["projects"]


def test_a_missing_folder_is_reported(installation: _Installation) -> None:
    installation.sync()
    shutil.rmtree(installation.kb)

    report = installation.status()

    assert (report["state"], report["changes"]) == ("folder_missing", None)
    assert report["knowledge_base"]["exists"] is False


def test_a_walk_out_of_time_says_it_cannot_tell(installation: _Installation) -> None:
    installation.sync()

    report = installation.status(walk_budget=0)

    assert (report["state"], _counts(report)) == ("unknown", (0, 0, 0))
    assert report["changes"]["complete"] is False


def test_a_folder_that_never_answers_does_not_block(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.sync()
    release = threading.Event()

    def hang(*_args: Any, **_kwargs: Any) -> source_walk.SourceWalk:
        release.wait(_TIMEOUT_SECONDS)
        return source_walk.SourceWalk(files=[], unreadable=[])

    monkeypatch.setattr(index_status, "walk_source_files", hang)
    started = time.monotonic()
    try:
        report = installation.status(walk_budget=0.2)
    finally:
        release.set()

    assert time.monotonic() - started < _TIMEOUT_SECONDS / 4
    assert (report["state"], report["changes"]["complete"]) == ("unknown", False)


# -- Runs and records --------------------------------------------------------------


def test_an_interrupted_sync_is_reported(installation: _Installation) -> None:
    installation.sync()
    index_record.write_attempt(
        installation.lexical,
        index_record.load_record(installation.lexical),
        index_record.utc_now(),
    )

    report = installation.status()

    assert report["state"] == "outdated"
    assert [notice["code"] for notice in report["notices"]] == ["update_interrupted"]
    assert report["last_update"] is not None


def test_a_failed_run_keeps_the_previous_coverage(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.sync()
    covered = index_record.load_record(installation.lexical).sections
    installation.note("knowledge/new.md")

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("backend refused the write")

    monkeypatch.setattr(installation.collection, "upsert", refuse)
    assert installation.sync().status == "failed"

    record = index_record.load_record(installation.lexical)
    report = installation.status()
    assert record.sections == covered
    assert (report["state"], report["last_update"]["result"]) == ("outdated", "failed")
    assert _counts(report) == (1, 0, 0)


def test_the_record_survives_a_rebuild_of_the_lexical_index(
    installation: _Installation,
) -> None:
    installation.note("projects/empty.md", "")
    installation.sync()
    with contextlib.closing(sqlite3.connect(installation.lexical)) as link, link:
        link.execute("UPDATE meta SET value = 'v0' WHERE key = 'contract_version'")

    installation.sync("knowledge")

    record = index_record.load_record(installation.lexical)
    assert set(record.sections) == {"knowledge", "projects"}
    assert installation.status()["state"] == "current"


def test_another_chunking_version_requires_a_rebuild(installation: _Installation) -> None:
    installation.sync()
    installation.rewrite_record(chunking_version="v0")

    report = installation.status()

    assert report["state"] == "rebuild_required"
    assert report["rebuild"] == {"required": True, "reasons": ["chunking"], "documents": 2}
    assert index_status.headline(report) == (
        "This version of Cortex must index 2 documents again. Searches keep working meanwhile."
    )


def test_another_embedding_requires_a_rebuild(installation: _Installation) -> None:
    installation.sync()
    installation.rewrite_record(
        embedding={"embedding_model": "other", "fastembed_version": "0", "pooling": "cls"}
    )

    report = installation.status()

    assert report["rebuild"]["reasons"] == ["embedding"]
    rebuilt = "The index must be rebuilt: 2 documents will be indexed again."
    assert index_status.headline(report) == rebuilt
    installation.rewrite_record(chunking_version="v0")
    both = installation.status()
    assert both["rebuild"]["reasons"] == ["chunking", "embedding"]
    assert index_status.headline(both) == rebuilt
    assert status_command.render_text(report).endswith("explains how to rebuild the index")


def test_an_older_index_is_counted_without_listing_it(installation: _Installation) -> None:
    _vector_database(installation.chroma)
    installation.lexical.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(installation.lexical)) as link, link:
        link.execute("CREATE VIRTUAL TABLE chunks USING fts5(id UNINDEXED, path UNINDEXED, text)")
        link.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        link.execute(
            "INSERT INTO chunks VALUES (?, ?, ?)",
            (f"knowledge/first.md::{'a' * 64}::v3::0", "knowledge/first.md", "body"),
        )

    report = installation.status()

    assert report["index"] == {"present": True, "documents": None, "passages": 1}
    assert (report["state"], report["changes"]) == ("rebuild_required", None)


def test_an_index_without_a_record_is_not_called_current(
    installation: _Installation,
) -> None:
    installation.sync()
    with contextlib.closing(sqlite3.connect(installation.lexical)) as link, link:
        link.execute("DELETE FROM meta WHERE key IN ('last_update', 'sections', "
                     "'attempt_started_at')")

    report = installation.status()

    assert (report["state"], report["last_update"]) == ("unknown", None)


def test_a_failed_record_write_leaves_the_sync_report_unchanged(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(index_record, "_store", refuse)

    report = installation.sync()

    assert (report.status, report.counters.published_files) == ("succeeded", 2)
    assert index_record.load_record(installation.lexical).last_update is None


# -- Reading only ------------------------------------------------------------------


def test_status_before_the_first_sync_creates_no_file(installation: _Installation) -> None:
    # The folder of the index exists, as on an installation that never synced.
    installation.lexical.parent.mkdir(parents=True)
    before = _snapshot(installation.root)

    report = installation.status()

    assert (report["state"], report["changes"]) == ("never", None)
    assert report["index"] == {"present": False, "documents": None, "passages": None}
    assert _snapshot(installation.root) == before


@pytest.fixture
def held_lock(installation: _Installation) -> Iterator[Path]:
    """Hold the write lock from another process for the duration of a test."""
    installation.lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, filelock\n"
            "with filelock.FileLock(sys.argv[1]):\n"
            "    print('held', flush=True)\n"
            "    sys.stdin.readline()\n",
            str(installation.lock),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        yield installation.lock
    finally:
        holder.communicate("\n", timeout=_TIMEOUT_SECONDS)


def test_a_running_sync_is_seen_and_keeps_its_lock(
    installation: _Installation, held_lock: Path
) -> None:
    report = installation.status()

    assert report["update_in_progress"] is True
    with pytest.raises(filelock.Timeout):
        filelock.FileLock(held_lock).acquire(timeout=0)


def test_status_loads_neither_the_vector_database_nor_a_model(
    installation: _Installation,
) -> None:
    installation.sync()
    installation.rewrite_record(chunking_version=CHUNKING_CONTRACT_VERSION)
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("CORTEX_")
    }
    environment.update(installation.environ)
    script = (
        "import json, sys, cli\n"
        "code = cli.main(['status', '--json'])\n"
        "heavy = {'chromadb', 'numpy', 'onnxruntime', 'fastembed'} & set(sys.modules)\n"
        "print(json.dumps([code, sorted(heavy)]), file=sys.stderr)\n"
    )

    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=_TIMEOUT_SECONDS,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stderr.strip().splitlines()[-1]) == [0, []]
    report = json.loads(completed.stdout)
    _assert_contract(report)
    assert report["state"] == "current"


# -- Configuration, notices, command and doctor -------------------------------------


def test_an_invalid_configuration_prints_json_and_exits_6(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    installation.config_file.write_text("schema_version = 99\n", encoding="utf-8")
    for key, value in installation.environ.items():
        monkeypatch.setenv(key, value)

    code = cli.main(["status", "--json"])

    report = json.loads(capsys.readouterr().out)
    _assert_contract(report)
    assert (code, report["state"]) == (6, "configuration_invalid")
    assert report["service_configuration"] is None


def test_no_configured_folder_is_its_own_state(installation: _Installation) -> None:
    installation.config_file.write_text("schema_version = 1\n", encoding="utf-8")

    report = installation.status()

    assert (report["state"], report["knowledge_base"]["origin"]) == ("no_folder", "none")


def test_a_folder_from_the_environment_is_named(installation: _Installation) -> None:
    other = installation.root / "other"
    other.mkdir()
    installation.environ["CORTEX_KB_PATH"] = str(other)

    report = installation.status()

    assert report["knowledge_base"]["origin"] == "environment"
    assert report["notices"] == [
        {"code": "environment_override", "detail": str(installation.kb)}
    ]
    assert len(report["service_configuration"]) == 64


def test_a_private_copy_of_the_configuration_is_named(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_status, "IS_WINDOWS", True)
    copy = (
        installation.root
        / "local/Packages/Some.App/LocalCache/Roaming/Cortex/config.toml"
    )
    copy.parent.mkdir(parents=True)
    copy.write_bytes(installation.config_file.read_bytes())
    assert installation.status()["notices"] == []

    copy.write_text("schema_version = 1\n", encoding="utf-8")

    assert installation.status()["notices"] == [
        {"code": "private_config_copy", "detail": str(copy)}
    ]


def test_the_command_answers_first(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    installation.sync()
    installation.note("knowledge/new.md")
    for key, value in installation.environ.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("CORTEX_KB_PATH", raising=False)

    assert cli.main(["status"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "1 document to update: 1 new."
    assert lines[1] == f"Folder: {installation.kb} (from the configuration file)"
    assert lines[-1] == "Next: cortex sync"


def test_the_doctor_says_whether_the_index_is_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "installation"
    home.mkdir()
    installation = _Installation(home, monkeypatch)
    installation.note("knowledge/first.md")
    installation.note("projects/second.md")
    installation.sync()
    context = _context(tmp_path / "doctor")
    context.environ = installation.environ
    context.config_path = installation.config_file

    current = _checks(doctor.run_doctor(context))["index.up_to_date"]
    installation.note("knowledge/new.md")
    context.environ = {**installation.environ, "CORTEX_KB_PATH": str(tmp_path)}
    moved = _checks(doctor.run_doctor(context))

    assert (current["status"], current["message"]) == ("OK", "Up to date.")
    assert moved["index.up_to_date"]["status"] == "WARN"
    assert moved["index.environment_override"]["status"] == "WARN"
    installation.config_file.write_text("schema_version = 99\n", encoding="utf-8")
    invalid = _checks(doctor.run_doctor(context))["index.up_to_date"]
    assert invalid["status"] == "SKIP"


def test_status_looks_at_the_files_a_sync_indexes() -> None:
    assert index_record.SOURCE_SUFFIXES == set(sync_hash_aware.CHUNKERS)
