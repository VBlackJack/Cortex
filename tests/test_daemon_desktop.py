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
"""Tests for the shared daemon `desktop` JSON-RPC 2.0 search channel."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

import indexer
from daemon_client import (
    DaemonPaths,
    DaemonRejectedError,
    daemon_address,
    open_daemon,
    write_token,
)
from daemon_contract import (
    ENDPOINT_SUFFIX_ENV,
    FRAME_ACCEPTED,
    FRAME_KIND_DESKTOP,
    JSONRPC_ERROR_INVALID_PARAMS,
    JSONRPC_ERROR_INVALID_REQUEST,
    JSONRPC_ERROR_METHOD_NOT_FOUND,
    JSONRPC_ERROR_PARSE,
    JSONRPC_ERROR_SERVER,
    MESSAGE_MAX_BYTES,
    REJECT_DRAINING,
    REJECT_TOKEN,
)
from daemon_server import DaemonRuntime
from daemon_transport import read_line
from search_command import QUERY_LIMIT, execute_search_payload
from user_config import user_config_path

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" and not hasattr(socket, "AF_UNIX"),
    reason="the platform has neither named pipes nor Unix domain sockets",
)


def _desktop_env(tmp_path: Path, runtime_dir: Path | None = None) -> dict[str, str]:
    appdata = tmp_path / "appdata"
    localappdata = tmp_path / "localappdata"
    kb = tmp_path / "kb"
    appdata.mkdir(parents=True, exist_ok=True)
    localappdata.mkdir(parents=True, exist_ok=True)
    kb.mkdir(parents=True, exist_ok=True)
    env = {
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(localappdata),
        "XDG_DATA_HOME": str(localappdata),
        "HOME": str(tmp_path),
        ENDPOINT_SUFFIX_ENV: f"d_{uuid.uuid4().hex[:12]}",
    }
    if runtime_dir is not None:
        env["XDG_RUNTIME_DIR"] = str(runtime_dir)
    cfg = user_config_path(env)
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        f"schema_version = 1\nkb_path = {json.dumps(str(kb))}\n\n[server]\nmode = \"shared\"\n",
        encoding="utf-8",
    )
    return env


@contextlib.asynccontextmanager
async def _running_desktop_daemon(
    tmp_path: Path,
    search_fn: Callable[..., dict[str, Any]],
) -> AsyncIterator[tuple[dict[str, str], DaemonRuntime]]:
    runtime_dir = (
        None
        if sys.platform == "win32"
        else Path(tempfile.mkdtemp(prefix="cx", dir="/tmp"))
    )
    env = _desktop_env(tmp_path, runtime_dir)
    paths = DaemonPaths.from_environ(env)
    token = write_token(paths)
    runtime = DaemonRuntime(
        environ=env,
        address=daemon_address(env),
        token=token,
        idle_timeout_seconds=0,
        config_path=user_config_path(env),
    )
    runtime._server = object()  # type: ignore[assignment]
    runtime._desktop_search = search_fn
    runtime._ready.set()

    def _no_prepare(_self: DaemonRuntime) -> Any:
        return runtime._server

    orig_prepare = DaemonRuntime._prepare
    DaemonRuntime._prepare = _no_prepare  # type: ignore[method-assign]
    task = asyncio.create_task(runtime.main())
    try:
        for _ in range(100):
            try:
                conn, reply = await open_daemon("status", env)
                await conn.close()
                if reply.get("status") == FRAME_ACCEPTED:
                    break
            except OSError:
                await asyncio.sleep(0.05)
        else:
            raise AssertionError("daemon did not become ready in time")
        yield env, runtime
    finally:
        runtime.request_drain("test_cleanup")
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=10.0)
        DaemonRuntime._prepare = orig_prepare  # type: ignore[method-assign]
        if runtime_dir is not None:
            shutil.rmtree(runtime_dir, ignore_errors=True)


@pytest.mark.asyncio
async def test_desktop_channel_roundtrip_validation_and_error_sanitization(
    tmp_path: Path,
) -> None:
    def fake_search(**kwargs: Any) -> dict[str, Any]:
        if kwargs["query"] == "boom":
            raise RuntimeError("secret C:/Users/julien/token-123")
        return {
            "contract_version": 1,
            "operation": "search",
            "status": "succeeded",
            "mode": "hybrid",
            "degraded": False,
            "results": [
                {
                    "id": "hit-1",
                    "title": "Architecture",
                    "excerpt": f"Query={kwargs['query']}",
                    "path": "arch.md",
                    "section": kwargs.get("section") or "",
                    "source_kind": kwargs.get("source_kind") or "note",
                    "updated_at": "",
                    "open_target": None,
                }
            ],
        }

    async with _running_desktop_daemon(tmp_path, fake_search) as (env, runtime):
        conn, reply = await open_daemon(FRAME_KIND_DESKTOP, env)
        try:
            assert reply["status"] == FRAME_ACCEPTED

            # 1. Valid search request
            req = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "desktop/search",
                "params": {"query": "pipeline", "section": " docs ", "source_kind": "doc"},
            }
            conn.writer.write(json.dumps(req).encode("utf-8") + b"\n")
            await conn.writer.drain()
            raw = await asyncio.wait_for(read_line(conn.reader, MESSAGE_MAX_BYTES), 5.0)
            assert raw is not None
            resp = json.loads(raw)
            assert resp["id"] == 1
            assert resp["result"]["contract_version"] == 1
            assert resp["result"]["results"][0]["section"] == "docs"
            assert resp["result"]["results"][0]["source_kind"] == "doc"

            # 2. Invalid params (bool top_k, empty query, oversized query, bad mode)
            invalid_cases: list[Any] = [
                {"query": ""},
                {"query": "x" * (QUERY_LIMIT + 1)},
                {"query": "ok", "top_k": True},
                {"query": "ok", "source_kind": "confluence"},
                {"query": "ok", "retrieval_mode": "unknown"},
            ]
            for idx, bad_params in enumerate(invalid_cases, start=10):
                conn.writer.write(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": idx,
                            "method": "desktop/search",
                            "params": bad_params,
                        }
                    ).encode("utf-8")
                    + b"\n"
                )
                await conn.writer.drain()
                raw_err = await asyncio.wait_for(read_line(conn.reader, MESSAGE_MAX_BYTES), 5.0)
                assert raw_err is not None
                err = json.loads(raw_err)
                assert err["id"] == idx
                assert err["error"]["code"] == JSONRPC_ERROR_INVALID_PARAMS

            # 3. Malformed JSON, invalid request, unknown method, sanitized server error
            for payload, expected_code in (
                (b"{not json\n", JSONRPC_ERROR_PARSE),
                (
                    b'{"jsonrpc":"1.0","id":20,"method":"desktop/search"}\n',
                    JSONRPC_ERROR_INVALID_REQUEST,
                ),
                (
                    b'{"jsonrpc":"2.0","id":21,"method":"desktop/unknown"}\n',
                    JSONRPC_ERROR_METHOD_NOT_FOUND,
                ),
                (
                    b'{"jsonrpc":"2.0","id":22,"method":"desktop/search",'
                    b'"params":{"query":"boom"}}\n',
                    JSONRPC_ERROR_SERVER,
                ),
            ):
                conn.writer.write(payload)
                await conn.writer.drain()
                raw_msg = await asyncio.wait_for(read_line(conn.reader, MESSAGE_MAX_BYTES), 5.0)
                assert raw_msg is not None
                parsed = json.loads(raw_msg)
                assert parsed["error"]["code"] == expected_code
                assert "token-123" not in raw_msg.decode("utf-8")
        finally:
            await conn.close()
        for _ in range(100):
            if runtime.sessions == 0:
                break
            await asyncio.sleep(0.01)
        assert runtime.sessions == 0


@pytest.mark.asyncio
async def test_desktop_channel_rejects_bad_token_and_draining(tmp_path: Path) -> None:
    async with _running_desktop_daemon(tmp_path, lambda **_kw: {}) as (env, runtime):
        paths = DaemonPaths.from_environ(env)
        real_token = paths.token.read_text(encoding="ascii")
        paths.token.write_text("0" * 64, encoding="ascii")
        with pytest.raises(DaemonRejectedError) as exc_info:
            await open_daemon(FRAME_KIND_DESKTOP, env)
        assert exc_info.value.reason == REJECT_TOKEN

        paths.token.write_text(real_token, encoding="ascii")
        runtime.draining = True
        with pytest.raises(DaemonRejectedError) as drain_exc:
            await open_daemon(FRAME_KIND_DESKTOP, env)
        assert drain_exc.value.reason == REJECT_DRAINING


@pytest.mark.asyncio
async def test_desktop_channel_drain_closes_idle_desktop_session(tmp_path: Path) -> None:
    async with _running_desktop_daemon(tmp_path, lambda **_kw: {}) as (env, runtime):
        conn, _ = await open_daemon(FRAME_KIND_DESKTOP, env)
        try:
            assert runtime.sessions == 1
            runtime.request_drain("config_changed")
            for _ in range(100):
                if runtime.sessions == 0:
                    break
                await asyncio.sleep(0.02)
            assert runtime.sessions == 0
        finally:
            await conn.close()


@pytest.mark.asyncio
async def test_desktop_channel_cancellation_aborts_queued_and_suppresses_in_flight(
    tmp_path: Path,
) -> None:
    first_started = threading.Event()
    release_first = threading.Event()
    executed: list[str] = []

    def slow_search(**kwargs: Any) -> dict[str, Any]:
        query = str(kwargs["query"])
        executed.append(query)
        if query == "first":
            first_started.set()
            release_first.wait(timeout=5.0)
        return {
            "contract_version": 1,
            "operation": "search",
            "status": "succeeded",
            "mode": "vector-only",
            "degraded": False,
            "results": [],
        }

    async with _running_desktop_daemon(tmp_path, slow_search) as (env, _runtime):
        conn, _ = await open_daemon(FRAME_KIND_DESKTOP, env)
        try:
            # Occupy COMPUTE_CONCURRENCY=1 with request 1
            conn.writer.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "desktop/search",
                        "params": {"query": "first"},
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await conn.writer.drain()
            assert await asyncio.to_thread(first_started.wait, 5.0)

            # Queue request 2 behind _limiter, then cancel it while request 1 is running
            conn.writer.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "desktop/search",
                        "params": {"query": "second"},
                    }
                ).encode("utf-8")
                + b"\n"
            )
            conn.writer.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/cancelled",
                        "params": {"requestId": 2},
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await conn.writer.drain()
            await asyncio.sleep(0.1)

            # Release request 1, then run request 3 to confirm request 2 never ran or replied
            release_first.set()
            conn.writer.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "desktop/search",
                        "params": {"query": "third"},
                    }
                ).encode("utf-8")
                + b"\n"
            )
            await conn.writer.drain()

            ids: list[int] = []
            for _ in range(2):
                raw = await asyncio.wait_for(read_line(conn.reader, MESSAGE_MAX_BYTES), 5.0)
                assert raw is not None
                ids.append(int(json.loads(raw)["id"]))
            assert ids == [1, 3]
            assert executed == ["first", "third"]
        finally:
            release_first.set()
            await conn.close()


def test_execute_search_payload_records_desktop_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import usage_metrics

    localappdata = tmp_path / "local"
    localappdata.mkdir()
    env = {"LOCALAPPDATA": str(localappdata), "XDG_DATA_HOME": str(localappdata)}
    monkeypatch.setattr(
        indexer,
        "search",
        lambda *_a, **_kw: indexer.SearchResults([], mode="hybrid"),
    )

    started = time.perf_counter()
    payload = execute_search_payload("architecture", section=" docs ", environ=env)
    assert time.perf_counter() - started >= 0.0
    assert payload["contract_version"] == 1
    assert payload["mode"] == "hybrid"

    loaded = usage_metrics.load_metrics(env)
    assert len(loaded.records) == 1
    assert loaded.records[0]["op"] == "search"
    assert loaded.records[0]["surface"] == "desktop"
    assert loaded.records[0]["section_filtered"] is True


@pytest.mark.asyncio
async def test_daemon_sessions_waiting_on_ready_abort_when_draining(tmp_path: Path) -> None:
    from types import ModuleType

    from daemon_server import DaemonRuntime
    from daemon_transport import Connection

    appdata = tmp_path / "appdata"
    (appdata / "Cortex").mkdir(parents=True)
    config_path = appdata / "Cortex" / "config.toml"
    config_path.write_text("schema_version = 1\n", encoding="utf-8")
    runtime = DaemonRuntime(
        environ={"APPDATA": str(appdata), "LOCALAPPDATA": str(tmp_path / "local")},
        address="\\\\.\\pipe\\unused-test",
        token="ab" * 32,
        idle_timeout_seconds=0,
        config_path=config_path,
    )
    runtime._server = ModuleType("fake_server")
    runtime.draining = True
    runtime._ready.set()

    class _FakeWriter:
        def write(self, _data: bytes) -> None:
            raise AssertionError("aborted session should never write")

        async def drain(self) -> None:
            raise AssertionError("aborted session should never drain")

        def close(self) -> None:
            pass

        async def wait_closed(self) -> None:
            pass

    class _FakeReader:
        async def readline(self) -> bytes:
            raise AssertionError("aborted session should never read")

    conn = Connection(
        reader=_FakeReader(),  # type: ignore[arg-type]
        writer=_FakeWriter(),  # type: ignore[arg-type]
        peer_pid=None,
    )
    await asyncio.wait_for(runtime._serve_session(conn), 2.0)
    await asyncio.wait_for(runtime._serve_desktop_session(conn), 2.0)


def test_daemon_command_stop_json_and_connection_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import daemon_command

    env = {
        "APPDATA": str(tmp_path / "appdata"),
        "LOCALAPPDATA": str(tmp_path / "local"),
    }

    async def _raise_conn(*_args: object, **_kwargs: object) -> tuple[object, object]:
        raise ConnectionResetError("pipe closed")

    monkeypatch.setattr(daemon_command, "open_daemon", _raise_conn)
    assert daemon_command.main(["stop", "--wait", "--json"], environ=env) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["contract_version"] == 1
    assert payload["operation"] == "daemon_stop"
    assert payload["outcome"] == "unavailable"
    assert payload["reason"] == "connection_error"
    assert payload["waited"] is True

    status = daemon_command.status_report(env)
    assert status.state == "unavailable"
    assert status.reason == "connection_error"

    class _ClosedConn:
        async def close(self) -> None:
            pass

    async def _accepted(*_args: object, **_kwargs: object) -> tuple[_ClosedConn, dict[str, str]]:
        return _ClosedConn(), {"status": "accepted"}

    monkeypatch.setattr(daemon_command, "open_daemon", _accepted)
    monkeypatch.setattr(daemon_command, "wait_for_daemon_exit", lambda *_args: True)
    assert daemon_command.main(["stop", "--wait", "--json"], environ=env) == 0
    stopped_payload = json.loads(capsys.readouterr().out)
    assert stopped_payload["outcome"] == "stopped"
    assert stopped_payload["reason"] is None
    assert stopped_payload["waited"] is True
