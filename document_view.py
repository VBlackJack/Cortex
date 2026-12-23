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
"""What an answer shows about one passage, as data: title, date, heading, freshness.

Nothing here imports the server or the MCP library: the same values are worded
for an AI tool and for the console, each with its own advice.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any, Literal

from chunker import _split_by_headers
from untrusted_content import is_safe_markdown_uri

TITLE_MAX_CHARS = 200
DATE_CHARS = 10
URL_MAX_CHARS = 500
_MARKDOWN_SUFFIX = ".md"
_FIRST_LEVEL_MARK = "# "
_HEADER_SEPARATOR = " | "
_PASSAGE_ID_SEPARATOR = "::"

FreshnessNote = Literal["changed", "gone", "not_compared"]


def stored_title(metadata: Mapping[str, Any]) -> str:
    """The title of the index, or the path of a passage without one, cut when long."""
    return str(metadata.get("title") or metadata.get("path") or "")[:TITLE_MAX_CHARS]


def needs_heading_title(metadata: Mapping[str, Any]) -> bool:
    """True when the stored title of a Markdown note is only its file name."""
    path = PurePosixPath(str(metadata.get("path") or "").replace("\\", "/"))
    return path.suffix.lower() == _MARKDOWN_SUFFIX and metadata.get("title") == path.stem


def first_passage_id(passage_id: str) -> str | None:
    """The id of passage 0 of the same file version, whatever chunking made it."""
    base, separator, index = passage_id.rpartition(_PASSAGE_ID_SEPARATOR)
    return f"{base}{separator}0" if separator and index.isdigit() else None


def heading_title(first_passage: str) -> str | None:
    """The first level 1 heading of passage 0, outside a code fence."""
    for header, _span in _split_by_headers(first_passage):
        if header.startswith(_FIRST_LEVEL_MARK):
            return header[len(_FIRST_LEVEL_MARK) :].strip()[:TITLE_MAX_CHARS] or None
    return None


def starts_with_heading(passage: str, header: object) -> bool:
    """True when a passage opens on the first heading of its group."""
    first = str(header or "").split(_HEADER_SEPARATOR)[0].rstrip()
    return bool(first) and passage.partition("\n")[0].rstrip() == first


def modified_date(metadata: Mapping[str, Any]) -> str:
    """The stored UTC date, without a conversion that could move the day."""
    stored = metadata.get("updated_at") or metadata.get("file_modified_at")
    return str(stored)[:DATE_CHARS] if stored else ""


def page_url(metadata: Mapping[str, Any]) -> str:
    """The address of a collected page, only when it is safe to show.

    It stands outside the frame: free text after the host, or no end, is not shown.
    """
    uri = str(metadata.get("canonical_uri") or "")
    if len(uri) > URL_MAX_CHARS or any(character.isspace() for character in uri):
        return ""
    return uri if uri and is_safe_markdown_uri(uri) else ""


def pdf_page(metadata: Mapping[str, Any]) -> int | None:
    page = metadata.get("page")
    return page if isinstance(page, int) and page > 0 else None


def heading_line(metadata: Mapping[str, Any]) -> str:
    """The headings of the group of this passage, without their marks."""
    if pdf_page(metadata) is not None:
        return ""
    headers = str(metadata.get("header") or "").split(_HEADER_SEPARATOR)
    bare = (header.lstrip("#").strip() for header in headers)
    return _HEADER_SEPARATOR.join(header for header in bare if header)


def part_numbers(metadata: Mapping[str, Any]) -> tuple[int | None, int | None]:
    """The part this passage is, and how many parts its document has."""
    index = metadata.get("chunk_index")
    total = metadata.get("expected_chunk_count")
    return (
        index + 1 if isinstance(index, int) else None,
        total if isinstance(total, int) and total > 0 else None,
    )


def freshness_note(verdict: object) -> FreshnessNote | None:
    """What there is to say about one hit; nothing when the file is unchanged."""
    if verdict == "fresh":
        return None
    if verdict == "stale":
        return "changed"
    if verdict == "missing":
        return "gone"
    return "not_compared"


__all__ = [
    "DATE_CHARS",
    "FreshnessNote",
    "TITLE_MAX_CHARS",
    "URL_MAX_CHARS",
    "first_passage_id",
    "freshness_note",
    "heading_line",
    "heading_title",
    "modified_date",
    "needs_heading_title",
    "page_url",
    "part_numbers",
    "pdf_page",
    "starts_with_heading",
    "stored_title",
]
