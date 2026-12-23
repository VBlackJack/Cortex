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
"""Centralized creation of the embedded Chroma client, with telemetry disabled."""

from __future__ import annotations

import runtime_env as runtime_env

import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import chromadb
from chromadb.config import Settings

# Implementation that runs Chroma inside this process. Every other value of
# `chroma_api_impl` can send the documents to a server.
_EMBEDDED_API_IMPL = "chromadb.api.rust.RustBindingsAPI"

# Chroma cannot rebuild the Cortex embedding function from a stored collection and
# says so each time it reads one. Cortex always passes the function itself.
# Registering it instead would let Chroma load the model a collection names, which
# is not always the model Cortex is set to use.
warnings.filterwarnings(
    "ignore",
    message=r"Could not reconstruct embedding function cortex-fastembed:",
    category=UserWarning,
)


def create_persistent_client(path: str | Path) -> chromadb.PersistentClient:
    """Create an embedded persistent client with anonymized telemetry disabled.

    Chroma settings also read the environment and a `.env` file of the current
    folder. The implementation is passed explicitly, which wins over both, and
    the `.env` file is not read at all.
    """
    return chromadb.PersistentClient(
        path=str(path),
        settings=Settings(
            _env_file=None,
            chroma_api_impl=_EMBEDDED_API_IMPL,
            anonymized_telemetry=False,
        ),
    )


def iter_collection_pages(
    collection: Any,
    *,
    page_size: int = 5_000,
    **get_kwargs: Any,
) -> Iterator[dict[str, Any]]:
    """Yield Chroma get() pages and let collection errors reach the caller."""
    if page_size <= 0:
        raise ValueError("page_size must be greater than zero")
    offset = 0
    while True:
        page: dict[str, Any] = collection.get(
            limit=page_size,
            offset=offset,
            **get_kwargs,
        )
        yield page
        ids = page.get("ids")
        page_items = ids if isinstance(ids, list) else page.get("metadatas") or []
        if len(page_items) < page_size:
            return
        offset += page_size
