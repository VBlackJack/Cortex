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
"""Look at folders without waiting for a server that does not answer."""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

FOLDER_CHECK_TIMEOUT_SECONDS: Final = 2.0
UNANSWERED_FOLDER_MEMORY_SECONDS: Final = 60.0

# Folders that did not answer in time, and until when they are not asked again.
unanswered_folders: dict[str, float] = {}


def _look(path: Path, found: list[bool], unanswered: dict[str, float]) -> None:
    try:
        answer = path.is_dir()
    except OSError:
        answer = False
    # The answer first: the waiting thread looks at it after writing the memory.
    found.append(answer)
    if answer:
        unanswered.pop(str(path), None)


def are_folders(
    paths: Sequence[Path],
    *,
    timeout: float | None = None,
    unanswered: dict[str, float] | None = None,
) -> list[bool]:
    """Look at several folders at once, and wait for all of them only so long.

    Windows can take 20 seconds to give up on a server, and a tool call holds the
    only read slot of the shared service. A folder that did not answer counts as
    no folder, and is not asked again for a while. A helper thread that is left
    behind is a daemon, so it does not keep the program running.
    """
    limit = FOLDER_CHECK_TIMEOUT_SECONDS if timeout is None else timeout
    memory = unanswered_folders if unanswered is None else unanswered
    asked: list[tuple[Path, threading.Thread | None, list[bool]]] = []
    for path in paths:
        found: list[bool] = []
        thread = None
        if time.monotonic() >= memory.get(str(path), 0.0):
            thread = threading.Thread(target=_look, args=(path, found, memory), daemon=True)
            thread.start()
        asked.append((path, thread, found))
    deadline = time.monotonic() + limit
    answers = []
    for path, thread, found in asked:
        if thread is not None:
            thread.join(max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                memory[str(path)] = time.monotonic() + UNANSWERED_FOLDER_MEMORY_SECONDS
                # The answer may have arrived between the wait and the write.
                if found and found[0]:
                    memory.pop(str(path), None)
        answers.append(bool(found) and found[0])
    return answers


__all__ = [
    "FOLDER_CHECK_TIMEOUT_SECONDS",
    "UNANSWERED_FOLDER_MEMORY_SECONDS",
    "are_folders",
    "unanswered_folders",
]
