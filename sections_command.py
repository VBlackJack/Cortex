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
"""`cortex sections`: list, add or remove the folders that are searched.

A command for people: it has no machine output. Writes go through the same
locked compare-and-swap writer as `cortex config`.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from confluence_writer.constants import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_INVALID_INPUT,
    EXIT_LOCKED,
    EXIT_OK,
)
from index_contract import ROOT_SECTION
from section_roots import locate_section
from user_config import CortexConfigError, CortexUserConfig, load_user_config, user_config_path
from user_config_mutation import (
    UserConfigConflictError,
    UserConfigLockedError,
    UserConfigMutationError,
    UserConfigSnapshot,
    read_user_config_snapshot,
    write_section_list_cas,
)

_ACTION_ADD = "add"
_ACTION_REMOVE = "remove"
_SECTIONS_VARIABLE = "CORTEX_INDEX_SECTIONS"
_NEXT_SYNC = "Next: cortex sync"
_NEXT_SETUP = "Next: cortex setup"
_STATE_SEARCHED = "searched"
_STATE_MISSING = "folder missing"
_INDENT = "  "
_COLUMN_GAP = 3
# A name made of anything else must be quoted to be typed back as one argument.
_PLAIN_ARGUMENT = re.compile(r"[\w.-]+")


class _Refused(Exception):
    """A request that cannot be carried out, with the text that explains it."""

    def __init__(self, message: str, code: int = EXIT_INVALID_INPUT) -> None:
        super().__init__(message)
        self.code = code


def build_parser(prog: str = "cortex sections") -> argparse.ArgumentParser:
    """Build the `cortex sections` command-line parser."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="List, add or remove the folders that are searched. "
        "With no argument, list them.",
    )
    actions = parser.add_subparsers(dest="action")
    add_parser = actions.add_parser(_ACTION_ADD, help="Search one more folder")
    add_parser.add_argument(
        "name", help="A folder of the documents folder, or a new name when --folder is given"
    )
    add_parser.add_argument(
        "--folder",
        help="Absolute path of a folder outside the documents folder to search under NAME",
    )
    remove_parser = actions.add_parser(
        _ACTION_REMOVE, help="Stop searching a folder; its files are not touched"
    )
    remove_parser.add_argument("name", help="Name of a searched folder")
    return parser


def _load(environ: Mapping[str, str]) -> CortexUserConfig:
    try:
        return load_user_config(environ=environ)
    except CortexConfigError as exc:
        raise _Refused(f"The settings cannot be read: {exc}") from exc


def _documents_folder(config: CortexUserConfig) -> str:
    if not config.kb_path:
        raise _Refused(f"No documents folder is set yet.\n{_NEXT_SETUP}")
    return config.kb_path


def _other_folders(config: CortexUserConfig, documents: Path) -> list[str]:
    """Folders directly under the documents folder that are neither searched nor excluded."""
    searched = {os.path.normcase(name) for name in config.included_sections}
    try:
        children = list(documents.iterdir())
    except OSError:
        return []
    return sorted(
        child.name
        for child in children
        if os.path.isdir(child)
        and not child.name.startswith(".")
        and child.name not in config.excluded_dirs
        and os.path.normcase(child.name) not in searched
    )


def _render_list(config: CortexUserConfig) -> str:
    documents = Path(_documents_folder(config))
    if config.index_whole_folder:
        return (
            f"Every folder under {documents} is searched. "
            "There is nothing to add or remove."
        )
    lines = [f"Documents folder: {documents}"]
    names = sorted(config.included_sections)
    width = max((len(name) for name in names), default=0) + _COLUMN_GAP
    state_width = len(_STATE_MISSING) + _COLUMN_GAP
    for name in names:
        location = locate_section(documents, name, config.section_roots)
        present = os.path.isdir(location.directory)
        state = _STATE_SEARCHED if present else _STATE_MISSING
        path = str(location.directory) if location.mounted or not present else ""
        lines.append(f"{_INDENT}{name:<{width}}{state:<{state_width}}{path}".rstrip())
    others = _other_folders(config, documents)
    if others:
        lines.append(f"Not searched: {', '.join(others)}")
    return "\n".join(lines)


def _writable_snapshot(environ: Mapping[str, str]) -> UserConfigSnapshot:
    """Read the file to change, refusing every case where a change cannot take effect."""
    path = user_config_path(environ)
    try:
        snapshot = read_user_config_snapshot(path, environ=environ)
    except (OSError, CortexConfigError) as exc:
        raise _Refused(f"The settings cannot be read: {exc}") from exc
    effective = _load(environ)
    if environ.get(_SECTIONS_VARIABLE, "").strip() and (
        snapshot.config is None
        or effective.included_sections != snapshot.config.included_sections
    ):
        raise _Refused(
            f"The {_SECTIONS_VARIABLE} variable sets the searched folders, so a change "
            "here would have no effect. Remove the variable, then try again."
        )
    if not snapshot.present:
        raise _Refused(f"There is no settings file yet.\n{_NEXT_SETUP}")
    if snapshot.config is None:
        raise _Refused(f"The settings file is invalid: {snapshot.error}")
    if effective.index_whole_folder:
        raise _Refused(
            "The whole documents folder is searched: there is nothing to add or remove."
        )
    return snapshot


def _is_folder_name(name: str) -> bool:
    return (
        bool(name)
        and name == name.strip()
        and name.isprintable()
        and name != ROOT_SECTION
        and not name.startswith(".")
        and not any(separator in name for separator in ("/", "\\", ":"))
    )


def _searched_name(config: CortexUserConfig, name: str) -> str | None:
    """Return the configured spelling of ``name``, or None when it is not searched."""
    wanted = os.path.normcase(name)
    return next(
        (known for known in config.included_sections if os.path.normcase(known) == wanted),
        None,
    )


def _argument(value: str) -> str:
    return value if _PLAIN_ARGUMENT.fullmatch(value) else f'"{value}"'


def _add(
    name: str,
    folder: str | None,
    snapshot: UserConfigSnapshot,
    environ: Mapping[str, str],
) -> str:
    config = _load(environ)
    known = _searched_name(config, name)
    if known is not None:
        message = f"{known} is already searched."
        if folder is not None:
            message += (
                f' To change its folder: cortex config set-root {_argument(known)} "{folder}"'
            )
        return message
    if not _is_folder_name(name):
        raise _Refused(f"'{name}' is not a folder name.")
    if name in config.excluded_dirs:
        raise _Refused(f"{name} is in the excluded folders, so it cannot be searched.")
    if folder is None:
        documents = Path(_documents_folder(config))
        others = _other_folders(config, documents)
        match = next(
            (other for other in others if os.path.normcase(other) == os.path.normcase(name)),
            None,
        )
        if match is None:
            available = (
                f"Folders that can be added: {', '.join(others)}"
                if others
                else f"There is no other folder to add under {documents}."
            )
            raise _Refused(f"There is no folder named {name} under {documents}.\n{available}")
        name = match
    elif not Path(folder).is_absolute() or not os.path.isdir(folder):
        raise _Refused(f"--folder must be the absolute path of an existing folder: {folder}")
    write_section_list_cas(
        user_config_path(environ),
        add=name,
        root=folder,
        expected_hash=str(snapshot.content_hash),
        environ=environ,
    )
    return f"{name} is now searched.\n{_NEXT_SYNC}"


def _remove(name: str, snapshot: UserConfigSnapshot, environ: Mapping[str, str]) -> str:
    config = _load(environ)
    known = _searched_name(config, name)
    if known is None:
        searched = ", ".join(sorted(config.included_sections))
        raise _Refused(f"{name} is not a searched folder.\nSearched folders: {searched}")
    if len(config.included_sections) == 1:
        raise _Refused(
            f"{known} is the only searched folder. Without it nothing would be searched: "
            "add another folder first."
        )
    write_section_list_cas(
        user_config_path(environ),
        remove=known,
        expected_hash=str(snapshot.content_hash),
        environ=environ,
    )
    return f"{known} is no longer searched. Your files are not touched.\n{_NEXT_SYNC}"


def _run(namespace: argparse.Namespace, environ: Mapping[str, str]) -> str:
    if namespace.action is None:
        return _render_list(_load(environ))
    snapshot = _writable_snapshot(environ)
    if namespace.action == _ACTION_ADD:
        return _add(namespace.name, namespace.folder, snapshot, environ)
    return _remove(namespace.name, snapshot, environ)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Run `cortex sections` and return a standard Cortex exit code."""
    namespace = build_parser().parse_args(argv)
    values = os.environ if environ is None else environ
    try:
        message = _run(namespace, values)
    except _Refused as exc:
        sys.stderr.write(f"{exc}\n")
        return exc.code
    except UserConfigConflictError:
        sys.stderr.write(
            "The settings were changed by someone else meanwhile. Nothing was written: "
            "run the command again.\n"
        )
        return EXIT_CONFLICT
    except UserConfigLockedError:
        sys.stderr.write("The settings are being changed by another process. Try again.\n")
        return EXIT_LOCKED
    except (OSError, ValueError, UserConfigMutationError) as exc:
        sys.stderr.write(f"The settings could not be saved: {exc}\n")
        return EXIT_ERROR
    sys.stdout.write(message + "\n")
    return EXIT_OK


__all__ = ["build_parser", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
