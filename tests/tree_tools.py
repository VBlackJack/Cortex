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
"""Build links and look at whole trees, for the tests of what is deleted."""

from __future__ import annotations

import ctypes
import os
import shutil
import string
import struct
import time
from collections.abc import Iterable
from pathlib import Path

from folder_guard import is_link

# Far above the few milliseconds seen, so that only a lasting hold fails a test.
_RELEASE_SECONDS = 10.0
_RELEASE_POLL_SECONDS = 0.05


def remove_released_tree(folder: Path) -> None:
    """Delete the folder of an index whose client has just been closed.

    Chroma closes its database from a thread of its own, so Windows can still refuse
    the file for an instant. The refusal that lasts is raised.
    """
    deadline = time.monotonic() + _RELEASE_SECONDS
    while True:
        try:
            shutil.rmtree(folder)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_RELEASE_POLL_SECONDS)


def dead_drive() -> str:
    """Return the root of a drive letter that this computer does not have."""
    return next(
        f"{letter}:\\"
        for letter in reversed(string.ascii_uppercase)
        if not os.path.exists(f"{letter}:\\")
    )


def make_link(link: Path, target: Path) -> None:
    """Link to a folder: a junction on Windows, which needs no privilege."""
    if os.name != "nt":
        link.symlink_to(target, target_is_directory=True)
        return
    # Written directly: the shell refuses a target on a drive that is not there.
    link.mkdir()
    substitute = ("\\??\\" + str(target)).encode("utf-16-le")
    shown = str(target).encode("utf-16-le")
    body = (
        struct.pack("<HHHH", 0, len(substitute), len(substitute) + 2, len(shown))
        + substitute
        + b"\0\0"
        + shown
        + b"\0\0"
    )
    data = struct.pack("<LHH", 0xA0000003, len(body), 0) + body
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(
        kernel.CreateFileW(str(link), 0x40000000, 0, None, 3, 0x02200000, None)
    )
    written = ctypes.c_ulong()
    done = kernel.DeviceIoControl(
        handle, 0x900A4, data, len(data), None, 0, ctypes.byref(written), None
    )
    error = ctypes.get_last_error()
    kernel.CloseHandle(handle)
    if not done:
        raise OSError(error, f"cannot create the junction {link}")


def snapshot(root: Path) -> set[Path]:
    """List every entry below a folder, without entering links."""
    found: set[Path] = set()
    with os.scandir(root) as entries:
        for entry in entries:
            path = Path(entry.path)
            found.add(path)
            if entry.is_dir(follow_symlinks=False) and not is_link(path):
                found |= snapshot(path)
    return found


def under(entries: Iterable[Path], paths: Iterable[str]) -> set[Path]:
    """Return the entries that are one of the paths, or lie below one."""
    roots = [Path(path) for path in paths]
    return {
        entry
        for entry in entries
        if any(entry == root or root in entry.parents for root in roots)
    }
