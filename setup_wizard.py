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
import contextlib
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import filelock

import setup_config
from folder_guard import (
    ResetLeftovers,
    _is_page_entry,
    documents_inside,
    is_link,
    link_target,
    load_write_lock,
    reset_leftovers,
    reset_refusal,
    same_folder,
)
from index_contract import ROOT_SECTION
from section_roots import locate_section
from setup_config import (
    CLIENT_NAMES,
    ClientConfigError,
    ClientResult,
    ResetResult,
    _explain,
    _SetupPrompt,
    client_registry,
    client_result_label,
    create_section_folders,
    detect_python,
    full_folder_path,
    init_user_config,
    parse_client_selection,
    register_clients,
    reset_user_state,
    resolve_new_config,
)
from source_walk import walk_source_files
from sync_contract import (
    SYNC_RECOMMENDATION_ADVICE,
    SyncError,
    SyncReport,
    classify_sync_error,
)
from user_config import (
    CortexConfigError,
    CortexUserConfig,
    load_user_config,
    local_data_home,
    user_config_path,
)
from user_config_mutation import (
    INVALID_BACKUP_SUFFIX,
    UserConfigMutationError,
    UserConfigSnapshot,
    read_user_config_snapshot,
    write_user_config_cas,
)

__all__ = ["DocumentCount", "SetupPlan", "SetupResult", "run_setup", "main"]

# The installer reads these lines of the output: keep it in step with them.
RESET_DONE_LINE = "[OK] previous config and generated index reset (model payload kept)"
NO_INDEX_LINE = "[SKIP] index skipped (--no-index)"

logger = logging.getLogger("cortex.setup")

_MARKDOWN_SUFFIX = ".md"
_PDF_SUFFIX = ".pdf"
_UNREADABLE_NAMES_SHOWN = 5
# The knowledge folder itself is missing: nothing was read, although the report
# calls a configuration fault partial.
_NOTHING_READ_CODE = "vault_unavailable"
_EXAMPLE_QUESTION = "Search my documents: what do they say about <a topic you know>?"
_WRITE_LOCK_NAME = "chroma_db.write.lock"
# The folder of the downloaded pages below the root of the downloads.
_INGESTION_SOURCE = "doc"
# Setup shows this much of a remark on its last page.
_REMARK_LENGTH = 300
_INDEX_LEFT = "[WARN] The previous index was not deleted: "
_LINK_LEFT = "[WARN] A link was removed, its content is still in {target}: {link}"
_LINK_UNREACHABLE = "[WARN] A link was removed, {target} cannot be reached: {link}"
_RESET_BLOCKED = (
    "Nothing was deleted. Close your AI tools, run: cortex daemon stop --wait, "
    "then try again."
)
_SETTINGS_FIXED = (
    "The settings file cannot be changed ({path}): {reason}. Nothing was deleted. "
    "Remove its read-only mark or close the program that holds it, then try again."
)
_LINKED_DATA_HOME = (
    "Nothing was deleted. {path} is a link to {target}. Remove the link (its "
    "content stays in {target}), then run the Cortex installer again: it puts the "
    "search model back."
)
_MOUNTED_DATA_HOME = (
    "Nothing was deleted. A volume is mounted at {path}: remove this path in Disk "
    "Management, then run the Cortex installer again: it puts the search model back."
)
# How Windows names the target of a folder that a volume is mounted on.
_VOLUME_PREFIX = "\\\\?\\Volume{"
# Without the settings nobody knows where the documents are, so the advice never
# leaves the folder empty.
_LINKED_SETTINGS_FOLDER = (
    "Nothing was deleted. {path} is a link to {target}. Put a normal folder with a "
    "copy of its content in its place, then try again."
)
_SERVICE_FOLDER_UNUSABLE = (
    "Nothing was deleted. The Cortex service cannot be locked ({path}): {reason}. "
    "Move what is at this path elsewhere, or give your account access to it, then "
    "try again."
)
_PAGES_DELETED = (
    "[WARN] The downloaded Confluence pages were deleted. To download them again: "
    "cortex confluence sync"
)
_HELD_LEFT = "[WARN] In use, not deleted: "
_DOWNLOAD_RUNNING = (
    "Nothing was deleted. A download of Confluence pages is running: wait until it "
    "ends, then try again."
)
_SETUP_UNFINISHED = "[FAIL] The setup could not finish: {error}. Run cortex setup again."
_FOLDER_PLACEHOLDER = '"<full path of the folder>"'
_NOT_INSTALLED_LABEL = "SKIP not installed"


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


def _broad_location(folder: str) -> str | None:
    """Name the location when a folder is too broad to be indexed unasked."""
    resolved = Path(os.path.realpath(folder))
    if resolved == resolved.parent:
        return "a whole drive"
    if same_folder(folder, str(Path.home())):
        return "your whole user profile"
    return None


def _quoted_folder(folder: str) -> str:
    """Write a folder for a command that any Windows shell reads back unchanged."""
    trimmed = folder.rstrip(os.sep + (os.altsep or ""))
    if trimmed.endswith(":"):
        # A backslash before a closing quote would put the quote in the value.
        return trimmed + os.sep
    return f'"{trimmed or folder}"'


def _existing_settings(
    config_path: Path, requested: str
) -> tuple[UserConfigSnapshot | None, str | None]:
    """Read a present settings file, or say why it cannot be used and what to run."""
    if not config_path.exists():
        return None, None
    correct = "Correct the file named above, then run cortex setup again."
    try:
        snapshot = read_user_config_snapshot(config_path)
    except OSError as exc:
        return None, (
            f"The settings file cannot be read: {exc}. "
            f"Configuration file: '{config_path}'.\n{correct}"
        )
    if snapshot.error is None:
        return snapshot, None
    folder = _quoted_folder(requested) if requested else _FOLDER_PLACEHOLDER
    return None, (
        f"{snapshot.error}\n{correct}\n"
        f"Or rebuild it: cortex config set --kb-path {folder}\n"
        "The rebuilt file searches only the default section folders; your other "
        "settings are lost, and the old file is kept as "
        f"{config_path}.<date and time>{INVALID_BACKUP_SUFFIX}."
    )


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
    if kb_arg and not same_folder(kb_arg, configured):
        output_fn(
            "[WARN] --kb-path was not applied: a configuration already exists. "
            f"Folder in use: {env_kb or configured}. To change it, run: "
            "cortex config set --json --expected-hash "
            f"{snapshot.content_hash} --kb-path {_quoted_folder(kb_arg)}"
        )
    if not Path(configured).is_absolute():
        folder = _quoted_folder(kb_arg) if kb_arg else _FOLDER_PLACEHOLDER
        output_fn(
            "[WARN] The documents folder in the settings is not a full path "
            f"({configured}). To repair it, run: cortex config set --kb-path {folder}"
        )
    _warn_relative_environment(env_kb, output_fn)
    _warn_environment_override(env_kb, configured, output_fn)


def _warn_relative_environment(env_kb: str, output_fn: OutputFn) -> None:
    if env_kb and not Path(env_kb).is_absolute():
        output_fn(
            f"[WARN] CORTEX_KB_PATH is set to {env_kb}, which is not a full path: each "
            "program looks for it in another place. Give the variable the full path of "
            "the folder, or remove it."
        )


def _warn_environment_override(env_kb: str, configured: str, output_fn: OutputFn) -> None:
    if env_kb and not same_folder(env_kb, configured):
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
    data_home: Path | None = None,
) -> bool:
    """Check one candidate folder; False asks for another one.

    ``data_home`` is given when a reset is to delete what that folder holds.
    """
    if not Path(folder).is_dir():
        message = f"The knowledge-base folder does not exist: {folder}."
        if assume_yes:
            raise CortexConfigError(f"{message} Nothing was written.")
        output_fn(f"[WARN] {message}")
        return False
    refusal = None if data_home is None else documents_inside(folder, data_home)
    if refusal is not None:
        if assume_yes:
            raise CortexConfigError(refusal)
        output_fn(f"[WARN] {refusal}")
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

    Returns the full path the plan must record, or None when CORTEX_KB_PATH or an
    existing configuration already provides it. Raises CortexConfigError when
    ``--kb-path`` cannot be applied because the settings cannot be read.
    """
    env_kb = os.environ.get("CORTEX_KB_PATH", "").strip().strip('"')
    typed = (kb_arg or "").strip().strip('"')
    requested = full_folder_path(typed) if typed else ""
    config_path = setup_config.CORTEX_CONFIG_PATH
    if config_path.exists() and not reset:
        snapshot, problem = _existing_settings(config_path, requested)
        if problem is not None and requested:
            raise CortexConfigError(problem)
        if snapshot is None or snapshot.config is None:
            return None
        if snapshot.config.kb_path:
            _report_existing_configuration(snapshot, requested, env_kb, output_fn)
            return requested or None
        if not requested and env_kb:
            _warn_relative_environment(env_kb, output_fn)
            return None
    data_home = local_data_home(os.environ) if reset else None
    given = typed or env_kb
    candidate = full_folder_path(given) if given else ""
    while not candidate or not _accept_folder(
        candidate,
        assume_yes=assume_yes,
        input_fn=input_fn,
        output_fn=output_fn,
        data_home=data_home,
    ):
        if assume_yes:
            raise CortexConfigError(
                "Cannot initialize Cortex config without kb_path. Pass --kb-path or "
                "set CORTEX_KB_PATH."
            )
        _explain(_SetupPrompt.KNOWLEDGE_BASE, output_fn=output_fn)
        given = input_fn("Path to your Cortex knowledge base: ").strip().strip('"')
        if not given:
            output_fn("[WARN] A folder is required.")
        candidate = full_folder_path(given) if given else ""
    if candidate != given:
        output_fn(f"Documents folder: {candidate}")
    _warn_relative_environment(env_kb, output_fn)
    _warn_environment_override(env_kb, candidate, output_fn)
    return None if not typed and candidate == env_kb else candidate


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


def _refuse_linked_data_home(data_home: Path) -> None:
    """A reset never goes through a linked data home, so it says how to go on."""
    if not is_link(data_home):
        return
    try:
        written = os.readlink(data_home)
    except (OSError, ValueError):
        written = ""
    if written.startswith(_VOLUME_PREFIX):
        raise CortexConfigError(_MOUNTED_DATA_HOME.format(path=data_home))
    target = link_target(data_home) or "an unknown place"
    raise CortexConfigError(_LINKED_DATA_HOME.format(path=data_home, target=target))


def _refuse_fixed_settings(config_path: Path) -> None:
    """Refuse a settings file that the reset could not read or delete."""
    try:
        with config_path.open("r+b"):
            pass
        # Changes nothing, and is refused while a program that does not share the
        # deletion holds the file, which opening it does not show.
        config_path.replace(config_path)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as exc:
        reason = exc.strerror or str(exc)
        raise CortexConfigError(
            _SETTINGS_FIXED.format(path=config_path, reason=reason)
        ) from exc


def _refuse_reset(
    environ: Mapping[str, str],
    config_path: Path,
    new_config: CortexUserConfig | None = None,
) -> None:
    _refuse_linked_data_home(local_data_home(environ))
    # A file that cannot be read may name documents, so it is never taken for empty.
    _refuse_fixed_settings(config_path)
    refusal = reset_refusal(environ, config_path, new_config=new_config)
    if refusal is not None:
        raise CortexConfigError(refusal)
    # Said last: the other refusals name the documents, and matter more.
    folder = config_path.parent
    if is_link(folder):
        target = link_target(folder) or "an unknown place"
        raise CortexConfigError(
            _LINKED_SETTINGS_FOLDER.format(path=folder, target=target)
        )


def _check_new_settings(plan: SetupPlan, python_exe: str) -> None:
    """Refuse a wrong choice while the present settings and index still exist."""
    values = dict(os.environ)
    if plan.kb_path is not None:
        values["CORTEX_KB_PATH"] = plan.kb_path
    folder = values.get("CORTEX_KB_PATH", "").strip().strip('"')
    if folder:
        values["CORTEX_KB_PATH"] = full_folder_path(folder)
    config = resolve_new_config(values, config_path=setup_config.CORTEX_CONFIG_PATH)
    if plan.clients and plan.clients.strip().lower() != "registered":
        parse_client_selection(plan.clients, client_registry(python_exe))
    # Before the section folders are created, and before anything is stopped.
    _refuse_reset(os.environ, setup_config.CORTEX_CONFIG_PATH, config)
    if folder:
        create_section_folders(config, values)


def _remark(line: str) -> str:
    return line if len(line) < _REMARK_LENGTH else line[: _REMARK_LENGTH - 4] + "..."


def _warn_index_left(texts: Sequence[str]) -> None:
    """Name the previous index before anything is deleted, one line per place."""
    for text in texts:
        print(_remark(_INDEX_LEFT + text))


def _warn_removed_links(links: Sequence[tuple[Path, str, str]]) -> None:
    for link, target, state in links:
        # A tool that is open can make a plain folder where the link was.
        if state != "absent" and not is_link(link):
            line = _LINK_LEFT if state == "present" else _LINK_UNREACHABLE
            print(_remark(line.format(target=target, link=link)))


def _write_locks(environ: Mapping[str, str], data_home: Path) -> list[Path]:
    """List the default write lock and the one the settings name."""
    settings = load_write_lock(environ, user_config_path(environ))
    return [data_home / _WRITE_LOCK_NAME, *([Path(settings)] if settings else [])]


def _download_locks(environ: Mapping[str, str], data_home: Path) -> list[Path]:
    """List the locks of the page downloads whose pages a reset would delete."""
    # Lazy import: only a reset reads the settings of the downloads.
    from ingestion.config import IngestionConfigError, load_ingestion_settings
    from ingestion.constants import INGESTION_DIRECTORY_NAME, LOCK_FILE_NAME

    roots = [data_home / INGESTION_DIRECTORY_NAME]
    # Settings that cannot be read start no download.
    with contextlib.suppress(IngestionConfigError, OSError):
        roots.append(load_ingestion_settings(environ=environ).data_root)
    return [
        root / _INGESTION_SOURCE / LOCK_FILE_NAME
        for root in roots
        if root.is_absolute() and documents_inside(str(root), data_home) is not None
    ]


def _page_files(found: ResetLeftovers) -> list[str]:
    """List the files of the downloaded pages that a reset is about to delete."""
    files: list[str] = []
    for entry in filter(_is_page_entry, found.entries):
        if entry.is_dir() and not is_link(entry):
            for folder, _folders, names in os.walk(entry):
                files.extend(os.path.join(folder, name) for name in names)
        else:
            files.append(str(entry))
    return files


def _is_gone(path: str) -> bool:
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        # Nobody knows, so nothing is said.
        return False
    return False


def _left_by_the_reset(environ: Mapping[str, str]) -> list[Path]:
    """List again, after the deletion, what is left that Cortex did not create."""
    try:
        found = reset_leftovers(environ, user_config_path(environ))
    except OSError:
        # The data home no longer answers.
        return []
    return sorted((*found.foreign, *found.named))


def _remove_service_files(directory: Path, lock: Path) -> None:
    """Delete what the service wrote in its folder, then the folder when empty."""
    from daemon_contract import TOKEN_FILE_NAME

    temporaries = directory.glob(f".{TOKEN_FILE_NAME}.*")
    for path in (lock, directory / TOKEN_FILE_NAME, *temporaries):
        with contextlib.suppress(OSError):
            path.unlink()
    with contextlib.suppress(OSError):
        # Fails, as wanted, while a file of the user is there.
        directory.rmdir()


def _stop_service_and_reset() -> ResetResult:
    """Stop the shared service, keep it stopped, then delete the Cortex state.

    Open AI tools start a new service as soon as its lock is free, so the lock is
    held here while the index and the settings are deleted.
    """
    # Lazy imports: only a reset talks to the service.
    from daemon_client import DaemonPaths
    from daemon_contract import DAEMON_DIRECTORY_NAME
    from purge_command import _default_stop_daemon, _probe_active_locks

    environ = dict(os.environ)
    # Checked again next to the deletion, so that no caller can skip it.
    _refuse_reset(environ, user_config_path(environ))
    print("Stopping the shared Cortex service...")
    # The answer is not trusted: only the locks say whether anything still runs.
    _default_stop_daemon(environ)
    data_home = local_data_home(environ)
    # Read while the settings are there: the reset deletes them.
    found = reset_leftovers(environ, user_config_path(environ))
    locks = _write_locks(environ, data_home)
    if not data_home.is_dir():
        if _probe_active_locks(locks):
            raise CortexConfigError(_RESET_BLOCKED)
        _warn_index_left(found.elsewhere)
        return reset_user_state()
    paths = DaemonPaths.from_environ(environ)
    if setup_config._is_linked_directory(paths.directory):
        # The link goes, once its target shows that no service runs there.
        if _probe_active_locks([paths.lock]):
            raise CortexConfigError(_RESET_BLOCKED)
        paths.directory.unlink()
    # Listed before the deletion: afterwards nobody can tell what was there.
    pages = _page_files(found) if found.pages else []
    lock = filelock.FileLock(paths.lock, timeout=0)
    place = paths.directory
    try:
        paths.directory.mkdir(parents=True, exist_ok=True)
        place = paths.lock
        lock.acquire(timeout=0)
    except filelock.Timeout as exc:
        # Also an OSError, so it is told apart first: only this one is a held lock.
        raise CortexConfigError(_RESET_BLOCKED) from exc
    except OSError as exc:
        raise CortexConfigError(
            _SERVICE_FOLDER_UNUSABLE.format(
                path=place, reason=str(exc.strerror or exc).rstrip(".")
            )
        ) from exc
    try:
        if _probe_active_locks(locks):
            raise CortexConfigError(_RESET_BLOCKED)
        if _probe_active_locks(_download_locks(environ, data_home)):
            raise CortexConfigError(_DOWNLOAD_RUNNING)
        _warn_index_left(found.elsewhere)
        # Only a whole entry of the data home can be kept by its name.
        kept = (
            DAEMON_DIRECTORY_NAME,
            *(
                path.name
                for path in (*found.foreign, *found.named)
                if path.parent == data_home
            ),
        )
        # The service folder is held here: its files go once the lock is free.
        result = reset_user_state(
            keep=kept,
            also=[
                path for path in found.entries if not path.is_relative_to(paths.directory)
            ],
            emptied=[
                path for path in found.folders if not path.is_relative_to(paths.directory)
            ],
        )
    except CortexConfigError:
        # No later run can name them: they are gone by then.
        _warn_removed_links(found.links)
        # A folder can lose its pages and stay, so the files are looked at.
        if any(map(_is_gone, pages)):
            print(_PAGES_DELETED)
        raise
    finally:
        lock.release()
    _remove_service_files(paths.directory, paths.lock)
    removed = result.data_home_removed
    with contextlib.suppress(OSError):
        # Fails, as wanted, while the model payload is there.
        data_home.rmdir()
        removed = True
    _warn_removed_links(found.links)
    if found.pages:
        print(_PAGES_DELETED)
    if result.held:
        print(_remark(_HELD_LEFT + ", ".join(map(str, result.held))))
    left = _left_by_the_reset(environ)
    if left:
        # The mark makes Setup show the line on its last page.
        print(f"[WARN] Kept (not created by Cortex): {', '.join(map(str, left))}")
    return replace(result, data_home_removed=removed)


def run_setup(
    plan: SetupPlan,
    *,
    init_fn: InitFn = init_user_config,
    index_fn: IndexFn = _default_index,
    register_fn: RegisterFn = register_clients,
    reset_fn: ResetFn = _stop_service_and_reset,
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
        reset_fn: Guarded user-state reset; by default stops the shared service
            first.
        count_fn: Counts the documents announced before indexing.
        output_fn: Receives the announcement made before indexing.

    Returns:
        A SetupResult describing everything that was done.
    """
    python_exe = plan.python_exe or detect_python()
    if plan.reset:
        _check_new_settings(plan, python_exe)
        reset_fn()
    try:
        return _set_up(
            plan,
            python_exe,
            init_fn=init_fn,
            index_fn=index_fn,
            register_fn=register_fn,
            count_fn=count_fn,
            output_fn=output_fn,
        )
    except Exception:
        if plan.reset:
            # No summary follows: the reader must still learn that the reset ran.
            output_fn(RESET_DONE_LINE)
        raise


def _set_up(
    plan: SetupPlan,
    python_exe: str,
    *,
    init_fn: InitFn,
    index_fn: IndexFn,
    register_fn: RegisterFn,
    count_fn: CountFn,
    output_fn: OutputFn,
) -> SetupResult:
    """Initialize, register and index, once any reset is done."""
    environ = (
        None if plan.kb_path is None else {**os.environ, "CORTEX_KB_PATH": plan.kb_path}
    )
    config_created = init_fn(environ=environ, assume_yes=plan.assume_yes)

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
    if counters.skipped_files:
        summary += f", nothing to do for {counters.skipped_files}"
    if counters.empty_files:
        summary += f", {counters.empty_files} without text or too large"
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


def _render_no_connection(results: Sequence[ClientResult], clients: str | None) -> None:
    if (clients or "").strip().lower() == "none":
        print("No AI tool was connected, as asked. To connect one later: cortex register")
    elif all(client_result_label(item) == _NOT_INSTALLED_LABEL for item in results):
        print("No AI tool was connected. Run `cortex register` once one is installed.")
    else:
        print("No AI tool was connected: the lines above say why and what to run.")


def _render_result(
    result: SetupResult,
    *,
    clients: str | None = None,
    settings_problem: str | None = None,
    folder_missing: bool = False,
) -> None:
    print("\n=== Cortex setup ===")
    if result.reset:
        print(RESET_DONE_LINE)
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
    elif settings_problem is not None:
        print("[SKIP] index skipped: the settings cannot be read")
    else:
        print(NO_INDEX_LINE)
    for result_item in result.client_results:
        label = client_result_label(result_item)
        print(f"[{label}] {result_item.client}: {result_item.message}")
    if folder_missing:
        print('[FAIL] No documents folder is set. Run: cortex setup --kb-path "<folder>"')
        print("=== Setup finished, but no documents folder is set (see above). ===")
    elif settings_problem is not None:
        print(f"[WARN] {settings_problem}")
        print("=== Setup finished, but the settings cannot be used (see above). ===")
    elif result.successful:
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
        _render_no_connection(result.client_results, clients)


def _record_folder(
    config_path: Path,
    kb_path: str,
    snapshot: UserConfigSnapshot,
    output_fn: OutputFn,
) -> bool:
    """Add the folder to a valid settings file that names none."""
    try:
        write_user_config_cas(
            config_path, kb_path=kb_path, expected_hash=snapshot.content_hash
        )
    except (UserConfigMutationError, OSError, ValueError) as exc:
        print(f"[FAIL] The settings could not be changed: {exc}")
        return False
    output_fn(f"[OK] Documents folder set to {kb_path}")
    return True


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
        # argparse reads a single percent sign as a format mark.
        help=(
            "Before setup, delete config.toml and what Cortex recognizes as its own "
            "in %%LOCALAPPDATA%%\\Cortex: the index, the logs, the usage figures and "
            "the downloaded Confluence pages. Keeps the Confluence settings, the "
            "installed models, your documents and any other file."
        ),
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
    except OSError as exc:
        print(_SETUP_UNFINISHED.format(error=exc))
    return 1


def _guided_setup(
    args: argparse.Namespace,
    *,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> int:
    if args.reset:
        # Said before the question, not after the person has agreed.
        _refuse_reset(os.environ, setup_config.CORTEX_CONFIG_PATH)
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
    config_path = setup_config.CORTEX_CONFIG_PATH
    snapshot, problem = (None, None) if reset else _existing_settings(config_path, "")
    plan = SetupPlan(
        clients=_prompt_clients(
            args.clients,
            assume_yes=args.yes,
            input_fn=input_fn,
            output_fn=output_fn,
        ),
        build_index=_prompt_index(
            # Nothing can be indexed from settings that cannot be read.
            args.no_index or problem is not None,
            assume_yes=args.yes,
            input_fn=input_fn,
            output_fn=output_fn,
        ),
        assume_yes=args.yes,
        reset=reset,
        python_exe=args.python,
        kb_path=kb_path,
    )
    if (
        kb_path is not None
        and snapshot is not None
        and snapshot.config is not None
        and not snapshot.config.kb_path
        and not _record_folder(config_path, kb_path, snapshot, output_fn)
    ):
        return 1
    result = run_setup(plan)
    # A folder the plan carried has been written. Otherwise the file, or
    # CORTEX_KB_PATH which the loader counts too, must still name one.
    folder_missing = (
        problem is None
        and kb_path is None
        and not load_user_config(path=config_path).kb_path
    )
    _render_result(
        result,
        clients=plan.clients,
        settings_problem=problem,
        folder_missing=folder_missing,
    )
    return 0 if result.successful and not folder_missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
