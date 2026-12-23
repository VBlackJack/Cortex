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
"""`cortex sections`: list, add and remove the searched folders."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import sections_command
from confluence_writer.constants import EXIT_CONFLICT, EXIT_INVALID_INPUT, EXIT_OK
from user_config import load_user_config, render_user_config
from user_config_mutation import user_config_backup_path


def _profile(tmp_path: Path, **changes: Any) -> tuple[dict[str, str], Path, Path]:
    """Write a sections-mode configuration next to a small documents folder."""
    environ = {
        "APPDATA": str(tmp_path / "appdata"),
        "LOCALAPPDATA": str(tmp_path / "localappdata"),
    }
    documents = tmp_path / "notes"
    for folder in ("knowledge", "operations", "archive", "drafts", ".hidden", "_trash"):
        (documents / folder).mkdir(parents=True)
    config_path = tmp_path / "appdata" / "Cortex" / "config.toml"
    config_path.parent.mkdir(parents=True)
    values: dict[str, Any] = {
        "kb_path": str(documents),
        "index_whole_folder": False,
        "included_sections": frozenset({"knowledge", "operations", "procedures"}),
        "excluded_dirs": frozenset({"_trash"}),
        "max_pdf_size_bytes": 1234,
        **changes,
    }
    config = replace(load_user_config(path=config_path, environ=environ), **values)
    config_path.write_text(render_user_config(config), encoding="utf-8", newline="\n")
    return environ, config_path, documents


def test_list_shows_state_mounts_and_folders_not_searched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    moved = tmp_path / "moved"
    moved.mkdir()
    environ, _path, documents = _profile(tmp_path, section_roots={"knowledge": str(moved)})

    assert sections_command.main([], environ=environ) == EXIT_OK

    assert capsys.readouterr().out.splitlines() == [
        f"Documents folder: {documents}",
        f"  knowledge    searched         {moved}",
        "  operations   searched",
        f"  procedures   folder missing   {documents / 'procedures'}",
        "Not searched: archive, drafts",
    ]


def test_add_and_remove_change_only_the_section_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, config_path, _documents = _profile(tmp_path)
    moved = tmp_path / "moved"
    moved.mkdir()
    original = load_user_config(path=config_path, environ=environ)
    original_bytes = config_path.read_bytes()

    assert sections_command.main(["add", "archive"], environ=environ) == EXIT_OK
    assert user_config_backup_path(config_path).read_bytes() == original_bytes
    assert (
        sections_command.main(["add", "memory", "--folder", str(moved)], environ=environ)
        == EXIT_OK
    )
    added = load_user_config(path=config_path, environ=environ)
    assert added == replace(
        original,
        included_sections=original.included_sections | {"archive", "memory"},
        section_roots={"memory": str(moved)},
    )
    capsys.readouterr()
    assert sections_command.main([], environ=environ) == EXIT_OK
    assert f"memory       searched         {moved}" in capsys.readouterr().out

    assert sections_command.main(["remove", "memory"], environ=environ) == EXIT_OK
    assert sections_command.main(["remove", "archive"], environ=environ) == EXIT_OK
    assert load_user_config(path=config_path, environ=environ) == original
    assert "Your files are not touched" in capsys.readouterr().out
    assert moved.is_dir()


def test_adding_a_searched_section_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, config_path, _documents = _profile(tmp_path)
    before = config_path.read_bytes()

    assert sections_command.main(["add", "knowledge"], environ=environ) == EXIT_OK
    assert "already searched" in capsys.readouterr().out
    assert config_path.read_bytes() == before


@pytest.mark.parametrize(
    ("changes", "environment", "arguments", "message"),
    [
        (
            {"included_sections": frozenset({"knowledge"})},
            {},
            ["remove", "knowledge"],
            "only searched folder",
        ),
        ({}, {}, ["remove", "nowhere"], "Searched folders: knowledge, operations, procedures"),
        ({}, {}, ["add", "nowhere"], "Folders that can be added: archive, drafts"),
        ({}, {}, ["add", "a/b", "--folder", "."], "not a folder name"),
        ({}, {}, ["add", "other", "--folder", "relative"], "absolute path of an existing"),
        ({}, {}, ["add", "_trash"], "excluded folders"),
        ({"index_whole_folder": True}, {}, ["add", "archive"], "nothing to add or remove"),
        ({"index_whole_folder": True}, {}, ["remove", "knowledge"], "nothing to add or remove"),
    ],
)
def test_refusals_exit_invalid_input_and_leave_the_file_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    changes: dict[str, Any],
    environment: dict[str, str],
    arguments: list[str],
    message: str,
) -> None:
    environ, config_path, _documents = _profile(tmp_path, **changes)
    before = config_path.read_bytes()

    code = sections_command.main(arguments, environ={**environ, **environment})

    assert code == EXIT_INVALID_INPUT
    assert message in capsys.readouterr().err
    assert config_path.read_bytes() == before


def test_an_environment_variable_that_sets_the_sections_refuses_the_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, config_path, _documents = _profile(tmp_path)
    config_path.unlink()
    environ = {
        **environ,
        "CORTEX_INDEX_MODE": "sections",
        "CORTEX_INDEX_SECTIONS": "alpha,beta",
    }

    assert sections_command.main(["add", "archive"], environ=environ) == EXIT_INVALID_INPUT
    assert "CORTEX_INDEX_SECTIONS variable" in capsys.readouterr().err
    assert not config_path.exists()


def test_whole_folder_mode_says_there_is_nothing_to_manage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, _path, documents = _profile(tmp_path, index_whole_folder=True)

    assert sections_command.main([], environ=environ) == EXIT_OK
    assert capsys.readouterr().out == (
        f"Every folder under {documents} is searched. There is nothing to add or remove.\n"
    )


def test_a_change_made_meanwhile_is_a_conflict_and_is_kept(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, config_path, _documents = _profile(tmp_path)
    real_read = sections_command.read_user_config_snapshot
    meanwhile = config_path.read_bytes() + b"# edited by hand\n"

    def read_then_edit(*args: Any, **kwargs: Any) -> Any:
        snapshot = real_read(*args, **kwargs)
        config_path.write_bytes(meanwhile)
        return snapshot

    monkeypatch.setattr(sections_command, "read_user_config_snapshot", read_then_edit)

    assert sections_command.main(["add", "archive"], environ=environ) == EXIT_CONFLICT
    assert "Nothing was written" in capsys.readouterr().err
    assert config_path.read_bytes() == meanwhile


@pytest.mark.parametrize(("name", "typed"), [("team notes", '"team notes"'), ("ops", "ops")])
def test_the_advised_command_quotes_a_name_that_needs_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, typed: str
) -> None:
    environ, _path, _documents = _profile(tmp_path, included_sections=frozenset({name}))

    code = sections_command.main(["add", name, "--folder", str(tmp_path)], environ=environ)

    assert code == EXIT_OK
    assert f'cortex config set-root {typed} "{tmp_path}"' in capsys.readouterr().out


def test_list_shows_a_dropped_share_as_a_missing_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gone = tmp_path / "share"
    environ, _path, _documents = _profile(tmp_path, section_roots={"knowledge": str(gone)})
    real = Path.is_dir

    def dropped(folder: Path, *arguments: object, **options: object) -> bool:
        if folder == gone:
            raise OSError(0, "network name no longer available", str(folder), 64)
        return real(folder)

    monkeypatch.setattr(Path, "is_dir", dropped)

    assert sections_command.main([], environ=environ) == EXIT_OK

    assert f"knowledge    folder missing   {gone}" in capsys.readouterr().out
