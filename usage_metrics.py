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
"""Local privacy-safe adoption and quality metrics store (`usage.jsonl`).

Records strictly operational metadata (timestamp, surface, mode/status, bounded
latency, and result counters). Query text, document paths, titles, and user
identifiers are never collected.
"""

from __future__ import annotations

import json
import math
import os
import stat
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import filelock

from user_config import local_data_home

METRICS_SCHEMA_VERSION: Literal[1] = 1
METRICS_DIRNAME = "metrics"
METRICS_FILENAME = "usage.jsonl"
METRICS_LOCK_FILENAME = "usage.jsonl.lock"
MAX_LOG_BYTES = 2 * 1024 * 1024
ROTATE_TARGET_BYTES = 1024 * 1024
ROTATE_KEEP_RECORDS = 5_000
MAX_READ_BYTES = 8 * 1024 * 1024
LOCK_TIMEOUT_SECONDS = 0.2

ENV_DOCTOR_READ_ONLY = "CORTEX_DOCTOR_READ_ONLY"
ENV_METRICS_DISABLED = "CORTEX_METRICS_DISABLED"

SEARCH_SURFACES = frozenset({"mcp", "desktop", "cli"})
SYNC_SURFACES = frozenset({"mcp", "desktop", "cli"})
SEARCH_MODES = frozenset({"vector-only", "hybrid", "hybrid+rerank"})
SYNC_STATUSES = frozenset({"succeeded", "partial", "failed", "locked"})

_REPARSE_POINT_FLAG = 0x400
_PRIVATE_FILE_MODE = 0o600
_PROCESS_LOCK = threading.Lock()
_TEST_REDIRECTS: list[tuple[str, Path]] = []


class MetricsReadOnlyError(PermissionError):
    """Raised when a mutating metrics operation is attempted in read-only mode."""


class MetricsUnsafePathError(OSError):
    """Raised when a symlink, junction, or unexpected directory blocks metrics access."""


@dataclass(frozen=True)
class LoadedMetrics:
    """Bounded snapshot read from the local JSONL store."""

    exists: bool
    bytes_size: int
    records: tuple[dict[str, Any], ...]
    skipped_malformed: int
    unsafe_path: bool = False


def _norm_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT_FLAG)


def _is_recording_disabled(environ: Mapping[str, str]) -> bool:
    return environ.get(ENV_DOCTOR_READ_ONLY) == "1" or environ.get(ENV_METRICS_DISABLED) == "1"


def _is_doctor_read_only(environ: Mapping[str, str]) -> bool:
    return environ.get(ENV_DOCTOR_READ_ONLY) == "1"


def metrics_file_path(environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the active local JSONL file path, honoring test-session isolation."""
    values = os.environ if environ is None else environ
    data_home = local_data_home(values)
    norm_home = _norm_key(data_home)
    for source_key, redirected in _TEST_REDIRECTS:
        if norm_home == source_key:
            data_home = redirected
            break
    return data_home / METRICS_DIRNAME / METRICS_FILENAME


def _paths_are_safe(data_file: Path) -> bool:
    """Verify data_home, metrics dir, usage.jsonl, and lock file are not symlinks/junctions."""
    metrics_dir = data_file.parent
    data_home = metrics_dir.parent
    lock_file = data_file.with_name(METRICS_LOCK_FILENAME)
    for dir_candidate in (data_home, metrics_dir):
        if _is_reparse_or_symlink(dir_candidate):
            return False
        if dir_candidate.exists() and not dir_candidate.is_dir():
            return False
    for file_candidate in (data_file, lock_file):
        if _is_reparse_or_symlink(file_candidate):
            return False
        if file_candidate.exists() and file_candidate.is_dir():
            return False
    return True


def _utc_now(now: datetime | None = None) -> datetime:
    current = datetime.now(UTC) if now is None else now
    if current.tzinfo is None:
        return current.replace(tzinfo=UTC)
    return current.astimezone(UTC)


def _utc_now_iso(now: datetime | None = None) -> str:
    return _utc_now(now).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_timestamp(raw: object) -> datetime | None:
    """Parse an ISO-8601 timestamp requiring an explicit UTC offset."""
    if not isinstance(raw, str) or not raw:
        return None
    normalized = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _is_non_negative_int(value: object) -> bool:
    return type(value) is int and value >= 0


def _is_valid_latency(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and type(value) is not bool
        and math.isfinite(float(value))
        and float(value) >= 0.0
    )


def validate_record(raw: object) -> dict[str, Any] | None:
    """Return a normalized copy of one valid metrics event, or None if invalid."""
    if not isinstance(raw, dict):
        return None
    if type(raw.get("v")) is not int or raw.get("v") != METRICS_SCHEMA_VERSION:
        return None
    if parse_utc_timestamp(raw.get("ts")) is None:
        return None
    if not _is_valid_latency(raw.get("latency_ms")):
        return None

    op = raw.get("op")
    if op == "search":
        if (
            raw.get("surface") not in SEARCH_SURFACES
            or raw.get("mode") not in SEARCH_MODES
            or not _is_non_negative_int(raw.get("hit_count"))
            or type(raw.get("zero_hit")) is not bool
            or type(raw.get("degraded")) is not bool
            or type(raw.get("section_filtered")) is not bool
            or type(raw.get("source_filtered")) is not bool
        ):
            return None
        return dict(raw)

    if op == "sync":
        counter_keys = ("published_files", "removed_files", "added_chunks", "error_count")
        if (
            raw.get("surface") not in SYNC_SURFACES
            or raw.get("status") not in SYNC_STATUSES
            or any(not _is_non_negative_int(raw.get(key)) for key in counter_keys)
        ):
            return None
        return dict(raw)

    return None


def _encode_record(record: Mapping[str, Any]) -> bytes:
    return (json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")


def _parse_jsonl_bytes(
    raw_bytes: bytes, *, drop_partial_first_line: bool
) -> tuple[list[bytes], int]:
    """Extract valid canonical lines and count malformed lines."""
    lines = raw_bytes.splitlines()
    if drop_partial_first_line and lines:
        lines = lines[1:]
    valid_lines: list[bytes] = []
    skipped = 0
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            decoded = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            skipped += 1
            continue
        validated = validate_record(decoded)
        if validated is None:
            skipped += 1
            continue
        valid_lines.append(_encode_record(validated))
    return valid_lines, skipped


def _rotate_if_needed(data_file: Path) -> None:
    """Keep newest valid records bounded below ROTATE_KEEP_RECORDS and ROTATE_TARGET_BYTES."""
    if data_file.stat().st_size <= MAX_LOG_BYTES:
        return
    raw_bytes = data_file.read_bytes()
    drop_first = False
    if len(raw_bytes) > MAX_READ_BYTES:
        raw_bytes = raw_bytes[-MAX_READ_BYTES:]
        drop_first = True
    valid_lines, _ = _parse_jsonl_bytes(raw_bytes, drop_partial_first_line=drop_first)
    candidates = valid_lines[-ROTATE_KEEP_RECORDS:]
    selected: list[bytes] = []
    total_bytes = 0
    for encoded in reversed(candidates):
        if selected and total_bytes + len(encoded) > ROTATE_TARGET_BYTES:
            break
        if len(encoded) > ROTATE_TARGET_BYTES and not selected:
            continue
        selected.append(encoded)
        total_bytes += len(encoded)
    selected.reverse()

    tmp_path: Path | None = None
    try:
        fd, raw_tmp = tempfile.mkstemp(
            prefix=".usage-", suffix=".tmp", dir=str(data_file.parent)
        )
        tmp_path = Path(raw_tmp)
        with os.fdopen(fd, "wb") as handle:
            handle.writelines(selected)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, data_file)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _append_record(record: Mapping[str, Any], environ: Mapping[str, str] | None = None) -> bool:
    """Append one validated event record atomically; never raises into caller."""
    values = os.environ if environ is None else environ
    if _is_recording_disabled(values):
        return False
    data_file = metrics_file_path(values)
    if not _paths_are_safe(data_file):
        return False
    encoded = _encode_record(record)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    try:
        with _PROCESS_LOCK:
            data_file.parent.mkdir(parents=True, exist_ok=True)
            if not _paths_are_safe(data_file):
                return False
            lock_path = data_file.with_name(METRICS_LOCK_FILENAME)
            lock = filelock.FileLock(str(lock_path), timeout=LOCK_TIMEOUT_SECONDS)
            with lock:
                if not _paths_are_safe(data_file):
                    return False
                fd = os.open(data_file, flags, _PRIVATE_FILE_MODE)
                try:
                    os.write(fd, encoded)
                finally:
                    os.close(fd)
                _rotate_if_needed(data_file)
        return True
    except (OSError, filelock.Timeout, ValueError):
        return False


def _sanitize_latency(latency_ms: float) -> int:
    if not math.isfinite(latency_ms):
        return 0
    return max(0, int(round(latency_ms)))


def record_search_event(
    *,
    surface: str,
    mode: str,
    latency_ms: float,
    hit_count: int,
    degraded: bool,
    section_filtered: bool,
    source_filtered: bool,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> bool:
    """Record one anonymized search operation."""
    if surface not in SEARCH_SURFACES:
        return False
    normalized_mode = mode if mode in SEARCH_MODES else "vector-only"
    bounded_hits = max(0, int(hit_count))
    record: dict[str, Any] = {
        "v": METRICS_SCHEMA_VERSION,
        "ts": _utc_now_iso(now),
        "op": "search",
        "surface": surface,
        "mode": normalized_mode,
        "latency_ms": _sanitize_latency(latency_ms),
        "hit_count": bounded_hits,
        "zero_hit": bounded_hits == 0,
        "degraded": bool(degraded),
        "section_filtered": bool(section_filtered),
        "source_filtered": bool(source_filtered),
    }
    return _append_record(record, environ=environ)


def record_sync_event(
    *,
    surface: str,
    status: str,
    latency_ms: float,
    published_files: int,
    removed_files: int,
    added_chunks: int,
    error_count: int,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> bool:
    """Record one anonymized sync operation."""
    if surface not in SYNC_SURFACES or status not in SYNC_STATUSES:
        return False
    record: dict[str, Any] = {
        "v": METRICS_SCHEMA_VERSION,
        "ts": _utc_now_iso(now),
        "op": "sync",
        "surface": surface,
        "status": status,
        "latency_ms": _sanitize_latency(latency_ms),
        "published_files": max(0, int(published_files)),
        "removed_files": max(0, int(removed_files)),
        "added_chunks": max(0, int(added_chunks)),
        "error_count": max(0, int(error_count)),
    }
    return _append_record(record, environ=environ)


def _read_bounded_file(data_file: Path) -> LoadedMetrics:
    size = data_file.stat().st_size
    drop_first = False
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(data_file, open_flags)
    try:
        if size > MAX_READ_BYTES:
            os.lseek(fd, size - MAX_READ_BYTES, os.SEEK_SET)
            drop_first = True
        chunks: list[bytes] = []
        remaining = MAX_READ_BYTES
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(fd)
    raw_bytes = b"".join(chunks)
    lines = raw_bytes.splitlines()
    if drop_first and lines:
        lines = lines[1:]
    records: list[dict[str, Any]] = []
    skipped = 0
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            decoded = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            skipped += 1
            continue
        validated = validate_record(decoded)
        if validated is None:
            skipped += 1
            continue
        records.append(validated)
    return LoadedMetrics(
        exists=True,
        bytes_size=size,
        records=tuple(records),
        skipped_malformed=skipped,
    )


def load_metrics(environ: Mapping[str, str] | None = None) -> LoadedMetrics:
    """Read local usage metrics safely without ever creating an absent store."""
    values = os.environ if environ is None else environ
    data_file = metrics_file_path(values)
    if not _paths_are_safe(data_file):
        return LoadedMetrics(
            exists=False,
            bytes_size=0,
            records=(),
            skipped_malformed=0,
            unsafe_path=True,
        )
    if not data_file.is_file():
        return LoadedMetrics(exists=False, bytes_size=0, records=(), skipped_malformed=0)

    if _is_doctor_read_only(values):
        return _read_bounded_file(data_file)

    lock_path = data_file.with_name(METRICS_LOCK_FILENAME)
    with _PROCESS_LOCK:
        if not _paths_are_safe(data_file):
            return LoadedMetrics(
                exists=False,
                bytes_size=0,
                records=(),
                skipped_malformed=0,
                unsafe_path=True,
            )
        lock = filelock.FileLock(str(lock_path), timeout=LOCK_TIMEOUT_SECONDS)
        with lock:
            if not data_file.is_file():
                return LoadedMetrics(exists=False, bytes_size=0, records=(), skipped_malformed=0)
            return _read_bounded_file(data_file)


def reset_metrics(environ: Mapping[str, str] | None = None) -> bool:
    """Delete local usage metrics if present without altering config or index state."""
    values = os.environ if environ is None else environ
    if _is_doctor_read_only(values):
        raise MetricsReadOnlyError(
            "Cannot reset metrics while read-only diagnostic mode is active."
        )
    data_file = metrics_file_path(values)
    if not _paths_are_safe(data_file):
        raise MetricsUnsafePathError("Refusing to reset metrics through an unsafe path.")
    if not data_file.exists():
        return False

    lock_path = data_file.with_name(METRICS_LOCK_FILENAME)
    with _PROCESS_LOCK:
        if not _paths_are_safe(data_file):
            raise MetricsUnsafePathError("Refusing to reset metrics through an unsafe path.")
        lock = filelock.FileLock(str(lock_path), timeout=LOCK_TIMEOUT_SECONDS)
        with lock:
            if not data_file.exists():
                return False
            data_file.unlink()
            return True


__all__ = [
    "ENV_DOCTOR_READ_ONLY",
    "ENV_METRICS_DISABLED",
    "LOCK_TIMEOUT_SECONDS",
    "LoadedMetrics",
    "MAX_LOG_BYTES",
    "MAX_READ_BYTES",
    "METRICS_DIRNAME",
    "METRICS_FILENAME",
    "METRICS_LOCK_FILENAME",
    "METRICS_SCHEMA_VERSION",
    "MetricsReadOnlyError",
    "MetricsUnsafePathError",
    "ROTATE_KEEP_RECORDS",
    "ROTATE_TARGET_BYTES",
    "SEARCH_MODES",
    "SEARCH_SURFACES",
    "SYNC_STATUSES",
    "SYNC_SURFACES",
    "load_metrics",
    "metrics_file_path",
    "parse_utc_timestamp",
    "record_search_event",
    "record_sync_event",
    "reset_metrics",
    "validate_record",
]
