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

"""
Cortex - Markdown Chunker
Splits .md files into semantically meaningful chunks with metadata.
"""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from chunker_utils import (
    ChunkResult,
    build_contract_metadata,
    compute_hash,
    get_relative_path,
    get_section,
    normalize_rfc3339,
    sha256_bytes,
    split_fixed_size,
    storage_metadata,
)
from config import (
    CHUNK_MIN_CHARS,
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    CHUNKING_CONTRACT_VERSION,
    FRESHNESS_CONTRACT_ID,
    FRESHNESS_CONTRACT_VERSION,
    KB_PATH,
    MAX_MARKDOWN_FILE_SIZE_BYTES,
    require_kb_path,
)

MAX_CHARS = CHUNK_SIZE
OVERLAP_CHARS = CHUNK_OVERLAP

# Skip files larger than this (bytes) - avoids loading huge index pages
MAX_FILE_SIZE_BYTES = MAX_MARKDOWN_FILE_SIZE_BYTES
# A note whose body after front matter is shorter than this yields no chunk.
MIN_MARKDOWN_BODY_CHARS = 20


# Keep private aliases so existing tests can import them
_compute_hash = compute_hash
_split_fixed_size = split_fixed_size


# The closing fence is "---" alone on its line; "----" or "---text" is content.
_BYTE_ORDER_MARK = "\ufeff"
_FRONTMATTER_CLOSING_FENCE = re.compile(r"\n---(?=\r?\n|\Z)")


def _parse_frontmatter(content: str) -> tuple[dict[str, object], str]:
    """
    Extract YAML frontmatter from markdown content.
    Returns (metadata_dict, remaining_content).
    """
    metadata: dict[str, object] = {}
    # A leading byte order mark would hide the opening fence. Only the parsing
    # view is stripped; hashes and chunk ids are computed from the raw bytes.
    content = content.removeprefix(_BYTE_ORDER_MARK)
    if not content.startswith("---"):
        return metadata, content

    closing = _FRONTMATTER_CLOSING_FENCE.search(content, 3)
    if closing is None:
        return metadata, content
    end = closing.start()

    frontmatter = content[3:end].strip()
    body = content[end + 4 :].lstrip("\n")

    for line in frontmatter.splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            raw_value = value.strip()
            try:
                metadata[key.strip()] = json.loads(raw_value)
            except json.JSONDecodeError:
                metadata[key.strip()] = raw_value.strip("'\"")

    return metadata, body


def markdown_body_is_empty(content: str) -> bool:
    """Return whether a note holds too little body text to yield any chunk.

    This is the chunker's own emptiness rule, exposed so that a diagnostic can
    apply it without chunking.
    """
    _frontmatter, body = _parse_frontmatter(content)
    return len(body.strip()) < MIN_MARKDOWN_BODY_CHARS


_LINE_WITH_END_RE = re.compile(r"[^\r\n]*(?:\r\n|\n|\r)")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HEADER_LINE_RE = re.compile(r"^(#{1,3} .*\S)\s*$")


def _iter_verbatim_lines(content: str) -> Iterator[tuple[int, str]]:
    """Yield (start_offset, raw_line) strictly on LF/CRLF/CR boundaries."""
    pos = 0
    for match in _LINE_WITH_END_RE.finditer(content):
        yield match.start(), match.group(0)
        pos = match.end()
    if pos < len(content):
        yield pos, content[pos:]


def _closes_fence(line_body: str, fence_char: str, fence_len: int) -> bool:
    stripped_lead = line_body.lstrip(" ")
    leading_spaces = len(line_body) - len(stripped_lead)
    if leading_spaces > 3 or not stripped_lead.startswith(fence_char * fence_len):
        return False
    index = fence_len
    while index < len(stripped_lead) and stripped_lead[index] == fence_char:
        index += 1
    return stripped_lead[index:].strip(" \t") == ""


def _split_by_headers(content: str) -> list[tuple[str, str]]:
    """
    Partition Markdown at H1-H3 outside code fences while preserving every source character.

    Returns (header metadata, exact source span) tuples. The header remains in
    the exact span so joining the second tuple items reconstructs ``content``.
    """
    matches: list[tuple[int, str]] = []
    fence_char: str | None = None
    fence_len = 0

    for offset, raw_line in _iter_verbatim_lines(content):
        line_body = raw_line.rstrip("\r\n")
        if fence_char is not None:
            if _closes_fence(line_body, fence_char, fence_len):
                fence_char = None
                fence_len = 0
            continue
        fence_match = _FENCE_OPEN_RE.match(line_body)
        if fence_match is not None:
            marker, info = fence_match.group(1), fence_match.group(2)
            # CommonMark forbids backticks in a backtick fence info string.
            if marker[0] == "`" and "`" in info:
                continue
            fence_char = marker[0]
            fence_len = len(marker)
            continue
        header_match = _HEADER_LINE_RE.match(line_body)
        if header_match is not None:
            matches.append((offset, header_match.group(1).strip()))

    if not matches:
        return [("", content)]

    parts: list[tuple[str, str]] = []
    first_offset = matches[0][0]
    if first_offset > 0:
        parts.append(("", content[:first_offset]))
    for index, (start, header) in enumerate(matches):
        end = matches[index + 1][0] if index + 1 < len(matches) else len(content)
        parts.append((header, content[start:end]))
    return parts


def _merged_header(sections: list[tuple[str, str]]) -> str:
    """Join distinct non-empty headers in source order, within metadata limits."""
    headers: list[str] = []
    seen: set[str] = set()
    for header, _span in sections:
        if header and header not in seen:
            headers.append(header)
            seen.add(header)
    return " | ".join(headers)[:300]


def _merge_small_header_sections(
    sections: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Greedily merge adjacent exact spans under the minimum chunk size."""
    groups: list[list[tuple[str, str]]] = []
    pending: list[tuple[str, str]] = []
    pending_chars = 0

    for section in sections:
        pending.append(section)
        pending_chars += len(section[1])
        if pending_chars >= CHUNK_MIN_CHARS:
            groups.append(pending)
            pending = []
            pending_chars = 0

    if pending:
        if groups:
            groups[-1].extend(pending)
        else:
            groups.append(pending)

    return [
        (_merged_header(group), "".join(span for _header, span in group))
        for group in groups
    ]


def chunk_markdown_file(file_path: Path) -> ChunkResult:
    """
    Chunk a single markdown file into searchable pieces with metadata.

    Returns a typed result containing chunk dicts on success:
    {
            "id": str,           # "relative/path.md::<hash>::v4::0"
        "text": str,         # chunk content
        "metadata": {
            "path": str,
            "section": str,
            "title": str,
            "header": str,
            "chunk_index": int,
            "file_hash": str,
        }
    }
    """
    # Skip files that are too large
    try:
        source_stat = file_path.stat()
        if source_stat.st_size > MAX_FILE_SIZE_BYTES:
            return ChunkResult(status="too_large")
    except OSError as exc:
        return ChunkResult(status="read_error", error=str(exc))

    try:
        raw_bytes = file_path.read_bytes()
        raw_content = raw_bytes.decode("utf-8", errors="strict")
    except (OSError, UnicodeDecodeError) as exc:
        return ChunkResult(status="read_error", error=str(exc))

    # Preserve the legacy MD5 domain solely to skip unchanged legacy rows in B1.
    file_hash = compute_hash(raw_content.replace("\r\n", "\n").replace("\r", "\n"))
    content_hash = sha256_bytes(raw_bytes)
    frontmatter, body = _parse_frontmatter(raw_content)
    kb_path = require_kb_path(KB_PATH)
    section = get_section(file_path, kb_path)
    rel_path = get_relative_path(file_path, kb_path)

    explicit_content_hash = frontmatter.get("content_hash")
    contract_content_hash = (
        explicit_content_hash.lower()
        if isinstance(explicit_content_hash, str)
        and re.fullmatch(r"[0-9a-fA-F]{64}", explicit_content_hash)
        else content_hash
    )
    captured_at = datetime.now(UTC)
    try:
        file_modified_at = normalize_rfc3339(
            datetime.fromtimestamp(source_stat.st_mtime, UTC)
        )
    except (OSError, OverflowError, ValueError):
        # A date Python refuses (1601, for one) leaves the file without a date.
        file_modified_at = None
    contract = build_contract_metadata(
        frontmatter,
        default_source_kind="note",
        rel_path=rel_path,
        section=section,
        fallback_title=file_path.stem,
        content_hash=contract_content_hash,
        captured_at=captured_at,
    )

    if len(body.strip()) < MIN_MARKDOWN_BODY_CHARS:
        return ChunkResult(status="empty")

    header_sections = _merge_small_header_sections(_split_by_headers(body))
    chunks = []
    chunk_index = 0

    for header, exact_section in header_sections:
        sub_chunks = split_fixed_size(
            exact_section,
            MAX_CHARS,
            OVERLAP_CHARS,
            CHUNK_MIN_CHARS,
        )

        for sub_chunk in sub_chunks:
            if not sub_chunk.strip():
                continue
            chunks.append(
                {
                    "id": (
                        f"{rel_path}::{content_hash}::"
                        f"{CHUNKING_CONTRACT_VERSION}::{chunk_index}"
                    ),
                    "text": sub_chunk,
                    "metadata": storage_metadata(
                        contract,
                        chunk_index=chunk_index,
                        extras={
                            "header": header,
                            "file_hash": file_hash,
                            "file_content_hash": content_hash,
                            "file_modified_at": file_modified_at,
                            "contract_id": FRESHNESS_CONTRACT_ID,
                            "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
                            "chunking_contract_version": CHUNKING_CONTRACT_VERSION,
                        },
                    ),
                }
            )
            chunk_index += 1

    if not chunks:
        return ChunkResult(status="empty")
    expected_chunk_count = len(chunks)
    for chunk in chunks:
        metadata = chunk["metadata"]
        if isinstance(metadata, dict):
            metadata["expected_chunk_count"] = expected_chunk_count
    return ChunkResult(status="ok", chunks=chunks)
