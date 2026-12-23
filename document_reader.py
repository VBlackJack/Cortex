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
"""Read an indexed document back from its passages. No file is ever opened.

The result is data: the caller words it. Nothing here imports the server or the
MCP library.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from config import CHUNK_OVERLAP
from document_view import (
    first_passage_id,
    heading_title,
    modified_date,
    needs_heading_title,
    page_url,
    stored_title,
)

READ_DEFAULT_CHARS = 6000
READ_MIN_CHARS = 500
READ_MAX_CHARS = 20_000
_FETCH_SLICE = 40
_GROUP_SEPARATOR = "\n\n"
_DEFAULT_KIND = "note"

_Record = tuple[str, Mapping[str, Any]]


@dataclass(frozen=True)
class DocumentPages:
    """Consecutive parts of one document, joined, not yet sanitized."""

    path: str
    title: str
    date: str
    url: str
    first: int
    last: int
    total: int
    text: str
    next_part: int | None
    shared_path_kind: str | None
    """The source kind to repeat, when another document has the same path."""


@dataclass(frozen=True)
class ReadProblem:
    """Why nothing can be shown."""

    code: Literal["not_found", "several_kinds", "part_out_of_range"]
    kinds: tuple[str, ...] = ()
    total: int = 0


def join_passages(previous: str, previous_header: object, text: str, header: object) -> str:
    """Return what to append after ``previous`` so that the two read as one text.

    Passages of one heading group overlap, but each was stripped after the cut:
    the text they share is found, never counted. Two groups do not overlap.
    """
    if header == previous_header:
        for size in range(min(CHUNK_OVERLAP, len(text), len(previous)), 0, -1):
            if previous.endswith(text[:size]):
                return text[size:]
    return _GROUP_SEPARATOR + text


def _kind(metadata: Mapping[str, Any]) -> str:
    return str(metadata.get("source_kind") or _DEFAULT_KIND)


def _index(record: _Record) -> int:
    passage_id, metadata = record
    stored = metadata.get("chunk_index")
    if isinstance(stored, int):
        return stored
    suffix = passage_id.rpartition("::")[2]
    return int(suffix) if suffix.isdigit() else 0


def _captured(group: list[_Record]) -> str:
    return max(str(metadata.get("captured_at") or "") for _id, metadata in group)


def _is_complete(group: list[_Record]) -> bool:
    return group[0][1].get("expected_chunk_count") == len(group)


def _latest_version(records: list[_Record]) -> list[_Record]:
    """Keep one version of the file: an interrupted update can leave two."""
    versions: dict[str, list[_Record]] = {}
    for record in records:
        versions.setdefault(record[0].rpartition("::")[0], []).append(record)
    complete = [group for group in versions.values() if _is_complete(group)]
    if complete:
        chosen = max(complete, key=_captured)
    else:
        chosen = max(versions.values(), key=lambda group: (len(group), _captured(group)))
    return sorted(chosen, key=_index)


def _texts(collection: Any, ids: list[str]) -> dict[str, str]:
    found = collection.get(ids=ids, include=["documents"])
    return dict(zip(found["ids"], found["documents"], strict=True))


def _collect(collection: Any, records: list[_Record], max_chars: int) -> tuple[str, int]:
    """Join whole parts up to ``max_chars``; return the text and how many parts it holds."""
    joined = ""
    count = 0
    previous: tuple[str, object] | None = None
    for start in range(0, len(records), _FETCH_SLICE):
        batch = records[start : start + _FETCH_SLICE]
        texts = _texts(collection, [passage_id for passage_id, _metadata in batch])
        for passage_id, metadata in batch:
            text = texts[passage_id]
            header = metadata.get("header")
            added = text if previous is None else join_passages(*previous, text, header)
            if count and len(joined) + len(added) > max_chars:
                return joined, count
            joined += added
            count += 1
            previous = (text, header)
    return joined, count


def _title(collection: Any, record: _Record) -> str:
    passage_id, metadata = record
    first_id = first_passage_id(passage_id) if needs_heading_title(metadata) else None
    if first_id is not None:
        first = _texts(collection, [first_id])
        found = heading_title(first.get(first_id, ""))
        if found:
            return found
    return stored_title(metadata)


def read_document(
    collection: Any,
    path: str,
    *,
    part: int | None,
    source_kind: str | None,
    max_chars: int,
    serves: Callable[[Mapping[str, Any]], bool],
) -> DocumentPages | ReadProblem:
    """Return the parts of ``path`` from ``part``, or why there are none."""
    stored_path = path.replace("\\", "/")
    found = collection.get(where={"path": stored_path}, include=["metadatas"])
    records: list[_Record] = [
        (passage_id, metadata)
        for passage_id, metadata in zip(found["ids"], found["metadatas"], strict=True)
        if serves(metadata)
    ]
    kinds = sorted({_kind(metadata) for _id, metadata in records})
    if source_kind is not None:
        records = [record for record in records if _kind(record[1]) == source_kind]
    elif len(kinds) > 1:
        return ReadProblem("several_kinds", kinds=tuple(kinds))
    if not records:
        return ReadProblem("not_found")
    version = _latest_version(records)
    expected = version[0][1].get("expected_chunk_count")
    total = expected if isinstance(expected, int) else _index(version[-1]) + 1
    first = 1 if part is None else part
    selected = [record for record in version if _index(record) >= first - 1]
    if first < 1 or first > total or not selected:
        return ReadProblem("part_out_of_range", total=total)
    limit = max(READ_MIN_CHARS, min(max_chars, READ_MAX_CHARS))
    text, count = _collect(collection, selected, limit)
    metadata = selected[0][1]
    return DocumentPages(
        path=stored_path,
        title=_title(collection, version[0]),
        date=modified_date(metadata),
        url=page_url(metadata),
        first=_index(selected[0]) + 1,
        last=_index(selected[count - 1]) + 1,
        total=total,
        text=text,
        next_part=_index(selected[count]) + 1 if count < len(selected) else None,
        shared_path_kind=_kind(metadata) if len(kinds) > 1 else None,
    )


__all__ = [
    "DocumentPages",
    "READ_DEFAULT_CHARS",
    "READ_MAX_CHARS",
    "READ_MIN_CHARS",
    "ReadProblem",
    "join_passages",
    "read_document",
]
