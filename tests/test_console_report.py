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
"""What `cortex sync` and `cortex search` put on the console of a person."""

from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

import indexer
from confluence_writer.constants import EXIT_ERROR, EXIT_INVALID_INPUT, EXIT_LOCKED, EXIT_OK
from confluence_writer.progress import PROGRESS_PREFIX
from console_report import ProgressLine, UpdateContext, render_update
from sync_contract import (
    SyncError,
    SyncIndexes,
    SyncIngestion,
    SyncReport,
    SyncScope,
    build_sync_failure_report,
    build_sync_report,
    problem_name,
)
from tests.console_noise import without_native_warnings
from write_lock import CortexWriteLockedError

SUBPROCESS_TIMEOUT_SECONDS = 120
_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_TIMESTAMPED_LINE = re.compile(r"^\d{4}-\d{2}-\d{2}", re.MULTILINE)


def _report(
    *,
    published: int = 0,
    removed: int = 0,
    skipped: int = 0,
    empty: int = 0,
    errors: tuple[SyncError, ...] = (),
    error_count: int | None = None,
    whole_folder: bool = False,
    sections: tuple[str, ...] = ("knowledge",),
) -> SyncReport:
    return build_sync_report(
        counters={
            "published_files": published,
            "added_chunks": published,
            "deleted_chunks": 0,
            "removed_files": removed,
            "skipped_files": skipped,
            "empty_files": empty,
            "errors": len(errors) if error_count is None else error_count,
        },
        scope=SyncScope(
            requested_section=None,
            resolved_sections=sections,
            index_whole_folder=whole_folder,
            included_ingestion_documents=False,
        ),
        ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
        indexes=SyncIndexes(chroma="ok", lexical="ok"),
        errors=list(errors),
    )


def _context(root: Path, *sections: str) -> UpdateContext:
    names = sections or ("knowledge", "procedures")
    return UpdateContext(
        documents_root=root,
        section_folders={os.path.normcase(str(root / name)): name for name in names},
        configured_sections=names,
        log_path=root / "cortex.log",
        ingestion_config_path=root / "ingestion.toml",
    )


def _unreadable(path: str) -> SyncError:
    return SyncError(code="extraction_failed", phase="extract", path=path)


def _missing(root: Path, name: str) -> SyncError:
    return SyncError(code="section_unavailable", phase="validate", path=str(root / name))


def _text(report: SyncReport, context: UpdateContext, **kwargs: object) -> str:
    return render_update(report, context, seconds=12.4, **kwargs).text  # type: ignore[arg-type]


@pytest.fixture
def documents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the command at a documents folder with two sections."""
    root = tmp_path / "notes"
    root.mkdir()
    monkeypatch.setattr("cortex_logging.configure_logging", lambda **_kwargs: None)
    monkeypatch.setattr(indexer, "KB_PATH", str(root))
    monkeypatch.setattr(indexer, "SECTION_ROOTS", {})
    monkeypatch.setattr(indexer, "INDEX_WHOLE_FOLDER", False)
    monkeypatch.setattr(indexer, "INCLUDED_SECTIONS", frozenset({"knowledge", "procedures"}))
    return root


def _run(
    monkeypatch: pytest.MonkeyPatch, outcome: SyncReport | BaseException
) -> int:
    def fake_sync(**_kwargs: object) -> SyncReport:
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(indexer, "sync_report", fake_sync)
    return indexer.main([])


def test_missing_section_and_unreadable_file_are_both_named_with_a_next_step(
    documents: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report = _report(
        published=35,
        removed=2,
        skipped=1410,
        errors=(_unreadable("operations/guide.pdf"), _missing(documents, "procedures")),
    )

    assert _run(monkeypatch, report) == EXIT_ERROR
    lines = capsys.readouterr().out.splitlines()

    assert lines[0] == "Updated 35 files, removed 2, nothing to do for 1410, in less than 1 s."
    assert lines[1] == "2 problems:"
    # The missing folder comes first, and the names share one column.
    assert lines[2] == (
        "  procedures              its folder is missing. Older content from it is still "
        f"searchable. ({documents / 'procedures'})"
    )
    assert lines[3] == (
        "  operations/guide.pdf    could not be read. Its older version, if there is one, "
        "is still searchable."
    )
    assert lines[4] == "Next: restore the folder, or run: cortex sections remove procedures"
    assert lines[5].startswith("Details: ")
    assert lines[5].endswith("cortex.log")
    assert len(lines) == 6


_MISSING_FILE = _unreadable("knowledge/bad.pdf")


@pytest.mark.parametrize(
    ("outcome", "first", "stream", "code"),
    [
        pytest.param(
            _report(published=1, skipped=2),
            "Updated 1 file, removed 0, nothing to do for 2, in less than 1 s.",
            "out",
            EXIT_OK,
            id="changed",
        ),
        pytest.param(
            _report(skipped=1),
            "Already up to date: 1 file checked, in less than 1 s.",
            "out",
            EXIT_OK,
            id="unchanged",
        ),
        pytest.param(
            _report(whole_folder=True, sections=(".",)),
            "No Markdown or PDF document was found in {root}.",
            "out",
            EXIT_OK,
            id="no-file",
        ),
        pytest.param(
            _report(sections=("knowledge", "notes")),
            "No Markdown or PDF document was found in the sections knowledge, notes.",
            "out",
            EXIT_OK,
            id="no-file-sections",
        ),
        pytest.param(
            _report(published=1, errors=(_MISSING_FILE,)),
            "Updated 1 file, removed 0, nothing to do for 0, in less than 1 s.",
            "out",
            EXIT_ERROR,
            id="partial-changed",
        ),
        pytest.param(
            _report(skipped=1410, errors=(_MISSING_FILE,)),
            "Checked 1410 files, nothing to update, in less than 1 s.",
            "out",
            EXIT_ERROR,
            id="partial-unchanged",
        ),
        pytest.param(
            _report(errors=(_MISSING_FILE,)),
            "Nothing was updated.",
            "out",
            EXIT_ERROR,
            id="partial-no-file",
        ),
        pytest.param(
            _report(
                errors=(
                    SyncError(code="chroma_publication_failed", phase="publish", path="k/a.md"),
                )
            ),
            "The index was not updated.",
            "err",
            EXIT_ERROR,
            id="failed",
        ),
        pytest.param(
            RuntimeError("library text"),
            "The index was not updated: it stopped on an unexpected error. "
            "The details are in the Cortex log.",
            "err",
            EXIT_ERROR,
            id="exception",
        ),
        pytest.param(
            CortexWriteLockedError("busy"),
            "Another update or a Confluence download is running (Cortex Companion, a "
            "scheduled update or an AI tool). Nothing was changed.",
            "err",
            EXIT_LOCKED,
            id="locked",
        ),
    ],
)
def test_each_outcome_has_its_first_line_stream_and_exit_code(
    outcome: SyncReport | BaseException,
    first: str,
    stream: str,
    code: int,
    documents: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _run(monkeypatch, outcome) == code
    captured = capsys.readouterr()

    used, silent = (
        (captured.out, captured.err) if stream == "out" else (captured.err, captured.out)
    )
    assert used.splitlines()[0] == first.format(root=documents)
    assert silent == ""


def test_next_step_of_an_empty_run_names_a_command(tmp_path: Path) -> None:
    whole = _text(_report(whole_folder=True, sections=(".",)), _context(tmp_path))
    one = _text(_report(), _context(tmp_path))

    assert whole.splitlines()[1] == (
        "Next: add documents there, or choose another folder: cortex config set --kb-path FOLDER"
    )
    assert one.splitlines() == [
        "No Markdown or PDF document was found in the section knowledge.",
        "Next: add documents there, or search another folder: cortex sections",
    ]


@pytest.mark.parametrize(
    ("sections", "missing", "expected"),
    [
        (("a", "b"), ("my notes",), None),
        (("a", "my notes"), ("my notes",), 'run: cortex sections remove "my notes"'),
        (("a",), ("a",), "search another one: cortex sections add NAME"),
        (("a", "b"), ("a", "b"), "search another one: cortex sections add NAME"),
        (("a", "b", "c"), ("a", "b"), "for each one run: cortex sections remove NAME"),
    ],
)
def test_next_step_of_a_missing_folder(
    sections: tuple[str, ...],
    missing: tuple[str, ...],
    expected: str | None,
    tmp_path: Path,
) -> None:
    report = _report(skipped=1, errors=tuple(_missing(tmp_path, name) for name in missing))

    text = _text(report, _context(tmp_path, *sections))

    # A folder that belongs to no configured section gets the general advice.
    wanted = expected or "correct the documents folder (cortex config)"
    assert wanted in next(line for line in text.splitlines() if line.startswith("Next: "))


def test_next_step_of_a_missing_documents_folder_and_of_broken_settings(tmp_path: Path) -> None:
    gone = SyncError(code="vault_unavailable", phase="validate", path=str(tmp_path))
    settings = SyncError(code="invalid_configuration", phase="validate", path=None)
    context = _context(tmp_path)

    first = _text(_report(skipped=1, errors=(gone,)), context)
    second = _text(_report(skipped=1, errors=(settings,)), context)

    assert "cortex config set --kb-path FOLDER" in first
    assert f"({context.ingestion_config_path}), then run: cortex sync" in second


def test_problem_count_comes_from_the_counter_not_the_sample(tmp_path: Path) -> None:
    report = _report(
        errors=tuple(_unreadable(f"knowledge/{number}.pdf") for number in range(50)),
        error_count=300,
    )

    lines = _text(report, _context(tmp_path)).splitlines()

    assert "300 problems:" in lines
    assert "... and 280 more" in lines
    assert sum(line.startswith("  knowledge/") for line in lines) == 20


def test_long_name_keeps_two_spaces_and_does_not_widen_the_column(tmp_path: Path) -> None:
    long_name = f"knowledge/{'x' * 60}.pdf"
    report = _report(errors=(_unreadable(long_name), _unreadable("a.pdf")))

    text = _text(report, _context(tmp_path))

    assert f"  {long_name}  could not be read" in text
    assert f"  {'a.pdf'.ljust(44)}could not be read" in text


def test_files_without_text_are_said_apart(tmp_path: Path) -> None:
    context = _context(tmp_path)

    one = _text(_report(skipped=3, empty=1), context)
    two = _text(_report(skipped=3, empty=2), context)

    assert "1 file has no text or is too large: it cannot be searched." in one
    assert "2 files have no text or are too large: they cannot be searched." in two


@pytest.mark.parametrize(
    ("seconds", "wording"),
    [(0.4, "in less than 1 s"), (12.9, "in 12 s"), (200.0, "in 3 min 20 s")],
)
def test_duration_is_worded(seconds: float, wording: str, tmp_path: Path) -> None:
    text = render_update(_report(skipped=1), _context(tmp_path), seconds=seconds).text

    assert text == f"Already up to date: 1 file checked, {wording}."


def test_unknown_section_names_the_sections(
    documents: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert indexer.main(["nope"]) == EXIT_INVALID_INPUT
    captured = capsys.readouterr()

    assert captured.out == ""
    assert captured.err == 'There is no section "nope". Sections: knowledge, procedures.\n'


def test_unknown_section_of_a_whole_folder_has_no_list(tmp_path: Path) -> None:
    report = build_sync_failure_report(
        requested_section="nope",
        index_whole_folder=True,
        included_ingestion_documents=False,
        error=SyncError(code="invalid_section", phase="validate", path="nope"),
        status="failed",
        recommendation="none",
    )

    result = render_update(report, _context(tmp_path, "."), seconds=0)

    assert result.on_error
    assert result.text == (
        "The whole documents folder is updated at once: it has no sections. Run: cortex sync"
    )


@pytest.mark.parametrize(
    ("code", "path", "name"),
    [
        ("extraction_failed", "knowledge/bad.pdf", "knowledge/bad.pdf"),
        ("folder_unreadable", "{root}/knowledge/locked", "knowledge/locked"),
        ("folder_unreadable", "{root}", "documents folder"),
        ("folder_unreadable", "{outside}/elsewhere", "elsewhere"),
        ("section_unavailable", "{root}/procedures", "procedures"),
        ("section_unavailable", "{outside}/mount", "mount"),
        ("vault_unavailable", "{root}", "documents folder"),
        ("lexical_publication_failed", "{root}/lexical.db", "index"),
        ("lexical_publication_failed", "knowledge/note.md", "knowledge/note.md"),
        ("chroma_publication_failed", None, "update"),
        ("inconsistent_generation", None, "downloaded pages"),
        ("invalid_configuration", None, "settings of the downloaded pages (ingestion.toml)"),
        ("a_code_no_release_has_emitted", "a.md", "a.md"),
    ],
)
def test_a_problem_is_named_without_any_absolute_path(
    code: str, path: str | None, name: str, tmp_path: Path
) -> None:
    root = tmp_path / "notes"
    context = _context(root)
    if path is not None:
        path = path.format(root=root, outside=tmp_path / "other")
    error = SyncError(code=code, phase="validate", path=path)

    assert problem_name(error, root, context.section_folders) == name


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _two_sections(line: ProgressLine) -> None:
    for total in (20, 0, 10):
        for done in range(total + 1):
            line.update(done, total)


def test_progress_is_rewritten_in_place_on_a_terminal() -> None:
    stream = _Terminal()
    line = ProgressLine(stream)

    _two_sections(line)
    shown = stream.getvalue()
    line.erase()

    assert "\n" not in shown
    assert "\x1b" not in shown
    counts = [int(part.split()[2]) for part in shown.split("\r")[1:]]
    assert counts == sorted(counts)
    assert shown.endswith("\rReading documents: 30 of 30")
    width = len("Reading documents: 30 of 30")
    assert stream.getvalue() == shown + "\r" + " " * width + "\r"


def test_progress_is_one_line_per_tenth_when_redirected() -> None:
    stream = io.StringIO()
    line = ProgressLine(stream)

    _two_sections(line)
    line.erase()

    assert "\r" not in stream.getvalue()
    assert stream.getvalue().splitlines() == [
        *(f"Reading documents: {done} of 20" for done in range(0, 21, 2)),
        *(f"Reading documents: {done} of 30" for done in range(20, 31)),
    ]


def test_progress_says_nothing_without_a_document() -> None:
    stream = _Terminal()
    line = ProgressLine(stream)

    line.update(0, 0)
    line.erase()

    assert stream.getvalue() == ""


def test_progress_line_is_erased_when_the_update_is_interrupted(
    documents: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = _Terminal()
    monkeypatch.setattr(sys, "stderr", stream)

    def interrupted(*, progress: Callable[[int, int], None], **_kwargs: object) -> SyncReport:
        progress(1, 4)
        raise KeyboardInterrupt

    monkeypatch.setattr(indexer, "sync_report", interrupted)

    with pytest.raises(KeyboardInterrupt):
        indexer.main([])

    width = len("Reading documents: 1 of 4")
    assert stream.getvalue() == f"\rReading documents: 1 of 4\r{' ' * width}\r"


# -- Whole command, in its own process ------------------------------------------

# Replaces the work that needs the index and the model, then runs the real command.
_SCRIPT = textwrap.dedent(
    """
    import logging
    import sys

    import cli
    import indexer
    from sync_contract import SyncIndexes, SyncIngestion, SyncScope, build_sync_report

    def speak():
        logging.getLogger("cortex.indexer").info("technical_log_line")
        logging.getLogger("pdfminer.pdffont").warning("pdf_library_warning")

    def fake_sync(*, progress, **_kwargs):
        speak()
        progress(0, 2)
        progress(2, 2)
        counters = dict.fromkeys(
            ("added_chunks", "deleted_chunks", "removed_files", "empty_files", "errors"), 0
        )
        return build_sync_report(
            counters={**counters, "published_files": 0, "skipped_files": 2},
            scope=SyncScope(
                requested_section=None,
                resolved_sections=("knowledge",),
                index_whole_folder=False,
                included_ingestion_documents=False,
            ),
            ingestion=SyncIngestion(source_kind="doc", indexed_generation_id=None),
            indexes=SyncIndexes(chroma="ok", lexical="ok"),
            errors=[],
        )

    def fake_search(*_args, **_kwargs):
        speak()
        return []

    indexer.sync_report = fake_sync
    indexer.search = fake_search
    raise SystemExit(cli.main(sys.argv[1:]))
    """
)


def _command(tmp_path: Path, *arguments: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run one command in an isolated profile and return it with its log file."""
    documents = tmp_path / "documents"
    documents.mkdir(exist_ok=True)
    environment = {
        **os.environ,
        "APPDATA": str(tmp_path / "appdata"),
        "LOCALAPPDATA": str(tmp_path / "localappdata"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "CORTEX_KB_PATH": str(documents),
    }
    completed = subprocess.run(
        [sys.executable, "-c", _SCRIPT, *arguments],
        cwd=_REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )
    logs = list(tmp_path.rglob("cortex.log"))
    assert logs, completed.stderr
    return completed, logs[0].read_text(encoding="utf-8")


def test_person_reads_the_result_and_the_log_file_keeps_the_lines(tmp_path: Path) -> None:
    completed, log = _command(tmp_path, "sync")

    assert completed.returncode == EXIT_OK, completed.stderr
    assert completed.stdout.startswith("Already up to date: 2 files checked")
    written = without_native_warnings(completed.stderr)
    assert written.splitlines() == [
        "Reading documents: 0 of 2",
        "Reading documents: 2 of 2",
    ]
    assert not _TIMESTAMPED_LINE.search(completed.stdout + written)
    assert "technical_log_line" in log
    assert "indexing_progress files=2/2" in log


_NATIVE_WARNING = (
    "\x1b[0;93m2026-12-23 11:07:23.549351088 [W:onnxruntime:Default, "
    "device_discovery.cc:95 GetPciBusId] Skipping pci_bus_id for PCI path\x1b[m\n"
)


def test_only_the_native_warning_is_set_aside() -> None:
    assert without_native_warnings(f"one\n{_NATIVE_WARNING}two\n{_NATIVE_WARNING}") == "one\ntwo\n"


@pytest.mark.parametrize(
    "line",
    [
        "Reading documents: 0 of 2\n",
        "2026-12-23 11:07:23,549 WARNING cortex.indexer [W:onnxruntime:x] said\n",
        _NATIVE_WARNING.replace("W:onnxruntime", "E:onnxruntime"),
        _NATIVE_WARNING.replace("W:onnxruntime", "W:chromadb"),
        "said before " + _NATIVE_WARNING,
        _NATIVE_WARNING.replace("\x1b[m\n", "\x1b[m and after\n"),
    ],
)
def test_any_other_line_of_stderr_still_counts(line: str) -> None:
    assert without_native_warnings(line) == line


def test_verbose_shows_the_log_lines_and_no_progress_line(tmp_path: Path) -> None:
    completed, _log = _command(tmp_path, "sync", "--verbose")

    assert completed.stdout.startswith("Already up to date")
    assert "INFO cortex.indexer technical_log_line" in completed.stderr
    assert "pdf_library_warning" in completed.stderr
    assert "Reading documents" not in completed.stderr


@pytest.mark.parametrize("extra", [(), ("--verbose",)])
def test_json_sync_is_what_programs_already_read(extra: tuple[str, ...], tmp_path: Path) -> None:
    completed, _log = _command(tmp_path, "sync", "--json", *extra)

    expected = _report(skipped=2).model_dump_json(indent=2) + "\n"
    assert completed.stdout == expected
    progress = [
        line for line in completed.stderr.splitlines() if line.startswith(PROGRESS_PREFIX)
    ]
    assert progress == [
        f'{PROGRESS_PREFIX}{{"contract_version":1,"current":{done},'
        '"phase":"indexation","total":2}'
        for done in (0, 2)
    ]
    assert "technical_log_line" in completed.stderr
    assert "Reading documents" not in completed.stderr


@pytest.mark.parametrize(
    ("arguments", "shown"),
    [(("search", "x"), False), (("search", "x", "--verbose"), True)],
)
def test_search_shows_log_lines_only_when_asked(
    arguments: tuple[str, ...], shown: bool, tmp_path: Path
) -> None:
    completed, log = _command(tmp_path, *arguments)

    assert completed.returncode == EXIT_OK, completed.stderr
    assert ("technical_log_line" in completed.stderr) is shown
    assert ("pdf_library_warning" in completed.stderr) is shown
    assert "technical_log_line" in log
