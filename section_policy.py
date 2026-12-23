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
"""Which indexed passages may still be served.

The index keeps the passages of a section the user removed, or of a folder the
user excluded, until the next update. Every read applies this rule to what it
finds, so that they are never shown.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chunker_utils import is_excluded_path
from config import INGESTION_DOCUMENT_SECTION
from index_contract import INGESTION_DOMAIN, classify_index_domain


@dataclass(frozen=True)
class ServingPolicy:
    """The settings that decide what the current configuration would index."""

    index_whole_folder: bool
    included_sections: frozenset[str]
    excluded_dirs: frozenset[str]
    exclude_files: frozenset[str]

    def serves(self, metadata: Mapping[str, Any]) -> bool:
        """True for a collected document, or a file an update would index today.

        A file is judged on its stored path, never on its stored section label:
        after a change of mode the label stays ``.`` until the next update.
        """
        domain = classify_index_domain(metadata, ingestion_section=INGESTION_DOCUMENT_SECTION)
        if domain == INGESTION_DOMAIN:
            return True
        stored = metadata.get("path")
        if not isinstance(stored, str) or not stored:
            return False
        path = stored.replace("\\", "/")
        if not self.index_whole_folder and not any(
            path.startswith(f"{section}/") for section in self.included_sections
        ):
            return False
        return not is_excluded_path(
            Path(path), excluded_dirs=self.excluded_dirs, exclude_files=self.exclude_files
        )


__all__ = ["ServingPolicy"]
