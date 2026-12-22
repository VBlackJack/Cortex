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
"""Guided end-to-end Cortex setup: init config, register clients, build the index.

`run_setup` is the non-interactive orchestration behind the `cortex setup`
command: it initializes the per-user config, registers the MCP clients, then
builds the search index (optional). Keeping the logic here as a pure function over a
`SetupPlan` - with injectable steps - makes the whole flow unit testable without
loading the vector store or simulating prompts; the CLI layer chooses and checks
the knowledge-base folder, builds the plan and renders the result.
"""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import setup_config
from index_contract import ROOT_SECTION
from section_roots import locate_section
from setup_config import (
    CLIENT_NAMES,
    ClientConfigError,
    ClientResult,
    ResetResult,
    _explain,
    _SetupPrompt,
    client_result_label,
    detect_python,
    init_user_config,
    register_clients,
    reset_user_state,
)
from source_walk import walk_source_files
from sync_contract import (
    SYNC_RECOMMENDATION_ADVICE,
    SyncError,
    SyncReport,
    classify_sync_error,
)
from user_config import CortexConfigError, load_user_config
from user_config_mutation import UserConfigSnapshot, read_user_config_snapshot

__all__ = ["DocumentCount", "SetupPlan", "SetupResult", "run_setup", "main"]

logger = logging.getLogger("cortex.setup")

_MARKDOWN_SUFFIX = ".md"
_PDF_SUFFIX = ".pdf"
_UNREADABLE_NAMES_SHOWN = 5
# The knowledge folder itself is missing: nothing was read, although the report
# calls a configuration fault partial.
_NOTHING_READ_CODE = "vault_unavailable"
_EXAMPLE_QUESTION = "Search my documents: what do they say about <a topic you know>?"


@dataclass(frozen=True)
class SetupPlan:
    """Fully-resolved choices for one `cortex setup` run.

    Attributes:
        clients: Client selection passed to register_clients ("all", "none", a
            comma-separated list, or None for detected clients).
        build_index: Whether to build the search index during setup.
        assume_yes: Non-interactive mode; init requires CORTEX_KB_PATH instead of
            prompting.
        reset: Delete the existing user config and generated data before init.
        python_exe: Interpreter recorded in client configs; None uses the current
            interpreter.
        kb_path: Knowledge-base folder recorded at init; None falls back to
            CORTEX_KB_PATH or, in interactive mode, to a prompt.
    """

    clients: str | None = "all"
    build_index: bool = True
    assume_yes: bool = False
    reset: bool = False
    python_exe: str | None = None
    kb_path: str | None = None


@dataclass(frozen=True)
class DocumentCount:
    """The documents a synchronization is about to read.

    Attributes:
        folder: Knowledge-base folder in use.
        markdown: Markdown files selected by the indexing policy.
        pdf: PDF files selected by the indexing policy.
        unreadable: Files or folders that could not be listed.
    """

    folder: str
    markdown: int
    pdf: int
    unreadable: int = 0

    @property
    def total(self) -> int:
        return self.markdown + self.pdf


def _nothing_read_error(report: SyncReport) -> SyncError | None:
    return next(
        (error for error in report.errors if error.code == _NOTHING_READ_CODE), None
    )


def _index_not_built(report: SyncReport) -> bool:
    return report.status == "failed" or _nothing_read_error(report) is not None


@dataclass(frozen=True)
class SetupResult:
    """Outcome of `run_setup`, for rendering a summary.

    Attributes:
        config_created: Whether a new per-user config was created.
        indexed: Whether the search index was built.
        index_error: Index failure details, or None when built or intentionally skipped.
        client_results: Per-client registration outcomes.
        warnings: Non-fatal messages (one per non-successful client).
        reset: Whether an explicit reset ran before initialization.
        report: Synchronization report, or None when no index run returned one.
        counted: Documents found before indexing, or None when not counted.
    """

    config_created: bool
    indexed: bool
    index_error: str | None
    client_results: list[ClientResult]
    warnings: list[str] = field(default_factory=list)
    reset: bool = False
    report: SyncReport | None = None
    counted: DocumentCount | None = None

    @property
    def index_failed(self) -> bool:
        return self.report is not None and _index_not_built(self.report)

    @property
    def successful(self) -> bool:
        return not self.index_failed and all(
            result.successful for result in self.client_results
        )


InitFn = Callable[..., bool]
IndexFn = Callable[[], SyncReport | Mapping[str, int]]
CountFn = Callable[[], DocumentCount | None]
RegisterFn = Callable[..., list[ClientResult]]
ResetFn = Callable[[], ResetResult]
InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]


def _confirm_reset(
    requested: bool,
    *,
    assume_yes: bool,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> bool:
    if not requested or assume_yes:
        return requested
    _explain(_SetupPrompt.RESET, output_fn=output_fn)
    answer = input_fn(
        "Reset Cortex configuration and generated data before setup? [y/N] : "
    ).strip()
    return answer.casefold() in {"y", "yes"}


def _prompt_clients(
    clients: str | None,
    *,
    assume_yes: bool,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> str:
    if clients is not None:
        return clients
    if assume_yes:
        return "all"
    _explain(
        _SetupPrompt.CLIENTS,
        output_fn=output_fn,
        default_clients="all supported clients (press Enter)",
    )
    answer = input_fn(
        f"MCP clients [all/none/registered/{','.join(CLIENT_NAMES)}] (default: all): "
    ).strip()
    return answer or "all"


def _prompt_index(
    skip_index: bool,
    *,
    assume_yes: bool,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> bool:
    if skip_index:
        return False
    if assume_yes:
        return True
    _explain(_SetupPrompt.INDEX, output_fn=output_fn)
    answer = input_fn("Build the search index now? [Y/n] : ").strip()
    return answer.casefold() not in {"n", "no"}


def _same_folder(left: str, right: str) -> bool:
    return os.path.normcase(os.path.realpath(left)) == os.path.normcase(
        os.path.realpath(right)
    )


def _broad_location(folder: str) -> str | None:
    """Name the location when a folder is too broad to be indexed unasked."""
    resolved = Path(os.path.realpath(folder))
    if resolved == resolved.parent:
        return "a whole drive"
    if _same_folder(folder, str(Path.home())):
        return "your whole user profile"
    return None


def _report_existing_configuration(
    snapshot: UserConfigSnapshot,
    kb_arg: str,
    env_kb: str,
    output_fn: OutputFn,
) -> None:
    """Say which folder an existing configuration leaves in use."""
    configured = snapshot.config.kb_path if snapshot.config is not None else None
    if not configured:
        return
    if kb_arg and not _same_folder(kb_arg, configured):
        output_fn(
            "[WARN] --kb-path was not applied: a configuration already exists. "
            f"Folder in use: {env_kb or configured}. To change it, run: "
            "cortex config set --json --expected-hash "
            f'{snapshot.content_hash} --kb-path "{kb_arg}"'
        )
    _warn_environment_override(env_kb, configured, output_fn)


def _warn_environment_override(env_kb: str, configured: str, output_fn: OutputFn) -> None:
    if env_kb and not _same_folder(env_kb, configured):
        output_fn(
            f"[WARN] CORTEX_KB_PATH is set to {env_kb}. It wins over the configuration "
            f"folder {configured} for every program that sees this variable."
        )


def _accept_folder(
    folder: str,
    *,
    assume_yes: bool,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> bool:
    """Check one candidate folder; False asks for another one."""
    if not Path(folder).is_dir():
        message = f"The knowledge-base folder does not exist: {folder}."
        if assume_yes:
            raise CortexConfigError(f"{message} Nothing was written.")
        output_fn(f"[WARN] {message}")
        return False
    location = _broad_location(folder)
    if location is None:
        return True
    output_fn(f"[WARN] {folder} is {location}: every document below it would be indexed.")
    if assume_yes:
        return True
    answer = input_fn("Use this folder anyway? [y/N] : ").strip()
    return answer.casefold() in {"y", "yes"}


def _choose_knowledge_base(
    kb_arg: str | None,
    *,
    reset: bool,
    assume_yes: bool,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> str | None:
    """Settle the knowledge-base folder before anything is written.

    Returns the folder the plan must record, or None when CORTEX_KB_PATH or an
    existing configuration already provides it.
    """
    env_kb = os.environ.get("CORTEX_KB_PATH", "").strip().strip('"')
    requested = (kb_arg or "").strip().strip('"')
    config_path = setup_config.CORTEX_CONFIG_PATH
    if config_path.exists() and not reset:
        _report_existing_configuration(
            read_user_config_snapshot(config_path), requested, env_kb, output_fn
        )
        return kb_arg
    candidate = requested or env_kb
    while not candidate or not _accept_folder(
        candidate, assume_yes=assume_yes, input_fn=input_fn, output_fn=output_fn
    ):
        if assume_yes:
            raise CortexConfigError(
                "Cannot initialize Cortex config without kb_path. Pass --kb-path or "
                "set CORTEX_KB_PATH."
            )
        _explain(_SetupPrompt.KNOWLEDGE_BASE, output_fn=output_fn)
        candidate = input_fn("Path to your Cortex knowledge base: ").strip().strip('"')
        if not candidate:
            output_fn("[WARN] A folder is required.")
    _warn_environment_override(env_kb, candidate, output_fn)
    return None if not requested and candidate == env_kb else candidate


def _count_documents() -> DocumentCount | None:
    """Count the files the indexing policy selects, without opening them."""
    # Lazy import: chunker_utils resolves the user configuration when imported,
    # which must not happen before setup has written it.
    from chunker_utils import is_excluded_path

    config = load_user_config(path=setup_config.CORTEX_CONFIG_PATH)
    if not config.kb_path or not Path(config.kb_path).is_dir():
        return None
    sections = [ROOT_SECTION] if config.index_whole_folder else sorted(config.included_sections)
    suffixes = frozenset({_MARKDOWN_SUFFIX, _PDF_SUFFIX})
    found: list[str] = []
    unreadable = 0
    for section in sections:
        location = locate_section(Path(config.kb_path), section, config.section_roots)
        if not location.directory.is_dir():
            continue

        def excluded(path: Path) -> bool:
            return is_excluded_path(
                Path(location.logical_path(path)),
                excluded_dirs=config.excluded_dirs,
                exclude_files=config.exclude_files,
            )

        walk = walk_source_files(
            location.directory,
            suffixes,
            prune=lambda folder: excluded(folder / "_probe"),
        )
        found.extend(file.suffix.lower() for file in walk.files if not excluded(file))
        unreadable += len(walk.unreadable)
    return DocumentCount(
        folder=config.kb_path,
        markdown=found.count(_MARKDOWN_SUFFIX),
        pdf=found.count(_PDF_SUFFIX),
        unreadable=unreadable,
    )


def _default_index() -> SyncReport:
    # Lazy import: callers that skip indexing never load chromadb/fastembed.
    from cortex_logging import configure_logging
    from indexer import sync_report

    # The installer runs this step unattended; without the rotating log the sync
    # it starts leaves no trace that cortex doctor or a support ticket can read.
    configure_logging()
    return sync_report(section=None, verbose=True)


def run_setup(
    plan: SetupPlan,
    *,
    init_fn: InitFn = init_user_config,
    index_fn: IndexFn = _default_index,
    register_fn: RegisterFn = register_clients,
    reset_fn: ResetFn = reset_user_state,
    count_fn: CountFn = _count_documents,
    output_fn: OutputFn = print,
) -> SetupResult:
    """Run the full setup sequence for `plan` and return a summary.

    Steps run in order: reset when explicitly requested, initialize the per-user
    config, register the selected MCP clients, then build the index when requested.
    Index failures are deferred so they never roll back successful registration.
    Client registration failures are captured as warnings rather than aborting an
    otherwise successful setup, matching the guided-setup contract.

    Args:
        plan: The resolved setup choices.
        init_fn: Config initializer; defaults to the real init_user_config.
        index_fn: Index builder; defaults to a full incremental sync.
        register_fn: Client registrar; defaults to the real register_clients.
        reset_fn: Guarded user-state reset; defaults to reset_user_state.
        count_fn: Counts the documents announced before indexing.
        output_fn: Receives the announcement made before indexing.

    Returns:
        A SetupResult describing everything that was done.
    """
    if plan.reset:
        reset_fn()
    environ = (
        None if plan.kb_path is None else {**os.environ, "CORTEX_KB_PATH": plan.kb_path}
    )
    config_created = init_fn(environ=environ, assume_yes=plan.assume_yes)

    python_exe = plan.python_exe or detect_python()
    client_results = register_fn(python_exe, clients=plan.clients)
    warnings = [
        f"client {result.client}: {result.message}"
        for result in client_results
        if not result.successful
    ]

    indexed = False
    index_error: str | None = None
    report: SyncReport | None = None
    counted: DocumentCount | None = None
    if plan.build_index:
        try:
            counted = count_fn()
        except (CortexConfigError, OSError) as exc:
            # The index run reports the same fault with its advice.
            logger.warning("document_count_unavailable reason=%s", exc)
        if counted is not None:
            output_fn(
                f"Found {counted.total} documents ({counted.markdown} Markdown, "
                f"{counted.pdf} PDF) in {counted.folder}."
            )
        try:
            outcome = index_fn()
            report = outcome if isinstance(outcome, SyncReport) else None
            if report is not None and report.status == "locked":
                report = None
                index_error = "the index is locked by another Cortex process"
            else:
                indexed = report is None or not _index_not_built(report)
        except Exception as exc:  # noqa: BLE001 -- registration must remain usable.
            index_error = f"{type(exc).__name__}: {exc}"

    return SetupResult(
        config_created=config_created,
        indexed=indexed,
        index_error=index_error,
        client_results=client_results,
        warnings=warnings,
        reset=plan.reset,
        report=report,
        counted=counted,
    )


def _render_report(report: SyncReport, counted: DocumentCount | None) -> None:
    advice = SYNC_RECOMMENDATION_ADVICE[report.recommendation]
    if _index_not_built(report):
        first = _nothing_read_error(report) or next(iter(report.errors), None)
        cause = "no detail was reported"
        if first is not None:
            cause = f"{first.code} during {first.phase}"
            if first.path:
                cause += f" at {first.path}"
        print(f"[FAIL] index not built: {cause}. {advice}")
        return
    counters = report.counters
    nothing_found = counted is not None and counted.total == 0
    if (
        report.status == "succeeded"
        and nothing_found
        and not counters.published_files
        and counted is not None
    ):
        print(
            f"[INFO] no document to index yet: add Markdown or PDF files to "
            f"{counted.folder}, then run `cortex sync`."
        )
        return
    summary = (
        f"{counters.published_files} documents indexed, {counters.added_chunks} passages added"
    )
    unchanged = max(counters.skipped_files - counters.empty_files, 0)
    if unchanged:
        summary += f", {unchanged} already up to date"
    if counters.empty_files:
        summary += f", {counters.empty_files} without text to index"
    if report.status == "succeeded":
        print(f"[OK] index built: {summary}.")
        return
    print(f"[WARN] index built with gaps: {summary}.")
    unread = [error for error in report.errors if classify_sync_error(error.code) == "source"]
    others = [error for error in report.errors if classify_sync_error(error.code) != "source"]
    if unread:
        total = len(unread) if others else counters.errors
        names = ", ".join(
            error.path or error.code for error in unread[:_UNREADABLE_NAMES_SHOWN]
        )
        print(f"[WARN] {total} files or folders could not be read: {names}")
    if others:
        print(f"[WARN] {others[0].code} during {others[0].phase}")
    print(f"       {advice}")


def _render_result(result: SetupResult) -> None:
    print("\n=== Cortex setup ===")
    if result.reset:
        print("[OK] previous config and generated index reset (model payload kept)")
    config_label = "OK" if result.config_created else "INFO"
    config_state = "created" if result.config_created else "already present"
    print(f"[{config_label}] config {config_state}")
    if result.report is not None:
        _render_report(result.report, result.counted)
    elif result.indexed:
        print("[OK] index built")
    elif result.index_error is not None:
        print(
            f"[WARN] index deferred: {result.index_error}. "
            "Run `cortex sync` when the model is available."
        )
    else:
        print("[SKIP] index skipped (--no-index)")
    for result_item in result.client_results:
        label = client_result_label(result_item)
        print(f"[{label}] {result_item.client}: {result_item.message}")
    if result.successful:
        print("=== Setup complete. ===")
    elif result.index_failed:
        print("=== Setup finished, but the index was not built (see above). ===")
    else:
        print("=== Setup finished with client warnings (see above). ===")
    connected = [item.client for item in result.client_results if item.status == "OK"]
    if connected:
        print(f"Connected AI tools: {', '.join(connected)}. Restart them to load Cortex.")
        print(f'Then ask them, for example: "{_EXAMPLE_QUESTION}"')
    else:
        print("No AI tool was connected. Run `cortex register` once one is installed.")


def main(
    argv: Sequence[str] | None = None,
    *,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
    prog: str = "cortex setup",
) -> int:
    """Parse flags, run the guided setup, and return a process exit code."""
    parser = argparse.ArgumentParser(prog=prog, description="Cortex guided setup")
    parser.add_argument(
        "--clients",
        default=None,
        help=(
            "all, none, registered (only clients that already have a Cortex entry), "
            "or a comma-separated list (default: all)"
        ),
    )
    parser.add_argument(
        "--no-index",
        action="store_true",
        help="Skip building the search index",
    )
    parser.add_argument(
        "--kb-path",
        default=None,
        help="Knowledge-base folder to record (default: CORTEX_KB_PATH, else prompt)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Non-interactive: no prompts; needs --kb-path or CORTEX_KB_PATH",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete the existing Cortex config and generated index before setup",
    )
    parser.add_argument(
        "--python",
        default=None,
        help="Python executable (default: current interpreter)",
    )
    args = parser.parse_args(argv)
    try:
        return _guided_setup(args, input_fn=input_fn, output_fn=output_fn)
    except EOFError:
        print(
            "[FAIL] No terminal is available to answer the questions; run "
            "`cortex setup --yes --kb-path <folder>` instead."
        )
    except (ClientConfigError, CortexConfigError) as exc:
        print(f"[FAIL] {exc}")
    return 1


def _guided_setup(
    args: argparse.Namespace,
    *,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> int:
    reset = _confirm_reset(
        args.reset,
        assume_yes=args.yes,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    if args.reset and not reset:
        output_fn("Reset cancelled; nothing changed.")
        return 0
    kb_path = _choose_knowledge_base(
        args.kb_path,
        reset=reset,
        assume_yes=args.yes,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    plan = SetupPlan(
        clients=_prompt_clients(
            args.clients,
            assume_yes=args.yes,
            input_fn=input_fn,
            output_fn=output_fn,
        ),
        build_index=_prompt_index(
            args.no_index,
            assume_yes=args.yes,
            input_fn=input_fn,
            output_fn=output_fn,
        ),
        assume_yes=args.yes,
        reset=reset,
        python_exe=args.python,
        kb_path=kb_path,
    )
    result = run_setup(plan)
    _render_result(result)
    return 0 if result.successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
