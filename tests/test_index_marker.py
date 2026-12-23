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
"""A shared client is reopened once per real write of another process."""

from __future__ import annotations

import contextlib
import sqlite3
import sys
import threading
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import filelock
import pytest

import chroma_client
import indexer
import write_lock
from lexical_index import read_only_uri
from tests.test_index_safety import _run_peer, _vector

_PEER_SCRIPT = """
import hashlib, sys
import chromadb, numpy as np
from chromadb.config import Settings

def vector(text):
    digest = hashlib.sha256(text.encode()).digest()[:16]
    return np.frombuffer(digest, dtype=np.uint8).astype(np.float32) / 255.0

mode, path, name = sys.argv[1], sys.argv[2], sys.argv[3]
client = chromadb.PersistentClient(path=path, settings=Settings(anonymized_telemetry=False))
collection = client.get_collection("shared", embedding_function=None)
if mode == "add":
    collection.upsert(ids=[name], embeddings=[vector(name)], documents=[name])
else:
    collection.query(query_embeddings=[vector(name)], n_results=1)
client.close()
"""


def _upsert(client: Any, name: str) -> None:
    client.get_collection("shared", embedding_function=None).upsert(
        ids=[name], embeddings=[_vector(name)], documents=[name]
    )


def _nearest(client: Any, name: str) -> list[str]:
    collection = client.get_collection("shared", embedding_function=None)
    found = collection.query(query_embeddings=[_vector(name)], n_results=1)
    return list(found["ids"][0])


class _Shared:
    """The per-client server's shared index over a real database and a real peer."""

    def __init__(self, tmp_path: Path) -> None:
        self.chroma = tmp_path / "chroma"
        self.lock_path = str(tmp_path / "write.lock")
        self.script = tmp_path / "peer.py"
        self.script.write_text(_PEER_SCRIPT, encoding="utf-8")
        self.after_open: list[str] = []
        self.open_failures = 0

    @property
    def index(self) -> Any:
        provider = indexer._client_provider
        return getattr(provider, "__self__")

    def peer(self, mode: str, name: str) -> None:
        _run_peer(self.script, mode, str(self.chroma), name)


@pytest.fixture
def shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restored_mcp_tools: None
) -> Iterator[_Shared]:
    import server

    setup = _Shared(tmp_path)
    real_factory = chroma_client.create_persistent_client
    seed = real_factory(setup.chroma)
    seed.create_collection("shared", embedding_function=None)
    _upsert(seed, "a0")
    seed.close()

    def factory(path: Any) -> Any:
        if setup.open_failures:
            setup.open_failures -= 1
            raise OSError("reopen failed")
        client = real_factory(path)
        while setup.after_open:
            setup.peer("add", setup.after_open.pop())
        return client

    for name in (
        "_client_provider",
        "_lexical_provider",
        "_before_write_provider",
        "_after_write_provider",
    ):
        monkeypatch.setattr(indexer, name, None)
    monkeypatch.setattr("config.CHROMA_PATH", str(setup.chroma))
    monkeypatch.setattr("config.CORTEX_WRITE_LOCK_PATH", setup.lock_path)
    monkeypatch.setattr("chroma_client.create_persistent_client", factory)
    monkeypatch.setattr(write_lock, "CORTEX_WRITE_LOCK_PATH", setup.lock_path)
    monkeypatch.setattr(write_lock, "_LOCK", filelock.FileLock(setup.lock_path))
    monkeypatch.setattr(write_lock, "CORTEX_WRITE_LOCK_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(indexer, "CHROMA_PATH", str(setup.chroma))
    monkeypatch.setattr(indexer, "LEGACY_CHROMA_PATH", str(setup.chroma))
    monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", False)
    monkeypatch.setattr(indexer, "_should_sync_ingestion_documents", lambda _sec: False)
    server.share_reopening_index()
    yield setup
    setup.index._close()


def _fake_run(monkeypatch: pytest.MonkeyPatch, *, chroma: str = "ok", fails: bool = False) -> None:
    """Replace the sync itself: one passage written through the shared client."""

    def run(*_args: Any, **_kwargs: Any) -> Any:
        _upsert(indexer.get_client(), "own")
        if fails:
            raise RuntimeError("run failed")
        return SimpleNamespace(indexes=SimpleNamespace(chroma=chroma))

    monkeypatch.setattr(indexer, "_sync_locked_report", run)


@contextlib.contextmanager
def _exclusive_transaction(chroma: Path) -> Iterator[sqlite3.Connection]:
    database = chroma / "chroma.sqlite3"
    with closing(
        sqlite3.connect(database, isolation_level=None, check_same_thread=False)
    ) as holder:
        holder.execute("BEGIN EXCLUSIVE")
        yield holder
        if holder.in_transaction:
            holder.execute("ROLLBACK")


def test_only_a_write_of_another_process_reopens_the_client(shared: _Shared) -> None:
    index = shared.index
    first = index.client()
    assert _nearest(first, "a0") == ["a0"]

    shared.peer("query", "a0")
    assert index.client() is first
    assert index.reopen_count == 0

    shared.peer("add", "b1")
    second = index.client()
    assert index.client() is second
    assert index.reopen_count == 1
    assert _nearest(second, "b1") == ["b1"]


def test_a_locked_database_keeps_the_client_until_it_can_be_read(shared: _Shared) -> None:
    index = shared.index
    first = index.client()
    shared.peer("add", "b1")

    with _exclusive_transaction(shared.chroma):
        # Chroma waits for a locked database: a reopen now must fail, not hang.
        shared.open_failures = 1
        assert index.client() is first
        assert index.reopen_count == 0
    shared.open_failures = 0

    assert index.client() is not first
    assert index.reopen_count == 1


def test_a_write_during_a_refused_sync_is_still_seen(shared: _Shared) -> None:
    index = shared.index
    assert _nearest(index.client(), "a0") == ["a0"]

    with filelock.FileLock(shared.lock_path):
        shared.peer("add", "b1")
        with pytest.raises(write_lock.CortexWriteLockedError):
            indexer.sync_report(verbose=False)

    assert _nearest(index.client(), "b1") == ["b1"]
    assert index.reopen_count == 1


def test_our_own_sync_needs_no_reopen_and_later_writes_are_seen(
    shared: _Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = shared.index
    first = index.client()
    _fake_run(monkeypatch)

    indexer.sync_report(verbose=False)

    assert _nearest(index.client(), "own") == ["own"]
    assert index.client() is first
    assert index.reopen_count == 0
    shared.peer("add", "b1")
    assert _nearest(index.client(), "b1") == ["b1"]
    assert index.reopen_count == 1


@pytest.mark.parametrize("outcome", ["raises", "failed"])
def test_a_run_that_cannot_be_trusted_reopens_once(
    shared: _Shared, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    index = shared.index
    index.client()
    _fake_run(monkeypatch, chroma="failed", fails=outcome == "raises")

    with pytest.raises(RuntimeError) if outcome == "raises" else contextlib.nullcontext():
        indexer.sync_report(verbose=False)

    second = index.client()
    assert index.client() is second
    assert index.reopen_count == 1


def test_an_unreadable_marker_reopens_before_our_write(
    shared: _Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = shared.index
    first = index.client()
    monkeypatch.setattr(index, "_read_marker", lambda _wait: None)

    index.begin_write()

    assert index.client() is not first
    assert index.reopen_count == 1
    index.end_write(True)


def test_a_write_waits_for_a_database_that_is_briefly_locked(shared: _Shared) -> None:
    index = shared.index
    first = index.client()

    with _exclusive_transaction(shared.chroma) as holder:
        release = threading.Timer(0.5, holder.execute, ("ROLLBACK",))
        release.start()
        index.begin_write()
        release.join(10)

    assert index.client() is first
    assert index.reopen_count == 0
    index.end_write(True)


def test_a_failed_reopen_before_a_write_leaves_nothing_behind(
    shared: _Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = shared.index
    index.client()
    shared.peer("add", "b1")
    _fake_run(monkeypatch)
    shared.open_failures = 1

    with pytest.raises(OSError, match="reopen failed"):
        indexer.sync_report(verbose=False)

    with filelock.FileLock(shared.lock_path, timeout=0):
        pass
    # The query loads the vectors: a later write is then seen only after a reopen.
    assert _nearest(index.client(), "b1") == ["b1"]
    shared.peer("add", "b2")
    assert _nearest(index.client(), "b2") == ["b2"]
    assert index.reopen_count == 1


def test_a_write_that_lands_while_the_client_opens_is_seen(shared: _Shared) -> None:
    index = shared.index
    shared.after_open.append("b1")
    first = index.client()

    second = index.client()

    assert second is not first
    assert index.reopen_count == 1
    assert _nearest(second, "b1") == ["b1"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows network paths")
def test_a_network_path_is_a_uri_that_sqlite_accepts() -> None:
    uri = read_only_uri(Path(r"\\127.0.0.1\no-such-share\x.db"))

    with pytest.raises(sqlite3.OperationalError, match="unable to open"):
        sqlite3.connect(uri, uri=True)
