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
"""One walk of a source folder that says what it could not read.

A folder that cannot be listed is not an empty folder: its files may still exist.
Callers must therefore be able to tell the two apart, which ``rglob`` does not
allow, since it ignores the error.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path

# Windows reparse tag of a junction. The stat module defines it only on Windows.
_MOUNT_POINT_REPARSE_TAG = 0xA0000003
# Windows marks with both the folders it forbids listing: the profile junctions
# (Documents\My Music and the like), System Volume Information and $RECYCLE.BIN.
_PROTECTED_ATTRIBUTES = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
# The record of an update stores the file time as a signed 64-bit integer, and a
# file system can hold dates outside of it (1601, or after 2262).
_MIN_STORED_TIME_NS = -(2**63)
_MAX_STORED_TIME_NS = 2**63 - 1


@dataclass(frozen=True)
class SourceWalk:
    """The matching files of one walk and the locations it could not read."""

    files: list[Path]
    unreadable: list[Path]
    # Size and modification time (ns) of each file, as its folder listed them.
    stats: dict[Path, tuple[int, int]] = field(default_factory=dict)
    # Hidden system folders that refused the listing: not an error, but not seen.
    silent: list[Path] = field(default_factory=list)


def _normalized_real_path(path: str | Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _leads_back(junction: str, ancestors: list[Path]) -> bool:
    """True when a junction leads to a folder already being walked, or above it."""
    target = _normalized_real_path(junction)
    prefix = os.path.join(target, "")
    return any(
        real == target or real.startswith(prefix)
        for real in map(_normalized_real_path, ancestors)
    )


def walk_source_files(
    base: Path,
    suffixes: Collection[str],
    *,
    prune: Callable[[Path], bool] | None = None,
) -> SourceWalk:
    """Walk ``base`` once and return its files with one of the lowercase ``suffixes``.

    Symbolic links to folders are not entered; junctions are, unless one leads back
    to a folder of its own chain. A folder for which ``prune`` returns True is not
    entered, so an unreadable one is not reported either. A location that cannot be
    listed or typed is reported and the walk goes on; a hidden system folder that
    cannot be listed is not reported in ``unreadable`` but in ``silent``.

    Size and date come from the listing itself, so that two walks can only differ
    when a file changed; a symbolic link gives those of its target.
    """
    files: list[Path] = []
    unreadable: list[Path] = []
    stats: dict[Path, tuple[int, int]] = {}
    silent_folders: list[Path] = []
    # Each entry: the folder, its ancestors up to the base, and whether a refusal
    # to list it is expected.
    pending: list[tuple[Path, list[Path], bool]] = [(base, [], False)]
    while pending:
        directory, ancestors, silent = pending.pop()
        try:
            iterator = os.scandir(directory)
        except OSError:
            (silent_folders if silent else unreadable).append(directory)
            continue
        chain = [*ancestors, directory]
        try:
            with iterator:
                for entry in iterator:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            status = entry.stat(follow_symlinks=False)
                            junction = (
                                getattr(status, "st_reparse_tag", 0) == _MOUNT_POINT_REPARSE_TAG
                            )
                            folder = Path(entry.path)
                            if prune is not None and prune(folder):
                                continue
                            if junction and _leads_back(entry.path, chain):
                                continue
                            attributes = getattr(status, "st_file_attributes", 0)
                            protected = (
                                attributes & _PROTECTED_ATTRIBUTES == _PROTECTED_ATTRIBUTES
                            )
                            pending.append((folder, chain, protected))
                        elif entry.is_file() and Path(entry.name).suffix.lower() in suffixes:
                            listed = Path(entry.path)
                            files.append(listed)
                            status = entry.stat()
                            modified = min(
                                max(status.st_mtime_ns, _MIN_STORED_TIME_NS),
                                _MAX_STORED_TIME_NS,
                            )
                            stats[listed] = (status.st_size, modified)
                    except OSError:
                        unreadable.append(Path(entry.path))
        except OSError:
            unreadable.append(directory)
    return SourceWalk(files=files, unreadable=unreadable, stats=stats, silent=silent_folders)


__all__ = ["SourceWalk", "walk_source_files"]
