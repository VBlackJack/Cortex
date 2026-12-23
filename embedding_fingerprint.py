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
"""Persist and validate the vector-space contract of a Chroma collection."""

from __future__ import annotations

import runtime_env as runtime_env

import logging
from collections.abc import Mapping
from typing import Any

import fastembed
from chromadb.errors import NotFoundError

from config import (
    CHROMA_PATH,
    COLLECTION_NAME,
    LEGACY_INDEX_EMBEDDING_MODEL,
    LEGACY_INDEX_EMBEDDING_POOLING,
    LEGACY_INDEX_FASTEMBED_VERSION,
)
from index_contract import build_embedding_fingerprint, is_attested_fastembed_migration
from lexical_index import DEFAULT_LEXICAL_PATH
from write_lock import chroma_write_lock

_LOG = logging.getLogger("cortex.embedding_fingerprint")
_FINGERPRINT_KEYS = ("embedding_model", "fastembed_version", "pooling")
_IMMUTABLE_COLLECTION_METADATA_KEYS = {"hnsw:space"}
# A search must not sit behind a writer: it answers that the index is being updated.
READ_WRITE_LOCK_WAIT_SECONDS = 1.0
# The section of the user guide that the rebuild advice sends to.
REBUILD_GUIDE_SECTION = "Start from scratch"


class EmbeddingFingerprintMismatchError(RuntimeError):
    """Raised before access to a collection from another vector space."""

    def __init__(
        self,
        expected: dict[str, str],
        stored: dict[str, object],
    ) -> None:
        self.expected = expected
        self.stored = stored
        self.differences = {
            key: {"stored": stored.get(key, "<missing>"), "runtime": value}
            for key, value in expected.items()
            if stored.get(key) != value
        }
        details = "; ".join(
            f"{key}: index={values['stored']!r}, runtime={values['runtime']!r}"
            for key, values in self.differences.items()
        )
        super().__init__(
            "Cortex embedding fingerprint mismatch. "
            f"{details}. Refusing search and writes because the vector spaces "
            "are incompatible. Rebuild procedure, as in the section "
            f"'{REBUILD_GUIDE_SECTION}' of the user guide: stop Cortex and any connected "
            "MCP clients (and the shared service: 'cortex daemon stop --wait'), delete "
            f"from the folder '{CHROMA_PATH}' only 'chroma.sqlite3' (with its "
            "'-journal', '-wal', '-shm' files) and the folders of index files named "
            "like '79280c2f-4bc7-46cc-86ad-1ab3869dd1b9' that hold only '.bin' and "
            "'.pickle' files, delete the file "
            f"'{DEFAULT_LEXICAL_PATH}' (with '-journal', '-wal' and '-shm'), then run "
            "'cortex sync' "
            "(or synchronize in Cortex Companion)."
        )


def current_embedding_fingerprint() -> dict[str, str]:
    """Return the runtime vector-space contract persisted with the index."""
    return build_embedding_fingerprint(fastembed.__version__)


def legacy_index_fingerprint() -> dict[str, str]:
    """Return the independently attested contract of the unstamped index."""
    return {
        "embedding_model": LEGACY_INDEX_EMBEDDING_MODEL,
        "fastembed_version": LEGACY_INDEX_FASTEMBED_VERSION,
        "pooling": LEGACY_INDEX_EMBEDDING_POOLING,
    }


def _fingerprint_of(metadata: Mapping[str, Any]) -> dict[str, object]:
    return {key: metadata[key] for key in _FINGERPRINT_KEYS if key in metadata}


def _stored_fingerprint(collection: Any) -> dict[str, object]:
    return _fingerprint_of(collection.metadata or {})


def _is_attested_upgrade(
    stored: dict[str, object],
    expected: dict[str, str],
) -> bool:
    return (
        stored.get("embedding_model") == expected["embedding_model"]
        and stored.get("pooling") == expected["pooling"]
        and is_attested_fastembed_migration(
            stored.get("fastembed_version"),
            expected["fastembed_version"],
        )
    )


def check_collection_fingerprint(metadata: Mapping[str, Any]) -> None:
    """Refuse the metadata of a collection from another vector space; write nothing.

    Same verdict and error text as opening the collection, for a reader that must
    not stamp or migrate it. A collection without any fingerprint counts as the
    attested unstamped index.
    """
    expected = current_embedding_fingerprint()
    stored = _fingerprint_of(metadata) or dict(legacy_index_fingerprint())
    if stored != expected and not _is_attested_upgrade(stored, expected):
        _LOG.error(
            "embedding_fingerprint_mismatch collection=%s stored=%s runtime=%s",
            COLLECTION_NAME,
            stored,
            expected,
        )
        raise EmbeddingFingerprintMismatchError(expected, stored)


def _validate_fingerprint(collection: Any) -> bool:
    """Validate a complete fingerprint; return False when absent or upgradeable."""
    expected = current_embedding_fingerprint()
    stored = _stored_fingerprint(collection)
    if not stored:
        return False
    if stored != expected:
        if _is_attested_upgrade(stored, expected):
            return False
        _LOG.error(
            "embedding_fingerprint_mismatch collection=%s stored=%s runtime=%s",
            COLLECTION_NAME,
            stored,
            expected,
        )
        raise EmbeddingFingerprintMismatchError(expected, stored)
    return True


def _stamp_legacy_collection(collection: Any) -> None:
    expected = current_embedding_fingerprint()
    stored = _stored_fingerprint(collection)
    if stored:
        if not _is_attested_upgrade(stored, expected):
            raise EmbeddingFingerprintMismatchError(expected, stored)
        target = expected
        attestation_date = "2026-12-02"
    else:
        attested = legacy_index_fingerprint()
        if expected != attested and not _is_attested_upgrade(dict(attested), expected):
            _LOG.error(
                "embedding_fingerprint_migration_refused collection=%s "
                "attested=%s runtime=%s",
                COLLECTION_NAME,
                attested,
                expected,
            )
            raise EmbeddingFingerprintMismatchError(expected, dict(attested))
        target = expected
        attestation_date = "2026-07-12" if expected == attested else "2026-12-02"
    # Chroma forbids passing hnsw:space to modify(); the actual distance
    # configuration remains immutable in the collection schema.
    metadata = {
        key: value
        for key, value in (collection.metadata or {}).items()
        if key not in _IMMUTABLE_COLLECTION_METADATA_KEYS
    }
    metadata.update(target)
    collection.modify(metadata=metadata)
    _LOG.warning(
        "embedding_fingerprint_migrated collection=%s fingerprint=%s "
        "attestation_date=%s",
        COLLECTION_NAME,
        target,
        attestation_date,
    )


def get_validated_collection(client: Any, embedding_function: Any) -> Any:
    """Open/create a collection, migrate an unstamped legacy index, and validate.

    A caller that already holds the write lock, a sync, is not delayed. A read
    waits for it READ_WRITE_LOCK_WAIT_SECONDS at most.
    """
    try:
        collection = client.get_collection(
            name=COLLECTION_NAME,
            embedding_function=embedding_function,
        )
    except NotFoundError:
        with chroma_write_lock(timeout=READ_WRITE_LOCK_WAIT_SECONDS):
            try:
                collection = client.get_collection(
                    name=COLLECTION_NAME,
                    embedding_function=embedding_function,
                )
            except NotFoundError:
                fingerprint = current_embedding_fingerprint()
                collection = client.get_or_create_collection(
                    name=COLLECTION_NAME,
                    embedding_function=embedding_function,
                    metadata={"hnsw:space": "cosine", **fingerprint},
                )
                _LOG.info(
                    "embedding_fingerprint_created collection=%s fingerprint=%s",
                    COLLECTION_NAME,
                    fingerprint,
                )
                return collection

    if _validate_fingerprint(collection):
        return collection

    with chroma_write_lock(timeout=READ_WRITE_LOCK_WAIT_SECONDS):
        collection = client.get_collection(
            name=COLLECTION_NAME,
            embedding_function=embedding_function,
        )
        if not _validate_fingerprint(collection):
            _stamp_legacy_collection(collection)
    return collection
