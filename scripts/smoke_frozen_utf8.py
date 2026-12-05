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
"""Fail unless a frozen Cortex executable writes UTF-8 on piped stdout and stderr.

The executable is invoked with an argument that contains non-ASCII characters;
the usage error echoes that argument, so the captured bytes show which encoding
the process used. The PyInstaller bootloader ignores ``PYTHONUTF8``, so the
check clears both Python encoding variables to measure the shipped behavior.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

_PROBE: Final[str] = "\u00e9\u20ac"
_PROBE_UTF8: Final[bytes] = _PROBE.encode("utf-8")
_PROBE_CP1252: Final[bytes] = _PROBE.encode("cp1252")
_TIMEOUT_SECONDS: Final[int] = 120
_ENCODING_VARIABLES: Final[tuple[str, ...]] = ("PYTHONUTF8", "PYTHONIOENCODING")
_EXIT_OK: Final[int] = 0
_EXIT_FAILED: Final[int] = 1
_MSG_TIMEOUT: Final[str] = "Frozen executable did not exit within {seconds} seconds."
_MSG_MISSING_UTF8: Final[str] = "Frozen executable output lacks the UTF-8 bytes of the probe."
_MSG_CP1252: Final[str] = "Frozen executable output carries the cp1252 bytes of the probe."
_MSG_OK: Final[str] = "Frozen executable writes UTF-8 on piped stdout and stderr."


def _clean_environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _ENCODING_VARIABLES}


def check(executable: Path) -> str | None:
    """Return a failure message, or None when the executable writes UTF-8."""
    try:
        completed = subprocess.run(
            [str(executable), _PROBE],
            capture_output=True,
            check=False,
            env=_clean_environment(),
            timeout=_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return _MSG_TIMEOUT.format(seconds=_TIMEOUT_SECONDS)
    captured = completed.stdout + completed.stderr
    if _PROBE_UTF8 not in captured:
        return _MSG_MISSING_UTF8
    if _PROBE_CP1252 in captured:
        return _MSG_CP1252
    return None


def main(argv: Sequence[str] | None = None) -> int:
    """Run the check against the executable given on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    namespace = parser.parse_args(argv)
    failure = check(namespace.executable)
    if failure is not None:
        sys.stderr.write(failure + "\n")
        return _EXIT_FAILED
    sys.stdout.write(_MSG_OK + "\n")
    return _EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
