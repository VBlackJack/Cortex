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
"""Run a program with a time limit that also holds on Windows."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from contextlib import suppress
from typing import Any, Final

# How long the pipes of a killed program are still waited for.
_STOP_SECONDS: Final = 2.0


def run_bounded(
    command: Sequence[str], *, timeout: float, capture_output: bool, **options: Any
) -> subprocess.CompletedProcess[str]:
    """Run a probe like subprocess.run, with a time limit that also holds on Windows.

    There, subprocess.run waits without a limit, once it has killed the program,
    for every process that program started and that still holds a pipe.
    """
    pipe = subprocess.PIPE if capture_output else None
    process = subprocess.Popen(command, stdout=pipe, stderr=pipe, **options)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        # No context manager and no close: a reader thread may still use the pipes.
        with suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=_STOP_SECONDS)
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
