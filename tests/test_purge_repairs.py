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
"""What purge says never leads to a lost document, and what it judged wrong."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import filelock
import pytest

import config
import purge_command
import usage_metrics
from confluence_writer.constants import EXIT_ERROR, EXIT_LOCKED, EXIT_OK
from daemon_contract import (
    DAEMON_DIRECTORY_NAME,
    DAEMON_LOCK_FILE_NAME,
    SOCKET_FALLBACK_DIRECTORY_NAME,
    SOCKET_FILE_TEMPLATE,
    TOKEN_FILE_NAME,
)
from folder_guard import (
    data_home_tree,
    made_by_cortex,
    place_state,
    plain_path,
    reset_leftovers,
    reset_refusal,
)
from ingestion.credentials import CredentialDeleteError
from tests.test_purge_parity import _FOLDERS_OF_CORTEX, _Profile, _text
from tests.test_purge_parity import profile as profile  # the throwaway profile fixture
from tests.tree_tools import make_link

_VOLUME = "\\\\?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\"
_FOREIGN = "Cortex did not create it; to finish: move it elsewhere, then run purge again"


def _line(output: str, path: Path | str) -> str:
    """Return what follows a path on its own line."""
    [line] = [
        line
        for line in output.splitlines()
        if line == f"  {path}" or line.startswith(f"  {path}   (")
    ]
    return line[len(f"  {path}") :].strip()[1:-1]


def _purged(p: _Profile, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code, report = p.purge("--yes")
    return code, _text(report, capsys)


def _setting(p: _Profile, name: str) -> str:
    return f"the setting {name} from {p.settings / 'config.toml'}"


# -- what each line says ----------------------------------------------------


def test_documents_in_the_data_home_are_to_be_moved_out(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    notes = profile.data / "my-notes"
    profile.file(notes / "mine.md")
    profile.configure(notes)

    _code, output = _purged(profile, capsys)

    assert _line(output, profile.data) == (
        f"your documents folder is {notes}; to finish: move your documents folder "
        f"out of {profile.data}, then run purge again"
    )


def test_a_data_home_that_is_the_documents_folder_says_how_to_leave_it(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    profile.file(profile.data / "mine.md")
    profile.configure(profile.data)

    _code, output = _purged(profile, capsys)

    assert _line(output, profile.data) == (
        f"your documents folder is {profile.data}; to finish: move your documents "
        f"out of {profile.data}, run: cortex config set --kb-path <their new folder>, "
        "then run purge again"
    )


def test_a_held_index_folder_names_only_the_files_of_cortex(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    profile.configure(chroma_path=profile.documents)
    profile.index(profile.documents)
    for number in range(5):
        (profile.documents / f"1111111{number}-2222-3333-4444-555555555555").mkdir()

    _code, output = _purged(profile, capsys)

    assert _line(output, profile.documents) == (
        f"your documents folder is {profile.documents}; only these are Cortex's: "
        "0f8fad5b-d9cb-469f-a165-70867728950e, "
        "11111110-2222-3333-4444-555555555555, "
        "11111111-2222-3333-4444-555555555555, "
        "11111112-2222-3333-4444-555555555555, "
        "11111113-2222-3333-4444-555555555555, "
        "11111114-2222-3333-4444-555555555555, "
        "chroma.sqlite3; "
        f"to finish: delete only these, remove {_setting(profile, 'chroma_path')}, "
        "then run purge again"
    )


def test_a_held_lock_file_may_be_deleted(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    lock = profile.file(profile.documents / "w.lock", "")
    profile.configure(write_lock_path=lock)

    _code, output = _purged(profile, capsys)

    assert _line(output, lock) == (
        f"your documents folder is {profile.documents}; to finish: delete this file, "
        f"or remove {_setting(profile, 'write_lock_path')}, then run purge again"
    )


def test_a_link_is_to_be_deleted_and_not_its_target(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    target = profile.root / "elsewhere"
    profile.index(target)
    profile.data.mkdir()
    make_link(profile.data / "chroma_db", target)

    _code, output = _purged(profile, capsys)

    assert _line(output, profile.data / "chroma_db") == (
        f"a link, its content is still in {target}; to finish: "
        "delete the link, not what it points to, "
        "then run purge again"
    )


def test_files_of_the_user_are_named_one_by_one(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    note = profile.file(profile.data / "notes.txt")
    copy = profile.file(profile.settings / "confluence.toml.bak-old")
    folder = profile.file(profile.settings / "profiles" / "work.toml").parent

    code, output = _purged(profile, capsys)

    assert code == EXIT_ERROR
    for path in (note, copy, folder):
        assert _line(output, path) == _FOREIGN
    assert "holds files that Cortex did not create" not in output


@pytest.mark.parametrize(
    ("source", "change"),
    [
        ("variable", "change the variable CORTEX_KB_PATH"),
        ("section", "change this section folder in {config}"),
    ],
)
def test_the_data_home_as_documents_names_what_to_change(
    profile: _Profile, source: str, change: str, capsys: pytest.CaptureFixture[str]
) -> None:
    profile.file(profile.data / "mine.md")
    if source == "variable":
        profile.environ["CORTEX_KB_PATH"] = str(profile.data)
    else:
        with (profile.settings / "config.toml").open("a", encoding="utf-8") as stream:
            stream.write(f"[section_roots]\nwork = {json.dumps(str(profile.data))}\n")

    _code, output = _purged(profile, capsys)

    expected = change.format(config=profile.settings / "config.toml")
    assert _line(output, profile.data).endswith(
        f"to finish: move your documents out of {profile.data}, {expected}, then run purge again"
    )


def test_documents_in_a_settings_folder_reached_through_a_link(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    # The whole roaming folder is elsewhere, as a redirected profile is.
    elsewhere = profile.root / "redirected"
    profile.roaming.rename(elsewhere)
    make_link(profile.roaming, elsewhere)
    note = profile.file(profile.settings / "notes" / "mine.md")
    profile.configure(note.parent)

    code, output = _purged(profile, capsys)

    assert code == EXIT_ERROR
    assert note.is_file()
    assert _line(output, note.parent) == f"your documents folder is {note.parent}; {_FOREIGN}"


def test_a_held_lock_of_the_downloads_says_to_wait(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    old = profile.root / "old"
    profile.data_root(old)
    lock = profile.file(profile.data / "ingestion" / "doc" / "sync.lock", "")

    with filelock.FileLock(str(lock), preserve_lock_file=True):
        code, report = purge_command.run_purge(
            ["--yes", "--keep-credentials"],
            environ=profile.environ,
            stop_daemon_fn=lambda _env: "not_running",
        )

    assert code == EXIT_LOCKED and report is None
    assert (
        "Close your AI tools, or wait until the download of Confluence pages ends, then try again."
    ) in capsys.readouterr().err


def test_the_names_cortex_writes_are_recognized(profile: _Profile) -> None:
    written = [
        profile.data / "logs" / config.LOG_FILE_NAME,
        profile.data / "logs" / f"{config.LOG_FILE_NAME}.{config.LOG_BACKUP_COUNT}",
        profile.data / "logs" / config.LOG_LOCK_FILE_NAME,
        profile.data / "logs" / (config.LOG_FILE_NAME + config.LOG_ROTATION_TEMP_SUFFIX),
        profile.data / "logs" / f"cortex{config.LOG_ROTATION_TEMP_SUFFIX}",
        profile.data / usage_metrics.METRICS_DIRNAME / usage_metrics.METRICS_FILENAME,
        profile.data / usage_metrics.METRICS_DIRNAME / usage_metrics.METRICS_LOCK_FILENAME,
        profile.data / usage_metrics.METRICS_DIRNAME / ".usage-abc.tmp",
        profile.data / DAEMON_DIRECTORY_NAME / DAEMON_LOCK_FILE_NAME,
        profile.data / DAEMON_DIRECTORY_NAME / TOKEN_FILE_NAME,
        profile.data / DAEMON_DIRECTORY_NAME / ".token.abc",
        profile.data
        / SOCKET_FALLBACK_DIRECTORY_NAME
        / SOCKET_FILE_TEMPLATE.format(protocol=1, suffix="-test"),
    ]
    for path in written:
        profile.file(path)

    assert set(data_home_tree(profile.data).entries) == set(written)


def test_a_reset_is_told_every_file_and_folder_of_cortex(profile: _Profile) -> None:
    ours, mine = [], []
    for folder, name in _FOLDERS_OF_CORTEX:
        ours.append(profile.file(profile.data / folder / name))
        mine.append(profile.file(profile.data / folder / "my-document.pdf"))
    ours.append(profile.file(profile.data / "lexical.db"))
    profile.file(profile.settings / "config.toml", "not = valid = toml")

    found = reset_leftovers(profile.environ, profile.settings / "config.toml")
    # What the reset does with it: whole entries, then files, then empty folders.
    for child in list(profile.data.iterdir()):
        if made_by_cortex(child.name) and child not in found.foreign:
            child.unlink()
    for entry in found.entries:
        entry.unlink()
    for folder in found.folders:
        if not any(folder.iterdir()):
            folder.rmdir()

    service = profile.data / DAEMON_DIRECTORY_NAME
    assert all(path.is_file() for path in mine)
    assert not any(path.is_file() for path in ours if path.parent != service)
    assert set(found.foreign) == set(mine)


def test_a_reset_leaves_the_service_link_to_its_caller(profile: _Profile) -> None:
    target = profile.root / "elsewhere"
    target.mkdir()
    profile.data.mkdir(parents=True, exist_ok=True)
    make_link(profile.data / DAEMON_DIRECTORY_NAME, target)

    found = reset_leftovers(profile.environ, profile.settings / "config.toml")

    assert found.entries == ()
    assert len(found.links) == 1


def test_a_reset_keeps_a_folder_under_the_name_of_a_file(profile: _Profile) -> None:
    profile.file(profile.data / "lexical.db" / "mine.md")
    (profile.data / "lexical.db-wal").mkdir()

    found = reset_leftovers(profile.environ, profile.settings / "config.toml")

    assert found.foreign == (profile.data / "lexical.db",)


@pytest.mark.parametrize(
    ("written", "plain"),
    [
        ("  \\\\?\\C:/notes ", "C:/notes"),
        ("\\\\?\\UNC\\server\\share", "\\\\server\\share"),
    ],
)
def test_a_long_path_prefix_and_blanks_are_not_part_of_a_folder(written: str, plain: str) -> None:
    assert plain_path(written) == plain


def test_a_settings_folder_that_is_a_link_says_to_delete_the_link(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    target = profile.root / "elsewhere"
    profile.settings.rename(target)
    make_link(profile.settings, target)

    code, output = _purged(profile, capsys)

    assert code == EXIT_ERROR
    assert (target / "config.toml").is_file()
    assert _line(output, profile.settings) == (
        f"a link, its content is still in {target}; to finish: "
        "delete the link, not what it points to, then run purge again"
    )


def test_the_default_pages_folder_stays_the_default_when_a_setting_names_it(
    profile: _Profile,
) -> None:
    profile.data_root(profile.data / "ingestion")
    mine = profile.file(profile.data / "ingestion" / "mine.md")

    found = reset_leftovers(profile.environ, profile.settings / "config.toml")

    assert found.foreign == (mine,) and found.named == ()


def test_a_search_file_beside_the_index_is_never_said_to_be_deleted(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    index = profile.documents / ".index"
    profile.configure(chroma_path=index)
    profile.index(index)
    beside = profile.file(profile.documents / "lexical.db")

    _code, output = _purged(profile, capsys)

    assert beside.is_file()
    assert _line(output, profile.documents) == (
        f"your documents folder is {profile.documents}; only these are Cortex's: "
        "lexical.db; to finish: delete only these, remove "
        f"{_setting(profile, 'chroma_path')}, then run purge again"
    )


def test_a_relative_settings_file_names_its_variable(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    profile.environ["CORTEX_CONFLUENCE_CONFIG_PATH"] = "work.toml"

    _code, output = _purged(profile, capsys)

    assert _line(output, "work.toml") == (
        "relative path: its place depends on the program that reads it; to finish: "
        "remove the variable CORTEX_CONFLUENCE_CONFIG_PATH, then run purge again"
    )


def test_the_question_follows_the_list_of_what_goes(
    profile: _Profile,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    profile.file(profile.data / "notes.txt")
    asked: list[str] = []

    def answer(prompt: str) -> str:
        asked.append(prompt)
        return "no"

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(purge_command.sys.stdin, "isatty", lambda: True)

    purge_command.run_purge(
        ["--keep-credentials"],
        environ=profile.environ,
        stop_daemon_fn=lambda _env: "not_running",
    )

    shown = capsys.readouterr().out
    assert shown.index("It will keep:") < shown.index("Cortex purge will delete:")
    assert asked == ["Type 'purge' to delete what is listed under 'Cortex purge will delete': "]


@pytest.mark.parametrize(
    ("winerror", "expected"),
    [
        (
            32,
            "a program is using it: close your AI tools and any program that has it "
            "open, then run purge again",
        ),
        (
            33,
            "a program is using it: close your AI tools and any program that has it "
            "open, then run purge again",
        ),
        (
            5,
            "Windows refuses access; to finish: give your account access to this file, "
            "then run purge again",
        ),
    ],
)
def test_a_file_that_cannot_be_deleted_says_why(
    profile: _Profile,
    winerror: int,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    held = profile.file(profile.data / "lexical.db")
    real = Path.unlink

    def unlink(path: Path, missing_ok: bool = False) -> None:
        if path == held:
            error = PermissionError(13, "Access is denied", str(path))
            error.winerror = winerror
            raise error
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    code, output = _purged(profile, capsys)

    assert code == EXIT_ERROR
    assert _line(output, held) == expected
    assert f"  {profile.data}\n" not in output


def test_a_token_that_stays_says_how_to_remove_it(
    profile: _Profile,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Refusing:
        def delete(self, target: str) -> bool:
            raise CredentialDeleteError("no session")

    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)

    code, report = purge_command.run_purge(
        ["--yes"],
        environ=profile.environ,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=Refusing(),
    )

    assert report is not None and code == EXIT_ERROR
    assert (
        "could not be deleted; sign in to this computer directly and run purge again, "
        "or run it with --keep-credentials and remove the token in Windows Credential "
        "Manager"
    ) in _text(report, capsys)


@pytest.mark.parametrize("place", ["absent", "empty"])
def test_an_index_that_is_not_there_in_the_models_gets_no_line(
    profile: _Profile, place: str, capsys: pytest.CaptureFixture[str]
) -> None:
    vectors = profile.data / "models" / "vectors"
    profile.file(profile.data / "models" / "weights.onnx")
    if place == "empty":
        vectors.mkdir()
    profile.configure(chroma_path=vectors)

    code, output = _purged(profile, capsys)

    assert code == EXIT_OK, output
    assert "kept models folder" not in output


# -- a volume mounted in a folder ---------------------------------------------


def _mount(monkeypatch: pytest.MonkeyPatch, mounted: Path, *, answers: bool) -> None:
    """Make one link read as a mounted volume, which only an administrator can make."""
    readlink, stat = os.readlink, os.stat

    def read(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path) == str(mounted):
            return _VOLUME
        return readlink(path, *args, **kwargs)

    def look(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        silent = str(path) in (str(mounted), _VOLUME)
        if silent and not answers and kwargs.get("follow_symlinks", True):
            raise OSError(1167, "The device is not connected", str(path))
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", read)
    monkeypatch.setattr(os, "stat", look)


def _mounted_chroma_db(p: _Profile) -> tuple[Path, Path]:
    p.data.mkdir()
    return p.data / "chroma_db", p.data / "chroma_db"


def _mounted_data_home(p: _Profile) -> tuple[Path, Path]:
    return p.data, p.data


def _mounted_chroma_path(p: _Profile) -> tuple[Path, Path]:
    mounted = p.root / "mount"
    p.configure(chroma_path=mounted)
    return mounted, mounted


def _mounted_data_root(p: _Profile) -> tuple[Path, Path]:
    mounted = p.root / "mount"
    p.data_root(mounted)
    return mounted, mounted


@pytest.mark.parametrize("answers", [True, False], ids=["answers", "silent"])
@pytest.mark.parametrize(
    "build",
    [_mounted_chroma_db, _mounted_data_home, _mounted_chroma_path, _mounted_data_root],
)
def test_a_mounted_volume_is_never_taken_for_an_empty_place(
    profile: _Profile,
    build: Callable[[_Profile], tuple[Path, Path]],
    answers: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mounted, named = build(profile)
    volume = profile.root / "volume"
    if build is _mounted_data_root:
        profile.pages(volume)
    else:
        profile.index(volume)
    make_link(mounted, volume)
    _mount(monkeypatch, mounted, answers=answers)

    assert place_state(mounted) == ("present" if answers else "unreachable")
    _code, preview = profile.purge("--dry-run")
    code, report = profile.purge("--yes")

    assert code == EXIT_ERROR, _text(report, capsys)
    assert preview.removed_paths == report.removed_paths
    assert preview.skipped_paths == report.skipped_paths
    assert preview.failed_paths == report.failed_paths
    assert report.notes[str(named)] == (
        "a volume is mounted there; to finish: remove this path in Disk Management, "
        "then run purge again"
    )
    listed = report.skipped_paths if answers else report.failed_paths
    assert str(named) in listed
    assert str(named) not in report.removed_paths
    assert os.path.lexists(mounted)


# -- two spellings of a documents folder ----------------------------------------


def _blank(path: Path) -> str:
    return "  " + str(path)


def _extended(path: Path) -> str:
    return "\\\\?\\" + str(path)


def _administrative_share(path: Path) -> str:
    drive, rest = os.path.splitdrive(str(path))
    return f"\\\\localhost\\{drive[0].lower()}${rest}"


_SPELLINGS: list[Callable[[Path], str]] = [_blank]
if os.name == "nt":
    _SPELLINGS.append(_extended)
    if os.path.isdir(_administrative_share(Path.cwd())):
        _SPELLINGS.append(_administrative_share)


@pytest.mark.parametrize("role", ["kb_path", "section_root"])
@pytest.mark.parametrize("spelled", _SPELLINGS)
def test_another_spelling_does_not_escape_the_documents_guard(
    profile: _Profile,
    role: str,
    spelled: Callable[[Path], str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    notes = profile.data / "logs" / "my-docs"
    note = profile.file(notes / "mine.md")
    if role == "kb_path":
        profile.configure(Path(spelled(notes)))
    else:
        profile.configure()
        with (profile.settings / "config.toml").open("a", encoding="utf-8") as stream:
            stream.write(f"[section_roots]\nwork = {json.dumps(spelled(notes))}\n")

    assert reset_refusal(profile.environ, profile.settings / "config.toml") is not None
    code, output = _purged(profile, capsys)

    assert code == EXIT_ERROR, output
    assert note.is_file()
    assert "your documents folder is" in output


# -- the folder of the downloaded pages -----------------------------------------


def test_documents_put_in_the_pages_folder_are_kept(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = profile.data / "ingestion"
    profile.pages(pages)
    note = profile.file(pages / "my-docs" / "contract.pdf")

    code, output = _purged(profile, capsys)

    assert code == EXIT_ERROR
    assert note.is_file()
    assert not (pages / "doc").exists()
    assert _line(output, pages / "my-docs") == _FOREIGN


# -- settings files that a variable names ----------------------------------------


def test_the_settings_of_the_pages_written_by_hand_are_kept(
    profile: _Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    mine = profile.file(profile.root / "hand" / "pages.toml", "")
    profile.environ["CORTEX_INGESTION_CONFIG_PATH"] = str(mine)

    code, output = _purged(profile, capsys)

    assert code == EXIT_OK, output
    assert mine.is_file()
    assert not profile.settings.exists()
    assert _line(output, mine) == (
        "you wrote this file; to make Cortex forget it, remove the variable "
        "CORTEX_INGESTION_CONFIG_PATH"
    )


def test_a_settings_file_deeper_in_the_folder_does_not_take_its_namesake(
    profile: _Profile,
) -> None:
    named = profile.file(profile.settings / "profiles" / "work.toml", "")
    mine = profile.file(profile.settings / "work.toml")
    copy = profile.file(profile.settings / "work.toml.bak")
    profile.environ["CORTEX_CONFLUENCE_CONFIG_PATH"] = str(named)

    code, _report = profile.purge("--yes")

    assert code == EXIT_ERROR
    assert mine.is_file() and copy.is_file()
    assert not named.parent.exists()


def test_both_places_of_the_downloaded_pages_are_purged(profile: _Profile) -> None:
    old = profile.root / "old"
    new = profile.root / "new"
    profile.data_root(old)
    profile.pages(old)
    profile.pages(new)
    profile.environ["CORTEX_INGESTION_DATA_ROOT"] = str(new)

    code, _report = profile.purge("--yes")

    assert code == EXIT_OK
    assert not old.exists() and not new.exists()


def test_a_folder_the_system_says_is_the_data_home_is_guarded_as_such(
    profile: _Profile, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A spelling no rewriting knows, as an administrative share is.
    alias = profile.root / "alias"
    profile.file(alias / "my-docs" / "placeholder")
    note = profile.file(profile.data / "my-docs" / "mine.md")
    profile.file(profile.data / "logs" / "cortex.log")
    profile.configure(alias / "my-docs")
    real = os.path.samefile
    pair = {os.path.normcase(str(alias)), os.path.normcase(str(profile.data))}

    def samefile(first: Any, second: Any) -> bool:
        if {os.path.normcase(str(first)), os.path.normcase(str(second))} == pair:
            return True
        return real(first, second)

    monkeypatch.setattr(os.path, "samefile", samefile)

    assert reset_refusal(profile.environ, profile.settings / "config.toml") is not None
    code, _report = profile.purge("--yes")

    assert code == EXIT_ERROR
    assert note.is_file()
