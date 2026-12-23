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
"""Client settings files stay intact, and no client command waits without limit."""

from __future__ import annotations

import dataclasses
import inspect
import json
import os
import signal
import stat
import subprocess
import sys
import time
import tomllib
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

import bounded_process
import doctor
import setup_config
from user_config import load_user_config

_CHILD_SECONDS = 30
_START_SECONDS = 60.0
_CORTEX = '[mcp_servers.cortex]\ncommand = "old"\nargs = ["old.py"]\n'
_NEIGHBOUR = '[mcp_servers.jira]\ncommand = "jira"\n'


def _claude(name: str) -> str | None:
    return "claude" if name == "claude" else None


def _run(
    action: Any, root: Path, clients: str | None, **arguments: Any
) -> dict[str, setup_config.ClientResult]:
    arguments.setdefault("which", lambda _name: None)
    results = action(
        sys.executable,
        clients=clients,
        environ={"APPDATA": str(root / "roaming")},
        home=root / "home",
        **arguments,
    )
    return {result.client: result for result in results}


def _register(root: Path, clients: str | None, **arguments: Any) -> Any:
    return _run(setup_config.register_clients, root, clients, quiet=True, **arguments)


def _unregister(root: Path, clients: str, **arguments: Any) -> Any:
    return _run(setup_config.unregister_clients, root, clients, **arguments)


def _file(root: Path, relative: str, content: str | bytes) -> Path:
    path = root / "home" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    return path


def _codex(root: Path, content: str | bytes) -> Path:
    return _file(root, ".codex/config.toml", content)


def _cursor(root: Path, content: str | bytes) -> Path:
    return _file(root, ".cursor/mcp.json", content)


def _vscode(root: Path, content: str | bytes) -> Path:
    path = root / "roaming" / "Code" / "User" / "mcp.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    return path


@pytest.mark.parametrize(
    "function",
    [setup_config.register_clients, setup_config.unregister_clients, setup_config.check_clients],
)
def test_client_commands_run_with_the_bounded_runner(function: Any) -> None:
    default = inspect.signature(function).parameters["runner"].default

    assert default is bounded_process.run_bounded


def test_the_limit_holds_when_a_grandchild_keeps_the_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "child.py"
    script.write_text(
        "import pathlib, subprocess, sys, time\n"
        f"sleep = 'import time; time.sleep({_CHILD_SECONDS})'\n"
        "grandchild = subprocess.Popen(\n"
        "    [sys.executable, '-I', '-S', '-c', sleep], stdout=sys.stdout\n"
        ")\n"
        f"ready = pathlib.Path({str(pid_file)!r})\n"
        "ready.with_suffix('.tmp').write_text(str(grandchild.pid))\n"
        "ready.with_suffix('.tmp').replace(ready)\n"
        f"time.sleep({_CHILD_SECONDS})\n",
        encoding="utf-8",
    )
    started: list[float] = []
    communicate = subprocess.Popen.communicate

    def once_the_pipe_is_held(process: Any, *args: Any, **kwargs: Any) -> Any:
        # The limit is counted from here: without a grandchild the run would
        # prove nothing about the pipe.
        if not started:
            deadline = time.monotonic() + _START_SECONDS
            while not pid_file.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            started.append(time.monotonic())
        return communicate(process, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", once_the_pipe_is_held)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            bounded_process.run_bounded(
                [sys.executable, "-I", "-S", str(script)],
                timeout=1,
                capture_output=True,
                text=True,
            )
        elapsed = time.monotonic() - started[0]
        assert pid_file.is_file()
        assert elapsed < 8
    finally:
        # Once its sleep is over, the process id may belong to another program.
        if pid_file.is_file() and time.monotonic() - started[0] < _CHILD_SECONDS:
            with suppress(OSError):
                os.kill(int(pid_file.read_text()), signal.SIGTERM)


@pytest.mark.parametrize("clients,status", [("all", "SKIP"), ("claude-code", "FAIL")])
def test_a_claude_command_out_of_time_skips_only_an_unnamed_client(
    tmp_path: Path, clients: str, status: str
) -> None:
    def runner(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(command, 30)

    results = _register(tmp_path, clients, which=_claude, runner=runner)

    assert results["claude-code"].status == status


@pytest.mark.parametrize(
    "code,answer,status",
    [
        (1, 'No MCP server named "cortex" in user scope\n', "OK"),
        (1, "No user-scoped MCP server found with name: cortex\n", "OK"),
        (1, "configuration file is corrupted", "FAIL"),
        (1, 'No MCP server named "cortex-other" in user scope', "FAIL"),
    ],
)
def test_claude_code_removal_is_direct_and_reads_only_a_not_found_answer_as_done(
    tmp_path: Path, code: int, answer: str, status: str
) -> None:
    calls: list[list[str]] = []

    def runner(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command[1:])
        return subprocess.CompletedProcess(command, code, "", answer)

    results = _unregister(tmp_path, "claude-code", which=_claude, runner=runner)

    assert calls == [["mcp", "remove", "--scope", "user", "cortex"]]
    assert results["claude-code"].status == status
    assert not results["claude-code"].changed


@pytest.mark.parametrize("args,valid", [(["serve", "--stdio"], True), (["other"], False)])
def test_an_extra_argument_after_serve_is_accepted(args: list[str], valid: bool) -> None:
    error = setup_config._validate_entry_paths({"command": sys.executable, "args": args})

    assert (error is None) is valid


@pytest.mark.parametrize(
    "original,remainder",
    [
        (
            _CORTEX + '\n[mcp_servers.cortex.env]\nA = "1"\n\n' + _NEIGHBOUR,
            "\n" + _NEIGHBOUR,
        ),
        (
            '[mcp_servers.cortex.tools.cortex_search]\napproval_mode = "approve"\n'
            + _NEIGHBOUR
            + _CORTEX
            + "[[mcp_servers.cortex.extra]]\nx = 1\n",
            _NEIGHBOUR,
        ),
        ('[mcp_servers.cortex.env]\nA = "1"\n' + _NEIGHBOUR, _NEIGHBOUR),
    ],
    ids=["after", "before-and-array", "sub-table-only"],
)
def test_codex_removal_takes_the_sub_tables_of_cortex(
    tmp_path: Path, original: str, remainder: str
) -> None:
    codex = _codex(tmp_path, original)

    results = _unregister(tmp_path, "codex")

    assert results["codex"].status == "OK"
    assert codex.read_text(encoding="utf-8") == remainder


@pytest.mark.parametrize(
    "original",
    [
        _CORTEX + '["mcp_servers"."cortex".env]\nA = "1"\n',
        '[mcp_servers]\ncortex = { command = "old" }\n',
    ],
    ids=["quoted", "inline"],
)
def test_a_codex_entry_that_cannot_be_removed_says_to_remove_it_by_hand(
    tmp_path: Path, original: str
) -> None:
    codex = _codex(tmp_path, original)

    results = _unregister(tmp_path, "codex")

    assert results["codex"].status == "FAIL"
    assert "by hand" in results["codex"].message
    assert "outside" not in results["codex"].message
    assert codex.read_text(encoding="utf-8") == original


def test_codex_removal_keeps_the_comments_of_the_next_table(tmp_path: Path) -> None:
    following = "\n# token renewed every 3 months\n  # ask Anna\n" + _NEIGHBOUR
    codex = _codex(tmp_path, _CORTEX + following)

    _unregister(tmp_path, "codex")

    assert codex.read_text(encoding="utf-8") == following


def test_codex_registration_keeps_the_comment_of_a_rewritten_line(tmp_path: Path) -> None:
    codex = _codex(
        tmp_path,
        '[mcp_servers.cortex]\ncommand = "C:/Old/#1.exe" # my "note"\n'
        'args = ["a#b"]  # why\n',
    )

    results = _register(tmp_path, "codex")

    assert results["codex"].status == "OK"
    lines = codex.read_text(encoding="utf-8").splitlines()
    command = next(line for line in lines if line.startswith("command"))
    args = next(line for line in lines if line.startswith("args"))
    assert command.endswith(' # my "note"')
    assert "#1" not in command
    assert args.endswith("]  # why")
    assert "a#b" not in args


@pytest.mark.parametrize("clients,status", [("all", "SKIP"), ("cursor", "FAIL")])
def test_a_refused_write_leaves_no_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clients: str, status: str
) -> None:
    cursor = _cursor(tmp_path, "{}")
    cursor.chmod(stat.S_IREAD)
    replace = os.replace

    def refuse(source: Any, target: Any) -> None:
        if Path(target) == cursor:
            raise PermissionError(13, "Access is denied", str(target))
        replace(source, target)

    monkeypatch.setattr(setup_config.os, "replace", refuse)
    try:
        results = _register(tmp_path, clients)

        assert results["cursor"].status == status
        assert cursor.read_text(encoding="utf-8") == "{}"
        assert [path.name for path in cursor.parent.iterdir()] == ["mcp.json"]
    finally:
        cursor.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.parametrize(
    "content,status",
    [
        ('{ // my servers\n "servers": {} }', "OK"),
        # A file with comments is read: a comment is not an entry.
        ('{ // servers of CORTEX\n "servers": {} }', "OK"),
    ],
)
def test_removal_from_an_unreadable_file_without_cortex_is_done_already(
    tmp_path: Path, content: str, status: str
) -> None:
    vscode = _vscode(tmp_path, content)

    results = _unregister(tmp_path, "vscode")

    assert results["vscode"].status == status
    assert vscode.read_text(encoding="utf-8") == content


def test_removal_does_not_trust_a_file_it_cannot_read_as_text(tmp_path: Path) -> None:
    _cursor(tmp_path, '{"mcpServers": {"cortex": {}}}'.encode("utf-16-le"))

    results = _unregister(tmp_path, "cursor")

    assert results["cursor"].status == "FAIL"


@pytest.mark.parametrize(
    "content,commented",
    [
        ('{ // mine\n "servers": {} }', True),
        ('{ /* mine */ "servers": {} }', True),
        ('{ "url": "https://example.test/x", }', False),
    ],
)
def test_registration_explains_a_file_with_comments(
    tmp_path: Path, content: str, commented: bool
) -> None:
    vscode = _vscode(tmp_path, content)

    results = _register(tmp_path, "vscode")

    message = results["vscode"].message
    assert results["vscode"].status == "FAIL"
    assert ("does not edit a file with comments" in message) is commented
    assert ('"cortex": {"type": "stdio", "command": ' in message) is commented
    assert vscode.read_text(encoding="utf-8") == content


def test_cortex_settings_with_a_byte_order_mark_are_read(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(
        b'\xef\xbb\xbfschema_version = 1\r\nkb_path = "documents"\r\n'
    )

    config = load_user_config(path=path, environ={})

    assert config.kb_path is not None
    assert config.kb_path.endswith("documents")


def test_codex_settings_keep_their_byte_order_mark(tmp_path: Path) -> None:
    mark = b"\xef\xbb\xbf"
    codex = _codex(tmp_path, mark + _CORTEX.encode())

    assert _register(tmp_path, "codex")["codex"].status == "OK"
    registered = codex.read_bytes()
    assert _unregister(tmp_path, "codex")["codex"].status == "OK"

    for content in (registered, codex.read_bytes()):
        assert content.startswith(mark)
        assert content.count(mark) == 1
    assert "cortex" in tomllib.loads(registered.decode("utf-8-sig"))["mcp_servers"]
    assert json.dumps("old") not in registered.decode("utf-8-sig")


@pytest.mark.parametrize(
    "stopped,said",
    [
        ("add", "may not have been updated"),
        # Asking for the entry writes nothing.
        ("get", "was left unchanged"),
    ],
)
@pytest.mark.parametrize("clients", ["all", "registered"])
def test_only_a_stopped_command_that_writes_may_have_written(
    tmp_path: Path, clients: str, stopped: str, said: str
) -> None:
    calls: list[str] = []

    def runner(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        action = command[2]
        calls.append(action)
        # "registered" asks once before the registration asks again.
        if action == stopped:
            raise subprocess.TimeoutExpired(command, 30)
        found = clients == "registered" and calls == ["get"]
        return subprocess.CompletedProcess(command, 0 if found else 1, "", "")

    results = _register(tmp_path, clients, which=_claude, runner=runner)

    assert stopped in calls
    claude = results["claude-code"]
    assert claude.status == "SKIP"
    assert claude.message.startswith(f"the Claude CLI user scope {said}: ")


def test_a_claude_command_that_cannot_be_started_left_everything(tmp_path: Path) -> None:
    def runner(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "add" in command:
            raise OSError(5, "Access is denied")
        return subprocess.CompletedProcess(command, 1, "", "")

    claude = _register(tmp_path, "all", which=_claude, runner=runner)["claude-code"]

    assert claude.message.startswith("the Claude CLI user scope was left unchanged: ")


def _commented(command: str, script: str, *, key: str = "servers") -> str:
    entry = json.dumps({"command": command, "args": [script]})
    return (
        "{\n  // my own servers, see https://example.test/doc\n"
        f'  "{key}": {{\n'
        '    "other": {"url": "https://example.test//x, }"}, /* kept */\n'
        f'    "cortex": {entry},\n'
        "  },\n}\n"
    )


def _right_entry(root: Path) -> str:
    registry = setup_config.client_registry(
        sys.executable,
        environ={"APPDATA": str(root / "roaming")},
        home=root / "home",
        which=lambda _name: None,
    )
    entry = registry["vscode"].entry
    return _commented(str(entry["command"]), str(entry["args"][0]))


@pytest.mark.parametrize("clients", ["vscode", "all", "registered"])
def test_a_right_entry_in_a_file_with_comments_is_already_registered(
    tmp_path: Path, clients: str
) -> None:
    content = _right_entry(tmp_path).encode("utf-8")
    vscode = _vscode(tmp_path, content)

    result = _register(tmp_path, clients)["vscode"]
    checked = _run(setup_config.check_clients, tmp_path, clients)["vscode"]

    assert (result.status, result.message) == ("OK", "already registered")
    assert checked.status == "OK", checked.message
    assert vscode.read_bytes() == content
    assert [path.name for path in vscode.parent.iterdir()] == ["mcp.json"]


@pytest.mark.parametrize("clients", ["all", "registered"])
def test_a_wrong_entry_in_a_file_with_comments_gets_one_short_instruction(
    tmp_path: Path, clients: str
) -> None:
    content = _commented("gone.exe", "gone.py").encode("utf-8")
    vscode = _vscode(tmp_path, content)

    result = _register(tmp_path, clients)["vscode"]
    checked = _run(setup_config.check_clients, tmp_path, clients)["vscode"]

    line = f"[SKIP] vscode: {result.message}"
    assert result.status == "SKIP"
    assert len(line) <= 300
    assert "`cortex register --clients vscode`" in line
    assert str(vscode) not in line and "{" not in line
    assert (checked.status, checked.message) == (
        "FAIL",
        "Server command does not exist: 'gone.exe'",
    )
    assert vscode.read_bytes() == content


def test_the_explicit_command_shows_the_entry_to_add(tmp_path: Path) -> None:
    content = _commented("gone.exe", "gone.py").encode("utf-8")
    vscode = _vscode(tmp_path, content)

    result = _register(tmp_path, "vscode")["vscode"]

    assert result.status == "FAIL"
    assert '"cortex": {"type": "stdio", "command": ' in result.message
    assert vscode.read_bytes() == content


def test_an_entry_in_a_file_with_comments_is_removed_by_hand(tmp_path: Path) -> None:
    content = _commented("gone.exe", "gone.py").encode("utf-8")
    vscode = _vscode(tmp_path, content)

    result = _unregister(tmp_path, "vscode")["vscode"]

    assert result.status == "FAIL"
    assert "Remove the Cortex entry by hand" in result.message
    assert vscode.read_bytes() == content


@pytest.mark.parametrize(
    "content",
    ['{ // mine\n "servers": [] }', '{ // mine\n "servers": {', "{ /* open"],
)
def test_a_file_that_is_not_json_even_without_its_comments_stays_invalid(
    tmp_path: Path, content: str
) -> None:
    vscode = _vscode(tmp_path, content)

    checked = _run(setup_config.check_clients, tmp_path, "vscode")["vscode"]

    assert checked.status == "FAIL"
    assert checked.message.startswith("Invalid or unreadable JSON")
    assert vscode.read_text(encoding="utf-8") == content


_DESKTOP = "roaming/Claude/claude_desktop_config.json"


def _strict_file(root: Path, client: str, content: str) -> Path:
    if client == "claude-desktop":
        path = root / _DESKTOP
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
        return path
    return _cursor(root, content)


def _entry_of(root: Path, client: str) -> dict[str, Any]:
    registry = setup_config.client_registry(
        sys.executable,
        environ={"APPDATA": str(root / "roaming")},
        home=root / "home",
        which=lambda _name: None,
    )
    return dict(registry[client].entry)


@pytest.mark.parametrize("client", ["claude-desktop", "cursor"])
def test_a_tool_that_reads_strict_json_is_not_said_to_be_fine_with_comments(
    tmp_path: Path, client: str
) -> None:
    entry = json.dumps(_entry_of(tmp_path, client))
    content = f'{{\n  // off for now\n  "mcpServers": {{"cortex": {entry}}}\n}}\n'
    path = _strict_file(tmp_path, client, content)

    checked = _run(setup_config.check_clients, tmp_path, client)[client]
    named = _register(tmp_path, client)[client]
    every = _register(tmp_path, "all")[client]

    for result in (checked, named):
        assert result.status == "FAIL"
        assert result.message.startswith("Invalid or unreadable JSON")
        assert "line 2 column 3" in result.message
    assert every.status == "SKIP"
    assert path.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("client", ["claude-desktop", "cursor"])
@pytest.mark.parametrize(
    "content,status,said",
    [
        ('{ // mine\n "mcpServers": {} }', "OK", "already unregistered"),
        (
            '{ // mine\n "mcpServers": {"cortex": {}} }',
            "FAIL",
            "Remove the Cortex entry by hand",
        ),
        # Still wrong beside the comment: the first fault is the one of the tool.
        ('{ // cortex\n "mcpServers": [] }', "FAIL", "line 1 column 3"),
    ],
)
def test_removal_reads_comments_for_every_tool(
    tmp_path: Path, client: str, content: str, status: str, said: str
) -> None:
    _strict_file(tmp_path, client, content)

    result = _unregister(tmp_path, client)[client]

    assert result.status == status
    assert said in result.message


_COMMENTED_TRAILING_COMMA = '{ // mine\n "mcpServers": {},\n}'


def _refused_at(content: str) -> str:
    """Say where json refuses a file: Python 3.13 moved the place of a trailing comma."""
    try:
        json.loads(content.replace("// mine", " " * len("// mine")))
    except json.JSONDecodeError as error:
        return f"line {error.lineno} column {error.colno}"
    raise AssertionError("json accepted the content")


@pytest.mark.parametrize(
    "content,status,said",
    [
        ('{ // mine\n "mcpServers": {} }', "FAIL", "does not edit a file with comments"),
        (_COMMENTED_TRAILING_COMMA, "FAIL", _refused_at(_COMMENTED_TRAILING_COMMA)),
    ],
)
def test_gemini_reads_comments_and_no_trailing_comma(
    tmp_path: Path, content: str, status: str, said: str
) -> None:
    _file(tmp_path, ".gemini/settings.json", content)

    result = _register(tmp_path, "gemini")["gemini"]

    assert result.status == status
    assert said in result.message


def test_an_entry_that_is_there_is_replaced_and_not_added_twice(tmp_path: Path) -> None:
    _vscode(tmp_path, _commented("gone.exe", "gone.py"))

    message = _register(tmp_path, "vscode")["vscode"].message

    assert 'Replace the command and args of the "cortex" entry under "servers"' in message
    assert "Add this" not in message
    assert ': "cortex": {' in message
    assert "}}" not in message


def test_a_missing_entry_is_added_without_outer_braces(tmp_path: Path) -> None:
    _vscode(tmp_path, '{ // mine\n "servers": {} }')

    message = _register(tmp_path, "vscode")["vscode"].message

    assert 'Add this under "servers": "cortex": {' in message
    assert "Replace" not in message


def test_the_short_instruction_says_to_write_the_entry(tmp_path: Path) -> None:
    _vscode(tmp_path, _commented("gone.exe", "gone.py"))

    assert "entry to write by hand" in _register(tmp_path, "all")["vscode"].message


@pytest.mark.parametrize(
    "content,position",
    [
        ('{\n  // mine\n  "servers": {"a": {} "b": {}}\n}', "line 3 column 23"),
        ('{ /* a long note */ "servers": {} "x": 1 }', "line 1 column 35"),
        ('{ /* two\n lines */ "servers": {} "x": 1 }', "line 2 column 25"),
        ('{ // mine\n "a": [1, ], "servers": {} "x": 1 }', "line 2 column 28"),
        ('{\n  // mine\n  "servers": []\n}', "invalid 'servers' value"),
    ],
)
def test_the_fault_beside_the_comments_is_the_one_reported(
    tmp_path: Path, content: str, position: str
) -> None:
    _vscode(tmp_path, content)

    for result in (
        _register(tmp_path, "vscode")["vscode"],
        _run(setup_config.check_clients, tmp_path, "vscode")["vscode"],
    ):
        assert result.status == "FAIL"
        assert result.message.startswith("Invalid or unreadable JSON at")
        assert position in result.message


def _refuse_location(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Make every access to `folder` fail, as a denied or dropped share does."""
    for method in ("stat", "open"):
        real = getattr(Path, method)

        def refusing(path: Path, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            if path == folder or folder in path.parents:
                raise PermissionError(13, "Access is denied", str(path))
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(Path, method, refusing)


@pytest.mark.parametrize(
    "client,folder",
    [("cursor", ".cursor"), ("codex", ".codex"), ("antigravity", ".gemini/antigravity")],
)
def test_a_location_that_refuses_is_reported_and_the_others_are_processed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: str, folder: str
) -> None:
    refused = tmp_path / "home" / folder
    if client == "antigravity":
        refused.mkdir(parents=True)
        refused = tmp_path / "home" / ".gemini"
    else:
        refused.mkdir(parents=True)
    _file(tmp_path, ".lmstudio/mcp.json", "{}")
    _refuse_location(monkeypatch, refused)

    for clients in (None, "all"):
        results = _register(tmp_path, clients)
        assert results[client].status == "SKIP"
        assert "Access is denied" in results[client].message
        assert results["lmstudio"].status == "OK"
    skipped = _register(tmp_path, "registered")
    named = _register(tmp_path, client)[client]
    checked = _run(setup_config.check_clients, tmp_path, f"{client},lmstudio")
    removed = _unregister(tmp_path, f"{client},lmstudio")

    assert skipped[client].status == "SKIP"
    for result in (named, checked[client], removed[client]):
        assert result.status == "FAIL", result.message
        assert "Access is denied" in result.message
    assert checked["lmstudio"].status == "OK"
    assert removed["lmstudio"].status == "OK"
    assert removed["lmstudio"].changed


def test_unregister_exits_with_an_error_when_a_location_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "home" / ".cursor").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setattr(setup_config.shutil, "which", lambda _name: None)
    _refuse_location(monkeypatch, tmp_path / "home" / ".cursor")

    with pytest.raises(SystemExit) as stopped:
        setup_config.main(["--unregister", "--clients", "cursor"])

    assert stopped.value.code == 1


def test_doctor_reports_a_location_that_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "home" / ".cursor").mkdir(parents=True)
    context = doctor.default_context(
        environ={"APPDATA": str(tmp_path / "roaming")},
        home=tmp_path / "home",
        config_path=tmp_path / "config.toml",
    )
    context = dataclasses.replace(context, which=lambda _name: None)
    _refuse_location(monkeypatch, tmp_path / "home" / ".cursor")

    checks = {check.id: check for check in doctor._client_checks(context)}

    entry = checks["client.cursor.entry"]
    assert entry.status == "FAIL"
    assert "Access is denied" in entry.message
