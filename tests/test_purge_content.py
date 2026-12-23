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
"""A file is deleted only when Cortex recognizes that file."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

import purge_command
from confluence_writer.constants import EXIT_ERROR, EXIT_OK
from folder_guard import plain_path, reset_leftovers, reset_refusal
from tests.test_purge_parity import _Profile, _text, profile
from tests.tree_tools import make_link

__all__ = ["profile"]

_MINE = "Cortex did not create it; to finish: move it elsewhere, then run purge again"
_REFUSED = (
    "Windows refuses access to it; to finish: give your account access to this folder, "
    "then run purge again"
)
_SEGMENT = "0f8fad5b-d9cb-469f-a165-70867728950e"
_SEGMENT_FILES = ("data_level0.bin", "header.bin", "length.bin", "link_lists.bin")


def _purge(p: _Profile, capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, str]:
    code, report = p.purge("--yes", *arguments)
    return code, _text(report, capsys)


def _line(output: str, path: Path) -> str:
    [line] = [line for line in output.splitlines() if line.startswith(f"  {path}   (")]
    return line.split("   (", 1)[1].removesuffix(")")


def _files(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


# -- downloaded pages


def test_published_pages_go_whole(profile: _Profile, capsys: pytest.CaptureFixture[str]) -> None:
    profile.pages(profile.data / "ingestion")
    profile.file(profile.data / "ingestion" / "doc" / "generations" / ".pending-x" / "half.md")

    code, output = _purge(profile, capsys)

    assert code == EXIT_OK, output
    assert not profile.data.exists()


def test_a_document_in_the_pages_is_kept_and_named(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    generation = profile.pages(profile.data / "ingestion")
    generations = generation.parent
    mine = [
        profile.file(generations / "my report.md"),
        profile.file(generations / "mine" / "z.md"),
        profile.file(generation / "annot.md"),
        profile.file(generation / "documents" / "space" / "contract.pdf"),
    ]

    code, output = _purge(profile, capsys)

    assert code == EXIT_ERROR
    assert all(path.is_file() for path in mine), output
    assert _files(generations) == {path.relative_to(generations).as_posix() for path in mine}
    assert _line(output, generation / "annot.md") == _MINE
    assert _line(output, generation / "documents" / "space" / "contract.pdf") == _MINE
    assert _line(output, generations / "mine") == _MINE


@pytest.mark.parametrize("damage", ["absent", "not_a_manifest", "other_folder"])
def test_nothing_goes_from_a_generation_without_a_valid_manifest(
    profile: _Profile, damage: str, capsys: pytest.CaptureFixture[str]
) -> None:
    generation = profile.pages(profile.data / "ingestion")
    if damage == "absent":
        (generation / "manifest.json").unlink()
    elif damage == "not_a_manifest":
        (generation / "manifest.json").write_text('{"name": "mine"}', encoding="utf-8")
    else:
        generation = generation.rename(generation.with_name("copy-of-pages"))
    before = _files(generation)

    code, output = _purge(profile, capsys)

    assert code == EXIT_ERROR
    assert _files(generation) == before
    assert _line(output, generation) == _MINE


def test_a_folder_of_work_named_for_the_pages_keeps_its_files(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    work = profile.root / "work"
    profile.data_root(work)
    mine = [
        profile.file(work / "doc" / "generations" / "family tree.docx"),
        profile.file(work / "doc" / "current.json", '{"mine": 1}'),
        profile.file(work / "doc" / "source-health.json", "my notes"),
        profile.file(work / "doc" / "sync.lock", "my notes"),
    ]

    _code, output = _purge(profile, capsys)

    assert all(path.is_file() for path in mine), output


# -- copies, models, segments


def test_a_restore_copy_and_old_models_keep_what_is_not_cortex_s(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = profile.data / "chroma_db.pre-restore-20260101T000000Z"
    old = profile.data / "models.retired-2"
    profile.index(copy)
    profile.file(old / "models--x" / "weights.bin")
    mine = [
        profile.file(copy / "notes.md"),
        profile.file(old / "me.jpg"),
        profile.file(profile.data / "models.retired notes.md"),
    ]

    code, output = _purge(profile, capsys)

    assert code == EXIT_ERROR
    assert all(path.is_file() for path in mine), output
    assert not (copy / "chroma.sqlite3").exists() and not (old / "models--x").exists()
    assert all(_line(output, path) == _MINE for path in mine)


def test_included_models_keep_what_is_not_a_model(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    models = profile.data / "models"
    for name in (
        "models--org--name/snapshots/a/model.onnx",
        ".locks/x.lock",
        "licenses/Apache-2.0.txt",
        "CACHEDIR.TAG",
        "manifest.json",
        "is-ABC12.tmp",
    ):
        profile.file(models / name)
    index = models / "idx"
    profile.configure(chroma_path=index)
    profile.index(index)
    mine = [
        profile.file(models / "model note.md"),
        profile.file(models / "tmp" / "draft.md"),
        profile.file(index / "c.md"),
    ]

    code, output = _purge(profile, capsys, "--include-models")

    assert code == EXIT_ERROR
    assert _files(models) == {path.relative_to(models).as_posix() for path in mine}, output
    assert _line(output, index / "c.md") == _MINE


def test_the_advice_to_include_the_models_ends(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    index = profile.data / "models" / "idx"
    profile.configure(chroma_path=index)
    profile.index(index)

    first, _output = _purge(profile, capsys)
    second, output = _purge(profile, capsys, "--include-models")

    assert (first, second) == (EXIT_ERROR, EXIT_OK), output
    assert not profile.data.exists()


def test_a_segment_that_holds_a_document_loses_only_its_own_files(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    segment = profile.data / "chroma_db" / _SEGMENT
    for name in _SEGMENT_FILES:
        profile.file(segment / name)
    mine = profile.file(segment / "inseg.md")

    code, output = _purge(profile, capsys)

    assert code == EXIT_ERROR
    assert _files(segment) == {"inseg.md"}
    assert _line(output, mine) == _MINE


# -- locks and empty folders


@pytest.mark.parametrize("where", ["documents", "outside", "data_home"])
def test_a_lock_setting_that_names_a_document_keeps_it(
    profile: _Profile, where: str, capsys: pytest.CaptureFixture[str]
) -> None:
    folders = {
        "documents": profile.documents,
        "outside": profile.root / "work",
        "data_home": profile.data / "logs",
    }
    report = profile.file(folders[where] / "report.md", "a long text")
    config = profile.settings / "config.toml"
    profile.configure(profile.documents)
    with config.open("a", encoding="utf-8") as stream:
        stream.write(f"write_lock_path = {json.dumps(str(report))}\n")

    code, output = _purge(profile, capsys)

    assert code == EXIT_ERROR
    assert report.read_text(encoding="utf-8") == "a long text"
    assert _line(output, report).endswith(
        "not a lock file of Cortex; to finish: remove the setting write_lock_path from "
        f"{config}, then run purge again"
    )
    assert report not in reset_leftovers(profile.environ, config).entries


def test_an_empty_lock_that_a_setting_names_is_cortex_s(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = profile.file(profile.root / "work" / "w.lock", "")
    profile.environ["CORTEX_WRITE_LOCK_PATH"] = str(lock)

    code, output = _purge(profile, capsys)

    assert code == EXIT_OK, output
    assert not lock.exists()


def test_empty_folders_do_not_stop_a_purge(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    for folder in (profile.data / "My folder" / "idx", profile.settings / "idx" / "deeper"):
        folder.mkdir(parents=True)

    found = reset_leftovers(profile.environ, profile.settings / "config.toml")
    code, output = _purge(profile, capsys)

    assert found.foreign == ()
    assert found.folders.index(profile.data / "My folder" / "idx") < found.folders.index(
        profile.data / "My folder"
    )
    assert code == EXIT_OK, output
    assert not profile.data.exists() and not profile.settings.exists()


# -- a profile behind a link


@pytest.mark.parametrize("moved", ["local", "app_data"])
def test_a_link_above_the_cortex_folders_is_not_judged(
    profile: _Profile, moved: str, capsys: pytest.CaptureFixture[str]
) -> None:
    link = profile.local if moved == "local" else profile.local.parent
    target = profile.root / "drive" / link.name
    target.parent.mkdir()
    link.rename(target)
    make_link(link, target)
    lock = profile.data / "chroma_db.write.lock"
    profile.configure(chroma_path=profile.data / "chroma_db", write_lock_path=lock)
    profile.index(profile.data / "chroma_db")
    profile.file(lock, "")
    profile.file(profile.data / "logs" / "cortex.log")

    code, output = _purge(profile, capsys)

    assert code == EXIT_OK, output
    assert not profile.data.exists() and not profile.settings.exists()


# -- texts


def test_a_folder_that_refuses_access_is_not_to_be_reconnected(
    profile: _Profile,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    logs = profile.data / "logs"
    profile.file(logs / "cortex.log")
    scan = os.scandir

    def refused(path: str | os.PathLike[str]) -> object:
        if Path(path) == logs:
            raise PermissionError(13, "Access is denied", str(path))
        return scan(path)

    monkeypatch.setattr(os, "scandir", refused)

    code, output = _purge(profile, capsys)
    found = reset_leftovers(profile.environ, profile.settings / "config.toml")

    assert code == EXIT_ERROR
    assert _line(output, logs) == _REFUSED
    assert found.foreign == ()


def test_a_read_only_file_of_cortex_is_deleted(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    profile.index(profile.data / "chroma_db")
    marked = [
        profile.file(profile.data / "logs" / "cortex.log"),
        profile.data / "chroma_db" / "chroma.sqlite3",
        profile.settings / "config.toml",
    ]
    for path in marked:
        os.chmod(path, stat.S_IREAD)

    code, output = _purge(profile, capsys)

    assert code == EXIT_OK, output
    assert not any(path.exists() for path in marked)


def test_a_refusal_that_is_not_the_read_only_mark_says_what_to_do(
    profile: _Profile,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    log = profile.file(profile.data / "logs" / "cortex.log")
    unlink = Path.unlink

    def refused(path: Path, missing_ok: bool = False) -> None:
        if path == log:
            error = PermissionError(13, "Access is denied", str(path))
            error.winerror = 5
            raise error
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refused)

    code, output = _purge(profile, capsys)

    assert code == EXIT_ERROR
    assert _line(output, log) == (
        "Windows refuses access; to finish: give your account access to this file, "
        "then run purge again"
    )


def test_a_file_in_place_of_the_service_folder_is_named(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    service = profile.file(profile.data / "daemon")

    code, report = purge_command.run_purge(
        ["--yes", "--keep-credentials"],
        environ=profile.environ,
        stop_daemon_fn=lambda _env: "not_running",
    )

    assert code == EXIT_ERROR and report is None
    assert capsys.readouterr().err == (
        f"Cortex purge stopped: {service} is a file, and Cortex needs a folder of that "
        "name.\nNothing was deleted. Move that file elsewhere, then run purge again.\n"
    )
    assert service.is_file()


def test_models_that_are_a_link_say_so(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    target = profile.root / "elsewhere"
    target.mkdir()
    profile.data.mkdir(parents=True, exist_ok=True)
    make_link(profile.data / "models", target)

    code, output = _purge(profile, capsys, "--include-models")

    assert code == EXIT_ERROR
    assert _line(output, profile.data / "models").startswith(
        f"a link, its content is still in {target}; to finish: delete the link"
    )


def test_what_the_service_removed_on_its_way_out_is_reported(profile: _Profile) -> None:
    token = profile.file(profile.data / "daemon" / "token")
    profile.file(profile.data / "daemon" / "mine.md")

    def stop(_environ: object) -> str:
        token.unlink()
        return "stopped"

    _code, report = purge_command.run_purge(
        ["--yes", "--keep-credentials"], environ=profile.environ, stop_daemon_fn=stop
    )

    assert report is not None
    assert str(token) in report.removed_paths


def test_a_looping_link_as_documents_folder_does_not_raise(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    loop = profile.root / "loop"
    make_link(loop, loop)
    profile.configure(loop)
    profile.file(profile.data / "logs" / "cortex.log")

    code, output = _purge(profile, capsys, "--dry-run")

    assert code == EXIT_OK, output


def test_a_linked_data_home_has_no_line_for_the_empty_pages(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    target = profile.root / "real"
    (target / "ingestion" / "doc").mkdir(parents=True)
    profile.data.parent.mkdir(parents=True, exist_ok=True)
    make_link(profile.data, target)

    _code, output = _purge(profile, capsys)

    assert "ingestion" not in output


@pytest.mark.parametrize("setting", ["chroma_path", "data_root", "both"])
def test_following_delete_only_these_ends_with_nothing_left(
    profile: _Profile, setting: str, capsys: pytest.CaptureFixture[str]
) -> None:
    documents = profile.documents
    mine = profile.file(documents / "mine.md")
    if setting != "data_root":
        profile.configure(chroma_path=documents)
        profile.index(documents)
        for name in _SEGMENT_FILES:
            profile.file(documents / _SEGMENT / name)
        for number in range(6):
            profile.file(documents / f"{number:08d}-d9cb-469f-a165-70867728950e" / "header.bin")
    if setting != "chroma_path":
        profile.data_root(documents)
        profile.pages(documents)

    code, output = _purge(profile, capsys)

    assert code == EXIT_ERROR
    note = _line(output, documents)
    listed = note.split("only these are Cortex's: ", 1)[1].split("; to finish: ", 1)[0]
    assert "to finish: delete only these, remove " in note and " more" not in listed
    if setting != "chroma_path":
        assert "doc" in listed.split(", ")
    for name in listed.split(", "):
        path = documents / name
        if path.is_dir():
            for child in sorted(path.rglob("*"), reverse=True):
                child.unlink() if child.is_file() else child.rmdir()
            path.rmdir()
        else:
            path.unlink()
    assert _files(documents) == {mine.name, "guide.md"}
    profile.configure(documents)
    (profile.settings / "ingestion.toml").unlink(missing_ok=True)
    assert _purge(profile, capsys)[0] == EXIT_OK


@pytest.mark.skipif(sys.platform != "win32", reason="Windows long path prefix")
def test_a_long_prefix_typed_with_slashes_is_read(tmp_path: Path) -> None:
    assert plain_path(f"//?/{tmp_path.as_posix()}") == str(tmp_path)


# -- what a reset is told


def test_a_reset_reads_copies_and_old_models_entry_by_entry(profile: _Profile) -> None:
    copy = profile.data / "chroma_db.pre-restore-20260101T000000Z"
    old = profile.data / "models.retired-2"
    profile.index(copy)
    weights = profile.file(old / "models--x" / "weights.bin")
    mine = [profile.file(copy / "notes.md"), profile.file(old / "me.jpg")]
    mine.append(profile.file(profile.data / "models.retired notes.md"))

    found = reset_leftovers(profile.environ, profile.settings / "config.toml")

    assert set(found.foreign) == set(mine)
    assert {copy / "chroma.sqlite3", weights.parents[0]} <= set(found.entries)
    assert copy not in found.entries and old not in found.entries
    assert {copy, old} <= set(found.folders)
    assert not found.pages


def test_a_reset_is_told_of_downloaded_pages(profile: _Profile) -> None:
    generation = profile.pages(profile.data / "ingestion")

    found = reset_leftovers(profile.environ, profile.settings / "config.toml")

    assert found.pages
    assert generation in found.entries


def test_the_index_left_elsewhere_is_named_by_its_files(profile: _Profile) -> None:
    index = profile.documents / "index"
    profile.configure(chroma_path=index)
    profile.file(profile.documents / "mine.md")
    config = profile.settings / "config.toml"
    index.mkdir()
    empty = reset_leftovers(profile.environ, config).elsewhere

    profile.index(index)
    profile.file(index / _SEGMENT / "header.bin")
    profile.file(profile.documents / "lexical.db")
    present = reset_leftovers(profile.environ, config).elsewhere

    assert empty == ()
    assert present == (
        f"{index} (only these are Cortex's: {_SEGMENT}, chroma.sqlite3)",
        f"{profile.documents} (only these are Cortex's: lexical.db)",
    )


def test_a_reset_says_how_to_move_documents_out_of_the_data_home(profile: _Profile) -> None:
    profile.file(profile.data / "mine.md")
    profile.configure(profile.data)

    refusal = reset_refusal(profile.environ, profile.settings / "config.toml")

    assert refusal is not None
    assert (
        f"move your documents out of {profile.data}, run: cortex config set --kb-path "
        "<their new folder>, then try again"
    ) in refusal


def test_moving_the_named_document_away_ends_with_exit_zero(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    generation = profile.pages(profile.data / "ingestion")
    mine = profile.file(generation / "annot.md")

    code, output = _purge(profile, capsys)

    assert code == EXIT_ERROR
    assert f"  {generation}\n" not in output
    mine.rename(profile.root / "annot.md")
    code, output = _purge(profile, capsys)
    assert code == EXIT_OK, output
    assert not profile.data.exists()
