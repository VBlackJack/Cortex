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
"""The relay's bookkeeping and its fallbacks, with fake daemons and fake backends."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import cli
import daemon_client
import daemon_relay
from _version import __version__
from daemon_client import DaemonRejectedError, configuration_fingerprint
from daemon_contract import (
    HANDSHAKE_TIMEOUT_SECONDS,
    RELAY_FAILURE_LIMIT,
    RELAY_HEALTHY_CONNECTION_SECONDS,
    RELAY_INTERRUPTED_ERROR_CODE,
    RELAY_START_BUDGET_SECONDS,
    RELAY_TOKEN_BUDGET_SECONDS,
    DaemonNoReplyError,
)
from daemon_relay import Relay
from daemon_transport import EndpointUnavailableError

_INITIALIZE = b'{"jsonrpc":"2.0","id":0,"method":"initialize","params":{}}\n'
_INITIALIZED = b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'


def _relay(tmp_path: Path) -> Relay:
    return Relay({"APPDATA": str(tmp_path / "a"), "LOCALAPPDATA": str(tmp_path / "l")})


class _Backend:
    def __init__(self, answers: list[bytes]) -> None:
        self.sent: list[bytes] = []
        self._answers = list(answers)

    async def send(self, line: bytes) -> bool:
        self.sent.append(line)
        return True

    async def receive(self) -> bytes | None:
        return self._answers.pop(0) if self._answers else None

    async def close(self) -> None:
        return None


def test_requests_are_tracked_until_answered(tmp_path: Path) -> None:
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    relay._track_client(_INITIALIZED)
    relay._track_client(b'{"jsonrpc":"2.0","id":"a","method":"tools/list"}\n')
    assert set(relay._in_flight) == {"0", '"a"'}
    relay._track_backend(b'{"jsonrpc":"2.0","id":0,"result":{}}\n')
    relay._track_backend(b'{"jsonrpc":"2.0","method":"notifications/message","params":{}}\n')
    assert set(relay._in_flight) == {'"a"'}
    assert relay._initialize == _INITIALIZE and relay._initialized == _INITIALIZED


async def test_in_flight_requests_get_an_error_not_a_replay(tmp_path: Path) -> None:
    relay = _relay(tmp_path)
    written: list[bytes] = []

    async def collect(line: bytes) -> None:
        written.append(line)

    relay._write_client = collect  # type: ignore[method-assign]
    relay._track_client(b'{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{}}\n')
    await relay._fail_in_flight()
    error = json.loads(written[0])
    assert error["id"] == 5
    assert error["error"]["code"] == RELAY_INTERRUPTED_ERROR_CODE
    assert relay._in_flight == {}


async def test_replay_drops_the_repeated_initialize_answer(tmp_path: Path) -> None:
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    relay._track_client(_INITIALIZED)
    backend = _Backend(
        [
            b'{"jsonrpc":"2.0","method":"notifications/message","params":{}}\n',
            b'{"jsonrpc":"2.0","id":0,"result":{"capabilities":{}}}\n',
        ]
    )
    assert await relay._replay(backend) is True
    assert backend.sent == [_INITIALIZE, _INITIALIZED]


def test_third_loss_in_the_window_selects_the_in_process_fallback(tmp_path: Path) -> None:
    relay = _relay(tmp_path)
    outcomes = [relay._record_failure() for _ in range(RELAY_FAILURE_LIMIT)]
    assert outcomes == [False] * (RELAY_FAILURE_LIMIT - 1) + [True]


async def test_session_moves_in_process_after_the_daemon_is_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    local = _Backend([b'{"jsonrpc":"2.0","id":0,"result":{}}\n'])

    class FakeInProcess:
        def __init__(self) -> None:
            self.started = False

        async def start(self) -> None:
            self.started = True

        def __getattr__(self, name: str) -> Any:
            return getattr(local, name)

    async def unreachable(**_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(daemon_relay, "InProcessBackend", FakeInProcess)
    monkeypatch.setattr(relay, "connect", unreachable)
    backend = await relay._next_backend()
    assert relay.in_process is True
    assert local.sent == [_INITIALIZE]
    assert backend is not None


def _reply(**overrides: Any) -> dict[str, Any]:
    reply = {
        "status": "accepted",
        "product_version": __version__,
        "configuration": None,
        "pid": 1,
    }
    reply.update(overrides)
    return reply


class _Connection:
    def __init__(self) -> None:
        self.closed = False
        self.peer_pid = 1

    async def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    ("overrides", "expect_connection"),
    [
        ({}, True),
        ({"configuration": "another"}, False),
        ({"product_version": "9999.1231.99"}, False),
    ],
)
async def test_connect_accepts_only_the_same_version_and_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, Any],
    expect_connection: bool,
) -> None:
    relay = _relay(tmp_path)
    connection = _Connection()
    reply = _reply(configuration=configuration_fingerprint(relay._environ))
    reply.update(overrides)

    async def fake_open(*_args: Any, **_kwargs: Any) -> tuple[_Connection, dict[str, Any]]:
        return connection, reply

    monkeypatch.setattr(daemon_relay, "open_daemon", fake_open)
    result = await relay.connect()
    assert (result is connection) is expect_connection
    assert connection.closed is not expect_connection


async def test_outdated_daemon_is_asked_to_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = _relay(tmp_path)
    kinds: list[str] = []
    replies = [
        _reply(configuration="another", product_version="1.0.0"),
        _reply(configuration=configuration_fingerprint(relay._environ)),
    ]

    async def fake_open(kind: str, *_args: Any, **_kwargs: Any) -> tuple[_Connection, Any]:
        kinds.append(kind)
        if kind == "drain":
            return _Connection(), _reply()
        return _Connection(), replies.pop(0)

    monkeypatch.setattr(daemon_relay, "open_daemon", fake_open)
    assert await relay.connect() is not None
    assert kinds == ["session", "drain", "session"]


def _fake_module(monkeypatch: pytest.MonkeyPatch, name: str, **attributes: Any) -> None:
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)


def test_shared_serve_falls_back_to_per_client_when_the_relay_declines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(cli, "_serve_mode", lambda: "shared")
    _fake_module(monkeypatch, "daemon_relay", run_relay=lambda: calls.append("relay") or False)
    _fake_module(monkeypatch, "server", run_stdio=lambda: calls.append("stdio"))
    assert cli.main(["serve"]) == 0
    assert calls == ["relay", "stdio"]


def test_per_client_serve_never_reaches_the_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(cli, "_serve_mode", lambda: "per-client")
    _fake_module(monkeypatch, "daemon_relay", run_relay=lambda: calls.append("relay") or True)
    _fake_module(monkeypatch, "server", run_stdio=lambda: calls.append("stdio"))
    assert cli.main(["serve"]) == 0
    assert calls == ["stdio"]


def test_unreadable_configuration_serves_per_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "Cortex" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text("schema_version = 1\n[server]\nmode = 3\n", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert cli._serve_mode() == "per-client"


async def test_relay_exits_cleanly_when_in_process_backend_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = _relay(tmp_path)
    relay.in_process = True
    failed_in_flight = {"count": 0}

    async def fake_pump(_backend: Any) -> bool:
        return False

    async def fake_fail_in_flight() -> None:
        failed_in_flight["count"] += 1

    async def fail_next_backend() -> Any:
        raise AssertionError("_next_backend must not be called once in_process is active")

    monkeypatch.setattr(relay, "_start_stdin_reader", lambda: None)
    monkeypatch.setattr(relay, "_pump", fake_pump)
    monkeypatch.setattr(relay, "_fail_in_flight", fake_fail_in_flight)
    monkeypatch.setattr(relay, "_next_backend", fail_next_backend)

    connection = _Connection()
    await relay.serve(connection)  # type: ignore[arg-type]

    assert connection.closed is True
    assert failed_in_flight["count"] == 1


def test_wake_gap_clears_pre_sleep_failure_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import daemon_contract

    clock = {"now": 100.0}
    monkeypatch.setattr(daemon_relay.time, "monotonic", lambda: clock["now"])
    relay = _relay(tmp_path)

    for step in range(RELAY_FAILURE_LIMIT - 1):
        clock["now"] += 1.0 + step * 0.1
        assert relay._record_failure() is False

    clock["now"] += daemon_contract.WAKE_GAP_THRESHOLD_SECONDS + 5.0
    assert relay._record_failure() is False
    assert len(relay._failures) == 1

    outcomes = []
    for _ in range(RELAY_FAILURE_LIMIT - 1):
        clock["now"] += 1.0
        outcomes.append(relay._record_failure())
    assert outcomes[-1] is True


_BACKEND_TEST_TIMEOUT_SECONDS = 10.0


def _patch_reconnect(relay: Relay, monkeypatch: pytest.MonkeyPatch, *, reachable: bool) -> None:
    """Make connect() return a fake connection (or None) and replay succeed."""

    class _FakePipe:
        def __init__(self, _connection: Any) -> None:
            self._daemon_side = _Backend([b'{"jsonrpc":"2.0","id":0,"result":{}}\n'])

        def __getattr__(self, name: str) -> Any:
            return getattr(self._daemon_side, name)

    async def connect(**_kwargs: Any) -> Any:
        return object() if reachable else None

    monkeypatch.setattr(daemon_relay, "PipeBackend", _FakePipe)
    monkeypatch.setattr(relay, "connect", connect)


class _Clock:
    """Injectable monotonic clock; time only moves when a test advances it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_long_lived_idle_loss_followed_by_a_clean_reconnect_is_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    monkeypatch.setattr(daemon_relay.time, "monotonic", clock)
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    _patch_reconnect(relay, monkeypatch, reachable=True)
    relay._connected_at = clock.now

    for _ in range(RELAY_FAILURE_LIMIT + 1):
        clock.now += RELAY_HEALTHY_CONNECTION_SECONDS + 1.0
        await relay._next_backend(request_lost=False)

    assert relay.in_process is False
    assert len(relay._failures) == 0


async def test_short_lived_idle_losses_reach_the_limit_and_fall_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    monkeypatch.setattr(daemon_relay.time, "monotonic", clock)
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    _patch_reconnect(relay, monkeypatch, reachable=True)
    local = _Backend([b'{"jsonrpc":"2.0","id":0,"result":{}}\n'])

    class FakeInProcess:
        async def start(self) -> None:
            return None

        def __getattr__(self, name: str) -> Any:
            return getattr(local, name)

    monkeypatch.setattr(daemon_relay, "InProcessBackend", FakeInProcess)
    relay._connected_at = clock.now

    for _ in range(RELAY_FAILURE_LIMIT - 1):
        clock.now += 1.0
        await relay._next_backend(request_lost=False)
        assert relay.in_process is False
    clock.now += 1.0
    await relay._next_backend(request_lost=False)

    assert relay.in_process is True


async def test_idle_loss_without_a_reconnect_is_counted_and_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    _patch_reconnect(relay, monkeypatch, reachable=False)
    local = _Backend([b'{"jsonrpc":"2.0","id":0,"result":{}}\n'])

    class FakeInProcess:
        async def start(self) -> None:
            return None

        def __getattr__(self, name: str) -> Any:
            return getattr(local, name)

    monkeypatch.setattr(daemon_relay, "InProcessBackend", FakeInProcess)

    await relay._next_backend(request_lost=False)

    assert len(relay._failures) == 1
    assert relay.in_process is True


async def test_loss_with_a_request_in_flight_still_reaches_the_failure_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    _patch_reconnect(relay, monkeypatch, reachable=True)
    local = _Backend([b'{"jsonrpc":"2.0","id":0,"result":{}}\n'])

    class FakeInProcess:
        async def start(self) -> None:
            return None

        def __getattr__(self, name: str) -> Any:
            return getattr(local, name)

    monkeypatch.setattr(daemon_relay, "InProcessBackend", FakeInProcess)

    for _ in range(RELAY_FAILURE_LIMIT - 1):
        await relay._next_backend(request_lost=True)
        assert relay.in_process is False
    await relay._next_backend(request_lost=True)

    assert relay.in_process is True


async def test_serve_captures_the_in_flight_state_before_failing_the_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = _relay(tmp_path)
    seen: list[bool] = []
    pumps = iter([False, False, True])
    written: list[bytes] = []

    async def fake_pump(_backend: Any) -> bool:
        return next(pumps)

    async def fake_write(line: bytes) -> None:
        written.append(line)

    async def fake_next_backend(*, request_lost: bool = True) -> Any:
        seen.append(request_lost)
        return _Backend([])

    monkeypatch.setattr(relay, "_start_stdin_reader", lambda: None)
    monkeypatch.setattr(relay, "_pump", fake_pump)
    monkeypatch.setattr(relay, "_write_client", fake_write)
    monkeypatch.setattr(relay, "_next_backend", fake_next_backend)
    relay._in_flight['"x"'] = b"{}"

    await relay.serve(_Connection())  # type: ignore[arg-type]

    assert seen == [True, False]
    assert len(written) == 1


async def test_in_process_replay_does_not_hang_when_the_session_dies_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    import offline_models

    async def failing_session(_read: Any, _write: Any) -> None:
        raise RuntimeError("lifespan failed")

    fake_server = ModuleType("server")
    fake_server.share_reopening_index = lambda: None  # type: ignore[attr-defined]
    fake_server.run_session = failing_session  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "server", fake_server)
    monkeypatch.setitem(sys.modules, "truststore", ModuleType("truststore"))
    monkeypatch.setattr(offline_models, "activate_if_embedded", lambda *a, **k: None)
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    local = daemon_relay.InProcessBackend()
    await local.start()

    async def replay() -> bool:
        return await relay._replay(local)

    result = await asyncio.wait_for(replay(), _BACKEND_TEST_TIMEOUT_SECONDS)

    assert result is False
    await local.close()


# -- Settings ------------------------------------------------------------------------


async def test_a_daemon_of_this_version_with_other_settings_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = _relay(tmp_path)
    kinds: list[str] = []

    async def fake_open(kind: str, *_args: Any, **_kwargs: Any) -> tuple[_Connection, Any]:
        kinds.append(kind)
        return _Connection(), _reply(configuration="another")

    monkeypatch.setattr(daemon_relay, "open_daemon", fake_open)
    assert await relay.connect() is None
    assert kinds == ["session"]


async def test_a_relay_compares_the_settings_of_the_moment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "a" / "Cortex" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('schema_version = 1\nkb_path = "before"\n', encoding="utf-8")
    relay = _relay(tmp_path)
    config.write_text('schema_version = 1\nkb_path = "after"\n', encoding="utf-8")
    edited = configuration_fingerprint(relay._environ)
    connection = _Connection()

    async def fake_open(*_args: Any, **_kwargs: Any) -> tuple[_Connection, Any]:
        return connection, _reply(configuration=edited)

    monkeypatch.setattr(daemon_relay, "open_daemon", fake_open)
    assert await relay.connect() is connection


# -- Waiting -------------------------------------------------------------------------


def _simulated_time(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Let the relay's waits pass on a fake clock, with its real budgets."""
    clock = _Clock()

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    monkeypatch.setattr(daemon_relay.time, "monotonic", clock)
    monkeypatch.setattr(daemon_relay.asyncio, "sleep", sleep)
    return clock


class _Process:
    def __init__(self, exit_code: int | None) -> None:
        self._exit_code = exit_code

    def poll(self) -> int | None:
        return self._exit_code


@pytest.mark.parametrize(("exit_code", "single_start"), [(None, True), (1, False)])
async def test_a_slow_start_is_waited_for_with_a_single_daemon(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exit_code: int | None,
    single_start: bool,
) -> None:
    clock = _simulated_time(monkeypatch)
    listening_at = clock.now + 15.0
    started: list[_Process] = []
    connection = _Connection()
    relay = _relay(tmp_path)

    def spawn(_environ: Any) -> _Process:
        started.append(_Process(exit_code))
        return started[-1]

    async def fake_open(*_args: Any, **_kwargs: Any) -> tuple[_Connection, Any]:
        if clock.now < listening_at:
            raise EndpointUnavailableError("not listening")
        return connection, _reply(configuration=configuration_fingerprint(relay._environ))

    monkeypatch.setattr(daemon_relay, "spawn_detached_daemon", spawn)
    monkeypatch.setattr(daemon_relay, "open_daemon", fake_open)
    assert await relay.connect() is connection
    assert (len(started) == 1) is single_start


def _token_file(relay: Relay, token: str) -> None:
    relay._paths.directory.mkdir(parents=True, exist_ok=True)
    relay._paths.token.write_text(token, encoding="ascii")


async def test_a_token_that_stays_refused_stops_the_relay_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _simulated_time(monkeypatch)
    started = clock.now
    relay = _relay(tmp_path)
    _token_file(relay, "old")

    async def fake_open(*_args: Any, **_kwargs: Any) -> tuple[_Connection, Any]:
        raise DaemonRejectedError("bad_token", {})

    monkeypatch.setattr(daemon_relay, "open_daemon", fake_open)
    assert await relay.connect() is None
    waited = clock.now - started
    assert RELAY_TOKEN_BUDGET_SECONDS <= waited < RELAY_TOKEN_BUDGET_SECONDS + 1.0


async def test_a_token_rewritten_while_it_is_refused_connects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _simulated_time(monkeypatch)
    rewritten_at = clock.now + RELAY_TOKEN_BUDGET_SECONDS / 2
    relay = _relay(tmp_path)
    _token_file(relay, "old")
    connection = _Connection()

    async def fake_open(*_args: Any, **_kwargs: Any) -> tuple[_Connection, Any]:
        if relay._paths.token.read_text(encoding="ascii") == "old":
            if clock.now >= rewritten_at:
                _token_file(relay, "new")
            raise DaemonRejectedError("bad_token", {})
        return connection, _reply(configuration=configuration_fingerprint(relay._environ))

    monkeypatch.setattr(daemon_relay, "open_daemon", fake_open)
    assert await relay.connect() is connection


class _SlowBackend(_Backend):
    """Answers `initialize` only after a delay."""

    async def receive(self) -> bytes | None:
        await asyncio.sleep(_ANSWER_DELAY_SECONDS)
        return await super().receive()


_ANSWER_DELAY_SECONDS = 0.3
_SHORT_BUDGET_SECONDS = 0.05
_INITIALIZE_ANSWER = b'{"jsonrpc":"2.0","id":0,"result":{}}\n'


def _fake_in_process(monkeypatch: pytest.MonkeyPatch, local: _Backend) -> None:
    class FakeInProcess:
        async def start(self) -> None:
            return None

        def __getattr__(self, name: str) -> Any:
            return getattr(local, name)

    monkeypatch.setattr(daemon_relay, "InProcessBackend", FakeInProcess)


async def test_a_reconnection_waits_for_initialize_longer_than_the_start_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon_relay, "RELAY_START_BUDGET_SECONDS", _SHORT_BUDGET_SECONDS)
    monkeypatch.setattr(daemon_relay, "RELAY_RECONNECT_BUDGET_SECONDS", 5.0)
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    daemon_side = _SlowBackend([_INITIALIZE_ANSWER])
    budgets: list[float | None] = []

    async def connect(*, budget: float | None = None) -> Any:
        budgets.append(budget)
        return object()

    monkeypatch.setattr(daemon_relay, "PipeBackend", lambda _connection: daemon_side)
    monkeypatch.setattr(relay, "connect", connect)
    _fake_in_process(monkeypatch, _Backend([_INITIALIZE_ANSWER]))

    backend = await relay._next_backend()

    assert backend is daemon_side
    assert relay.in_process is False
    assert budgets == [5.0]


async def test_the_in_process_fallback_survives_a_slow_initialize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon_relay, "RELAY_START_BUDGET_SECONDS", _SHORT_BUDGET_SECONDS)
    monkeypatch.setattr(daemon_relay, "RELAY_RECONNECT_BUDGET_SECONDS", _SHORT_BUDGET_SECONDS)
    relay = _relay(tmp_path)
    relay._track_client(_INITIALIZE)
    relay._track_client(_INITIALIZED)
    local = _SlowBackend([_INITIALIZE_ANSWER])
    _patch_reconnect(relay, monkeypatch, reachable=False)
    _fake_in_process(monkeypatch, local)

    await relay._next_backend()

    assert relay.in_process is True
    assert local.sent == [_INITIALIZE, _INITIALIZED]


# -- A late first reply --------------------------------------------------------------


@pytest.mark.parametrize(("late", "expect_connection"), [(1, True), (2, False)])
async def test_a_late_first_reply_is_retried_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    late: int,
    expect_connection: bool,
) -> None:
    clock = _simulated_time(monkeypatch)
    started = clock.now
    relay = _relay(tmp_path)
    connection = _Connection()
    attempts: list[float] = []

    async def fake_open(*_args: Any, **kwargs: Any) -> tuple[_Connection, Any]:
        attempts.append(kwargs["time_left"])
        if len(attempts) <= late:
            clock.now += min(kwargs["time_left"], HANDSHAKE_TIMEOUT_SECONDS)
            raise DaemonNoReplyError("daemon sent no reply in time")
        return connection, _reply(configuration=configuration_fingerprint(relay._environ))

    monkeypatch.setattr(daemon_relay, "open_daemon", fake_open)
    result = await relay.connect()

    assert (result is connection) is expect_connection
    assert len(attempts) == 2
    assert attempts[0] <= RELAY_START_BUDGET_SECONDS
    assert clock.now - started < RELAY_START_BUDGET_SECONDS


async def test_a_service_that_stays_silent_is_given_up_after_two_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _simulated_time(monkeypatch)
    started = clock.now
    relay = _relay(tmp_path)
    attempts: list[int] = []

    async def fake_open(*_args: Any, **kwargs: Any) -> tuple[_Connection, Any]:
        attempts.append(1)
        clock.now += min(kwargs["time_left"], HANDSHAKE_TIMEOUT_SECONDS)
        raise DaemonNoReplyError("daemon sent no reply in time")

    monkeypatch.setattr(daemon_relay, "open_daemon", fake_open)

    assert await relay.connect() is None
    assert len(attempts) == 2
    assert clock.now - started < RELAY_START_BUDGET_SECONDS


class _Writer:
    def write(self, _data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass


async def test_the_wait_for_a_reply_never_exceeds_the_time_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection()
    connection.reader = None  # type: ignore[attr-defined]
    connection.writer = _Writer()  # type: ignore[attr-defined]

    async def fake_connect(_address: str) -> _Connection:
        return connection

    async def silent(*_args: Any) -> bytes:
        await asyncio.sleep(HANDSHAKE_TIMEOUT_SECONDS * 2)
        return b""

    monkeypatch.setattr(daemon_client, "connect", fake_connect)
    monkeypatch.setattr(daemon_client, "read_line", silent)
    monkeypatch.setattr(daemon_client, "read_token", lambda _paths: "token")
    started = time.monotonic()

    with pytest.raises(DaemonNoReplyError):
        await daemon_client.open_daemon("session", {}, time_left=0.2)

    assert time.monotonic() - started < HANDSHAKE_TIMEOUT_SECONDS / 2
    assert connection.closed is True
