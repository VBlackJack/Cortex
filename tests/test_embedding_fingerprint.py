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
"""Embedding fingerprint creation, migration and refusal tests."""

from __future__ import annotations

import re
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from chromadb.errors import NotFoundError

import embedding_fingerprint
import folder_guard
import indexer
import server
from config import CHROMA_PATH
from embedding_fingerprint import (
    REBUILD_GUIDE_SECTION,
    EmbeddingFingerprintMismatchError,
    current_embedding_fingerprint,
    get_validated_collection,
)
from indexer import FastEmbedFunction
from lexical_index import DEFAULT_LEXICAL_PATH


class Collection:
    def __init__(self, metadata: dict[str, Any]) -> None:
        self.metadata = dict(metadata)
        self.modify_calls = 0

    def modify(self, metadata: dict[str, Any]) -> None:
        self.modify_calls += 1
        self.metadata = dict(metadata)


class Client:
    def __init__(self, collection: Collection | None = None) -> None:
        self.collection = collection
        self.create_calls = 0

    def get_collection(self, **_kwargs: object) -> Collection:
        if self.collection is None:
            raise NotFoundError("collection not found")
        return self.collection

    def get_or_create_collection(
        self, metadata: dict[str, Any], **_kwargs: object
    ) -> Collection:
        self.create_calls += 1
        if self.collection is None:
            self.collection = Collection(metadata)
        return self.collection


@pytest.fixture(autouse=True)
def isolated_write_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        embedding_fingerprint,
        "chroma_write_lock",
        lambda timeout=None: nullcontext(),
    )


def test_new_collection_is_created_with_fingerprint() -> None:
    client = Client()

    collection = get_validated_collection(client, embedding_function=object())

    assert client.create_calls == 1
    assert collection.metadata == {
        "hnsw:space": "cosine",
        **current_embedding_fingerprint(),
    }
    assert collection.modify_calls == 0


def test_unstamped_collection_is_migrated_exactly_once() -> None:
    collection = Collection({"hnsw:space": "cosine", "owner": "cortex"})
    client = Client(collection)

    first = get_validated_collection(client, embedding_function=object())
    second = get_validated_collection(client, embedding_function=object())

    assert first is second
    assert collection.modify_calls == 1
    assert collection.metadata == {
        "owner": "cortex",
        **current_embedding_fingerprint(),
    }


def test_unstamped_collection_refuses_non_attested_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collection = Collection({"hnsw:space": "cosine"})
    client = Client(collection)
    monkeypatch.setattr(embedding_fingerprint.fastembed, "__version__", "0.9.0")

    with pytest.raises(EmbeddingFingerprintMismatchError) as raised:
        get_validated_collection(client, embedding_function=object())

    assert "fastembed_version" in str(raised.value)
    assert collection.modify_calls == 0


@pytest.mark.parametrize(
    ("field", "stored_value"),
    [
        ("fastembed_version", "0.5.1"),
        ("pooling", "cls"),
    ],
)
def test_mismatch_refuses_access_with_actionable_message(
    field: str,
    stored_value: str,
) -> None:
    metadata: dict[str, Any] = current_embedding_fingerprint()
    metadata[field] = stored_value
    client = Client(Collection(metadata))

    with pytest.raises(EmbeddingFingerprintMismatchError) as raised:
        get_validated_collection(client, embedding_function=object())

    message = str(raised.value)
    assert field in message
    assert stored_value in message
    assert "delete" in message
    assert "cortex sync" in message


def test_attested_fastembed_upgrade_migrates_stamped_collection_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(embedding_fingerprint.fastembed, "__version__", "0.8.0")
    stored = {"hnsw:space": "cosine", **current_embedding_fingerprint()}
    collection = Collection(stored)
    client = Client(collection)

    monkeypatch.setattr(embedding_fingerprint.fastembed, "__version__", "0.9.1")
    first = get_validated_collection(client, embedding_function=object())
    second = get_validated_collection(client, embedding_function=object())

    assert first is second
    assert collection.modify_calls == 1
    assert collection.metadata["fastembed_version"] == "0.9.1"


def test_unstamped_collection_migrates_for_attested_runtime_upgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collection = Collection({"hnsw:space": "cosine", "owner": "cortex"})
    client = Client(collection)
    monkeypatch.setattr(embedding_fingerprint.fastembed, "__version__", "0.9.1")

    migrated = get_validated_collection(client, embedding_function=object())

    assert migrated is collection
    assert collection.modify_calls == 1
    assert collection.metadata == {
        "owner": "cortex",
        **current_embedding_fingerprint(),
    }


def test_fastembed_function_has_stable_name() -> None:
    assert FastEmbedFunction.name() == "cortex-fastembed"


def test_fastembed_function_config_is_serializable_without_model_load() -> None:
    function = object.__new__(FastEmbedFunction)
    function._model_name = "test-model"

    assert function.get_config() == {"model_name": "test-model"}


def test_cortex_search_returns_clean_fingerprint_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = current_embedding_fingerprint()
    stored = {**expected, "pooling": "cls"}

    def refuse_search(**_kwargs: object) -> list[dict[str, object]]:
        raise EmbeddingFingerprintMismatchError(expected, stored)

    monkeypatch.setattr(server, "search", refuse_search)

    response = server.cortex_search("query")

    assert response.startswith("## Cortex search refused")
    assert "pooling" in response
    assert "cortex sync" in response


def test_cortex_sync_returns_clean_fingerprint_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = current_embedding_fingerprint()
    stored = {**expected, "fastembed_version": "0.5.1"}

    def refuse_sync(**_kwargs: object) -> object:
        raise EmbeddingFingerprintMismatchError(expected, stored)

    monkeypatch.setattr(indexer, "sync_report", refuse_sync)

    response = server.cortex_sync()

    assert response.startswith("## Cortex sync refused")
    assert "fastembed_version" in response
    assert "cortex sync" in response


@pytest.mark.asyncio
async def test_first_call_returns_the_refusal_for_a_mismatched_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = current_embedding_fingerprint()
    stored = {**expected, "pooling": "cls"}

    def refuse_collection() -> None:
        raise EmbeddingFingerprintMismatchError(expected, stored)

    monkeypatch.delenv("CORTEX_DOCTOR_READ_ONLY", raising=False)
    monkeypatch.setattr(server, "_open_index_metadata", refuse_collection)

    async with server.app_lifespan(None):
        response = server.cortex_freshness()

    assert "pooling" in response["error"]
    assert "cortex sync" in response["error"]


def test_mismatch_sends_to_the_guide_and_names_both_indexes() -> None:
    metadata: dict[str, Any] = current_embedding_fingerprint()
    metadata["pooling"] = "cls"

    with pytest.raises(EmbeddingFingerprintMismatchError) as raised:
        get_validated_collection(Client(Collection(metadata)), embedding_function=object())

    message = str(raised.value)
    assert str(CHROMA_PATH) in message
    assert str(DEFAULT_LEXICAL_PATH) in message
    guide = Path(__file__).resolve().parents[1] / "docs" / "en" / "user-guide.md"
    section = guide.read_text(encoding="utf-8").split(f"### {REBUILD_GUIDE_SECTION}")[1]
    assert REBUILD_GUIDE_SECTION in message
    for name in (Path(CHROMA_PATH).name, DEFAULT_LEXICAL_PATH.name):
        assert name in section.split("\n### ")[0]


def test_mismatch_asks_to_delete_the_index_entries_and_never_their_folder(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    index = tmp_path / "documents"
    segment = index / "79280c2f-4bc7-46cc-86ad-1ab3869dd1b9"
    segment.mkdir(parents=True)
    for name in folder_guard._CHROMA_SEGMENT_FILES:
        (segment / name).touch()
    for name in folder_guard._CHROMA_FILES:
        (index / name).touch()
    (index / "my-notes.md").touch()
    monkeypatch.setattr(embedding_fingerprint, "CHROMA_PATH", str(index))
    lexical = tmp_path / "lexical.db"
    monkeypatch.setattr(embedding_fingerprint, "DEFAULT_LEXICAL_PATH", lexical)
    metadata: dict[str, Any] = current_embedding_fingerprint()
    metadata["pooling"] = "cls"

    with pytest.raises(EmbeddingFingerprintMismatchError) as raised:
        get_validated_collection(Client(Collection(metadata)), embedding_function=object())

    message = str(raised.value)
    assert f"delete from the folder '{index}' only " in message
    assert message.count(f"'{index}'") == 1
    place = folder_guard.Place(str(index), "index", "chroma_path")
    accepted = [Path(entry) for entry in folder_guard.cortex_entries(place)]
    assert len(accepted) == len(folder_guard._CHROMA_FILES) + 1
    main_file = "chroma.sqlite3"
    for entry in accepted:
        if entry.is_dir():
            assert f"folders of index files named like '{entry.name}'" in message
        else:
            assert f"'{main_file}'" in message
            suffix = entry.name.removeprefix(main_file)
            assert entry.name.startswith(main_file) and f"'{suffix or main_file}'" in message

    # Exactly those names, each part of the message read on its own. A segment that
    # also holds a document is not asked for whole: only its index files are.
    mixed = index / "11111111-2222-3333-4444-555555555555"
    mixed.mkdir()
    for name in (*folder_guard._CHROMA_SEGMENT_FILES, "contract.pdf"):
        (mixed / name).touch()
    for name in ("lexical.db", "lexical.db-journal", "lexical.db-wal", "lexical.db-shm"):
        (tmp_path / name).touch()
    copies = {"lexical.db.pre-restore-20260101T000000Z", "documents.pre-restore-20260101T000000Z"}
    for name in copies:
        (tmp_path / name).touch()
    (tmp_path / "my-notes.md").touch()

    accepted = [Path(entry) for entry in folder_guard.cortex_entries(place)]
    assert mixed not in accepted
    inside = {entry.suffix for entry in accepted if entry.parent == mixed}
    assert "that hold only '.bin' and '.pickle' files" in message
    asked_in_index = inside | {
        entry.name.removeprefix(main_file) or main_file
        for entry in accepted
        if entry.parent == index
    }
    beside = folder_guard.Place(str(tmp_path), "beside", "chroma_path", index.name)
    names = {Path(entry).name for entry in folder_guard.cortex_entries(beside)}
    # Restore copies are backups: the message deliberately does not ask for them.
    assert {name for name in names if ".pre-restore-" in name} == copies
    asked_beside = {name.removeprefix(lexical.name) for name in names - copies} - {""}
    asked_beside.add(str(lexical))

    start = message.index(" only ", message.index("delete from the folder"))
    cut = message.index(", delete the file ")
    end = message.index(", then run ")
    assert set(re.findall(r"'([^']*)'", message[start:cut])) == asked_in_index
    assert set(re.findall(r"'([^']*)'", message[cut:end])) == asked_beside
    # What else is quoted: the two fingerprint values, the section of the guide,
    # the folder that is only located and two commands.
    assert sorted(re.findall(r"'([^']*)'", message[:start] + message[end:])) == sorted(
        [
            "cls",
            current_embedding_fingerprint()["pooling"],
            REBUILD_GUIDE_SECTION,
            "cortex daemon stop --wait",
            str(index),
            "cortex sync",
        ]
    )
