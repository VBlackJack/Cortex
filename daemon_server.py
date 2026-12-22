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
"""The shared per-user daemon: one process hosting every MCP session of the user.

Lifecycle:
- one instance per user, through the dedicated `<data home>/daemon/daemon.lock`;
- a fresh random token in `<data home>/daemon/token` at each start;
- the endpoint is taken before the server modules load, so a relay connects within
  the interpreter start-up; sessions are served once the tools are loaded, while the
  model warms up in the background holding the read slot, so an early search waits
  for it;
- each accepted session runs on the single FastMCP instance, its synchronous tools
  executed in worker threads (read tools one at a time, a sync beside them under a
  process-level lock that fails immediately, like the cross-process write lock);
- it drains and exits after the idle delay without a session, when `config.toml`
  changes (checked again each time a session opens), on `cortex daemon stop`, or when
  a newer relay asks for it.

The token is never logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hmac
import json
import logging
import os
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import anyio
import filelock

from _version import __version__
from confluence_writer.constants import EXIT_INVALID_INPUT, EXIT_OK
from daemon_client import (
    DaemonPaths,
    configuration_fingerprint,
    daemon_address,
    write_token,
)
from daemon_contract import (
    COMPUTE_CONCURRENCY,
    CONFIG_POLL_INTERVAL_SECONDS,
    DAEMON_EXIT_ENDPOINT_FOREIGN,
    DESKTOP_MAX_CONCURRENT_REQUESTS,
    DESKTOP_METHOD_SEARCH,
    DESKTOP_NOTIFICATION_CANCELLED,
    DRAIN_TIMEOUT_SECONDS,
    FRAME_ACCEPTED,
    FRAME_KIND_DESKTOP,
    FRAME_KIND_DRAIN,
    FRAME_KIND_SESSION,
    FRAME_KIND_STATUS,
    FRAME_KIND_STOP,
    FRAME_KINDS,
    FRAME_REJECTED,
    HANDSHAKE_TIMEOUT_SECONDS,
    JSONRPC_ERROR_INVALID_PARAMS,
    JSONRPC_ERROR_INVALID_REQUEST,
    JSONRPC_ERROR_METHOD_NOT_FOUND,
    JSONRPC_ERROR_PARSE,
    JSONRPC_ERROR_RESPONSE_TOO_LARGE,
    JSONRPC_ERROR_SERVER,
    JSONRPC_VERSION,
    MESSAGE_MAX_BYTES,
    MONITOR_INTERVAL_SECONDS,
    OPENING_FRAME_MAX_BYTES,
    PROTOCOL_VERSION,
    REJECT_DRAINING,
    REJECT_MALFORMED,
    REJECT_PROTOCOL,
    REJECT_TOKEN,
    RESPONSE_TOO_LARGE_MESSAGE,
    SYNC_DRAIN_TIMEOUT_SECONDS,
    WAKE_GAP_THRESHOLD_SECONDS,
    DaemonFrameError,
    RejectReason,
    config_fingerprint,
    decode_frame,
    encode_frame,
    environment_fingerprint,
)
from daemon_transport import (
    Connection,
    EndpointForeignError,
    FrameTooLargeError,
    Listener,
    read_line,
)
from index_contract import DEFAULT_RETRIEVAL_MODE, RETRIEVAL_MODES, SOURCE_KINDS
from search_command import DEFAULT_TOP_K, QUERY_LIMIT
from user_config import CortexConfigError, load_user_config, user_config_path

_LOG = logging.getLogger("cortex.daemon")

ToolFunction = Callable[..., Any]
_ALLOWED_DESKTOP_SEARCH_KEYS = frozenset(
    {"query", "section", "top_k", "source_kind", "retrieval_mode"}
)


def _oversized_reply(message: Any) -> bytes | None:
    """Return a JSON-RPC error line replacing a message the relay would refuse.

    The relay drops the connection on any line over `MESSAGE_MAX_BYTES` (newline
    included), which it treats as a daemon loss. A message with an id is answered
    with an error carrying that id; an oversized notification or server-initiated
    request is dropped.
    """
    root = getattr(message, "root", None)
    request_id = getattr(root, "id", None)
    is_answer = hasattr(root, "result") or hasattr(root, "error")
    if request_id is None or not is_answer or hasattr(root, "method"):
        # A notification or a server-initiated request: nobody waits for an error.
        _LOG.warning("daemon_message_too_large_dropped limit=%s", MESSAGE_MAX_BYTES)
        return None
    _LOG.warning("daemon_response_too_large limit=%s", MESSAGE_MAX_BYTES)
    error = {
        "jsonrpc": JSONRPC_VERSION,
        "id": request_id,
        "error": {
            "code": JSONRPC_ERROR_RESPONSE_TOO_LARGE,
            "message": RESPONSE_TOO_LARGE_MESSAGE,
        },
    }
    return json.dumps(error).encode("utf-8") + b"\n"


def _desktop_request_key(request_id: Any) -> str | None:
    if request_id is None or isinstance(request_id, (bool, list, dict)):
        return None
    if not isinstance(request_id, (str, int)):
        return None
    return json.dumps(request_id, sort_keys=True)


def _desktop_jsonrpc_result(request_id: Any, result: Mapping[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "result": result}


def _desktop_jsonrpc_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _parse_desktop_search_params(params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    if set(params.keys()) - _ALLOWED_DESKTOP_SEARCH_KEYS:
        raise ValueError("unexpected parameter")
    query = params.get("query")
    if not isinstance(query, str) or not query.strip() or len(query) > QUERY_LIMIT:
        raise ValueError("invalid query")
    section = params.get("section")
    if section is not None and not isinstance(section, str):
        raise ValueError("invalid section")
    top_k = params.get("top_k", DEFAULT_TOP_K)
    if type(top_k) is not int or top_k < 1:
        raise ValueError("invalid top_k")
    source_kind = params.get("source_kind")
    if source_kind is not None:
        if not isinstance(source_kind, str):
            raise ValueError("invalid source_kind")
        source_kind = source_kind.strip() or None
        if source_kind is not None and source_kind not in SOURCE_KINDS:
            raise ValueError("unsupported source_kind")
    retrieval_mode = params.get("retrieval_mode", DEFAULT_RETRIEVAL_MODE)
    if not isinstance(retrieval_mode, str) or retrieval_mode not in RETRIEVAL_MODES:
        raise ValueError("unsupported retrieval_mode")
    return {
        "query": query,
        "section": section.strip() or None if section is not None else None,
        "top_k": top_k,
        "source_kind": source_kind,
        "retrieval_mode": retrieval_mode,
    }


class DaemonRuntime:
    """State and behaviour of one running daemon."""

    def __init__(
        self,
        *,
        environ: Mapping[str, str],
        address: str,
        token: str,
        idle_timeout_seconds: int,
        config_path: Path,
    ) -> None:
        self._environ = dict(environ)
        self.address = address
        self._token = token
        self.idle_timeout_seconds = idle_timeout_seconds
        self._config_path = config_path
        self._config_unreadable = False
        self._config_fingerprint: str | None = None
        self._config_fingerprint = self._read_config_fingerprint()
        self._config_checked = time.monotonic()
        self.environment = environment_fingerprint(environ)
        self.configuration = configuration_fingerprint(environ)
        self._warm_up: Callable[[], None] = lambda: None
        self._warmed = False
        self.started_at = datetime.now(UTC)
        self._started = time.monotonic()
        self.last_activity = time.monotonic()
        self.sessions = 0
        self.in_flight = 0
        self.draining = False
        self.stop_reason: str | None = None
        self.sync_lock = threading.Lock()
        self._limiter = anyio.CapacityLimiter(COMPUTE_CONCURRENCY)
        self._session_scopes: set[anyio.CancelScope] = set()
        self._ready = asyncio.Event()
        self._server: ModuleType | None = None
        self._index: Any = None
        self._desktop_search: Callable[..., dict[str, Any]] | None = None
        self._stop = asyncio.Event()

    # -- Status ----------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Return the live counters reported by `cortex daemon status`."""
        return {
            "pid": os.getpid(),
            "product_version": __version__,
            "started_at": self.started_at.isoformat(),
            "uptime_seconds": round(time.monotonic() - self._started, 3),
            "sessions": self.sessions,
            "in_flight": self.in_flight,
            "sync_running": self.sync_lock.locked(),
            "draining": self.draining,
            "idle_timeout_seconds": self.idle_timeout_seconds,
        }

    def request_drain(self, reason: str) -> None:
        """Stop taking sessions and exit once in-flight requests are done."""
        if not self.draining:
            _LOG.info("daemon_drain_requested reason=%s sessions=%s", reason, self.sessions)
        self.draining = True
        self.stop_reason = self.stop_reason or reason
        self._stop.set()

    def _read_config_fingerprint(self) -> str | None:
        """Return the config fingerprint, or None while the file cannot be read.

        An unreadable file (sharing violation, access denied, a directory in its
        place) is not a config change: it must neither drain the daemon nor escape
        into the monitor loop. The state change is logged once, not on every tick.
        """
        try:
            fingerprint = config_fingerprint(self._config_path)
        except OSError as exc:
            if not self._config_unreadable:
                self._config_unreadable = True
                _LOG.warning("daemon_config_unreadable error=%s", exc)
            return None
        if self._config_unreadable:
            self._config_unreadable = False
            _LOG.info("daemon_config_readable_again")
        return fingerprint

    def _check_config(self) -> None:
        fingerprint = self._read_config_fingerprint()
        self._config_checked = time.monotonic()
        if fingerprint is None:
            return
        if self._config_fingerprint is None:
            self._config_fingerprint = fingerprint  # first readable state is the baseline
        elif fingerprint != self._config_fingerprint:
            self.request_drain("config_changed")

    # -- Server preparation ----------------------------------------------------

    @asynccontextmanager
    async def _session_lifespan(self, _server: Any) -> AsyncIterator[dict[str, Any]]:
        # The index and the model belong to the whole process, warmed once in it.
        yield {"shared_daemon": True}

    def _read_tool(self, original: ToolFunction) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(original)
        async def run(**arguments: Any) -> Any:
            self._check_config()
            self.in_flight += 1
            try:
                return await anyio.to_thread.run_sync(
                    functools.partial(original, **arguments), limiter=self._limiter
                )
            finally:
                self.in_flight -= 1
                self.last_activity = time.monotonic()

        return run

    def _reopen_before_write(self) -> None:
        """Reopen the shared client from the sync worker thread, with no read running."""
        borrower = object()
        anyio.from_thread.run(self._limiter.acquire_on_behalf_of, borrower)
        try:
            self._index.reopen_before_write()
        finally:
            anyio.from_thread.run_sync(self._limiter.release_on_behalf_of, borrower)

    def _sync_tool(self, original: ToolFunction) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(original)
        async def run(**arguments: Any) -> Any:
            self._check_config()
            server = self._server
            assert server is not None
            # The file lock is reentrant inside one process, so two sessions of the
            # daemon would not exclude each other through it: this lock does.
            if not self.sync_lock.acquire(blocking=False):
                _LOG.info("daemon_sync_refused reason=sync_running")
                from usage_metrics import record_sync_event

                record_sync_event(
                    surface="mcp",
                    status="locked",
                    latency_ms=0.0,
                    published_files=0,
                    removed_files=0,
                    added_chunks=0,
                    error_count=0,
                    environ=self._environ,
                )
                return server.SYNC_LOCKED_MESSAGE
            self.in_flight += 1
            try:
                await anyio.to_thread.run_sync(self._index.begin_write)
                try:
                    return await anyio.to_thread.run_sync(
                        functools.partial(original, **arguments)
                    )
                finally:
                    self._index.end_write()
            finally:
                self.in_flight -= 1
                self.sync_lock.release()
                self.last_activity = time.monotonic()

        return run

    def _prepare(self) -> ModuleType:
        """Load the server, share the index readers and offload the tools."""
        from offline_models import activate_if_embedded

        activate_if_embedded()
        import indexer
        import server
        from chroma_client import create_persistent_client
        from config import CHROMA_PATH, CORTEX_WRITE_LOCK_PATH
        from daemon_resources import HeldLexicalIndex, SharedIndex

        index = SharedIndex(
            chroma_path=Path(CHROMA_PATH),
            write_lock_path=CORTEX_WRITE_LOCK_PATH,
            factory=lambda: create_persistent_client(CHROMA_PATH),
        )
        lexical = HeldLexicalIndex()
        indexer.install_shared_resources(index.client, lambda: lexical, self._reopen_before_write)
        self._index = index
        server.mcp._mcp_server.lifespan = self._session_lifespan
        for tool in server.mcp._tool_manager.list_tools():
            if tool.is_async:
                continue
            wrap = self._sync_tool if tool.name == "cortex_sync" else self._read_tool
            tool.fn = wrap(tool.fn)
            tool.is_async = True

        def warm_up() -> None:
            collection = indexer.get_collection()
            collection.query(query_texts=["warmup"], n_results=1)

        self._warm_up = warm_up
        return server

    async def _warm_up_holding_read_slot(self) -> None:
        """Open the sessions, then warm the model before any tool can use the slot."""
        async with self._limiter:
            self._ready.set()
            try:
                await anyio.to_thread.run_sync(self._warm_up)
            except Exception as exc:  # noqa: BLE001 -- tools report index errors per call.
                _LOG.warning("daemon_warmup_failed error=%s", type(exc).__name__)
        self._warmed = True
        _LOG.info("daemon_ready pid=%s", os.getpid())

    async def _prepare_in_background(self) -> None:
        try:
            self._server = await anyio.to_thread.run_sync(self._prepare)
        except CortexConfigError:
            _LOG.critical("daemon_start_refused reason=invalid_configuration")
            self.request_drain("startup_failed")
        except Exception:  # noqa: BLE001 -- logged, then the daemon exits cleanly.
            _LOG.critical("daemon_start_failed", exc_info=True)
            self.request_drain("startup_failed")
        else:
            await self._warm_up_holding_read_slot()
        finally:
            self._ready.set()

    # -- Connections -----------------------------------------------------------

    def _reply(self, status: str, reason: RejectReason | None = None) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "product_version": __version__,
            "status": status,
            "reason": reason,
            "environment": self.environment,
            "configuration": self.configuration,
            "ready": self._warmed,
            "pid": os.getpid(),
        }

    async def _send(self, connection: Connection, frame: Mapping[str, Any]) -> None:
        connection.writer.write(encode_frame(frame))
        await connection.writer.drain()

    async def handle(self, connection: Connection) -> None:
        """Run the opening exchange, then the requested kind of connection."""
        try:
            line = await asyncio.wait_for(
                read_line(connection.reader, OPENING_FRAME_MAX_BYTES),
                HANDSHAKE_TIMEOUT_SECONDS,
            )
        except (TimeoutError, FrameTooLargeError, ConnectionError, OSError):
            _LOG.warning("daemon_opening_frame_refused peer=%s", connection.peer_pid)
            return
        if line is None:
            return
        try:
            frame = decode_frame(line)
        except DaemonFrameError as exc:
            reason = REJECT_PROTOCOL if "protocol" in str(exc) else REJECT_MALFORMED
            _LOG.warning("daemon_connection_rejected reason=%s", reason)
            await self._send(connection, self._reply(FRAME_REJECTED, reason))
            return
        token = frame.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(
            token.encode("utf-8"), self._token.encode("utf-8")
        ):
            _LOG.warning("daemon_connection_rejected reason=%s", REJECT_TOKEN)
            await self._send(connection, self._reply(FRAME_REJECTED, REJECT_TOKEN))
            return
        kind = frame.get("kind")
        if kind not in FRAME_KINDS:
            await self._send(connection, self._reply(FRAME_REJECTED, REJECT_MALFORMED))
            return
        if kind == FRAME_KIND_STATUS:
            await self._send(connection, {**self._reply(FRAME_ACCEPTED), "daemon": self.status()})
            return
        if kind in (FRAME_KIND_STOP, FRAME_KIND_DRAIN):
            await self._send(connection, self._reply(FRAME_ACCEPTED))
            self.request_drain(str(kind))
            return
        if kind not in (FRAME_KIND_SESSION, FRAME_KIND_DESKTOP):
            await self._send(connection, self._reply(FRAME_REJECTED, REJECT_MALFORMED))
            return
        # A client that already read an edited configuration must be told to come back.
        self._check_config()
        if self.draining:
            await self._send(connection, self._reply(FRAME_REJECTED, REJECT_DRAINING))
            return
        await self._send(connection, self._reply(FRAME_ACCEPTED))
        self.sessions += 1
        _LOG.info(
            "daemon_session_opened kind=%s sessions=%s peer=%s",
            kind,
            self.sessions,
            connection.peer_pid,
        )
        try:
            if kind == FRAME_KIND_DESKTOP:
                await self._serve_desktop_session(connection)
            else:
                await self._serve_session(connection)
        finally:
            self.sessions -= 1
            self.last_activity = time.monotonic()
            _LOG.info("daemon_session_closed sessions=%s", self.sessions)

    async def _serve_session(self, connection: Connection) -> None:
        import mcp.types as types
        from mcp.shared.message import SessionMessage

        await self._ready.wait()
        server = self._server
        if server is None or self.draining:
            return
        inbound_send, read_stream = anyio.create_memory_object_stream[
            SessionMessage | Exception
        ](0)
        write_stream, outbound_receive = anyio.create_memory_object_stream[SessionMessage](0)

        async def inbound() -> None:
            async with inbound_send:
                while True:
                    try:
                        line = await read_line(connection.reader, MESSAGE_MAX_BYTES)
                    except FrameTooLargeError:
                        _LOG.warning("daemon_message_too_large limit=%s", MESSAGE_MAX_BYTES)
                        return
                    except (ConnectionError, OSError):
                        return
                    if line is None:
                        return
                    try:
                        message = types.JSONRPCMessage.model_validate_json(line)
                    except Exception as exc:  # noqa: BLE001 -- the session answers it.
                        await inbound_send.send(exc)
                        continue
                    await inbound_send.send(SessionMessage(message))

        async def outbound() -> None:
            async with outbound_receive:
                async for item in outbound_receive:
                    payload = item.message.model_dump_json(by_alias=True, exclude_none=True)
                    data = payload.encode("utf-8") + b"\n"
                    if len(data) > MESSAGE_MAX_BYTES:
                        replacement = _oversized_reply(item.message)
                        if replacement is None:
                            continue
                        data = replacement
                    connection.writer.write(data)
                    await connection.writer.drain()

        with anyio.CancelScope() as scope:
            self._session_scopes.add(scope)
            try:
                async with anyio.create_task_group() as group:
                    group.start_soon(inbound)
                    group.start_soon(outbound)
                    await server.run_session(read_stream, write_stream)
                    group.cancel_scope.cancel()
            except* (ConnectionError, OSError, anyio.BrokenResourceError):
                _LOG.info("daemon_session_transport_closed")
            finally:
                self._session_scopes.discard(scope)

    def _run_desktop_search_sync(self, **kwargs: Any) -> dict[str, Any]:
        if self._desktop_search is not None:
            return self._desktop_search(**kwargs)
        from search_command import execute_search_payload

        return execute_search_payload(**kwargs)

    async def _write_desktop_json(
        self,
        connection: Connection,
        write_lock: asyncio.Lock,
        payload: Mapping[str, Any],
    ) -> None:
        encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        async with write_lock:
            connection.writer.write(encoded + b"\n")
            await connection.writer.drain()

    async def _run_desktop_search_request(
        self,
        *,
        connection: Connection,
        write_lock: asyncio.Lock,
        request_limiter: anyio.CapacityLimiter,
        active_scopes: dict[str, anyio.CancelScope],
        request_key: str,
        request_id: Any,
        params: dict[str, Any],
        scope: anyio.CancelScope,
    ) -> None:
        self._check_config()
        response: dict[str, Any] | None = None
        try:
            with scope:
                async with request_limiter:
                    self.in_flight += 1
                    try:
                        payload = await anyio.to_thread.run_sync(
                            functools.partial(
                                self._run_desktop_search_sync,
                                **params,
                                environ=self._environ,
                            ),
                            limiter=self._limiter,
                        )
                        response = _desktop_jsonrpc_result(request_id, payload)
                    except ValueError:
                        response = _desktop_jsonrpc_error(
                            request_id,
                            JSONRPC_ERROR_INVALID_PARAMS,
                            "Invalid search parameters.",
                        )
                    except Exception as exc:  # noqa: BLE001 -- return sanitized server error.
                        _LOG.warning("daemon_desktop_search_failed error=%s", type(exc).__name__)
                        response = _desktop_jsonrpc_error(
                            request_id, JSONRPC_ERROR_SERVER, "Cortex search failed."
                        )
                    finally:
                        self.in_flight -= 1
                        self.last_activity = time.monotonic()
        finally:
            active_scopes.pop(request_key, None)
        if scope.cancelled_caught or response is None:
            return
        await self._write_desktop_json(connection, write_lock, response)

    async def _handle_desktop_message(
        self,
        *,
        line: bytes,
        connection: Connection,
        write_lock: asyncio.Lock,
        group: Any,
        request_limiter: anyio.CapacityLimiter,
        active_scopes: dict[str, anyio.CancelScope],
    ) -> None:
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            await self._write_desktop_json(
                connection,
                write_lock,
                _desktop_jsonrpc_error(None, JSONRPC_ERROR_PARSE, "Malformed JSON-RPC message."),
            )
            return
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != JSONRPC_VERSION
            or not isinstance(message.get("method"), str)
        ):
            await self._write_desktop_json(
                connection,
                write_lock,
                _desktop_jsonrpc_error(
                    message.get("id") if isinstance(message, dict) else None,
                    JSONRPC_ERROR_INVALID_REQUEST,
                    "Invalid JSON-RPC request.",
                ),
            )
            return
        method = message["method"]
        if method == DESKTOP_NOTIFICATION_CANCELLED:
            params = message.get("params")
            if isinstance(params, dict):
                target_key = _desktop_request_key(params.get("requestId"))
                if target_key is not None and target_key in active_scopes:
                    active_scopes[target_key].cancel()
            return
        request_id = message.get("id")
        request_key = _desktop_request_key(request_id)
        if request_key is None:
            await self._write_desktop_json(
                connection,
                write_lock,
                _desktop_jsonrpc_error(
                    None, JSONRPC_ERROR_INVALID_REQUEST, "Missing or invalid request id."
                ),
            )
            return
        if method != DESKTOP_METHOD_SEARCH:
            await self._write_desktop_json(
                connection,
                write_lock,
                _desktop_jsonrpc_error(
                    request_id, JSONRPC_ERROR_METHOD_NOT_FOUND, "Method not found."
                ),
            )
            return
        try:
            parsed = _parse_desktop_search_params(message.get("params"))
        except ValueError:
            await self._write_desktop_json(
                connection,
                write_lock,
                _desktop_jsonrpc_error(
                    request_id, JSONRPC_ERROR_INVALID_PARAMS, "Invalid search parameters."
                ),
            )
            return
        if request_key in active_scopes:
            await self._write_desktop_json(
                connection,
                write_lock,
                _desktop_jsonrpc_error(
                    request_id, JSONRPC_ERROR_INVALID_REQUEST, "Duplicate active request id."
                ),
            )
            return
        scope = anyio.CancelScope()
        active_scopes[request_key] = scope
        group.start_soon(
            functools.partial(
                self._run_desktop_search_request,
                connection=connection,
                write_lock=write_lock,
                request_limiter=request_limiter,
                active_scopes=active_scopes,
                request_key=request_key,
                request_id=request_id,
                params=parsed,
                scope=scope,
            )
        )

    async def _serve_desktop_session(self, connection: Connection) -> None:
        await self._ready.wait()
        if self._server is None or self.draining:
            return
        write_lock = asyncio.Lock()
        request_limiter = anyio.CapacityLimiter(DESKTOP_MAX_CONCURRENT_REQUESTS)
        active_scopes: dict[str, anyio.CancelScope] = {}

        async def reader_loop(group: Any) -> None:
            while True:
                try:
                    line = await read_line(connection.reader, MESSAGE_MAX_BYTES)
                except FrameTooLargeError:
                    _LOG.warning("daemon_message_too_large limit=%s", MESSAGE_MAX_BYTES)
                    group.cancel_scope.cancel()
                    return
                except (ConnectionError, OSError):
                    group.cancel_scope.cancel()
                    return
                if line is None:
                    return
                await self._handle_desktop_message(
                    line=line,
                    connection=connection,
                    write_lock=write_lock,
                    group=group,
                    request_limiter=request_limiter,
                    active_scopes=active_scopes,
                )

        with anyio.CancelScope() as scope:
            self._session_scopes.add(scope)
            try:
                async with anyio.create_task_group() as group:
                    await reader_loop(group)
            except* (ConnectionError, OSError, anyio.BrokenResourceError):
                _LOG.info("daemon_desktop_transport_closed")
            finally:
                self._session_scopes.discard(scope)

    # -- Main loop ---------------------------------------------------------------

    def _idle_expired(self) -> bool:
        return (
            self.idle_timeout_seconds > 0
            and self.sessions == 0
            and self.in_flight == 0
            and time.monotonic() - self.last_activity >= self.idle_timeout_seconds
        )

    async def _drain(self, listener: Listener) -> None:
        await listener.aclose()
        now = time.monotonic()
        deadline = now + DRAIN_TIMEOUT_SECONDS
        sync_deadline = now + SYNC_DRAIN_TIMEOUT_SECONDS
        while self.in_flight > 0 and (
            time.monotonic() < deadline
            or (self.sync_lock.locked() and time.monotonic() < sync_deadline)
        ):
            await asyncio.sleep(MONITOR_INTERVAL_SECONDS)
        if self.in_flight > 0 and self.sync_lock.locked():
            _LOG.warning("daemon_drain_sync_timeout timeout_s=%s", SYNC_DRAIN_TIMEOUT_SECONDS)
        for scope in list(self._session_scopes):
            scope.cancel()
        pending = list(listener.connections)
        if pending:
            await asyncio.wait(pending, timeout=HANDSHAKE_TIMEOUT_SECONDS)

    def _check_monitor_tick(self, last_tick: float) -> float:
        """Detect host sleep/wake jumps, trigger config check, and drain when idle."""
        now = time.monotonic()
        gap = now - last_tick
        if gap >= WAKE_GAP_THRESHOLD_SECONDS:
            _LOG.info("daemon_wake_detected sleep_gap_s=%.1f sessions=%d", gap, self.sessions)
            if self.sessions > 0:
                self.last_activity = now
            self._check_config()
        if self._idle_expired():
            self.request_drain("idle")
        elif now - self._config_checked >= CONFIG_POLL_INTERVAL_SECONDS:
            self._check_config()
        return now

    async def main(self) -> int:
        """Serve until a drain is requested; return the process exit code."""
        listener = Listener(
            self.address,
            self.handle,
            functools.partial(self.request_drain, "endpoint_lost"),
        )
        try:
            await listener.start()
        except EndpointForeignError:
            _LOG.error("daemon_endpoint_foreign endpoint=%s", self.address)
            return DAEMON_EXIT_ENDPOINT_FOREIGN
        _LOG.info(
            "daemon_started pid=%s version=%s endpoint=%s idle_timeout_s=%s",
            os.getpid(),
            __version__,
            self.address,
            self.idle_timeout_seconds,
        )
        preparation = asyncio.create_task(self._prepare_in_background())
        last_tick = time.monotonic()
        while not self._stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), MONITOR_INTERVAL_SECONDS)
            last_tick = self._check_monitor_tick(last_tick)
        await self._drain(listener)
        if not preparation.done():
            # The interpreter cannot interrupt an import in a thread; let it end.
            with contextlib.suppress(Exception):
                await preparation
        _LOG.info("daemon_stopped reason=%s", self.stop_reason)
        return EXIT_OK


def run_daemon(environ: Mapping[str, str] | None = None) -> int:
    """Run the daemon in the foreground until it drains; the relay starts it detached."""
    values = dict(os.environ if environ is None else environ)
    try:
        from cortex_logging import configure_logging

        configure_logging()
        user_config = load_user_config(environ=values)
    except CortexConfigError as exc:
        _LOG.error("daemon_start_refused reason=invalid_configuration")
        sys.stderr.write(f"Cortex daemon error: {exc}\n")
        return EXIT_INVALID_INPUT
    paths = DaemonPaths.from_environ(values)
    paths.directory.mkdir(parents=True, exist_ok=True)
    lock = filelock.FileLock(paths.lock, timeout=0)
    try:
        lock.acquire(timeout=0)
    except filelock.Timeout:
        _LOG.info("daemon_already_running lock=%s", paths.lock)
        return EXIT_OK
    try:
        token = write_token(paths)
        runtime = DaemonRuntime(
            environ=values,
            address=daemon_address(values),
            token=token,
            idle_timeout_seconds=user_config.server_idle_timeout_seconds,
            config_path=user_config_path(values),
        )
        code = asyncio.run(runtime.main())
        with contextlib.suppress(OSError):
            if paths.token.read_text(encoding="ascii").strip() == token:
                paths.token.unlink()
        return code
    finally:
        lock.release()


__all__ = ["DaemonRuntime", "run_daemon"]
