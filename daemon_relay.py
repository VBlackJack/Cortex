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
"""`cortex serve` in shared mode: a light relay between stdio and the per-user daemon.

The relay reaches the daemon, starting it detached when it is absent, within
RELAY_START_BUDGET_SECONDS (RELAY_RECONNECT_BUDGET_SECONDS after a loss), then copies
JSON-RPC lines both ways unchanged. It reads copies of them only to remember the
`initialize` exchange and the requests still waiting for an answer.

When the daemon connection closes:
- each request still in flight gets a JSON-RPC error instead of being replayed (a
  `cortex_sync` is never replayed blindly), except an `initialize` without an answer;
- the relay reconnects, replays the opening frame, the remembered `initialize` request
  (its answer is dropped when the client already has one) and the `initialized`
  notification, then carries on; a replay that fails is tried again;
- after RELAY_FAILURE_LIMIT losses within RELAY_FAILURE_WINDOW_SECONDS, or when the
  daemon cannot be reached again, it serves the rest of the session in its own process
  through the same replay;
- when the daemon it starts refuses its settings, it stays with the client and answers
  each request with the reason until a later request finds the daemon able to start.

Before anything was read from stdin, every refusal (no daemon within the budget, an
endpoint held by a foreign process, other settings, a newer daemon, a token that stays
refused, a daemon that refuses to start, the read-only probe of `cortex doctor`)
returns control to the caller, which then runs today's per-client server untouched.
The relay never takes over an endpoint.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from typing import Any, Protocol

from _version import __version__
from confluence_writer.constants import EXIT_INVALID_INPUT
from daemon_client import (
    DaemonPaths,
    DaemonRejectedError,
    configuration_fingerprint,
    daemon_lock_held,
    open_daemon,
    read_token,
    spawn_detached_daemon,
)
from daemon_contract import (
    DAEMON_EXIT_ENDPOINT_FOREIGN,
    FRAME_KIND_DRAIN,
    FRAME_KIND_SESSION,
    HANDSHAKE_TIMEOUT_SECONDS,
    JSONRPC_VERSION,
    MESSAGE_MAX_BYTES,
    REJECT_DRAINING,
    REJECT_TOKEN,
    RELAY_FAILURE_LIMIT,
    RELAY_FAILURE_WINDOW_SECONDS,
    RELAY_HEALTHY_CONNECTION_SECONDS,
    RELAY_INTERRUPTED_ERROR_CODE,
    RELAY_INTERRUPTED_MESSAGE,
    RELAY_LATE_REPLY_LIMIT,
    RELAY_RECONNECT_BUDGET_SECONDS,
    RELAY_REFUSED_REASON,
    RELAY_RETRY_INITIAL_DELAY_SECONDS,
    RELAY_RETRY_MAX_DELAY_SECONDS,
    RELAY_SPAWN_INTERVAL_SECONDS,
    RELAY_START_BUDGET_SECONDS,
    RELAY_TOKEN_BUDGET_SECONDS,
    RELAY_UNAVAILABLE_MESSAGE,
    WAKE_GAP_THRESHOLD_SECONDS,
    DaemonFrameError,
    DaemonNoReplyError,
    EndpointSuffixError,
    endpoint_suffix,
    environment_fingerprint,
    parse_product_version,
)
from daemon_transport import (
    Connection,
    EndpointForeignError,
    EndpointUnavailableError,
    FrameTooLargeError,
    read_line,
)
from usage_metrics import ENV_DOCTOR_READ_ONLY
from user_config import CortexConfigError, load_user_config

_LOG = logging.getLogger("cortex.relay")

_INITIALIZE_METHOD = "initialize"
_INITIALIZED_NOTIFICATION = "notifications/initialized"


class Backend(Protocol):
    """One side that serves the MCP session: the daemon or this very process."""

    async def send(self, line: bytes) -> bool: ...

    async def receive(self) -> bytes | None: ...

    async def close(self) -> None: ...


class PipeBackend:
    """The daemon, through an accepted session connection."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    async def send(self, line: bytes) -> bool:
        try:
            self._connection.writer.write(line)
            await self._connection.writer.drain()
        except (ConnectionError, OSError):
            return False
        return True

    async def receive(self) -> bytes | None:
        try:
            return await read_line(self._connection.reader, MESSAGE_MAX_BYTES)
        except FrameTooLargeError:
            _LOG.warning("relay_message_too_large limit=%s", MESSAGE_MAX_BYTES)
            return None
        except (ConnectionError, OSError):
            return None

    async def close(self) -> None:
        await self._connection.close()


class InProcessBackend:
    """The MCP server of this process, used once the daemon is given up."""

    def __init__(self) -> None:
        self._inbound: Any = None
        self._outbound: Any = None
        self._session_streams: tuple[Any, Any] = (None, None)
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        def load() -> Any:
            try:
                import truststore

                truststore.inject_into_ssl()
            except Exception as exc:  # noqa: BLE001 -- bootstrap failure must not block fallback.
                _LOG.warning("relay_in_process_truststore_failed error=%s", exc)
            from offline_models import activate_if_embedded

            activate_if_embedded()
            import server

            server.share_reopening_index()
            return server

        server = await asyncio.to_thread(load)
        import anyio
        from mcp.shared.message import SessionMessage

        self._inbound, read_stream = anyio.create_memory_object_stream[
            SessionMessage | Exception
        ](0)
        write_stream, self._outbound = anyio.create_memory_object_stream[SessionMessage](0)
        self._session_streams = (read_stream, write_stream)
        self._task = asyncio.create_task(server.run_session(read_stream, write_stream))
        self._task.add_done_callback(self._close_session_streams)

    def _close_session_streams(self, _task: asyncio.Task[None]) -> None:
        """Release the session-side stream ends once the session task is over.

        Closing only the relay-side ends does not unblock a pending send, because
        the session side still counts as an open receiver. A session that dies early
        (for example a failing lifespan) would otherwise hang the replay forever.
        """
        for stream in self._session_streams:
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.close()

    async def send(self, line: bytes) -> bool:
        import anyio
        import mcp.types as types
        from mcp.shared.message import SessionMessage

        try:
            message = types.JSONRPCMessage.model_validate_json(line)
        except Exception as exc:  # noqa: BLE001 -- the session answers a malformed line.
            item: SessionMessage | Exception = exc
        else:
            item = SessionMessage(message)
        try:
            await self._inbound.send(item)
        except (anyio.ClosedResourceError, anyio.BrokenResourceError):
            return False
        return True

    async def receive(self) -> bytes | None:
        import anyio

        try:
            item = await self._outbound.receive()
        except (anyio.EndOfStream, anyio.ClosedResourceError):
            return None
        payload: str = item.message.model_dump_json(by_alias=True, exclude_none=True)
        return payload.encode("utf-8") + b"\n"

    async def close(self) -> None:
        if self._inbound is not None:
            await self._inbound.aclose()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task


def _request_key(message: Mapping[str, Any]) -> str | None:
    """Return a stable key for a request id, or None for a notification."""
    if "id" not in message or message.get("id") is None:
        return None
    return json.dumps(message["id"], sort_keys=True)


def _parse(line: bytes) -> dict[str, Any] | None:
    try:
        message = json.loads(line)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return message if isinstance(message, dict) else None


class Relay:
    """Carry one MCP client's stdio session to the daemon, or to this process."""

    def __init__(self, environ: Mapping[str, str]) -> None:
        self._environ = dict(environ)
        self._paths = DaemonPaths.from_environ(self._environ)
        self._daemon_process: subprocess.Popen[bytes] | None = None
        self._daemon_refused = False
        self._initialize: bytes | None = None
        self._initialize_key: str | None = None
        self._initialized: bytes | None = None
        self._in_flight: dict[str, bytes] = {}
        self._failures: collections.deque[float] = collections.deque()
        self._last_activity = time.monotonic()
        self._lines: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._connected_at: float | None = None
        self.in_process = False

    # -- Reaching the daemon ---------------------------------------------------

    def _maybe_spawn(self, last_spawn: float) -> float:
        now = time.monotonic()
        if now - last_spawn < RELAY_SPAWN_INTERVAL_SECONDS or daemon_lock_held(self._paths):
            return last_spawn
        # A slow start holds no lock yet: a second process would only exit again.
        if self._daemon_process is not None and self._daemon_process.poll() is None:
            return last_spawn
        _LOG.info("relay_daemon_spawn")
        try:
            self._daemon_process = spawn_detached_daemon(self._environ)
        except OSError:
            _LOG.warning("relay_daemon_spawn_failed", exc_info=True)
        return now

    async def _ask_drain(self) -> None:
        try:
            connection, _reply = await open_daemon(FRAME_KIND_DRAIN, self._environ)
        except (EndpointUnavailableError, EndpointForeignError, DaemonRejectedError,
                DaemonFrameError, OSError):
            # A connection reset here is an OSError: the caller tries again.
            return
        await connection.close()

    def _same_settings(self, reply: Mapping[str, Any]) -> bool:
        """Compare now: a session outlives many edits of the configuration file."""
        mine = configuration_fingerprint(self._environ)
        if mine is None:
            # This file cannot be loaded now: the same variables name the same file,
            # and the daemon keeps its settings until that file is repaired.
            return reply.get("environment") == environment_fingerprint(self._environ)
        return reply.get("configuration") == mine

    async def connect(self, *, budget: float | None = None) -> Connection | None:
        """Reach a daemon of this version and settings within the budget, or None.

        The budget defaults to the start budget. `_daemon_refused` tells afterwards
        that the daemon started here ended because it refuses its settings.
        """
        self._daemon_refused = False
        # The exit code of a child that ended earlier says nothing about this attempt.
        if self._daemon_process is not None and self._daemon_process.poll() is not None:
            self._daemon_process = None
        budget = RELAY_START_BUDGET_SECONDS if budget is None else budget
        deadline = time.monotonic() + budget
        refused_token: str | None = None
        refused_since = 0.0
        last_spawn = float("-inf")
        delay = RELAY_RETRY_INITIAL_DELAY_SECONDS
        mine = parse_product_version(__version__)
        late_replies = 0
        while time.monotonic() < deadline:
            remaining = max(deadline - time.monotonic(), RELAY_RETRY_INITIAL_DELAY_SECONDS)
            presented = read_token(self._paths)
            try:
                connection, reply = await open_daemon(
                    FRAME_KIND_SESSION,
                    self._environ,
                    connect_timeout=min(remaining, HANDSHAKE_TIMEOUT_SECONDS),
                    time_left=remaining,
                )
            except EndpointUnavailableError:
                # Waiting repairs neither of these two exits.
                child = self._daemon_process
                code = None if child is None else child.poll()
                if code == DAEMON_EXIT_ENDPOINT_FOREIGN:
                    _LOG.warning("relay_endpoint_foreign exit_code=%s fallback=per-client", code)
                    return None
                if code == EXIT_INVALID_INPUT:
                    self._daemon_refused = True
                    return None
                last_spawn = self._maybe_spawn(last_spawn)
            except EndpointForeignError:
                _LOG.warning("relay_endpoint_foreign fallback=per-client")
                return None
            except DaemonRejectedError as exc:
                if exc.reason not in {REJECT_DRAINING, REJECT_TOKEN}:
                    _LOG.warning("relay_rejected reason=%s fallback=per-client", exc.reason)
                    return None
                if exc.reason == REJECT_TOKEN:
                    if presented != refused_token:
                        refused_token, refused_since = presented, time.monotonic()
                    elif time.monotonic() - refused_since >= RELAY_TOKEN_BUDGET_SECONDS:
                        _LOG.warning("relay_token_refused fallback=per-client")
                        return None
            except DaemonNoReplyError:
                late_replies += 1
                if late_replies >= RELAY_LATE_REPLY_LIMIT:
                    _LOG.warning("relay_no_reply fallback=per-client")
                    return None
                _LOG.info("relay_no_reply action=retry")
            except DaemonFrameError:
                _LOG.warning("relay_protocol_mismatch fallback=per-client")
                return None
            except (ConnectionError, OSError):
                pass
            else:
                theirs = parse_product_version(str(reply.get("product_version")))
                if theirs == mine:
                    if self._same_settings(reply):
                        self._last_activity = time.monotonic()
                        # A service that drains later outlives its lock: never wait for it.
                        self._daemon_process = None
                        return connection
                    _LOG.warning("relay_configuration_mismatch fallback=per-client")
                    await connection.close()
                    return None
                await connection.close()
                if mine is None or (theirs is not None and theirs > mine):
                    _LOG.warning(
                        "relay_daemon_newer daemon=%s relay=%s fallback=per-client",
                        reply.get("product_version"),
                        __version__,
                    )
                    return None
                _LOG.info(
                    "relay_daemon_outdated daemon=%s relay=%s action=drain",
                    reply.get("product_version"),
                    __version__,
                )
                await self._ask_drain()
            await asyncio.sleep(delay)
            delay = min(delay * 2, RELAY_RETRY_MAX_DELAY_SECONDS)
        _LOG.warning("relay_daemon_unreachable budget_s=%s", budget)
        return None

    # -- Session -----------------------------------------------------------------

    def _start_stdin_reader(self) -> None:
        loop = asyncio.get_running_loop()
        stream = sys.stdin.buffer

        def read() -> None:
            while True:
                line = stream.readline(MESSAGE_MAX_BYTES + 1)
                if not line:
                    break
                if len(line) > MESSAGE_MAX_BYTES:
                    _LOG.warning("relay_client_message_too_large limit=%s", MESSAGE_MAX_BYTES)
                    break
                if not line.endswith(b"\n"):
                    line += b"\n"
                loop.call_soon_threadsafe(self._lines.put_nowait, line)
            loop.call_soon_threadsafe(self._lines.put_nowait, None)

        threading.Thread(target=read, name="cortex-relay-stdin", daemon=True).start()

    async def _write_client(self, line: bytes) -> None:
        def write() -> None:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()

        await asyncio.to_thread(write)

    def _track_client(self, line: bytes) -> None:
        message = _parse(line)
        if message is None:
            return
        method = message.get("method")
        key = _request_key(message)
        if method == _INITIALIZE_METHOD:
            self._initialize, self._initialize_key = line, key
        elif method == _INITIALIZED_NOTIFICATION:
            self._initialized = line
        if method is not None and key is not None:
            self._in_flight[key] = line

    def _track_backend(self, line: bytes) -> None:
        message = _parse(line)
        if message is None or "method" in message:
            return
        key = _request_key(message)
        if key is not None:
            self._in_flight.pop(key, None)

    async def _pump(self, backend: Backend) -> bool:
        """Carry lines until one side ends; True when the client closed its stdin."""

        async def client_to_backend() -> bool:
            while True:
                line = await self._lines.get()
                if line is None:
                    return True
                self._last_activity = time.monotonic()
                self._track_client(line)
                if not await backend.send(line):
                    return False

        async def backend_to_client() -> bool:
            while True:
                line = await backend.receive()
                if line is None:
                    return False
                self._last_activity = time.monotonic()
                self._track_backend(line)
                await self._write_client(line)

        tasks = [
            asyncio.create_task(client_to_backend()),
            asyncio.create_task(backend_to_client()),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        return any(task.result() for task in done)

    def _waiting_initialize_key(self) -> str | None:
        """Return the id of `initialize` while it has no answer, else None.

        The line itself is compared: a client may use that id again later.
        """
        key = self._initialize_key
        if key is None or self._initialize is None:
            return None
        return key if self._in_flight.get(key) is self._initialize else None

    async def _write_error(self, key: str, message: str) -> None:
        error = {
            "jsonrpc": JSONRPC_VERSION,
            "id": json.loads(key),
            "error": {"code": RELAY_INTERRUPTED_ERROR_CODE, "message": message},
        }
        await self._write_client(json.dumps(error).encode("utf-8") + b"\n")

    async def _fail_in_flight(self) -> None:
        # A waiting `initialize` is sent again, unless no backend is left to take it.
        kept = None if self.in_process else self._waiting_initialize_key()
        for key in list(self._in_flight):
            if key == kept:
                continue
            await self._write_error(key, RELAY_INTERRUPTED_MESSAGE)
            del self._in_flight[key]
            _LOG.warning("relay_request_interrupted")

    async def _replay(self, backend: Backend, *, budget: float | None = None) -> bool:
        """Replay the remembered initialization on a new backend.

        Its answer goes to the client only when the client has none yet.

        Without a budget the answer is awaited as long as the backend lives, which is
        what the in-process server needs: nothing else is left to fall back to.
        """
        if self._initialize is None:
            return True
        if not await backend.send(self._initialize):
            return False
        while True:
            line = await asyncio.wait_for(backend.receive(), budget)
            if line is None:
                return False
            message = _parse(line)
            if message is not None and "method" not in message and (
                _request_key(message) == self._initialize_key
            ):
                waiting = self._waiting_initialize_key()
                if waiting is not None:
                    del self._in_flight[waiting]
                    await self._write_client(line)
                break
        if self._initialized is not None:
            return await backend.send(self._initialized)
        return True

    def _record_failure(self) -> bool:
        """Record a lost connection; clear pre-sleep history across a wake gap."""
        now = time.monotonic()
        if now - self._last_activity >= WAKE_GAP_THRESHOLD_SECONDS:
            self._failures.clear()
        self._last_activity = now
        self._failures.append(now)
        while self._failures and now - self._failures[0] > RELAY_FAILURE_WINDOW_SECONDS:
            self._failures.popleft()
        return len(self._failures) >= RELAY_FAILURE_LIMIT

    async def _rejoin(self, *, count_unreachable: bool) -> Backend | None:
        """Connect and replay until it works, the failure limit or the deadline.

        The deadline bounds the start of an attempt; each replay keeps its own budget.
        """
        deadline = time.monotonic() + RELAY_RECONNECT_BUDGET_SECONDS
        budget = RELAY_RECONNECT_BUDGET_SECONDS
        while budget > 0:
            connection = await self.connect(budget=budget)
            if connection is None:
                if count_unreachable and not self._daemon_refused:
                    self._record_failure()
                return None
            backend = PipeBackend(connection)
            with contextlib.suppress(TimeoutError):
                if await self._replay(backend, budget=RELAY_RECONNECT_BUDGET_SECONDS):
                    _LOG.info("relay_reconnected")
                    self._connected_at = time.monotonic()
                    return backend
            await backend.close()
            count_unreachable = False
            if self._record_failure():
                return None
            budget = deadline - time.monotonic()
        return None

    async def _serve_in_process(self) -> Backend:
        if not self.in_process:
            _LOG.warning("relay_fallback_in_process failures=%s", len(self._failures))
        self.in_process = True
        local = InProcessBackend()
        await local.start()
        await self._replay(local)
        return local

    async def _next_backend(self, *, request_lost: bool = True) -> Backend | None:
        """Return the next backend after a loss, or None when the daemon refuses to start.

        A loss counts toward the in-process fallback when a request was in flight
        (a crashing daemon), when the lost connection was short-lived, or when the
        reconnection and replay do not succeed. Only an idle connection that stayed
        healthy for RELAY_HEALTHY_CONNECTION_SECONDS and reconnects cleanly (a
        planned drain) is not counted.
        """
        if not self.in_process:
            connected_at = self._connected_at
            healthy = (
                connected_at is not None
                and time.monotonic() - connected_at >= RELAY_HEALTHY_CONNECTION_SECONDS
            )
            if not healthy:
                request_lost = True
            exhausted = self._record_failure() if request_lost else False
            if not exhausted:
                backend = await self._rejoin(count_unreachable=not request_lost)
                if backend is not None:
                    return backend
                if self._daemon_refused:
                    return None
        return await self._serve_in_process()

    def _refusal_reason(self) -> str | None:
        """Return why the settings do not load now, or None when they do."""
        try:
            load_user_config(environ=self._environ)
        except (CortexConfigError, OSError, UnicodeDecodeError) as exc:
            return str(exc)
        return None

    async def _answer_unavailable(self, key: str, reason: str | None) -> None:
        self._in_flight.pop(key, None)
        await self._write_error(
            key, RELAY_UNAVAILABLE_MESSAGE.format(reason=reason or RELAY_REFUSED_REASON)
        )

    async def _wait_for_repair(self) -> Backend | None:
        """Answer each request with the reason until the daemon starts again.

        Each request makes at most one start. Return the new backend, which already
        has that request, or None when the client closed its stdin.
        """
        _LOG.warning("relay_daemon_refused exit_code=%s", EXIT_INVALID_INPUT)
        waiting = self._waiting_initialize_key()
        if waiting is not None:
            await self._answer_unavailable(waiting, self._refusal_reason())
        while True:
            line = await self._lines.get()
            if line is None:
                return None
            self._last_activity = time.monotonic()
            self._track_client(line)
            message = _parse(line)
            if message is None or "method" not in message:
                continue
            key = _request_key(message)
            if key is None:
                continue
            reason = self._refusal_reason()
            if reason is None:
                backend = await self._rejoin(count_unreachable=False)
                if backend is None and not self._daemon_refused:
                    backend = await self._serve_in_process()
                if backend is not None:
                    # The replay has already sent an `initialize`.
                    if message["method"] != _INITIALIZE_METHOD:
                        await backend.send(line)
                    return backend
            await self._answer_unavailable(key, reason)

    async def serve(self, connection: Connection) -> None:
        """Relay the whole stdio session, starting on an established daemon connection."""
        self._start_stdin_reader()
        backend: Backend = PipeBackend(connection)
        self._connected_at = time.monotonic()
        while True:
            client_closed = await self._pump(backend)
            await backend.close()
            if client_closed:
                return
            request_lost = bool(self._in_flight)
            await self._fail_in_flight()
            if self.in_process:
                _LOG.error("relay_in_process_backend_closed")
                return
            following = await self._next_backend(request_lost=request_lost)
            if following is None:
                following = await self._wait_for_repair()
            if following is None:
                return
            backend = following


async def _run(environ: Mapping[str, str]) -> bool:
    relay = Relay(environ)
    connection = await relay.connect()
    if connection is None:
        if relay._daemon_refused:
            _LOG.warning(
                "relay_daemon_refused exit_code=%s fallback=per-client", EXIT_INVALID_INPUT
            )
        return False
    _LOG.info("relay_attached pid=%s", connection.peer_pid)
    await relay.serve(connection)
    return True


def run_relay(environ: Mapping[str, str] | None = None) -> bool:
    """Serve this stdio session through the daemon.

    Returns False, having read nothing from stdin, when the caller must serve the
    session itself in per-client mode.
    """
    values = dict(os.environ if environ is None else environ)
    # The probe of `cortex doctor` must neither start nor join the daemon, nor write
    # a log: whatever it started would outlive the check.
    if values.get(ENV_DOCTOR_READ_ONLY) == "1":
        return False
    try:
        endpoint_suffix(values)
    except EndpointSuffixError as exc:
        # Standard output belongs to the protocol.
        sys.stderr.write(f"Cortex serve: {exc}\n")
        raise SystemExit(EXIT_INVALID_INPUT) from exc
    try:
        from cortex_logging import configure_logging

        configure_logging()
    except Exception:  # noqa: BLE001 -- per-client mode reports configuration errors.
        return False
    return asyncio.run(_run(values))


__all__ = ["InProcessBackend", "PipeBackend", "Relay", "run_relay"]
