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
"""A server nobody asked anything opens nothing; the first question does it once."""

from __future__ import annotations

from runtime_env import OPENBLAS_DEFAULT_THREADS, OPENBLAS_THREADS_VARIABLE

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

import index_metadata
import indexer
import reranker
import server
from config import CortexConfigError
from data_home import LegacyDataMigrationRequiredError
from embedding_fingerprint import (
    EmbeddingFingerprintMismatchError,
    current_embedding_fingerprint,
)
from ingestion.config import IngestionSettings
from write_lock import CortexWriteLockedError

_ROOT = Path(__file__).resolve().parents[1]
_PROBE_TIMEOUT_SECONDS = 120
# Long enough for an unguarded second thread to reach the constructor.
_SECOND_THREAD_GRACE_SECONDS = 0.5
_THREAD_TIMEOUT_SECONDS = 10.0
_SHORT_WAIT_SECONDS = 0.005

# Records the variable at the moment numpy is first imported, which is when
# OpenBLAS reads it. The launcher imports `cli`, which would set the variable for
# it: a stand-in keeps the launcher answerable for its own import.
_PROBE = """
import importlib, importlib.abc, json, os, sys, types

root, module = sys.argv[1], sys.argv[2]
sys.argv = [module]
sys.path[:0] = [root, os.path.join(root, "packaging")]
at_numpy_import = []

class Recorder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name == "numpy" and not at_numpy_import:
            at_numpy_import.append(os.environ.get("OPENBLAS_NUM_THREADS"))
        return None

sys.meta_path.insert(0, Recorder())
if module == "cortex_launcher":
    sys.modules["cli"] = types.ModuleType("cli")
    sys.modules["cli"].main = lambda: 0
importlib.import_module(module)
after_import = os.environ.get("OPENBLAS_NUM_THREADS")
import numpy
print(json.dumps([after_import, at_numpy_import[0]]))
"""


def _probe_openblas_variable(
    module: str, home: Path, user_value: str | None
) -> list[str | None]:
    environ = dict(os.environ)
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        environ[name] = str(home)
    environ.pop(OPENBLAS_THREADS_VARIABLE, None)
    if user_value is not None:
        environ[OPENBLAS_THREADS_VARIABLE] = user_value
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, str(_ROOT), module],
        env=environ,
        capture_output=True,
        text=True,
        timeout=_PROBE_TIMEOUT_SECONDS,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    values: list[str | None] = json.loads(completed.stdout.splitlines()[-1])
    return values


@pytest.mark.parametrize(
    "module",
    ["cortex_launcher", "cli", "server", "indexer", "chroma_client", "embedding_fingerprint"],
)
def test_entry_module_limits_openblas_before_numpy_loads(module: str, tmp_path: Path) -> None:
    assert _probe_openblas_variable(module, tmp_path, None) == [
        OPENBLAS_DEFAULT_THREADS,
        OPENBLAS_DEFAULT_THREADS,
    ]


def test_openblas_value_set_by_the_user_is_kept(tmp_path: Path) -> None:
    assert _probe_openblas_variable("server", tmp_path, "7") == ["7", "7"]


def _mismatch() -> Exception:
    expected = current_embedding_fingerprint()
    return EmbeddingFingerprintMismatchError(expected, {**expected, "pooling": "cls"})


_OPENING_FAILURES: dict[str, Callable[[], Exception]] = {
    "fingerprint": _mismatch,
    "data_home": lambda: LegacyDataMigrationRequiredError("Run the data migration."),
    "locked": lambda: CortexWriteLockedError("held by another process"),
    "configuration": lambda: CortexConfigError("Run `cortex setup`."),
}


def _fail_every_opening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_error: Callable[[], Exception]
) -> None:
    """Make the real tools fail where they open the index, away from real data."""

    def refuse(_client: object, _embedding_function: object) -> None:
        raise make_error()

    (tmp_path / "chroma_db").mkdir()
    (tmp_path / "chroma_db" / "chroma.sqlite3").touch()
    monkeypatch.setattr(indexer, "get_client", object)
    monkeypatch.setattr(indexer, "get_embedding_function", object)
    monkeypatch.setattr(indexer, "get_validated_collection", refuse)
    monkeypatch.setattr(indexer, "KB_PATH", str(tmp_path))
    monkeypatch.setattr(indexer, "CHROMA_PATH", str(tmp_path / "chroma_db"))
    monkeypatch.setattr(indexer, "LEGACY_CHROMA_PATH", str(tmp_path / "chroma_db"))
    monkeypatch.setattr(
        indexer,
        "load_ingestion_settings",
        lambda: IngestionSettings(data_root=tmp_path / "ingestion"),
    )


@contextlib.contextmanager
def _fail_the_freshness_reading(
    failure: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    make_error: Callable[[], Exception],
) -> Iterator[None]:
    """Make cortex_freshness fail where it reads the index, which is not Chroma."""
    if failure != "locked":

        def refuse() -> None:
            raise make_error()

        monkeypatch.setattr(server, "_open_index_metadata", refuse)
        yield
        return
    chroma = tmp_path / "chroma_db"
    chroma.mkdir(exist_ok=True)
    monkeypatch.setattr(server, "CHROMA_PATH", str(chroma))
    monkeypatch.setattr(server, "LEGACY_CHROMA_PATH", str(chroma))
    monkeypatch.setattr(index_metadata, "BUSY_WAIT_SECONDS", _SHORT_WAIT_SECONDS)
    writer = sqlite3.connect(chroma / "chroma.sqlite3", isolation_level=None)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        yield
    finally:
        writer.close()


@pytest.mark.parametrize("failure", list(_OPENING_FAILURES))
def test_search_and_freshness_answer_when_the_first_opening_fails(
    failure: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_error = _OPENING_FAILURES[failure]
    _fail_every_opening(monkeypatch, tmp_path, make_error)
    sentence = server.INDEX_UPDATING_MESSAGE if failure == "locked" else str(make_error())

    with _fail_the_freshness_reading(failure, monkeypatch, tmp_path, make_error):
        for _question in range(2):
            search_response = server.cortex_search("query")
            assert isinstance(search_response, str)
            assert search_response.startswith("## Cortex ")
            assert sentence in search_response
            assert server.cortex_freshness() == {"error": sentence}


@pytest.mark.parametrize("failure", list(_OPENING_FAILURES))
def test_sync_answers_when_the_first_opening_fails(
    failure: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_error = _OPENING_FAILURES[failure]
    _fail_every_opening(monkeypatch, tmp_path, make_error)

    for _question in range(2):
        response = server.cortex_sync()
        if failure == "locked":
            assert response == server.SYNC_LOCKED_MESSAGE
        else:
            assert response.startswith("## Cortex ")
            assert str(make_error()) in response


@pytest.mark.asyncio
async def test_session_initializes_without_the_index_and_survives_a_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    openings: list[str] = []

    def refuse() -> Exception:
        openings.append("opening")
        return _mismatch()

    monkeypatch.delenv("CORTEX_DOCTOR_READ_ONLY", raising=False)
    _fail_every_opening(monkeypatch, tmp_path, refuse)

    async with create_connected_server_and_client_session(server.mcp._mcp_server) as session:
        await session.initialize()
        assert openings == []
        for _question in range(2):
            result = await session.call_tool("cortex_search", {"query": "question"})
            assert result.isError is False
            assert "Cortex search refused" in result.content[0].model_dump()["text"]

    assert openings == ["opening", "opening"]


class _SlowConstructor:
    """Stand-in constructor that stays inside until released, counting entries."""

    def __init__(self) -> None:
        self.entries = 0
        self.first_entered = threading.Event()
        self.second_entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, *_args: object, **_kwargs: object) -> Any:
        self.entries += 1
        (self.first_entered if self.entries == 1 else self.second_entered).set()
        self.release.wait(_THREAD_TIMEOUT_SECONDS)
        return object()


def _ask_twice_at_once(constructor: _SlowConstructor, ask: Callable[[], object]) -> bool:
    """Run two first questions; return whether both were inside the constructor."""
    threads = [threading.Thread(target=ask, daemon=True) for _ in range(2)]
    threads[0].start()
    assert constructor.first_entered.wait(_THREAD_TIMEOUT_SECONDS)
    threads[1].start()
    overlapped = constructor.second_entered.wait(_SECOND_THREAD_GRACE_SECONDS)
    constructor.release.set()
    for thread in threads:
        thread.join(_THREAD_TIMEOUT_SECONDS)
        assert not thread.is_alive()
    return overlapped


def test_two_first_questions_load_the_embedding_model_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructor = _SlowConstructor()
    monkeypatch.setattr(indexer, "TextEmbedding", constructor)
    monkeypatch.setattr(indexer.FastEmbedFunction, "_instance", None)
    monkeypatch.setattr(indexer.FastEmbedFunction, "_initialized", False)

    overlapped = _ask_twice_at_once(constructor, indexer.get_embedding_function)

    assert overlapped is False
    assert constructor.entries == 1


def test_two_first_questions_open_the_index_one_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructor = _SlowConstructor()
    monkeypatch.setattr(indexer, "get_client", object)
    monkeypatch.setattr(indexer, "get_embedding_function", object)
    monkeypatch.setattr(indexer, "get_validated_collection", constructor)

    overlapped = _ask_twice_at_once(constructor, indexer.get_collection)

    assert overlapped is False
    assert constructor.entries == 2


def test_two_first_questions_load_the_reranker_once(monkeypatch: pytest.MonkeyPatch) -> None:
    constructor = _SlowConstructor()
    reranker._reset_for_tests()
    monkeypatch.setattr(reranker, "TextCrossEncoder", constructor)

    try:
        overlapped = _ask_twice_at_once(constructor, reranker.warmup_reranker)
    finally:
        reranker._reset_for_tests()

    assert overlapped is False
    assert constructor.entries == 1
