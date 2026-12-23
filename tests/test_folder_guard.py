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
"""A reset never deletes documents, and says so before anything is touched."""

from __future__ import annotations

import json
import os
from pathlib import Path

import filelock
import pytest

import config_command
import index_record
import offline_models
import purge_command
import setup_config
import setup_wizard
import usage_metrics
from folder_guard import CORTEX_DATA_ENTRIES, reset_refusal
from ingestion.config import INGESTION_DIRECTORY_NAME
from tests.test_setup_safety import _isolated_variables
from tests.tree_tools import dead_drive, make_link, snapshot
from user_config import CortexConfigError, load_user_config

_NOTE = "my own words"


class _Home:
    """A throwaway profile whose data home holds an index."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.data_home = root / "local" / "Cortex"
        self.config = root / "roaming" / "Cortex" / "config.toml"
        self.index = self.data_home / "chroma_db" / "chroma.sqlite3"
        self.index.parent.mkdir(parents=True)
        self.index.write_text("index", encoding="utf-8")
        self.outside = root / "documents"
        self.outside.mkdir()
        self.stops: list[str] = []

    def write(self, content: str | bytes) -> bytes:
        data = content.encode("utf-8") if isinstance(content, str) else content
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_bytes(data)
        return data

    def settings(self, folder: Path | str, extra: str = "") -> str:
        return f"schema_version = 1\nkb_path = {json.dumps(str(folder))}\n{extra}"

    def note(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "note.md"
        path.write_text(_NOTE, encoding="utf-8")
        return path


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
        purge_command,
        "_default_stop_daemon",
        lambda environ: built.stops.append("stop") or "not_running",
    )
    return built


def _reset(home: _Home, *extra: str) -> int:
    return setup_wizard.main(["--yes", "--reset", "--no-index", "--clients", "none", *extra])


def _case(home: _Home, case: str) -> tuple[bytes, Path]:
    """Write the settings of one refused case; return them and the user's note."""
    inside = home.data_home / "my-notes"
    if case == "folder_is_the_data_home":
        note = home.note(home.data_home)
        content = home.settings(home.data_home)
    elif case == "folder_inside":
        note = home.note(inside)
        content = home.settings(inside)
    elif case == "other_case_and_separator":
        if os.name != "nt":
            pytest.skip("folder names differ by case on this system")
        note = home.note(inside)
        content = home.settings(str(inside).upper() + os.sep)
    elif case == "mounted_section":
        note = home.note(inside)
        content = home.settings(
            home.outside,
            'included_sections = ["knowledge"]\n'
            f"[section_roots]\nknowledge = {json.dumps(str(inside))}\n",
        )
    elif case == "section_folder":
        note = home.note(home.data_home / "my-notes")
        content = home.settings(home.data_home.parent, 'included_sections = ["Cortex"]\n')
    elif case == "damaged_by_backslashes":
        note = home.note(home.data_home / "logs" / "notes")
        content = f'schema_version = 1\nkb_path = "{note.parent}"\n'
    elif case == "damaged_mount":
        note = home.note(home.data_home / "logs" / "notes")
        content = f'this is not TOML [\n[section_roots]\nknowledge = "{note.parent}"\n'
    else:
        raise AssertionError(case)
    return home.write(content), note


_REFUSED = (
    "folder_is_the_data_home",
    "folder_inside",
    "other_case_and_separator",
    "mounted_section",
    "section_folder",
    "damaged_by_backslashes",
    "damaged_mount",
)


def _assert_untouched(home: _Home, settings: bytes, note: Path) -> None:
    assert home.stops == []
    assert home.config.read_bytes() == settings
    assert home.index.exists()
    assert note.read_text(encoding="utf-8") == _NOTE


@pytest.mark.parametrize("case", _REFUSED)
def test_reset_refuses_documents_in_the_data_home(
    home: _Home, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    settings, note = _case(home, case)

    assert _reset(home, "--kb-path", str(home.outside)) == 1

    out = capsys.readouterr().out
    refusal = "The documents folder is inside the Cortex data folder ("
    if case == "folder_is_the_data_home":
        refusal = "The documents folder is the Cortex data folder. To finish: "
    assert refusal in out
    assert "Nothing was deleted." in out
    _assert_untouched(home, settings, note)


@pytest.mark.parametrize("case", _REFUSED)
def test_the_deletion_has_its_own_guard(home: _Home, case: str) -> None:
    settings, note = _case(home, case)

    with pytest.raises(CortexConfigError, match="Nothing was deleted"):
        setup_wizard._stop_service_and_reset()

    _assert_untouched(home, settings, note)


@pytest.mark.parametrize(
    "encoding", ["utf-8-sig", "utf-16", "cp1252"], ids=["bom", "utf16", "cp1252"]
)
def test_a_folder_is_read_from_a_file_in_another_encoding(home: _Home, encoding: str) -> None:
    note = home.note(home.data_home / "logs" / "r\u00e9sum\u00e9")
    settings = home.write(home.settings(note.parent).replace("\\u00e9", "\u00e9").encode(encoding))

    refusal = reset_refusal(os.environ, home.config)

    assert refusal is not None and str(note.parent) in refusal
    assert home.config.read_bytes() == settings


@pytest.mark.parametrize("content", ["not = valid = toml\n", None], ids=["unreadable", "absent"])
def test_unknown_settings_protect_what_cortex_did_not_create(
    home: _Home, content: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    if content is not None:
        home.write(content)
    note = home.note(home.data_home / "my-notes")

    assert _reset(home, "--kb-path", str(home.outside)) == 1

    out = capsys.readouterr().out
    assert f"holds something Cortex did not create ({note.parent})" in out
    assert "The documents folder is inside" not in out
    assert home.stops == []
    assert note.exists() and home.index.exists()


def test_unknown_settings_let_a_reset_remove_what_cortex_created(home: _Home) -> None:
    home.write("not = valid = toml\n")
    for name in (*CORTEX_DATA_ENTRIES, "models.retired-2"):
        (home.data_home / name).mkdir(exist_ok=True)

    assert reset_refusal(os.environ, home.config) is None


@pytest.mark.parametrize("where", ["ancestor", "sibling"])
def test_a_folder_that_only_holds_the_data_home_is_reset(home: _Home, where: str) -> None:
    folder = home.root if where == "ancestor" else home.data_home.parent / "Cortex-KB"
    note = home.note(folder / "mine")
    home.write(home.settings(folder))

    assert _reset(home, "--kb-path", str(folder)) == 0

    assert not home.index.exists()
    assert note.exists()


@pytest.mark.parametrize("source", ["option", "variable"])
def test_reset_refuses_a_new_folder_in_the_data_home(
    home: _Home,
    source: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = home.write(home.settings(home.outside))
    note = home.note(home.data_home / "new-notes")
    extra = ["--kb-path", str(note.parent)]
    if source == "variable":
        monkeypatch.setenv("CORTEX_KB_PATH", str(note.parent))
        extra = []

    assert _reset(home, *extra) == 1

    assert "Nothing was deleted." in capsys.readouterr().out
    _assert_untouched(home, settings, note)


def test_a_caller_of_run_setup_cannot_choose_a_folder_in_the_data_home(
    home: _Home,
) -> None:
    settings = home.write(home.settings(home.outside))
    note = home.note(home.data_home / "new-notes")
    plan = setup_wizard.SetupPlan(
        clients="none",
        build_index=False,
        assume_yes=True,
        reset=True,
        kb_path=str(note.parent),
    )

    with pytest.raises(CortexConfigError, match="Nothing was deleted"):
        setup_wizard.run_setup(plan)

    _assert_untouched(home, settings, note)


def test_a_person_is_told_before_the_reset_question(
    home: _Home, capsys: pytest.CaptureFixture[str]
) -> None:
    settings, note = _case(home, "folder_inside")

    def asked(prompt: str) -> str:
        raise AssertionError(f"asked: {prompt}")

    assert setup_wizard.main(["--reset"], input_fn=asked) == 1

    assert "Nothing was deleted." in capsys.readouterr().out
    _assert_untouched(home, settings, note)


def test_a_typed_folder_in_the_data_home_is_asked_again(home: _Home) -> None:
    inside = home.data_home / "new-notes"
    inside.mkdir()
    answers = iter([str(inside), str(home.outside)])
    lines: list[str] = []

    chosen = setup_wizard._choose_knowledge_base(
        None,
        reset=True,
        assume_yes=False,
        input_fn=lambda _prompt: next(answers),
        output_fn=lines.append,
    )

    assert chosen == str(home.outside)
    assert any("Nothing was deleted." in line for line in lines)


def test_a_failure_after_the_reset_still_says_the_reset_ran(home: _Home) -> None:
    lines: list[str] = []

    def fail(**_arguments: object) -> bool:
        raise CortexConfigError("no room left")

    plan = setup_wizard.SetupPlan(
        clients="none",
        build_index=False,
        assume_yes=True,
        reset=True,
        kb_path=str(home.outside),
    )
    with pytest.raises(CortexConfigError, match="no room left"):
        setup_wizard.run_setup(plan, init_fn=fail, output_fn=lines.append)

    assert lines == [setup_wizard.RESET_DONE_LINE]


def test_the_names_of_the_data_home_match_their_writers(home: _Home) -> None:
    defaults = load_user_config(path=home.config, environ=dict(os.environ))
    written = {
        Path(defaults.chroma_path).name,
        Path(defaults.write_lock_path).name,
        index_record.LEXICAL_FILE_NAME,
        offline_models.MODEL_CACHE_DIRNAME,
        usage_metrics.METRICS_DIRNAME,
        INGESTION_DIRECTORY_NAME,
        "logs",
    }

    assert written <= CORTEX_DATA_ENTRIES


@pytest.mark.parametrize("nested", [False, True], ids=["direct", "nested"])
def test_a_reset_keeps_and_names_what_cortex_did_not_create(
    home: _Home, nested: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    note = home.note(home.data_home / "my-notes")
    chroma = home.data_home / ("indexes/vectors" if nested else "vectors")
    chroma.mkdir(parents=True)
    (chroma / "chroma.sqlite3").write_text("index", encoding="utf-8")
    home.write(home.settings(home.outside, f"chroma_path = {json.dumps(str(chroma))}\n"))

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    out = capsys.readouterr().out
    assert note.read_text(encoding="utf-8") == _NOTE
    assert not home.index.exists() and not chroma.exists()
    [line] = [line for line in out.splitlines() if "Kept (not created by Cortex)" in line]
    assert line.startswith("[WARN] ")
    assert str(note.parent) in line
    assert str(home.data_home / "indexes") not in line
    assert not (home.data_home / "indexes").exists()
    assert str(home.data_home / "vectors") not in line


def test_a_folder_that_does_not_answer_does_not_stop_a_reset(
    home: _Home, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old = str(home.root / "share" / "docs")
    home.write(home.settings(old))
    realpath = os.path.realpath

    def refused(path: str, *, strict: bool = False) -> str:
        if "share" in str(path):
            raise OSError(22, "The user name or password is incorrect", str(path), 1326)
        return realpath(path, strict=strict)

    monkeypatch.setattr(os.path, "realpath", refused)
    monkeypatch.setenv("CORTEX_KB_PATH", old)

    assert config_command.main(["set", "--kb-path", str(home.outside)]) == 0
    assert "CORTEX_KB_PATH is set to" in capsys.readouterr().out

    monkeypatch.delenv("CORTEX_KB_PATH")
    home.write(home.settings(old))
    assert _reset(home, "--kb-path", str(home.outside)) == 0
    assert not home.index.exists()


# A drive that is not there exists only where drives have letters.
_ELSEWHERE = ["present", "unreachable"] if os.name == "nt" else ["present"]


def _warnings(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if "[WARN]" in line]


@pytest.mark.parametrize("data_home", ["present", "absent"])
@pytest.mark.parametrize("index", _ELSEWHERE)
def test_a_reset_names_the_index_it_leaves_elsewhere(
    home: _Home,
    index: str,
    data_home: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if data_home == "absent":
        home.index.unlink()
        home.index.parent.rmdir()
        home.data_home.rmdir()
    if index == "present":
        chroma = home.root / "elsewhere" / "vectors"
        chroma.mkdir(parents=True)
        (chroma / "chroma.sqlite3").write_text("index", encoding="utf-8")
        words = chroma.parent / "lexical.db"
        words.write_text("words", encoding="utf-8")
        named = [str(chroma), str(words)]
    else:
        named = [dead_drive() + "vectors"]
    home.write(home.settings(home.outside, f"chroma_path = {json.dumps(named[0])}\n"))

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    lines = [line for line in _warnings(capsys) if "previous index" in line]
    assert all(line.startswith("[WARN] The previous index was not deleted: ") for line in lines)
    assert all(len(line) < 300 for line in lines)
    assert named[0][:40] in lines[0]
    if index == "present":
        folders = (named[0], str(Path(named[1]).parent))
        files = ("chroma.sqlite3", "lexical.db")
        assert len(lines) == len(folders)
        for line, folder, name in zip(lines, folders, files, strict=True):
            assert folder[:40] in line
            assert name in line
        assert Path(named[0], "chroma.sqlite3").is_file()
        assert Path(named[1]).is_file()


@pytest.mark.parametrize("target", ["gone", "live", *_ELSEWHERE[1:]])
def test_a_reset_removes_a_link_and_says_where_the_content_is(
    home: _Home, target: str, capsys: pytest.CaptureFixture[str]
) -> None:
    link = home.data_home / "chroma_db"
    home.index.unlink()
    link.rmdir()
    elsewhere = home.root / "elsewhere"
    elsewhere.mkdir()
    if target == "unreachable":
        elsewhere = Path(dead_drive() + "vectors")
    make_link(link, elsewhere)
    if target == "gone":
        elsewhere.rmdir()
    elif target == "live":
        (elsewhere / "chroma.sqlite3").write_text("index", encoding="utf-8")
    home.write(home.settings(home.outside))

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    assert not os.path.lexists(link)
    lines = [line for line in _warnings(capsys) if "link was removed" in line]
    if target == "gone":
        assert lines == []
    else:
        [line] = lines
        assert str(elsewhere)[:40] in line and len(line) < 300
        assert ("cannot be reached" in line) is (target == "unreachable")
    if target == "live":
        assert (elsewhere / "chroma.sqlite3").is_file()


@pytest.mark.parametrize("setting", ["chroma_path", "data_root"])
def test_a_reset_deletes_only_its_files_in_a_folder_the_settings_name(
    home: _Home, setting: str, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = home.data_home / "mine"
    ours = folder / ("chroma.sqlite3" if setting == "chroma_path" else "doc/current.json")
    ours.parent.mkdir(parents=True)
    ours.write_text('{"schema_version": 1, "generation_id": "one"}', encoding="utf-8")
    note = home.note(ours.parent)
    value = json.dumps(str(folder))
    if setting == "chroma_path":
        home.write(home.settings(home.outside, f"chroma_path = {value}\n"))
    else:
        home.write(home.settings(home.outside))
        home.config.with_name("ingestion.toml").write_text(
            f"data_root = {value}\n", encoding="utf-8"
        )

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    assert not ours.exists()
    assert note.read_text(encoding="utf-8") == _NOTE
    [line] = [line for line in _warnings(capsys) if "Kept (not created by Cortex)" in line]
    assert str(folder) in line


def test_a_reset_deletes_an_index_that_is_the_data_home(
    home: _Home, capsys: pytest.CaptureFixture[str]
) -> None:
    (home.data_home / "chroma.sqlite3").write_text("index", encoding="utf-8")
    home.write(home.settings(home.outside, f"chroma_path = {json.dumps(str(home.data_home))}\n"))

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    assert not (home.data_home / "chroma.sqlite3").exists()
    assert not any("Kept (not created" in line for line in _warnings(capsys))


@pytest.mark.parametrize("source", ["setting", "variable"])
def test_a_held_configured_write_lock_stops_a_reset(
    home: _Home, source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = home.root / "locks" / "w.lock"
    lock.parent.mkdir()
    extra = ""
    if source == "setting":
        extra = f"write_lock_path = {json.dumps(str(lock))}\n"
    else:
        monkeypatch.setenv("CORTEX_WRITE_LOCK_PATH", str(lock))
    settings = home.write(home.settings(home.outside, extra))

    with filelock.FileLock(str(lock)):
        assert _reset(home, "--kb-path", str(home.outside)) == 1

    assert home.index.exists()
    assert home.config.read_bytes() == settings


def test_a_documents_folder_that_is_gone_does_not_refuse_a_reset(home: _Home) -> None:
    home.write(home.settings(home.data_home / "my-notes"))

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    assert not home.index.exists()


def test_a_new_folder_that_does_not_exist_yet_still_refuses_a_reset(home: _Home) -> None:
    home.write(home.settings(home.outside))
    new = load_user_config(
        path=home.config,
        environ={**os.environ, "CORTEX_KB_PATH": str(home.data_home / "new-notes")},
    )

    refusal = reset_refusal(os.environ, home.config, new_config=new)

    assert refusal is not None and "new-notes" in refusal


def test_damaged_settings_still_name_the_index_in_the_data_home(home: _Home) -> None:
    vectors = home.data_home / "vectors"
    vectors.mkdir()
    (vectors / "chroma.sqlite3").write_text("index", encoding="utf-8")
    home.write(f'kb_path = "\\Notes\\q"\nchroma_path = "{vectors}"\nnot = valid = toml\n')

    assert reset_refusal(os.environ, home.config) is None


def test_a_reset_keeps_the_models_whatever_the_case_of_their_name(home: _Home) -> None:
    # On a system where names differ by case, it is a folder of the user.
    weights = home.note(home.data_home / "Models")
    home.write(home.settings(home.outside))

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    assert weights.is_file()


def test_a_dead_service_folder_link_stops_neither_reset_nor_purge(home: _Home) -> None:
    target = home.root / "gone"
    target.mkdir()
    make_link(home.data_home / "daemon", target)
    target.rmdir()
    home.write(home.settings(home.outside))

    code, _report = purge_command.run_purge(
        ["--yes", "--keep-config", "--keep-credentials"],
        environ=dict(os.environ),
        stop_daemon_fn=lambda _env: "not_running",
    )
    assert code == 0
    assert not os.path.lexists(home.data_home / "daemon")

    home.index.parent.mkdir(parents=True)
    target.mkdir()
    make_link(home.data_home / "daemon", target)
    target.rmdir()
    assert _reset(home, "--kb-path", str(home.outside)) == 0
    assert not any(path.name == "daemon" for path in snapshot(home.root))


def _custom_index_with_a_restore_copy(home: _Home) -> Path:
    """Set the index in another folder of the data home; return the place of a copy."""
    index = home.data_home / "vectors"
    index.mkdir()
    (index / "chroma.sqlite3").write_text("index", encoding="utf-8")
    home.write(home.settings(home.outside, f"chroma_path = {json.dumps(str(index))}\n"))
    return home.data_home / "vectors.pre-restore-20260101T000000Z"


def test_a_reset_keeps_and_names_a_document_in_a_copy_of_a_custom_index(
    home: _Home, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = _custom_index_with_a_restore_copy(home)
    note = home.note(copy)
    (copy / "chroma.sqlite3").write_text("index", encoding="utf-8")

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    assert note.read_text(encoding="utf-8") == _NOTE
    assert not (copy / "chroma.sqlite3").exists()
    [line] = [line for line in _warnings(capsys) if "Kept (not created by Cortex)" in line]
    assert str(copy) in line


def test_a_reset_removes_a_copy_of_a_custom_index_that_holds_only_the_index(
    home: _Home, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = _custom_index_with_a_restore_copy(home)
    copy.mkdir()
    (copy / "chroma.sqlite3").write_text("index", encoding="utf-8")

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    assert not copy.exists()
    assert not any("Kept (not created by Cortex)" in line for line in _warnings(capsys))


def test_a_reset_removes_a_linked_copy_of_a_custom_index_and_not_its_target(
    home: _Home,
) -> None:
    copy = _custom_index_with_a_restore_copy(home)
    target = home.root / "elsewhere"
    home.note(target)
    (target / "chroma.sqlite3").write_text("index", encoding="utf-8")
    make_link(copy, target)
    before = snapshot(target)

    assert _reset(home, "--kb-path", str(home.outside)) == 0

    assert not os.path.lexists(copy)
    assert snapshot(target) == before
