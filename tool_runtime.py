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
"""How the MCP tools run, in a per-client server and in the shared service.

No tool runs on the event loop. The tools that use the index run one at a time and
hold the shared client while they do. An index update is owned by one thread of its
own, so that neither a cancelled request nor the end of the loop frees anything while
the thread still writes.

The shared service imports this module before its endpoint is taken: nothing here may
import the configuration, the index or chromadb at the top.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Final

import anyio

from daemon_contract import COMPUTE_CONCURRENCY

_LOG = logging.getLogger("cortex.tools")

SYNC_ANSWER_SECONDS: Final = 40.0
"""Longest wait of one cortex_sync call: AI tools give up a request after 60 s."""
SYNC_ANSWER_KEPT_SECONDS: Final = 600.0
"""How long the answer of a run that nobody was waiting for is kept."""

_SYNC_TOOL_NAME: Final = "cortex_sync"
# These tools never use the shared client: each runs one at a time, beside the reads.
_APART_TOOL_NAMES: Final = ("cortex_freshness", "cortex_list_sections")
_LOCKED: Final = "locked"
_FAILED: Final = "failed"

ProgressCallback = Callable[[int, int], None]
Hook = Callable[[], None]


@dataclass(frozen=True)
class UpdateRequest:
    """One checked cortex_sync call."""

    section: str | None
    scope: str | None
    """What the update covers; None is everything."""
    label: str


@dataclass(frozen=True)
class UpdateTool:
    """What the server gives the runtime to run and word an index update."""

    prepare: Callable[[str | None], UpdateRequest | str]
    """Check the section name; a string is the answer of a call that starts nothing."""
    run: Callable[[UpdateRequest, ProgressCallback], tuple[str, str]]
    """Run the update and return its status and its answer."""
    unexpected: Callable[[UpdateRequest], str]
    still_running: Callable[[UpdateRequest, int | None], str]
    not_started: Callable[[], str]
    joined_line: Callable[[], str]


class _Run:
    """One update run and the calls that wait for it."""

    def __init__(self, request: UpdateRequest) -> None:
        self.request = request
        self.done = False
        self.status = _FAILED
        self.text = ""
        # Calls that will take the answer of this run.
        self.receivers = 0
        self.delivered = False
        self.waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = []
        self.checked: int | None = None
        self._before_section = 0
        self._last = 0

    def covers(self, scope: str | None) -> bool:
        return self.request.scope is None or self.request.scope == scope

    def progress(self, current: int, _total: int) -> None:
        # The counter restarts at each section: the sections are added up.
        if current < self._last:
            self._before_section += self._last
        self._last = current
        self.checked = self._before_section + current


def _wake(future: asyncio.Future[None]) -> None:
    if not future.done():
        future.set_result(None)


class ToolRuntime:
    """The read slot, the current update run and the hooks of one process."""

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        before_call: Hook | None = None,
        call_started: Hook | None = None,
        call_ended: Hook | None = None,
    ) -> None:
        self.index: Any = None
        self.updates: UpdateTool | None = None
        self.slot = anyio.CapacityLimiter(COMPUTE_CONCURRENCY)
        self._apart = {name: anyio.CapacityLimiter(1) for name in _APART_TOOL_NAMES}
        self._environ = environ
        self._before_call = before_call
        self._call_started = call_started
        self._call_ended = call_ended
        # A call arrives on the event loop, a run ends in its own thread.
        self._lock = threading.Lock()
        self._calls = 0
        self._run: _Run | None = None
        # scope -> (expiry, answer) of the runs that nobody was waiting for
        self._kept: dict[str | None, tuple[float, str]] = {}

    @property
    def in_flight(self) -> int:
        """Return the calls in progress, plus a run that no call is waiting for."""
        with self._lock:
            unattended = self._run is not None and self._run.receivers == 0
            return self._calls + (1 if unattended else 0)

    @property
    def update_running(self) -> bool:
        return self._run is not None

    # -- Calls -------------------------------------------------------------------

    @contextmanager
    def _call(self) -> Iterator[None]:
        if self._before_call is not None:
            self._before_call()
        with self._lock:
            self._calls += 1
        try:
            if self._call_started is not None:
                self._call_started()
            yield
        finally:
            with self._lock:
                self._calls -= 1
            if self._call_ended is not None:
                self._call_ended()

    @contextmanager
    def reading(self) -> Iterator[None]:
        """Keep the shared client from being replaced; without an index, do nothing."""
        if self.index is None:
            yield
            return
        with self.index.reading():
            yield

    def run_reading(self, call: Callable[[], Any]) -> Any:
        """Run one read in this worker thread; never call this on the event loop."""
        with self.reading():
            return call()

    async def read(self, call: Callable[[], Any]) -> Any:
        """Run a call that uses the index: a worker thread, the slot, the client."""
        with self._call():
            return await anyio.to_thread.run_sync(self.run_reading, call, limiter=self.slot)

    async def apart(self, name: str, call: Callable[[], Any]) -> Any:
        """Run a call that does not use the shared client, outside the read slot."""
        with self._call():
            return await anyio.to_thread.run_sync(call, limiter=self._apart[name])

    # -- Index update ------------------------------------------------------------

    async def update(self, section: str | None) -> str:
        """Answer one cortex_sync call within SYNC_ANSWER_SECONDS."""
        updates = self.updates
        assert updates is not None
        with self._call():
            deadline = time.monotonic() + SYNC_ANSWER_SECONDS
            prepared = await anyio.to_thread.run_sync(updates.prepare, section)
            if isinstance(prepared, str):
                return prepared
            return await self._follow(updates, prepared, deadline)

    async def _follow(self, updates: UpdateTool, request: UpdateRequest, deadline: float) -> str:
        loop = asyncio.get_running_loop()
        waited = False
        while True:
            future: asyncio.Future[None] = loop.create_future()
            with self._lock:
                run, started = self._run, False
                if run is None:
                    kept = self._take_kept(request.scope)
                    if kept is not None:
                        return f"{kept}\n\n{updates.joined_line()}"
                    if waited and time.monotonic() >= deadline:
                        break
                    run, started = self._start(updates, request), True
                receiving = run.covers(request.scope)
                run.waiters.append((loop, future))
                if receiving:
                    run.receivers += 1
            try:
                # asyncio.wait does not cancel the future when the request is cancelled.
                await asyncio.wait({future}, timeout=max(deadline - time.monotonic(), 0.0))
                if receiving:
                    with self._lock:
                        done = run.done
                        run.delivered = run.delivered or done
                    if not done:
                        return updates.still_running(run.request, run.checked)
                    if started or run.status == _LOCKED:
                        return run.text
                    return f"{run.text}\n\n{updates.joined_line()}"
                if not run.done:
                    break
            finally:
                if receiving:
                    with self._lock:
                        run.receivers -= 1
                        if run.done and run.receivers == 0 and not run.delivered:
                            self._keep(run)
            waited = True
        self._record_refused()
        return updates.not_started()

    def _start(self, updates: UpdateTool, request: UpdateRequest) -> _Run:
        """Start the thread of a new run; the caller holds the lock."""
        run = _Run(request)
        # The new run will say more than an older answer of the same scope.
        if request.scope is None:
            self._kept.clear()
        else:
            self._kept.pop(request.scope, None)
        thread = threading.Thread(
            target=self._run_update, args=(updates, run), name="cortex-sync", daemon=False
        )
        thread.start()
        self._run = run
        return run

    def _run_update(self, updates: UpdateTool, run: _Run) -> None:
        answer: tuple[str, str] | None = None
        try:
            answer = updates.run(run.request, run.progress)
        except Exception:  # noqa: BLE001 -- a waiting call must always get an answer.
            _LOG.exception("update_run_failed")
        finally:
            self._end_run(run, answer or (_FAILED, updates.unexpected(run.request)))

    def _end_run(self, run: _Run, answer: tuple[str, str]) -> None:
        # The hook comes first: a monitor must never see no run and an old activity.
        try:
            if self._call_ended is not None:
                self._call_ended()
        finally:
            with self._lock:
                run.status, run.text = answer
                run.done = True
                self._run = None
                if run.receivers == 0:
                    self._keep(run)
                waiters = list(run.waiters)
            for loop, future in waiters:
                # The loop can be gone: then nobody waits any more.
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(_wake, future)

    def _keep(self, run: _Run) -> None:
        if run.status != _LOCKED:
            expiry = time.monotonic() + SYNC_ANSWER_KEPT_SECONDS
            self._kept[run.request.scope] = (expiry, run.text)

    def _take_kept(self, scope: str | None) -> str | None:
        """Give, once, the kept answer that covers ``scope``."""
        now = time.monotonic()
        for key in (scope, None):
            kept = self._kept.pop(key, None)
            if kept is not None and kept[0] > now:
                return kept[1]
        return None

    def _record_refused(self) -> None:
        _LOG.info("sync_refused reason=sync_running")
        from usage_metrics import record_sync_event

        record_sync_event(
            surface="mcp",
            status=_LOCKED,
            latency_ms=0.0,
            published_files=0,
            removed_files=0,
            added_chunks=0,
            error_count=0,
            environ=self._environ,
        )


_current: ToolRuntime | None = None


def _wrap(name: str, original: Callable[..., Any]) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(original)
    async def run(**arguments: Any) -> Any:
        # Looked up at each call: installing again moves every tool to the new runtime.
        runtime = _current
        assert runtime is not None
        if name == _SYNC_TOOL_NAME:
            return await runtime.update(arguments.get("section"))
        call = functools.partial(original, **arguments)
        if name in _APART_TOOL_NAMES:
            return await runtime.apart(name, call)
        return await runtime.read(call)

    return run


def install(mcp: Any, runtime: ToolRuntime) -> None:
    """Make ``runtime`` the one of this process and take every plain tool off the loop."""
    global _current
    _current = runtime
    for tool in mcp._tool_manager.list_tools():
        if not tool.is_async:
            tool.fn = _wrap(tool.name, tool.fn)
            tool.is_async = True


__all__ = [
    "SYNC_ANSWER_KEPT_SECONDS",
    "SYNC_ANSWER_SECONDS",
    "ToolRuntime",
    "UpdateRequest",
    "UpdateTool",
    "install",
]
