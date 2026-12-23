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
"""`cortex status`: is the index up to date, and if not, why."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from confluence_writer.constants import EXIT_INVALID_INPUT, EXIT_OK
from index_record import parse_time
from index_status import (
    FOLDER_EMPTY_NOTICE,
    build_status,
    headline,
    notice_sentence,
    unknown_cause,
)

_NEXT_SYNC = "Next: cortex sync"
_NEXT_REBUILD = "Next: cortex sync, which explains how to rebuild the index"
_NEXT_SETUP = "Next: cortex setup"
_NEXT_SECTIONS = "Next: cortex sections"
_PREVIOUS_TEXT = (
    "Text indexed from them before can still be found. "
    "Once they can be opened, run: cortex sync"
)
_ORIGINS = {
    "environment": "from the CORTEX_KB_PATH variable",
    "config": "from the configuration file",
}
_RESULTS = {"succeeded": "succeeded", "partial": "finished with problems", "failed": "failed"}


def build_parser(prog: str = "cortex status") -> argparse.ArgumentParser:
    """Build the parser shared with machine surface checks."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Say whether the index is up to date. Writes nothing.",
    )
    parser.add_argument("--json", action="store_true", help="Emit the status contract as JSON")
    return parser


def _local_time(value: str) -> str:
    parsed: datetime | None = parse_time(value.replace("Z", "+00:00"))
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M") if parsed else value


def _next_step(report: Mapping[str, Any]) -> str | None:
    state = report["state"]
    if state == "no_folder":
        return _NEXT_SETUP
    if state == "rebuild_required" and "embedding" in report["rebuild"]["reasons"]:
        return _NEXT_REBUILD
    if report["update_in_progress"]:
        return None
    if state == "unknown":
        # A sync cannot settle an emptied folder, which keeps what was indexed, a
        # folder that answers too slowly, settings or an index that cannot be read,
        # or a section folder that is gone. What cannot be opened already has its own
        # advice.
        cause = unknown_cause(report)
        if cause in {"unreadable", "collected"} and report["sections_missing"]:
            return _NEXT_SECTIONS
        if cause in {"walk_cut", "folder_emptied", "collected", "unreadable", "index_unread"}:
            return None
    return _NEXT_SYNC if state in {"outdated", "never", "rebuild_required", "unknown"} else None


def render_text(report: Mapping[str, Any]) -> str:
    """Render the report for a person, the answer first."""
    lines = [headline(report)]
    folder = report["knowledge_base"]
    if folder["path"]:
        lines.append(f"Folder: {folder['path']} ({_ORIGINS.get(folder['origin'], 'unknown')})")
    index = report["index"]
    if index["present"]:
        documents = "unknown" if index["documents"] is None else index["documents"]
        passages = "unknown" if index["passages"] is None else index["passages"]
        lines.append(f"Indexed documents: {documents}, passages: {passages}")
    last = report["last_update"]
    if last and last["completed_at"]:
        result = _RESULTS.get(last["result"], last["result"])
        lines.append(f"Last update: {_local_time(last['completed_at'])}, {result}")
    if report["update_in_progress"]:
        lines.append("An update is in progress.")
    if report["sections_missing"]:
        lines.append(f"Missing sections: {', '.join(report['sections_missing'])}")
    unreadable = report["unreadable"]
    if unreadable["count"]:
        lines.append(
            f"Could not be read ({unreadable['count']}): {', '.join(unreadable['samples'])}"
        )
        lines.append(_PREVIOUS_TEXT)
    # The first line already says that the folder is empty.
    lines.extend(
        notice_sentence(notice)
        for notice in report["notices"]
        if notice["code"] != FOLDER_EMPTY_NOTICE
    )
    step = _next_step(report)
    if step:
        lines.append(step)
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Print the status and return 0, or 6 when the configuration is invalid."""
    args = build_parser().parse_args(argv)
    report = build_status(dict(os.environ))
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_text(report)
    sys.stdout.write(text + "\n")
    return EXIT_INVALID_INPUT if report["state"] == "configuration_invalid" else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
