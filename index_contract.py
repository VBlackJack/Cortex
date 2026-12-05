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
"""Pure product contracts that describe a compatible Cortex index."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, Literal

COLLECTION_NAME = "cortex"
EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
EMBEDDING_POOLING = "mean"

LEGACY_INDEX_EMBEDDING_MODEL = EMBEDDING_MODEL
LEGACY_INDEX_FASTEMBED_VERSION = "0.8.0"
LEGACY_INDEX_EMBEDDING_POOLING = "mean"

# FastEmbed version upgrades attested as producing bit-identical vectors and
# reranker scores on the pinned ONNX model revisions (2026-12-02 probe:
# max_abs_diff=0.0, cosine=1.0). Stored indexes from the source version can
# upgrade their fingerprint metadata in place without rebuilding.
ATTESTED_EQUIVALENT_FASTEMBED_MIGRATIONS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("0.8.0", "0.9.1"),
    }
)

CHUNKING_CONTRACT_VERSION = "v4"
METADATA_SCHEMA_VERSION = 2
LEXICAL_INDEX_CONTRACT_VERSION = "v3"

# The synthetic section that stands for the whole knowledge-base folder. It
# lives here so the configuration commands can name it without loading the
# user configuration.
ROOT_SECTION = "."

# The source kinds a chunk may carry. They live here, not next to the chunker,
# because the search command line offers them as choices and must be buildable
# without loading the user configuration the chunker depends on.
SOURCE_KINDS = frozenset({"note", "doc", "message"})

IndexDomain = Literal["vault", "ingestion"]
VAULT_DOMAIN: Final[IndexDomain] = "vault"
INGESTION_DOMAIN: Final[IndexDomain] = "ingestion"

# Chunk metadata values that identify a vault-native PDF. The PDF chunker stamps
# every PDF with source_kind "doc", the same value ingested documents carry, so
# the kind alone cannot tell the two origins apart.
_DOC_SOURCE_KIND: Final = "doc"
_PDF_FORMAT: Final = "pdf"
_VAULT_PDF_SOURCE_SYSTEMS: Final = frozenset({None, "vault"})

RetrievalMode = Literal["vector", "hybrid", "rerank"]
RETRIEVAL_MODES: tuple[RetrievalMode, ...] = ("vector", "hybrid", "rerank")
# Real-corpus calibration shows bilingual hybrid retrieval (vector + lexical
# RRF) lifts Recall@5 by 30 points without recall losses; vector and rerank
# remain explicit options.
DEFAULT_RETRIEVAL_MODE: RetrievalMode = "hybrid"


def build_embedding_fingerprint(fastembed_version: str) -> dict[str, str]:
    """Build the runtime vector-space fingerprint without loading user configuration."""
    return {
        "embedding_model": EMBEDDING_MODEL,
        "fastembed_version": fastembed_version,
        "pooling": EMBEDDING_POOLING,
    }


def is_attested_fastembed_migration(stored_version: object, runtime_version: str) -> bool:
    """Return True when upgrading stored -> runtime fastembed is attested equivalent."""
    return (
        isinstance(stored_version, str)
        and (stored_version, runtime_version) in ATTESTED_EQUIVALENT_FASTEMBED_MIGRATIONS
    )


def is_vault_pdf_metadata(metadata: Mapping[str, Any]) -> bool:
    """Return True for vault-native PDF chunks, whose source_kind is "doc"."""
    return (
        metadata.get("format") == _PDF_FORMAT
        and metadata.get("source_system") in _VAULT_PDF_SOURCE_SYSTEMS
    )


def classify_index_domain(
    metadata: Mapping[str, Any], *, ingestion_section: str
) -> IndexDomain:
    """Return the ownership domain of one indexed chunk, decided by origin.

    Published ingestion documents are rebased under ``ingestion_section`` and are
    the only chunks that belong to the ingestion domain. Everything else is a
    vault chunk, whatever its source_kind: a note may declare source_kind "doc"
    or "message" in its own frontmatter, and a vault PDF carries "doc" by
    construction, without either becoming an ingestion document.
    """
    if (
        metadata.get("source_kind") == _DOC_SOURCE_KIND
        and metadata.get("section") == ingestion_section
        and not is_vault_pdf_metadata(metadata)
    ):
        return INGESTION_DOMAIN
    return VAULT_DOMAIN


__all__ = [
    "ATTESTED_EQUIVALENT_FASTEMBED_MIGRATIONS",
    "CHUNKING_CONTRACT_VERSION",
    "COLLECTION_NAME",
    "DEFAULT_RETRIEVAL_MODE",
    "EMBEDDING_MODEL",
    "EMBEDDING_POOLING",
    "INGESTION_DOMAIN",
    "IndexDomain",
    "LEGACY_INDEX_EMBEDDING_MODEL",
    "LEGACY_INDEX_EMBEDDING_POOLING",
    "LEGACY_INDEX_FASTEMBED_VERSION",
    "LEXICAL_INDEX_CONTRACT_VERSION",
    "METADATA_SCHEMA_VERSION",
    "RETRIEVAL_MODES",
    "ROOT_SECTION",
    "RetrievalMode",
    "SOURCE_KINDS",
    "VAULT_DOMAIN",
    "build_embedding_fingerprint",
    "classify_index_domain",
    "is_vault_pdf_metadata",
    "is_attested_fastembed_migration",
]
