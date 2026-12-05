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
"""Force UTF-8 on piped standard streams, whatever the Windows ANSI code page is.

Cortex emits JSON contracts on stdout and log lines (with paths) on stderr. When
those streams are pipes, Python on Windows encodes them in the ANSI code page
(cp1252), and the PyInstaller bootloader ignores ``PYTHONUTF8`` and
``PYTHONIOENCODING``. Consumers decode both streams as strict UTF-8, so an
accented path or page title would break them.
"""

from __future__ import annotations

import sys
from typing import Any, Final

_UTF8: Final[str] = "utf-8"
_ESCAPE_UNENCODABLE: Final[str] = "backslashreplace"


def _reconfigure_if_piped(stream: Any, **options: str) -> None:
    """Reconfigure one stream when it is a non-interactive text stream."""
    if stream is None:
        return
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    try:
        if stream.isatty():
            # PEP 528: the console writes UTF-16 already; leave it untouched.
            return
        reconfigure(**options)
    except (AttributeError, OSError, ValueError):
        # A closed or exotic stream keeps its current encoding.
        return


def force_utf8_stdio() -> None:
    """Make stdout strict UTF-8 and stderr UTF-8 with escapes when they are not TTYs.

    stderr escapes unencodable characters instead of raising, so a log line can
    never abort a command. Never raises.
    """
    _reconfigure_if_piped(sys.stdout, encoding=_UTF8)
    _reconfigure_if_piped(sys.stderr, encoding=_UTF8, errors=_ESCAPE_UNENCODABLE)
