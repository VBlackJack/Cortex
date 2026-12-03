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
"""Expand Confluence children macros into explicit HTML page links."""
from __future__ import annotations

import re
from collections.abc import Sequence
from html import escape
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from confluence_writer.models import RemotePage

CHILDREN_MACRO_NAMES = frozenset({"children", "ui-children", "ui-children-cards"})

_MACRO_START_RE = re.compile(r"<ac:structured-macro(?=\s|/|>)", re.IGNORECASE)
_MACRO_CLOSE_RE = re.compile(r"</ac:structured-macro\s*>", re.IGNORECASE)
_MACRO_NAME_ATTR_RE = re.compile(
    r"""\bac:name\s*=\s*(?:"([^"]*)"|'([^']*)')""",
    re.IGNORECASE,
)


def _find_open_tag_end(xhtml: str, start: int) -> tuple[int, bool] | None:
    """Return ``(end_index_exclusive, self_closing)`` for an opening macro tag."""
    in_quote: str | None = None
    index = start
    length = len(xhtml)
    while index < length:
        char = xhtml[index]
        if in_quote is not None:
            if char == in_quote:
                in_quote = None
        elif char in ('"', "'"):
            in_quote = char
        elif char == ">":
            before = xhtml[start:index].rstrip()
            return index + 1, before.endswith("/")
        index += 1
    return None


def _extract_macro_name(open_tag: str) -> str | None:
    match = _MACRO_NAME_ATTR_RE.search(open_tag)
    if match is None:
        return None
    raw = match.group(1) if match.group(1) is not None else match.group(2)
    normalized = raw.strip().casefold()
    return normalized or None


def _find_macro_end(xhtml: str, start: int) -> int | None:
    """Return exclusive end index of a macro element, balancing nested macros."""
    open_info = _find_open_tag_end(xhtml, start)
    if open_info is None:
        return None
    cursor, self_closing = open_info
    if self_closing:
        return cursor
    depth = 1
    while depth > 0:
        next_open = _MACRO_START_RE.search(xhtml, cursor)
        next_close = _MACRO_CLOSE_RE.search(xhtml, cursor)
        if next_close is None:
            return None
        if next_open is not None and next_open.start() < next_close.start():
            nested_info = _find_open_tag_end(xhtml, next_open.start())
            if nested_info is None:
                return None
            cursor, nested_self_closing = nested_info
            if not nested_self_closing:
                depth += 1
        else:
            depth -= 1
            cursor = next_close.end()
    return cursor


def _render_children_list(direct_children: Sequence[RemotePage]) -> str:
    sorted_children = sorted(
        direct_children,
        key=lambda child: (child.title.casefold(), child.page_id),
    )
    items = "".join(
        f'<li><a href="{escape(child.canonical_uri, quote=True)}">'
        f"{escape(child.title, quote=True)}</a></li>"
        for child in sorted_children
    )
    return f"<ul>{items}</ul>"


def has_children_macro(xhtml: str) -> bool:
    """Return True when Storage Format XHTML contains a supported children macro."""
    if "structured-macro" not in xhtml.casefold():
        return False
    cursor = 0
    while True:
        match = _MACRO_START_RE.search(xhtml, cursor)
        if match is None:
            return False
        open_info = _find_open_tag_end(xhtml, match.start())
        if open_info is None:
            return False
        open_end, _ = open_info
        macro_name = _extract_macro_name(xhtml[match.start():open_end])
        if macro_name in CHILDREN_MACRO_NAMES:
            return True
        cursor = open_end


def expand_children_macros(xhtml: str, direct_children: Sequence[RemotePage]) -> str:
    """Replace supported children macros with sorted HTML links to direct children."""
    if not direct_children or "structured-macro" not in xhtml.casefold():
        return xhtml
    rendered_list = _render_children_list(direct_children)
    parts: list[str] = []
    cursor = 0
    changed = False
    while True:
        match = _MACRO_START_RE.search(xhtml, cursor)
        if match is None:
            break
        macro_start = match.start()
        open_info = _find_open_tag_end(xhtml, macro_start)
        if open_info is None:
            break
        open_end, _ = open_info
        macro_name = _extract_macro_name(xhtml[macro_start:open_end])
        if macro_name in CHILDREN_MACRO_NAMES:
            macro_end = _find_macro_end(xhtml, macro_start)
            if macro_end is None:
                cursor = open_end
                continue
            parts.append(xhtml[cursor:macro_start])
            parts.append(rendered_list)
            cursor = macro_end
            changed = True
        else:
            cursor = open_end
    if not changed:
        return xhtml
    parts.append(xhtml[cursor:])
    return "".join(parts)
