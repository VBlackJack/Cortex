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
    return setup_wizard.main(
        ["--yes", "--reset", "--no-index", "--clients", "none", *extra]
    )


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
        content = home.settings(
            home.data_home.parent, 'included_sections = ["Cortex"]\n'
        )
    elif case == "damaged_by_backslashes":
        note = home.note(home.data_home / "logs" / "notes")
        content = f'schema_version = 1\nkb_path = "{note.parent}"\n'
    elif case == "damaged_mount":
        note = home.note(home.data_home / "logs" / "notes")
        content = (
            "this is not TOML [\n[section_roots]\n"
            f'knowledge = "{note.parent}"\n'
        )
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
    assert "The documents folder is inside the Cortex data folder (" in out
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
def test_a_folder_is_read_from_a_file_in_another_encoding(
    home: _Home, encoding: str
) -> None:
    note = home.note(home.data_home / "logs" / "r\u00e9sum\u00e9")
    settings = home.write(home.settings(note.parent).replace("\\u00e9", "\u00e9").encode(encoding))

    refusal = reset_refusal(os.environ, home.config)

    assert refusal is not None and str(note.parent) in refusal
    assert home.config.read_bytes() == settings


@pytest.mark.parametrize(
    "content", ["not = valid = toml\n", None], ids=["unreadable", "absent"]
)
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
def test_a_folder_that_only_holds_the_data_home_is_reset(
    home: _Home, where: str
) -> None:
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
        clients="none", build_index=False, assume_yes=True, reset=True,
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
        clients="none", build_index=False, assume_yes=True, reset=True,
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
    assert (str(home.data_home / "indexes") in line) is nested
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
