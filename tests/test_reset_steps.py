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
"""A reset stops before it breaks something, and says where it stopped."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import filelock
import pytest

import setup_config
import setup_wizard
from tests.test_folder_guard import _Home, _reset
from tests.test_setup_safety import _isolated_variables
from tests.tree_tools import make_link, snapshot
from user_config import CortexConfigError

_SEGMENT = "01234567-89ab-cdef-0123-456789abcdef"
# Another program that holds a file it was opened with in the plain way.
_HOLDER = "import sys; f = open(sys.argv[1]); print('held', flush=True); sys.stdin.read()"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Home:
    for name in [name for name in os.environ if name.startswith("CORTEX_")]:
        monkeypatch.delenv(name)
    for name, value in _isolated_variables(tmp_path).items():
        monkeypatch.setenv(name, value)
    (tmp_path / "profile").mkdir()
    built = _Home(tmp_path)
    monkeypatch.setattr(setup_config, "CORTEX_CONFIG_PATH", built.config)
    monkeypatch.setattr(
        "purge_command._default_stop_daemon",
        lambda environ: built.stops.append("stop") or "not_running",
    )
    return built


def _link_remark(target: Path, link: Path) -> str:
    """Return the line about a removed link as it is printed, cut when long."""
    line = setup_wizard._LINK_LEFT.format(target=target, link=link)
    return setup_wizard._remark(line)


def _set_up_again(home: _Home) -> int:
    return _reset(home, "--kb-path", str(home.outside))


def _index_files(home: _Home) -> Path:
    """Give the index a vector folder, which is listed before the database."""
    segment = home.data_home / "chroma_db" / _SEGMENT / "data_level0.bin"
    segment.parent.mkdir(parents=True)
    segment.write_text("vectors", encoding="utf-8")
    (home.data_home / "lexical.db").write_text("words", encoding="utf-8")
    return segment


def _refuse_to_delete(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    real: Callable[..., None] = os.unlink

    def unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        if os.path.basename(os.fspath(path)) == name:
            raise PermissionError(13, "in use", os.fspath(path))
        real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)


def test_a_read_only_settings_file_stops_the_reset_first(
    home: _Home, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = home.write(home.settings(home.outside))
    home.config.chmod(stat.S_IREAD)
    try:
        assert _set_up_again(home) == 1
    finally:
        home.config.chmod(stat.S_IREAD | stat.S_IWRITE)

    out = capsys.readouterr().out
    assert f"[FAIL] The settings file cannot be changed ({home.config}): " in out
    assert "Nothing was deleted." in out
    assert home.stops == []
    assert home.index.exists()
    assert home.config.read_bytes() == settings


def test_an_unreadable_settings_file_never_costs_the_documents_it_names(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    note = home.note(home.data_home / "logs" / "notes")
    home.write(home.settings(note.parent))
    real = Path.open

    def refuse(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == home.config:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", refuse)

    assert _set_up_again(home) == 1

    assert "The settings file cannot be changed (" in capsys.readouterr().out
    assert note.exists()
    assert home.index.exists()
    assert home.stops == []


def test_an_index_in_use_stops_the_reset_before_any_deletion(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write(home.settings(home.outside))
    _index_files(home)
    before = snapshot(home.data_home / "chroma_db")
    _refuse_to_delete(monkeypatch, "chroma.sqlite3")

    assert _set_up_again(home) == 1

    out = capsys.readouterr().out
    assert (
        "[FAIL] Nothing of the index or the settings was deleted. A program is "
        "using the index: close your AI tools, then try again."
    ) in out
    assert snapshot(home.data_home / "chroma_db") == before
    assert (home.data_home / "lexical.db").exists()


def test_a_later_failure_says_that_the_index_may_be_partly_gone(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write(home.settings(home.outside))
    _index_files(home)
    _refuse_to_delete(monkeypatch, "lexical.db")

    assert _set_up_again(home) == 1

    out = capsys.readouterr().out
    assert (
        "[FAIL] Could not finish the reset: a part of the index may already be "
        "deleted. Close your AI tools, run: cortex daemon stop --wait, then try "
        f"again. Failed path: '{home.data_home / 'lexical.db'}'."
    ) in out


@pytest.mark.parametrize("root", ["default", "inside", "outside"])
def test_a_running_download_stops_only_a_reset_that_would_delete_its_pages(
    home: _Home, root: str, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = home.data_home / "ingestion"
    home.write(home.settings(home.outside))
    if root != "default":
        pages = pages / "other" if root == "inside" else home.root / "pages"
        home.config.with_name("ingestion.toml").write_text(
            f"data_root = {json.dumps(str(pages))}\n", encoding="utf-8"
        )
    lock = pages / "doc" / "sync.lock"
    lock.parent.mkdir(parents=True)

    with filelock.FileLock(lock, timeout=0):
        code = _set_up_again(home)

    out = capsys.readouterr().out
    refused = (
        "[FAIL] Nothing was deleted. A download of Confluence pages is running: "
        "wait until it ends, then try again."
    )
    if root == "outside":
        assert code == 0, out
        assert refused not in out
    else:
        assert code == 1, out
        assert refused in out
        assert home.index.exists()


def test_a_held_settings_file_stops_the_reset_first(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if os.name != "nt":
        # Only Windows keeps an open file from being replaced or deleted.
        def held(path: Path, target: Path) -> Path:
            raise PermissionError(13, "in use", str(path))

        monkeypatch.setattr(Path, "replace", held)
    settings = home.write(home.settings(home.outside))
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(home.config)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        assert _set_up_again(home) == 1
    finally:
        holder.communicate(timeout=60)

    line = capsys.readouterr().out.strip()
    assert line.startswith(f"[FAIL] The settings file cannot be changed ({home.config}): ")
    assert "Nothing was deleted." in line
    assert home.stops == []
    assert home.index.exists()
    assert home.config.read_bytes() == settings


@pytest.mark.parametrize("first_gone", [False, True], ids=["first", "second"])
def test_every_index_database_goes_before_anything_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_gone: bool
) -> None:
    data_home = tmp_path / "local" / "Cortex"
    other = data_home / "place" / "chroma.sqlite3"
    other.parent.mkdir(parents=True)
    other.write_text("index", encoding="utf-8")
    if first_gone:
        (data_home / "chroma_db").mkdir()
        (data_home / "chroma_db" / "chroma.sqlite3").write_text("x", encoding="utf-8")
    words = data_home / "lexical.db"
    words.write_text("words", encoding="utf-8")
    real = os.unlink

    def unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        if str(path) == str(other):
            raise PermissionError(13, "in use", str(path))
        real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)

    with pytest.raises(CortexConfigError) as refused:
        setup_config.reset_user_state(
            config_path=tmp_path / "roaming" / "Cortex" / "config.toml",
            data_home=data_home,
            also=(other,),
        )

    expected = "Could not finish the reset" if first_gone else "Nothing of the index"
    assert str(refused.value).startswith(expected)
    assert words.exists()


def test_a_folder_goes_only_when_the_named_files_left_it_empty(tmp_path: Path) -> None:
    data_home = tmp_path / "local" / "Cortex"
    for folder in ("full", "bare"):
        (data_home / folder).mkdir(parents=True)
        (data_home / folder / "ours").write_text("x", encoding="utf-8")
    (data_home / "full" / "mine.md").write_text("mine", encoding="utf-8")

    setup_config.reset_user_state(
        config_path=tmp_path / "roaming" / "Cortex" / "config.toml",
        data_home=data_home,
        also=(data_home / "full" / "ours", data_home / "bare" / "ours"),
        emptied=(data_home / "full", data_home / "bare"),
    )

    assert sorted(path.name for path in data_home.rglob("*")) == ["full", "mine.md"]


def test_the_service_folder_loses_only_the_files_of_the_service(home: _Home) -> None:
    home.write(home.settings(home.outside))
    folder = home.data_home / "daemon"
    folder.mkdir()
    for name in ("token", ".token.abc", "mine.md"):
        (folder / name).write_text("x", encoding="utf-8")

    assert _set_up_again(home) == 0

    assert [path.name for path in folder.iterdir()] == ["mine.md"]


def test_a_removed_link_is_named_even_when_a_folder_took_its_place(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write(home.settings(home.outside))
    target = home.root / "elsewhere"
    target.mkdir()
    link = home.data_home / "logs"
    make_link(link, target)
    real = setup_wizard.reset_user_state

    def reset_then_make_again(**kwargs: Any) -> setup_config.ResetResult:
        result = real(**kwargs)
        link.mkdir(parents=True, exist_ok=True)
        return result

    monkeypatch.setattr(setup_wizard, "reset_user_state", reset_then_make_again)

    assert _set_up_again(home) == 0

    out = capsys.readouterr().out
    assert _link_remark(target, link) in out.splitlines()


def test_the_documents_are_named_before_a_linked_settings_folder(
    home: _Home, capsys: pytest.CaptureFixture[str]
) -> None:
    note = home.note(home.data_home / "my-notes")
    home.write(home.settings(note.parent))
    target = home.root / "moved"
    home.config.parent.rename(target)
    make_link(home.config.parent, target)

    assert _set_up_again(home) == 1

    out = capsys.readouterr().out
    assert "The documents folder is inside the Cortex data folder (" in out
    assert note.exists()


def test_a_volume_mounted_on_the_data_home_is_said_in_words(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write(home.settings(home.outside))
    target = home.root / "moved"
    home.data_home.rename(target)
    make_link(home.data_home, target)
    real = os.readlink

    def volume(path: Any, *args: Any, **kwargs: Any) -> str:
        if str(path) == str(home.data_home):
            return "\\\\?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\"
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", volume)

    assert _set_up_again(home) == 1

    out = capsys.readouterr().out
    assert f"A volume is mounted at {home.data_home}: remove this path in Disk" in out
    assert "Volume{" not in out
    assert home.stops == []


def test_a_sync_is_not_taken_for_a_download(
    home: _Home, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write(home.settings(home.outside))
    lock = home.data_home / "ingestion" / "doc" / "sync.lock"
    lock.parent.mkdir(parents=True)

    with (
        filelock.FileLock(lock, timeout=0),
        filelock.FileLock(home.data_home / "chroma_db.write.lock", timeout=0),
    ):
        assert _set_up_again(home) == 1

    out = capsys.readouterr().out
    assert "Nothing was deleted. Close your AI tools, run: cortex daemon stop" in out
    assert "download" not in out


def test_the_deletion_takes_only_what_cortex_wrote(tmp_path: Path) -> None:
    config = tmp_path / "roaming" / "Cortex" / "config.toml"
    data_home = tmp_path / "local" / "Cortex"
    (data_home / "models").mkdir(parents=True)
    for name in ("mine.txt", "lexical.db", "chroma_db.write.lock"):
        (data_home / name).write_text("x", encoding="utf-8")

    setup_config.reset_user_state(
        config_path=config, data_home=data_home, keep=("lexical.db",)
    )

    assert sorted(path.name for path in data_home.iterdir()) == [
        "lexical.db",
        "mine.txt",
        "models",
    ]


def test_what_arrives_during_a_reset_is_kept_and_named(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write(home.settings(home.outside))
    late = home.data_home / "late.txt"
    real = setup_wizard.reset_leftovers

    def list_then_write(*args: Any) -> Any:
        found = real(*args)
        late.write_text("mine", encoding="utf-8")
        return found

    monkeypatch.setattr(setup_wizard, "reset_leftovers", list_then_write)

    assert _set_up_again(home) == 0

    assert late.read_text(encoding="utf-8") == "mine"
    assert f"[WARN] Kept (not created by Cortex): {late}" in capsys.readouterr().out


def _refusing_link(
    home: _Home, monkeypatch: pytest.MonkeyPatch, name: str
) -> tuple[Path, Path]:
    """Link a data folder to a target that refuses to answer."""
    target = home.root / "elsewhere"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    link = home.data_home / name
    make_link(link, target)
    real = os.stat

    def refuse(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if kwargs.get("follow_symlinks", True) and str(path) == str(link):
            raise OSError(22, "The user name or password is incorrect", str(link), 1326)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", refuse)
    return link, target


def test_a_link_whose_target_refuses_is_removed(
    home: _Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.write(home.settings(home.outside))
    link, target = _refusing_link(home, monkeypatch, "logs")

    assert _set_up_again(home) == 0

    assert not os.path.lexists(link)
    assert (target / "keep.txt").exists()


def test_a_linked_folder_to_empty_is_never_asked_for_its_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_home = tmp_path / "local" / "Cortex"
    data_home.mkdir(parents=True)
    built = _Home.__new__(_Home)
    built.root, built.data_home = tmp_path, data_home
    link, _target = _refusing_link(built, monkeypatch, "place")

    setup_config.reset_user_state(
        config_path=tmp_path / "roaming" / "Cortex" / "config.toml",
        data_home=data_home,
        keep=("place",),
        emptied=(link,),
    )

    assert os.path.lexists(link)


def test_a_reset_that_fails_still_names_the_links_it_removed(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write(home.settings(home.outside))
    target = home.root / "elsewhere"
    target.mkdir()
    link = home.data_home / "logs"
    make_link(link, target)
    _refuse_to_delete(monkeypatch, "config.toml")

    assert _set_up_again(home) == 1

    out = capsys.readouterr().out
    assert _link_remark(target, link) in out.splitlines()
    assert "Could not finish the reset" in out


@pytest.mark.parametrize("linked", ["data", "settings"])
def test_a_linked_cortex_folder_is_refused_before_anything_stops(
    home: _Home, linked: str, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write(home.settings(home.outside))
    folder = home.data_home if linked == "data" else home.config.parent
    target = home.root / "moved"
    folder.rename(target)
    make_link(folder, target)
    before = snapshot(target)

    assert _set_up_again(home) == 1

    out = capsys.readouterr().out
    advice = (
        f"Remove the link (its content stays in {target}), then run the Cortex "
        "installer again: it puts the search model back."
        if linked == "data"
        else "Put a normal folder with a copy of its content in its place, then try again."
    )
    assert f"[FAIL] Nothing was deleted. {folder} is a link to {target}. {advice}" in out
    assert ("Remove the link" in out) == (linked == "data")
    assert home.stops == []
    assert snapshot(target) == before


def test_a_system_error_ends_in_one_failure_line(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = Path.iterdir

    def refuse(path: Path) -> Any:
        if path == home.data_home:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(Path, "iterdir", refuse)

    assert _set_up_again(home) == 1

    out = capsys.readouterr().out
    assert "[FAIL] The setup could not finish: " in out
    assert "Permission denied" in out
    assert "Run cortex setup again." in out
    assert home.index.exists()
