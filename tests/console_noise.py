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
"""Set aside what a native library writes by itself on a console."""

from __future__ import annotations

import re
from typing import Final

# On some virtual machines onnxruntime warns about the PCI bus as soon as it is loaded,
# from native code. Only that whole line, colour codes included, is set aside.
_ONNXRUNTIME_WARNING: Final = re.compile(
    r"^\x1b\[0;93m\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+ "
    r"\[W:onnxruntime:[^\]\n]*\] [^\n]*\x1b\[m(?:\n|\Z)",
    re.MULTILINE,
)


def without_native_warnings(stderr: str) -> str:
    """Return what was written on stderr, without the warnings of onnxruntime."""
    return _ONNXRUNTIME_WARNING.sub("", stderr)
