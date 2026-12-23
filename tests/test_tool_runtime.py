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
"""Tools run off the event loop, one update at a time, owned by its own thread."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import filelock
import pytest
from chromadb.errors import NotFoundError
from mcp import ClientSession
from mcp.server.fastmcp import FastMCP

import daemon_server
import indexer
import server
import tool_runtime
import usage_metrics
import write_lock
from daemon_resources import SharedIndex
from daemon_server import DaemonRuntime
from sync_contract import SyncCounters, SyncIndexes, SyncIngestion, SyncReport, SyncScope
from tests.test_daemon import _log_write, _Runtime
from tests.test_stats_command import _isolated_env
from tool_runtime import ToolRuntime, UpdateRequest, UpdateTool
from write_lock import CortexWriteLockedError

_WAIT = 10.0


def _report(published: int = 1, status: str = "succeeded") -> SyncReport:
    return SyncReport(
        status=status,
        changed=published > 0,
        scope=SyncScope(
            requested_section=None,
            resolved_sections=(),
            index_whole_folder=False,
            included_ingestion_documents=False,
        ),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        counters=SyncCounters(
            published_files=published,
            added_chunks=published,
            deleted_chunks=0,
            removed_files=0,
            skipped_files=0,
            empty_files=0,
            errors=0,
        ),
        indexes=SyncIndexes(chroma="ok", lexical="ok"),
        errors=(),
        errors_truncated=False,
        recommendation="none",
    )


class _Updates:
    """A stubbed update tool: each run waits until the test releases it."""

    def __init__(self, *, status: str = "succeeded") -> None:
        self.status = status
        self.started: list[str | None] = []
        self.releases: list[threading.Event] = []
        self.progress_calls: list[tuple[int, int]] = []

    def run(self, request: UpdateRequest, progress: Callable[[int, int], None]) -> tuple[str, str]:
        release = threading.Event()
        self.releases.append(release)
        self.started.append(request.section)
        number = len(self.started)
        for current, total in self.progress_calls:
            progress(current, total)
        release.wait(_WAIT)
        return self.status, f"answer {number} for {request.section}"

    def tool(self) -> UpdateTool:
        return UpdateTool(
            prepare=lambda section: UpdateRequest(section, section, str(section)),
            run=self.run,
            unexpected=lambda _request: "unexpected",
            still_running=lambda _request, checked: f"still running {checked}",
            not_started=lambda: "not started",
            joined_line=lambda: "joined",
        )


def _runtime(updates: _Updates, **hooks: Any) -> ToolRuntime:
    runtime = ToolRuntime(**hooks)
    runtime.updates = updates.tool()
    return runtime


async def _until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + _WAIT
    while not condition():
        assert time.monotonic() < deadline, "condition never met"
        await asyncio.sleep(0.01)


def _wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + _WAIT
    while not condition():
        assert time.monotonic() < deadline, "condition never met"
        time.sleep(0.01)


# -- A session keeps answering during an update --------------------------------------


@pytest.mark.usefixtures("restored_mcp_tools")
async def test_ping_and_search_answer_while_an_update_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    entered = threading.Event()
    finished = threading.Event()

    def blocked_sync(**_kwargs: Any) -> SyncReport:
        entered.set()
        release.wait(5)
        finished.set()
        return _report()

    monkeypatch.delenv("CORTEX_DOCTOR_READ_ONLY", raising=False)
    monkeypatch.setattr(indexer, "sync_report", blocked_sync)
    monkeypatch.setattr(server, "search", lambda *_args, **_kwargs: [])
    runtime = ToolRuntime()
    runtime.updates = server.SYNC_UPDATES
    tool_runtime.install(server.mcp, runtime)
    to_server, server_reads = anyio.create_memory_object_stream[Any](10)
    server_writes, from_server = anyio.create_memory_object_stream[Any](10)
    serving = asyncio.create_task(server.run_session(server_reads, server_writes))

    async with ClientSession(from_server, to_server) as session:
        await asyncio.wait_for(session.initialize(), _WAIT)
        update = asyncio.create_task(session.call_tool("cortex_sync", {}))
        await _until(entered.is_set)
        await asyncio.wait_for(session.send_ping(), _WAIT)
        found = await asyncio.wait_for(
            session.call_tool("cortex_search", {"query": "question"}), _WAIT
        )
        answered_during_the_update = not finished.is_set()
        release.set()
        answer = await asyncio.wait_for(update, _WAIT)
    serving.cancel()

    assert answered_during_the_update
    assert found.isError is False
    assert "Index updated - all sections" in answer.content[0].model_dump()["text"]


# -- The read lock ---------------------------------------------------------------------


class _Client:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _stale_index(tmp_path: Path) -> tuple[SharedIndex, list[_Client]]:
    """Return an index whose client is behind the database on disk."""
    database = tmp_path / "chroma.sqlite3"
    _log_write(database)
    opened: list[_Client] = []

    def factory() -> _Client:
        opened.append(_Client())
        return opened[-1]

    index = SharedIndex(
        chroma_path=tmp_path, write_lock_path=str(tmp_path / "write.lock"), factory=factory
    )
    index.client()
    _log_write(database)
    return index, opened


def _thread(target: Callable[[], None]) -> threading.Thread:
    # A daemon thread: a deadlock must fail the test, not hang the run.
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


def test_a_write_waits_for_the_read_that_holds_the_client(tmp_path: Path) -> None:
    index, opened = _stale_index(tmp_path)
    writer_done = threading.Event()

    with index.reading():
        writer = _thread(lambda: (index.begin_write(), writer_done.set()))
        assert not writer_done.wait(0.5)
        assert not opened[0].closed
    writer.join(_WAIT)

    assert writer_done.is_set()
    assert opened[0].closed and index.reopen_count == 1


def test_a_read_asks_for_the_client_while_a_write_waits_for_it(tmp_path: Path) -> None:
    index, _opened = _stale_index(tmp_path)
    holding = threading.Event()
    writer_waits = threading.Event()
    done: list[str] = []

    def read() -> None:
        with index.reading():
            holding.set()
            writer_waits.wait(_WAIT)
            index.client()
        done.append("read")

    def write() -> None:
        holding.wait(_WAIT)
        index.begin_write()
        done.append("write")

    reader, writer = _thread(read), _thread(write)
    assert holding.wait(_WAIT)
    time.sleep(0.3)  # the writer now waits for the read
    writer_waits.set()
    reader.join(5)
    writer.join(5)

    assert done == ["read", "write"]


class _NewClient(_Client):
    """A client of an index that has no collection yet."""

    def get_collection(self, **_kwargs: Any) -> Any:
        raise NotFoundError("no collection")

    def get_or_create_collection(self, **_kwargs: Any) -> Any:
        return object()


def test_a_first_search_and_a_first_update_do_not_block_each_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = str(tmp_path / "write.lock")
    monkeypatch.setattr(write_lock, "CORTEX_WRITE_LOCK_PATH", lock_path)
    monkeypatch.setattr(write_lock, "_LOCK", filelock.FileLock(lock_path))
    index = SharedIndex(chroma_path=tmp_path, write_lock_path=lock_path, factory=_NewClient)
    for name in ("_before_write_provider", "_after_write_provider", "_lexical_provider"):
        monkeypatch.setattr(indexer, name, None)
    monkeypatch.setattr(indexer, "_client_provider", index.client)
    monkeypatch.setattr(indexer, "get_embedding_function", object)
    monkeypatch.setattr(indexer, "CHROMA_PATH", str(tmp_path / "chroma"))
    monkeypatch.setattr(indexer, "LEGACY_CHROMA_PATH", str(tmp_path / "chroma"))
    search_reads = threading.Event()
    update_holds_the_lock = threading.Event()
    outcomes: dict[str, str] = {}

    def first_search() -> None:
        with index.reading():
            search_reads.set()
            update_holds_the_lock.wait(_WAIT)
            try:
                indexer.get_collection()
            except CortexWriteLockedError as exc:
                outcomes["search"] = str(exc)

    def first_update() -> None:
        search_reads.wait(_WAIT)
        with write_lock.chroma_write_lock():
            update_holds_the_lock.set()
            index.begin_write()
            indexer.get_collection()
            index.end_write(True)
        outcomes["update"] = "done"

    threads = [_thread(first_search), _thread(first_update)]
    for thread in threads:
        thread.join(8)

    assert outcomes.get("update") == "done"
    assert "timeout after 1.0s" in outcomes["search"]


# -- The update run belongs to its thread ----------------------------------------------


def _daemon_runtime(tmp_path: Path) -> DaemonRuntime:
    config = tmp_path / "config.toml"
    config.write_text("schema_version = 1\n", encoding="utf-8")
    runtime = DaemonRuntime(
        environ={},
        address="unused",
        token="token",
        idle_timeout_seconds=0,
        config_path=config,
    )
    runtime._tools.updates = server.SYNC_UPDATES
    return runtime


class _LockedRun:
    """An update that holds the real write lock until the test releases it."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.lock_path = str(tmp_path / "write.lock")
        self.env = _isolated_env(tmp_path)
        self.release = threading.Event()
        self.entered = threading.Event()
        self.thread_errors: list[object] = []
        for name, value in self.env.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(write_lock, "CORTEX_WRITE_LOCK_PATH", self.lock_path)
        monkeypatch.setattr(write_lock, "_LOCK", filelock.FileLock(self.lock_path))
        monkeypatch.setattr(threading, "excepthook", self.thread_errors.append)
        monkeypatch.setattr(indexer, "sync_report", self._sync)

    def _sync(self, **_kwargs: Any) -> SyncReport:
        with write_lock.chroma_write_lock():
            self.entered.set()
            self.release.wait(_WAIT)
            return _report()

    def lock_is_free(self) -> bool:
        probe = filelock.FileLock(self.lock_path)
        try:
            probe.acquire(timeout=0)
        except filelock.Timeout:
            return False
        probe.release()
        return True

    def statuses(self) -> list[str]:
        return [record["status"] for record in usage_metrics.load_metrics(self.env).records]


def test_an_update_that_outlasts_the_call_keeps_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_runtime, "SYNC_ANSWER_SECONDS", 0.2)
    run = _LockedRun(tmp_path, monkeypatch)
    runtime = _daemon_runtime(tmp_path)

    async def call() -> str:
        return await runtime._tools.update(None)

    answer = asyncio.run(call())
    assert answer.startswith("## Index update still running - all sections")
    assert run.entered.wait(_WAIT)
    assert not run.lock_is_free()
    assert runtime.in_flight == 1
    assert runtime.status()["sync_running"] is True

    run.release.set()
    _wait_until(lambda: runtime.status()["sync_running"] is False)
    _wait_until(run.lock_is_free)
    assert runtime.in_flight == 0
    assert run.statuses() == ["succeeded"]
    assert run.thread_errors == []


def test_a_cancelled_call_leaves_the_update_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _LockedRun(tmp_path, monkeypatch)
    runtime = _daemon_runtime(tmp_path)
    seen: list[tuple[int, bool, bool]] = []

    async def call_then_cancel() -> None:
        task = asyncio.create_task(runtime._tools.update(None))
        await _until(run.entered.is_set)
        assert runtime.in_flight == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        seen.append((runtime.in_flight, runtime.status()["sync_running"], run.lock_is_free()))

    asyncio.run(call_then_cancel())
    run.release.set()
    _wait_until(lambda: runtime.status()["sync_running"] is False)
    _wait_until(run.lock_is_free)

    assert seen == [(1, True, False)]
    assert runtime.in_flight == 0
    assert run.statuses() == ["succeeded"]


@pytest.mark.parametrize("cancelled", [True, False])
def test_the_loop_can_close_during_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancelled: bool
) -> None:
    run = _LockedRun(tmp_path, monkeypatch)
    runtime = _daemon_runtime(tmp_path)
    loop = asyncio.new_event_loop()
    task = loop.create_task(runtime._tools.update(None))
    loop.run_until_complete(_until(run.entered.is_set))
    if cancelled:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            loop.run_until_complete(task)
    loop.close()

    assert not run.lock_is_free()
    assert runtime.status()["sync_running"] is True
    run.release.set()
    _wait_until(lambda: runtime.status()["sync_running"] is False)
    _wait_until(run.lock_is_free)
    for thread in threading.enumerate():
        if thread.name == "cortex-sync":
            thread.join(_WAIT)
    assert run.statuses() == ["succeeded"]
    assert run.thread_errors == []
    if not cancelled:
        task._log_destroy_pending = False  # type: ignore[attr-defined]  # never resumed on purpose


# -- Several calls ---------------------------------------------------------------------


async def test_a_second_call_waits_for_the_run_that_covers_it() -> None:
    updates = _Updates()
    runtime = _runtime(updates)

    first = asyncio.create_task(runtime.update(None))
    await _until(lambda: len(updates.started) == 1)
    second = asyncio.create_task(runtime.update("x"))
    await asyncio.sleep(0.3)
    assert updates.started == [None]
    assert not second.done()
    updates.releases[0].set()

    assert await asyncio.wait_for(first, _WAIT) == "answer 1 for None"
    assert await asyncio.wait_for(second, _WAIT) == "answer 1 for None\n\njoined"
    assert updates.started == [None]
    assert runtime.in_flight == 0


async def test_a_call_for_another_section_runs_its_own_update_afterwards() -> None:
    updates = _Updates()
    runtime = _runtime(updates)

    first = asyncio.create_task(runtime.update("x"))
    await _until(lambda: len(updates.started) == 1)
    second = asyncio.create_task(runtime.update("y"))
    await asyncio.sleep(0.3)
    assert updates.started == ["x"]
    assert not second.done()
    updates.releases[0].set()
    await _until(lambda: len(updates.started) == 2)
    updates.releases[1].set()

    assert await asyncio.wait_for(first, _WAIT) == "answer 1 for x"
    assert await asyncio.wait_for(second, _WAIT) == "answer 2 for y"


async def test_a_call_for_another_section_gives_up_when_the_time_is_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(usage_metrics, "record_sync_event", lambda **kw: events.append(kw))
    updates = _Updates()
    runtime = _runtime(updates, environ={"LOCALAPPDATA": "somewhere"})
    first = asyncio.create_task(runtime.update("x"))
    await _until(lambda: len(updates.started) == 1)

    monkeypatch.setattr(tool_runtime, "SYNC_ANSWER_SECONDS", 0.2)
    assert await asyncio.wait_for(runtime.update("y"), _WAIT) == "not started"

    assert updates.started == ["x"]
    assert [(event["status"], event["environ"]) for event in events] == [
        ("locked", {"LOCALAPPDATA": "somewhere"})
    ]
    updates.releases[0].set()
    await asyncio.wait_for(first, _WAIT)


async def test_the_answer_of_a_run_nobody_waited_for_is_given_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updates = _Updates()
    runtime = _runtime(updates)
    monkeypatch.setattr(tool_runtime, "SYNC_ANSWER_SECONDS", 0.2)
    assert await runtime.update(None) == "still running None"
    updates.releases[0].set()
    await _until(lambda: not runtime.update_running)

    assert await runtime.update("x") == "answer 1 for None\n\njoined"
    assert updates.started == [None]

    assert await runtime.update("x") == "still running None"
    assert updates.started == [None, "x"]
    updates.releases[1].set()


async def test_a_cancelled_call_does_not_lose_the_answer() -> None:
    updates = _Updates()
    runtime = _runtime(updates)
    call = asyncio.create_task(runtime.update("x"))
    await _until(lambda: len(updates.started) == 1)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    updates.releases[0].set()
    await _until(lambda: not runtime.update_running)

    assert await runtime.update("x") == "answer 1 for x\n\njoined"


@pytest.mark.parametrize(("setting", "status"), [("kept", "locked"), ("expired", "succeeded")])
async def test_a_locked_or_old_answer_is_not_given_again(
    monkeypatch: pytest.MonkeyPatch, setting: str, status: str
) -> None:
    if setting == "expired":
        monkeypatch.setattr(tool_runtime, "SYNC_ANSWER_KEPT_SECONDS", 0.0)
    updates = _Updates(status=status)
    runtime = _runtime(updates)
    monkeypatch.setattr(tool_runtime, "SYNC_ANSWER_SECONDS", 0.2)
    await runtime.update("x")
    updates.releases[0].set()
    await _until(lambda: not runtime.update_running)

    assert await runtime.update("x") == "still running None"
    assert len(updates.started) == 2
    updates.releases[1].set()


async def test_a_joined_call_to_a_locked_run_has_no_added_line() -> None:
    updates = _Updates(status="locked")
    runtime = _runtime(updates)
    first = asyncio.create_task(runtime.update(None))
    await _until(lambda: len(updates.started) == 1)
    second = asyncio.create_task(runtime.update(None))
    await asyncio.sleep(0.1)
    updates.releases[0].set()
    await asyncio.wait_for(first, _WAIT)

    assert await asyncio.wait_for(second, _WAIT) == "answer 1 for None"


async def test_the_files_checked_add_up_over_the_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updates = _Updates()
    updates.progress_calls = [(0, 3), (1, 3), (2, 3), (3, 3), (0, 2)]
    runtime = _runtime(updates)
    monkeypatch.setattr(tool_runtime, "SYNC_ANSWER_SECONDS", 0.3)

    assert await runtime.update(None) == "still running 3"
    updates.releases[0].set()


async def test_an_update_that_raises_still_answers() -> None:
    runtime = ToolRuntime()

    def fail(_request: UpdateRequest, _progress: Any) -> tuple[str, str]:
        raise RuntimeError("boom")

    updates = _Updates().tool()
    runtime.updates = UpdateTool(**{**updates.__dict__, "run": fail})

    assert await asyncio.wait_for(runtime.update(None), _WAIT) == "unexpected"
    assert not runtime.update_running


# -- Installing the tools ----------------------------------------------------------------


@pytest.mark.usefixtures("restored_mcp_tools")
async def test_a_second_install_moves_each_tool_to_the_new_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queries: list[str] = []
    used: list[ToolRuntime] = []
    real_read = ToolRuntime.read

    async def spy(self: ToolRuntime, call: Callable[[], Any]) -> Any:
        used.append(self)
        return await real_read(self, call)

    monkeypatch.setattr(ToolRuntime, "read", spy)
    for name in ("_client_provider", "_lexical_provider"):
        monkeypatch.setattr(indexer, name, None)
    for name in ("_before_write_provider", "_after_write_provider"):
        monkeypatch.setattr(indexer, name, None)
    monkeypatch.setattr(server, "search", lambda **kw: queries.append(kw["query"]) or [])
    server.share_reopening_index()
    first = tool_runtime._current
    server.share_reopening_index()
    second = tool_runtime._current
    search = server.mcp._tool_manager.get_tool("cortex_search")
    assert search is not None

    await search.fn(query="question")

    assert queries == ["question"]
    assert second is not first
    assert used == [second]


async def test_an_unnamed_tool_runs_as_a_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_runtime, "_current", None)
    mcp = FastMCP("test")
    seen: list[tuple[bool, bool]] = []
    held = threading.Lock()

    class _Index:
        def reading(self) -> threading.Lock:
            return held

    @mcp.tool()
    def cortex_read() -> str:
        in_worker = threading.current_thread() is not threading.main_thread()
        seen.append((in_worker, held.locked()))
        return "read"

    runtime = ToolRuntime()
    runtime.index = _Index()
    tool_runtime.install(mcp, runtime)
    tool = mcp._tool_manager.get_tool("cortex_read")
    assert tool is not None

    assert await tool.fn() == "read"
    assert seen == [(True, True)]


@pytest.mark.usefixtures("restored_mcp_tools")
async def test_a_search_answers_while_a_freshness_report_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    entered = threading.Event()

    def blocked_freshness(**_kwargs: Any) -> dict[str, Any]:
        entered.set()
        release.wait(_WAIT)
        return {}

    freshness = server.mcp._tool_manager.get_tool("cortex_freshness")
    search = server.mcp._tool_manager.get_tool("cortex_search")
    assert freshness is not None and search is not None
    monkeypatch.setattr(freshness, "fn", blocked_freshness)
    monkeypatch.setattr(server, "search", lambda **_kwargs: [])
    tool_runtime.install(server.mcp, ToolRuntime())
    report = asyncio.create_task(freshness.fn())
    await _until(entered.is_set)

    try:
        await asyncio.wait_for(asyncio.shield(search.fn(query="question")), 5)
    finally:
        release.set()
    await report


async def test_the_drain_waits_for_an_update_that_nobody_awaits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon_server, "DRAIN_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(daemon_server, "SYNC_DRAIN_TIMEOUT_SECONDS", _WAIT)
    monkeypatch.setattr(daemon_server, "MONITOR_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(tool_runtime, "SYNC_ANSWER_SECONDS", 0.05)
    updates = _Updates()
    async with _Runtime(tmp_path) as runtime:
        runtime.runtime._tools.updates = updates.tool()
        assert await runtime.runtime._tools.update(None) == "still running None"
        runtime.runtime.request_drain("stop")
        assert runtime.task is not None
        await asyncio.sleep(0.5)
        stopped_during_the_update = runtime.task.done()
        updates.releases[0].set()
        assert await asyncio.wait_for(runtime.task, _WAIT) == 0

    assert not stopped_during_the_update
