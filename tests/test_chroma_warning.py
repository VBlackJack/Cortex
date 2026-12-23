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
"""An update prints nothing about the embedding function Chroma cannot rebuild."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_WARNING = "Could not reconstruct embedding function"
_PROCESS_TIMEOUT_SECONDS = 180
# Stands for the model, which a test neither downloads nor loads.
_MODEL_STUB = """\
import numpy

__version__ = "0.0.0"


class TextEmbedding:
    def __init__(self, **options):
        pass

    def embed(self, texts):
        for _text in texts:
            yield numpy.ones(384, dtype=numpy.float32)
"""


_RERANKER_STUB = """\
class TextCrossEncoder:
    pass
"""


def _environment(tmp_path: Path) -> dict[str, str]:
    stub = tmp_path / "stub" / "fastembed"
    (stub / "rerank" / "cross_encoder").mkdir(parents=True)
    (stub / "__init__.py").write_text(_MODEL_STUB, encoding="utf-8")
    (stub / "rerank" / "__init__.py").write_text("", encoding="utf-8")
    (stub / "rerank" / "cross_encoder" / "__init__.py").write_text(
        _RERANKER_STUB, encoding="utf-8"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("CORTEX_", "PYTHONWARNINGS"))
    }
    environment.update(
        APPDATA=str(tmp_path / "roaming"),
        LOCALAPPDATA=str(tmp_path / "local"),
        USERPROFILE=str(tmp_path / "home"),
        HOME=str(tmp_path / "home"),
        PYTHONPATH=os.pathsep.join([str(stub.parent), str(ROOT)]),
    )
    return environment


def _sync(environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        [sys.executable, "-m", "cli", "sync"],
        cwd=ROOT,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=_PROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return completed


def test_updating_a_changed_document_prints_no_embedding_function_warning(
    tmp_path: Path,
) -> None:
    documents = tmp_path / "documents"
    documents.mkdir()
    document = documents / "note.md"
    document.write_text("# Note\n\nThe first text of the note.\n", encoding="utf-8")
    environment = _environment(tmp_path)
    settings = tmp_path / "roaming" / "Cortex" / "config.toml"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        f"schema_version = 1\nkb_path = '{documents}'\nindex_whole_folder = true\n",
        encoding="utf-8",
    )
    first = _sync(environment)
    document.write_text("# Note\n\nAnother text, after a change.\n", encoding="utf-8")

    second = _sync(environment)

    assert _WARNING not in first.stderr
    assert _WARNING not in second.stderr, second.stderr
