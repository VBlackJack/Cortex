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
"""Process environment defaults that must exist before numpy is imported.

Importing this module has a side effect: it sets ``OPENBLAS_NUM_THREADS`` when
the variable is absent. OpenBLAS reserves one buffer per thread when numpy loads
and ignores a change made afterwards, so entry modules import this one before any
other project or third-party module. Cortex computes embeddings in onnxruntime,
which has its own thread pool.

Standard library only.
"""

from __future__ import annotations

import os

OPENBLAS_THREADS_VARIABLE = "OPENBLAS_NUM_THREADS"
OPENBLAS_DEFAULT_THREADS = "1"

# A value the user already set wins.
os.environ.setdefault(OPENBLAS_THREADS_VARIABLE, OPENBLAS_DEFAULT_THREADS)
