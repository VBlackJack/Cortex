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
"""Layered read-only doctor diagnostics and failure taxonomy tests."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import doctor
import server
from doctor import (
    DiagnosticCheck,
    DoctorContext,
    RuntimeContracts,
    render_json,
    run_doctor,
)
from index_contract import LEXICAL_INDEX_CONTRACT_VERSION

FINGERPRINT = {
    "embedding_model": "test-model",
    "fastembed_version": "0.8.0",
    "pooling": "mean",
}


def _write_config(
    path: Path,
    *,
    kb_path: Path,
    chroma_path: Path,
    lock_path: Path,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "schema_version = 1",
                f'kb_path = "{kb_path.as_posix()}"',
                f'chroma_path = "{chroma_path.as_posix()}"',
                'included_sections = ["knowledge"]',
                "excluded_dirs = []",
                "exclude_files = []",
                f'write_lock_path = "{lock_path.as_posix()}"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def _create_index(
    path: Path,
    *,
    fingerprint: dict[str, str] | None = None,
    source_path: str = "knowledge/note.md",
    content_hash: str | None = None,
) -> None:
    path.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path / "chroma.sqlite3")
    connection.executescript(
        """
        CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE collection_metadata (
            collection_id TEXT, key TEXT, str_value TEXT,
            int_value INTEGER, float_value REAL, bool_value INTEGER
        );
        CREATE TABLE segments (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, collection TEXT NOT NULL
        );
        CREATE TABLE embeddings (
            id INTEGER PRIMARY KEY, segment_id TEXT NOT NULL,
            embedding_id TEXT NOT NULL
        );
        CREATE TABLE embedding_metadata (
            id INTEGER, key TEXT, string_value TEXT,
            int_value INTEGER, float_value REAL, bool_value INTEGER
        );
        """
    )
    connection.execute("INSERT INTO collections VALUES ('collection', 'cortex')")
    for key, value in (fingerprint or FINGERPRINT).items():
        connection.execute(
            "INSERT INTO collection_metadata VALUES (?, ?, ?, NULL, NULL, NULL)",
            ("collection", key, value),
        )
    connection.execute("INSERT INTO segments VALUES ('metadata', 'METADATA', 'collection')")
    connection.execute("INSERT INTO embeddings VALUES (1, 'metadata', 'chunk-1')")
    metadata = {
        "path": source_path,
        "section": source_path.split("/", 1)[0],
        "content_hash": content_hash or ("a" * 64),
        "contract_id": "freshness-contract-v1",
        "content_hash_contract_version": "v1",
    }
    for key, value in metadata.items():
        connection.execute(
            "INSERT INTO embedding_metadata VALUES (1, ?, ?, NULL, NULL, NULL)",
            (key, value),
        )
    connection.commit()
    connection.close()


def _create_lexical(
    path: Path, *, count: int = 1, version: str = LEXICAL_INDEX_CONTRACT_VERSION
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE VIRTUAL TABLE chunks USING fts5("
        "id UNINDEXED, path UNINDEXED, section UNINDEXED, text)"
    )
    connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    connection.executemany(
        "INSERT INTO meta VALUES (?, ?)",
        [
            ("schema_version", "1"),
            ("contract_version", version),
            ("source_collection", "cortex"),
        ],
    )
    connection.executemany(
        "INSERT INTO chunks VALUES (?, ?, ?, ?)",
        [
            (f"chunk-{index}", "knowledge/note.md", "knowledge", "body")
            for index in range(count)
        ],
    )
    connection.commit()
    connection.close()


def _ok_handshake(
    _python: str,
    _server: Path,
    _environ: Any,
    timeout: float,
) -> DiagnosticCheck:
    return DiagnosticCheck(
        "mcp.handshake",
        "OK",
        "fixture initialize succeeded",
        {"timeout_seconds": timeout},
    )


def _context(
    tmp_path: Path,
    *,
    python_version: tuple[int, int, int] = (3, 13, 0),
    which_map: dict[str, str] | None = None,
    runner=None,
    lock_probe=None,
    handshake_probe=_ok_handshake,
) -> DoctorContext:
    script_dir = tmp_path / "install"
    appdata = tmp_path / "roaming"
    local = tmp_path / "local"
    home = tmp_path / "home"
    script_dir.mkdir(parents=True, exist_ok=True)
    (script_dir / "server.py").write_text("# fixture server\n", encoding="utf-8")
    config_path = appdata / "Cortex" / "config.toml"
    values = {
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(local),
        "HOME": str(home),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    mapping = which_map or {}
    return DoctorContext(
        script_dir=script_dir,
        config_path=config_path,
        environ=values,
        home=home,
        python_exe=sys.executable,
        python_version=python_version,
        package_finder=lambda _name: object(),
        which=lambda name: mapping.get(name),
        runner=runner or subprocess.run,
        handshake_probe=handshake_probe,
        contracts_provider=lambda: RuntimeContracts("cortex", FINGERPRINT),
        lock_probe=lock_probe,
        now=lambda: datetime(2026, 7, 12, 12, 0, tzinfo=UTC),
    )


def _baseline(tmp_path: Path, **context_kwargs: Any) -> DoctorContext:
    context = _context(tmp_path, **context_kwargs)
    kb = tmp_path / "kb"
    section = kb / "knowledge"
    section.mkdir(parents=True)
    source = section / "note.md"
    source.write_bytes(b"# Note\nBody used by freshness.\n")
    content_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    chroma = tmp_path / "local" / "Cortex" / "chroma_db"
    lock = tmp_path / "local" / "Cortex" / "chroma_db.write.lock"
    _write_config(
        context.config_path,
        kb_path=kb,
        chroma_path=chroma,
        lock_path=lock,
    )
    _create_index(chroma, content_hash=content_hash)
    return context


def _checks(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        check["id"]: check
        for section in report["sections"]
        for check in section["checks"]
    }


def test_python_too_old_is_fail(tmp_path: Path) -> None:
    report = run_doctor(_baseline(tmp_path, python_version=(3, 9, 19)))

    assert _checks(report)["python.version"]["status"] == "FAIL"
    assert report["summary"]["exit_code"] == 1


def test_doctor_lexical_absent_is_warn(tmp_path: Path) -> None:
    report = run_doctor(_baseline(tmp_path))

    check = _checks(report)["lexical.index"]
    assert check["status"] == "WARN"
    assert check["details"]["purge_scope"] is True


def test_doctor_runtime_contract_defaults_to_current_lexical_version() -> None:
    assert RuntimeContracts("cortex", FINGERPRINT).lexical_contract_version == (
        LEXICAL_INDEX_CONTRACT_VERSION
    )


def test_doctor_handshake_title_uses_configured_timeout(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    context.handshake_timeout_seconds = 7.5

    report = run_doctor(context)
    titles = {section["id"]: section["title"] for section in report["sections"]}

    assert "(7.5s timeout;" in titles["mcp"]
    assert "normal warmup may take ~5s)" in titles["mcp"]


def test_doctor_typical_warmup_stays_well_inside_the_default_timeout() -> None:
    assert doctor.TYPICAL_HANDSHAKE_WARMUP_SECONDS == 5.0
    assert doctor.TYPICAL_HANDSHAKE_WARMUP_SECONDS < doctor.DEFAULT_HANDSHAKE_TIMEOUT_SECONDS / 2


def test_doctor_reranker_probe_failure_is_reported_in_english(tmp_path: Path) -> None:
    def failing_probe() -> Any:
        raise RuntimeError("cache unreadable")

    context = _baseline(tmp_path)
    context.reranker_probe = failing_probe

    check = _checks(run_doctor(context))["reranker.runtime"]

    assert check["message"] == "Reranker health is not inspectable: cache unreadable"


def test_doctor_lexical_matching_is_ok(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    _create_lexical(tmp_path / "local" / "Cortex" / "lexical.db")

    check = _checks(run_doctor(context))["lexical.index"]

    assert check["status"] == "OK"
    assert check["details"]["count"] == 1
    assert check["details"]["read_only"] is True


def test_doctor_lexical_desynchronized_is_warn(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    _create_lexical(tmp_path / "local" / "Cortex" / "lexical.db", count=2)

    check = _checks(run_doctor(context))["lexical.index"]

    assert check["status"] == "WARN"
    assert check["details"]["synchronized"] is False


def test_doctor_reranker_probe_is_reported(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    context.reranker_probe = lambda: DiagnosticCheck(
        "reranker.runtime",
        "OK",
        "cached reranker probe passed",
        {"latency_ms": 125.0, "read_only": True},
    )

    check = _checks(run_doctor(context))["reranker.runtime"]

    assert check["status"] == "OK"
    assert check["details"] == {"latency_ms": 125.0, "read_only": True}


def test_doctor_unprobeable_reranker_is_unknown(tmp_path: Path) -> None:
    context = _baseline(tmp_path)

    def fail_probe() -> DiagnosticCheck:
        raise OSError("cache locked")

    context.reranker_probe = fail_probe

    check = _checks(run_doctor(context))["reranker.runtime"]

    assert check["status"] == "UNKNOWN"
    assert "cache locked" in check["message"]


def test_invalid_config_is_typed_fail(tmp_path: Path) -> None:
    context = _context(tmp_path)
    context.config_path.parent.mkdir(parents=True)
    context.config_path.write_text("schema_version = 1\ntypo = true\n", encoding="utf-8")

    report = run_doctor(context)

    check = _checks(report)["config.valid"]
    assert check["status"] == "FAIL"
    assert "Unknown configuration key" in check["message"]


def test_inaccessible_kb_path_is_distinct_fail(tmp_path: Path) -> None:
    context = _context(tmp_path)
    chroma = tmp_path / "local" / "Cortex" / "chroma_db"
    _write_config(
        context.config_path,
        kb_path=tmp_path / "missing-kb",
        chroma_path=chroma,
        lock_path=tmp_path / "local" / "Cortex" / "lock",
    )
    _create_index(chroma)

    report = run_doctor(context)

    checks = _checks(report)
    assert checks["kb.configured"]["status"] == "OK"
    assert checks["kb.accessible"]["status"] == "FAIL"


def test_migration_required_is_fail(tmp_path: Path) -> None:
    context = _context(tmp_path)
    kb = tmp_path / "kb"
    kb.mkdir()
    target = tmp_path / "local" / "Cortex" / "chroma_db"
    _write_config(
        context.config_path,
        kb_path=kb,
        chroma_path=target,
        lock_path=tmp_path / "lock",
    )
    (context.script_dir / "chroma_db").mkdir()

    report = run_doctor(context)

    check = _checks(report)["data_home.migration"]
    assert check["status"] == "FAIL"
    assert check["details"]["state"] == "required"


def test_migration_conflict_is_fail(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    (context.script_dir / "chroma_db").mkdir()

    report = run_doctor(context)

    check = _checks(report)["data_home.migration"]
    assert check["status"] == "FAIL"
    assert check["details"]["state"] == "conflict"


def test_fingerprint_mismatch_has_existing_detail(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    sqlite_path = tmp_path / "local" / "Cortex" / "chroma_db" / "chroma.sqlite3"
    connection = sqlite3.connect(sqlite_path)
    connection.execute(
        "UPDATE collection_metadata SET str_value = 'cls' WHERE key = 'pooling'"
    )
    connection.commit()
    connection.close()

    report = run_doctor(context)

    check = _checks(report)["index.fingerprint"]
    assert check["status"] == "FAIL"
    assert check["details"]["differences"]["pooling"] == {
        "stored": "cls",
        "runtime": "mean",
    }


def test_attested_fastembed_upgrade_fingerprint_is_ok(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    context.contracts_provider = lambda: RuntimeContracts(
        collection_name="cortex",
        fingerprint={
            "embedding_model": "test-model",
            "fastembed_version": "0.9.1",
            "pooling": "mean",
        },
        lexical_contract_version=LEXICAL_INDEX_CONTRACT_VERSION,
    )

    report = run_doctor(context)

    check = _checks(report)["index.fingerprint"]
    assert check["status"] == "OK"
    assert check["details"]["attested_upgrade"] is True


@pytest.mark.parametrize(
    ("state", "reason", "product_version", "expected_status"),
    [
        ("running", None, doctor.__version__, "OK"),
        ("running", None, "2025.0101.00", "WARN"),
        ("stopped", None, None, "INFO"),
        ("unavailable", "endpoint_foreign", None, "FAIL"),
        ("unavailable", "draining", None, "WARN"),
    ],
)
def test_shared_mode_doctor_reports_daemon_state(
    tmp_path: Path,
    state: str,
    reason: str | None,
    product_version: str | None,
    expected_status: str,
) -> None:
    from daemon_command import DaemonStatusReport

    context = _baseline(tmp_path)
    context.config_path.write_text(
        context.config_path.read_text(encoding="utf-8") + '\n[server]\nmode = "shared"\n',
        encoding="utf-8",
    )
    context.daemon_status_probe = lambda _environ: DaemonStatusReport(
        state=state,  # type: ignore[arg-type]
        reason=reason,
        endpoint="\\\\.\\pipe\\cortex-test",
        configured_mode="shared",
        pid=4242 if state == "running" else None,
        product_version=product_version,
        started_at="2026-12-02T10:00:00+00:00" if state == "running" else None,
        uptime_seconds=12.5 if state == "running" else None,
        sessions=2 if state == "running" else None,
        in_flight=0 if state == "running" else None,
        sync_running=False if state == "running" else None,
        draining=False if state == "running" else None,
        idle_timeout_seconds=900 if state == "running" else None,
    )

    report = run_doctor(context)

    checks = _checks(report)
    assert "server.daemon" in checks
    assert checks["server.daemon"]["status"] == expected_status


def test_per_client_mode_doctor_omits_daemon_check(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    context.daemon_status_probe = lambda _environ: (_ for _ in ()).throw(
        AssertionError("daemon_status_probe must not run in per-client mode")
    )

    report = run_doctor(context)

    assert "server.daemon" not in _checks(report)


def test_stale_lock_is_warn_and_preserved(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    lock_path = tmp_path / "local" / "Cortex" / "chroma_db.write.lock"
    lock_path.write_bytes(b"")
    before = lock_path.stat()

    report = run_doctor(context)

    check = _checks(report)["write_lock.state"]
    assert check["status"] == "WARN"
    assert check["details"]["state"] == "stale"
    assert lock_path.read_bytes() == b""
    assert lock_path.stat().st_mtime_ns == before.st_mtime_ns


def test_missing_client_entry_is_fail(tmp_path: Path) -> None:
    context = _baseline(tmp_path, which_map={"gemini": "gemini"})
    settings = context.home / ".gemini" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{}", encoding="utf-8")

    report = run_doctor(context)

    assert _checks(report)["client.gemini.entry"]["status"] == "FAIL"


def test_invalid_client_paths_are_fail(tmp_path: Path) -> None:
    context = _baseline(tmp_path, which_map={"gemini": "gemini"})
    settings = context.home / ".gemini" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "cortex": {
                        "command": str(tmp_path / "missing-python"),
                        "args": [str(tmp_path / "missing-server.py")],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    report = run_doctor(context)

    checks = _checks(report)
    assert checks["client.gemini.entry"]["status"] == "OK"
    assert checks["client.gemini.paths"]["status"] == "FAIL"


def test_frozen_client_entry_paths_are_valid(tmp_path: Path) -> None:
    context = _baseline(tmp_path, which_map={"gemini": "gemini"})
    executable = tmp_path / "cortex.exe"
    executable.write_bytes(b"fixture")
    settings = context.home / ".gemini" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "cortex": {
                        "command": str(executable),
                        "args": ["serve"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    report = run_doctor(context)

    checks = _checks(report)
    assert checks["client.gemini.entry"]["status"] == "OK"
    assert checks["client.gemini.paths"]["status"] == "OK"


def test_absent_gemini_extension_is_info_not_fail(tmp_path: Path) -> None:
    report = run_doctor(_baseline(tmp_path))

    check = _checks(report)["client.gemini.vscode_extension"]
    assert check["status"] == "INFO"
    assert check["details"]["installed"] is False


def test_unprobeable_auth_is_unknown_never_ok(tmp_path: Path) -> None:
    context = _baseline(tmp_path, which_map={"gemini": "gemini"})
    settings = context.home / ".gemini" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "cortex": {
                        "command": sys.executable,
                        "args": [str(context.script_dir / "server.py")],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    report = run_doctor(context)

    auth = _checks(report)["client.gemini.auth"]
    assert auth["status"] == "UNKNOWN"
    assert report["summary"]["counts"]["UNKNOWN"] >= 1


def test_extra_clients_report_auth_hints_without_keyerror(tmp_path: Path) -> None:
    context = _baseline(
        tmp_path,
        which_map={"cursor": "cursor", "windsurf": "windsurf", "code": "code"},
    )
    (context.home / ".gemini" / "antigravity").mkdir(parents=True)
    (context.home / ".lmstudio").mkdir(parents=True)

    report = run_doctor(context)

    checks = _checks(report)
    for name in ("cursor", "windsurf", "vscode", "antigravity", "lmstudio"):
        assert checks[f"client.{name}.auth"]["status"] == "UNKNOWN"


def test_vscode_servers_entry_is_read_by_doctor(tmp_path: Path) -> None:
    context = _baseline(tmp_path, which_map={"code": "code"})
    vscode = Path(context.environ["APPDATA"]) / "Code" / "User" / "mcp.json"
    vscode.parent.mkdir(parents=True)
    vscode.write_text(
        json.dumps(
            {
                "servers": {
                    "cortex": {
                        "type": "stdio",
                        "command": sys.executable,
                        "args": [str(context.script_dir / "server.py")],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    report = run_doctor(context)

    checks = _checks(report)
    assert checks["client.vscode.entry"]["status"] == "OK"
    assert checks["client.vscode.paths"]["status"] == "OK"


def test_claude_probe_propagates_strict_read_only_mode(tmp_path: Path) -> None:
    observed: dict[str, Any] = {}
    context = _baseline(tmp_path, which_map={"claude": "claude"})

    def runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        observed["command"] = command
        observed["env"] = kwargs["env"]
        output = f"{Path(sys.executable).resolve()} {context.script_dir / 'server.py'}"
        return subprocess.CompletedProcess(command, 0, output, "")

    context.runner = runner

    report = run_doctor(context)

    assert _checks(report)["client.claude-code.auth"]["status"] == "OK"
    assert observed["command"][1:] == ["mcp", "get", "cortex"]
    assert observed["env"]["CORTEX_DOCTOR_READ_ONLY"] == "1"
    assert observed["env"]["PYTHONDONTWRITEBYTECODE"] == "1"


def _snapshot(root: Path) -> dict[str, tuple[str, int, int]]:
    snapshot: dict[str, tuple[str, int, int]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            snapshot[relative] = ("dir", 0, path.stat().st_mtime_ns)
        else:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[relative] = (digest, path.stat().st_size, path.stat().st_mtime_ns)
    return snapshot


def test_complete_run_is_strictly_read_only(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    logs = tmp_path / "local" / "Cortex" / "logs"
    logs.mkdir()
    (logs / "cortex.log").write_text(
        "2026-07-12T12:00:00+0200 ERROR cortex.sync errors=1\n",
        encoding="utf-8",
    )
    lock = tmp_path / "local" / "Cortex" / "chroma_db.write.lock"
    lock.write_bytes(b"")
    before = _snapshot(tmp_path)

    report = run_doctor(context)

    assert report["read_only"] is True
    assert _snapshot(tmp_path) == before


def test_json_schema_is_stable_and_warn_unknown_do_not_break_exit(tmp_path: Path) -> None:
    report = run_doctor(_baseline(tmp_path))
    parsed = json.loads(render_json(report))

    assert set(parsed) == {
        "schema_version",
        "tool",
        "version",
        "read_only",
        "generated_at_utc",
        "summary",
        "sections",
    }
    assert parsed["schema_version"] == 1
    assert set(parsed["summary"]) == {"counts", "failures", "exit_code"}
    assert set(parsed["summary"]["counts"]) == set(doctor.DOCTOR_STATUSES)
    assert parsed["summary"]["exit_code"] == 0
    assert [section["id"] for section in parsed["sections"]] == [
        "system",
        "configuration",
        "data",
        "index",
        "operations",
        "clients",
        "mcp",
    ]
    for section in parsed["sections"]:
        assert set(section) == {"id", "title", "checks"}
        for check in section["checks"]:
            assert set(check) == {"id", "status", "message", "details"}
            assert check["status"] in doctor.DOCTOR_STATUSES


def test_handshake_runs_once_globally(tmp_path: Path) -> None:
    calls = {"count": 0}

    def handshake(*args: Any) -> DiagnosticCheck:
        calls["count"] += 1
        return _ok_handshake(*args)

    report = run_doctor(_baseline(tmp_path, handshake_probe=handshake))

    assert calls["count"] == 1
    assert _checks(report)["mcp.handshake"]["status"] == "OK"


@pytest.mark.asyncio
async def test_doctor_lifespan_never_opens_chroma(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CORTEX_DOCTOR_READ_ONLY", "1")

    def forbidden_collection() -> None:
        raise AssertionError("doctor lifespan must not open PersistentClient")

    monkeypatch.setattr(server, "_open_index_metadata", forbidden_collection)

    async with server.app_lifespan(None) as state:
        assert state == {"doctor_read_only": True}


def test_real_server_handshake_is_read_only_and_self_terminating(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    environ = dict(os.environ)
    environ.pop("CORTEX_KB_PATH", None)
    environ["APPDATA"] = str(tmp_path / "roaming")
    environ["LOCALAPPDATA"] = str(tmp_path / "local")
    environ["HOME"] = str(tmp_path / "home")
    environ["USERPROFILE"] = str(tmp_path / "home")
    before = _snapshot(tmp_path)

    # The ceiling is the one the product uses. A tighter one measured start-up
    # speed by accident: the child needs three to four seconds idle, and failed
    # the old ten-second limit whenever the machine was also building.
    check = doctor._default_handshake_probe(
        sys.executable,
        root / "server.py",
        environ,
        timeout=doctor.DEFAULT_HANDSHAKE_TIMEOUT_SECONDS,
    )

    assert check.status == "OK", check
    assert check.details["diagnostic_lifespan"] is True
    assert _snapshot(tmp_path) == before


def test_recent_errors_are_bounded_across_rotated_logs(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    logs = tmp_path / "local" / "Cortex" / "logs"
    logs.mkdir()
    (logs / "cortex.log.1").write_text(
        "old ERROR cortex.sync errors=1\n",
        encoding="utf-8",
    )
    (logs / "cortex.log").write_text(
        "new ERROR cortex.sync errors=2\nnew ERROR cortex.sync errors=3\n",
        encoding="utf-8",
    )
    context.error_line_limit = 2

    report = run_doctor(context)

    check = _checks(report)["logs.recent_errors"]
    assert check["status"] == "WARN"
    assert len(check["details"]["lines"]) == 2
    assert check["details"]["lines"][-1].endswith("errors=3")


def test_recent_errors_order_the_rotating_file_between_backup_one_and_live(
    tmp_path: Path,
) -> None:
    context = _baseline(tmp_path)
    logs = tmp_path / "local" / "Cortex" / "logs"
    logs.mkdir()
    (logs / "cortex.log.2").write_text("a ERROR cortex.sync errors=1\n", encoding="utf-8")
    (logs / "cortex.log.1").write_text("b ERROR cortex.sync errors=2\n", encoding="utf-8")
    (logs / "cortex.log.rotating").write_text("c ERROR cortex.sync errors=3\n", encoding="utf-8")
    (logs / "cortex.log").write_text("d ERROR cortex.sync errors=4\n", encoding="utf-8")

    report = run_doctor(context)

    lines = _checks(report)["logs.recent_errors"]["details"]["lines"]
    assert [line[-1] for line in lines] == ["1", "2", "3", "4"]


def test_recent_errors_survive_a_log_renamed_between_glob_and_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = _baseline(tmp_path)
    logs = tmp_path / "local" / "Cortex" / "logs"
    logs.mkdir()
    (logs / "cortex.log").write_text("d ERROR cortex.sync errors=4\n", encoding="utf-8")
    (logs / "cortex.log.1").write_text("b ERROR cortex.sync errors=2\n", encoding="utf-8")
    real_stat = Path.stat

    def vanishing_stat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if self.name == "cortex.log.1":
            raise FileNotFoundError(self.name)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", vanishing_stat)

    report = run_doctor(context)

    check = _checks(report)["logs.recent_errors"]
    assert [line[-1] for line in check["details"]["lines"]] == ["4"]


def test_recent_errors_ignore_lines_older_than_the_age_window(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    logs = tmp_path / "local" / "Cortex" / "logs"
    logs.mkdir()
    fresh = "2026-07-11T06:41:00+0000 ERROR cortex.sync reason=fresh"
    (logs / "cortex.log").write_text(
        f"2026-07-01T06:41:00+0000 ERROR cortex.sync reason=boom\n{fresh}\n",
        encoding="utf-8",
    )

    report = run_doctor(context)

    check = _checks(report)["logs.recent_errors"]
    assert check["status"] == "WARN"
    assert check["details"]["lines"] == [fresh]
    assert check["details"]["older_lines"] == 1
    assert check["details"]["max_age_days"] == doctor.DEFAULT_ERROR_MAX_AGE_DAYS
    assert f"in the last {doctor.DEFAULT_ERROR_MAX_AGE_DAYS} day(s)" in check["message"]
    assert "1 older line(s) ignored" in check["message"]


def test_recent_errors_are_ok_when_only_old_lines_remain(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    logs = tmp_path / "local" / "Cortex" / "logs"
    logs.mkdir()
    (logs / "cortex.log.1").write_text(
        "2026-06-01T06:41:00+0000 ERROR cortex.sync reason=boom\n",
        encoding="utf-8",
    )
    (logs / "cortex.log").write_text(
        "2026-07-12T11:00:00+0000 INFO cortex.sync finished errors=0\n",
        encoding="utf-8",
    )

    report = run_doctor(context)

    check = _checks(report)["logs.recent_errors"]
    assert check["status"] == "OK"
    assert check["details"]["lines"] == []
    assert check["details"]["older_lines"] == 1
    assert check["message"].startswith("No sync ERROR lines in the last")
    assert "1 older line(s) ignored" in check["message"]


def _add_document_chunk(chroma: Path, source_path: str) -> None:
    """Append one ingestion document chunk; such a path never exists in the vault."""
    connection = sqlite3.connect(chroma / "chroma.sqlite3")
    connection.execute("INSERT INTO embeddings VALUES (2, 'metadata', 'chunk-2')")
    metadata = {
        "path": source_path,
        "section": source_path.split("/", 1)[0],
        "content_hash": "b" * 64,
        "contract_id": "freshness-contract-v1",
        "content_hash_contract_version": "v1",
        "source_kind": "doc",
    }
    for key, value in metadata.items():
        connection.execute(
            "INSERT INTO embedding_metadata VALUES (2, ?, ?, NULL, NULL, NULL)",
            (key, value),
        )
    connection.commit()
    connection.close()


def test_freshness_does_not_report_ingestion_documents_as_missing(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    _add_document_chunk(
        tmp_path / "local" / "Cortex" / "chroma_db",
        "sources/confluence-sync/CCSP/markdown/1.md",
    )

    report = run_doctor(context)

    check = _checks(report)["freshness.summary"]
    assert check["status"] == "OK", check
    assert check["details"]["summary"].get("missing", 0) == 0


def test_index_metadata_is_one_dictionary_per_chunk(tmp_path: Path) -> None:
    _baseline(tmp_path)
    chroma = tmp_path / "local" / "Cortex" / "chroma_db"
    _add_document_chunk(chroma, "sources/confluence-sync/CCSP/markdown/1.md")
    connection = sqlite3.connect(chroma / "chroma.sqlite3")
    connection.execute("INSERT INTO embeddings VALUES (3, 'metadata', 'chunk-3')")
    connection.execute(
        "INSERT INTO embedding_metadata VALUES (3, 'path', NULL, 7, NULL, NULL)"
    )
    connection.execute(
        "INSERT INTO embedding_metadata VALUES (3, 'unrelated', 'ignored', NULL, NULL, NULL)"
    )
    connection.commit()
    connection.close()

    _checks_found, metadatas = doctor._inspect_index(
        chroma, RuntimeContracts("cortex", FINGERPRINT)
    )

    assert metadatas is not None
    assert [metadata.get("path") for metadata in metadatas] == [
        "knowledge/note.md",
        "sources/confluence-sync/CCSP/markdown/1.md",
        7,
    ]
    assert metadatas[1]["source_kind"] == "doc"
    assert "source_kind" not in metadatas[0]
    assert metadatas[2] == {"path": 7}


def test_doctor_counts_an_unindexed_pdf_without_extracting_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import chunker
    import chunker_pdf

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("doctor must not chunk or extract a source")

    monkeypatch.setattr(chunker, "chunk_markdown_file", refuse)
    monkeypatch.setattr(chunker_pdf, "chunk_pdf_file", refuse)
    monkeypatch.setattr(chunker_pdf.pdfplumber, "open", refuse)
    context = _baseline(tmp_path)
    (tmp_path / "kb" / "knowledge" / "scan.pdf").write_bytes(b"%PDF-1.7\nbody")

    report = run_doctor(context)

    check = _checks(report)["freshness.summary"]
    assert check["details"]["summary"] == {"fresh": 1, "unindexed": 1}


def test_handshake_and_client_probes_run_beside_the_index_inspection(
    tmp_path: Path,
) -> None:
    import threading

    threads: list[str] = []

    def handshake(*args: Any) -> DiagnosticCheck:
        threads.append(threading.current_thread().name)
        return _ok_handshake(*args)

    report = run_doctor(_baseline(tmp_path, handshake_probe=handshake))

    assert threads and threads[0] != threading.main_thread().name
    assert _checks(report)["mcp.handshake"]["status"] == "OK"
    assert [section["id"] for section in report["sections"]][-2:] == ["clients", "mcp"]


def test_doctor_reports_network_tls_proxy_and_redacts_at_in_password(tmp_path: Path) -> None:
    ca_file = tmp_path / "corp-ca.pem"
    ca_file.write_text("PEM", encoding="utf-8")
    context = _baseline(tmp_path)
    context.environ["https_proxy"] = "http://svc_user:p@ssword@proxy.corp.local:8080?tok=abc"
    context.environ["NO_PROXY"] = "localhost,127.0.0.1,.corp.local"
    context.environ["SSL_CERT_FILE"] = str(ca_file)
    context.environ["REQUESTS_CA_BUNDLE"] = str(tmp_path / "missing-ca.pem")

    report = run_doctor(context)
    check = _checks(report)["network.tls_proxy"]

    assert check["status"] == "WARN"
    assert "REQUESTS_CA_BUNDLE" in check["message"]
    assert check["details"]["proxies"]["HTTPS_PROXY"] == "http://[REDACTED]@proxy.corp.local:8080"
    assert "p@ssword" not in json.dumps(check)
    assert "svc_user" not in json.dumps(check)
    assert check["details"]["ca_bundles"]["SSL_CERT_FILE"]["valid_file"] is True
    assert check["details"]["ca_bundles"]["REQUESTS_CA_BUNDLE"]["valid_file"] is False


def test_doctor_network_tls_proxy_passes_with_valid_ca_bundle(tmp_path: Path) -> None:
    ca_file = tmp_path / "corp-ca.pem"
    ca_file.write_text("PEM", encoding="utf-8")
    context = _baseline(tmp_path)
    context.environ["SSL_CERT_FILE"] = str(ca_file)

    report = run_doctor(context)
    check = _checks(report)["network.tls_proxy"]

    assert check["status"] == "OK"
    assert check["details"]["proxies"] == {}
    assert check["details"]["ca_bundles"]["SSL_CERT_FILE"]["valid_file"] is True


def test_doctor_build_parser_parses_json_and_python_flags() -> None:
    parsed = doctor.build_parser().parse_args(["--json", "--python", "python.exe"])

    assert parsed.json is True
    assert parsed.python == "python.exe"


def test_recent_errors_clip_very_long_lines(tmp_path: Path) -> None:
    context = _baseline(tmp_path)
    logs = tmp_path / "local" / "Cortex" / "logs"
    logs.mkdir()
    prefix = "2026-07-11T06:41:00+0000 ERROR cortex.sync reason="
    short = f"{prefix}short"
    long_line = prefix + "x" * 5000
    (logs / "cortex.log").write_text(f"{long_line}\n{short}\n", encoding="utf-8")

    report = run_doctor(context)

    check = _checks(report)["logs.recent_errors"]
    lines = check["details"]["lines"]
    assert len(lines) == 2
    assert len(lines[0]) == doctor.MAX_ERROR_LINE_CHARS
    assert lines[0].endswith(doctor.ERROR_LINE_TRUNCATION_MARKER)
    assert lines[0].startswith(prefix)
    assert lines[1] == short
