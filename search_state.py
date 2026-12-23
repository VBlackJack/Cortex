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
"""The state of the index that a search answer has to mention, as data.

Reading it costs no walk of the documents folder: the record of the last update,
and one look at each configured section folder, which is given up after a short
wait when a network server does not answer. No wording lives here, and
nothing imports the server or the MCP library.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from config import INGESTION_DOCUMENT_SECTION
from folder_probe import (
    FOLDER_CHECK_TIMEOUT_SECONDS,
    UNANSWERED_FOLDER_MEMORY_SECONDS,
    are_folders,
)
from folder_probe import unanswered_folders as _unanswered
from index_record import IndexRecord, is_usable, load_record, parse_time
from section_roots import section_root

INDEX_AGE_NOTICE_DAYS = 7
NoticeCode = Literal[
    "folder_unreachable",
    "index_old",
    "index_date_unknown",
    "sections_missing",
    "keyword_search_unavailable",
    "no_keyword_match",
]


@dataclass(frozen=True)
class Notice:
    """One thing to tell above the results of a search."""

    code: NoticeCode
    days: int = 0
    sections: tuple[str, ...] = ()


@dataclass(frozen=True)
class SourceLayout:
    """The settings that say where the documents are."""

    kb_path: str | None
    index_whole_folder: bool
    included_sections: frozenset[str]
    section_roots: Mapping[str, str]


def folder_unreachable(layout: SourceLayout) -> bool:
    """True when a documents folder is set and cannot be reached."""
    return bool(layout.kb_path) and not _are_folders([Path(str(layout.kb_path))])[0]


def _are_folders(paths: Sequence[Path]) -> list[bool]:
    """Look at the folders with the limit and the memory of this module."""
    return are_folders(paths, timeout=FOLDER_CHECK_TIMEOUT_SECONDS, unanswered=_unanswered)


def missing_sections(layout: SourceLayout) -> tuple[str, ...]:
    """Configured sections whose folder is not there; none without sections."""
    if layout.index_whole_folder or not layout.kb_path:
        return ()
    documents = Path(layout.kb_path)
    names = sorted(layout.included_sections)
    found = _are_folders(
        [section_root(documents, name, layout.section_roots) for name in names]
    )
    return tuple(name for name, there in zip(names, found, strict=True) if not there)


def in_missing_section(path: str, notices: Sequence[Notice]) -> bool:
    """True when the document is in a section whose folder a notice says is gone.

    The path is compared, not the stored section, which a change of mode leaves behind.
    """
    return any(
        path.startswith(f"{name}/")
        for notice in notices
        if notice.code == "sections_missing"
        for name in notice.sections
    )


def _collected_times(record: IndexRecord) -> Iterable[object]:
    """The collected pages often have no folder, so no run stamps their section."""
    last = record.last_update or {}
    if not last.get("ingestion_generation"):
        return []
    if record.sections:
        return record.sections.values()
    if is_usable(last.get("result"), last.get("recommendation")):
        return [last.get("completed_at")]
    return []


def last_update_time(
    record: IndexRecord,
    section: str | None,
    collected_section: str = INGESTION_DOCUMENT_SECTION,
) -> datetime | None:
    """When the searched part of the index was last updated, if that was recorded."""
    recorded: Iterable[object]
    if section is None:
        recorded = record.sections.values()
    elif section == collected_section and section not in record.sections:
        recorded = _collected_times(record)
    else:
        recorded = [record.sections.get(section)]
    times = [when for when in map(parse_time, recorded) if when is not None]
    return max(times) if times else None


def _age_notice(
    record: IndexRecord, section: str | None, collected_section: str, now: datetime
) -> Notice | None:
    updated = last_update_time(record, section, collected_section)
    if updated is None:
        return Notice("index_date_unknown")
    age = now - updated
    if age > timedelta(days=INDEX_AGE_NOTICE_DAYS):
        return Notice("index_old", days=age.days)
    return None


def _missing_notice(
    record: IndexRecord, layout: SourceLayout, collected_section: str
) -> Notice | None:
    missing = missing_sections(layout)
    # Collected pages live in their own section, which often has no folder.
    # A mounted folder of that name also holds the user's own documents.
    collected = (record.last_update or {}).get("ingestion_generation")
    # Once an update recorded its folder, that folder is missed like any other.
    if (
        collected
        and collected_section not in layout.section_roots
        and collected_section not in record.sections
    ):
        missing = tuple(name for name in missing if name != collected_section)
    return Notice("sections_missing", sections=missing) if missing else None


def search_notices(
    *,
    record_path: Path,
    layout: SourceLayout,
    collected_section: str,
    section: str | None,
    mode: str,
    fallback_reason: str | None,
    keyword_match: bool | None,
    has_hits: bool,
    now: datetime,
) -> list[Notice]:
    """Return what is true about this search, in the order it is shown."""
    record = load_record(record_path)
    unreachable = folder_unreachable(layout)
    notices: list[Notice | None] = [
        Notice("folder_unreachable") if unreachable and has_hits else None,
        _age_notice(record, section, collected_section, now),
        None if unreachable else _missing_notice(record, layout, collected_section),
        # A failure of the reranker leaves the mode hybrid: keyword search did run.
        Notice("keyword_search_unavailable")
        if mode == "vector-only" and fallback_reason is not None
        else None,
        Notice("no_keyword_match") if keyword_match is False and has_hits else None,
    ]
    return [notice for notice in notices if notice is not None]


__all__ = [
    "FOLDER_CHECK_TIMEOUT_SECONDS",
    "INDEX_AGE_NOTICE_DAYS",
    "Notice",
    "NoticeCode",
    "SourceLayout",
    "UNANSWERED_FOLDER_MEMORY_SECONDS",
    "folder_unreachable",
    "in_missing_section",
    "last_update_time",
    "missing_sections",
    "search_notices",
]
