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
"""Versioned machine contract for Cortex synchronization results."""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict

from index_record import LEXICAL_FILE_NAME, utf8_text
from untrusted_content import sanitize_inline_metadata

SYNC_CLI_CONTRACT_VERSION: Literal[1] = 1
SYNC_ERROR_SAMPLE_LIMIT = 50
SyncRecommendation = Literal[
    "retry_sync", "repair_lexical", "check_sources", "fix_configuration", "none"
]
SyncErrorKind = Literal["source", "configuration", "index"]
# Errors raised by a source file or folder that cannot be read, or by a knowledge
# folder found empty. They never damage either index,
# so a sync whose only errors are these is partial, not failed.
SOURCE_ERROR_CODES = frozenset({"extraction_failed", "folder_unreadable", "vault_empty"})
# Errors raised by a configured location or setting that does not resolve.
# They leave both indexes untouched and no retry can fix them; only the
# configuration can.
CONFIGURATION_ERROR_CODES = frozenset(
    {"invalid_configuration", "invalid_section", "section_unavailable", "vault_unavailable"}
)
# One sentence per recommendation for the human-mode console and the setup.
SYNC_RECOMMENDATION_ADVICE: Mapping[SyncRecommendation, str] = {
    "retry_sync": "Run cortex sync again. If it fails again, run: cortex doctor",
    "repair_lexical": (
        "Run cortex sync again: it repairs the keyword search. "
        "If it fails again, run: cortex doctor"
    ),
    "check_sources": (
        "Check the files and folders named above: they could not be read or are empty. "
        "What was already indexed from them is still searchable. Then run: cortex sync"
    ),
    "fix_configuration": (
        "Correct the documents folder (cortex config) or its sections (cortex sections), "
        "then run: cortex sync"
    ),
    "none": "No action is needed.",
}


@dataclass(frozen=True)
class SyncErrorText:
    """What one error code says to a person."""

    problem: str
    """What happened, without a final period."""
    consequence: str = ""
    what: str | None = None
    """What is concerned, when it is not the path of the error."""


_KEYWORDS_UNAVAILABLE = "Searches by meaning still work."
SYNC_ERROR_TEXTS: Mapping[str, SyncErrorText] = {
    "vault_unavailable": SyncErrorText(
        "it cannot be found", "Its older content is still searchable.", "documents folder"
    ),
    "vault_empty": SyncErrorText(
        "it is empty, so nothing was removed from the index",
        "Its older content is still searchable.",
        "documents folder",
    ),
    "section_unavailable": SyncErrorText(
        "its folder is missing", "Older content from it is still searchable."
    ),
    "folder_unreadable": SyncErrorText(
        "this folder could not be read", "Older content from it is still searchable."
    ),
    "extraction_failed": SyncErrorText(
        "could not be read", "Its older version, if there is one, is still searchable."
    ),
    "chroma_publication_failed": SyncErrorText("could not be updated in the index"),
    "lexical_preparation_failed": SyncErrorText(
        "the keyword search could not be prepared", _KEYWORDS_UNAVAILABLE, "index"
    ),
    "lexical_publication_failed": SyncErrorText(
        "the keyword search could not be updated", _KEYWORDS_UNAVAILABLE
    ),
    "inconsistent_generation": SyncErrorText(
        "the last download is incomplete or unreadable",
        "The pages indexed before are still searchable.",
        "downloaded pages",
    ),
    "invalid_configuration": SyncErrorText(
        "they are not valid, so these pages were not checked",
        what="settings of the downloaded pages (ingestion.toml)",
    ),
    "incompatible_index": SyncErrorText("it was built with another search model", what="index"),
    "data_migration_required": SyncErrorText(
        "it must first be moved to its new folder", what="index"
    ),
    "lock_unavailable": SyncErrorText("another update is running", what="index"),
    "invalid_section": SyncErrorText("there is no section with this name"),
    "invalid_arguments": SyncErrorText("these options cannot be used together", what="command"),
    "unexpected_error": SyncErrorText(
        "it stopped on an unexpected error", "The details are in the Cortex log.", "update"
    ),
}
UNKNOWN_SYNC_ERROR_TEXT = SyncErrorText("could not be updated")


def classify_sync_error(code: str) -> SyncErrorKind:
    """Return the internal kind of one sync error code.

    Unknown codes are treated as index errors, the conservative reading: it
    keeps the historical status and recommends a retry.
    """
    if code in SOURCE_ERROR_CODES:
        return "source"
    if code in CONFIGURATION_ERROR_CODES:
        return "configuration"
    return "index"


class SyncContractModel(BaseModel):  # type: ignore[misc]
    """Strict immutable base for synchronization contract models."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class SyncError(SyncContractModel):
    """One structured synchronization error sample."""

    code: str
    phase: str
    # Replaced where needed, to keep the report printable whatever a file is named.
    path: Annotated[str, AfterValidator(utf8_text)] | None


def problem_name(
    error: SyncError,
    documents_root: Path | None,
    section_folders: Mapping[str, str],
) -> str:
    """Name what an error is about, without any absolute path.

    ``section_folders`` gives the name of each section by its case-normalized folder.
    """
    fixed = SYNC_ERROR_TEXTS.get(error.code, UNKNOWN_SYNC_ERROR_TEXT).what
    if fixed is not None:
        return fixed
    if error.path is None:
        return "update"
    if error.code == "section_unavailable":
        section = section_folders.get(os.path.normcase(error.path))
        if section is not None:
            return sanitize_inline_metadata(section)
    path = Path(error.path)
    if error.code == "lexical_publication_failed" and path.name == LEXICAL_FILE_NAME:
        return "index"
    if not path.is_absolute():
        shown = path.as_posix()
    elif documents_root is not None and path.is_relative_to(documents_root):
        shown = path.relative_to(documents_root).as_posix()
    else:
        shown = path.name
    if shown in {"", "."}:
        return "documents folder"
    return sanitize_inline_metadata(shown)


class SyncCounters(SyncContractModel):
    """Exact synchronization counters retained for backward compatibility."""

    published_files: int
    added_chunks: int
    deleted_chunks: int
    removed_files: int
    skipped_files: int
    empty_files: int
    errors: int

    @classmethod
    def from_stats(cls, stats: Mapping[str, int]) -> SyncCounters:
        """Build counters from the historical dictionary representation."""
        return cls(
            published_files=stats["published_files"],
            added_chunks=stats["added_chunks"],
            deleted_chunks=stats["deleted_chunks"],
            removed_files=stats["removed_files"],
            skipped_files=stats["skipped_files"],
            empty_files=stats["empty_files"],
            errors=stats["errors"],
        )

    def to_stats(self) -> dict[str, int]:
        """Return the historical dictionary representation."""
        return {
            "published_files": self.published_files,
            "added_chunks": self.added_chunks,
            "deleted_chunks": self.deleted_chunks,
            "removed_files": self.removed_files,
            "skipped_files": self.skipped_files,
            "empty_files": self.empty_files,
            "errors": self.errors,
        }


class SyncIndexes(SyncContractModel):
    """Health of the vector and lexical indexes after one sync attempt."""

    chroma: Literal["ok", "degraded", "failed"]
    lexical: Literal["ok", "degraded", "failed"]


class SyncScope(SyncContractModel):
    """Resolved scope exercised by one synchronization attempt."""

    requested_section: str | None
    resolved_sections: tuple[str, ...]
    index_whole_folder: bool
    included_ingestion_documents: bool


class SyncIngestion(SyncContractModel):
    """Published ingestion generation selected by one synchronization attempt."""

    source_kind: str
    indexed_generation_id: str | None


class SyncErrorLog(list[SyncError]):
    """Bounded-by-caller error sample that also remembers every code seen."""

    def __init__(self, *args: SyncError) -> None:
        super().__init__()
        self.seen_codes: set[str] = set()
        for error in args:
            self.append(error)

    def append(self, error: SyncError) -> None:
        """Append one error and remember its code."""
        self.seen_codes.add(error.code)
        super().append(error)

    def note_code(self, code: str) -> None:
        """Remember a code whose error did not fit in the sample."""
        self.seen_codes.add(code)


class SyncReport(SyncContractModel):
    """Complete versioned result consumed by machine clients."""

    contract_version: Literal[1] = SYNC_CLI_CONTRACT_VERSION
    operation: Literal["sync"] = "sync"
    status: Literal["succeeded", "partial", "failed", "locked"]
    changed: bool
    scope: SyncScope
    ingestion: SyncIngestion
    counters: SyncCounters
    indexes: SyncIndexes
    errors: tuple[SyncError, ...]
    errors_truncated: bool
    restart_required: Literal[False] = False
    recommendation: SyncRecommendation


def build_sync_report(
    *,
    counters: Mapping[str, int],
    scope: SyncScope,
    ingestion: SyncIngestion,
    indexes: SyncIndexes,
    errors: list[SyncError],
    error_codes: Collection[str] | None = None,
) -> SyncReport:
    """Derive status and recommendations from exact synchronization facts.

    Each error code has one kind (see ``classify_sync_error``), and the most
    serious kind present decides: index over configuration over source.

    - Index kind, or any index reported unhealthy: ``failed`` when nothing was
      published or removed, otherwise ``partial``; ``repair_lexical`` when the
      lexical index is unhealthy, otherwise ``retry_sync``.
    - Configuration kind (no index error, both indexes ``ok``): ``partial`` and
      ``fix_configuration``; retrying cannot resolve a missing root.
    - Source kind only (both indexes ``ok``): ``partial`` and ``check_sources``.
    - No error and both indexes ``ok``: ``succeeded`` and ``none``.

    ``error_codes`` is the full set of codes seen, independent of the bounded
    ``errors`` sample; it defaults to the codes of the sample.
    """
    counter_model = SyncCounters.from_stats(counters)
    changed = (
        counter_model.published_files
        + counter_model.removed_files
        + counter_model.added_chunks
        + counter_model.deleted_chunks
        > 0
    )
    successful_mutations = counter_model.published_files + counter_model.removed_files
    # The kinds come from every code seen during the run, not only from the
    # bounded sample, so an index error past the sample limit still counts.
    seen_codes = set(error_codes) if error_codes is not None else set()
    seen_codes.update(error.code for error in errors)
    kinds = {classify_sync_error(code) for code in seen_codes}
    indexes_healthy = indexes.chroma == "ok" and indexes.lexical == "ok"
    non_index_errors_only = (
        counter_model.errors > 0 and bool(errors) and "index" not in kinds and indexes_healthy
    )
    status: Literal["succeeded", "partial", "failed"]
    recommendation: SyncRecommendation
    if non_index_errors_only:
        status = "partial"
    elif successful_mutations == 0 and counter_model.errors > 0:
        status = "failed"
    elif successful_mutations > 0 and (
        counter_model.errors > 0 or indexes.chroma != "ok" or indexes.lexical != "ok"
    ):
        status = "partial"
    elif counter_model.errors == 0 and indexes.chroma == "ok" and indexes.lexical == "ok":
        status = "succeeded"
    else:
        status = "failed"

    if indexes.lexical != "ok":
        recommendation = "repair_lexical"
    elif non_index_errors_only and "configuration" in kinds:
        recommendation = "fix_configuration"
    elif non_index_errors_only:
        # The error samples name the unreadable sources; retrying cannot help.
        recommendation = "check_sources"
    elif counter_model.errors > 0:
        recommendation = "retry_sync"
    else:
        recommendation = "none"

    sampled_errors = tuple(errors[:SYNC_ERROR_SAMPLE_LIMIT])
    return SyncReport(
        status=status,
        changed=changed,
        scope=scope,
        ingestion=ingestion,
        counters=counter_model,
        indexes=indexes,
        errors=sampled_errors,
        errors_truncated=counter_model.errors > len(sampled_errors),
        recommendation=recommendation,
    )


def build_sync_failure_report(
    *,
    requested_section: str | None,
    index_whole_folder: bool,
    included_ingestion_documents: bool,
    error: SyncError,
    status: Literal["failed", "locked"],
    recommendation: Literal["retry_sync", "none"],
) -> SyncReport:
    """Build a no-mutation report for validation, lock, or exception failures."""
    index_status: Literal["ok", "failed"] = "ok" if status == "locked" else "failed"
    return SyncReport(
        status=status,
        changed=False,
        scope=SyncScope(
            requested_section=requested_section,
            resolved_sections=(),
            index_whole_folder=index_whole_folder,
            included_ingestion_documents=included_ingestion_documents,
        ),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        counters=SyncCounters(
            published_files=0,
            added_chunks=0,
            deleted_chunks=0,
            removed_files=0,
            skipped_files=0,
            empty_files=0,
            errors=1,
        ),
        indexes=SyncIndexes(chroma=index_status, lexical=index_status),
        errors=(error,),
        errors_truncated=False,
        recommendation=recommendation,
    )


__all__ = [
    "CONFIGURATION_ERROR_CODES",
    "SOURCE_ERROR_CODES",
    "SYNC_CLI_CONTRACT_VERSION",
    "SYNC_ERROR_TEXTS",
    "UNKNOWN_SYNC_ERROR_TEXT",
    "SyncErrorText",
    "SYNC_ERROR_SAMPLE_LIMIT",
    "SyncErrorLog",
    "SYNC_RECOMMENDATION_ADVICE",
    "SyncErrorKind",
    "SyncRecommendation",
    "SyncCounters",
    "SyncError",
    "SyncIndexes",
    "SyncIngestion",
    "SyncReport",
    "SyncScope",
    "build_sync_failure_report",
    "build_sync_report",
    "classify_sync_error",
]
