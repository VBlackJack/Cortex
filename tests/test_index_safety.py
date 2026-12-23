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
"""Indexed content survives what cannot be read, and stored vectors are reused."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import os
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import filelock
import numpy as np
import pytest
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings

import daemon_transport
import indexer
import source_walk
import sync_hash_aware
import tool_runtime
from chroma_client import create_persistent_client
from config import ROOT_SECTION
from confluence_writer.constants import EXIT_ERROR, EXIT_OK
from daemon_resources import SharedIndex
from freshness import FreshnessScope, cortex_freshness_report
from lexical_index import LexicalIndex
from source_walk import walk_source_files
from sync_contract import SyncError
from sync_hash_aware import _sync_section_locked, sync_file
from tests.test_daemon import _bare_runtime, _log_write, _Runtime
from tests.test_sync_hash_aware import Collection, _chunks

_SUFFIXES = frozenset({".md"})
_VECTOR_SIZE = 16
_WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions and pipes")
# The Everyone group, spelled so that the command does not depend on the locale.
_EVERYONE = "*S-1-1-0"


def _refuse_listing(monkeypatch: pytest.MonkeyPatch, *refused: Path) -> None:
    real_scandir = os.scandir
    denied = {os.path.normcase(folder) for folder in refused}

    def scandir(path: Any = ".") -> Any:
        if os.path.normcase(path) in denied:
            raise PermissionError(5, "Access is denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(source_walk.os, "scandir", scandir)


def _note(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(f"# {name}\n\n" + f"words about {name} " * 30, encoding="utf-8")
    return path


def _indexed_paths(collection: Collection) -> set[str]:
    return {row["metadata"]["path"] for row in collection.rows.values()}


# -- Unreadable folders ----------------------------------------------------------


class _Vault:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import chunker as chunker_module

        self.kb = tmp_path / "kb"
        self.locked = self.kb / "knowledge" / "locked"
        _note(self.locked, "kept.md")
        self.gone = _note(self.kb / "knowledge", "gone.md")
        _note(self.kb / "knowledge", "stays.md")
        self.collection = Collection()
        self.lexical_path = tmp_path / "lexical.db"
        chroma_path = str(tmp_path / "chroma_db")
        monkeypatch.setattr(chunker_module, "KB_PATH", str(self.kb))
        monkeypatch.setattr(indexer, "KB_PATH", str(self.kb))
        monkeypatch.setattr(indexer, "CHROMA_PATH", chroma_path)
        monkeypatch.setattr(indexer, "LEGACY_CHROMA_PATH", chroma_path)
        monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", False)
        monkeypatch.setattr(indexer, "INCLUDED_SECTIONS", frozenset({"knowledge"}))
        monkeypatch.setattr(indexer, "_should_sync_ingestion_documents", lambda _sec: False)
        monkeypatch.setattr(sync_hash_aware, "SECTION_ROOTS", {})
        monkeypatch.setattr(indexer, "get_client", object)
        monkeypatch.setattr(indexer, "get_collection", lambda _client=None: self.collection)
        monkeypatch.setattr("cortex_logging.configure_logging", lambda **_kwargs: None)

    def lexical_paths(self) -> set[str]:
        return {chunk_id.split("::", 1)[0] for chunk_id in LexicalIndex(self.lexical_path).ids()}


def test_content_under_an_unreadable_folder_stays_in_both_indexes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    vault = _Vault(tmp_path, monkeypatch)
    assert indexer.main(["--json"]) == EXIT_OK
    capsys.readouterr()
    _refuse_listing(monkeypatch, vault.locked)

    exit_code = indexer.main(["--json"])

    report = json.loads(capsys.readouterr().out)
    assert "knowledge/locked/kept.md" in _indexed_paths(vault.collection)
    assert "knowledge/locked/kept.md" in vault.lexical_paths()
    assert exit_code == EXIT_ERROR == 1
    assert (report["status"], report["recommendation"]) == ("partial", "check_sources")
    assert report["indexes"] == {"chroma": "ok", "lexical": "ok"}
    assert report["counters"]["errors"] == 1
    assert report["errors"] == [
        {"code": "folder_unreadable", "phase": "enumerate", "path": str(vault.locked)}
    ]


def test_a_file_deleted_next_to_an_unreadable_folder_still_leaves_the_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _Vault(tmp_path, monkeypatch)
    assert indexer.main(["--json"]) == EXIT_OK
    vault.gone.unlink()
    _refuse_listing(monkeypatch, vault.locked)

    indexer.main(["--json"])

    expected = {"knowledge/locked/kept.md", "knowledge/stays.md"}
    assert _indexed_paths(vault.collection) == expected
    assert vault.lexical_paths() == expected


def test_an_unreadable_base_folder_removes_nothing_of_its_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    (root / "knowledge").mkdir(parents=True)
    collection = Collection()
    collection.seed(_chunks(path="knowledge/note.md"))
    _refuse_listing(monkeypatch, root / "knowledge")

    stats = _sync_section_locked(collection, root, "knowledge")

    assert _indexed_paths(collection) == {"knowledge/note.md"}
    assert (stats["errors"], stats["removed_files"]) == (1, 0)


def test_an_excluded_unreadable_folder_is_not_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    _note(root / "knowledge", "note.md")
    archive = root / "knowledge" / "_archive"
    archive.mkdir()
    _refuse_listing(monkeypatch, archive)
    errors: list[SyncError] = []

    stats = _sync_section_locked(Collection(), root, "knowledge", errors=errors)

    assert stats["errors"] == 0
    assert errors == []


def test_an_entry_whose_type_cannot_be_read_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = _FakeEntry(tmp_path / "broken", error=PermissionError(5, "Access is denied"))
    good = _FakeEntry(tmp_path / "note.md", folder=False)
    _fake_listing(monkeypatch, {tmp_path: [broken, good]})

    walk = walk_source_files(tmp_path, _SUFFIXES)

    assert walk.files == [tmp_path / "note.md"]
    assert walk.unreadable == [tmp_path / "broken"]


class _FakeStat:
    def __init__(self, tag: int, attributes: int) -> None:
        self.st_reparse_tag = tag
        self.st_file_attributes = attributes
        self.st_size = 0
        self.st_mtime_ns = 0


class _FakeEntry:
    def __init__(
        self,
        path: Path,
        *,
        folder: bool = True,
        tag: int = 0,
        attributes: int = 0,
        error: OSError | None = None,
    ) -> None:
        self.path = str(path)
        self.name = path.name
        self._folder = folder
        self._status = _FakeStat(tag, attributes)
        self._error = error

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        if self._error is not None:
            raise self._error
        return self._folder

    def is_file(self) -> bool:
        return not self._folder

    def stat(self, *, follow_symlinks: bool = True) -> _FakeStat:
        return self._status


def _fake_listing(
    monkeypatch: pytest.MonkeyPatch, listings: dict[Path, list[_FakeEntry]]
) -> None:
    class Listing(Iterator[_FakeEntry]):
        def __init__(self, entries: list[_FakeEntry]) -> None:
            self._entries = iter(entries)

        def __next__(self) -> _FakeEntry:
            return next(self._entries)

        def __enter__(self) -> Listing:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def scandir(path: Any) -> Listing:
        if Path(path) not in listings:
            raise PermissionError(5, "Access is denied", str(path))
        return Listing(listings[Path(path)])

    monkeypatch.setattr(source_walk.os, "scandir", scandir)


def test_only_a_hidden_system_folder_may_refuse_listing_silently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import stat

    hidden_system = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
    mount_point = 0xA0000003
    entries = [
        _FakeEntry(tmp_path / "profile", tag=mount_point, attributes=hidden_system),
        _FakeEntry(tmp_path / "junction", tag=mount_point),
        _FakeEntry(tmp_path / "System Volume Information", attributes=hidden_system),
        _FakeEntry(tmp_path / "hidden_folder", attributes=stat.FILE_ATTRIBUTE_HIDDEN),
        _FakeEntry(tmp_path / "plain"),
    ]
    _fake_listing(monkeypatch, {tmp_path: entries})

    walk = walk_source_files(tmp_path, _SUFFIXES)

    assert sorted(path.name for path in walk.unreadable) == [
        "hidden_folder",
        "junction",
        "plain",
    ]


def _junction(link: Path, target: Path) -> None:
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        check=True,
        capture_output=True,
    )


@contextlib.contextmanager
def _listing_denied(*paths: Path) -> Iterator[None]:
    try:
        for path in paths:
            subprocess.run(
                ["icacls", str(path), "/deny", f"{_EVERYONE}:(RD)", "/L"],
                check=True,
                capture_output=True,
            )
        yield
    finally:
        for path in paths:
            subprocess.run(
                ["icacls", str(path), "/remove:d", _EVERYONE, "/L"],
                check=False,
                capture_output=True,
            )


@_WINDOWS_ONLY
def test_windows_protected_junction_is_skipped_and_a_refused_folder_is_reported(
    tmp_path: Path,
) -> None:
    base = tmp_path / "base"
    base.mkdir()
    target = tmp_path / "music"
    target.mkdir()
    profile = base / "My Music"
    _junction(profile, target)
    subprocess.run(["attrib", "+h", "+s", str(profile), "/L"], check=True, capture_output=True)
    ordinary = base / "ordinary"
    ordinary.mkdir()

    with _listing_denied(profile, ordinary):
        with pytest.raises(PermissionError):
            os.scandir(profile)
        walk = walk_source_files(base, _SUFFIXES)

    assert walk.unreadable == [ordinary]


@_WINDOWS_ONLY
@pytest.mark.parametrize("target", ["base/sub", "base"], ids=["holder", "parent"])
def test_junction_to_its_own_parent_does_not_loop(tmp_path: Path, target: str) -> None:
    # One junction per case: two siblings would make a regression branch without end.
    base = tmp_path / "base"
    note = _note(base / "sub", "note.md")
    _junction(base / "sub" / "back", tmp_path / target)

    walk = walk_source_files(base, _SUFFIXES)

    assert walk.files == [note]
    assert walk.unreadable == []


@_WINDOWS_ONLY
def test_junctions_that_lead_to_each_other_do_not_loop(tmp_path: Path) -> None:
    base = tmp_path / "base"
    note = _note(base, "note.md")
    other = tmp_path / "other"
    far = _note(other, "far.md")
    _junction(base / "there", other)
    _junction(other / "back", base)

    walk = walk_source_files(base, _SUFFIXES)

    assert sorted(walk.files) == sorted([note, base / "there" / far.name])


# -- Empty knowledge folder --------------------------------------------------------


def test_whole_folder_found_empty_keeps_the_index(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    root.mkdir()
    collection = Collection()
    collection.seed(_chunks(path="knowledge/note.md"))
    errors: list[SyncError] = []

    stats = _sync_section_locked(collection, root, ROOT_SECTION, errors=errors)

    assert _indexed_paths(collection) == {"knowledge/note.md"}
    assert (stats["errors"], stats["removed_files"]) == (1, 0)
    assert errors == [SyncError(code="vault_empty", phase="enumerate", path=str(root))]


def test_an_empty_section_folder_still_removes_its_documents(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    (root / "knowledge").mkdir(parents=True)
    collection = Collection()
    collection.seed(_chunks(path="knowledge/note.md"))

    stats = _sync_section_locked(collection, root, "knowledge")

    assert collection.rows == {}
    assert (stats["errors"], stats["removed_files"]) == (0, 1)


# -- Freshness ---------------------------------------------------------------------


def test_freshness_reports_an_error_not_a_loss_under_an_unreadable_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    locked = root / "knowledge" / "locked"
    _note(locked, "kept.md")
    collection = Collection()
    collection.seed(
        _chunks(path="knowledge/locked/kept.md") + _chunks(path="knowledge/deleted.md")
    )
    _refuse_listing(monkeypatch, locked)
    scope = FreshnessScope(
        kb_path=str(root),
        included_sections=frozenset({"knowledge"}),
        excluded_dirs=frozenset(),
        exclude_files=frozenset(),
    )

    report = cortex_freshness_report(collection, scope=scope, emit_log=False)

    entries = {entry["path"]: entry for entry in report["entries"]}
    assert entries["knowledge/locked/kept.md"]["status"] == "error"
    assert entries["knowledge/locked/kept.md"]["reason"]
    assert entries["knowledge/deleted.md"]["status"] == "missing"


# -- Vector reuse ------------------------------------------------------------------


def _vector(text: str) -> np.ndarray:
    digest = hashlib.sha256(text.encode("utf-8")).digest()[:_VECTOR_SIZE]
    return np.frombuffer(digest, dtype=np.uint8).astype(np.float32) / 255.0


class _CountingEmbedding(EmbeddingFunction[Documents]):
    def __init__(self) -> None:
        self.texts: list[str] = []

    def __call__(self, input: Documents) -> Embeddings:
        self.texts.extend(input)
        return [_vector(text) for text in input]

    @staticmethod
    def name() -> str:
        return "cortex-test-counting"

    def get_config(self) -> dict[str, Any]:
        return {}

    @staticmethod
    def build_from_config(config: dict[str, Any]) -> _CountingEmbedding:
        return _CountingEmbedding()


def _stored(collection: Any) -> dict[str, bytes]:
    page = collection.get(include=["documents", "embeddings"])
    return {
        text: np.asarray(vector, dtype=np.float32).tobytes()
        for text, vector in zip(page["documents"], page["embeddings"], strict=True)
    }


def test_stored_vectors_are_reused_and_only_new_texts_are_embedded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    embedding = _CountingEmbedding()
    client = create_persistent_client(tmp_path / "chroma")
    try:
        collection = client.create_collection("reuse", embedding_function=embedding)
        first = _chunks(3, chunking_version="v-old")
        monkeypatch.setattr(sync_hash_aware, "CHUNKING_CONTRACT_VERSION", "v-old")
        sync_file(collection, first, [])
        before = _stored(collection)
        assert len(embedding.texts) == 3

        embedding.texts.clear()
        rechunked = _chunks(3, chunking_version="v-new")
        monkeypatch.setattr(sync_hash_aware, "CHUNKING_CONTRACT_VERSION", "v-new")
        assert sync_file(collection, rechunked, [c["id"] for c in first]) == (3, 3)
        assert embedding.texts == []
        assert _stored(collection) == before

        edited = _chunks(3, chunking_version="v-new", content_hash="b" * 64)
        edited[1]["text"] = "rewritten paragraph"
        sync_file(collection, edited, [c["id"] for c in rechunked])
        assert embedding.texts == ["rewritten paragraph"]
        assert sorted(collection.get()["ids"]) == sorted(c["id"] for c in edited)
        after = _stored(collection)
        assert after["text 0"] == before["text 0"]
        assert after["rewritten paragraph"] == _vector("rewritten paragraph").tobytes()
    finally:
        client.close()


class _UnreadableVectors(Collection):
    def get(self, *args: Any, **kwargs: Any) -> dict[str, list[Any]]:
        if "embeddings" in (kwargs.get("include") or []):
            raise RuntimeError("vector segment unavailable")
        return super().get(*args, **kwargs)


def test_vectors_that_cannot_be_read_do_not_block_the_publication(
    caplog: pytest.LogCaptureFixture,
) -> None:
    old = _chunks(content_hash="0" * 64)
    new = _chunks(2, content_hash="1" * 64)
    collection = _UnreadableVectors()
    collection.seed(old)

    assert sync_file(collection, new, [old[0]["id"]]) == (2, 1)

    assert set(collection.rows) == {chunk["id"] for chunk in new}
    warnings = [r for r in caplog.records if "vector_reuse_unavailable" in r.getMessage()]
    assert len(warnings) == 1


# -- Reopen before a write ---------------------------------------------------------

_WRITER_SCRIPT = """
import hashlib, sys
import chromadb, numpy as np
from chromadb.config import Settings

def vector(text):
    digest = hashlib.sha256(text.encode()).digest()[:16]
    return np.frombuffer(digest, dtype=np.uint8).astype(np.float32) / 255.0

mode, path = sys.argv[1], sys.argv[2]
client = chromadb.PersistentClient(path=path, settings=Settings(anonymized_telemetry=False))
collection = client.get_collection("shared", embedding_function=None)
if mode == "add":
    for start in range(0, int(sys.argv[3]), 500):
        ids = [f"b{i}" for i in range(start, min(start + 500, int(sys.argv[3])))]
        collection.upsert(ids=ids, embeddings=[vector(i) for i in ids], documents=ids)
else:
    page = collection.get(include=["embeddings"])
    ids = page["ids"]
    exact = {i for i, v in zip(ids, page["embeddings"]) if np.array_equal(v, vector(i))}
    found = collection.query(query_embeddings=[vector(i) for i in ids], n_results=1)
    searchable = {i for i, hits in zip(ids, found["ids"]) if hits[:1] == [i]}
    print(len(ids), len(exact), len(searchable))
client.close()
"""


def _run_peer(script: Path, *arguments: str) -> str:
    return subprocess.run(
        [sys.executable, str(script), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout


def test_reopen_before_a_write_keeps_the_vectors_of_another_process(tmp_path: Path) -> None:
    chroma = tmp_path / "chroma"
    lock_path = str(tmp_path / "write.lock")
    script = tmp_path / "peer.py"
    script.write_text(_WRITER_SCRIPT, encoding="utf-8")
    index = SharedIndex(
        chroma_path=chroma,
        write_lock_path=lock_path,
        factory=lambda: create_persistent_client(chroma),
    )
    seed = create_persistent_client(chroma)
    collection = seed.create_collection("shared", embedding_function=None)
    collection.upsert(ids=["a0"], embeddings=[_vector("a0")], documents=["a0"])
    seed.close()
    first = index.client()
    first.get_collection("shared", embedding_function=None).query(
        query_embeddings=[_vector("a0")], n_results=1
    )

    _run_peer(script, "add", str(chroma), "1500")
    # A stale client that writes this much after the other process corrupts the
    # vector segment: a later reader fails with "Error finding id".
    own = [f"a{i}" for i in range(1, 2001)]
    with filelock.FileLock(lock_path):
        index.begin_write()
        second = index.client()
        second.get_collection("shared", embedding_function=None).upsert(
            ids=own, embeddings=[_vector(i) for i in own], documents=own
        )
        index.end_write(True)

    assert _run_peer(script, "check", str(chroma)).split() == ["3501", "3501", "3501"]
    assert second is not first
    assert index.reopen_count == 1
    second.close()


class _Client:
    def close(self) -> None:
        pass


@pytest.mark.usefixtures("restored_mcp_tools")
def test_per_client_sync_reopens_although_it_holds_the_write_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import server
    import write_lock

    chroma = tmp_path / "chroma"
    chroma.mkdir()
    _log_write(chroma / "chroma.sqlite3")
    lock_path = str(tmp_path / "write.lock")
    for name in (
        "_client_provider",
        "_lexical_provider",
        "_before_write_provider",
        "_after_write_provider",
    ):
        monkeypatch.setattr(indexer, name, None)
    monkeypatch.setattr("config.CHROMA_PATH", str(chroma))
    monkeypatch.setattr("config.CORTEX_WRITE_LOCK_PATH", lock_path)
    monkeypatch.setattr("chroma_client.create_persistent_client", lambda _path: _Client())
    monkeypatch.setattr(write_lock, "CORTEX_WRITE_LOCK_PATH", lock_path)
    monkeypatch.setattr(write_lock, "_LOCK", filelock.FileLock(lock_path))
    monkeypatch.setattr(indexer, "CHROMA_PATH", str(chroma))
    monkeypatch.setattr(indexer, "LEGACY_CHROMA_PATH", str(chroma))
    monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", False)
    monkeypatch.setattr(indexer, "_should_sync_ingestion_documents", lambda _sec: False)
    server.share_reopening_index()
    before = indexer.get_client()
    _log_write(chroma / "chroma.sqlite3")
    seen: list[Any] = []

    def run(*_args: Any, **_kwargs: Any) -> Any:
        seen.append(indexer.get_client())
        return SimpleNamespace(indexes=SimpleNamespace(chroma="ok"))

    monkeypatch.setattr(indexer, "_sync_locked_report", run)

    indexer.sync_report(verbose=False)

    assert seen[0] is not before


def _stale_service_index(tmp_path: Path, events: list[str], *, failure: bool) -> SharedIndex:
    """Return a service index that has to reopen before the next write."""
    database = tmp_path / "chroma.sqlite3"
    _log_write(database)
    opened = 0

    def factory() -> Any:
        nonlocal opened
        opened += 1
        if opened > 1:
            events.append("reopen")
            if failure:
                raise OSError("reopen failed")
        return _Client()

    index = SharedIndex(
        chroma_path=tmp_path, write_lock_path=str(tmp_path / "write.lock"), factory=factory
    )
    index.client()
    _log_write(database)
    return index


async def test_service_reopen_waits_until_no_read_uses_the_client(tmp_path: Path) -> None:
    runtime = _bare_runtime(tmp_path)
    events: list[str] = []
    index = _stale_service_index(tmp_path, events, failure=False)
    runtime._tools.index = index
    release = threading.Event()
    entered = threading.Event()

    def slow_read(query: str) -> str:
        entered.set()
        release.wait(10)
        events.append("read_done")
        return query

    read = asyncio.create_task(runtime._tools.read(functools.partial(slow_read, query="q")))
    assert await asyncio.to_thread(entered.wait, 5)
    write = asyncio.create_task(asyncio.to_thread(index.begin_write))
    await asyncio.sleep(0.3)
    assert events == []
    release.set()
    await asyncio.wait_for(write, 5)
    await read
    assert events == ["read_done", "reopen"]
    assert runtime._tools.slot.borrowed_tokens == 0


async def test_a_failed_service_reopen_frees_the_read_slot(tmp_path: Path) -> None:
    runtime = _bare_runtime(tmp_path)
    index = _stale_service_index(tmp_path, [], failure=True)
    runtime._tools.index = index

    with pytest.raises(OSError, match="reopen failed"):
        await asyncio.to_thread(index.begin_write)

    assert await asyncio.wait_for(runtime._tools.read(lambda: "read"), 5) == "read"
    assert runtime._tools.slot.borrowed_tokens == 0


def test_service_installs_the_reopen_before_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import server

    runtime = _bare_runtime(tmp_path)
    installed: list[tuple[Any, ...]] = []

    def no_collection() -> Any:
        raise RuntimeError("no index in this test")

    monkeypatch.setattr(indexer, "install_shared_resources", lambda *a: installed.append(a))
    monkeypatch.setattr(indexer, "get_collection", no_collection)
    monkeypatch.setattr(server.mcp._mcp_server, "lifespan", server.mcp._mcp_server.lifespan)
    monkeypatch.setattr(server.mcp._tool_manager, "list_tools", lambda: [])
    monkeypatch.setattr(tool_runtime, "_current", tool_runtime._current)

    runtime._prepare()

    assert installed[0][2] == runtime._tools.index.begin_write
    assert installed[0][3] == runtime._tools.index.end_write


# -- Accept loop -------------------------------------------------------------------


def _failing_pipes(monkeypatch: pytest.MonkeyPatch, *, failures: int | None) -> list[int]:
    """Make the creation of later pipe instances fail ``failures`` times, or always."""
    real = daemon_transport._create_pipe_instance
    calls: list[int] = []

    def create(address: str, attributes: Any, *, first: bool) -> Any:
        if not first:
            calls.append(1)
            if failures is None or len(calls) <= failures:
                raise OSError("no more pipe instances")
        return real(address, attributes, first=first)

    monkeypatch.setattr(daemon_transport, "_create_pipe_instance", create)
    monkeypatch.setattr(daemon_transport, "_PIPE_CREATE_RETRY_DELAY_SECONDS", 0.01)
    return calls


@_WINDOWS_ONLY
async def test_a_pipe_that_cannot_be_recreated_drains_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder = _Runtime(tmp_path)
    task = asyncio.create_task(holder.runtime.main())
    await asyncio.sleep(0.2)
    calls = _failing_pipes(monkeypatch, failures=None)

    client = await daemon_transport.connect(holder.runtime.address)
    try:
        assert await asyncio.wait_for(task, 10) == 0
    finally:
        await client.close()
        holder.runtime.request_drain("test")

    assert holder.runtime.stop_reason == "endpoint_lost"
    assert len(calls) == daemon_transport._PIPE_CREATE_ATTEMPTS


async def _echo(connection: daemon_transport.Connection) -> None:
    line = await connection.reader.readline()
    connection.writer.write(line)
    await connection.writer.drain()


async def _round_trip(address: str) -> bytes:
    client = await daemon_transport.connect(address)
    try:
        client.writer.write(b"hello\n")
        await client.writer.drain()
        return await asyncio.wait_for(client.reader.readline(), 5)
    finally:
        await client.close()


def _listener(tmp_path: Path, failures: list[int]) -> daemon_transport.Listener:
    address = daemon_transport.endpoint_address(
        {"CORTEX_DAEMON_ENDPOINT_SUFFIX": f"safety{uuid.uuid4().hex[:8]}"}, tmp_path
    )
    return daemon_transport.Listener(address, _echo, lambda: failures.append(1))


@_WINDOWS_ONLY
async def test_one_failed_pipe_creation_keeps_serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _failing_pipes(monkeypatch, failures=1)
    failures: list[int] = []
    listener = _listener(tmp_path, failures)
    await listener.start()
    try:
        assert await _round_trip(listener.address) == b"hello\n"
        assert await asyncio.wait_for(_round_trip(listener.address), 5) == b"hello\n"
    finally:
        await listener.aclose()

    assert failures == []


@_WINDOWS_ONLY
async def test_an_unexpected_end_of_the_accept_loop_calls_back_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_pid: int) -> bool:
        raise RuntimeError("unexpected")

    failures: list[int] = []
    listener = _listener(tmp_path, failures)
    await listener.start()
    monkeypatch.setattr(daemon_transport, "_same_windows_user", broken)
    with contextlib.suppress(Exception):
        await asyncio.wait_for(_round_trip(listener.address), 2)
    await asyncio.sleep(0.1)
    with contextlib.suppress(Exception):
        await listener.aclose()

    assert failures == [1]


@_WINDOWS_ONLY
async def test_closing_the_listener_does_not_call_the_failure_callback(tmp_path: Path) -> None:
    failures: list[int] = []
    listener = _listener(tmp_path, failures)
    await listener.start()
    assert await _round_trip(listener.address) == b"hello\n"

    await listener.aclose()
    await asyncio.sleep(0.05)

    assert failures == []
