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
"""
Pytest bootstrap: put the project root on sys.path and make the suite hermetic.
"""

import atexit
import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Cortex resolves KB_PATH once, at import time, from the environment or the
# user's config.toml. On a clean machine (CI) that leaves it unset, so tests
# that chunk or read freshness fail with "Missing required 'kb_path'"; they pass
# only where a developer happens to have Cortex configured. Provide a throwaway
# kb_path (unless one is already set) before any Cortex module is imported, so
# tests never depend on an ambient vault.
if "CORTEX_KB_PATH" not in os.environ:
    _KB_TMP = tempfile.mkdtemp(prefix="cortex-test-kb-")
    os.environ["CORTEX_KB_PATH"] = _KB_TMP
    atexit.register(shutil.rmtree, _KB_TMP, ignore_errors=True)

# The write lock path is resolved the same way, and its default is the developer's real
# data home. A `cortex sync` running on the machine holds that lock for minutes, and six
# sync tests then fail on the lock timeout with nothing wrong in the code. Point the
# suite at a throwaway lock instead, unless the caller chose one.
if "CORTEX_WRITE_LOCK_PATH" not in os.environ:
    _LOCK_TMP = tempfile.mkdtemp(prefix="cortex-test-lock-")
    os.environ["CORTEX_WRITE_LOCK_PATH"] = os.path.join(_LOCK_TMP, "chroma_db.write.lock")
    atexit.register(shutil.rmtree, _LOCK_TMP, ignore_errors=True)


@pytest.fixture(autouse=True, scope="session")
def _isolated_log_dir() -> Iterator[None]:
    """Keep the rotating log an in-process entry point opens out of the data home.

    configure_logging() resolves its directory from cortex_logging.CORTEX_LOG_DIR
    at call time. Left alone, that is the developer's real Cortex data home, so
    fixture errors would land in the file `cortex doctor` reads. The model cache
    shares that home, so the home itself must stay put; only the log moves.
    """
    import cortex_logging

    directory = tempfile.mkdtemp(prefix="cortex-test-logs-")
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(cortex_logging, "CORTEX_LOG_DIR", directory)
        yield
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture(autouse=True, scope="session")
def _isolated_metrics_dir() -> Iterator[None]:
    """Keep test search/sync metrics out of the developer's ambient data home."""
    from pathlib import Path

    import usage_metrics
    from user_config import local_data_home

    directory = tempfile.mkdtemp(prefix="cortex-test-metrics-")
    redirect_base = Path(directory) / "Cortex"
    ambient_paths = {
        os.path.normcase(os.path.abspath(local_data_home(os.environ))),
        os.path.normcase(os.path.abspath(local_data_home({}))),
    }
    redirects = [
        (source_key, redirect_base)
        for source_key in sorted(ambient_paths)
    ]
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(usage_metrics, "_TEST_REDIRECTS", redirects)
        yield
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture(autouse=True)
def _restore_cortex_logger() -> Iterator[None]:
    """Detach the handlers an in-process entry point installs on the cortex logger.

    configure_logging() binds a stream handler to sys.stderr, which pytest swaps
    for a per-test capture stream. A handler left behind writes to a closed
    stream in every later test that logs through `cortex`, and the logger keeps
    propagate=False, which hides its records from caplog.
    """
    logger = logging.getLogger("cortex")
    handlers = list(logger.handlers)
    level = logger.level
    propagate = logger.propagate
    yield
    for handler in logger.handlers:
        if handler not in handlers:
            handler.close()
    logger.handlers[:] = handlers
    logger.setLevel(level)
    logger.propagate = propagate


@pytest.fixture
def restored_mcp_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo, after the test, the wrapping of the tools by a tool runtime."""
    import server
    import tool_runtime

    for tool in server.mcp._tool_manager.list_tools():
        monkeypatch.setattr(tool, "fn", tool.fn)
        monkeypatch.setattr(tool, "is_async", tool.is_async)
    monkeypatch.setattr(tool_runtime, "_current", tool_runtime._current)
