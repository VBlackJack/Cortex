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
"""What `cortex search` tells the person who typed it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from chromadb.errors import ChromaError

import config
import indexer
import usage_metrics
from confluence_writer.constants import EXIT_ERROR, EXIT_INVALID_INPUT, EXIT_LOCKED, EXIT_OK
from console_report import SearchAsked, SearchFacts, render_search
from data_home import CortexDataHomeError
from embedding_fingerprint import EmbeddingFingerprintMismatchError
from index_record import IndexRecord
from search_command import TOP_K_LIMIT, build_parser
from search_state import Notice, SourceLayout
from sync_command import build_parser as build_sync_parser
from tests.console_noise import without_native_warnings
from write_lock import CortexWriteLockedError

SUBPROCESS_TIMEOUT_SECONDS = 120
_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_SECTIONS = frozenset({"knowledge", "operations"})


def _hit(path: str, *, title: str = "Configuration", **metadata: Any) -> dict[str, Any]:
    text = metadata.pop("text", "The lock is released when its process ends.")
    return {
        "id": f"{path}::0",
        "text": text,
        "metadata": {"path": path, "title": title, **metadata},
    }


class _Searches:
    """Stands for the index: what a search returns and what it was asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.results = indexer.SearchResults([], mode="hybrid")
        self.sections: list[str | None] = []
        self.events: list[dict[str, Any]] = []
        self.notices: list[Notice] = []
        self.failure: Exception | None = None
        monkeypatch.setattr(indexer, "INCLUDED_SECTIONS", _SECTIONS)
        monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", False)
        monkeypatch.setattr(indexer, "search", self._search)
        monkeypatch.setattr(
            indexer, "_cli_search_notices", lambda _hits, _section: (self.notices, "2026-12-01")
        )
        monkeypatch.setattr(
            usage_metrics, "record_search_event", lambda **event: self.events.append(event)
        )

    def _search(self, _query: str, *, section: str | None, **_kwargs: object) -> Any:
        self.sections.append(section)
        if self.failure is not None:
            raise self.failure
        return self.results


@pytest.fixture
def searches(monkeypatch: pytest.MonkeyPatch) -> _Searches:
    return _Searches(monkeypatch)


def _run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, str, str]:
    code = indexer.search_main(list(arguments))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_each_result_shows_its_title_path_part_and_date(
    searches: _Searches, capsys: pytest.CaptureFixture[str]
) -> None:
    searches.results.extend(
        [
            _hit(
                "docs/en/configuration.md",
                chunk_index=3,
                expected_chunk_count=38,
                updated_at="2026-12-01T10:00:00+00:00",
                header="## Environment variables | ### Locking",
                text="# Settings\n\n## Locking\n\nThe lock is released\nwhen its process ends.",
            ),
            _hit(
                "manuals/vpn.pdf",
                page=4,
                chunk_index=6,
                expected_chunk_count=21,
                file_modified_at="2026-03-02",
                header="Page 4",
                text="Open the client.",
            ),
        ]
    )

    code, out, err = _run(capsys, "write lock")

    assert (code, err) == (EXIT_OK, "")
    assert out == (
        '2 results for "write lock"\n'
        "\n"
        "1. Configuration\n"
        "   docs/en/configuration.md - part 4 of 38 - modified 2026-12-01\n"
        "   Environment variables | Locking\n"
        "   The lock is released when its process ends.\n"
        "\n"
        "2. Configuration\n"
        "   manuals/vpn.pdf - page 4 - part 7 of 21 - modified 2026-03-02\n"
        "   Open the client.\n"
    )


def test_only_the_excerpt_wraps_and_it_is_cut_between_words() -> None:
    path = "notes/offline-installer-smoke/" + "deep-" * 12 + "note.md"
    address = "https://wiki.example.org/pages/" + "long-" * 12
    hit = _hit(path, title="A " * 60, canonical_uri=address, text="letters " * 100)

    shown = render_search(
        SearchAsked("q", None, None, 5), [hit], SearchFacts(), width=40
    ).text.split("\n")

    assert f"   {path}" in shown
    assert f"   {address}" in shown
    assert shown[2] == "1. " + ("A " * 60).strip()
    excerpt = shown[shown.index(f"   {address}") + 1 :]
    assert all(len(line) <= 40 for line in excerpt)
    assert " ".join(line.strip() for line in excerpt) == " ".join(["letters"] * 37) + "..."


def test_an_unsafe_address_and_terminal_sequences_are_not_printed() -> None:
    hit = _hit(
        "a  b.md",
        title="Red \x1b[31malert",
        canonical_uri="https://user:secret@example.org/a",
        text="# Only a heading\x1b]0;x\x07",
    )

    shown = render_search(SearchAsked("q", None, None, 5), [hit], SearchFacts(), width=80).text

    assert "\x1b" not in shown and "\x07" not in shown
    assert "secret" not in shown
    assert "\n   a  b.md\n" in shown
    assert shown.endswith("\n   # Only a heading]0;x")


@pytest.mark.parametrize(
    ("top_k", "found", "said"),
    [(50, TOP_K_LIMIT, True), (50, 3, False), (TOP_K_LIMIT, TOP_K_LIMIT, False)],
)
def test_the_maximum_is_named_only_when_it_cut_the_request(
    top_k: int, found: int, said: bool
) -> None:
    hits = [_hit(f"knowledge/{rank}.md") for rank in range(found)]

    shown = render_search(SearchAsked("q", None, None, top_k), hits, SearchFacts(), width=80).text

    assert shown.endswith("\n\nShowing 10 results, the maximum.") is said


def test_the_limit_is_the_one_of_the_search_and_is_in_both_helps() -> None:
    assert TOP_K_LIMIT == config.SEARCH_TOP_K_MAX
    for parser in (build_parser(), build_sync_parser()):
        assert "at most 10)" in " ".join(parser.format_help().split())


@pytest.mark.parametrize(
    ("arguments", "index_empty", "code", "out", "err", "asked"),
    [
        (
            ["vpn", "--section", "operations"],
            True,
            EXIT_OK,
            "Nothing has been indexed yet. Run: cortex sync\n",
            "",
            ["operations"],
        ),
        (
            ["vpn", "--section", "operations"],
            False,
            EXIT_OK,
            'Nothing found for "vpn" in the section operations. '
            "Search again without --section.\n",
            "",
            ["operations"],
        ),
        (
            ["vpn", "--section", " OPERATIONS "],
            False,
            EXIT_OK,
            'Nothing found for "vpn" in the section operations. '
            "Search again without --section.\n",
            "",
            ["operations"],
        ),
        (
            ["vpn", "--section", "x"],
            False,
            EXIT_INVALID_INPUT,
            "",
            'There is no section "x". Sections: knowledge, operations.\n',
            [],
        ),
        (
            ["vpn", "--source-kind", "doc"],
            False,
            EXIT_OK,
            'Nothing found for "vpn" with --source-kind doc. Search again without it.\n',
            "",
            [None],
        ),
        (
            ["vpn", "--source-kind", "doc", "--section", "Sources"],
            False,
            EXIT_OK,
            'Nothing found for "vpn" with these filters. '
            "Search again without --section and --source-kind.\n",
            "",
            ["sources"],
        ),
        (
            ["vpn", "--section", ""],
            False,
            EXIT_OK,
            'Nothing found for "vpn". Try other words: it may not be in your documents.\n',
            "",
            [None],
        ),
    ],
)
def test_every_way_to_find_nothing_has_its_own_answer(
    searches: _Searches,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    index_empty: bool,
    code: int,
    out: str,
    err: str,
    asked: list[str | None],
) -> None:
    searches.results.index_empty = index_empty

    assert _run(capsys, *arguments) == (code, out, err)
    assert searches.sections == asked
    assert len(searches.events) == len(asked)


@pytest.mark.parametrize(
    ("arguments", "code", "err"),
    [
        (["--section", "."], EXIT_OK, ""),
        (["--section", "sources"], EXIT_OK, ""),
        (
            ["--section", "operations"],
            EXIT_INVALID_INPUT,
            "The whole documents folder is searched: it has no sections. "
            "Search again without --section.\n",
        ),
    ],
)
def test_the_whole_folder_has_no_sections(
    searches: _Searches,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    code: int,
    err: str,
) -> None:
    monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", True)

    result = _run(capsys, "vpn", *arguments)

    assert (result[0], result[2]) == (code, err)


@pytest.mark.parametrize(
    ("failure", "code", "sentence"),
    [
        (
            EmbeddingFingerprintMismatchError({"pooling": "mean"}, {}),
            EXIT_ERROR,
            "The index was built with another version of the search model and cannot be "
            "searched. Run: cortex sync, which explains how to rebuild it.",
        ),
        (
            CortexWriteLockedError("held"),
            EXIT_LOCKED,
            "The index is being updated. Try again in a moment.",
        ),
        (CortexDataHomeError("Run: cortex register"), EXIT_ERROR, "Run: cortex register"),
        (
            config.CortexConfigError("bad key"),
            EXIT_INVALID_INPUT,
            "Cortex search error: bad key",
        ),
        (
            ChromaError("database disk image is malformed"),
            EXIT_ERROR,
            "The index could not be searched. Try again. If it fails again, run: cortex doctor",
        ),
    ],
    ids=["incompatible", "locked", "data-home", "settings", "unreadable"],
)
@pytest.mark.parametrize("command", ["search", "sync"])
def test_a_search_that_fails_says_why_in_one_sentence(
    searches: _Searches,
    capsys: pytest.CaptureFixture[str],
    command: str,
    failure: Exception,
    code: int,
    sentence: str,
) -> None:
    searches.failure = failure

    if command == "search":
        result = indexer.search_main(["vpn"])
    else:
        result = indexer.main(["--search", "vpn"])
    captured = capsys.readouterr()

    assert result == code
    assert captured.out == ""
    assert captured.err == f"{sentence}\n"
    assert searches.events == []


def test_the_sync_alias_prints_the_same_answer(
    searches: _Searches, capsys: pytest.CaptureFixture[str]
) -> None:
    searches.results.append(_hit("knowledge/offline-installer-smoke.md"))
    _code, expected, _err = _run(capsys, "vpn")

    assert indexer.main(["--search", "vpn"]) == EXIT_OK
    assert capsys.readouterr().out == expected
    assert "offline-installer-smoke.md" in expected
    assert indexer.main(["x", "--search", "vpn"]) == EXIT_INVALID_INPUT


@pytest.mark.parametrize("query", ["", "   ", "x" * 2001])
def test_the_sync_alias_refuses_a_query_instead_of_updating(
    searches: _Searches,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    query: str,
) -> None:
    monkeypatch.setattr(
        indexer, "sync_report", lambda **_kwargs: pytest.fail("an update was started")
    )

    assert indexer.main(["--search", query]) == EXIT_INVALID_INPUT
    assert "query must contain between 1 and 2000" in capsys.readouterr().err
    assert searches.sections == []


def test_each_notice_is_said_once_before_the_results(
    searches: _Searches, capsys: pytest.CaptureFixture[str]
) -> None:
    searches.results.append(_hit("knowledge/a.md"))
    searches.results.mode = "hybrid"
    searches.notices = [
        Notice("folder_unreachable"),
        Notice("index_old", days=22),
        Notice("sections_missing", sections=("procedures",)),
        Notice("keyword_search_unavailable"),
        Notice("no_keyword_match"),
    ]

    _code, out, _err = _run(capsys, "vpn", "--retrieval-mode", "rerank")

    assert out.startswith(
        "The documents folder cannot be reached: the search uses the last update, which "
        "may be out of date.\n"
        "The index was last updated on 2026-12-01: newer documents may be missing. "
        "Run: cortex sync\n"
        "The folder of the section procedures cannot be found: what was indexed from it may be "
        "old. Run: cortex sections\n"
        "Keyword search is not available: these results are only the nearest in meaning. "
        "Run: cortex sync\n"
        "No document matches these words. The excerpts below are only the nearest in "
        "meaning and may be off topic.\n"
        "The finer ranking is not available: these results keep the usual order.\n"
        "\n"
        '1 result for "vpn"\n'
    )


@pytest.mark.parametrize(
    ("record", "notice"),
    [
        (IndexRecord(), "Newer documents may be missing. Run: cortex sync"),
        (
            IndexRecord(sections={"knowledge": "2026-01-05T23:30:00+00:00"}),
            "The index was last updated on 2026-01-05: newer documents may be missing. "
            "Run: cortex sync",
        ),
    ],
    ids=["never-recorded", "old"],
)
def test_the_age_of_the_index_comes_from_its_record(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    record: IndexRecord,
    notice: str,
) -> None:
    import search_state

    results = indexer.SearchResults([_hit("knowledge/a.md")], mode="hybrid")
    monkeypatch.setattr(indexer, "search", lambda *_args, **_kwargs: results)
    monkeypatch.setattr(indexer, "load_record", lambda _path: record)
    monkeypatch.setattr(search_state, "load_record", lambda _path: record)
    monkeypatch.setattr(search_state, "missing_sections", lambda _layout: ())
    monkeypatch.setattr(usage_metrics, "record_search_event", lambda **_event: None)

    _code, out, _err = _run(capsys, "vpn")

    assert out.split("\n")[0] == notice


@pytest.mark.parametrize("found", [True, False], ids=["results", "nothing"])
@pytest.mark.parametrize("folder", ["gone", "there", None], ids=["gone", "there", "unset"])
def test_a_folder_that_cannot_be_reached_is_named(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    folder: str | None,
    found: bool,
) -> None:
    (tmp_path / "there").mkdir()
    layout = SourceLayout(
        kb_path=None if folder is None else str(tmp_path / folder),
        index_whole_folder=True,
        included_sections=frozenset(),
        section_roots={},
    )
    hits = [_hit("a.md")] if found else []
    results = indexer.SearchResults(hits, mode="hybrid")
    monkeypatch.setattr(indexer, "search", lambda *_args, **_kwargs: results)
    monkeypatch.setattr(indexer, "source_layout", lambda: layout)
    monkeypatch.setattr(indexer, "DEFAULT_LEXICAL_PATH", tmp_path / "lexical.db")
    monkeypatch.setattr(usage_metrics, "record_search_event", lambda **_event: None)

    _code, out, _err = _run(capsys, "vpn")

    notice = (
        "The documents folder cannot be reached: the search uses the last update, which "
        "may be out of date."
    )
    assert out.count(notice) == (1 if folder == "gone" else 0)
    assert out.startswith(notice) is (folder == "gone")


def test_no_control_character_of_a_document_reaches_the_console() -> None:
    hit = _hit("a.md", title="Red \x9b31malert", text="first\x85second \x9d0;x\x9c end")

    shown = render_search(SearchAsked("q", None, None, 5), [hit], SearchFacts(), width=80).text

    assert not [character for character in shown if 0x80 <= ord(character) < 0xA0]
    assert "1. Red 31malert\n" in shown
    assert shown.endswith("\n   first second 0;x end")


def _isolated_cli(tmp_path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the dispatcher on a computer where nothing was ever indexed."""
    documents = tmp_path / "documents"
    documents.mkdir(exist_ok=True)
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("CORTEX_")
    }
    for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME"):
        environment[name] = str(tmp_path / name.lower())
    environment["CORTEX_KB_PATH"] = str(documents)
    return subprocess.run(
        [sys.executable, "cli.py", *arguments],
        cwd=_REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )


def test_the_json_search_writes_one_document_and_nothing_else(tmp_path: Path) -> None:
    completed = _isolated_cli(tmp_path, "search", "vpn", "--json", "--section", "nope")

    assert completed.returncode == EXIT_OK, completed.stderr
    assert json.loads(completed.stdout) == {
        "contract_version": 1,
        "operation": "search",
        "status": "succeeded",
        "mode": "vector-only",
        "degraded": True,
        "results": [],
    }


def test_a_first_search_from_the_console_says_that_nothing_is_indexed(tmp_path: Path) -> None:
    completed = _isolated_cli(tmp_path, "search", "vpn")

    assert completed.returncode == EXIT_OK, completed.stderr
    assert completed.stdout == "Nothing has been indexed yet. Run: cortex sync\n"
    assert without_native_warnings(completed.stderr) == ""
