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
"""What a person reads on the console about an update or a search.

Nothing here loads the index or the model: the caller hands over the finished
report or the results, and the few facts about this computer that they do not hold.
"""

from __future__ import annotations

import os
import re
import shutil
import textwrap
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from itertools import dropwhile
from pathlib import Path
from typing import Any, TextIO

from document_view import (
    heading_line,
    modified_date,
    page_url,
    part_numbers,
    pdf_page,
    stored_title,
)
from mcp_answers import notice_line
from search_command import TOP_K_LIMIT
from search_state import Notice
from sync_contract import (
    SYNC_ERROR_TEXTS,
    SYNC_RECOMMENDATION_ADVICE,
    UNKNOWN_SYNC_ERROR_TEXT,
    SyncError,
    SyncReport,
    classify_sync_error,
    problem_name,
)
from untrusted_content import strip_stealth_controls

# A running count is written about this many times per section when it cannot be
# rewritten in place.
PROGRESS_STEPS = 10
_PROBLEM_LIMIT = 20
_NAME_COLUMN_LIMIT = 40
_NAME_GAP = 4
_LONG_NAME_GAP = 2
_SECONDS_PER_MINUTE = 60
# The errors whose path is a folder of this computer.
_FOLDER_CODES = frozenset(
    {"folder_unreadable", "section_unavailable", "vault_empty", "vault_unavailable"}
)
# Failures whose exception text says what happened, and often the way out.
_EXCEPTION_TEXT_CODES = frozenset(
    {
        "data_migration_required",
        "incompatible_index",
        "inconsistent_generation",
        "invalid_configuration",
    }
)
_PLAIN_ARGUMENT = re.compile(r"[\w.-]+")

_LOCKED = (
    "Another update or a Confluence download is running (Cortex Companion, a scheduled "
    "update or an AI tool). Nothing was changed.\n"
    "Next: run cortex sync again in a few minutes"
)
_NOT_UPDATED = "The index was not updated"
_NEXT_OTHER_DOCUMENTS = (
    "Next: add documents there, or choose another folder: cortex config set --kb-path FOLDER"
)
_NEXT_OTHER_SECTIONS = "Next: add documents there, or search another folder: cortex sections"
_NEXT_DOCUMENTS_FOLDER = (
    "Next: restore the folder, or choose another one: cortex config set --kb-path FOLDER"
)
_NEXT_ADD_SECTION = "Next: restore the folder, or search another one: cortex sections add NAME"
_NEXT_REMOVE_SECTION = "Next: restore the folder, or run: cortex sections remove {name}"
_NEXT_REMOVE_SECTIONS = (
    "Next: restore these folders, or for each one run: cortex sections remove NAME"
)
_NEXT_DOWNLOAD_SETTINGS = (
    "Next: correct the settings of the Confluence download ({path}), then run: cortex sync"
)
_WHOLE_FOLDER_HAS_NO_SECTION = (
    "The whole documents folder is updated at once: it has no sections. Run: cortex sync"
)


@dataclass(frozen=True)
class UpdateContext:
    """The facts about this computer that the words of an update need."""

    documents_root: Path | None
    section_folders: Mapping[str, str]
    """Name of each section, by its case-normalized folder."""
    configured_sections: Collection[str]
    log_path: Path
    ingestion_config_path: Path


@dataclass(frozen=True)
class ConsoleText:
    """What to write, and on which of the two streams."""

    text: str
    on_error: bool = False


class ProgressLine:
    """The running count of one update, on the error stream.

    The counter restarts with each section, so the finished ones are added: the
    first number never goes down.
    """

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._in_place = stream.isatty()
        self._finished = 0
        self._width = 0

    def update(self, current: int, total: int) -> None:
        """Show how far the section being read has come."""
        if total == 0:
            return
        text = f"Reading documents: {self._finished + current} of {self._finished + total}"
        if current == total:
            self._finished += total
        if self._in_place:
            self._stream.write("\r" + text.ljust(self._width))
            self._width = len(text)
        elif current == total or current % max(1, total // PROGRESS_STEPS) == 0:
            self._stream.write(text + "\n")
        self._stream.flush()

    def erase(self) -> None:
        """Clear the line rewritten in place, so that what follows starts clean."""
        if self._width:
            self._stream.write("\r" + " " * self._width + "\r")
            self._stream.flush()
            self._width = 0


def _counted(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _duration(seconds: float) -> str:
    whole = int(seconds)
    if whole < 1:
        return "in less than 1 s"
    if whole < _SECONDS_PER_MINUTE:
        return f"in {whole} s"
    minutes, rest = divmod(whole, _SECONDS_PER_MINUTE)
    return f"in {minutes} min {rest} s"


def _problem_sentence(error: SyncError) -> str:
    text = SYNC_ERROR_TEXTS.get(error.code, UNKNOWN_SYNC_ERROR_TEXT)
    sentence = f"{text.problem}. {text.consequence}" if text.consequence else text.problem
    if error.code in _FOLDER_CODES and error.path and Path(error.path).is_absolute():
        sentence += f" ({error.path})"
    return sentence


def _problem_lines(report: SyncReport, context: UpdateContext) -> list[str]:
    total = report.counters.errors
    if total == 0:
        return []
    # Missing folders and settings come first: they must not hide behind files.
    errors = sorted(
        report.errors, key=lambda error: classify_sync_error(error.code) != "configuration"
    )[:_PROBLEM_LIMIT]
    names = [
        problem_name(error, context.documents_root, context.section_folders)
        for error in errors
    ]
    width = min(max((len(name) for name in names), default=0), _NAME_COLUMN_LIMIT)
    lines = [_counted(total, "problem:", "problems:")]
    for name, error in zip(names, errors, strict=True):
        column = (
            name.ljust(width + _NAME_GAP) if len(name) <= width else name + " " * _LONG_NAME_GAP
        )
        lines.append(f"  {column}{_problem_sentence(error)}")
    if total > len(errors):
        lines.append(f"... and {total - len(errors)} more")
    return lines


def _advice(report: SyncReport) -> list[str]:
    if report.recommendation == "none":
        return []
    advice = SYNC_RECOMMENDATION_ADVICE[report.recommendation]
    return [f"Next: {advice[0].lower()}{advice[1:]}"]


def _quoted(name: str) -> str:
    return name if _PLAIN_ARGUMENT.fullmatch(name) else f'"{name}"'


def _next_step(report: SyncReport, context: UpdateContext) -> list[str]:
    if report.recommendation != "fix_configuration":
        return _advice(report)
    codes = {error.code for error in report.errors}
    if "vault_unavailable" in codes:
        return [_NEXT_DOCUMENTS_FOLDER]
    missing = sorted(
        {
            context.section_folders[os.path.normcase(error.path)]
            for error in report.errors
            if error.code == "section_unavailable"
            and error.path is not None
            and os.path.normcase(error.path) in context.section_folders
        }
    )
    if missing:
        if set(missing) == set(context.configured_sections):
            return [_NEXT_ADD_SECTION]
        if len(missing) == 1:
            return [_NEXT_REMOVE_SECTION.format(name=_quoted(missing[0]))]
        return [_NEXT_REMOVE_SECTIONS]
    if "invalid_configuration" in codes:
        return [_NEXT_DOWNLOAD_SETTINGS.format(path=context.ingestion_config_path)]
    return _advice(report)


def _without_text_line(count: int) -> list[str]:
    if count == 0:
        return []
    if count == 1:
        return ["1 file has no text or is too large: it cannot be searched."]
    return [f"{count} files have no text or are too large: they cannot be searched."]


def _nothing_found(report: SyncReport, context: UpdateContext) -> list[str]:
    if report.scope.index_whole_folder:
        return [
            f"No Markdown or PDF document was found in {context.documents_root}.",
            _NEXT_OTHER_DOCUMENTS,
        ]
    names = sorted(report.scope.resolved_sections)
    where = "section" if len(names) == 1 else "sections"
    return [
        f"No Markdown or PDF document was found in the {where} {', '.join(names)}.",
        _NEXT_OTHER_SECTIONS,
    ]


def _first_line(report: SyncReport, files: int, seconds: float) -> str:
    counters = report.counters
    if report.status == "failed":
        return f"{_NOT_UPDATED}."
    if files == 0:
        return "Nothing was updated."
    if counters.published_files + counters.removed_files > 0:
        return (
            f"Updated {_counted(counters.published_files, 'file', 'files')}, "
            f"removed {counters.removed_files}, nothing to do for {counters.skipped_files}, "
            f"{_duration(seconds)}."
        )
    checked = _counted(counters.skipped_files, "file", "files")
    if report.status == "succeeded":
        return f"Already up to date: {checked} checked, {_duration(seconds)}."
    return f"Checked {checked}, nothing to update, {_duration(seconds)}."


def _unknown_section(report: SyncReport, context: UpdateContext) -> str:
    if report.scope.index_whole_folder:
        return _WHOLE_FOLDER_HAS_NO_SECTION
    sections = ", ".join(sorted(context.configured_sections))
    return f'There is no section "{report.scope.requested_section}". Sections: {sections}.'


def _exception_text(report: SyncReport, failure: str, context: UpdateContext) -> str:
    code = report.errors[0].code
    if code in _EXCEPTION_TEXT_CODES:
        text = failure
    else:
        entry = SYNC_ERROR_TEXTS.get(code, UNKNOWN_SYNC_ERROR_TEXT)
        text = f"{entry.problem}. {entry.consequence}".rstrip()
    lines = [f"{_NOT_UPDATED}: {text}", *_advice(report)]
    if code == "unexpected_error":
        lines.append(f"Details: {context.log_path}")
    return "\n".join(lines)


def render_update(
    report: SyncReport,
    context: UpdateContext,
    *,
    seconds: float,
    failure: str | None = None,
) -> ConsoleText:
    """Word one finished update for the person who ran it.

    ``failure`` is the text of the exception that ended the update, when one did.
    """
    if report.status == "locked":
        return ConsoleText(_LOCKED, on_error=True)
    if any(error.code == "invalid_section" for error in report.errors):
        return ConsoleText(_unknown_section(report, context), on_error=True)
    if failure is not None:
        return ConsoleText(_exception_text(report, failure, context), on_error=True)
    counters = report.counters
    files = (
        counters.published_files
        + counters.removed_files
        + counters.skipped_files
        + counters.empty_files
    )
    if report.status == "succeeded" and files == 0:
        return ConsoleText("\n".join(_nothing_found(report, context)))
    failed = report.status == "failed"
    lines = [_first_line(report, files, seconds)]
    if not failed:
        lines.extend(_without_text_line(counters.empty_files))
    problems = _problem_lines(report, context)
    lines.extend(problems)
    lines.extend(_next_step(report, context))
    if problems:
        lines.append(f"Details: {context.log_path}")
    return ConsoleText("\n".join(lines), on_error=failed)


# -- Search --------------------------------------------------------------------

SEARCH_INCOMPATIBLE_INDEX = (
    "The index was built with another version of the search model and cannot be searched. "
    "Run: cortex sync, which explains how to rebuild it."
)
SEARCH_INDEX_LOCKED = "The index is being updated. Try again in a moment."
SEARCH_FAILED = (
    "The index could not be searched. Try again. If it fails again, run: cortex doctor"
)
SEARCH_ERROR_PREFIX = "Cortex search error: "
_SEARCH_EXCERPT_CHARS = 300
_CUT_MARK = "..."
_RESULT_INDENT = "   "
_FACT_SEPARATOR = " - "
_FALLBACK_SIZE = (80, 24)
_MINIMUM_WIDTH = 20
_MARKDOWN_HEADING = re.compile(r"^ {0,3}#{1,6}(\s|$)")
_NOTHING_INDEXED = "Nothing has been indexed yet. Run: cortex sync"
_FOLDER_UNREACHABLE = (
    "The documents folder cannot be reached: the search uses the last update, which may be "
    "out of date."
)
_NEWER_MAY_BE_MISSING = "Newer documents may be missing. Run: cortex sync"
_KEYWORDS_NOT_AVAILABLE = (
    "Keyword search is not available: these results are only the nearest in meaning. "
    "Run: cortex sync"
)
_FINER_RANKING_NOT_AVAILABLE = (
    "The finer ranking is not available: these results keep the usual order."
)
_WHOLE_FOLDER_SEARCH = (
    "The whole documents folder is searched: it has no sections. "
    "Search again without --section."
)


@dataclass(frozen=True)
class SearchAsked:
    """What the person typed, the section being written as it is configured."""

    query: str
    section: str | None
    source_kind: str | None
    top_k: int


@dataclass(frozen=True)
class SearchFacts:
    """What the state of the index adds to the results of one search."""

    notices: Sequence[Notice] = ()
    updated_on: str = ""
    index_empty: bool = False
    finer_ranking_failed: bool = False


def console_width() -> int:
    """Columns of the console, 80 when they are not known."""
    return shutil.get_terminal_size(fallback=_FALLBACK_SIZE).columns


def _one_line(value: str) -> str:
    return strip_stealth_controls(value, preserve_newlines=False)


def _excerpt(text: str, *, drop_heading: bool) -> str:
    """Fold the start of a passage into one text, cut at the end of a word."""
    lines = strip_stealth_controls(text, preserve_newlines=True).strip().split("\n")
    # The headings a passage starts with are on the heading line already.
    body = list(
        dropwhile(lambda line: not line.strip() or _MARKDOWN_HEADING.match(line), lines)
    )
    if drop_heading and body:
        lines = body
    folded = " ".join(" ".join(lines).split())
    if len(folded) <= _SEARCH_EXCERPT_CHARS:
        return folded
    end = folded.rfind(" ", 0, _SEARCH_EXCERPT_CHARS + 1)
    return folded[: end if end > 0 else _SEARCH_EXCERPT_CHARS] + _CUT_MARK


def _facts_line(metadata: Mapping[str, Any]) -> str:
    facts = [_one_line(str(metadata.get("path") or ""))]
    page = pdf_page(metadata)
    if page is not None:
        facts.append(f"page {page}")
    part, total = part_numbers(metadata)
    if part is not None:
        facts.append(f"part {part} of {total}" if total else f"part {part}")
    date = modified_date(metadata)
    if date:
        facts.append(f"modified {_one_line(date)}")
    return _FACT_SEPARATOR.join(fact for fact in facts if fact)


def _result_lines(rank: int, hit: Mapping[str, Any], width: int) -> list[str]:
    metadata = hit.get("metadata") or {}
    title = _one_line(str(hit.get("display_title") or stored_title(metadata))).strip()
    details = [
        _facts_line(metadata),
        _one_line(page_url(metadata)).strip(),
        _one_line(heading_line(metadata)).strip(),
    ]
    lines = [f"{rank}. {title or 'Untitled'}"]
    lines.extend(f"{_RESULT_INDENT}{detail}" for detail in details if detail)
    excerpt = _excerpt(str(hit.get("text", "")), drop_heading=pdf_page(metadata) is None)
    lines.extend(
        textwrap.wrap(
            excerpt,
            width=max(width, _MINIMUM_WIDTH),
            initial_indent=_RESULT_INDENT,
            subsequent_indent=_RESULT_INDENT,
            break_long_words=False,
            break_on_hyphens=False,
        )
    )
    return lines


def _search_notice(notice: Notice, asked: SearchAsked, updated_on: str) -> str | None:
    """Word one notice for a person; None for a code without words here."""
    if notice.code == "folder_unreachable":
        return _FOLDER_UNREACHABLE
    if notice.code == "index_old":
        return (
            f"The index was last updated on {updated_on}: newer documents may be missing. "
            "Run: cortex sync"
        )
    if notice.code == "index_date_unknown":
        return _NEWER_MAY_BE_MISSING
    if notice.code == "sections_missing":
        names = ", ".join(_one_line(name) for name in notice.sections)
        one = len(notice.sections) == 1
        folders = "folder of the section" if one else "folders of the sections"
        return (
            f"The {folders} {names} {'is' if one else 'are'} missing: what was indexed from "
            f"{'it' if one else 'them'} may be old. Run: cortex sections"
        )
    if notice.code == "keyword_search_unavailable":
        return _KEYWORDS_NOT_AVAILABLE
    if notice.code == "no_keyword_match":
        return notice_line(
            notice, {"--section": asked.section, "--source-kind": asked.source_kind}
        )
    return None


def _nothing_found_for(asked: SearchAsked) -> str:
    found = f'Nothing found for "{_one_line(asked.query)}"'
    section = _one_line(asked.section or "")
    if section and asked.source_kind:
        return f"{found} with these filters. Search again without --section and --source-kind."
    if section:
        return f"{found} in the section {section}. Search again without --section."
    if asked.source_kind:
        return f"{found} with --source-kind {asked.source_kind}. Search again without it."
    return f"{found}. Try other words: it may not be in your documents."


def render_search(
    asked: SearchAsked,
    hits: Sequence[Mapping[str, Any]],
    facts: SearchFacts,
    *,
    width: int,
) -> ConsoleText:
    """Word the answer of one search for the person who ran it."""
    if not hits and facts.index_empty:
        return ConsoleText(_NOTHING_INDEXED)
    said = [_search_notice(notice, asked, facts.updated_on) for notice in facts.notices]
    if hits and facts.finer_ranking_failed:
        said.append(_FINER_RANKING_NOT_AVAILABLE)
    lines = list(dict.fromkeys(line for line in said if line is not None))
    if lines:
        lines.append("")
    if not hits:
        lines.append(_nothing_found_for(asked))
        return ConsoleText("\n".join(lines))
    lines.append(
        f'{_counted(len(hits), "result", "results")} for "{_one_line(asked.query)}"'
    )
    for rank, hit in enumerate(hits, 1):
        lines.append("")
        lines.extend(_result_lines(rank, hit, width))
    if asked.top_k > TOP_K_LIMIT and len(hits) == TOP_K_LIMIT:
        lines.extend(["", f"Showing {TOP_K_LIMIT} results, the maximum."])
    return ConsoleText("\n".join(lines))


def unknown_search_section(
    name: str, configured: Collection[str], *, whole_folder: bool
) -> ConsoleText:
    """Refuse a section that no search can filter on."""
    if whole_folder:
        return ConsoleText(_WHOLE_FOLDER_SEARCH, on_error=True)
    sections = ", ".join(_one_line(section) for section in sorted(configured))
    return ConsoleText(
        f'There is no section "{_one_line(name)}". Sections: {sections}.', on_error=True
    )
