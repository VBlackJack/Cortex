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
"""Safe multi-client MCP registration tests."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

import setup_config


def _which(mapping: dict[str, str]):
    return lambda name: mapping.get(name)


def _make_detected_paths(tmp_path: Path) -> tuple[Path, Path, Path]:
    appdata = tmp_path / "appdata"
    home = tmp_path / "home"
    claude = appdata / "Claude" / "claude_desktop_config.json"
    codex = home / ".codex" / "config.toml"
    gemini = home / ".gemini" / "settings.json"
    for path in (claude, codex, gemini):
        path.parent.mkdir(parents=True, exist_ok=True)
    return claude, codex, gemini


def _register(
    tmp_path: Path,
    clients: str,
    *,
    which=None,
    runner=None,
) -> list[setup_config.ClientResult]:
    kwargs: dict[str, Any] = {
        "clients": clients,
        "environ": {"APPDATA": str(tmp_path / "appdata")},
        "home": tmp_path / "home",
        "which": which or _which({}),
    }
    if runner is not None:
        kwargs["runner"] = runner
    return setup_config.register_clients(sys.executable, **kwargs)


def _unregister(
    tmp_path: Path,
    clients: str,
    *,
    which=None,
    runner=None,
) -> list[setup_config.ClientResult]:
    kwargs: dict[str, Any] = {
        "clients": clients,
        "environ": {"APPDATA": str(tmp_path / "appdata")},
        "home": tmp_path / "home",
        "which": which or _which({}),
    }
    if runner is not None:
        kwargs["runner"] = runner
    return setup_config.unregister_clients(sys.executable, **kwargs)


def test_registry_declares_paths_formats_and_entries(tmp_path: Path) -> None:
    registry = setup_config.client_registry(
        sys.executable,
        environ={"APPDATA": str(tmp_path / "appdata")},
        home=tmp_path / "home",
        which=_which({"claude": "claude", "codex": "codex", "gemini": "gemini"}),
    )

    assert tuple(registry) == setup_config.CLIENT_NAMES
    assert registry["claude-desktop"].config_path == (
        tmp_path / "appdata" / "Claude" / "claude_desktop_config.json"
    )
    assert registry["gemini"].config_path == tmp_path / "home" / ".gemini" / "settings.json"
    assert registry["codex"].config_path == tmp_path / "home" / ".codex" / "config.toml"
    assert registry["codex"].config_format == "toml-table:mcp_servers.cortex"
    assert registry["claude-code"].config_format == "claude-cli-user-scope"
    assert registry["gemini"].entry["args"] == [str(setup_config.SERVER_PY)]


def test_setup_prompt_catalog_covers_every_python_interactive_choice() -> None:
    assert set(setup_config._SETUP_PROMPT_EXPLANATIONS) == set(setup_config._SetupPrompt)
    for explanation in setup_config._SETUP_PROMPT_EXPLANATIONS.values():
        assert explanation.option
        assert explanation.default
        assert explanation.consequence


def test_build_server_entry_preserves_python_and_frozen_forms(tmp_path: Path) -> None:
    python_exe = tmp_path / "python"
    server_py = tmp_path / "server.py"
    cortex_exe = tmp_path / "cortex"

    assert setup_config.build_server_entry(
        frozen=False,
        exe_path=str(cortex_exe),
        python_exe=str(python_exe),
        server_py=server_py,
    ) == {
        "command": str(python_exe.resolve()),
        "args": [str(server_py)],
    }
    assert setup_config.build_server_entry(
        frozen=True,
        exe_path=str(cortex_exe),
        python_exe=str(python_exe),
        server_py=server_py,
    ) == {
        "command": str(cortex_exe.resolve()),
        "args": ["serve"],
    }


def test_frozen_registration_writes_executable_serve_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, _, _ = _make_detected_paths(tmp_path)
    cortex_exe = tmp_path / "cortex.exe"
    cortex_exe.write_bytes(b"fixture")
    monkeypatch.setattr(setup_config.sys, "frozen", True, raising=False)
    monkeypatch.setattr(setup_config.sys, "executable", str(cortex_exe))

    results = _register(tmp_path, "claude-desktop")
    entry = json.loads(claude.read_text(encoding="utf-8"))["mcpServers"]["cortex"]

    assert results[0].successful
    assert entry["command"] == str(cortex_exe.resolve())
    assert entry["args"] == ["serve"]


def test_frozen_runtime_checks_use_bundled_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cortex_exe = tmp_path / "cortex.exe"
    cortex_exe.write_bytes(b"fixture")
    imported: list[str] = []

    def import_module(name: str) -> object:
        imported.append(name)
        return object()

    def forbidden_subprocess(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("frozen runtime checks must not spawn cortex.exe as Python")

    monkeypatch.setattr(setup_config.importlib, "import_module", import_module)
    monkeypatch.setattr(setup_config.subprocess, "run", forbidden_subprocess)

    assert setup_config.check_python(str(cortex_exe), frozen=True)
    assert setup_config.check_packages(str(cortex_exe), frozen=True)
    assert imported == [package.split("[")[0] for package in setup_config.REQUIRED_PACKAGES]


def test_registry_respects_home_and_appdata_environment(tmp_path: Path) -> None:
    registry = setup_config.client_registry(
        sys.executable,
        environ={
            "HOME": str(tmp_path / "fake-home"),
            "APPDATA": str(tmp_path / "fake-appdata"),
        },
        which=_which({}),
    )

    assert registry["codex"].config_path == tmp_path / "fake-home" / ".codex" / "config.toml"
    assert registry["gemini"].config_path == (
        tmp_path / "fake-home" / ".gemini" / "settings.json"
    )


@pytest.mark.parametrize("client", ["claude-desktop", "codex", "gemini"])
def test_file_client_registration_is_idempotent(tmp_path: Path, client: str) -> None:
    claude, codex, gemini = _make_detected_paths(tmp_path)
    paths = {"claude-desktop": claude, "codex": codex, "gemini": gemini}

    first = _register(tmp_path, client)
    first_bytes = paths[client].read_bytes()
    first_backups = sorted(paths[client].parent.glob(f"{paths[client].name}.*.bak"))
    second = _register(tmp_path, client)

    assert first == [setup_config.ClientResult(client, "OK", first[0].message, True)]
    assert second == [setup_config.ClientResult(client, "OK", "already registered")]
    assert paths[client].read_bytes() == first_bytes
    assert sorted(paths[client].parent.glob(f"{paths[client].name}.*.bak")) == first_backups


def test_json_foreign_keys_and_servers_are_preserved_with_backup(tmp_path: Path) -> None:
    claude, _, _ = _make_detected_paths(tmp_path)
    original = {
        "theme": "dark",
        "mcpServers": {
            "foreign": {"command": "foreign", "args": ["serve"]},
            "cortex": {"command": "old", "args": ["old.py"]},
        },
    }
    claude.write_text(json.dumps(original), encoding="utf-8")

    result = _register(tmp_path, "claude-desktop")
    updated = json.loads(claude.read_text(encoding="utf-8"))
    backups = list(claude.parent.glob(f"{claude.name}.*.bak"))

    assert result[0].changed
    assert updated["theme"] == "dark"
    assert updated["mcpServers"]["foreign"] == original["mcpServers"]["foreign"]
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == json.dumps(original)


def test_json_unregistration_preserves_foreign_data_and_creates_backup(
    tmp_path: Path,
) -> None:
    claude, _, _ = _make_detected_paths(tmp_path)
    original = {
        "theme": "dark",
        "mcpServers": {
            "foreign": {"command": "foreign", "args": ["serve"]},
            "cortex": {"command": "old", "args": ["serve"]},
        },
    }
    claude.write_text(json.dumps(original), encoding="utf-8")

    first = _unregister(tmp_path, "claude-desktop")
    first_bytes = claude.read_bytes()
    backups = list(claude.parent.glob(f"{claude.name}.*.bak"))
    second = _unregister(tmp_path, "claude-desktop")
    updated = json.loads(first_bytes.decode("utf-8"))

    assert first[0].changed
    assert updated["theme"] == "dark"
    assert updated["mcpServers"] == {"foreign": original["mcpServers"]["foreign"]}
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == json.dumps(original)
    assert second == [
        setup_config.ClientResult("claude-desktop", "OK", "already unregistered")
    ]
    assert claude.read_bytes() == first_bytes
    assert list(claude.parent.glob(f"{claude.name}.*.bak")) == backups


def test_client_replacement_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    claude, _, _ = _make_detected_paths(tmp_path)
    claude.write_text("{}", encoding="utf-8")
    real_replace = os.replace
    replacements: list[tuple[Path, Path]] = []

    def recording_replace(source: str | Path, destination: str | Path) -> None:
        replacements.append((Path(source), Path(destination)))
        real_replace(source, destination)

    monkeypatch.setattr(setup_config.os, "replace", recording_replace)

    _register(tmp_path, "claude-desktop")

    assert len(replacements) == 1
    assert replacements[0][0].parent == claude.parent
    assert replacements[0][1] == claude


def test_codex_preserves_non_cortex_bytes_and_unknown_cortex_keys(
    tmp_path: Path,
) -> None:
    _, codex, _ = _make_detected_paths(tmp_path)
    prefix = (
        '# user comment\r\nmodel = "custom"\r\n\r\n[mcp_servers.other]\r\n'
        'command = "other"\r\n\r\n'
    )
    cortex = (
        '[mcp_servers.cortex]\r\ncommand = "old"\r\nargs = ["old.py"]\r\n'
        "enabled = true # keep\r\n"
    )
    suffix = '\r\n[projects."workspace"]\r\ntrust_level = "trusted"\r\n'
    codex.write_bytes((prefix + cortex + suffix).encode("utf-8"))

    _register(tmp_path, "codex")
    updated = codex.read_bytes().decode("utf-8")

    assert updated.startswith(prefix)
    assert updated.endswith(suffix)
    assert "enabled = true # keep\n" in updated.replace("\r\n", "\n")
    assert '[mcp_servers.other]\ncommand = "other"' in updated.replace("\r\n", "\n")


def test_codex_unregistration_removes_only_cortex_table(tmp_path: Path) -> None:
    _, codex, _ = _make_detected_paths(tmp_path)
    prefix = (
        '# user comment\r\nmodel = "custom"\r\n\r\n[mcp_servers.other]\r\n'
        'command = "other"\r\nargs = ["serve"]\r\n\r\n'
    )
    cortex = (
        '[mcp_servers.cortex]\r\ncommand = "cortex"\r\nargs = ["serve"]\r\n'
        "enabled = true\r\n"
    )
    suffix = '\r\n[projects."workspace"]\r\ntrust_level = "trusted"\r\n'
    original = (prefix + cortex + suffix).encode("utf-8")
    codex.write_bytes(original)

    result = _unregister(tmp_path, "codex")
    updated = codex.read_bytes().decode("utf-8")
    backups = list(codex.parent.glob(f"{codex.name}.*.bak"))

    assert result[0].changed
    assert updated == prefix + suffix
    assert "mcp_servers.cortex" not in updated
    assert len(backups) == 1
    assert backups[0].read_bytes() == original


_CODEX_NEIGHBOUR_SUFFIXES = {
    "array_of_tables": (
        '[[mcp_servers.other_list]]\ncommand = "C:/other/tool.exe"\nargs = ["--x"]\n'
    ),
    "standard_table": '[other]\ncommand = "C:/other/tool.exe"\nargs = ["--x"]\n',
}


@pytest.mark.parametrize("shape", sorted(_CODEX_NEIGHBOUR_SUFFIXES))
def test_codex_registration_never_rewrites_following_table(
    tmp_path: Path, shape: str
) -> None:
    tomllib = setup_config.tomllib
    _, codex, _ = _make_detected_paths(tmp_path)
    suffix = _CODEX_NEIGHBOUR_SUFFIXES[shape]
    original = '[mcp_servers.cortex]\ncommand = "old"\nargs = ["old.py"]\n\n' + suffix
    codex.write_text(original, encoding="utf-8", newline="\n")

    results = _register(tmp_path, "codex")
    updated = codex.read_text(encoding="utf-8")
    parsed = tomllib.loads(updated)
    before = tomllib.loads(original)

    assert results[0].status == "OK"
    assert updated.endswith("\n\n" + suffix)
    assert parsed["mcp_servers"]["cortex"]["command"] != "old"
    if shape == "array_of_tables":
        assert parsed["mcp_servers"]["other_list"] == before["mcp_servers"]["other_list"]
    else:
        assert parsed["other"] == before["other"]


@pytest.mark.parametrize("shape", sorted(_CODEX_NEIGHBOUR_SUFFIXES))
def test_codex_unregistration_keeps_following_table(tmp_path: Path, shape: str) -> None:
    _, codex, _ = _make_detected_paths(tmp_path)
    suffix = _CODEX_NEIGHBOUR_SUFFIXES[shape]
    original = '[mcp_servers.cortex]\ncommand = "old"\nargs = ["old.py"]\n\n' + suffix
    codex.write_text(original, encoding="utf-8", newline="\n")

    results = _unregister(tmp_path, "codex")

    assert results[0].changed
    assert codex.read_text(encoding="utf-8") == "\n" + suffix


def test_codex_rewrite_that_would_corrupt_other_content_is_refused(
    tmp_path: Path,
) -> None:
    _, codex, _ = _make_detected_paths(tmp_path)
    # A nested array line starting with "[" ends the table early, so the
    # missing "args" key would be inserted inside the array literal.
    original = (
        '[mcp_servers.cortex]\ncommand = "old"\nmatrix = [\n  ["a", "b"],\n]\n'
    )
    codex.write_text(original, encoding="utf-8", newline="\n")

    results = _register(tmp_path, "codex")

    assert results[0].status == "FAIL"
    assert codex.read_text(encoding="utf-8") == original
    assert list(codex.parent.glob(f"{codex.name}.*.bak")) == []


@pytest.mark.parametrize(
    ("client", "content"),
    [
        ("claude-desktop", "{not-json"),
        ("gemini", "[]"),
        ("codex", '[mcp_servers.cortex\ncommand = "broken"'),
    ],
)
def test_corrupt_client_config_aborts_without_writing(
    tmp_path: Path, client: str, content: str
) -> None:
    claude, codex, gemini = _make_detected_paths(tmp_path)
    paths = {"claude-desktop": claude, "codex": codex, "gemini": gemini}
    path = paths[client]
    path.write_text(content, encoding="utf-8")

    results = _register(tmp_path, client)

    assert results[0].status == "FAIL"
    assert path.read_text(encoding="utf-8") == content
    assert list(path.parent.glob(f"{path.name}.*.bak")) == []


def test_preflight_failure_prevents_other_selected_writes(tmp_path: Path) -> None:
    claude, codex, _ = _make_detected_paths(tmp_path)
    claude.write_text('{"foreign": true}', encoding="utf-8")
    codex.write_text("not = valid = toml", encoding="utf-8")
    before = claude.read_bytes()

    results = _register(tmp_path, "claude-desktop,codex")

    assert results[0].client == "codex"
    assert results[0].status == "FAIL"
    assert claude.read_bytes() == before
    assert list(claude.parent.glob(f"{claude.name}.*.bak")) == []


def test_unregistration_failure_does_not_block_other_clients(tmp_path: Path) -> None:
    claude, codex, _ = _make_detected_paths(tmp_path)
    claude.write_text(
        json.dumps({"mcpServers": {"cortex": {"command": "old"}}}),
        encoding="utf-8",
    )
    codex.write_text("cortex = valid = toml", encoding="utf-8")

    results = _unregister(tmp_path, "codex,claude-desktop")
    updated = json.loads(claude.read_text(encoding="utf-8"))

    assert [result.status for result in results] == ["FAIL", "OK"]
    assert results[1].changed
    assert "cortex" not in updated["mcpServers"]
    assert codex.read_text(encoding="utf-8") == "cortex = valid = toml"


def test_absent_client_is_clean_skip(tmp_path: Path) -> None:
    results = _register(tmp_path, "gemini")

    assert results == [
        setup_config.ClientResult("gemini", "SKIP", "client not installed")
    ]
    assert not (tmp_path / "home" / ".gemini").exists()


def test_default_selection_contains_only_detected_clients(tmp_path: Path) -> None:
    (tmp_path / "home" / ".codex").mkdir(parents=True)
    results = _register(tmp_path, None)

    assert [result.client for result in results] == ["codex"]


def test_claude_code_uses_documented_user_scope_cli_and_is_idempotent(
    tmp_path: Path,
) -> None:
    state = {"registered": False}
    calls: list[list[str]] = []

    def runner(command, **_kwargs):
        calls.append(command)
        if command[1:4] == ["mcp", "get", "cortex"]:
            if not state["registered"]:
                return setup_config.subprocess.CompletedProcess(command, 1, "", "missing")
            output = f"{Path(sys.executable).resolve()} {setup_config.SERVER_PY}"
            return setup_config.subprocess.CompletedProcess(command, 0, output, "")
        assert command[1:6] == ["mcp", "add", "--scope", "user", "cortex"]
        state["registered"] = True
        return setup_config.subprocess.CompletedProcess(command, 0, "added", "")

    which = _which({"claude": "claude"})
    first = _register(tmp_path, "claude-code", which=which, runner=runner)
    second = _register(tmp_path, "claude-code", which=which, runner=runner)

    assert first[0].changed
    assert second == [
        setup_config.ClientResult(
            "claude-code", "OK", "already registered at user scope"
        )
    ]
    assert sum(call[1:3] == ["mcp", "add"] for call in calls) == 1


def test_claude_code_unregistration_uses_user_scope_and_is_idempotent(
    tmp_path: Path,
) -> None:
    state = {"registered": True}
    calls: list[list[str]] = []

    def runner(command, **_kwargs):
        calls.append(command)
        if command[1:4] == ["mcp", "get", "cortex"]:
            return setup_config.subprocess.CompletedProcess(
                command,
                0 if state["registered"] else 1,
                "registered" if state["registered"] else "",
                "" if state["registered"] else "missing",
            )
        assert command[1:6] == ["mcp", "remove", "--scope", "user", "cortex"]
        if not state["registered"]:
            return setup_config.subprocess.CompletedProcess(
                command, 1, "", 'No MCP server named "cortex" in user scope'
            )
        state["registered"] = False
        return setup_config.subprocess.CompletedProcess(command, 0, "removed", "")

    which = _which({"claude": "claude"})
    first = _unregister(tmp_path, "claude-code", which=which, runner=runner)
    second = _unregister(tmp_path, "claude-code", which=which, runner=runner)

    assert first[0].changed
    assert second == [
        setup_config.ClientResult(
            "claude-code", "OK", "already unregistered at user scope"
        )
    ]
    # The removal is asked for directly each time, never after `mcp get`.
    assert [call[1:3] for call in calls] == [["mcp", "remove"], ["mcp", "remove"]]


def test_check_reports_entry_and_valid_paths(tmp_path: Path) -> None:
    _make_detected_paths(tmp_path)
    _register(tmp_path, "codex")

    results = setup_config.check_clients(
        sys.executable,
        clients="codex,gemini",
        environ={"APPDATA": str(tmp_path / "appdata")},
        home=tmp_path / "home",
        which=_which({}),
    )

    assert results[0].status == "OK"
    assert results[1].status == "FAIL"
    assert "missing" in results[1].message


def _make_extra_client_paths(tmp_path: Path) -> tuple[Path, Path, Path]:
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    cursor = home / ".cursor" / "mcp.json"
    windsurf = home / ".codeium" / "windsurf" / "mcp_config.json"
    vscode = appdata / "Code" / "User" / "mcp.json"
    for path in (cursor, windsurf, vscode):
        path.parent.mkdir(parents=True, exist_ok=True)
    return cursor, windsurf, vscode


def test_registry_declares_extra_user_scope_clients(tmp_path: Path) -> None:
    registry = setup_config.client_registry(
        sys.executable,
        environ={"APPDATA": str(tmp_path / "appdata")},
        home=tmp_path / "home",
        which=_which({}),
    )

    assert registry["cursor"].config_path == tmp_path / "home" / ".cursor" / "mcp.json"
    assert registry["cursor"].config_format == "json"
    assert registry["windsurf"].config_path == (
        tmp_path / "home" / ".codeium" / "windsurf" / "mcp_config.json"
    )
    assert registry["windsurf"].config_format == "json"
    assert registry["vscode"].config_path == (
        tmp_path / "appdata" / "Code" / "User" / "mcp.json"
    )
    assert registry["vscode"].config_format == "json-servers"
    assert registry["vscode"].entry["type"] == "stdio"


def test_antigravity_and_lmstudio_registry_paths(tmp_path: Path) -> None:
    registry = setup_config.client_registry(
        sys.executable,
        environ={"APPDATA": str(tmp_path / "appdata")},
        home=tmp_path / "home",
        which=_which({}),
    )

    antigravity = registry["antigravity"]
    assert antigravity.config_path == (
        tmp_path / "home" / ".gemini" / "config" / "mcp_config.json"
    )
    assert antigravity.config_format == "json"
    assert antigravity.detect_path == tmp_path / "home" / ".gemini" / "antigravity"
    lmstudio = registry["lmstudio"]
    assert lmstudio.config_path == tmp_path / "home" / ".lmstudio" / "mcp.json"
    assert lmstudio.config_format == "json"
    assert lmstudio.detect_path is None


def test_antigravity_is_not_detected_from_gemini_footprint_alone(tmp_path: Path) -> None:
    (tmp_path / "home" / ".gemini").mkdir(parents=True)
    registry = setup_config.client_registry(
        sys.executable,
        environ={"APPDATA": str(tmp_path / "appdata")},
        home=tmp_path / "home",
        which=_which({}),
    )
    target = registry["antigravity"]

    assert not setup_config._client_is_detected(target)

    (tmp_path / "home" / ".gemini" / "antigravity").mkdir()
    assert setup_config._client_is_detected(target)


def test_antigravity_and_lmstudio_write_mcpservers_entry(tmp_path: Path) -> None:
    (tmp_path / "home" / ".gemini" / "antigravity").mkdir(parents=True)
    (tmp_path / "home" / ".lmstudio").mkdir(parents=True)
    _register(tmp_path, "antigravity")
    _register(tmp_path, "lmstudio")

    antigravity = tmp_path / "home" / ".gemini" / "config" / "mcp_config.json"
    lmstudio = tmp_path / "home" / ".lmstudio" / "mcp.json"
    for path in (antigravity, lmstudio):
        data = json.loads(path.read_text(encoding="utf-8"))
        entry = data["mcpServers"]["cortex"]
        assert entry["command"] == str(Path(sys.executable).resolve())
        assert entry["args"] == [str(setup_config.SERVER_PY)]
        assert "type" not in entry


def test_registration_into_existing_empty_json_file_succeeds(tmp_path: Path) -> None:
    config = tmp_path / "home" / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text("", encoding="utf-8")

    results = _register(tmp_path, "antigravity")

    assert [result.status for result in results] == ["OK"]
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["mcpServers"]["cortex"]["command"] == str(Path(sys.executable).resolve())


def test_all_selection_includes_every_known_client(tmp_path: Path) -> None:
    registry = setup_config.client_registry(
        sys.executable,
        environ={"APPDATA": str(tmp_path / "appdata")},
        home=tmp_path / "home",
        which=_which({}),
    )

    selected = setup_config.parse_client_selection("all", registry)

    assert selected == list(setup_config.CLIENT_NAMES)
    assert len(selected) == 9


def test_cursor_and_windsurf_write_mcpservers_entry(tmp_path: Path) -> None:
    cursor, windsurf, _ = _make_extra_client_paths(tmp_path)
    _register(tmp_path, "cursor")
    _register(tmp_path, "windsurf")

    for path in (cursor, windsurf):
        data = json.loads(path.read_text(encoding="utf-8"))
        entry = data["mcpServers"]["cortex"]
        assert entry["command"] == str(Path(sys.executable).resolve())
        assert entry["args"] == [str(setup_config.SERVER_PY)]
        assert "type" not in entry


def test_vscode_writes_servers_entry_with_stdio_type(tmp_path: Path) -> None:
    _, _, vscode = _make_extra_client_paths(tmp_path)
    _register(tmp_path, "vscode")

    data = json.loads(vscode.read_text(encoding="utf-8"))

    assert "mcpServers" not in data
    entry = data["servers"]["cortex"]
    assert entry["type"] == "stdio"
    assert entry["command"] == str(Path(sys.executable).resolve())
    assert entry["args"] == [str(setup_config.SERVER_PY)]


def test_vscode_preserves_foreign_servers_and_backs_up(tmp_path: Path) -> None:
    _, _, vscode = _make_extra_client_paths(tmp_path)
    original = {
        "servers": {
            "foreign": {"type": "stdio", "command": "foreign", "args": ["serve"]},
        }
    }
    vscode.write_text(json.dumps(original), encoding="utf-8")

    result = _register(tmp_path, "vscode")
    updated = json.loads(vscode.read_text(encoding="utf-8"))
    backups = list(vscode.parent.glob(f"{vscode.name}.*.bak"))

    assert result[0].changed
    assert updated["servers"]["foreign"] == original["servers"]["foreign"]
    assert updated["servers"]["cortex"]["type"] == "stdio"
    assert len(backups) == 1


def test_init_non_interactive_without_kb_path_fails_without_prompting(
    tmp_path: Path,
) -> None:
    def forbidden(_prompt: str) -> str:
        raise AssertionError("input must not be called in non-interactive mode")

    path = tmp_path / "config.toml"

    with pytest.raises(setup_config.CortexConfigError):
        setup_config.init_user_config(
            path=path, environ={}, input_fn=forbidden, assume_yes=True
        )

    assert not path.exists()


def test_knowledge_base_prompt_is_preceded_by_centralized_guidance(
    tmp_path: Path,
) -> None:
    events: list[tuple[str, str]] = []
    kb_path = tmp_path / "knowledge"
    kb_path.mkdir()

    def output(message: str) -> None:
        events.append(("output", message))

    def answer(prompt: str) -> str:
        events.append(("prompt", prompt))
        return str(kb_path)

    assert setup_config.init_user_config(
        path=tmp_path / "config.toml",
        environ={"LOCALAPPDATA": str(tmp_path / "local")},
        input_fn=answer,
        output_fn=output,
    )

    prompt_index = next(index for index, event in enumerate(events) if event[0] == "prompt")
    guidance = [message for _, message in events[prompt_index - 3 : prompt_index]]
    assert guidance[0].startswith("  Option:")
    assert guidance[1].startswith("  Default:")
    assert guidance[2].startswith("  Consequence:")
    assert "%LOCALAPPDATA%\\Cortex" in guidance[2]


def test_register_client_prompt_preserves_detected_default_and_is_explained() -> None:
    events: list[tuple[str, str]] = []

    def output(message: str) -> None:
        events.append(("output", message))

    def answer(prompt: str) -> str:
        events.append(("prompt", prompt))
        return ""

    selected = setup_config._prompt_client_selection(
        None,
        assume_yes=False,
        input_fn=answer,
        output_fn=output,
    )

    assert selected is None
    assert [kind for kind, _ in events] == ["output", "output", "output", "prompt"]
    assert "detected clients only" in events[1][1]


def test_register_yes_mode_has_no_guidance_or_prompt() -> None:
    output: list[str] = []

    def forbidden(_prompt: str) -> str:
        raise AssertionError("input must not be called in non-interactive mode")

    assert (
        setup_config._prompt_client_selection(
            None,
            assume_yes=True,
            input_fn=forbidden,
            output_fn=output.append,
        )
        is None
    )
    assert output == []


def test_yes_flag_skips_interactive_legacy_migration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        setup_config,
        "offer_legacy_data_migration",
        lambda *args, **kwargs: calls.append("migrate"),
    )
    monkeypatch.setattr(
        setup_config,
        "register_clients",
        lambda *args, **kwargs: [],
    )

    with pytest.raises(SystemExit):
        setup_config.main(["--yes", "--clients", "none"])
    assert calls == []

    with pytest.raises(SystemExit):
        setup_config.main(["--clients", "none"])
    assert calls == ["migrate"]


def test_register_json_emits_clean_schema_v1_payload(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    claude, _codex, _gemini = _make_detected_paths(tmp_path)
    monkeypatch.setattr(setup_config, "detect_python", lambda: sys.executable)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))

    def fake_register(
        python_exe: str,
        *,
        clients: str | None = None,
        quiet: bool = False,
        **_kwargs: object,
    ) -> list[setup_config.ClientResult]:
        assert python_exe == sys.executable
        assert clients == "all"
        assert quiet is True
        return [
            setup_config.ClientResult("claude-desktop", "OK", f"updated {claude}", changed=True),
            setup_config.ClientResult("cursor", "SKIP", "client not installed"),
            setup_config.ClientResult("vscode", "FAIL", "permission denied"),
        ]

    monkeypatch.setattr(setup_config, "register_clients", fake_register)

    with pytest.raises(SystemExit) as exc:
        setup_config.main(["--yes", "--clients", "all", "--json"])

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload == {
        "schema_version": 1,
        "action": "register",
        "all_successful": False,
        "registered_count": 1,
        "failed_count": 1,
        "skipped_count": 1,
        "clients": [
            {
                "name": "claude-desktop",
                "status": "OK",
                "message": f"updated {claude}",
                "successful": True,
            },
            {
                "name": "cursor",
                "status": "SKIP",
                "message": "client not installed",
                "successful": True,
            },
            {
                "name": "vscode",
                "status": "FAIL",
                "message": "permission denied",
                "successful": False,
            },
        ],
    }


def test_register_json_requires_yes_when_not_doctor() -> None:
    with pytest.raises(SystemExit) as exc:
        setup_config.main(["--clients", "all", "--json"])

    assert exc.value.code == 2


def test_register_clients_quiet_writes_no_stdout(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _make_detected_paths(tmp_path)
    results = setup_config.register_clients(
        sys.executable,
        clients="all",
        environ={"APPDATA": str(tmp_path / "appdata")},
        home=tmp_path / "home",
        which=_which({}),
        quiet=True,
    )

    captured = capsys.readouterr()
    assert captured.out == ""
    assert any(result.client == "claude-desktop" and result.successful for result in results)
    assert any(result.client == "vscode" and result.status == "SKIP" for result in results)
