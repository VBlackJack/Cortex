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
"""Setup records the folder that was meant and calls a failure a failure.

Every test that can reach the stop of the service, a reset or a deletion runs with
its own profile folders and its own endpoint suffix.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import filelock
import pytest

import doctor
import purge_command
import setup_config
import setup_wizard
from daemon_client import DaemonPaths, daemon_lock_held
from sync_contract import SyncIndexes, SyncIngestion, SyncScope, build_sync_report
from tests.test_daemon_processes import SharedHome
from tests.test_doctor import _baseline
from user_config import load_user_config
from user_config_mutation import user_config_backup_path, write_user_config_cas

_REPOSITORY = Path(__file__).resolve().parents[1]
_CLI = _REPOSITORY / "cli.py"
_BROKEN = b"not = valid = toml\n"
# A folder with an accent, saved by an editor that writes the Windows code page.
_CP1252 = 'schema_version = 1\nkb_path = "R\u00e9sum\u00e9"\n'.encode("cp1252")


@dataclasses.dataclass
class _Profile:
    """A throwaway user profile with a documents folder and an index."""

    root: Path
    environ: dict[str, str]

    @property
    def config(self) -> Path:
        return Path(self.environ["APPDATA"]) / "Cortex" / "config.toml"

    @property
    def data_home(self) -> Path:
        return Path(self.environ["LOCALAPPDATA"]) / "Cortex"

    @property
    def index(self) -> Path:
        return self.data_home / "chroma_db" / "chroma.sqlite3"

    @property
    def documents(self) -> Path:
        return self.root / "documents"

    def write_config(self, content: bytes | None = None) -> bytes:
        if content is None:
            content = (
                f"schema_version = 1\nkb_path = {json.dumps(str(self.documents))}\n"
            ).encode()
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_bytes(content)
        return content

    def write_index(self) -> None:
        self.index.parent.mkdir(parents=True, exist_ok=True)
        self.index.write_text("index", encoding="utf-8")

    def cortex(
        self, *arguments: str, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        completed = subprocess.run(
            [sys.executable, str(_CLI), *arguments],
            cwd=cwd or _REPOSITORY,
            env={**self.environ, "PYTHONIOENCODING": "utf-8"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            check=False,
        )
        assert "Traceback" not in completed.stderr, completed.stderr
        return completed

    def setup(
        self, *arguments: str, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        return self.cortex(
            "setup", "--yes", "--no-index", "--clients", "none", *arguments, cwd=cwd
        )


def _isolated_variables(root: Path) -> dict[str, str]:
    return {
        "APPDATA": str(root / "roaming"),
        "LOCALAPPDATA": str(root / "local"),
        "USERPROFILE": str(root / "profile"),
        "HOME": str(root / "profile"),
        "CORTEX_DAEMON_ENDPOINT_SUFFIX": uuid.uuid4().hex[:16],
    }


@pytest.fixture
def profile(tmp_path: Path) -> _Profile:
    environ = {
        key: value for key, value in os.environ.items() if not key.startswith("CORTEX_")
    }
    environ.update(_isolated_variables(tmp_path))
    (tmp_path / "profile").mkdir()
    (tmp_path / "documents").mkdir()
    return _Profile(tmp_path, environ)


@pytest.fixture
def isolated_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point this process at a throwaway profile; return its settings file."""
    for name in [name for name in os.environ if name.startswith("CORTEX_")]:
        monkeypatch.delenv(name)
    for name, value in _isolated_variables(tmp_path).items():
        monkeypatch.setenv(name, value)
    (tmp_path / "profile").mkdir(exist_ok=True)
    config = tmp_path / "roaming" / "Cortex" / "config.toml"
    monkeypatch.setattr(setup_config, "CORTEX_CONFIG_PATH", config)
    return config


def _choose(
    kb_arg: str | None, *, answers: list[str] | None = None, lines: list[str] | None = None
) -> str | None:
    replies = iter(answers or [])
    return setup_wizard._choose_knowledge_base(
        kb_arg,
        reset=False,
        assume_yes=answers is None,
        input_fn=lambda _prompt: next(replies),
        output_fn=(lines if lines is not None else []).append,
    )


def _relative_names(folder: Path) -> list[tuple[str, Path]]:
    names = [(".", folder), ("Notes", folder / "Notes"), ("~", folder / "profile")]
    names.append(("~/Notes", folder / "profile" / "Notes"))
    if folder.drive:
        # A drive letter alone names the current folder of that drive.
        names.append((folder.drive, folder))
    return names


@pytest.mark.parametrize("index", range(5 if os.name == "nt" else 4))
def test_setup_records_the_full_path_of_the_folder_it_checked(
    profile: _Profile, index: int
) -> None:
    (profile.root / "Notes").mkdir()
    (profile.root / "profile" / "Notes").mkdir()
    typed, meant = _relative_names(profile.root)[index]

    completed = profile.setup("--kb-path", typed, cwd=profile.root)

    assert completed.returncode == 0, completed.stdout
    recorded = load_user_config(path=profile.config, environ={}).kb_path
    assert recorded is not None and Path(recorded).is_absolute()
    assert os.path.samefile(recorded, meant)
    assert f"Documents folder: {recorded}" in completed.stdout


def test_a_typed_answer_and_the_variable_are_recorded_in_full(
    isolated_process: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "Notes").mkdir()
    monkeypatch.chdir(tmp_path)
    full = os.path.abspath("Notes")
    lines: list[str] = []

    assert _choose(None, answers=["Notes"], lines=lines) == full
    assert f"Documents folder: {full}" in lines

    monkeypatch.setenv("CORTEX_KB_PATH", "Notes")
    lines.clear()
    assert _choose(None, lines=lines) == full
    assert any("CORTEX_KB_PATH is set to Notes, which is not a full path" in x for x in lines)

    lines.clear()
    assert _choose(str(tmp_path / "Notes"), lines=lines) == full
    assert not any(line.startswith("Documents folder:") for line in lines)


def test_init_checks_and_records_the_same_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "Notes").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    path = tmp_path / "config.toml"

    assert setup_config.init_user_config(
        path=path, environ={"CORTEX_KB_PATH": "~/Notes"}, require_folder=True
    )

    recorded = load_user_config(path=path, environ={}).kb_path
    assert recorded == os.path.abspath(tmp_path / "Notes")


@pytest.mark.parametrize("value", ["Notes", chr(92) + "Notes", "D:", "D:Notes"])
def test_config_set_refuses_a_relative_folder(tmp_path: Path, value: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text('schema_version = 1\nkb_path = "before"\n', encoding="utf-8")
    before = path.read_bytes()

    with pytest.raises(ValueError, match="must be a full path") as raised:
        write_user_config_cas(
            path,
            kb_path=value,
            expected_hash=hashlib.sha256(before).hexdigest(),
            environ={},
        )

    assert os.path.abspath(value) in str(raised.value)
    assert path.read_bytes() == before


def test_config_set_refuses_a_double_quote(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"

    with pytest.raises(ValueError, match="double quote"):
        write_user_config_cas(
            path, kb_path=f'{tmp_path}"', expected_hash=None, environ={}
        )

    assert not path.exists()


def test_the_printed_command_has_no_final_separator(
    isolated_process: Path, tmp_path: Path
) -> None:
    isolated_process.parent.mkdir(parents=True)
    isolated_process.write_text(
        f"schema_version = 1\nkb_path = {json.dumps(str(tmp_path))}\n", encoding="utf-8"
    )
    other = tmp_path / "other"
    other.mkdir()
    lines: list[str] = []

    _choose(f"{other}{os.sep}", lines=lines)

    assert f'--kb-path "{other}"' in "\n".join(lines)
    # A share or a root keeps its separator through abspath: the quoting drops it.
    assert setup_wizard._quoted_folder(f"{other}{os.sep}") == f'"{other}"'
    if os.name == "nt":
        assert setup_wizard._quoted_folder("D:" + os.sep) == "D:" + os.sep


def test_a_relative_folder_in_the_file_loads_and_setup_names_the_repair(
    isolated_process: Path,
) -> None:
    isolated_process.parent.mkdir(parents=True)
    isolated_process.write_text('schema_version = 1\nkb_path = "Notes"\n', encoding="utf-8")
    lines: list[str] = []

    assert load_user_config(path=isolated_process, environ={}).kb_path == "Notes"
    _choose(None, lines=lines)

    assert (
        "[WARN] The documents folder in the settings is not a full path (Notes). To "
        'repair it, run: cortex config set --kb-path "<full path of the folder>"'
    ) in lines


@pytest.mark.parametrize(
    "from_environment,fix",
    [
        (False, 'cortex config set --kb-path "<full path of the folder>"'),
        (True, "give the CORTEX_KB_PATH variable the full path of the folder, or remove it"),
    ],
)
def test_doctor_names_a_relative_folder_and_its_repair(
    tmp_path: Path, from_environment: bool, fix: str
) -> None:
    context = _baseline(tmp_path)
    environ = {k: v for k, v in context.environ.items() if k != "CORTEX_KB_PATH"}
    if from_environment:
        environ["CORTEX_KB_PATH"] = "Notes"
    else:
        context.config_path.write_text(
            'schema_version = 1\nkb_path = "Notes"\n', encoding="utf-8"
        )
    context.environ = environ

    checks, _config, accessible = doctor._configuration_checks(context)

    found = {check.id: check.as_dict() for check in checks}
    assert accessible is False
    assert found["kb.configured"]["status"] == "FAIL"
    assert found["kb.configured"]["details"]["relative"] is True
    assert found["kb.configured"]["details"]["path"] == "Notes"
    assert found["kb.accessible"]["status"] == "SKIP"
    assert doctor._plain_message(found["kb.configured"]) == (
        "The knowledge base folder is not a full path (Notes): each program looks "
        "for it in another place"
    )
    assert doctor._fix_of(found["kb.configured"]) == fix


@pytest.mark.parametrize("content", [_BROKEN, _CP1252], ids=["toml", "cp1252"])
def test_setup_with_a_folder_stops_on_settings_it_cannot_read(
    profile: _Profile, content: bytes
) -> None:
    profile.write_config(content)

    completed = profile.setup("--kb-path", str(profile.documents))

    assert completed.returncode == 1, completed.stdout
    assert "Setup complete." not in completed.stdout
    assert "Could not read valid TOML" in completed.stdout
    assert f'cortex config set --kb-path "{profile.documents}"' in completed.stdout
    assert f"kept as {profile.config}.<date and time>.invalid.bak." in completed.stdout
    assert profile.config.read_bytes() == content


@pytest.mark.parametrize("content", [_BROKEN, _CP1252], ids=["toml", "cp1252"])
def test_setup_of_an_upgrade_keeps_exit_zero_and_never_says_complete(
    profile: _Profile, content: bytes
) -> None:
    profile.write_config(content)

    completed = profile.cortex(
        "setup", "--yes", "--clients", "registered", "--no-index"
    )

    assert completed.returncode == 0, completed.stdout
    assert "Setup complete." not in completed.stdout
    assert "[WARN] Could not read valid TOML" in completed.stdout
    assert 'cortex config set --kb-path "<full path of the folder>"' in completed.stdout
    assert "[SKIP] index skipped: the settings cannot be read" in completed.stdout


def test_settings_that_cannot_be_opened_get_no_rebuild_command(
    profile: _Profile,
) -> None:
    profile.config.mkdir(parents=True)

    completed = profile.setup("--kb-path", str(profile.documents))

    assert completed.returncode == 1, completed.stdout
    assert "Correct the file named above" in completed.stdout
    assert "cortex config set" not in completed.stdout


def test_config_commands_and_the_service_handle_a_file_that_is_not_utf8(
    profile: _Profile,
) -> None:
    profile.write_config(_CP1252)

    read = profile.cortex("config", "get", "--json")
    daemon = profile.cortex("daemon", "run")
    rebuilt = profile.cortex("config", "set", "--kb-path", str(profile.documents))

    assert json.loads(read.stdout)["valid"] is False
    assert daemon.returncode == 6, daemon.stderr
    assert rebuilt.returncode == 0, rebuilt.stderr
    assert user_config_backup_path(profile.config).read_bytes() == _CP1252


def test_a_folder_is_added_to_a_valid_file_that_names_none(profile: _Profile) -> None:
    profile.write_config(b'schema_version = 1\nexcluded_dirs = ["keep-me"]\n')

    completed = profile.setup("--kb-path", str(profile.documents))

    assert completed.returncode == 0, completed.stdout
    assert f"[OK] Documents folder set to {profile.documents}" in completed.stdout
    assert "Setup complete." in completed.stdout
    config = load_user_config(path=profile.config, environ={})
    assert config.kb_path == str(profile.documents)
    assert config.excluded_dirs == {"keep-me"}


def test_a_folder_given_by_the_variable_alone_is_not_written(profile: _Profile) -> None:
    before = profile.write_config(b"schema_version = 1\n")
    profile.environ["CORTEX_KB_PATH"] = str(profile.documents)

    completed = profile.setup()

    assert completed.returncode == 0, completed.stdout
    assert profile.config.read_bytes() == before


def test_setup_is_not_complete_without_any_folder(
    isolated_process: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    isolated_process.parent.mkdir(parents=True)
    isolated_process.write_text(
        f"schema_version = 1\nkb_path = {json.dumps(str(tmp_path))}\n", encoding="utf-8"
    )

    def lose_the_folder(plan: setup_wizard.SetupPlan) -> setup_wizard.SetupResult:
        isolated_process.write_text("schema_version = 1\n", encoding="utf-8")
        return setup_wizard.SetupResult(False, False, None, [])

    monkeypatch.setattr(setup_wizard, "run_setup", lose_the_folder)

    assert setup_wizard.main(["--yes"]) == 1

    output = capsys.readouterr().out
    assert "[FAIL] No documents folder is set." in output
    assert "Setup complete." not in output


@pytest.fixture
def running_service(profile: _Profile) -> Iterator[subprocess.Popen[bytes]]:
    profile.write_config(
        (
            f"schema_version = 1\nkb_path = {json.dumps(str(profile.documents))}\n"
            '[server]\nmode = "shared"\nidle_timeout_seconds = 0\n'
        ).encode()
    )
    profile.write_index()
    runtime = None
    if sys.platform != "win32":
        # Short: the socket path below it is too long under the folder of pytest.
        runtime = tempfile.mkdtemp(prefix="cx", dir="/tmp")
        profile.environ["XDG_RUNTIME_DIR"] = runtime
    home = SharedHome(root=profile.root, environ=profile.environ, kb=profile.documents)
    try:
        yield home.start_daemon()
    finally:
        for daemon in home.daemons:
            if daemon.poll() is None:
                daemon.kill()
            with suppress(subprocess.TimeoutExpired):
                daemon.wait(30)
        if runtime is not None:
            shutil.rmtree(runtime, ignore_errors=True)


def test_reset_stops_the_running_service_first(
    profile: _Profile, running_service: subprocess.Popen[bytes]
) -> None:
    completed = profile.setup("--reset", "--kb-path", str(profile.documents))

    assert completed.returncode == 0, completed.stdout
    assert "Stopping the shared Cortex service..." in completed.stdout
    assert running_service.wait(30) == 0
    assert not profile.index.parent.exists()
    assert not (profile.data_home / "daemon").exists()
    assert load_user_config(path=profile.config, environ={}).server_mode != "shared"


@pytest.mark.parametrize("lock_name", ["daemon/daemon.lock", "chroma_db.write.lock"])
def test_reset_deletes_nothing_while_a_lock_is_held(
    profile: _Profile, lock_name: str
) -> None:
    before = profile.write_config()
    profile.write_index()
    lock = profile.data_home / lock_name
    lock.parent.mkdir(parents=True, exist_ok=True)

    # The lock is held by this process, another one than the setup under test.
    with filelock.FileLock(lock, timeout=0):
        completed = profile.setup("--reset", "--kb-path", str(profile.documents))

    assert completed.returncode == 1, completed.stdout
    assert (
        "Nothing was deleted. Close your AI tools, run: cortex daemon stop --wait, "
        "then try again."
    ) in completed.stdout
    assert profile.config.read_bytes() == before
    assert profile.index.exists()


def test_reset_holds_the_service_lock_while_it_deletes(
    isolated_process: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = DaemonPaths.from_environ(os.environ)
    data_home = paths.directory.parent
    (data_home / "chroma_db").mkdir(parents=True)
    held: list[bool] = []
    real_reset = setup_config.reset_user_state

    def reset(**arguments: Any) -> setup_config.ResetResult:
        held.append(daemon_lock_held(paths))
        return real_reset(**arguments)

    monkeypatch.setattr(purge_command, "_default_stop_daemon", lambda environ: "not_running")
    monkeypatch.setattr(setup_wizard, "reset_user_state", reset)

    result = setup_wizard._stop_service_and_reset()

    assert held == [True]
    assert result.data_home_removed is True
    assert not data_home.exists()


@pytest.mark.parametrize("damaged", [False, True], ids=["valid", "damaged"])
@pytest.mark.parametrize(
    "case", ["section_name", "section_is_a_file", "client_name"]
)
def test_reset_checks_the_new_choices_before_it_deletes(
    profile: _Profile, damaged: bool, case: str
) -> None:
    before = profile.write_config(_BROKEN if damaged else None)
    profile.write_index()
    profile.environ["CORTEX_INDEX_MODE"] = "sections"
    profile.environ["CORTEX_INDEX_SECTIONS"] = "knowledge"
    arguments = ["--reset", "--kb-path", str(profile.documents)]
    expected = "Unknown client(s): nobody"
    if case == "section_name":
        profile.environ["CORTEX_INDEX_SECTIONS"] = "../x"
        expected = "CORTEX_INDEX_SECTIONS must contain"
    elif case == "section_is_a_file":
        (profile.documents / "knowledge").write_text("a file", encoding="utf-8")
        expected = "The folder of the section 'knowledge' cannot be created"
    if case == "client_name":
        completed = profile.cortex(
            "setup", "--yes", "--no-index", "--clients", "nobody", *arguments
        )
    else:
        completed = profile.setup(*arguments)

    assert completed.returncode == 1, completed.stdout
    assert expected in completed.stdout
    assert ".absent" not in completed.stdout
    if case == "section_name":
        assert str(profile.config) in completed.stdout
    assert profile.config.read_bytes() == before
    assert profile.index.exists()


@pytest.mark.parametrize("damaged", [False, True], ids=["valid", "damaged"])
def test_reset_repairs_and_creates_the_sections(profile: _Profile, damaged: bool) -> None:
    profile.write_config(_BROKEN if damaged else None)
    profile.write_index()
    profile.environ["CORTEX_INDEX_MODE"] = "sections"
    profile.environ["CORTEX_INDEX_SECTIONS"] = "knowledge"

    completed = profile.setup("--reset", "--kb-path", str(profile.documents))

    assert completed.returncode == 0, completed.stdout
    assert (profile.documents / "knowledge").is_dir()
    assert not profile.index.exists()
    config = load_user_config(path=profile.config, environ={})
    assert config.included_sections == {"knowledge"}


def _claude_target(executable: str) -> setup_config.ClientTarget:
    return setup_config.client_registry(
        sys.executable, environ={}, home=_REPOSITORY, which=lambda _name: executable
    )["claude-code"]


@pytest.mark.parametrize("letter", ["\u00e9", "\u00c1"])
def test_claude_answers_are_read_as_utf8(letter: str) -> None:
    passed: dict[str, Any] = {}
    payload = f"Jos{letter}".encode()

    def runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        passed.update(kwargs)
        child = f"import sys; sys.stdout.buffer.write({payload!r})"
        return subprocess.run([sys.executable, "-c", child], **kwargs)

    answer = setup_config._run_claude(
        _claude_target("claude"), ["mcp", "get", "cortex"], runner=runner
    )

    assert answer.stdout == f"Jos{letter}"
    assert (passed["encoding"], passed["errors"]) == ("utf-8", "replace")


@pytest.mark.parametrize("letter", ["\u00e9", "\u00c1"])
def test_the_doctor_reads_the_claude_answer_as_utf8(tmp_path: Path, letter: str) -> None:
    context = _baseline(tmp_path, which_map={"claude": "claude"})
    entry = setup_config.client_registry(
        context.python_exe, environ=context.environ, home=context.home
    )["claude-code"].entry
    answer = " ".join([letter, str(entry["command"]), *entry["args"]]).encode()
    passed: dict[str, Any] = {}

    def runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        passed.update(kwargs)
        child = f"import sys; sys.stdout.buffer.write({answer!r})"
        return subprocess.run([sys.executable, "-c", child], **kwargs)

    context.runner = runner

    checks = {check.id: check for check in doctor._client_checks(context)}

    assert checks["client.claude-code.paths"].status == "OK"
    assert (passed["encoding"], passed["errors"]) == ("utf-8", "replace")


def _register(
    root: Path, clients: str | None, **arguments: Any
) -> dict[str, setup_config.ClientResult]:
    arguments.setdefault("which", lambda _name: None)
    results = setup_config.register_clients(
        sys.executable,
        clients=clients,
        environ={"APPDATA": str(root / "roaming")},
        home=root / "home",
        quiet=True,
        **arguments,
    )
    return {result.client: result for result in results}


def test_a_null_server_table_counts_as_empty(tmp_path: Path) -> None:
    claude = tmp_path / "roaming" / "Claude" / "claude_desktop_config.json"
    cursor = tmp_path / "home" / ".cursor" / "mcp.json"
    for path, text in ((claude, '{"mcpServers": null}'), (cursor, "{}")):
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")

    results = _register(tmp_path, None)

    assert results["claude-desktop"].status == "OK"
    assert results["cursor"].status == "OK"
    for path in (claude, cursor):
        assert "cortex" in json.loads(path.read_text(encoding="utf-8"))["mcpServers"]


def _codex_saved_during_claude_call(root: Path, content: str) -> Any:
    codex = root / "home" / ".codex" / "config.toml"
    codex.parent.mkdir(parents=True)
    codex.write_text('model = "before"\n', encoding="utf-8")

    def runner(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if command[1:3] == ["mcp", "get"]:
            return subprocess.CompletedProcess(command, 1, "", "")
        codex.write_text(content, encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    return codex, runner


def test_a_setting_saved_during_the_claude_call_is_kept(tmp_path: Path) -> None:
    codex, runner = _codex_saved_during_claude_call(
        tmp_path, 'model = "before"\nadded = "meanwhile"\n'
    )

    results = _register(tmp_path, None, which=lambda _name: "claude", runner=runner)

    assert results["codex"].status == "OK"
    text = codex.read_text(encoding="utf-8")
    assert 'added = "meanwhile"' in text
    assert "[mcp_servers.cortex]" in text


@pytest.mark.parametrize(
    "clients,status", [(None, "SKIP"), ("claude-code,codex,cursor", "FAIL")]
)
def test_a_file_broken_meanwhile_follows_the_rule_of_the_first_pass(
    tmp_path: Path, clients: str | None, status: str
) -> None:
    codex, runner = _codex_saved_during_claude_call(tmp_path, "broken = = toml\n")
    (tmp_path / "home" / ".cursor").mkdir(parents=True)

    results = _register(tmp_path, clients, which=lambda _name: "claude", runner=runner)

    assert results["codex"].status == status
    assert results["cursor"].status == "OK"
    assert codex.read_text(encoding="utf-8") == "broken = = toml\n"


def _result(
    *clients: setup_config.ClientResult, skipped: int = 0, empty: int = 0
) -> setup_wizard.SetupResult:
    report = build_sync_report(
        counters={
            "published_files": 1,
            "added_chunks": 1,
            "deleted_chunks": 0,
            "removed_files": 0,
            "skipped_files": skipped,
            "empty_files": empty,
            "errors": 0,
        },
        scope=SyncScope(
            requested_section=None,
            resolved_sections=(),
            index_whole_folder=True,
            included_ingestion_documents=False,
        ),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        indexes=SyncIndexes(chroma="ok", lexical="ok"),
        errors=[],
    )
    return setup_wizard.SetupResult(False, True, None, list(clients), report=report)


def test_the_summary_counts_what_the_counters_say(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_wizard._render_result(_result(skipped=3, empty=2))

    output = capsys.readouterr().out
    assert ", nothing to do for 3, 2 without text or too large." in output
    assert "already up to date" not in output


_ABSENT = setup_config.ClientResult("codex", "SKIP", "client not installed")
_LEFT = setup_config.ClientResult("cursor", "SKIP", "the file was left unchanged")
_ONCE_INSTALLED = "No AI tool was connected. Run `cortex register` once one is installed."


@pytest.mark.parametrize(
    "results,clients,sentence",
    [
        ((_ABSENT,), None, _ONCE_INSTALLED),
        ((), "registered", _ONCE_INSTALLED),
        ((), "none", "as asked. To connect one later: cortex register"),
        ((_ABSENT, _LEFT), "all", "the lines above say why and what to run."),
    ],
)
def test_the_summary_says_why_no_tool_was_connected(
    capsys: pytest.CaptureFixture[str],
    results: tuple[setup_config.ClientResult, ...],
    clients: str | None,
    sentence: str,
) -> None:
    setup_wizard._render_result(_result(*results), clients=clients)

    assert sentence in capsys.readouterr().out
