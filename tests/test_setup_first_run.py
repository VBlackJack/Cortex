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
"""First installation on an ordinary folder, and client files that stay intact."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

import profile_command
import setup_config
import setup_wizard
from sync_contract import (
    SyncError,
    SyncIndexes,
    SyncIngestion,
    SyncReport,
    SyncScope,
    build_sync_report,
)
from user_config import load_user_config, render_user_config
from user_config_mutation import write_user_config_cas

_ROOT = Path(__file__).resolve().parents[1]

# Stands in for the indexer: it selects files from the configuration setup wrote,
# with the walk and the policy the real synchronization uses, and loads no model.
_END_TO_END = """
import json, sys, types
from pathlib import Path

def sync_report(section=None, verbose=True):
    import config
    from chunker_utils import is_excluded_path
    from section_roots import locate_section
    from source_walk import walk_source_files
    from sync_contract import SyncIndexes, SyncIngestion, SyncScope, build_sync_report

    sections = ["."] if config.INDEX_WHOLE_FOLDER else sorted(config.INCLUDED_SECTIONS)
    seen = []
    for name in sections:
        location = locate_section(Path(config.KB_PATH), name, {})
        if not location.directory.is_dir():
            continue
        for path in walk_source_files(location.directory, {".md", ".pdf"}).files:
            if not is_excluded_path(Path(location.logical_path(path))):
                seen.append(path.name)
    Path(sys.argv[1]).write_text(json.dumps(sorted(seen)), encoding="utf-8")
    stats = dict.fromkeys(
        ["published_files", "added_chunks", "deleted_chunks", "removed_files",
         "skipped_files", "empty_files", "errors"], 0)
    stats["published_files"] = stats["added_chunks"] = len(seen)
    return build_sync_report(
        counters=stats,
        scope=SyncScope(requested_section=None, resolved_sections=(),
                        index_whole_folder=True, included_ingestion_documents=False),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        indexes=SyncIndexes(chroma="ok", lexical="ok"),
        errors=[],
    )

sys.modules["indexer"] = types.SimpleNamespace(sync_report=sync_report)
import setup_wizard
raise SystemExit(setup_wizard.main(sys.argv[2:]))
"""


def _isolated_environment(tmp_path: Path) -> dict[str, str]:
    """Return a process environment whose whole profile lives under tmp_path."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("CORTEX_")
    }
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    environment.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(tmp_path / "roaming"),
            "LOCALAPPDATA": str(tmp_path / "local"),
            "PYTHONPATH": str(_ROOT),
            "PATH": "",
        }
    )
    return environment


def _config_file(tmp_path: Path) -> Path:
    return tmp_path / "roaming" / "Cortex" / "config.toml"


def _run_setup_process(
    tmp_path: Path, *arguments: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _END_TO_END, str(tmp_path / "seen.json"), *arguments],
        cwd=tmp_path,
        env=_isolated_environment(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )


def _ordinary_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "Documents"
    for relative in ("Recipes/soup.md", "Trips/2026/plan.md", "todo.md"):
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# Title\n\nSome text.\n", encoding="utf-8")
    tooling = folder / "Code" / "node_modules" / "package" / "readme.md"
    tooling.parent.mkdir(parents=True)
    tooling.write_text("# Dependency\n", encoding="utf-8")
    return folder


def test_setup_indexes_an_ordinary_folder_and_says_how_many(tmp_path: Path) -> None:
    folder = _ordinary_folder(tmp_path)

    completed = _run_setup_process(
        tmp_path, "--yes", "--clients", "none", "--kb-path", str(folder)
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    written = tomllib.loads(_config_file(tmp_path).read_text(encoding="utf-8"))
    assert written["index_whole_folder"] is True
    assert "node_modules" in written["excluded_dirs"]
    seen = json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))
    assert seen == ["plan.md", "soup.md", "todo.md"]
    assert "Found 3 documents (3 Markdown, 0 PDF)" in completed.stdout
    assert "[OK] index built: 3 documents indexed, 3 passages added." in completed.stdout


def test_setup_refuses_a_missing_folder_before_writing(tmp_path: Path) -> None:
    completed = _run_setup_process(
        tmp_path, "--yes", "--clients", "none", "--kb-path", str(tmp_path / "nowhere")
    )

    assert completed.returncode == 1
    assert "does not exist" in completed.stdout
    assert not _config_file(tmp_path).exists()


def test_setup_without_a_terminal_fails_with_one_sentence(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "setup_wizard", "--clients", "none", "--no-index"],
        cwd=tmp_path,
        env=_isolated_environment(tmp_path),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert completed.returncode == 1
    assert "No terminal is available" in completed.stdout
    assert "Traceback" not in completed.stderr


def _report(
    *, published: int = 0, errors: list[SyncError] | None = None
) -> SyncReport:
    failures = errors or []
    return build_sync_report(
        counters={
            "published_files": published,
            "added_chunks": published,
            "deleted_chunks": 0,
            "removed_files": 0,
            "skipped_files": 0,
            "empty_files": 0,
            "errors": len(failures),
        },
        scope=SyncScope(
            requested_section=None,
            resolved_sections=(),
            index_whole_folder=True,
            included_ingestion_documents=False,
        ),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        indexes=SyncIndexes(chroma="ok", lexical="ok"),
        errors=failures,
    )


def _setup_with_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    report: SyncReport,
    counted: setup_wizard.DocumentCount,
) -> int:
    monkeypatch.setattr(setup_config, "CORTEX_CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.setenv("CORTEX_KB_PATH", str(tmp_path))
    original = setup_wizard.run_setup

    def run(plan: setup_wizard.SetupPlan) -> setup_wizard.SetupResult:
        return original(
            plan,
            init_fn=lambda **_kwargs: True,
            register_fn=lambda _python, **_kwargs: [],
            index_fn=lambda: report,
            count_fn=lambda: counted,
        )

    monkeypatch.setattr(setup_wizard, "run_setup", run)
    return setup_wizard.main(["--yes", "--clients", "none"])


def test_a_failed_index_is_reported_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = _report(
        errors=[SyncError(code="chroma_publication_failed", phase="publish_chroma", path="a.md")]
    )
    assert report.status == "failed"

    code = _setup_with_report(
        tmp_path, monkeypatch, report, setup_wizard.DocumentCount("kb", 1, 0)
    )

    output = capsys.readouterr().out
    assert code == 1
    assert "[FAIL] index not built: chroma_publication_failed" in output
    assert "Run cortex sync again" in output
    assert "[OK] index built" not in output


def test_a_partial_index_names_the_first_unreadable_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    errors = [
        SyncError(code="extraction_failed", phase="extract", path=f"bad-{number}.pdf")
        for number in range(1, 8)
    ]
    report = _report(published=2, errors=errors)
    assert report.status == "partial"

    code = _setup_with_report(
        tmp_path, monkeypatch, report, setup_wizard.DocumentCount("kb", 2, 7)
    )

    output = capsys.readouterr().out
    assert code == 0
    assert "2 documents indexed, 2 passages added" in output
    assert "7 files or folders could not be read" in output
    assert "bad-5.pdf" in output and "bad-6.pdf" not in output


def test_an_empty_folder_succeeds_and_says_what_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _setup_with_report(
        tmp_path, monkeypatch, _report(), setup_wizard.DocumentCount("kb", 0, 0)
    )

    output = capsys.readouterr().out
    assert code == 0
    assert "add Markdown or PDF files to kb, then run `cortex sync`" in output
    assert "[OK] index built" not in output


def test_interactive_setup_asks_the_folder_first_and_again_when_it_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _ordinary_folder(tmp_path)
    monkeypatch.setattr(setup_config, "CORTEX_CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.delenv("CORTEX_KB_PATH", raising=False)
    answers = iter([str(tmp_path / "nowhere"), str(folder), "none", "n"])
    prompts: list[str] = []
    plans: list[setup_wizard.SetupPlan] = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    def run(plan: setup_wizard.SetupPlan) -> setup_wizard.SetupResult:
        plans.append(plan)
        return setup_wizard.SetupResult(True, False, None, [])

    monkeypatch.setattr(setup_wizard, "run_setup", run)

    assert setup_wizard.main([], input_fn=answer, output_fn=lambda _line: None) == 0
    assert plans == [
        setup_wizard.SetupPlan(clients="none", build_index=False, kb_path=str(folder))
    ]
    assert [prompt.split()[0] for prompt in prompts] == ["Path", "Path", "MCP", "Build"]
    assert all(name in prompts[2] for name in setup_config.CLIENT_NAMES)


@pytest.mark.parametrize("confirmation", ["", "y"])
def test_the_user_profile_needs_a_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, confirmation: str
) -> None:
    profile = tmp_path / "profile"
    narrow = tmp_path / "narrow"
    profile.mkdir()
    narrow.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: profile))
    monkeypatch.setattr(setup_config, "CORTEX_CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.delenv("CORTEX_KB_PATH", raising=False)
    answers = iter([confirmation, str(narrow)])

    chosen = setup_wizard._choose_knowledge_base(
        str(profile),
        reset=False,
        assume_yes=False,
        input_fn=lambda _prompt: next(answers),
        output_fn=lambda _line: None,
    )

    assert chosen == (str(profile) if confirmation else str(narrow))


def test_an_existing_configuration_says_which_folder_stays_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('schema_version = 1\nkb_path = "configured"\n', encoding="utf-8")
    monkeypatch.setattr(setup_config, "CORTEX_CONFIG_PATH", config_path)
    monkeypatch.setenv("CORTEX_KB_PATH", "from-environment")
    lines: list[str] = []

    setup_wizard._choose_knowledge_base(
        "requested",
        reset=False,
        assume_yes=True,
        input_fn=lambda _prompt: "",
        output_fn=lines.append,
    )

    output = "\n".join(lines)
    assert "--kb-path was not applied" in output
    assert "Folder in use: from-environment" in output
    assert 'cortex config set --json --expected-hash ' in output
    assert "It wins over the configuration folder configured" in output


def test_config_set_widens_a_new_file_but_never_a_rebuilt_one(tmp_path: Path) -> None:
    created = tmp_path / "new" / "config.toml"
    write_user_config_cas(created, kb_path=str(tmp_path / "kb"), expected_hash=None, environ={})
    new_config = load_user_config(path=created, environ={})

    broken = tmp_path / "config.toml"
    broken.write_text("not = valid = toml", encoding="utf-8")
    snapshot_hash = hashlib.sha256(broken.read_bytes()).hexdigest()
    write_user_config_cas(
        broken, kb_path=str(tmp_path / "kb"), expected_hash=snapshot_hash, environ={}
    )
    rebuilt = load_user_config(path=broken, environ={})

    assert new_config.index_whole_folder is True
    assert "site-packages" in new_config.excluded_dirs
    assert rebuilt.index_whole_folder is False
    assert "site-packages" not in rebuilt.excluded_dirs


def test_a_file_written_before_loads_the_same_values(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('schema_version = 1\nkb_path = "kb"\n', encoding="utf-8")
    before = path.read_bytes()

    assert not setup_config.init_user_config(path=path, environ={"CORTEX_KB_PATH": "other"})
    config = load_user_config(path=path, environ={})

    assert path.read_bytes() == before
    assert config.index_whole_folder is False
    assert config.excluded_dirs == {
        ".datacron",
        "_archive",
        "_trash",
        "_attachments",
        "zzz_Corbeille",
        "_inbox",
        "_journal",
    }


def test_a_profile_listing_sections_switches_the_dry_run_and_the_apply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = {
        "APPDATA": str(tmp_path / "roaming"),
        "LOCALAPPDATA": str(tmp_path / "local"),
    }
    config_path = _config_file(tmp_path)
    kb = str(tmp_path / "kb")
    write_user_config_cas(config_path, kb_path=kb, expected_hash=None, environ={})
    sections = sorted(load_user_config(path=config_path, environ={}).included_sections)
    profile = tmp_path / "team.toml"
    profile.write_text(
        'schema_version = 1\nname = "Team"\n[knowledge_base]\n'
        f"included_sections = {json.dumps(sections)}\n",
        encoding="utf-8",
    )

    def apply(*extra: str) -> dict[str, Any]:
        arguments = ["apply", str(profile), "--json", *extra]
        assert profile_command.main(arguments, environ=environ) == 0
        return json.loads(capsys.readouterr().out)

    planned = apply("--dry-run")
    applied = apply()

    assert planned["config_changed"] is True
    assert planned["reindex_required"] is True
    assert any("from the whole folder" in step for step in planned["next_steps"])
    assert applied["next_steps"] == planned["next_steps"]
    assert load_user_config(path=config_path, environ={}).index_whole_folder is False


def _client_files(tmp_path: Path) -> tuple[Path, Path]:
    claude = tmp_path / "roaming" / "Claude" / "claude_desktop_config.json"
    codex = tmp_path / "home" / ".codex" / "config.toml"
    claude.parent.mkdir(parents=True)
    codex.parent.mkdir(parents=True)
    return claude, codex


def _register(
    tmp_path: Path, clients: str | None, **kwargs: Any
) -> list[setup_config.ClientResult]:
    kwargs.setdefault("which", lambda _name: None)
    return setup_config.register_clients(
        sys.executable,
        clients=clients,
        environ={"APPDATA": str(tmp_path / "roaming")},
        home=tmp_path / "home",
        quiet=True,
        **kwargs,
    )


def test_one_broken_client_file_does_not_block_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    claude, codex = _client_files(tmp_path)
    codex.write_text("not = valid = toml", encoding="utf-8")
    broken = codex.read_bytes()
    for name, value in _isolated_environment(tmp_path).items():
        if name in {"HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATH"}:
            monkeypatch.setenv(name, value)

    with pytest.raises(SystemExit) as exc:
        setup_config.main(["--yes", "--clients", "all", "--json"])

    payload = json.loads(capsys.readouterr().out)
    assert exc.value.code == 0
    assert "cortex" in json.loads(claude.read_text(encoding="utf-8"))["mcpServers"]
    assert codex.read_bytes() == broken
    assert set(payload) == {
        "schema_version",
        "action",
        "all_successful",
        "registered_count",
        "failed_count",
        "skipped_count",
        "clients",
    }
    assert all(
        set(client) == {"name", "status", "message", "successful"}
        and client["status"] in {"OK", "SKIP", "FAIL"}
        for client in payload["clients"]
    )
    skipped = next(item for item in payload["clients"] if item["name"] == "codex")
    assert skipped["status"] == "SKIP"
    assert str(codex) in skipped["message"]
    assert "cortex register --clients codex" in skipped["message"]
    assert setup_config.client_result_label(
        setup_config.ClientResult("codex", "SKIP", skipped["message"])
    ) == "SKIP"


def test_a_different_claude_code_entry_is_skipped_unless_named(tmp_path: Path) -> None:
    def runner(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert command[1:4] == ["mcp", "get", "cortex"]
        return subprocess.CompletedProcess(command, 0, "something else", "")

    def which(name: str) -> str | None:
        return "claude" if name == "claude" else None

    everything = _register(tmp_path, "all", which=which, runner=runner)
    named = _register(tmp_path, "claude-code", which=which, runner=runner)

    skipped = next(item for item in everything if item.client == "claude-code")
    assert skipped.status == "SKIP"
    assert "claude mcp remove" in skipped.message
    assert named[0].status == "FAIL"


def test_registered_leaves_clients_without_an_entry_alone(tmp_path: Path) -> None:
    claude, codex = _client_files(tmp_path)
    claude.write_text('{"mcpServers": {"cortex": {"command": "old"}}}', encoding="utf-8")
    codex.write_text('model = "x"\n', encoding="utf-8")

    results = _register(tmp_path, "registered")

    assert [(item.client, item.status) for item in results] == [("claude-desktop", "OK")]
    assert codex.read_text(encoding="utf-8") == 'model = "x"\n'


def test_registered_with_nothing_registered_writes_nothing(tmp_path: Path) -> None:
    claude, codex = _client_files(tmp_path)

    assert _register(tmp_path, "registered") == []
    assert not claude.exists() and not codex.exists()


def test_json_registration_keeps_the_keys_the_user_added(tmp_path: Path) -> None:
    claude, _codex = _client_files(tmp_path)
    claude.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "cortex": {
                        "command": "old",
                        "args": [],
                        "env": {"A": "1"},
                        "timeout": 5,
                        "disabled": True,
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    _register(tmp_path, "claude-desktop")

    entry = json.loads(claude.read_text(encoding="utf-8"))["mcpServers"]["cortex"]
    assert entry["command"] != "old" and entry["args"]
    assert (entry["env"], entry["timeout"], entry["disabled"]) == ({"A": "1"}, 5, True)


def _codex_entry(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))["mcp_servers"]["cortex"]


def test_codex_registration_completes_the_startup_timeout_once(tmp_path: Path) -> None:
    _claude, codex = _client_files(tmp_path)
    _register(tmp_path, "codex")
    assert _codex_entry(codex)["startup_timeout_sec"] == 60

    # A correct entry that only lacks the key, with a value spread on lines.
    command = json.dumps(_codex_entry(codex)["command"])
    arguments = json.dumps(_codex_entry(codex)["args"][0])
    codex.write_text(
        f"[mcp_servers.cortex]\ncommand = {command}\nargs = [\n  {arguments},\n]\n",
        encoding="utf-8",
    )
    completed = _register(tmp_path, "codex")

    assert completed[0].changed
    assert _codex_entry(codex)["startup_timeout_sec"] == 60
    assert not _register(tmp_path, "codex")[0].changed


def test_codex_registration_keeps_a_startup_timeout_the_user_set(tmp_path: Path) -> None:
    _claude, codex = _client_files(tmp_path)
    codex.write_text(
        '[mcp_servers.cortex]\ncommand = "old"\nstartup_timeout_sec = 5\n',
        encoding="utf-8",
    )

    _register(tmp_path, "codex")

    assert _codex_entry(codex)["startup_timeout_sec"] == 5
    assert _codex_entry(codex)["command"] != "old"


def test_rendered_new_configuration_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    assert setup_config.init_user_config(path=path, environ={"CORTEX_KB_PATH": "kb"})

    config = load_user_config(path=path, environ={})

    assert render_user_config(config) == path.read_text(encoding="utf-8")


def test_a_missing_knowledge_folder_is_not_an_index_with_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = _report(
        errors=[SyncError(code="vault_unavailable", phase="validate", path="X:/gone")]
    )
    assert report.status == "partial"

    code = _setup_with_report(
        tmp_path, monkeypatch, report, setup_wizard.DocumentCount("X:/gone", 0, 0)
    )

    output = capsys.readouterr().out
    assert code == 1
    assert "[FAIL] index not built" in output
    assert "X:/gone" in output
    assert "Correct the documents folder" in output
    assert "index built" not in output


def test_check_registered_looks_only_at_clients_holding_an_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claude, codex = _client_files(tmp_path)
    claude.write_text('{"mcpServers": {"cortex": {"command": "old"}}}', encoding="utf-8")
    codex.write_text('model = "x"\n', encoding="utf-8")
    arguments: dict[str, Any] = {
        "clients": "registered",
        "environ": {"APPDATA": str(tmp_path / "roaming")},
        "home": tmp_path / "home",
        "which": lambda _name: None,
    }

    results = setup_config.check_clients(sys.executable, **arguments)
    assert [item.client for item in results] == ["claude-desktop"]

    claude.write_text("{}", encoding="utf-8")
    capsys.readouterr()
    assert setup_config.check_clients(sys.executable, **arguments) == []
    assert capsys.readouterr().out == (
        "[OK] No client has a Cortex entry; nothing to check.\n"
    )
    assert "registered" not in setup_config.build_parser("cortex unregister").format_help()
