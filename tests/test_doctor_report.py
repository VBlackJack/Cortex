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
"""The human report of the doctor, its new checks and its stable machine output."""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import doctor
from _version import __version__
from doctor import DoctorContext, render_json, render_summary, run_doctor
from index_contract import LEXICAL_INDEX_CONTRACT_VERSION
from tests.test_doctor import _baseline, _checks

FIXTURE = Path(__file__).parent / "fixtures" / "doctor_report_reference.json"
# Checks that did not exist when the reference report was recorded.
_ADDED_CHECK_PREFIXES = ("kb.section.", "confluence.token")
# The one message that changed on purpose.
_REWORDED_CHECKS = frozenset({"freshness.summary"})


def _write_entry(path: Path, key: str, command: str, args: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({key: {"cortex": {"command": command, "args": args}}}),
        encoding="utf-8",
    )


def _reference_context(tmp_path: Path) -> DoctorContext:
    """One section folder missing, one tool connected and one that is not."""
    context = _baseline(tmp_path, which_map={"gemini": "gemini", "code": "code"})
    config = context.config_path.read_text(encoding="utf-8")
    context.config_path.write_text(
        config.replace('["knowledge"]', '["knowledge", "procedures"]'), encoding="utf-8"
    )
    _write_entry(
        context.home / ".gemini" / "settings.json",
        "mcpServers",
        sys.executable,
        [str(context.script_dir / "server.py")],
    )
    return context


def _normalized(report: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    """Drop what changes from one machine or release to the next."""
    text = render_json(report)
    for value, token in (
        (str(tmp_path), "<tmp>"),
        (str(Path(sys.executable).resolve()), "<python>"),
        (sys.executable, "<python>"),
    ):
        for spelled in (json.dumps(value)[1:-1], value.replace("\\", "/")):
            text = text.replace(spelled, token)
    text = text.replace("\\\\", "/")
    text = text.replace(__version__, "<version>")
    text = text.replace(f'"{LEXICAL_INDEX_CONTRACT_VERSION}"', '"<lexical>"')
    result: dict[str, Any] = json.loads(text)
    result.pop("summary")
    for section in result["sections"]:
        section["checks"] = [
            check
            for check in section["checks"]
            if not check["id"].startswith(_ADDED_CHECK_PREFIXES)
        ]
        for check in section["checks"]:
            if check["id"] in _REWORDED_CHECKS:
                check.pop("message")
            if check["id"] == "index.up_to_date":
                # Added detail: the reference index holds no record of an update.
                assert check["details"].pop("no_record") is True
            if check["id"] == "network.tls_proxy":
                # Depends on the certificate store of the running interpreter.
                check.pop("message")
                check["details"].pop("truststore_injected")
    return result


def test_json_report_is_the_recorded_one_apart_from_the_additions(tmp_path: Path) -> None:
    report = run_doctor(_reference_context(tmp_path))

    assert _normalized(report, tmp_path) == json.loads(FIXTURE.read_text(encoding="utf-8"))
    statuses = [c["status"] for s in report["sections"] for c in s["checks"]]
    assert report["summary"]["failures"] == statuses.count("FAIL")
    assert report["summary"]["exit_code"] == 1


def _check(check_id: str, status: str, message: str = "", **details: Any) -> dict[str, Any]:
    return {"id": check_id, "status": status, "message": message, "details": details}


def _report(checks: list[dict[str, Any]]) -> dict[str, Any]:
    failures = sum(1 for check in checks if check["status"] == "FAIL")
    return {
        "version": "1.0",
        "summary": {"failures": failures, "exit_code": 1 if failures else 0},
        "sections": [{"id": "all", "title": "All", "checks": checks}],
    }


def test_summary_puts_problems_first_each_with_its_fix() -> None:
    passed = [_check(f"package.p{index}", "OK") for index in range(40)]
    checks = [
        _check("index.up_to_date", "WARN", "3 documents to update: 3 new.", state="outdated"),
        *passed,
        _check("kb.section.procedures", "FAIL", section="procedures", path="D:/procedures"),
        _check("confluence.token", "FAIL", "The Confluence access token expired on 2026-11-01"),
    ]

    lines = render_summary(_report(checks)).splitlines()

    assert lines[:9] == [
        "Cortex Doctor 1.0 - 2 problems, 1 warning",
        "",
        'PROBLEM  Section "procedures": its folder is missing (D:/procedures)',
        "         Fix: restore the folder, or run: cortex sections remove procedures",
        "PROBLEM  The Confluence access token expired on 2026-11-01",
        "         Fix: cortex confluence store-credential --expires YYYY-MM-DD",
        "WARNING  3 documents to update: 3 new.",
        "         Fix: cortex sync",
        "",
    ]
    rendered = "\n".join(lines)
    assert "40 other checks passed or do not apply. Details: cortex doctor --all" in rendered
    for absent in ("kb.section", "confluence.token", "index.up_to_date", "{", "FAIL", "WARN "):
        assert absent not in rendered


def test_summary_of_a_healthy_installation_says_so() -> None:
    rendered = render_summary(_report([_check("kb.configured", "OK")]))

    assert rendered.splitlines() == [
        "Cortex Doctor 1.0 - everything works",
        "",
        "1 other check passed or does not apply. Details: cortex doctor --all",
    ]


def test_warnings_the_status_line_already_covers_are_not_repeated() -> None:
    checks = [
        _check("lexical.index", "WARN", "Lexical index requires a sync rebuild"),
        _check("freshness.summary", "WARN", "3 documents not indexed"),
        _check("index.up_to_date", "WARN", "3 documents to update: 3 new.", state="outdated"),
        _check("write_lock.state", "WARN", "Write lock is currently held", state="held"),
    ]

    rendered = render_summary(_report(checks))

    assert "2 warnings" in rendered
    assert "not indexed" not in rendered
    assert "sync rebuild" not in rendered
    assert "Fix: wait for the running update to end" in rendered


def test_a_missing_section_does_not_hide_that_no_update_is_on_record(tmp_path: Path) -> None:
    rendered = render_summary(run_doctor(_reference_context(tmp_path)))

    assert 'Section "procedures": its folder is missing' in rendered
    assert "cannot tell whether the index is up to date: no complete update is on record" in (
        rendered
    )


def test_recent_errors_take_one_line_with_their_number_and_date() -> None:
    lines = [
        "2026-12-19T10:00:00+0100 ERROR cortex.sync first",
        "2026-12-20T10:00:00+0100 ERROR cortex.sync second",
    ]
    checks = [_check("logs.recent_errors", "WARN", "two", lines=lines, limit=10)]

    rendered = render_summary(_report(checks))

    assert "Recent errors in the log: 2, the last on 2026-12-20." in rendered
    assert "cortex.sync" not in rendered
    assert "everything works" in rendered


def _connect(context: DoctorContext, client: str) -> None:
    path, key = {
        "gemini": (context.home / ".gemini" / "settings.json", "mcpServers"),
        "vscode": (Path(context.environ["APPDATA"]) / "Code" / "User" / "mcp.json", "servers"),
    }[client]
    _write_entry(path, key, sys.executable, [str(context.script_dir / "server.py")])


_THREE_TOOLS = {"gemini": "gemini", "code": "code", "cursor": "cursor"}


def test_a_tool_left_unconnected_is_named_but_is_not_a_problem(tmp_path: Path) -> None:
    context = _baseline(tmp_path, which_map=_THREE_TOOLS)
    _connect(context, "gemini")
    _connect(context, "vscode")

    report = run_doctor(context)
    rendered = render_summary(report)

    assert report["summary"]["exit_code"] == 1
    assert "PROBLEM" not in rendered
    assert "problem" not in rendered.splitlines()[0]
    assert "Not connected to Cortex: Cursor. To connect them: cortex register" in rendered
    assert rendered.endswith("Exit code 1: some detected AI tools are not connected.")


def test_no_connected_tool_is_one_problem(tmp_path: Path) -> None:
    report = run_doctor(_baseline(tmp_path, which_map=_THREE_TOOLS))

    rendered = render_summary(report)

    assert " - 1 problem," in rendered.splitlines()[0]
    assert "PROBLEM  No AI tool is connected to Cortex.\n         Fix: cortex register" in rendered
    assert "Not connected to Cortex:" not in rendered
    assert "Exit code 1:" not in rendered


def test_an_entry_pointing_to_a_missing_program_stays_a_problem(tmp_path: Path) -> None:
    context = _baseline(tmp_path, which_map=_THREE_TOOLS)
    _connect(context, "gemini")
    _write_entry(
        context.home / ".cursor" / "mcp.json", "mcpServers", str(tmp_path / "gone"), ["serve"]
    )

    rendered = render_summary(run_doctor(context))

    assert "PROBLEM  Cursor: Server command does not exist" in rendered
    assert "Fix: cortex register" in rendered


def _check_calls() -> list[tuple[str, bool]]:
    """Return each check id written in doctor.py and whether it can fail or warn."""

    def identifier(node: ast.expr) -> list[str]:
        if isinstance(node, ast.Constant):
            return [str(node.value)]
        if isinstance(node, ast.Name):
            return [str(getattr(doctor, node.id))]
        assert isinstance(node, ast.JoinedStr)
        pattern = ""
        for part in node.values:
            if isinstance(part, ast.Constant):
                pattern += str(part.value)
                continue
            assert isinstance(part, ast.FormattedValue)
            value = part.value
            if isinstance(value, ast.Name) and value.id.isupper():
                pattern += str(getattr(doctor, value.id))
            else:
                pattern += "x"
        if pattern == "index.x":
            return [f"index.{code}" for code in doctor._STATUS_NOTICE_CHECKS]
        return [pattern]

    calls = []
    tree = ast.parse(Path(doctor.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_check"):
            continue
        status = node.args[1]
        # A status written as a choice of literals is judged on both of them.
        choices = [status.body, status.orelse] if isinstance(status, ast.IfExp) else [status]
        quiet = all(
            isinstance(choice, ast.Constant) and choice.value not in ("FAIL", "WARN")
            for choice in choices
        )
        calls.extend((check_id, not quiet) for check_id in identifier(node.args[0]))
    return calls


def test_every_check_that_can_fail_or_warn_has_a_fix() -> None:
    calls = _check_calls()
    failing = {check_id for check_id, can_fail in calls if can_fail}

    assert len(failing) > 20, "the scan of doctor.py found too little to prove anything"
    missing = sorted(
        check_id
        for check_id in failing
        if check_id not in doctor.CHECKS_WITHOUT_FIX
        and not any(fnmatch.fnmatchcase(check_id, key) for key in doctor.FIXES)
    )
    assert missing == []


def test_missing_section_folder_fails_and_present_ones_add_no_check(tmp_path: Path) -> None:
    report = run_doctor(_reference_context(tmp_path))

    sections = {key: c for key, c in _checks(report).items() if key.startswith("kb.section.")}
    assert list(sections) == ["kb.section.procedures"]
    assert sections["kb.section.procedures"]["status"] == "FAIL"


def _confluence_checks(tmp_path: Path, days: int | None) -> dict[str, Any]:
    context = _baseline(tmp_path)
    if days is not None:
        expires = context.now() + timedelta(days=days)
        config = context.config_path.with_name("confluence.toml")
        config.write_text(
            f"schema_version = 1\nauth_expires_at = {expires.isoformat()}\n", encoding="utf-8"
        )
    return _checks(run_doctor(context))


@pytest.mark.parametrize(("days", "status"), [(-1, "FAIL"), (3, "WARN"), (90, "OK")])
def test_confluence_token_date(tmp_path: Path, days: int, status: str) -> None:
    assert _confluence_checks(tmp_path, days)["confluence.token"]["status"] == status


def test_no_confluence_file_adds_no_check(tmp_path: Path) -> None:
    assert "confluence.token" not in _confluence_checks(tmp_path, None)


def test_freshness_message_is_written_in_words() -> None:
    assert doctor._freshness_words({"missing": 2, "fresh": 30, "unindexed": 5}) == (
        "30 documents up to date, 2 no longer on disk, 5 not indexed"
    )


@pytest.mark.parametrize("show_all", [False, True])
def test_all_adds_the_full_list_below_the_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    show_all: bool,
) -> None:
    context = _baseline(tmp_path, which_map={"gemini": "gemini"})
    _connect(context, "gemini")
    monkeypatch.setattr(doctor, "default_context", lambda **_kwargs: context)

    doctor.main(["--all"] if show_all else [])
    output = capsys.readouterr().out

    assert output.startswith("Cortex Doctor ")
    assert ("[UNKNOWN] client.gemini.auth" in output) is show_all
    assert ("Summary: OK=" in output) is show_all


def test_a_late_answer_is_not_called_a_broken_installation(tmp_path: Path) -> None:
    server = tmp_path / "server.py"
    server.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")

    check = doctor._default_handshake_probe(sys.executable, server, {**os.environ}, 0.5)
    rendered = render_summary(_report([check.as_dict()]))

    assert (
        "PROBLEM  The Cortex server did not answer within 0.5 seconds; "
        "this computer may be busy\n"
        "         Fix: run cortex doctor again when the computer is less busy"
    ) in rendered
    assert "does not start" not in rendered


def test_a_server_that_fails_is_still_said_not_to_start(tmp_path: Path) -> None:
    server = tmp_path / "server.py"
    server.write_text("raise SystemExit(3)\n", encoding="utf-8")

    check = doctor._default_handshake_probe(sys.executable, server, {**os.environ}, 60)
    rendered = render_summary(_report([check.as_dict()]))

    assert "PROBLEM  The Cortex server does not start: MCP initialize failed" in rendered
    assert "install Cortex again" in rendered


def test_an_unreadable_keyword_index_is_not_said_to_need_a_rebuild(tmp_path: Path) -> None:
    index = tmp_path / "lexical.db"
    index.write_bytes(b"this is not a database")

    checks = doctor._inspect_lexical_index(index, expected_contract_version="1", chroma_count=1)
    rendered = render_summary(_report([check.as_dict() for check in checks]))

    assert (
        "PROBLEM  The keyword index could not be read\n"
        "         Fix: close your AI tools, then run: cortex sync"
    ) in rendered
    assert "rebuilt" not in rendered
