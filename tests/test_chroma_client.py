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
"""Central Chroma client factory and pagination helper tests."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest

from chroma_client import create_persistent_client, iter_collection_pages

_HTTP_CLIENT_ENVIRONMENT = {
    "CHROMA_API_IMPL": "chromadb.api.fastapi.FastAPI",
    "CHROMA_SERVER_HOST": "127.0.0.1",
    "CHROMA_SERVER_HTTP_PORT": "8000",
}


def _write_dotenv(folder: Path) -> None:
    lines = [f"{name}={value}" for name, value in _HTTP_CLIENT_ENVIRONMENT.items()]
    (folder / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _refuse_connection(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("the embedded Chroma client must not open a socket")


def test_persistent_client_stays_embedded_despite_http_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_dotenv(tmp_path)
    monkeypatch.chdir(tmp_path)
    for name, value in _HTTP_CLIENT_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(socket.socket, "connect", _refuse_connection)
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse_connection)
    db_path = tmp_path / "db"

    client = create_persistent_client(db_path)
    try:
        settings = client.get_settings()
        assert settings.chroma_api_impl == "chromadb.api.rust.RustBindingsAPI"
        collection = client.create_collection("probe", embedding_function=None)
        collection.upsert(ids=["one"], embeddings=[[0.0, 1.0]], documents=["text"])
    finally:
        client.close()

    assert (db_path / "chroma.sqlite3").is_file()
    reopened = create_persistent_client(db_path)
    try:
        stored = reopened.get_collection("probe", embedding_function=None).query(
            query_embeddings=[[0.0, 1.0]], n_results=1
        )
        assert stored["ids"] == [["one"]]
        assert stored["documents"] == [["text"]]
    finally:
        reopened.close()


def test_persistent_client_ignores_a_dotenv_file_in_the_current_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_dotenv(tmp_path)
    monkeypatch.chdir(tmp_path)
    for name in _HTTP_CLIENT_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)

    client = create_persistent_client(tmp_path / "db")
    try:
        settings = client.get_settings()
        assert settings.chroma_server_host is None
        assert settings.chroma_server_http_port is None
    finally:
        client.close()


class FakeCollection:
    def __init__(self, ids: list[str], error_offset: int | None = None) -> None:
        self.ids = ids
        self.error_offset = error_offset
        self.calls: list[dict[str, Any]] = []

    def get(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(dict(kwargs))
        offset = int(kwargs["offset"])
        limit = int(kwargs["limit"])
        if self.error_offset == offset:
            raise RuntimeError("page failure")
        return {"ids": self.ids[offset : offset + limit]}


def test_iter_collection_pages_covers_exact_multiple_and_terminal_page() -> None:
    collection = FakeCollection(["a", "b", "c", "d"])

    pages = list(
        iter_collection_pages(
            collection,
            page_size=2,
            include=["metadatas"],
        )
    )

    assert [page["ids"] for page in pages] == [["a", "b"], ["c", "d"], []]
    assert [call["offset"] for call in collection.calls] == [0, 2, 4]
    assert all(call["include"] == ["metadatas"] for call in collection.calls)


def test_iter_collection_pages_propagates_collection_errors() -> None:
    collection = FakeCollection(["a", "b", "c"], error_offset=2)

    with pytest.raises(RuntimeError, match="page failure"):
        list(iter_collection_pages(collection, page_size=2))


def test_iter_collection_pages_rejects_invalid_page_size() -> None:
    with pytest.raises(ValueError, match="greater than zero"):
        list(iter_collection_pages(FakeCollection([]), page_size=0))
