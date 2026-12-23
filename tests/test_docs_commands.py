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
"""The commands quoted by the documentation and the program, and the doc links, exist."""

from __future__ import annotations

import ast
import contextlib
import functools
import io
import re
from pathlib import Path
from typing import NamedTuple

import cli

ROOT = Path(__file__).resolve().parents[1]
# README.md is the PyPI long description, so its links are absolute.
REPOSITORY_URL = "https://github.com/VBlackJack/Cortex/blob/main/"
MINIMUM_QUOTES = 60
MINIMUM_PRINTED_QUOTES = 40
# Folders whose Python files print nothing to the people who run Cortex.
_UNSHIPPED = frozenset({"tests", "scripts", "eval", "local", "build", "dist"})
# Stands for the value an f-string puts into a quoted command.
_PLACEHOLDER = "<value>"

_FENCE = re.compile(r"^\s*```")
_SPAN = re.compile(r"`([^`]+)`")
_OPTION = re.compile(r"(?<![\w-])--[a-z][a-z0-9-]*")
_WORD = re.compile(r"[a-z][a-z-]*")
_CHOICES = re.compile(r"\{([a-z][a-z,-]*)\}")
# The choices argparse follows with an ellipsis are the operations of a command.
_OPERATIONS = re.compile(r"\{([a-z][a-z,-]*)\}\s+\.\.\.")
_LINK = re.compile(r"\]\(([^()\s]+)\)")
_HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*$")
_ANCHOR = re.compile(r'<a id="([^"]+)"></a>')


class Quote(NamedTuple):
    """One command line quoted by a page."""

    page: str
    text: str


def _pages() -> list[Path]:
    return sorted([*ROOT.glob("README*.md"), *(ROOT / "docs").rglob("*.md")])


def _split(document: str) -> tuple[list[str], str]:
    """Return the lines of the code blocks, and the text outside them."""
    code: list[str] = []
    prose: list[str] = []
    fenced = False
    for line in document.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        (code if fenced else prose).append(line)
    return code, "\n".join(prose)


def _quotes() -> list[Quote]:
    found = []
    for path in _pages():
        page = path.relative_to(ROOT).as_posix()
        code, prose = _split(path.read_text(encoding="utf-8"))
        lines = [line.split(" #")[0].split("<-")[0].strip() for line in code]
        lines += [" ".join(span.split()) for span in _SPAN.findall(prose)]
        found += [Quote(page, line) for line in lines if line.startswith("cortex ")]
    return found


@functools.cache
def _help(*words: str) -> str:
    """Return what the parser of a command prints for `--help`."""
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.suppress(SystemExit):
        cli.main([*words, "--help"])
    return output.getvalue()


def _accepted_options(command: str, arguments: list[str]) -> set[str]:
    words = [command]
    options = set(_OPTION.findall(_help(*words)))
    for argument in arguments:
        choices = _CHOICES.search(_help(*words))
        if choices and argument in choices.group(1).split(","):
            words.append(argument)
            options |= set(_OPTION.findall(_help(*words)))
    return options | {"--help"}


def _fault(quote: Quote) -> str | None:
    tokens = re.sub(r"[\[\]{}|]", " ", quote.text).split()
    command = tokens[1].rstrip(".,;:")
    # A placeholder or a root option names no command.
    if command.startswith(("<", "-")):
        return None
    commands = {name for _group, name, _summary in cli._COMMANDS}
    if not _WORD.fullmatch(command) or command not in commands:
        return f"{quote.page}: unknown command in {quote.text!r}"
    operations = _OPERATIONS.search(_help(command))
    if operations and len(tokens) > 2:
        operation = tokens[2].rstrip(".,;:")
        if _WORD.fullmatch(operation) and operation not in operations.group(1).split(","):
            return f"{quote.page}: unknown operation in {quote.text!r}"
    asked = set(_OPTION.findall(quote.text))
    if not asked:
        return None
    unknown = asked - _accepted_options(command, tokens[2:])
    if unknown:
        return f"{quote.page}: unknown option {sorted(unknown)} in {quote.text!r}"
    return None


def test_every_quoted_command_and_option_exists() -> None:
    quotes = _quotes()

    assert len(quotes) > MINIMUM_QUOTES, "Too few quotes to prove anything."
    faults = [fault for fault in map(_fault, quotes) if fault]
    assert not faults, "\n".join(faults)


def _literals(tree: ast.AST) -> list[str]:
    """Return the string literals of a module, an f-string read as one text."""
    parts: set[int] = set()
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            parts.update(map(id, node.values))
            found.append(
                "".join(
                    value.value if isinstance(value, ast.Constant) else _PLACEHOLDER
                    for value in node.values
                )
            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in parts:
                found.append(node.value)
    return found


def _printed_quotes() -> list[Quote]:
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT)
        if relative.parts[0] in _UNSHIPPED or relative.parts[0].startswith("."):
            continue
        for text in _literals(ast.parse(path.read_text(encoding="utf-8-sig"))):
            found += [
                Quote(relative.as_posix(), " ".join(span.split()))
                for span in _SPAN.findall(text)
                if span.startswith("cortex ")
            ]
    return found


def test_every_command_the_program_quotes_exists() -> None:
    quotes = _printed_quotes()

    assert len(quotes) > MINIMUM_PRINTED_QUOTES, "Too few quotes to prove anything."
    assert any("/" in quote.page for quote in quotes), "No subfolder was read."
    faults = [fault for fault in map(_fault, quotes) if fault]
    assert not faults, "\n".join(faults)


def test_the_commands_of_the_subfolders_of_docs_are_read() -> None:
    pages = {quote.page for quote in _quotes()}

    assert any(page.startswith("docs/en/") for page in pages)
    assert any(page.startswith("docs/fr/") for page in pages)


def _slug(heading: str) -> str:
    """Return the anchor that GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    document = path.read_text(encoding="utf-8")
    _code, prose = _split(document)
    found = set(_ANCHOR.findall(prose))
    for line in prose.splitlines():
        heading = _HEADING.match(line)
        if heading:
            found.add(_slug(heading.group(1)))
    return found


def test_no_relative_link_is_broken() -> None:
    broken = []
    checked = 0
    for path in _pages():
        _code, prose = _split(path.read_text(encoding="utf-8"))
        for link in _LINK.findall(_SPAN.sub("", prose)):
            if link.startswith(REPOSITORY_URL):
                base, link = ROOT, link.removeprefix(REPOSITORY_URL)
            elif re.match(r"[a-z]+:", link):
                continue
            else:
                base = path.parent
            name, _, anchor = link.partition("#")
            target = (base / name) if name else path
            checked += 1
            if not target.exists() or (anchor and anchor not in _anchors(target)):
                broken.append(f"{path.relative_to(ROOT).as_posix()}: {link}")

    assert checked, "No link was read."
    assert not broken, "\n".join(broken)
