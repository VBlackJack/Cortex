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
"""What the preview of purge says is what the run does, on whole trees."""

from __future__ import annotations

import json
import ntpath
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import purge_command
from confluence_writer.constants import EXIT_ERROR, EXIT_OK
from folder_guard import CORTEX_DATA_ENTRIES, place_state
from ingestion import constants as ingestion_constants
from ingestion.engine import GenerationEngine
from ingestion.models import CollectedArtifact, CollectedDocument, GenerationAttempt
from ingestion.storage import IngestionStorage
from tests.tree_tools import dead_drive, make_link, snapshot, under

_SEGMENT = "0f8fad5b-d9cb-469f-a165-70867728950e"
_OTHER_SEGMENT = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
_STAMP = "20260101T000000Z"


class _Profile:
    """A throwaway profile; everything a test makes lies under its root."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.profile = root / "profile"
        self.roaming = self.profile / "AppData" / "Roaming"
        self.local = self.profile / "AppData" / "Local"
        self.settings = self.roaming / "Cortex"
        self.data = self.local / "Cortex"
        self.documents = root / "documents"
        for folder in (self.settings, self.local, self.documents):
            folder.mkdir(parents=True, exist_ok=True)
        self.note = self.file(self.documents / "guide.md")
        self.environ = {
            "APPDATA": str(self.roaming),
            "LOCALAPPDATA": str(self.local),
            "TEMP": str(self.local / "Temp"),
            "TMP": str(self.local / "Temp"),
        }
        self.configure()

    def file(self, path: Path, content: str = "x") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def configure(self, documents: Path | None = None, **settings: str | Path) -> None:
        lines = ["schema_version = 1", f"kb_path = {json.dumps(str(documents or self.documents))}"]
        lines.extend(f"{key} = {json.dumps(str(value))}" for key, value in settings.items())
        self.file(self.settings / "config.toml", "\n".join(lines) + "\n")

    def data_root(self, folder: Path | str) -> None:
        self.file(self.settings / "ingestion.toml", f"data_root = {json.dumps(str(folder))}\n")

    def index(self, folder: Path) -> None:
        self.file(folder / "chroma.sqlite3")
        self.file(folder / _SEGMENT / "header.bin")

    def pages(self, root: Path) -> Path:
        """Publish one real generation of downloaded pages and return its folder."""
        document = CollectedDocument(
            source_uid="page-1",
            path="space/page-1.md",
            content=b"page\n",
            artifacts=(CollectedArtifact(path="space/files/plan.png", content=b"png"),),
        )
        attempt = GenerationAttempt(
            documents=(document,),
            remote_seen_source_uids=frozenset({"page-1"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        )
        storage = IngestionStorage(root, "doc", 2)
        result = GenerationEngine(storage).run(attempt, now=datetime.now(UTC))
        assert result.generation_id is not None
        return storage.generation_path(result.generation_id)

    def purge(self, *arguments: str) -> tuple[int, purge_command.PurgeReport]:
        code, report = purge_command.run_purge(
            [*arguments, "--keep-credentials"],
            environ=self.environ,
            stop_daemon_fn=lambda _env: "not_running",
        )
        assert report is not None
        return code, report


@pytest.fixture
def profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Profile:
    built = _Profile(tmp_path / "tree")
    monkeypatch.setenv("USERPROFILE", str(built.profile))
    monkeypatch.setenv("HOME", str(built.profile))
    return built


def _text(report: purge_command.PurgeReport, capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    purge_command._render_text_report(report)
    return capsys.readouterr().out


def _default(p: _Profile) -> list[Path]:
    p.file(p.settings / "confluence.toml", "")
    p.file(p.settings / "config.toml.bak")
    p.file(p.settings / "config.toml.20260101.invalid.bak")
    p.file(p.settings / ".config.toml.abc123.tmp")
    p.file(p.settings / ".confluence.toml.bak.abc123.tmp")
    p.file(p.settings / "config.toml.mutation.lock")
    p.index(p.data / "chroma_db")
    p.file(p.data / "models" / "weights.onnx")
    p.file(p.data / "logs" / "cortex.log")
    p.file(p.data / "metrics" / "usage.jsonl.lock")
    p.file(p.data / f"chroma_db.pre-restore-{_STAMP}" / "chroma.sqlite3")
    p.file(p.data / f"lexical.db-wal.pre-restore-{_STAMP}")
    return [p.data / "models" / "weights.onnx"]


def _user_file_in_data(p: _Profile) -> list[Path]:
    p.index(p.data / "chroma_db")
    return [p.file(p.data / "notes.txt")]


def _user_file_in_settings(p: _Profile) -> list[Path]:
    p.file(p.settings / "confluence.toml", "")
    return [
        p.file(p.settings / "confluence.toml.bak-0827b"),
        p.file(p.settings / "ingestion.toml.bak"),
    ]


def _user_files_in_data_root(p: _Profile) -> list[Path]:
    root = p.root / "pages"
    p.data_root(root)
    p.pages(root)
    p.file(root / "doc" / "sync.lock", "")
    for name in ("current.json", "source-health.json"):
        content = (root / "doc" / name).read_text(encoding="utf-8")
        p.file(root / "doc" / f".{name}.abc.tmp", content)
    return [p.file(root / "doc" / "mine.md"), p.file(root / "mine.txt")]


def _user_files_in_index_folder(p: _Profile) -> list[Path]:
    work = p.root / "work" / "index"
    p.configure(chroma_path=work)
    p.index(work)
    p.file(work / "chroma.sqlite3-wal")
    (work / "11111111-2222-3333-4444-555555555555").mkdir()
    for name in ("lexical.db", "lexical.db-journal", f"lexical.db.pre-restore-{_STAMP}"):
        p.file(work.parent / name)
    p.index(work.parent / f"index.pre-restore-{_STAMP}")
    p.file(work / _OTHER_SEGMENT / "header.bin")
    return [
        p.file(work / _OTHER_SEGMENT / "mine.txt"),
        p.file(work / "chroma.sqlite3.bak"),
        p.file(work / "mine.txt"),
        p.file(work.parent / "mine.db"),
    ]


def _index_in_local_app_data(p: _Profile) -> list[Path]:
    p.configure(chroma_path=p.local)
    p.index(p.local)
    return [
        p.local / "chroma.sqlite3",
        p.local / _SEGMENT / "header.bin",
        p.file(p.local.parent / "lexical.db"),
    ]


def _everything_nested(p: _Profile) -> list[Path]:
    root = p.root / "all"
    p.data_root(root)
    p.configure(chroma_path=root / "index", write_lock_path=root / "w.lock")
    p.pages(root)
    p.index(root / "index")
    p.file(root / "lexical.db")
    p.file(root / "w.lock", "")
    return []


def _lock_in_documents(p: _Profile) -> list[Path]:
    lock = p.file(p.documents / "w.lock", "")
    p.configure(write_lock_path=lock)
    p.index(p.data / "chroma_db")
    return [lock]


def _live_link(p: _Profile) -> list[Path]:
    target = p.root / "elsewhere" / "index"
    p.index(target)
    p.data.mkdir()
    make_link(p.data / "chroma_db", target)
    p.file(p.data / "logs" / "cortex.log")
    return [p.data / "chroma_db", target / "chroma.sqlite3"]


def _dead_link(p: _Profile) -> list[Path]:
    target = p.root / "gone"
    target.mkdir()
    p.data.mkdir()
    make_link(p.data / "chroma_db", target)
    target.rmdir()
    p.file(p.data / "logs" / "cortex.log")
    return []


def _documents_are_the_profile(p: _Profile) -> list[Path]:
    p.configure(p.profile)
    p.index(p.data / "chroma_db")
    p.file(p.data / "logs" / "cortex.log")
    return [p.file(p.profile / "mine.md")]


def _empty_parents(p: _Profile) -> list[Path]:
    vectors = p.data / "indexes" / "vectors"
    p.configure(chroma_path=vectors, write_lock_path=p.data / "old" / "deeper" / "my.lock")
    p.index(vectors)
    p.file(vectors.parent / "lexical.db")
    (p.data / "old").mkdir()
    return []


def _index_is_the_data_home(p: _Profile) -> list[Path]:
    p.configure(chroma_path=p.data)
    p.index(p.data)
    p.file(p.local / "lexical.db")
    p.file(p.local / "lexical.db-shm")
    return [p.file(p.local / "mine.txt")]


def _pages_in_the_data_home(p: _Profile) -> list[Path]:
    p.data_root(p.data)
    p.pages(p.data)
    return []


def _place_in_kept_models(p: _Profile) -> list[Path]:
    p.configure(chroma_path=p.data / "models" / "vectors")
    p.index(p.data / "models" / "vectors")
    p.file(p.data / "logs" / "cortex.log")
    return [p.data / "models" / "vectors" / "chroma.sqlite3"]


def _documents_in_the_data_home(p: _Profile) -> list[Path]:
    notes = p.data / "my-notes"
    p.configure(notes)
    p.index(p.data / "chroma_db")
    return [p.file(notes / "mine.md")]


def _documents_are_the_data_home(p: _Profile) -> list[Path]:
    p.configure(p.data)
    p.index(p.data / "chroma_db")
    return [p.file(p.data / "mine.md")]


def _index_under_the_documents(p: _Profile) -> list[Path]:
    index = p.documents / ".index"
    p.configure(chroma_path=index)
    p.index(index)
    return [p.file(index / "secret.txt"), index / "chroma.sqlite3"]


def _index_in_the_documents_folder(p: _Profile) -> list[Path]:
    p.configure(chroma_path=p.documents)
    p.index(p.documents)
    return [p.documents / "chroma.sqlite3"]


def _index_and_lock_in_the_settings_folder(p: _Profile) -> list[Path]:
    p.configure(chroma_path=p.settings / "index", write_lock_path=p.settings / "w.lock")
    p.index(p.settings / "index")
    p.file(p.settings / "lexical.db")
    p.file(p.settings / "w.lock", "")
    return []


def _spelled_documents_in_the_data_home(p: _Profile) -> list[Path]:
    notes = p.data / "logs" / "my-docs"
    p.configure(Path("  " + str(notes)))
    return [p.file(notes / "mine.md")]


def _settings_named_by_variables(p: _Profile) -> list[Path]:
    deeper = p.file(p.settings / "profiles" / "work" / "confluence.toml", "")
    p.environ["CORTEX_CONFLUENCE_CONFIG_PATH"] = str(deeper)
    mine = p.file(p.root / "hand" / "pages.toml", "")
    p.environ["CORTEX_INGESTION_CONFIG_PATH"] = str(mine)
    return [mine]


# Every folder of Cortex, with a file Cortex wrote there and one of the user.
_FOLDERS_OF_CORTEX = (
    ("chroma_db", "chroma.sqlite3"),
    ("chroma_db_rebuild", "chroma.sqlite3"),
    ("chroma_probe/e5", "lot6d-checkpoint.json"),
    ("logs", "cortex.log.2"),
    ("metrics", "usage.jsonl"),
    ("daemon", "token"),
    ("run", "cortex-v1.sock"),
    ("ingestion/doc", "current.json"),
    ("migration-backups/metadata-v2-20260101T000000Z", "backup-manifest.json"),
    ("migration-backups/metadata-v2-20260101T000000Z/chroma", "chroma.sqlite3"),
)


def _a_document_in_every_folder(p: _Profile) -> list[Path]:
    documents = []
    for folder, ours in _FOLDERS_OF_CORTEX:
        p.file(p.data / folder / ours)
        documents.append(p.file(p.data / folder / "my-document.pdf"))
    return documents


def _documents_without_settings(p: _Profile) -> list[Path]:
    documents = _a_document_in_every_folder(p)
    (p.settings / "config.toml").unlink()
    return documents


# layout, exit code of the two runs, whether the settings are still there
_LAYOUTS: dict[str, tuple[Callable[[_Profile], list[Path]], int, int, bool]] = {
    "default": (_default, EXIT_OK, EXIT_OK, False),
    "user_file_in_data_home": (_user_file_in_data, EXIT_ERROR, EXIT_ERROR, False),
    "user_file_in_settings": (_user_file_in_settings, EXIT_ERROR, EXIT_ERROR, False),
    "user_files_in_data_root": (_user_files_in_data_root, EXIT_OK, EXIT_OK, False),
    "user_files_in_index": (_user_files_in_index_folder, EXIT_OK, EXIT_OK, False),
    "index_in_local_app_data": (_index_in_local_app_data, EXIT_ERROR, EXIT_ERROR, True),
    "everything_nested": (_everything_nested, EXIT_OK, EXIT_OK, False),
    "lock_in_documents": (_lock_in_documents, EXIT_ERROR, EXIT_ERROR, True),
    "live_link": (_live_link, EXIT_ERROR, EXIT_ERROR, True),
    "dead_link": (_dead_link, EXIT_OK, EXIT_OK, False),
    "documents_are_the_profile": (_documents_are_the_profile, EXIT_OK, EXIT_OK, False),
    "empty_parents": (_empty_parents, EXIT_OK, EXIT_OK, False),
    "index_is_the_data_home": (_index_is_the_data_home, EXIT_OK, EXIT_OK, False),
    "pages_in_the_data_home": (_pages_in_the_data_home, EXIT_OK, EXIT_OK, False),
    "place_in_kept_models": (_place_in_kept_models, EXIT_ERROR, EXIT_ERROR, True),
    "documents_in_data_home": (_documents_in_the_data_home, EXIT_ERROR, EXIT_ERROR, True),
    "documents_are_data_home": (_documents_are_the_data_home, EXIT_ERROR, EXIT_ERROR, True),
    "index_under_documents": (_index_under_the_documents, EXIT_ERROR, EXIT_ERROR, True),
    "index_is_documents": (_index_in_the_documents_folder, EXIT_ERROR, EXIT_ERROR, True),
    "index_in_settings": (_index_and_lock_in_the_settings_folder, EXIT_OK, EXIT_OK, False),
    "spelled_documents": (_spelled_documents_in_the_data_home, EXIT_ERROR, EXIT_ERROR, True),
    "settings_by_variable": (_settings_named_by_variables, EXIT_OK, EXIT_OK, False),
    "document_in_every_folder": (_a_document_in_every_folder, EXIT_ERROR, EXIT_ERROR, False),
    "documents_without_settings": (_documents_without_settings, EXIT_ERROR, EXIT_ERROR, False),
}


def _assert_no_advice_loses_documents(p: _Profile, output: str) -> None:
    """No line asks to delete what holds, is or lies in documents or a system."""
    assert "delete it yourself" not in output
    documents = [p.documents, p.data / "my-notes", p.data / "logs" / "my-docs"]
    if f"kb_path = {json.dumps(str(p.profile))}" in _settings_text(p):
        documents.append(p.profile)
    system = [p.profile, p.roaming, p.local, Path(p.profile.anchor)]
    for line in output.splitlines():
        if not line.startswith("  ") or "   (" not in line:
            continue
        name, note = line[2:].split("   (", 1)
        path = Path(name)
        risky = path in system or any(
            path == folder or folder in path.parents or path in folder.parents
            for folder in documents
        )
        if risky:
            allowed = note.replace("delete this file", "").replace("delete the link", "")
            allowed = allowed.replace("delete only these", "")
            assert "delete" not in allowed, line


def _settings_text(p: _Profile) -> str:
    settings = p.settings / "config.toml"
    return settings.read_text(encoding="utf-8") if settings.is_file() else ""


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_the_preview_is_what_the_run_does(
    profile: _Profile, layout: str, capsys: pytest.CaptureFixture[str]
) -> None:
    build, first, second, settings_stay = _LAYOUTS[layout]
    mine = [profile.note, *build(profile)]
    before = snapshot(profile.root)

    code, preview = profile.purge("--dry-run")
    assert code == EXIT_OK
    assert snapshot(profile.root) == before
    _assert_no_advice_loses_documents(profile, _text(preview, capsys))
    code, done = profile.purge("--yes")
    after = snapshot(profile.root)

    assert code == first, _text(done, capsys)
    _assert_no_advice_loses_documents(profile, _text(done, capsys))
    assert preview.removed_paths == done.removed_paths
    assert preview.skipped_paths == done.skipped_paths
    assert preview.failed_paths == done.failed_paths
    assert after <= before
    assert before - after == under(before, done.removed_paths)
    for path in (*done.skipped_paths, *done.failed_paths):
        assert Path(path) in after or not Path(path).is_absolute()
    # Whatever is left in the folders of Cortex is named.
    named = [Path(path) for path in (*done.skipped_paths, *done.failed_paths)]
    for entry in after:
        if profile.data in entry.parents or profile.settings in entry.parents:
            assert any(
                entry == item or item in entry.parents or entry in item.parents for item in named
            ), entry
    assert all(path in after for path in mine), _text(done, capsys)
    present = layout != "documents_without_settings"
    assert (profile.settings / "config.toml").is_file() is (settings_stay and present)

    again, repeated = profile.purge("--yes")
    output = _text(repeated, capsys)

    assert again == second, output
    _assert_no_advice_loses_documents(profile, output)
    assert repeated.removed_paths == []
    assert snapshot(profile.root) == after
    assert output.splitlines()[0] == (
        "Cortex purge: done."
        if second == EXIT_OK
        else "Cortex purge: not everything could be deleted."
    )
    if settings_stay:
        assert str(profile.settings) in repeated.skipped_paths
        assert "then run purge again" in output


def test_the_kept_lines_say_what_stays_and_how_to_finish(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    _index_in_local_app_data(profile)

    _code, report = profile.purge("--yes")

    [line] = [
        line
        for line in _text(report, capsys).splitlines()
        if line.startswith(f"  {profile.local}   (")
    ]
    assert "it is a drive or a system folder" in line
    assert f"remove the setting chroma_path from {profile.settings / 'config.toml'}" in line


def test_a_folder_with_files_of_the_user_is_named_once_and_is_not_a_failure(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    _user_files_in_index_folder(profile)

    code, report = profile.purge("--yes")

    work = profile.root / "work" / "index"
    assert code == EXIT_OK
    assert report.verified_clean
    assert report.skipped_paths == [str(work)]
    assert f"  {work}   (holds files that Cortex did not create)" in _text(report, capsys)


def _dead_index_link(p: _Profile) -> Path:
    p.data.mkdir()
    dead = dead_drive() + "nothing\\index"
    make_link(p.data / "chroma_db", Path(dead))
    return p.data / "chroma_db"


def _dead_index_named(p: _Profile) -> Path:
    dead = dead_drive() + "nothing\\index"
    p.configure(chroma_path=dead)
    return Path(dead)


def _dead_index_both(p: _Profile) -> Path:
    link = _dead_index_link(p)
    p.configure(chroma_path=link)
    return link


# A drive that is not there exists only where drives have letters.
if os.name == "nt":

    @pytest.mark.parametrize("build", [_dead_index_link, _dead_index_named, _dead_index_both])
    def test_an_index_on_a_missing_drive_keeps_the_settings_at_every_run(
        profile: _Profile,
        build: Callable[[_Profile], Path],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        named = build(profile)

        _code, preview = profile.purge("--dry-run")
        assert preview.failed_paths == [str(named)]
        for _run in range(2):
            code, report = profile.purge("--yes")
            output = _text(report, capsys)

            assert code == EXIT_ERROR
            assert report.failed_paths == [str(named)]
            assert report.skipped_paths == [str(profile.settings)]
            assert "Cannot be reached:" in output
            assert dead_drive() in output
            assert (profile.settings / "config.toml").is_file()
            if named.parent == profile.data:
                assert os.path.lexists(named)


@pytest.mark.parametrize("setting", ["chroma_path", "data_root"])
def test_a_share_that_refuses_is_reported_and_the_rest_is_purged(
    profile: _Profile,
    setting: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    share = "\\\\refusing-share\\data\\index" if os.name == "nt" else "/refusing-share/index"
    if setting == "chroma_path":
        profile.configure(chroma_path=share)
    else:
        profile.data_root(share)
    profile.file(profile.data / "logs" / "cortex.log")

    def refusing(real: Callable[..., Any]) -> Callable[..., Any]:
        def call(path: Any = ".", *args: Any, **kwargs: Any) -> Any:
            if "refusing-share" in str(path):
                raise OSError(22, "The user name or password is incorrect", str(path), 1326)
            return real(path, *args, **kwargs)

        return call

    monkeypatch.setattr(os, "lstat", refusing(os.lstat))
    monkeypatch.setattr(os, "scandir", refusing(os.scandir))
    if os.name == "nt":
        real = vars(ntpath)["_getfinalpathname"]
        monkeypatch.setattr(ntpath, "_getfinalpathname", refusing(real))
    for key, value in profile.environ.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(purge_command, "_default_stop_daemon", lambda _env: "not_running")

    _code, preview = profile.purge("--dry-run")
    assert preview.failed_paths == [share]
    for _run in range(2):
        code, report = purge_command.run_purge(
            ["--yes", "--keep-credentials", "--json"],
            environ=profile.environ,
            stop_daemon_fn=lambda _env: "not_running",
        )
        assert report is not None
        assert code == EXIT_ERROR
        assert json.loads(report.model_dump_json())["failed_paths"] == [share]
        assert (profile.settings / "config.toml").is_file()
        assert not (profile.data / "logs").exists()
    assert "Cannot be reached:" in _text(report, capsys)


@pytest.mark.parametrize("name", ["chroma_path", "write_lock_path", "data_root"])
def test_a_relative_path_is_never_deleted(
    profile: _Profile, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = profile.root / "other-program"
    profile.index(other / "chroma_db")
    profile.pages(other / "chroma_db")
    profile.file(other / "lexical.db")
    profile.file(other / "w.lock", "")
    value = "w.lock" if name == "write_lock_path" else "chroma_db"
    if name == "data_root":
        profile.data_root(value)
    else:
        profile.configure(**{name: value})
    monkeypatch.chdir(other)
    before = snapshot(other)

    for _run in range(2):
        code, report = profile.purge("--yes")

        assert code == EXIT_ERROR
        assert report.failed_paths == [value]
        assert "its place depends on the program that reads it" in report.notes[value]
        assert snapshot(other) == before
        assert (profile.settings / "config.toml").is_file()


def test_what_changes_before_the_lock_is_read_again(profile: _Profile) -> None:
    moved = profile.root / "moved"

    def stop(_env: object) -> str:
        profile.configure(chroma_path=moved)
        profile.index(moved)
        return "stopped"

    code, report = purge_command.run_purge(
        ["--yes", "--keep-credentials"], environ=profile.environ, stop_daemon_fn=stop
    )

    assert report is not None
    assert code == EXIT_OK
    assert not moved.exists()


@pytest.mark.parametrize("role", ["present", "variable"])
def test_a_documents_folder_that_is_gone_from_the_data_home_protects_nothing(
    profile: _Profile, role: str
) -> None:
    gone = profile.data / "my-notes"
    if role == "present":
        profile.configure(gone)
    else:
        profile.environ["CORTEX_KB_PATH"] = str(gone)
    profile.index(profile.data / "chroma_db")

    code, report = profile.purge("--yes")

    assert code == EXIT_OK, report
    assert not profile.data.exists()


@pytest.mark.parametrize("models", ["Models", "MODELS"])
def test_the_models_are_kept_whatever_the_case_of_their_name(
    profile: _Profile, models: str
) -> None:
    weights = profile.file(profile.data / models / "weights.onnx")

    code, report = profile.purge("--yes")

    # On a system where names differ by case, it is a folder of the user.
    ignores_case = os.name == "nt"
    assert code == (EXIT_OK if ignores_case else EXIT_ERROR)
    assert report.models_preserved is ignores_case
    assert weights.is_file()


@pytest.mark.parametrize("target", ["live", "gone"])
def test_a_data_home_that_is_a_link_is_judged_by_its_target(
    profile: _Profile, target: str
) -> None:
    elsewhere = profile.root / "elsewhere"
    profile.index(elsewhere / "chroma_db")
    make_link(profile.data, elsewhere)
    if target == "gone":
        for path in sorted(elsewhere.rglob("*"), key=lambda item: -len(item.parts)):
            path.rmdir() if path.is_dir() else path.unlink()
        elsewhere.rmdir()

    code, report = profile.purge("--yes")

    if target == "live":
        assert code == EXIT_ERROR
        assert str(profile.data) in report.skipped_paths
        assert str(elsewhere) in report.notes[str(profile.data)]
        assert (elsewhere / "chroma_db" / "chroma.sqlite3").is_file()
    else:
        assert code == EXIT_OK
        assert not os.path.lexists(profile.data)


def test_a_custom_settings_file_in_the_settings_folder_goes_with_it(
    profile: _Profile,
) -> None:
    custom = profile.file(profile.settings / "work.toml", 'credential_target = "cortex-work"\n')
    profile.environ["CORTEX_CONFLUENCE_CONFIG_PATH"] = str(custom)

    code, _report = profile.purge("--yes")

    assert code == EXIT_OK
    assert not profile.settings.exists()


def test_a_place_is_absent_only_when_its_drive_answers(tmp_path: Path) -> None:
    assert place_state(tmp_path / "nothing" / "below") == "absent"
    assert place_state(tmp_path) == "present"
    if os.name == "nt":
        assert place_state(dead_drive() + "nothing") == "unreachable"
    link = tmp_path / "link"
    target = tmp_path / "target"
    target.mkdir()
    make_link(link, target)
    target.rmdir()
    # Below a link, the place is where the link points.
    assert place_state(link / "index") == "absent"
    assert place_state(link) == "absent"


def test_the_names_of_the_downloaded_pages_match_their_writer(profile: _Profile) -> None:
    root = profile.root / "pages"
    profile.data_root(root)
    profile.pages(root)
    profile.file(root / "doc" / ingestion_constants.LOCK_FILE_NAME, "")
    for name in (
        ingestion_constants.CURRENT_POINTER_FILE_NAME,
        ingestion_constants.HEALTH_FILE_NAME,
    ):
        assert (root / "doc" / name).is_file()
    generations = root / "doc" / ingestion_constants.GENERATIONS_DIRECTORY_NAME
    profile.file(generations / f"{ingestion_constants.PENDING_PREFIX}one" / "half.md")

    code, _report = profile.purge("--yes")

    assert code == EXIT_OK
    assert not root.exists()
    assert "ingestion" in CORTEX_DATA_ENTRIES
