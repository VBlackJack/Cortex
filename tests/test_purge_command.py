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
"""Tests for verifiable per-user cleanup via `cortex purge`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import filelock
import pytest

import purge_command
from confluence_writer.constants import EXIT_ERROR, EXIT_INVALID_INPUT, EXIT_LOCKED, EXIT_OK
from daemon_client import DaemonPaths, daemon_lock_held
from ingestion.credentials import (
    CORTEX_CREDENTIAL_USER_NAME,
    CredentialDeleteError,
    CredentialReadError,
)


class _OwnerReader:
    """Stub for the credential UserName lookup; absent targets are not in the mapping."""

    def __init__(self, owners: dict[str, str | None] | None = None) -> None:
        self._owners = owners or {}

    def read_user_name(self, target_name: str) -> str | None:
        return self._owners.get(target_name)


@pytest.fixture(autouse=True)
def _no_real_credential_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        purge_command.WindowsCredentialOwnerReader,
        "read_user_name",
        lambda _self, _target: None,
    )


class _RecordingDeleter:
    def __init__(
        self,
        *,
        result: bool = True,
        failing_targets: set[str] | None = None,
    ) -> None:
        self.calls: list[str] = []
        self._result = result
        self._failing_targets = failing_targets or set()

    def delete(self, target_name: str) -> bool:
        self.calls.append(target_name)
        if target_name in self._failing_targets:
            raise CredentialDeleteError(f"failed deleting {target_name}")
        return self._result


def _seed_environment(tmp_path: Path) -> tuple[dict[str, str], dict[str, Path]]:
    app_data = tmp_path / "roaming"
    local_app_data = tmp_path / "local"
    temp_dir = tmp_path / "temp"
    kb_path = tmp_path / "kb"
    kb_path.mkdir(parents=True)
    (kb_path / "guide.md").write_text("# Knowledge", encoding="utf-8")

    cfg_dir = app_data / "Cortex"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.toml").write_text(
        f'schema_version = 1\nkb_path = "{kb_path.as_posix()}"\n',
        encoding="utf-8",
    )
    (cfg_dir / "confluence.toml").write_text(
        'credential_target = "cortex-prod-pat"\n',
        encoding="utf-8",
    )

    data_home = local_app_data / "Cortex"
    (data_home / "chroma_db").mkdir(parents=True)
    (data_home / "chroma_db" / "chroma.sqlite3").write_bytes(b"sqlite")
    (data_home / "models").mkdir(parents=True)
    (data_home / "models" / "weights.onnx").write_bytes(b"weights")
    (data_home / "logs").mkdir(parents=True)
    (data_home / "logs" / "cortex.log").write_text("log", encoding="utf-8")
    temp_dir.mkdir(parents=True)

    environ = {
        "APPDATA": str(app_data),
        "LOCALAPPDATA": str(local_app_data),
        "TEMP": str(temp_dir),
        "TMP": str(temp_dir),
    }
    paths = {
        "kb_path": kb_path,
        "cfg_dir": cfg_dir,
        "data_home": data_home,
        "models_dir": data_home / "models",
    }
    return environ, paths


def _as_a_model_cache(models: Path) -> None:
    """Put the seeded weights where a model cache holds them."""
    (models / "models--x").mkdir()
    (models / "weights.onnx").rename(models / "models--x" / "weights.onnx")


def test_purge_requires_confirmation_when_non_interactive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, paths = _seed_environment(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    deleter = _RecordingDeleter()

    code, report = purge_command.run_purge(
        ["--json"],
        environ=environ,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=deleter,
    )

    assert code == EXIT_INVALID_INPUT
    assert report is None
    assert (paths["cfg_dir"] / "config.toml").is_file()
    assert deleter.calls == []


def test_purge_dry_run_is_strictly_read_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, paths = _seed_environment(tmp_path)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)
    daemon_called = False

    def stop_daemon(_env: dict[str, str]) -> str:
        nonlocal daemon_called
        daemon_called = True
        return "stopped"

    deleter = _RecordingDeleter()
    code, report = purge_command.run_purge(
        ["--dry-run"],
        environ=environ,
        stop_daemon_fn=stop_daemon,  # type: ignore[arg-type]
        credential_deleter=deleter,
    )

    assert code == EXIT_OK
    assert report is not None
    assert report.dry_run is True
    assert report.daemon_status == "skipped_dry_run"
    assert report.models_preserved is True
    assert daemon_called is False
    assert deleter.calls == []
    assert str(paths["models_dir"]) in report.skipped_paths
    assert (paths["data_home"] / "chroma_db" / "chroma.sqlite3").is_file()
    assert (paths["cfg_dir"] / "config.toml").is_file()


def test_purge_preserves_models_by_default_and_never_touches_kb_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, paths = _seed_environment(tmp_path)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)
    deleter = _RecordingDeleter(result=True)

    code, report = purge_command.run_purge(
        ["--yes"],
        environ=environ,
        stop_daemon_fn=lambda _env: "stopped",
        credential_deleter=deleter,
    )

    assert code == EXIT_OK
    assert report is not None
    assert report.verified_clean is True
    assert report.models_preserved is True
    assert (paths["models_dir"] / "weights.onnx").is_file()
    assert not (paths["data_home"] / "chroma_db").exists()
    assert not paths["cfg_dir"].exists()
    assert (paths["kb_path"] / "guide.md").is_file()
    assert deleter.calls == ["cortex-prod-pat", "cortex-spike"]


def test_purge_include_models_removes_everything_and_deletes_custom_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, paths = _seed_environment(tmp_path)
    _as_a_model_cache(paths["models_dir"])
    custom_store = tmp_path / "custom_store"
    custom_chroma = custom_store / "chroma_custom"
    custom_chroma.mkdir(parents=True)
    (custom_chroma / "chroma.sqlite3").write_bytes(b"db")
    (custom_store / "lexical.db").write_bytes(b"lex")
    (custom_store / "lexical.db-wal").write_bytes(b"wal")
    custom_ingestion = tmp_path / "custom_ingestion"
    generation = custom_ingestion / "doc" / "generations" / "g1"
    generation.mkdir(parents=True)
    (generation / "manifest.json").write_text(
        '{"schema_version": 1, "generation_id": "g1", '
        '"published_at": "2026-01-01T00:00:00+00:00", "documents": [], "tombstones": []}',
        encoding="utf-8",
    )

    (paths["cfg_dir"] / "config.toml").write_text(
        f'schema_version = 1\nkb_path = "{paths["kb_path"].as_posix()}"\n'
        f'chroma_path = "{custom_chroma.as_posix()}"\n',
        encoding="utf-8",
    )
    environ["CORTEX_INGESTION_DATA_ROOT"] = str(custom_ingestion)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)

    code, report = purge_command.run_purge(
        ["--yes", "--include-models", "--keep-config", "--keep-credentials"],
        environ=environ,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=_RecordingDeleter(),
    )

    assert code == EXIT_OK
    assert report is not None
    assert report.verified_clean is True
    assert report.models_preserved is False
    assert not paths["data_home"].exists()
    assert not custom_chroma.exists()
    assert not (custom_store / "lexical.db").exists()
    assert not (custom_store / "lexical.db-wal").exists()
    assert not custom_ingestion.exists()
    assert (paths["cfg_dir"] / "config.toml").is_file()
    assert (paths["kb_path"] / "guide.md").is_file()


def test_purge_ignores_a_chroma_path_environment_variable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, _paths = _seed_environment(tmp_path)
    stray_store = tmp_path / "stray_store"
    stray_chroma = stray_store / "chroma_stray"
    stray_chroma.mkdir(parents=True)
    (stray_chroma / "keep.bin").write_bytes(b"data")
    (stray_store / "lexical.db").write_bytes(b"lex")
    environ["CORTEX_CHROMA_PATH"] = str(stray_chroma)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)

    code, report = purge_command.run_purge(
        ["--yes", "--keep-config", "--keep-credentials"],
        environ=environ,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=_RecordingDeleter(),
    )

    assert code == EXIT_OK
    assert report is not None
    assert (stray_chroma / "keep.bin").is_file()
    assert (stray_store / "lexical.db").is_file()


def test_purge_refuses_kb_overlap_and_ancestor_or_symlink_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, paths = _seed_environment(tmp_path)
    # Point chroma_path directly inside kb_path (adversarial/unsafe).
    bad_chroma = paths["kb_path"] / "inside_kb"
    bad_chroma.mkdir()
    (bad_chroma / "secret.txt").write_text("keep me", encoding="utf-8")
    # A file purge takes for its own, so only the documents folder keeps it.
    (bad_chroma / "chroma.sqlite3").write_bytes(b"sqlite")
    (paths["cfg_dir"] / "config.toml").write_text(
        f'schema_version = 1\nkb_path = "{paths["kb_path"].as_posix()}"\n'
        f'chroma_path = "{bad_chroma.as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)

    code, report = purge_command.run_purge(
        ["--yes"],
        environ=environ,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=_RecordingDeleter(),
    )

    assert code == EXIT_ERROR
    assert report is not None
    assert report.verified_clean is False
    assert str(bad_chroma) in report.skipped_paths
    assert (bad_chroma / "secret.txt").is_file()
    assert (bad_chroma / "chroma.sqlite3").is_file()

    # Also prove _is_safe_removable_path blocks ancestor-of-kb_path and reparse points.
    assert (
        purge_command._is_safe_removable_path(
            paths["kb_path"].parent,
            [tmp_path / "unrelated"],
            [paths["kb_path"]],
        )
        is False
    )
    monkeypatch.setattr(purge_command, "_has_reparse_ancestor", lambda _p: True)
    assert purge_command._is_safe_removable_path(paths["data_home"], [], []) is False


def test_purge_blocks_on_held_write_lock_without_deleting(tmp_path: Path) -> None:
    environ, paths = _seed_environment(tmp_path)
    lock_file = paths["data_home"] / "chroma_db.write.lock"
    lock = filelock.FileLock(str(lock_file), timeout=0)
    with lock.acquire(timeout=0):
        code, report = purge_command.run_purge(
            ["--yes"],
            environ=environ,
            stop_daemon_fn=lambda _env: "not_running",
            credential_deleter=_RecordingDeleter(),
        )

    assert code == EXIT_LOCKED
    assert report is None
    assert (paths["data_home"] / "chroma_db" / "chroma.sqlite3").is_file()
    assert (paths["cfg_dir"] / "config.toml").is_file()


def test_purge_retains_config_on_credential_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, paths = _seed_environment(tmp_path)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)
    deleter = _RecordingDeleter(failing_targets={"cortex-prod-pat"})

    code, report = purge_command.run_purge(
        ["--yes"],
        environ=environ,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=deleter,
    )

    assert code == EXIT_ERROR
    assert report is not None
    assert report.verified_clean is False
    assert (paths["cfg_dir"] / "config.toml").is_file()


def test_purge_unregister_json_emits_valid_json_without_stdout_pollution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import setup_config

    environ, _paths = _seed_environment(tmp_path)
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    # The lock of this profile, as a person has it. The one the suite shares stays on
    # disk on Linux, where an earlier test leaves it to be deleted first.
    monkeypatch.delenv("CORTEX_WRITE_LOCK_PATH", raising=False)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)
    monkeypatch.setattr(
        purge_command.WindowsCredentialDeleter,
        "delete",
        lambda _self, _target: True,
    )
    monkeypatch.setattr(purge_command, "_default_stop_daemon", lambda _env: "not_running")

    def fake_unregister_clients(
        *_args: object, **_kwargs: object
    ) -> list[setup_config.ClientResult]:
        print("NOISY UNREGISTER STDOUT")
        return [setup_config.ClientResult("claude-code", "OK", "unregistered", changed=True)]

    monkeypatch.setattr(setup_config, "unregister_clients", fake_unregister_clients)
    exit_code = purge_command.main(["--yes", "--unregister", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == EXIT_OK
    assert payload["operation"] == "purge"
    assert payload["verified_clean"] is True
    assert payload["unregistered_clients"] == ["claude-code:OK"]
    assert os.path.basename(payload["removed_paths"][0]) in (
        "Cortex",
        "chroma_db",
        "logs",
        "metrics",
    )


def test_purge_removes_metrics_and_blocks_on_held_metrics_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env, paths = _seed_environment(tmp_path)
    metrics_dir = paths["data_home"] / "metrics"
    metrics_dir.mkdir(parents=True, exist_ok=True)
    usage_file = metrics_dir / "usage.jsonl"
    usage_file.write_text("{}\n", encoding="utf-8")
    lock_file = metrics_dir / "usage.jsonl.lock"

    held = filelock.FileLock(str(lock_file), timeout=0)
    with held.acquire(timeout=0):
        exit_locked, _ = purge_command.run_purge(
            ["--yes"],
            environ=env,
            stop_daemon_fn=lambda _env: "not_running",
            credential_deleter=_RecordingDeleter(),
        )
    assert exit_locked == EXIT_LOCKED

    exit_clean, report = purge_command.run_purge(
        ["--yes", "--json"],
        environ=env,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=_RecordingDeleter(),
    )
    assert exit_clean == EXIT_OK
    assert report is not None
    assert report.verified_clean is True
    assert not usage_file.exists()


def test_default_stop_daemon_handles_daemon_rejected_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from daemon_client import DaemonRejectedError

    async def _reject(_kind: object, _env: object) -> tuple[object, object]:
        raise DaemonRejectedError("bad_token", {"status": "rejected", "reason": "bad_token"})

    monkeypatch.setattr(purge_command, "open_daemon", _reject)
    env, _paths = _seed_environment(tmp_path)

    assert purge_command._default_stop_daemon(env) == "unavailable"


def test_purge_blocks_on_held_daemon_lock_when_daemon_stop_unavailable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env, paths = _seed_environment(tmp_path)
    daemon_dir = paths["data_home"] / "daemon"
    daemon_dir.mkdir(parents=True, exist_ok=True)
    daemon_lock = daemon_dir / "daemon.lock"

    held = filelock.FileLock(str(daemon_lock), timeout=0)
    with held.acquire(timeout=0):
        exit_locked, report = purge_command.run_purge(
            ["--yes", "--json"],
            environ=env,
            stop_daemon_fn=lambda _env: "unavailable",
            credential_deleter=_RecordingDeleter(),
        )
    assert exit_locked == EXIT_LOCKED
    assert report is None
    assert "daemon.lock" in capsys.readouterr().err


def test_purge_skips_a_custom_target_owned_by_another_tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, _paths = _seed_environment(tmp_path)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)
    deleter = _RecordingDeleter()

    code, report = purge_command.run_purge(
        ["--yes"],
        environ=environ,
        stop_daemon_fn=lambda _env: "stopped",
        credential_deleter=deleter,
        credential_owner_reader=_OwnerReader({"cortex-prod-pat": "git"}),
    )

    assert code == EXIT_OK
    assert report is not None
    assert deleter.calls == ["cortex-spike"]
    assert report.credentials == [
        {"target": "cortex-prod-pat", "status": "skipped_foreign_owner"},
        {"target": "cortex-spike", "status": "deleted"},
    ]


def test_purge_deletes_a_custom_target_written_by_cortex(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, _paths = _seed_environment(tmp_path)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)
    deleter = _RecordingDeleter()

    code, report = purge_command.run_purge(
        ["--yes"],
        environ=environ,
        stop_daemon_fn=lambda _env: "stopped",
        credential_deleter=deleter,
        credential_owner_reader=_OwnerReader({"cortex-prod-pat": CORTEX_CREDENTIAL_USER_NAME}),
    )

    assert code == EXIT_OK
    assert report is not None
    assert deleter.calls == ["cortex-prod-pat", "cortex-spike"]
    assert [entry["status"] for entry in report.credentials] == ["deleted", "deleted"]


def test_purge_never_consults_the_owner_of_the_default_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, _paths = _seed_environment(tmp_path)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)
    deleter = _RecordingDeleter()

    _code, report = purge_command.run_purge(
        ["--yes"],
        environ=environ,
        stop_daemon_fn=lambda _env: "stopped",
        credential_deleter=deleter,
        credential_owner_reader=_OwnerReader(
            {"cortex-prod-pat": "git", "cortex-spike": "someone-else"}
        ),
    )

    assert report is not None
    assert "cortex-spike" in deleter.calls
    assert report.credentials[-1] == {"target": "cortex-spike", "status": "deleted"}


def test_purge_dry_run_reports_foreign_owner_and_unverified_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ, _paths = _seed_environment(tmp_path)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)

    class _Unreadable:
        def read_user_name(self, target_name: str) -> str | None:
            raise CredentialReadError(target_name)

    deleter = _RecordingDeleter()
    _code, foreign = purge_command.run_purge(
        ["--dry-run"],
        environ=environ,
        credential_deleter=deleter,
        credential_owner_reader=_OwnerReader({"cortex-prod-pat": "git"}),
    )
    _code, unverified = purge_command.run_purge(
        ["--yes"],
        environ=environ,
        stop_daemon_fn=lambda _env: "stopped",
        credential_deleter=deleter,
        credential_owner_reader=_Unreadable(),
    )

    assert foreign is not None
    assert foreign.credentials[0]["status"] == "skipped_foreign_owner"
    assert foreign.credentials[1]["status"] == "would_delete"
    assert unverified is not None
    assert unverified.credentials[0]["status"] == "skipped_owner_unverified"
    assert deleter.calls == ["cortex-spike"]


@pytest.mark.parametrize("answer", ["no", "", None])
def test_interactive_refusal_shows_the_plan_first_and_touches_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str | None,
) -> None:
    environ, paths = _seed_environment(tmp_path)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    deleter = _RecordingDeleter()
    shown: list[str] = []
    touched: list[str] = []

    def ask(prompt: str) -> str:
        shown.append(capsys.readouterr().out)
        assert prompt == (
            "Type 'purge' to delete what is listed under 'Cortex purge will delete': "
        )
        if answer is None:
            raise EOFError
        return answer

    monkeypatch.setattr("builtins.input", ask)

    code, report = purge_command.run_purge(
        ["--unregister"],
        environ=environ,
        stop_daemon_fn=lambda _env: touched.append("stop") or "stopped",
        credential_deleter=deleter,
        unregister_fn=lambda _env, _quiet: touched.append("unregister") or [],
    )

    assert (code, report) == (EXIT_INVALID_INPUT, None)
    assert touched == []
    assert deleter.calls == []
    assert (paths["data_home"] / "chroma_db" / "chroma.sqlite3").is_file()
    lines = shown[0].splitlines()
    assert f"  {paths['data_home'] / 'chroma_db'}" in lines
    assert f"  {paths['cfg_dir']}   (settings)" in lines
    assert "  Stored Confluence token, if any: cortex-prod-pat" in lines
    assert f"  {paths['models_dir']}" in lines[lines.index("It will keep:") :]


def test_confirmed_interactive_purge_reports_in_words(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ, paths = _seed_environment(tmp_path)
    monkeypatch.setattr(purge_command, "_is_windows", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "purge")
    deleter = _RecordingDeleter()

    code, report = purge_command.run_purge(
        [],
        environ=environ,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=deleter,
    )
    assert code == EXIT_OK
    assert report is not None
    capsys.readouterr()
    purge_command._render_text_report(report)

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Cortex purge: done."
    assert f"  {paths['data_home'] / 'chroma_db'}" in lines[lines.index("Deleted:") :]
    assert "Stored Confluence token cortex-prod-pat: deleted" in lines
    assert not any("verified_clean" in line or "=" in line for line in lines)


@pytest.mark.parametrize(
    "content",
    [b"not valid toml = [", 'kb_path = "G:/donn\u00e9es"\n'.encode("cp1252")],
    ids=["toml-mistake", "not-utf-8"],
)
@pytest.mark.parametrize("mode", ["--yes", "--dry-run"])
@pytest.mark.parametrize("file_name", ["config.toml", "confluence.toml", "ingestion.toml"])
def test_purge_refuses_an_unreadable_settings_file_before_anything(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
    mode: str,
    file_name: str,
) -> None:
    environ, paths = _seed_environment(tmp_path)
    (paths["cfg_dir"] / file_name).write_bytes(content)
    stops: list[str] = []
    deleter = _RecordingDeleter()

    code, report = purge_command.run_purge(
        [mode, "--json"],
        environ=environ,
        stop_daemon_fn=lambda _env: stops.append("stop") or "stopped",
        credential_deleter=deleter,
    )

    assert code == EXIT_INVALID_INPUT
    assert report is None
    assert stops == []
    assert deleter.calls == []
    assert (paths["data_home"] / "logs" / "cortex.log").is_file()
    assert (paths["cfg_dir"] / file_name).read_bytes() == content
    output = capsys.readouterr()
    assert output.out == ""
    assert str(paths["cfg_dir"] / file_name) in output.err
    assert ("cortex config set --kb-path" in output.err) is (file_name == "config.toml")


def test_purge_reads_settings_that_start_with_a_byte_order_mark(tmp_path: Path) -> None:
    environ, paths = _seed_environment(tmp_path)
    documents = paths["data_home"] / "documents"
    documents.mkdir()
    (documents / "note.md").write_text("mine", encoding="utf-8")
    (paths["cfg_dir"] / "config.toml").write_text(
        f'schema_version = 1\nkb_path = "{documents.as_posix()}"\n', encoding="utf-8-sig"
    )

    code, _report = purge_command.run_purge(
        ["--yes"],
        environ=environ,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=_RecordingDeleter(),
    )

    assert code != EXIT_INVALID_INPUT
    assert (documents / "note.md").is_file()


def test_purge_holds_the_service_lock_while_it_deletes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ, paths = _seed_environment(tmp_path)
    _as_a_model_cache(paths["models_dir"])
    service = DaemonPaths.from_environ(environ)
    service.directory.mkdir()
    service.token.write_text("token", encoding="ascii")
    held: dict[str, bool] = {}
    delete = purge_command._safe_delete_path

    def observed(target: Path, *guards: object) -> tuple[str, str | None]:
        held[target.name] = daemon_lock_held(service)
        return delete(target, *guards)  # type: ignore[arg-type]

    monkeypatch.setattr(purge_command, "_safe_delete_path", observed)
    code, report = purge_command.run_purge(
        ["--yes", "--include-models"],
        environ=environ,
        stop_daemon_fn=lambda _env: "stopped",
        credential_deleter=_RecordingDeleter(),
    )

    assert code == EXIT_OK
    assert report is not None
    # Only what lies in the folder of the lock goes after the release.
    assert held == {
        "chroma.sqlite3": True,
        "cortex.log": True,
        "models--x": True,
        # The settings, file by file.
        "confluence.toml": True,
        "config.toml": True,
        "token": False,
        # A released lock file stays outside Windows, so purge deletes it itself.
        **({} if sys.platform == "win32" else {"daemon.lock": False}),
    }
    assert not paths["data_home"].exists()
    assert str(paths["data_home"]) in report.removed_paths
    assert not any(Path(item).parent == paths["data_home"] for item in report.removed_paths)
    assert "Close your AI tools" in capsys.readouterr().err


def test_purge_stops_when_a_new_service_takes_the_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ, paths = _seed_environment(tmp_path)
    service = DaemonPaths.from_environ(environ)
    service.directory.mkdir()
    monkeypatch.setattr(purge_command, "_SERVICE_LOCK_WAIT_SECONDS", 0.1)

    with filelock.FileLock(str(service.lock)):
        code, report = purge_command.run_purge(
            ["--yes"],
            environ=environ,
            stop_daemon_fn=lambda _env: "stopped",
            credential_deleter=_RecordingDeleter(),
        )

    assert code == EXIT_LOCKED
    assert report is None
    assert (paths["data_home"] / "chroma_db" / "chroma.sqlite3").is_file()
    error = capsys.readouterr().err
    assert "daemon.lock" in error
    assert "Close your AI tools, then try again." in error


def test_a_path_that_came_back_is_not_reported_as_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = str(tmp_path / "Cortex")
    settings = str(tmp_path / "settings")
    purge_command._render_text_report(
        purge_command.PurgeReport(
            dry_run=False,
            verified_clean=False,
            models_preserved=False,
            daemon_status="stopped",
            removed_paths=[home],
            skipped_paths=[],
            failed_paths=[],
            credentials=[],
            unregistered_clients=[],
            remaining=[home, settings],
            out_of_scope=[],
        )
    )

    text = capsys.readouterr().out
    came_back = text.split("Created again by an open AI tool")[1]
    assert came_back.splitlines()[1].strip() == home
    assert text.split("Kept:")[1].split()[0] == settings
    assert text.split("Kept:")[1].count(home) == 0


def test_stop_waits_for_the_service_process_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Connection:
        async def close(self) -> None:
            return None

    service = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])

    async def _accept(_kind: object, _env: object) -> tuple[object, object]:
        return _Connection(), {"pid": service.pid}

    monkeypatch.setattr(purge_command, "open_daemon", _accept)
    environ, _paths = _seed_environment(tmp_path)
    try:
        assert purge_command._default_stop_daemon(environ) == "stopped"
        assert service.poll() is not None
    finally:
        service.wait(30)


def _purge(environ: dict[str, str], *arguments: str) -> tuple[int, purge_command.PurgeReport]:
    code, report = purge_command.run_purge(
        list(arguments),
        environ=environ,
        stop_daemon_fn=lambda _env: "not_running",
        credential_deleter=_RecordingDeleter(),
    )
    assert report is not None
    return code, report


def _note(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    note = folder / "note.md"
    note.write_text("mine", encoding="utf-8")
    return note


def _point_to(paths: dict[str, Path], folder: Path, extra: str = "") -> None:
    (paths["cfg_dir"] / "config.toml").write_text(
        f'schema_version = 1\nkb_path = "{folder.as_posix()}"\n{extra}', encoding="utf-8"
    )


def test_a_second_purge_keeps_the_documents_and_the_settings(tmp_path: Path) -> None:
    environ, paths = _seed_environment(tmp_path)
    note = _note(paths["data_home"] / "my-notes")
    _point_to(paths, note.parent)

    for _run in range(2):
        code, report = _purge(environ, "--yes")

        assert code == EXIT_ERROR
        assert note.is_file()
        assert (paths["cfg_dir"] / "config.toml").is_file()
        assert str(paths["cfg_dir"]) in report.skipped_paths


def test_the_preview_of_a_refused_data_home_equals_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, paths = _seed_environment(tmp_path)
    note = _note(paths["data_home"] / "my-notes")
    _point_to(paths, note.parent)

    _code, preview = _purge(environ, "--dry-run")
    _code, done = _purge(environ, "--yes")

    assert preview.skipped_paths == done.skipped_paths
    assert preview.removed_paths == done.removed_paths == []
    assert preview.kept_for_documents == done.kept_for_documents
    assert set(done.kept_for_documents) == set(done.skipped_paths)
    assert done.remaining == done.skipped_paths
    assert str(paths["data_home"]) in done.skipped_paths
    capsys.readouterr()
    purge_command._render_text_report(done)
    kept = [line for line in capsys.readouterr().out.splitlines() if "my-notes" in line]
    assert len(kept) == len(done.skipped_paths)
    assert all("(your documents folder is " in line for line in kept)


@pytest.mark.parametrize("models", [(), ("--include-models",)], ids=["keep", "include"])
@pytest.mark.parametrize("settings", ["absent", "another_folder"])
def test_purge_keeps_what_cortex_did_not_create(
    tmp_path: Path, settings: str, models: tuple[str, ...]
) -> None:
    environ, paths = _seed_environment(tmp_path)
    if models:
        _as_a_model_cache(paths["models_dir"])
    note = _note(paths["data_home"] / "my-notes")
    if settings == "absent":
        (paths["cfg_dir"] / "config.toml").unlink()

    _code, preview = _purge(environ, "--dry-run", *models)
    code, report = _purge(environ, "--yes", *models)

    assert code == EXIT_ERROR
    assert note.is_file()
    for listed in (preview, report):
        assert str(note.parent) in listed.skipped_paths
        assert str(note.parent) not in listed.removed_paths
        assert str(paths["data_home"]) not in listed.removed_paths
    assert str(paths["data_home"] / "chroma_db") in preview.removed_paths
    assert str(paths["data_home"] / "chroma_db") in report.removed_paths
    left = {child.name for child in paths["data_home"].iterdir()}
    assert left == ({"my-notes"} if models else {"my-notes", "models"})
    assert str(paths["data_home"]) not in report.remaining
    assert report.kept_for_documents == {}


@pytest.mark.parametrize("where", ["vectors", "indexes/vectors"])
def test_purge_deletes_the_files_the_settings_place_in_the_data_home(
    tmp_path: Path, where: str
) -> None:
    environ, paths = _seed_environment(tmp_path)
    data_home = paths["data_home"]
    chroma = data_home / where
    chroma.mkdir(parents=True)
    (chroma / "chroma.sqlite3").write_bytes(b"sqlite")
    (chroma.parent / "lexical.db").write_bytes(b"words")
    lock = data_home / "my.lock"
    lock.write_bytes(b"")
    snapshots = data_home / "snapshots"
    snapshots.mkdir()
    environ["CORTEX_INGESTION_DATA_ROOT"] = str(snapshots)
    _point_to(
        paths,
        paths["kb_path"],
        f'chroma_path = "{chroma.as_posix()}"\nwrite_lock_path = "{lock.as_posix()}"\n',
    )

    _purge(environ, "--yes")

    assert not chroma.exists()
    assert not (chroma.parent / "lexical.db").exists()
    assert not lock.exists()
    assert not snapshots.exists()


@pytest.mark.parametrize("variable", ["CORTEX_KB_PATH", "CORTEX_WRITE_LOCK_PATH"])
def test_purge_reads_a_variable_typed_with_quotes(tmp_path: Path, variable: str) -> None:
    environ, paths = _seed_environment(tmp_path)
    if variable == "CORTEX_KB_PATH":
        note = _note(paths["data_home"] / "logs" / "notes")
        environ[variable] = f'"{note.parent}"'

        _purge(environ, "--yes")

        assert note.is_file()
    else:
        lock_path = tmp_path / "elsewhere" / "my.lock"
        lock_path.parent.mkdir()
        environ[variable] = f'"{lock_path}"'
        with filelock.FileLock(str(lock_path)):
            code, report = purge_command.run_purge(
                ["--yes"],
                environ=environ,
                stop_daemon_fn=lambda _env: "not_running",
                credential_deleter=_RecordingDeleter(),
            )

        assert (code, report) == (EXIT_LOCKED, None)
