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
and one look at each configured section folder. No wording lives here, and
nothing imports the server or the MCP library.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from index_record import IndexRecord, load_record, parse_time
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
    return bool(layout.kb_path) and not _is_folder(Path(str(layout.kb_path)))


def _is_folder(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def missing_sections(layout: SourceLayout) -> tuple[str, ...]:
    """Configured sections whose folder is not there; none without sections."""
    if layout.index_whole_folder or not layout.kb_path:
        return ()
    documents = Path(layout.kb_path)
    return tuple(
        name
        for name in sorted(layout.included_sections)
        if not _is_folder(section_root(documents, name, layout.section_roots))
    )


def last_update_time(record: IndexRecord, section: str | None) -> datetime | None:
    """When the searched part of the index was last updated, if that was recorded."""
    recorded: Iterable[object] = (
        record.sections.values() if section is None else [record.sections.get(section)]
    )
    times = [time for time in map(parse_time, recorded) if time is not None]
    return max(times) if times else None


def _age_notice(record: IndexRecord, section: str | None, now: datetime) -> Notice | None:
    updated = last_update_time(record, section)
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
    if (record.last_update or {}).get("ingestion_generation"):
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
        _age_notice(record, section, now),
        None if unreachable else _missing_notice(record, layout, collected_section),
        # A failure of the reranker leaves the mode hybrid: keyword search did run.
        Notice("keyword_search_unavailable")
        if mode == "vector-only" and fallback_reason is not None
        else None,
        Notice("no_keyword_match") if keyword_match is False and has_hits else None,
    ]
    return [notice for notice in notices if notice is not None]


__all__ = [
    "INDEX_AGE_NOTICE_DAYS",
    "Notice",
    "NoticeCode",
    "SourceLayout",
    "folder_unreachable",
    "last_update_time",
    "missing_sections",
    "search_notices",
]
