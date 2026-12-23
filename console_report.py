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
"""What a person reads on the console about an update.

Nothing here loads the index or the model: the caller hands over the finished
report and the few facts about this computer that the report does not hold.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from index_record import LEXICAL_FILE_NAME
from sync_contract import (
    SYNC_ERROR_TEXTS,
    SYNC_RECOMMENDATION_ADVICE,
    UNKNOWN_SYNC_ERROR_TEXT,
    SyncError,
    SyncReport,
    classify_sync_error,
)
from untrusted_content import sanitize_inline_metadata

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


def problem_name(error: SyncError, context: UpdateContext) -> str:
    """Name what an error is about, as the answer of ``cortex_sync`` does."""
    fixed = SYNC_ERROR_TEXTS.get(error.code, UNKNOWN_SYNC_ERROR_TEXT).what
    if fixed is not None:
        return fixed
    if error.path is None:
        return "update"
    if error.code == "section_unavailable":
        section = context.section_folders.get(os.path.normcase(error.path))
        if section is not None:
            return sanitize_inline_metadata(section)
    path = Path(error.path)
    root = context.documents_root
    if error.code == "lexical_publication_failed" and path.name == LEXICAL_FILE_NAME:
        return "index"
    if not path.is_absolute():
        shown = path.as_posix()
    elif root is not None and path.is_relative_to(root):
        shown = path.relative_to(root).as_posix()
    else:
        shown = path.name
    if shown in {"", "."}:
        return "documents folder"
    return sanitize_inline_metadata(shown)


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
    names = [problem_name(error, context) for error in errors]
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
