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
"""Daemon reliability: unreadable config and oversized replies."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import mcp.types as types
import pytest

import daemon_server
from daemon_contract import (
    ABSENT_CONFIG_FINGERPRINT,
    JSONRPC_ERROR_RESPONSE_TOO_LARGE,
    MESSAGE_MAX_BYTES,
    config_fingerprint,
)
from daemon_server import DaemonRuntime

_TOKEN = "t" * 32
_CONFIG_V1 = b"schema_version = 1\n"
_CONFIG_V2 = b"schema_version = 1\n# changed\n"


def _runtime(config: Path) -> DaemonRuntime:
    return DaemonRuntime(
        environ={},
        address="unused",
        token=_TOKEN,
        idle_timeout_seconds=0,
        config_path=config,
    )


def test_config_fingerprint_of_a_missing_file_is_the_absent_marker(tmp_path: Path) -> None:
    assert config_fingerprint(tmp_path / "missing.toml") == ABSENT_CONFIG_FINGERPRINT


def test_config_fingerprint_propagates_other_os_errors(tmp_path: Path) -> None:
    directory = tmp_path / "config.toml"
    directory.mkdir()
    with pytest.raises(OSError):
        config_fingerprint(directory)


def test_unreadable_config_neither_drains_nor_raises_and_logs_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    config = tmp_path / "config.toml"
    config.write_bytes(_CONFIG_V1)
    runtime = _runtime(config)
    real = daemon_server.config_fingerprint

    def broken(_path: Path) -> str:
        raise PermissionError(13, "sharing violation")

    monkeypatch.setattr(daemon_server, "config_fingerprint", broken)
    with caplog.at_level(logging.INFO, logger="cortex.daemon"):
        for _ in range(3):
            runtime._check_config()
    assert runtime.draining is False
    unreadable = [r for r in caplog.records if "daemon_config_unreadable" in r.getMessage()]
    assert len(unreadable) == 1

    monkeypatch.setattr(daemon_server, "config_fingerprint", real)
    runtime._check_config()
    assert runtime.draining is False

    config.write_bytes(_CONFIG_V2)
    runtime._check_config()
    assert runtime.draining is True
    assert runtime.stop_reason == "config_changed"


def test_config_unreadable_at_start_takes_the_first_readable_state_as_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.toml"
    config.write_bytes(_CONFIG_V1)
    real = daemon_server.config_fingerprint
    state = {"fail": True}

    def flaky(path: Path) -> str:
        if state["fail"]:
            raise PermissionError(13, "access denied")
        return real(path)

    monkeypatch.setattr(daemon_server, "config_fingerprint", flaky)
    runtime = _runtime(config)
    state["fail"] = False

    runtime._check_config()

    assert runtime.draining is False


def _message(root: Any) -> types.JSONRPCMessage:
    return types.JSONRPCMessage(root)


def test_oversized_response_becomes_an_error_with_the_same_id() -> None:
    response = _message(types.JSONRPCResponse(jsonrpc="2.0", id=7, result={"big": "x"}))

    line = daemon_server._oversized_reply(response)

    assert line is not None
    assert line.endswith(b"\n")
    assert len(line) < MESSAGE_MAX_BYTES
    decoded = json.loads(line)
    assert decoded["id"] == 7
    assert decoded["error"]["code"] == JSONRPC_ERROR_RESPONSE_TOO_LARGE


def test_oversized_notification_is_dropped() -> None:
    notification = _message(
        types.JSONRPCNotification(jsonrpc="2.0", method="notifications/progress", params={})
    )

    assert daemon_server._oversized_reply(notification) is None


_OUTBOUND_WAIT_SECONDS = 10.0
_OUTBOUND_POLL_SECONDS = 0.01


class _RecordingWriter:
    def __init__(self) -> None:
        self.lines: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.lines.append(data)

    async def drain(self) -> None:
        return None


async def test_session_outbound_loop_replaces_an_oversized_response() -> None:
    import asyncio

    from mcp.shared.message import SessionMessage

    huge = "x" * MESSAGE_MAX_BYTES
    writer = _RecordingWriter()
    reader = asyncio.StreamReader()
    reader.feed_eof()
    connection: Any = SimpleNamespace(reader=reader, writer=writer)

    async def run_session(_read: Any, write: Any) -> None:
        big_response = types.JSONRPCResponse(jsonrpc="2.0", id=9, result={"big": huge})
        big_notification = types.JSONRPCNotification(
            jsonrpc="2.0", method="notifications/message", params={"big": huge}
        )
        small = types.JSONRPCResponse(jsonrpc="2.0", id=10, result={})
        for root in (big_response, big_notification, small):
            await write.send(SessionMessage(types.JSONRPCMessage(root)))
        deadline = asyncio.get_running_loop().time() + _OUTBOUND_WAIT_SECONDS
        while len(writer.lines) < 2 and asyncio.get_running_loop().time() < deadline:
            await anyio.sleep(_OUTBOUND_POLL_SECONDS)

    runtime = _runtime(Path("unused-config.toml"))
    runtime._server = SimpleNamespace(run_session=run_session)  # type: ignore[assignment]
    runtime._ready.set()

    await asyncio.wait_for(runtime._serve_session(connection), _OUTBOUND_WAIT_SECONDS * 2)

    assert all(len(line) <= MESSAGE_MAX_BYTES for line in writer.lines)
    decoded = [json.loads(line) for line in writer.lines]
    assert [item["id"] for item in decoded] == [9, 10]
    assert decoded[0]["error"]["code"] == JSONRPC_ERROR_RESPONSE_TOO_LARGE
    assert decoded[1]["result"] == {}


def test_oversized_server_request_is_dropped() -> None:
    request = _message(
        types.JSONRPCRequest(jsonrpc="2.0", id=3, method="sampling/createMessage", params={})
    )

    assert daemon_server._oversized_reply(request) is None
