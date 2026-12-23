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
"""End-to-end machine contract tests for the user configuration command."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

import config_command
from confluence_writer.constants import (
    EXIT_CONFLICT,
    EXIT_INVALID_INPUT,
    EXIT_LOCKED,
    EXIT_OK,
)
from user_config import load_user_config, render_user_config
from user_config_mutation import user_config_backup_path

SUBPROCESS_TIMEOUT_SECONDS = 120

_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_LOCK_WORKER = Path(__file__).parent / "fixtures" / "confluence_config_mutation_worker.py"
_INVALID_CONFIGURATIONS = (
    pytest.param(
        "schema_version = 1\nthis is not valid TOML [\n",
        id="invalid-toml",
    ),
    pytest.param(
        "schema_version = 1\nnope_unknown_key = 42\n",
        id="unknown-key",
    ),
    pytest.param("schema_version = 99\n", id="future-version"),
    pytest.param(
        "schema_version = 1\nkb_path = 42\n",
        id="invalid-type",
    ),
)


def _environment(tmp_path: Path) -> dict[str, str]:
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("CORTEX_")
    }
    environment["APPDATA"] = str(tmp_path / "appdata")
    environment["LOCALAPPDATA"] = str(tmp_path / "localappdata")
    return environment


def _config_path(environment: dict[str, str]) -> Path:
    return Path(environment["APPDATA"]) / "Cortex" / "config.toml"


def _rendered_config(
    path: Path,
    environment: dict[str, str],
    kb_path: str,
) -> bytes:
    defaults = load_user_config(path=path, environ=environment)
    return render_user_config(replace(defaults, kb_path=kb_path)).encode("utf-8")


def _run_cli(
    environment: dict[str, str],
    *arguments: str,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "cli.py", *arguments],
        cwd=_REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )


def _payload(completed: subprocess.CompletedProcess[str]) -> dict[str, object]:
    assert completed.stderr == ""
    return json.loads(completed.stdout)


def test_get_valid_config_returns_raw_hash_and_all_values(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    content = _rendered_config(path, environment, "G:/Knowledge")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)

    completed = _run_cli(environment, "config", "get", "--json")
    payload = _payload(completed)

    assert completed.returncode == EXIT_OK
    assert payload["operation"] == "config_get"
    assert payload["status"] == "succeeded"
    assert payload["present"] is True
    assert payload["content_hash"] == hashlib.sha256(content).hexdigest()
    assert payload["valid"] is True
    assert payload["error"] is None
    assert isinstance(payload["values"], dict)
    assert len(payload["values"]) == 11


def test_get_absent_config_is_valid_and_present_false(tmp_path: Path) -> None:
    environment = _environment(tmp_path)

    completed = _run_cli(environment, "config", "get", "--json")
    payload = _payload(completed)

    assert completed.returncode == EXIT_OK
    assert payload["present"] is False
    assert payload["content_hash"] is None
    assert payload["valid"] is True
    assert isinstance(payload["values"], dict)


@pytest.mark.parametrize("config_body", _INVALID_CONFIGURATIONS)
def test_get_invalid_config_describes_invalidity_without_failure(
    tmp_path: Path,
    config_body: str,
) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    path.parent.mkdir(parents=True)
    path.write_text(config_body, encoding="utf-8")

    completed = _run_cli(environment, "config", "get", "--json")
    payload = _payload(completed)

    assert completed.returncode == EXIT_OK
    assert "Traceback" not in completed.stderr
    assert payload["status"] == "succeeded"
    assert payload["present"] is True
    assert payload["valid"] is False
    assert payload["error"] == {
        "code": "invalid_configuration",
        "phase": "validate",
        "path": None,
    }
    assert payload["values"] is None


def test_set_expect_absent_creates_canonical_config(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)

    completed = _run_cli(
        environment,
        "config",
        "set",
        "--json",
        "--expect-absent",
        "--kb-path",
        str(tmp_path / "Created"),
    )
    payload = _payload(completed)

    assert completed.returncode == EXIT_OK
    assert payload["status"] == "succeeded"
    assert payload["changed"] is True
    assert payload["previous_content_hash"] is None
    assert payload["content_hash"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert payload["backup_written"] is False
    assert payload["rebuilt_from_defaults"] is False
    assert payload["restart_required"] is True
    assert payload["reindex_required"] is True
    assert load_user_config(path=path, environ=environment).kb_path == str(tmp_path / "Created")


def test_set_valid_config_updates_path_and_preserves_exact_backup(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    previous = _rendered_config(path, environment, "G:/Before").replace(b"\n", b"\r\n")
    path.parent.mkdir(parents=True)
    path.write_bytes(previous)

    completed = _run_cli(
        environment,
        "config",
        "set",
        "--json",
        "--expected-hash",
        hashlib.sha256(previous).hexdigest(),
        "--kb-path",
        str(tmp_path / "After"),
    )
    payload = _payload(completed)

    assert completed.returncode == EXIT_OK
    assert payload["status"] == "succeeded"
    assert payload["changed"] is True
    assert payload["backup_written"] is True
    assert payload["rebuilt_from_defaults"] is False
    assert payload["restart_required"] is True
    assert payload["reindex_required"] is True
    assert user_config_backup_path(path).read_bytes() == previous
    assert load_user_config(path=path, environ=environment).kb_path == str(tmp_path / "After")


def test_set_stale_hash_reports_conflict_and_preserves_external_bytes(
    tmp_path: Path,
) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    initial = _rendered_config(path, environment, "G:/Initial")
    external = _rendered_config(path, environment, "G:/External")
    path.parent.mkdir(parents=True)
    path.write_bytes(external)

    completed = _run_cli(
        environment,
        "config",
        "set",
        "--json",
        "--expected-hash",
        hashlib.sha256(initial).hexdigest(),
        "--kb-path",
        str(tmp_path / "Caller"),
    )
    payload = _payload(completed)

    assert completed.returncode == EXIT_CONFLICT
    assert payload["status"] == "conflict"
    assert payload["changed"] is False
    assert payload["error"] == {
        "code": "hash_mismatch",
        "phase": "compare",
        "path": None,
    }
    assert path.read_bytes() == external


@pytest.mark.parametrize("config_body", _INVALID_CONFIGURATIONS)
def test_set_invalid_config_rebuilds_and_preserves_invalid_backup(
    tmp_path: Path,
    config_body: str,
) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    invalid = config_body.encode("utf-8")
    path.parent.mkdir(parents=True)
    path.write_bytes(invalid)

    completed = _run_cli(
        environment,
        "config",
        "set",
        "--json",
        "--expected-hash",
        hashlib.sha256(invalid).hexdigest(),
        "--kb-path",
        str(tmp_path / "Repaired"),
    )
    payload = _payload(completed)

    assert completed.returncode == EXIT_OK
    assert payload["status"] == "succeeded"
    assert payload["rebuilt_from_defaults"] is True
    assert payload["reindex_required"] is True
    assert user_config_backup_path(path).read_bytes() == invalid
    assert load_user_config(path=path, environ=environment).kb_path == str(tmp_path / "Repaired")


def test_set_identical_value_is_unchanged_without_backup(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    content = _rendered_config(path, environment, str(tmp_path / "Stable"))
    path.parent.mkdir(parents=True)
    path.write_bytes(content)

    completed = _run_cli(
        environment,
        "config",
        "set",
        "--json",
        "--expected-hash",
        hashlib.sha256(content).hexdigest(),
        "--kb-path",
        str(tmp_path / "Stable"),
    )
    payload = _payload(completed)

    assert completed.returncode == EXIT_OK
    assert payload["status"] == "unchanged"
    assert payload["changed"] is False
    assert payload["backup_written"] is False
    assert payload["restart_required"] is False
    assert payload["reindex_required"] is False
    assert not user_config_backup_path(path).exists()


@pytest.mark.parametrize(
    "arguments",
    (
        ("--expected-hash", "NOTAHASH", "--kb-path", "G:/Knowledge"),
        ("--kb-path", "G:/Knowledge"),
        ("--expect-absent", "--expected-hash", "0" * 64, "--kb-path", "G:/Knowledge"),
        ("--expect-absent", "--kb-path", ""),
    ),
)
def test_set_invalid_arguments_return_structured_invalid_input(
    tmp_path: Path,
    arguments: tuple[str, ...],
) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)

    completed = _run_cli(environment, "config", "set", "--json", *arguments)
    payload = _payload(completed)

    assert completed.returncode == EXIT_INVALID_INPUT
    assert payload["status"] == "failed"
    assert payload["changed"] is False
    assert payload["error"] == {
        "code": "invalid_argument",
        "phase": "validate",
        "path": None,
    }
    assert not path.exists()


@pytest.mark.parametrize("module", ("config_contract", "config_command"))
def test_config_modules_import_with_invalid_user_config(
    tmp_path: Path,
    module: str,
) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    path.parent.mkdir(parents=True)
    path.write_text("schema_version = 99\n", encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        cwd=_REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode == EXIT_OK, completed.stderr


def _wait_for_ready(path: Path, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 15.0
    while not path.exists() and time.monotonic() < deadline:
        if process.poll() is not None:
            break
        time.sleep(0.02)
    assert path.exists()


def test_set_while_real_process_holds_lock_is_locked_without_mutation(
    tmp_path: Path,
) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    ready = tmp_path / "holder.ready"
    release = tmp_path / "holder.release"
    holder = subprocess.Popen(
        [sys.executable, str(_LOCK_WORKER), "hold", str(path), str(ready), str(release)],
        cwd=_REPOSITORY_ROOT,
        env=environment,
        text=True,
    )
    try:
        _wait_for_ready(ready, holder)
        completed = _run_cli(
            environment,
            "config",
            "set",
            "--json",
            "--expect-absent",
            "--kb-path",
            str(tmp_path / "Locked"),
        )
        payload = _payload(completed)

        assert completed.returncode == EXIT_LOCKED
        assert payload["status"] == "locked"
        assert payload["changed"] is False
        assert payload["error"] == {
            "code": "locked",
            "phase": "lock",
            "path": None,
        }
        assert not path.exists()
    finally:
        release.write_text("release\n", encoding="utf-8")
        holder.wait(timeout=15)


def _seed(tmp_path: Path, **changes: object) -> tuple[dict[str, str], Path, bytes]:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    base = load_user_config(path=path, environ=environment)
    config = replace(
        base,
        kb_path=str(tmp_path / "kb"),
        included_sections=frozenset({"knowledge", "operations"}),
        **changes,
    )
    content = render_user_config(config).encode("utf-8")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    return environment, path, content


def test_get_json_bytes_are_the_recorded_contract(tmp_path: Path) -> None:
    environment, path, content = _seed(
        tmp_path,
        excluded_dirs=frozenset({"_trash"}),
        exclude_files=frozenset({"00_INDEX.md"}),
    )
    data_home = Path(environment["LOCALAPPDATA"]) / "Cortex"
    expected = {
        "contract_version": 1,
        "operation": "config_get",
        "status": "succeeded",
        "present": True,
        "content_hash": hashlib.sha256(content).hexdigest(),
        "valid": True,
        "error": None,
        "values": {
            "schema_version": 1,
            "kb_path": str(tmp_path / "kb"),
            "chroma_path": str(data_home / "chroma_db"),
            "index_whole_folder": False,
            "included_sections": ["knowledge", "operations"],
            "excluded_dirs": ["_trash"],
            "exclude_files": ["00_INDEX.md"],
            "max_markdown_file_size_bytes": 1000000,
            "max_pdf_size_bytes": 50000000,
            "write_lock_path": str(data_home / "chroma_db.write.lock"),
            "write_lock_timeout_seconds": 30.0,
        },
        "restart_required": False,
        "reindex_required": False,
    }

    completed = _run_cli(environment, "config", "get", "--json")

    assert completed.returncode == EXIT_OK
    assert completed.stdout == json.dumps(expected, indent=2) + "\n"


@pytest.mark.parametrize(
    "arguments",
    [
        ("set-root", "knowledge", "C:/elsewhere"),
        ("clear-root", "knowledge"),
        ("set-server-mode", "shared"),
    ],
)
def test_json_mutation_without_hash_is_still_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: tuple[str, ...],
) -> None:
    environment, path, content = _seed(tmp_path)

    with pytest.raises(SystemExit) as refusal:
        config_command.main([*arguments, "--json"], environ=environment)

    assert refusal.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "the following arguments are required: --expected-hash" in captured.err
    assert path.read_bytes() == content


@pytest.mark.parametrize("arguments", [(), ("get",)])
def test_get_without_json_reads_as_sentences(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: tuple[str, ...]
) -> None:
    environment, path, _content = _seed(tmp_path)

    assert config_command.main(list(arguments), environ=environment) == EXIT_OK

    out = capsys.readouterr().out
    assert f"Settings file: {path}" in out
    assert f"Documents folder: {tmp_path / 'kb'} (from the settings file)" in out
    assert "Searched folders: knowledge, operations" in out
    assert "Server mode: per-client" in out
    overridden = {**environment, "CORTEX_KB_PATH": "D:/elsewhere"}
    assert config_command.main(list(arguments), environ=overridden) == EXIT_OK
    assert "D:/elsewhere (from the CORTEX_KB_PATH variable)" in capsys.readouterr().out


def test_invalid_file_without_json_gives_reason_and_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environment, path, _content = _seed(tmp_path)
    path.write_text("schema_version = 99\n", encoding="utf-8")

    assert config_command.main(["get"], environ=environment) == EXIT_INVALID_INPUT

    err = capsys.readouterr().err
    assert "schema_version=99" in err
    assert str(path) in err


def test_human_mutations_need_no_hash_and_say_what_is_next(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environment, path, _content = _seed(tmp_path)
    moved = tmp_path / "moved"

    steps = [
        (["set-root", "knowledge", str(moved)], "Next: cortex sync"),
        (["clear-root", "knowledge"], "Next: cortex sync"),
        (["set", "--kb-path", str(moved)], "Next: cortex sync"),
        (["set-server-mode", "shared"], "Restart your AI tools."),
    ]
    for arguments, expected in steps:
        assert config_command.main(arguments, environ=environment) == EXIT_OK
        assert expected in capsys.readouterr().out
    written = load_user_config(path=path, environ=environment)
    assert (written.kb_path, written.server_mode) == (str(moved), "shared")


def test_human_mutation_of_an_absent_file_says_to_run_setup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environment = _environment(tmp_path)

    code = config_command.main(["clear-root", "knowledge"], environ=environment)

    assert code == EXIT_INVALID_INPUT
    assert "cortex setup" in capsys.readouterr().err
    assert not _config_path(environment).exists()


# A full path on every platform: "C:/other" is none on Linux and is refused before
# the file is read.
_FULL_PATH = str(Path(Path.cwd().anchor) / "elsewhere")


@pytest.mark.parametrize(
    "arguments",
    [
        ["set", "--kb-path", _FULL_PATH],
        ["set-root", "knowledge", _FULL_PATH],
        ["set-server-mode", "shared"],
    ],
)
def test_human_mutation_of_a_file_changing_meanwhile_writes_nothing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
) -> None:
    environment, path, content = _seed(tmp_path)
    real_read = config_command.read_user_config_snapshot
    meanwhile = content + b"# edited by hand\n"

    def read_then_edit(*args: object, **kwargs: object) -> object:
        snapshot = real_read(*args, **kwargs)
        path.write_bytes(meanwhile)
        return snapshot

    monkeypatch.setattr(config_command, "read_user_config_snapshot", read_then_edit)

    assert config_command.main(arguments, environ=environment) == EXIT_CONFLICT
    assert "Nothing was written" in capsys.readouterr().err
    assert path.read_bytes() == meanwhile


def test_a_rebuild_names_the_copy_that_keeps_the_damaged_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environment = _environment(tmp_path)
    path = _config_path(environment)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not = valid = toml\n")

    assert (
        config_command.main(["set", "--kb-path", str(tmp_path)], environ=environment)
        == EXIT_OK
    )

    (kept,) = path.parent.glob("*.invalid.bak")
    assert f"the old one is kept in {kept}" in capsys.readouterr().out


@pytest.mark.parametrize("repeated", [False, True], ids=["changed", "unchanged"])
def test_set_says_when_the_new_folder_is_not_the_one_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], repeated: bool
) -> None:
    environment = _environment(tmp_path)
    old = tmp_path / "old"
    old.mkdir()
    environment["CORTEX_KB_PATH"] = str(old)
    arguments = ["set", "--kb-path", str(tmp_path / "typo")]
    if repeated:
        assert config_command.main(arguments, environ=environment) == EXIT_OK
        capsys.readouterr()

    assert config_command.main(arguments, environ=environment) == EXIT_OK

    out = capsys.readouterr().out
    assert f"CORTEX_KB_PATH is set to {old} and wins over this setting" in out
    assert f"This folder does not exist yet: {tmp_path / 'typo'}" in out


def test_set_gives_no_warning_for_the_same_folder_written_otherwise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environment = _environment(tmp_path)
    folder = tmp_path / "notes"
    folder.mkdir()
    environment["CORTEX_KB_PATH"] = str(folder) + os.sep

    assert (
        config_command.main(["set", "--kb-path", str(folder)], environ=environment)
        == EXIT_OK
    )

    out = capsys.readouterr().out
    assert "wins over" not in out
    assert "does not exist" not in out


def test_roots_answers_for_a_folder_on_a_share_that_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    environment, path, _content = _seed(tmp_path)
    gone = tmp_path / "share"
    assert (
        config_command.main(["set-root", "knowledge", str(gone)], environ=environment)
        == EXIT_OK
    )
    capsys.readouterr()
    real = Path.is_dir

    def dropped(folder: Path, *arguments: object, **options: object) -> bool:
        if folder == gone:
            raise OSError(0, "network name no longer available", str(folder), 64)
        return real(folder)

    monkeypatch.setattr(Path, "is_dir", dropped)

    assert config_command.main(["roots"], environ=environment) == EXIT_OK
    assert "folder missing" in capsys.readouterr().out
    assert config_command.main(["roots", "--json"], environ=environment) == EXIT_OK
    entries = json.loads(capsys.readouterr().out)["sections"]
    assert [item["exists"] for item in entries if item["section"] == "knowledge"] == [False]


def test_roots_gives_the_sentence_of_a_wrong_variable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environment, _path, _content = _seed(tmp_path)
    environment["CORTEX_MAX_MARKDOWN_FILE_SIZE_BYTES"] = "2MB"

    assert config_command.main(["roots"], environ=environment) == EXIT_INVALID_INPUT

    assert (
        "CORTEX_MAX_MARKDOWN_FILE_SIZE_BYTES must be an integer"
        in capsys.readouterr().err
    )
