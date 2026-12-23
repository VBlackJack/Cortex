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
"""cortex_freshness reads the index metadata by SQL and leaves the index alone."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import chromadb
import pytest

import doctor
import freshness
import index_metadata
import indexer
import server
from chroma_client import create_persistent_client
from config import COLLECTION_NAME, FRESHNESS_CONTRACT_ID, FRESHNESS_CONTRACT_VERSION
from embedding_fingerprint import (
    EmbeddingFingerprintMismatchError,
    current_embedding_fingerprint,
    get_validated_collection,
)
from ingestion.config import IngestionSettings
from ingestion.engine import GenerationEngine
from ingestion.models import CollectedDocument, GenerationAttempt
from ingestion.storage import IngestionStorage
from tests.test_index_safety import _vector

_SECTIONS = ("knowledge", "sources")
_COLLECTED_PATH = "published/document-1.md"
_COLLECTED_CONTENT = b"collected content\n"
_SHORT_WAIT_SECONDS = 0.005


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _passage(path: str, content: bytes, **extra: str) -> dict[str, str]:
    return {
        "path": path,
        "section": path.split("/", 1)[0],
        "source_kind": "note",
        "content_hash": _sha(content),
        "file_content_hash": _sha(content),
        "contract_id": FRESHNESS_CONTRACT_ID,
        "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
        **extra,
    }


def _write_index(
    path: Path,
    passages: list[dict[str, str]],
    *,
    collection_metadata: dict[str, str] | None = None,
    deleted: tuple[int, ...] = (),
) -> None:
    """Write a real Chroma index with explicit vectors and close its client."""
    client = create_persistent_client(path)
    fingerprint = (
        current_embedding_fingerprint()
        if collection_metadata is None
        else collection_metadata
    )
    collection = client.create_collection(
        COLLECTION_NAME,
        metadata={"hnsw:space": "cosine", **fingerprint},
        embedding_function=None,
    )
    ids = [f"chunk-{number}" for number in range(len(passages))]
    if passages:
        collection.add(
            ids=ids,
            documents=[f"text {number}" for number in range(len(passages))],
            embeddings=[_vector(identifier) for identifier in ids],
            metadatas=passages,
        )
    if deleted:
        collection.delete(ids=[ids[number] for number in deleted])
    client.close()


def _point_the_tool_at(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kb: Path, chroma: Path
) -> None:
    settings = IngestionSettings(data_root=tmp_path / "ingestion")
    monkeypatch.setattr(server, "CHROMA_PATH", str(chroma))
    monkeypatch.setattr(server, "LEGACY_CHROMA_PATH", str(chroma))
    monkeypatch.setattr(server, "load_ingestion_settings", lambda: settings)
    monkeypatch.setattr(server, "discover_sections", lambda **_: list(_SECTIONS))
    monkeypatch.setattr(freshness, "KB_PATH", str(kb))
    monkeypatch.setattr(freshness, "INCLUDED_SECTIONS", frozenset(_SECTIONS))
    monkeypatch.setattr(freshness, "EXCLUDED_DIRS", frozenset())
    monkeypatch.setattr(freshness, "EXCLUDE_FILES", frozenset({"skip.md"}))
    monkeypatch.setattr(freshness, "INDEX_WHOLE_FOLDER", False)
    monkeypatch.setattr(freshness, "SECTION_ROOTS", {})


class _Corpus:
    """One document per freshness verdict, on disk and in a real Chroma index."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.kb = tmp_path / "kb"
        self.chroma = tmp_path / "chroma_db"
        fresh = self._file("knowledge/fresh.md", b"# Fresh\n\nwords\n")
        self._file("knowledge/changed.md", b"# Changed\n\nnew words\n")
        self._file("knowledge/new.md", b"# New\n\n" + b"plain words " * 40)
        excluded = self._file("knowledge/skip.md", b"# Skip\n\nwords\n")
        pdf = self._file("sources/paper.pdf", b"%PDF-1.4 fixture")
        own = self._file("knowledge/own.md", b"---\ncontent_hash: x\n---\nbody\n")
        GenerationEngine(
            IngestionStorage(tmp_path / "ingestion", "doc", retention_generations=2)
        ).run(
            GenerationAttempt(
                documents=(
                    CollectedDocument(
                        source_uid="document-1",
                        path=_COLLECTED_PATH,
                        content=_COLLECTED_CONTENT,
                    ),
                ),
                remote_seen_source_uids=frozenset({"document-1"}),
                enumeration_complete=True,
                enumeration_succeeded=True,
            ),
            now=datetime(2026, 8, 3, 12, 0, tzinfo=UTC),
        )
        collected = {
            **_passage(_COLLECTED_PATH, _COLLECTED_CONTENT),
            "section": "sources",
            "source_kind": "doc",
            # An attachment converted from a PDF keeps its format.
            "format": "pdf",
            "source_system": "confluence",
        }
        _write_index(
            self.chroma,
            [
                _passage("knowledge/fresh.md", fresh),
                _passage("knowledge/fresh.md", fresh),
                _passage("knowledge/changed.md", b"old words"),
                _passage("knowledge/missing.md", b"gone"),
                _passage("knowledge/skip.md", excluded),
                _passage("sources/paper.pdf", pdf, source_kind="doc", format="pdf"),
                _passage("knowledge/own.md", own, content_hash="f" * 64),
                collected,
            ],
        )
        _point_the_tool_at(monkeypatch, tmp_path, self.kb, self.chroma)

    def _file(self, relative: str, content: bytes) -> bytes:
        path = self.kb / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return content


def _without_clock(report: dict[str, Any]) -> dict[str, Any]:
    stable = copy.deepcopy(report)
    stable.pop("duration_ms", None)
    stable.get("two_stage_freshness", {}).get("index_stage", {}).pop("checked_at", None)
    return stable


def _through_chroma(
    monkeypatch: pytest.MonkeyPatch, chroma: Path, section: str | None
) -> dict[str, Any]:
    """The same tool call, reading the collection through Chroma as the control."""
    client = create_persistent_client(chroma)
    with monkeypatch.context() as patcher:
        patcher.setattr(
            server,
            "_open_index_metadata",
            lambda: client.get_collection(COLLECTION_NAME, embedding_function=None),
        )
        report = server.cortex_freshness(section=section, include_entries=True)
    client.close()
    return report


def _keep_every_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tool lists what needs an action; these tests compare the whole report."""
    monkeypatch.setattr(server, "_actionable_entries", lambda report: report)


def _statuses(report: dict[str, Any]) -> dict[str, str]:
    return {entry["path"]: entry["status"] for entry in report["entries"]}


@pytest.mark.parametrize("section", [None, "knowledge"])
def test_report_is_the_one_computed_through_chroma(
    section: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    corpus = _Corpus(tmp_path, monkeypatch)
    _keep_every_entry(monkeypatch)

    report = server.cortex_freshness(section=section, include_entries=True)

    assert _without_clock(report) == _without_clock(
        _through_chroma(monkeypatch, corpus.chroma, section)
    )
    expected = {
        "knowledge/changed.md": "stale",
        "knowledge/fresh.md": "fresh",
        "knowledge/missing.md": "missing",
        "knowledge/new.md": "unindexed",
        "knowledge/own.md": "fresh",
        "knowledge/skip.md": "excluded",
    }
    if section is None:
        expected["sources/paper.pdf"] = "fresh"
    assert _statuses(report) == expected
    assert report["ingestion_index"]["summary"] == {"fresh": 1}


def test_doctor_counts_the_same_documents_as_the_tool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    corpus = _Corpus(tmp_path, monkeypatch)
    config = SimpleNamespace(
        kb_path=str(corpus.kb),
        included_sections=frozenset(_SECTIONS),
        excluded_dirs=frozenset(),
        exclude_files=frozenset({"skip.md"}),
        index_whole_folder=False,
        section_roots={},
    )

    _checks, metadatas = doctor._inspect_index(
        corpus.chroma,
        doctor.RuntimeContracts(COLLECTION_NAME, current_embedding_fingerprint()),
    )
    assert metadatas is not None
    check = doctor._freshness_check(config, metadatas)

    assert check.details["summary"] == server.cortex_freshness()["summary"]


def test_the_call_opens_no_chroma_client_and_loads_no_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _Corpus(tmp_path, monkeypatch)
    _keep_every_entry(monkeypatch)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("freshness must not open Chroma or load a model")

    monkeypatch.setattr(chromadb, "PersistentClient", refuse)
    monkeypatch.setattr(indexer, "get_client", refuse)
    monkeypatch.setattr(indexer, "get_embedding_function", refuse)

    report = server.cortex_freshness(include_entries=True)

    assert _statuses(report)["knowledge/fresh.md"] == "fresh"


def _files(root: Path) -> dict[str, tuple[int, int]]:
    return {
        path.relative_to(root).as_posix(): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def test_the_call_changes_no_file_of_the_index(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    corpus = _Corpus(tmp_path, monkeypatch)
    before = _files(corpus.chroma)

    server.cortex_freshness(include_entries=True)

    assert _files(corpus.chroma) == before


def test_every_slice_is_read_across_gaps_in_the_identifiers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kb = tmp_path / "kb"
    (kb / "knowledge").mkdir(parents=True)
    passages = []
    for number in (0, 0, 1, 1, 2, 2, 2, 3):
        content = f"# Note {number}\n".encode()
        (kb / "knowledge" / f"{number}.md").write_bytes(content)
        passages.append(_passage(f"knowledge/{number}.md", content))
    chroma = tmp_path / "chroma_db"
    # Seven passages remain; the last one is the only passage of its document.
    _write_index(chroma, passages, deleted=(3,))
    _point_the_tool_at(monkeypatch, tmp_path, kb, chroma)
    monkeypatch.setattr(index_metadata, "PASSAGE_SLICE_SIZE", 3)

    report = server.cortex_freshness(include_entries=True)

    assert _without_clock(report) == _without_clock(
        _through_chroma(monkeypatch, chroma, None)
    )
    assert report["summary"]["fresh"] == 4


def test_a_mismatched_fingerprint_gives_the_text_of_a_search(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chroma = tmp_path / "chroma_db"
    _write_index(
        chroma,
        [_passage("knowledge/a.md", b"a")],
        collection_metadata={**current_embedding_fingerprint(), "pooling": "cls"},
    )
    _point_the_tool_at(monkeypatch, tmp_path, tmp_path, chroma)
    client = create_persistent_client(chroma)
    with pytest.raises(EmbeddingFingerprintMismatchError) as refused:
        get_validated_collection(client, None)
    client.close()

    assert server.cortex_freshness() == {"error": str(refused.value)}


def test_an_index_without_fingerprint_is_read_and_not_stamped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chroma = tmp_path / "chroma_db"
    _write_index(chroma, [_passage("knowledge/a.md", b"a")], collection_metadata={})
    _point_the_tool_at(monkeypatch, tmp_path, tmp_path, chroma)

    report = server.cortex_freshness(include_entries=True)

    assert _statuses(report) == {"knowledge/a.md": "missing"}
    with contextlib.closing(index_metadata.open_read_only(chroma / "chroma.sqlite3")) as link:
        collection_id = index_metadata.find_collection_id(link, COLLECTION_NAME)
        assert collection_id is not None
        stored = index_metadata.read_collection_metadata(link, collection_id)
    assert not set(stored) & set(current_embedding_fingerprint())


def _no_folder(chroma: Path) -> None:
    pass


def _no_database(chroma: Path) -> None:
    chroma.mkdir()


def _empty_database(chroma: Path) -> None:
    chroma.mkdir()
    (chroma / "chroma.sqlite3").touch()


def _other_collection(chroma: Path) -> None:
    client = create_persistent_client(chroma)
    client.create_collection("other", embedding_function=None)
    client.close()


@pytest.mark.parametrize(
    "prepare", [_no_folder, _no_database, _empty_database, _other_collection]
)
def test_no_index_yet_is_an_empty_report_and_creates_nothing(
    prepare: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kb = tmp_path / "kb"
    (kb / "knowledge").mkdir(parents=True)
    (kb / "knowledge" / "a.md").write_text("# A\n\n" + "plain words " * 40, encoding="utf-8")
    chroma = tmp_path / "chroma_db"
    prepare(chroma)
    _point_the_tool_at(monkeypatch, tmp_path, kb, chroma)
    before = sorted(tmp_path.rglob("*")), _files(tmp_path)

    report = server.cortex_freshness(include_entries=True)

    assert _statuses(report) == {"knowledge/a.md": "unindexed"}
    assert (sorted(tmp_path.rglob("*")), _files(tmp_path)) == before


def test_the_reader_never_creates_a_database(tmp_path: Path) -> None:
    absent = tmp_path / "absent.sqlite3"

    with pytest.raises(sqlite3.OperationalError):
        index_metadata.open_read_only(absent)

    assert not absent.exists()


@contextlib.contextmanager
def _held_database(chroma: Path) -> Iterator[None]:
    chroma.mkdir()
    writer = sqlite3.connect(chroma / "chroma.sqlite3", isolation_level=None)
    writer.execute("CREATE TABLE collections (id TEXT, name TEXT)")
    writer.execute("BEGIN EXCLUSIVE")
    try:
        yield
    finally:
        writer.close()


def test_a_held_database_is_reported_as_an_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chroma = tmp_path / "chroma_db"
    _point_the_tool_at(monkeypatch, tmp_path, tmp_path, chroma)
    monkeypatch.setattr(index_metadata, "BUSY_WAIT_SECONDS", _SHORT_WAIT_SECONDS)

    with _held_database(chroma):
        assert server.cortex_freshness() == {"error": server.INDEX_UPDATING_MESSAGE}


def test_doctor_reads_a_held_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chroma = tmp_path / "chroma_db"
    monkeypatch.setattr(index_metadata, "BUSY_WAIT_SECONDS", _SHORT_WAIT_SECONDS)

    with _held_database(chroma):
        checks, _metadatas = doctor._inspect_index(
            chroma, doctor.RuntimeContracts(COLLECTION_NAME, {})
        )

    assert "index.read" not in [check.id for check in checks]


def test_a_file_that_is_not_a_database_is_reported_without_technical_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chroma = tmp_path / "chroma_db"
    chroma.mkdir()
    (chroma / "chroma.sqlite3").write_bytes(b"not a database, " * 64)
    _point_the_tool_at(monkeypatch, tmp_path, tmp_path, chroma)

    assert server.cortex_freshness() == {"error": server.INDEX_UNREADABLE_MESSAGE}


def test_an_index_that_must_move_first_is_not_reported_as_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    _point_the_tool_at(monkeypatch, tmp_path, tmp_path, tmp_path / "chroma_db")
    monkeypatch.setattr(server, "LEGACY_CHROMA_PATH", str(legacy))

    response = server.cortex_freshness()

    assert list(response) == ["error"]
    assert str(legacy) in response["error"]
