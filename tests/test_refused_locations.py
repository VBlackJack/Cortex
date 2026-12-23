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
"""A location that refuses or drops gives a report, never a traceback."""

from __future__ import annotations

import json
import ntpath
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import cli
import doctor
import freshness
import index_status
import status_command
from data_home import ensure_index_location
from ingestion.config import IngestionConfigError, load_ingestion_settings
from tests.test_doctor import _checks, _context
from tests.test_index_status import _Installation
from user_config import CortexConfigError, load_user_config

_WIN_ERRORS = (5, 59, 64, 121, 1231, 1326)


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Installation:
    made = _Installation(tmp_path, monkeypatch)
    made.note("knowledge/first.md")
    made.note("projects/second.md")
    made.sync()
    return made


def _refuse(monkeypatch: pytest.MonkeyPatch, refused: Path, winerror: int = 64) -> None:
    """Make ``refused`` answer as Windows does for a share that refuses or dropped."""
    prefix = os.path.normcase(str(refused))

    def lost(path: Any) -> bool:
        return os.path.normcase(str(path)).startswith(prefix)

    def raising(real: Callable[..., Any]) -> Callable[..., Any]:
        def look(self: Path, *args: Any, **kwargs: Any) -> Any:
            if lost(self):
                raise OSError(22, "The network name is no longer available", str(self), winerror)
            return real(self, *args, **kwargs)

        return look

    def answering_no(real: Callable[..., bool]) -> Callable[..., bool]:
        return lambda path: not lost(path) and real(path)

    for name in ("is_dir", "is_file", "exists", "read_bytes"):
        monkeypatch.setattr(Path, name, raising(getattr(Path, name)))
    for name in ("isdir", "isfile", "exists"):
        monkeypatch.setattr(os.path, name, answering_no(getattr(os.path, name)))
    if hasattr(ntpath, "_getfinalpathname"):
        real_final = ntpath._getfinalpathname

        def final(path: Any) -> Any:
            if lost(path):
                raise OSError(22, "The network name is no longer available", str(path), winerror)
            return real_final(path)

        monkeypatch.setattr(ntpath, "_getfinalpathname", final)


def _status_json(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, dict[str, Any]]:
    monkeypatch.delenv("CORTEX_KB_PATH", raising=False)
    for name, value in installation.environ.items():
        monkeypatch.setenv(name, value)
    code = status_command.main(["--json"])
    return code, json.loads(capsys.readouterr().out)


def _doctor_json(installation: _Installation) -> dict[str, dict[str, Any]]:
    context = _context(installation.root / "doctor")
    context.environ = installation.environ
    context.config_path = installation.config_file
    return _checks(json.loads(doctor.render_json(doctor.run_doctor(context))))


@pytest.mark.parametrize("winerror", _WIN_ERRORS)
def test_a_refused_index_folder_is_there_and_unread(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    winerror: int,
) -> None:
    _refuse(monkeypatch, installation.chroma.parent, winerror)

    code, report = _status_json(installation, monkeypatch, capsys)
    checks = _doctor_json(installation)

    assert (code, report["index"]["present"]) == (0, True)
    assert report["state"] != "never"
    assert "index_unreadable" in caplog.text
    migration = checks["data_home.migration"]
    assert migration["status"] == "FAIL"
    assert "network name" in migration["message"]
    assert doctor._fix_of(migration).startswith("check that the index folder can be reached")
    assert checks["index.present"]["status"] == "SKIP"


def test_a_refused_vector_database_without_word_index_is_not_absent(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    installation.lexical.unlink()
    _refuse(monkeypatch, installation.chroma)

    assert index_status._read_index(installation.chroma).present


def test_a_refused_index_location_is_never_taken_for_an_absent_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "share" / "chroma_db"
    _refuse(monkeypatch, tmp_path / "share")

    with pytest.raises(OSError, match="network name"):
        ensure_index_location(tmp_path / "legacy", target)


@pytest.mark.parametrize("refused", ["kb", "kb/knowledge"])
def test_a_refused_documents_folder_still_gives_both_reports(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    refused: str,
) -> None:
    _refuse(monkeypatch, installation.root / refused)

    code, report = _status_json(installation, monkeypatch, capsys)
    checks = _doctor_json(installation)

    assert code == 0
    assert report["state"] in ("folder_missing", "unknown")
    failed = "kb.accessible" if refused == "kb" else "kb.section.knowledge"
    assert checks[failed]["status"] == "FAIL"


def test_a_refused_mounted_folder_is_a_failure_of_the_doctor(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    mount = installation.root / "mounted"
    with installation.config_file.open("a", encoding="utf-8") as config:
        config.write(f"[section_roots]\nprojects = {json.dumps(str(mount))}\n")
    _refuse(monkeypatch, mount)

    assert _doctor_json(installation)["config.section_roots.projects"]["status"] == "FAIL"


@pytest.mark.parametrize("refused", ["kb", "kb/knowledge"])
def test_the_freshness_report_of_a_refused_folder_is_given(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch, refused: str
) -> None:
    for name, value in (
        ("KB_PATH", str(installation.kb)),
        ("INDEX_WHOLE_FOLDER", False),
        ("INCLUDED_SECTIONS", frozenset(installation.sections)),
        ("SECTION_ROOTS", {}),
    ):
        monkeypatch.setattr(freshness, name, value)
    _refuse(monkeypatch, installation.root / refused)

    report = freshness.cortex_freshness_report(installation.collection)

    assert report["summary"] or report["error"]


def test_refused_collected_pages_are_named_and_not_checked(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _refuse(monkeypatch, installation.root / "local" / "Cortex" / "ingestion")

    _code, report = _status_json(installation, monkeypatch, capsys)

    codes = [notice["code"] for notice in report["notices"]]
    assert codes == ["confluence_pages_unreadable"]


def test_a_refused_settings_folder_still_prints_the_status(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _refuse(monkeypatch, installation.root / "roaming")

    code, report = _status_json(installation, monkeypatch, capsys)

    assert (code, report["state"]) == (6, "configuration_invalid")


@pytest.mark.parametrize("winerror", [5, 64])
def test_a_refused_settings_folder_is_a_failure_of_the_doctor(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    winerror: int,
) -> None:
    _refuse(monkeypatch, installation.root / "roaming" / "Cortex", winerror)

    check = _doctor_json(installation)["config.valid"]

    assert check["status"] == "FAIL"
    assert "network name" in check["message"]


# -- Settings files -------------------------------------------------------------------


@pytest.mark.parametrize("winerror", [5, 64])
def test_a_refused_settings_file_is_an_invalid_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, winerror: int
) -> None:
    refused = tmp_path / "share"
    environ = {"APPDATA": str(refused), "LOCALAPPDATA": str(tmp_path / "local")}
    monkeypatch.delenv("CORTEX_KB_PATH", raising=False)
    monkeypatch.setenv("APPDATA", environ["APPDATA"])
    _refuse(monkeypatch, refused, winerror)

    with pytest.raises(CortexConfigError, match="network name"):
        load_user_config(environ=environ)
    with pytest.raises(IngestionConfigError, match="network name"):
        load_ingestion_settings(environ=environ)
    assert cli._serve_mode() == "per-client"


def test_an_absent_settings_file_gives_the_defaults(tmp_path: Path) -> None:
    environ = {"APPDATA": str(tmp_path / "none"), "LOCALAPPDATA": str(tmp_path / "local")}

    assert load_user_config(environ=environ).kb_path is None
    assert load_ingestion_settings(environ=environ).data_root == (
        tmp_path / "local" / "Cortex" / "ingestion"
    )


# -- An index that was not read --------------------------------------------------------


def test_an_unread_index_is_said_and_no_update_is_advised(
    installation: _Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _refuse(monkeypatch, installation.chroma.parent)

    _code, report = _status_json(installation, monkeypatch, capsys)
    text = status_command.render_text(report)
    context = _context(installation.root / "doctor")
    context.environ = installation.environ
    context.config_path = installation.config_file
    summary = doctor.render_summary(doctor.run_doctor(context))

    assert (report["state"], index_status.unknown_cause(report)) == ("unknown", "index_unread")
    assert "the index cannot be read" in text
    assert "Next:" not in text
    assert "The index folder cannot be checked" in summary
    assert "whether the index is up to date" not in summary


def test_a_word_index_alone_refused_keeps_the_status_line_without_an_update(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse(monkeypatch, installation.lexical)

    check = _doctor_json(installation)["index.up_to_date"]

    assert "the index cannot be read" in check["message"]
    assert doctor._fix_of(check) == (
        "check that the index folder can be reached, then run cortex doctor again"
    )


def test_a_damaged_word_index_still_advises_an_update(installation: _Installation) -> None:
    installation.lexical.write_bytes(b"not a database " * 100)

    report = installation.status()

    assert index_status.unknown_cause(report) != "index_unread"
    assert status_command.render_text(report).splitlines()[-1] == "Next: cortex sync"


# -- A drive or a share that is not there ----------------------------------------------


def _absent_root(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Answer as Windows does for a share that is off: the root is not found."""
    real = os.path.isdir
    root = path.anchor
    monkeypatch.setattr(os.path, "isdir", lambda name: str(name) != root and real(name))


def test_an_index_on_an_absent_drive_is_unread_and_not_absent(
    installation: _Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.rmtree(installation.chroma.parent)
    # The documents folder shares the drive: it is left answering through Path.
    _absent_root(monkeypatch, installation.chroma)

    with pytest.raises(OSError, match="cannot be reached"):
        ensure_index_location(installation.root / "legacy", installation.chroma)
    report = installation.status()
    checks = _doctor_json(installation)

    assert (report["index"]["present"], report["state"]) == (True, "unknown")
    assert checks["data_home.migration"]["details"]["state"] == "unreachable"


def test_an_absent_index_folder_on_a_present_drive_is_only_absent(
    installation: _Installation,
) -> None:
    shutil.rmtree(installation.chroma.parent)

    ensure_index_location(installation.root / "legacy", installation.chroma)
    report = installation.status()

    assert report["state"] == "never"
    assert _doctor_json(installation)["data_home.migration"]["details"]["state"] == "empty"


def test_a_client_with_wrong_paths_is_named_in_the_fix() -> None:
    check = {"id": "client.vscode.paths", "status": "FAIL", "message": "", "details": {}}
    code = {**check, "id": "client.claude-code.paths"}

    assert doctor._fix_of(check) == "cortex register --clients vscode"
    assert doctor._fix_of(code) == (
        "claude mcp remove --scope user cortex, then run: cortex register"
    )
