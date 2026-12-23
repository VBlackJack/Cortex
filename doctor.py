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
"""Layered, strictly read-only Cortex support diagnostics."""

from __future__ import annotations

import argparse
import fnmatch
import gc
import importlib.util
import json
import os
import shutil
import sqlite3
import ssl
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

from _version import __version__
from bounded_process import run_bounded
from daemon_contract import SERVER_MODE_SHARED
from data_home import (
    LOG_ROTATION_TEMP_SUFFIX,
    LOG_TIMESTAMP_FORMAT,
    migration_state,
    refuse_absent_root,
)

if TYPE_CHECKING:
    from daemon_command import DaemonStatusReport
    from setup_config import ClientTarget
from dependencies import REQUIRED_PACKAGES
from index_contract import (
    COLLECTION_NAME,
    LEXICAL_INDEX_CONTRACT_VERSION,
    is_attested_fastembed_migration,
)
from index_metadata import (
    CHROMA_SQLITE_NAME,
    MetadataCollection,
    find_collection_id,
    open_read_only,
    read_collection_metadata,
    read_passage_metadata,
)
from index_record import ROOT_LOGICAL_PATH, is_under
from user_config import (
    CortexConfigError,
    CortexUserConfig,
    load_user_config,
    local_data_home,
    user_config_path,
)

DOCTOR_SCHEMA_VERSION = 1
DOCTOR_STATUSES = ("OK", "WARN", "FAIL", "SKIP", "UNKNOWN", "INFO")
DEFAULT_HANDSHAKE_TIMEOUT_SECONDS = 20.0
# The directory-layout executable starts in one to three seconds; the handshake
# then loads the server modules, which keeps a normal warm-up near five seconds.
TYPICAL_HANDSHAKE_WARMUP_SECONDS = 5.0
DEFAULT_ERROR_LINE_LIMIT = 10
DEFAULT_ERROR_MAX_AGE_DAYS = 7
MAX_ERROR_LINE_CHARS = 500
ERROR_LINE_TRUNCATION_MARKER = "...[truncated]"
MINIMUM_PYTHON_VERSION = (3, 11)
SECTION_ROOTS_CHECK_ID = "config.section_roots"
SECTION_FOLDER_CHECK_ID = "kb.section"
CONFLUENCE_TOKEN_CHECK_ID = "confluence.token"
UNREADABLE_CHECK_ID = "index.unreadable"
_CLIENT_ENTRY_MISSING = "Cortex MCP entry is missing"
_CLAUDE_ENTRY_MISSING = "User-scope Cortex entry is missing or unreadable"
_CLAUDE_PROBE_COMMAND = "claude mcp get cortex"
# The status notices that each get a check of their own.
_STATUS_NOTICE_CHECKS = frozenset(
    {
        "private_config_copy",
        "environment_override",
        "confluence_settings_unreadable",
        "confluence_pages_unreadable",
    }
)
# The client probes and the MCP handshake, which run concurrently.
_SUBPROCESS_PROBE_WORKERS = 2
# Sort groups for log files, oldest content first.
_LOG_ORDER_OTHER = 0
_LOG_ORDER_NUMBERED = 1
_LOG_ORDER_LIVE = 2
_FINGERPRINT_KEYS = ("embedding_model", "fastembed_version", "pooling")


@dataclass(frozen=True)
class DiagnosticCheck:
    """One stable, copy-friendly diagnostic result."""

    id: str
    status: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class RuntimeContracts:
    """Index contracts needed by the read-only SQLite inspector."""

    collection_name: str
    fingerprint: Mapping[str, str]
    lexical_contract_version: str = LEXICAL_INDEX_CONTRACT_VERSION


PackageFinder = Callable[[str], object | None]
Which = Callable[[str], str | None]
Runner = Callable[..., subprocess.CompletedProcess[str]]
HandshakeProbe = Callable[[str, Path, Mapping[str, str], float], DiagnosticCheck]
ContractsProvider = Callable[[], RuntimeContracts]
LockProbe = Callable[[Path], tuple[str, int | None, str | None]]
RerankerProbe = Callable[[], DiagnosticCheck]
DaemonStatusProbe = Callable[[Mapping[str, str]], "DaemonStatusReport"]


@dataclass
class DoctorContext:
    """Injectable environment for deterministic, side-effect-free tests."""

    script_dir: Path
    config_path: Path
    environ: Mapping[str, str]
    home: Path
    python_exe: str
    python_version: tuple[int, int, int]
    package_finder: PackageFinder = importlib.util.find_spec
    which: Which = shutil.which
    runner: Runner = run_bounded
    handshake_probe: HandshakeProbe | None = None
    contracts_provider: ContractsProvider | None = None
    lock_probe: LockProbe | None = None
    reranker_probe: RerankerProbe | None = None
    daemon_status_probe: DaemonStatusProbe | None = None
    handshake_timeout_seconds: float = DEFAULT_HANDSHAKE_TIMEOUT_SECONDS
    error_line_limit: int = DEFAULT_ERROR_LINE_LIMIT
    error_max_age_days: int = DEFAULT_ERROR_MAX_AGE_DAYS
    now: Callable[[], datetime] = lambda: datetime.now(UTC)


def default_context(
    *,
    script_dir: Path | None = None,
    config_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    python_exe: str | None = None,
) -> DoctorContext:
    """Build the real local context without creating any paths."""
    values = dict(os.environ if environ is None else environ)
    root = Path(__file__).parent.resolve() if script_dir is None else Path(script_dir)
    from setup_config import configured_home_value

    configured_home = configured_home_value(values)
    user_home = Path(configured_home) if configured_home else Path.home()
    if home is not None:
        user_home = Path(home)
    return DoctorContext(
        script_dir=root,
        config_path=user_config_path(values) if config_path is None else Path(config_path),
        environ=values,
        home=user_home,
        python_exe=python_exe or sys.executable,
        python_version=(sys.version_info.major, sys.version_info.minor, sys.version_info.micro),
        reranker_probe=_default_reranker_probe,
    )


def _default_contracts() -> RuntimeContracts:
    from embedding_fingerprint import current_embedding_fingerprint

    return RuntimeContracts(
        collection_name=COLLECTION_NAME,
        fingerprint=current_embedding_fingerprint(),
        lexical_contract_version=LEXICAL_INDEX_CONTRACT_VERSION,
    )


def _check(
    check_id: str,
    status: str,
    message: str,
    **details: Any,
) -> DiagnosticCheck:
    if status not in DOCTOR_STATUSES:
        raise ValueError(f"Unsupported doctor status: {status}")
    return DiagnosticCheck(check_id, status, message, details)


def _default_reranker_probe() -> DiagnosticCheck:
    """Probe only an already cached reranker without network or filesystem writes."""
    from offline_models import activate_if_embedded

    model_runtime = activate_if_embedded()

    from fastembed.rerank.cross_encoder import TextCrossEncoder

    from config import RERANKER_MODEL, SEARCH_RERANK_CANDIDATES

    cache_root = model_runtime.cache_dir
    model_cache = cache_root / f"models--{RERANKER_MODEL.replace('/', '--')}"
    if not model_cache.is_dir():
        return _check(
            "reranker.runtime",
            "WARN",
            "Configured reranker is not present in the fastembed cache",
            model=RERANKER_MODEL,
            cache_path=str(model_cache),
            cached=False,
            read_only=True,
        )
    model: Any = None
    try:
        model = TextCrossEncoder(
            RERANKER_MODEL,
            cache_dir=str(cache_root),
            threads=None,
            cuda=False,
            local_files_only=True,
        )
        started = time.perf_counter()
        scores = list(
            model.rerank(
                "cortex doctor reranker probe",
                ["cortex diagnostic document"] * SEARCH_RERANK_CANDIDATES,
                batch_size=SEARCH_RERANK_CANDIDATES,
            )
        )
        latency_ms = (time.perf_counter() - started) * 1000
        if len(scores) != SEARCH_RERANK_CANDIDATES:
            raise ValueError(
                f"reranker returned {len(scores)} scores for "
                f"{SEARCH_RERANK_CANDIDATES} documents"
            )
    except Exception as exc:  # noqa: BLE001 -- diagnostic must remain honest and total.
        return _check(
            "reranker.runtime",
            "UNKNOWN",
            f"Cached reranker could not be probed read-only: {exc}",
            model=RERANKER_MODEL,
            cache_path=str(model_cache),
            cached=True,
            read_only=True,
        )
    finally:
        del model
        gc.collect()
    within_budget = latency_ms <= 250.0
    return _check(
        "reranker.runtime",
        "OK" if within_budget else "WARN",
        "Cached reranker loaded and completed a read-only batch probe",
        model=RERANKER_MODEL,
        cache_path=str(model_cache),
        cached=True,
        candidate_count=SEARCH_RERANK_CANDIDATES,
        latency_ms=round(latency_ms, 3),
        budget_ms=250.0,
        within_budget=within_budget,
        read_only=True,
    )


def _reranker_check(context: DoctorContext) -> DiagnosticCheck:
    if context.reranker_probe is None:
        return _check(
            "reranker.runtime",
            "UNKNOWN",
            "Reranker health was not probed in this diagnostic context",
            read_only=True,
        )
    try:
        return context.reranker_probe()
    except Exception as exc:  # noqa: BLE001 -- external probe must not crash doctor.
        return _check(
            "reranker.runtime",
            "UNKNOWN",
            f"Reranker health is not inspectable: {exc}",
            read_only=True,
        )


def _system_checks(context: DoctorContext) -> list[DiagnosticCheck]:
    version = context.python_version
    supported = version >= MINIMUM_PYTHON_VERSION
    minimum_label = ".".join(map(str, MINIMUM_PYTHON_VERSION))
    checks = [
        _check(
            "python.version",
            "OK" if supported else "FAIL",
            f"Python {'.'.join(map(str, version))}"
            + (" is supported" if supported else f" is too old; require >= {minimum_label}"),
            executable=context.python_exe,
            version=list(version),
            minimum=list(MINIMUM_PYTHON_VERSION),
        )
    ]
    for package in REQUIRED_PACKAGES:
        import_name = package.split("[")[0]
        try:
            available = context.package_finder(import_name) is not None
        except (ImportError, AttributeError, ValueError) as exc:
            checks.append(
                _check(
                    f"package.{import_name}",
                    "FAIL",
                    f"Could not inspect package {package}: {exc}",
                    package=package,
                )
            )
            continue
        checks.append(
            _check(
                f"package.{import_name}",
                "OK" if available else "FAIL",
                f"Package {package} is importable"
                if available
                else f"Package {package} is not importable",
                package=package,
            )
        )
    checks.append(_network_tls_proxy_check(context))
    return checks


def _env_ignore_case(environ: Mapping[str, str], target: str) -> str | None:
    if target in environ:
        return environ[target]
    folded = target.upper()
    for key, value in environ.items():
        if key.upper() == folded:
            return value
    return None


def _redact_proxy_url(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        return ""
    has_scheme = "://" in cleaned
    parsed = urlsplit(cleaned if has_scheme else f"http://{cleaned}")
    netloc = parsed.netloc
    if "@" in netloc:
        _userinfo, hostport = netloc.rsplit("@", 1)
        netloc = f"[REDACTED]@{hostport}"
    path = parsed.path or ""
    if has_scheme:
        return f"{parsed.scheme}://{netloc}{path}"
    return f"{netloc}{path}"


def _network_tls_proxy_check(context: DoctorContext) -> DiagnosticCheck:
    try:
        truststore_available = context.package_finder("truststore") is not None
    except (ImportError, AttributeError, ValueError):
        truststore_available = False
    truststore_injected = ssl.SSLContext.__module__.startswith("truststore")

    proxies: dict[str, str] = {}
    for var_name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        raw = _env_ignore_case(context.environ, var_name)
        if raw is not None and raw.strip():
            proxies[var_name] = _redact_proxy_url(raw)
    no_proxy = _env_ignore_case(context.environ, "NO_PROXY")

    ca_bundles: dict[str, dict[str, Any]] = {}
    invalid_ca_vars: list[str] = []
    for var_name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        raw = _env_ignore_case(context.environ, var_name)
        if raw is None:
            continue
        trimmed = raw.strip()
        is_valid_file = bool(trimmed) and Path(trimmed).is_file()
        ca_bundles[var_name] = {"path": trimmed, "valid_file": is_valid_file}
        if not is_valid_file:
            invalid_ca_vars.append(var_name)

    details: dict[str, Any] = {
        "truststore_available": truststore_available,
        "truststore_injected": truststore_injected,
        "proxies": proxies,
        "no_proxy": no_proxy.strip() if no_proxy is not None and no_proxy.strip() else None,
        "ca_bundles": ca_bundles,
    }
    if invalid_ca_vars:
        return _check(
            "network.tls_proxy",
            "WARN",
            "CA bundle variable(s) do not point to an existing file: "
            + ", ".join(invalid_ca_vars),
            **details,
        )
    proxy_summary = (
        f"{len(proxies)} proxy env var(s) configured"
        if proxies
        else "no proxy env vars configured"
    )
    truststore_label = "truststore injected" if truststore_injected else (
        "truststore available" if truststore_available else "truststore unavailable"
    )
    return _check(
        "network.tls_proxy",
        "OK",
        f"TLS/proxy environment inspected ({truststore_label}, {proxy_summary})",
        **details,
    )


def _default_daemon_status_probe(environ: Mapping[str, str]) -> DaemonStatusReport:
    from daemon_command import status_report

    return status_report(environ)


def _daemon_check(context: DoctorContext) -> DiagnosticCheck:
    probe = context.daemon_status_probe or _default_daemon_status_probe
    try:
        report = probe(context.environ)
    except Exception as exc:  # noqa: BLE001 -- diagnostics must report errors without crashing.
        return _check(
            "server.daemon",
            "WARN",
            f"Could not inspect shared daemon state: {exc}",
        )
    details: dict[str, Any] = {
        "state": report.state,
        "endpoint": report.endpoint,
    }
    if report.state == "running":
        details.update(
            {
                "pid": report.pid,
                "product_version": report.product_version,
                "sessions": report.sessions,
                "in_flight": report.in_flight,
                "draining": report.draining,
            }
        )
        if report.product_version == __version__:
            return _check(
                "server.daemon",
                "OK",
                f"Shared daemon is running (pid {report.pid}, {report.sessions} session(s))",
                **details,
            )
        return _check(
            "server.daemon",
            "WARN",
            f"Shared daemon runs version {report.product_version} (CLI is {__version__}); "
            "it drains when the next client connects",
            **details,
        )
    if report.state == "stopped":
        return _check(
            "server.daemon",
            "INFO",
            "Shared daemon is stopped; it starts on demand when an MCP client connects",
            **details,
        )
    details["reason"] = report.reason
    if report.reason == "endpoint_foreign":
        return _check(
            "server.daemon",
            "FAIL",
            "Shared daemon endpoint is held by another process",
            **details,
        )
    return _check(
        "server.daemon",
        "WARN",
        f"Shared daemon is unavailable ({report.reason})",
        **details,
    )


def _configuration_checks(
    context: DoctorContext,
) -> tuple[list[DiagnosticCheck], CortexUserConfig | None, bool]:
    checks: list[DiagnosticCheck] = []
    try:
        config = load_user_config(
            path=context.config_path,
            environ=context.environ,
            script_dir=context.script_dir,
        )
    except CortexConfigError as exc:
        checks.append(
            _check(
                "config.valid",
                "FAIL",
                str(exc),
                path=str(context.config_path),
            )
        )
        checks.extend(
            [
                _check("kb.configured", "SKIP", "Skipped because config is invalid"),
                _check("kb.accessible", "SKIP", "Skipped because config is invalid"),
            ]
        )
        return checks, None, False

    checks.append(
        _check(
            "config.valid",
            "OK",
            "User configuration is valid",
            path=str(context.config_path),
            schema_version=config.schema_version,
        )
    )
    checks.append(
        _check(
            "server.mode",
            "INFO",
            f"cortex serve runs in {config.server_mode} mode",
            mode=config.server_mode,
            idle_timeout_seconds=config.server_idle_timeout_seconds,
        )
    )
    if config.server_mode == SERVER_MODE_SHARED:
        checks.append(_daemon_check(context))
    if not config.kb_path:
        checks.extend(
            [
                _check(
                    "kb.configured",
                    "FAIL",
                    "kb_path is not configured; run `cortex setup`",
                ),
                _check("kb.accessible", "SKIP", "Skipped because kb_path is missing"),
            ]
        )
        checks.extend(_section_root_checks(config))
        return checks, config, False

    kb_path = Path(config.kb_path)
    if not kb_path.is_absolute():
        checks.extend(_relative_folder_checks(context, config.kb_path))
        checks.extend(_section_root_checks(config))
        return checks, config, False
    checks.append(
        _check(
            "kb.configured",
            "OK",
            "kb_path is configured",
            path=str(kb_path),
        )
    )
    accessible = os.path.isdir(kb_path)
    checks.append(
        _check(
            "kb.accessible",
            "OK" if accessible else "FAIL",
            "Knowledge base directory is accessible"
            if accessible
            else "Configured kb_path is not an accessible directory",
            path=str(kb_path),
        )
    )
    checks.extend(_section_root_checks(config))
    if accessible:
        checks.extend(_section_folder_checks(config))
    return checks, config, accessible


def _relative_folder_checks(
    context: DoctorContext, folder: str
) -> list[DiagnosticCheck]:
    """Report a folder that each program would look for in another place."""
    variable = context.environ.get("CORTEX_KB_PATH", "").strip().strip('"')
    return [
        _check(
            "kb.configured",
            "FAIL",
            f"The knowledge base folder is not a full path ({folder}): each program "
            "looks for it in another place",
            path=folder,
            relative=True,
            from_environment=bool(variable),
        ),
        _check("kb.accessible", "SKIP", "Skipped because kb_path is not a full path"),
    ]


def _section_folder_checks(config: CortexUserConfig) -> list[DiagnosticCheck]:
    """One failure per configured section, without a mount, whose folder is gone."""
    if config.index_whole_folder:
        return []
    from section_roots import locate_section

    checks = []
    for section in sorted(set(config.included_sections) - set(config.section_roots)):
        folder = locate_section(
            Path(str(config.kb_path)), section, config.section_roots
        ).directory
        if not os.path.isdir(folder):
            checks.append(
                _check(
                    f"{SECTION_FOLDER_CHECK_ID}.{section}",
                    "FAIL",
                    f"Section '{section}' has no folder at {folder}",
                    section=section,
                    path=str(folder),
                )
            )
    return checks


def _confluence_token_checks(context: DoctorContext) -> list[DiagnosticCheck]:
    """Say when the declared Confluence token expires; the token is never read."""
    path: Path | None = None
    try:
        from confluence_writer.config import (
            confluence_config_path,
            load_confluence_settings,
            publishes_no_source,
        )

        path = confluence_config_path(context.environ)
        if not path.is_file():
            return []
        settings = load_confluence_settings(path=path, environ=context.environ)
        expires_at = settings.auth_expires_at
        # Without any source, nothing uses the token.
        if expires_at is None or publishes_no_source(settings):
            return []
        warning_days = _expiry_warning_days(context.environ)
    except Exception as exc:  # noqa: BLE001 -- report a failed diagnostic, never crash.
        return [
            _check(
                CONFLUENCE_TOKEN_CHECK_ID,
                "WARN",
                f"The Confluence token date could not be read: {exc}",
                unreadable=True,
                path=str(path),
            )
        ]
    now = context.now()
    day = expires_at.date().isoformat()
    if expires_at <= now:
        status, message = "FAIL", f"The Confluence access token expired on {day}"
    elif expires_at - now <= timedelta(days=warning_days):
        status, message = "WARN", f"The Confluence access token expires on {day}"
    else:
        status, message = "OK", f"The Confluence access token is valid until {day}"
    return [
        _check(
            CONFLUENCE_TOKEN_CHECK_ID,
            status,
            message,
            expires_at=expires_at.isoformat(),
            warning_days=warning_days,
        )
    ]


def _expiry_warning_days(environ: Mapping[str, str]) -> int:
    """Return the warning delay of the ingestion settings, or its default."""
    from ingestion.config import IngestionConfigError, load_ingestion_settings
    from ingestion.constants import DEFAULT_AUTH_EXPIRY_WARNING_DAYS

    try:
        return int(load_ingestion_settings(environ=environ).auth_expiry_warning_days)
    except IngestionConfigError:
        return DEFAULT_AUTH_EXPIRY_WARNING_DAYS


def _section_root_checks(config: CortexUserConfig) -> list[DiagnosticCheck]:
    """One check per mounted section: its folder must exist.

    A section that moved used to be skipped by every sync with only a log line,
    while its stale chunks stayed searchable; a missing mount is a failure.
    """
    checks = []
    for section, root in sorted(config.section_roots.items()):
        present = os.path.isdir(root)
        checks.append(
            _check(
                f"{SECTION_ROOTS_CHECK_ID}.{section}",
                "OK" if present else "FAIL",
                f"Section '{section}' is mounted on {root}"
                if present
                else f"Section '{section}' is mounted on {root}, which is not a directory",
                section=section,
                path=root,
            )
        )
    return checks


def _data_home_check(context: DoctorContext, config: CortexUserConfig) -> DiagnosticCheck:
    legacy = context.script_dir / "chroma_db"
    target = Path(config.chroma_path)
    state = migration_state(legacy, target)
    if state == "empty":
        refuse_absent_root(target)
    statuses = {
        "ready": "OK",
        "configured_legacy": "OK",
        "empty": "WARN",
        "required": "FAIL",
        "conflict": "FAIL",
    }
    messages = {
        "ready": "Configured data-home index is ready",
        "configured_legacy": "Legacy index path is an explicit configured override",
        "empty": "No Cortex index exists yet; run a sync when ready",
        "required": "Legacy index migration is required before search or sync",
        "conflict": "Legacy and configured indexes both exist; refusing ambiguity",
    }
    return _check(
        "data_home.migration",
        statuses[state],
        messages[state],
        state=state,
        legacy_path=str(legacy),
        target_path=str(target),
    )


def _guarded_data_home_check(
    context: DoctorContext, config: CortexUserConfig
) -> DiagnosticCheck:
    """Report an index location that refuses: it is not taken for an absent index."""
    try:
        return _data_home_check(context, config)
    except OSError as exc:
        return _check(
            "data_home.migration",
            "FAIL",
            f"The index folder cannot be checked: {exc}",
            state="unreachable",
            target_path=str(config.chroma_path),
        )


def _inspect_index(
    index_path: Path,
    contracts: RuntimeContracts,
) -> tuple[list[DiagnosticCheck], list[dict[str, Any]] | None]:
    checks: list[DiagnosticCheck] = []
    if not index_path.is_dir():
        return [
            _check(
                "index.present",
                "WARN",
                "Index directory is absent",
                path=str(index_path),
            ),
            _check("index.chunks", "SKIP", "Skipped because index is absent"),
            _check("index.fingerprint", "SKIP", "Skipped because index is absent"),
        ], None
    sqlite_path = index_path / CHROMA_SQLITE_NAME
    if not sqlite_path.is_file():
        return [
            _check(
                "index.present",
                "FAIL",
                "Index directory exists but chroma.sqlite3 is missing",
                path=str(index_path),
            ),
            _check("index.chunks", "SKIP", "Skipped because SQLite is missing"),
            _check("index.fingerprint", "SKIP", "Skipped because SQLite is missing"),
        ], None

    checks.append(
        _check(
            "index.present",
            "OK",
            "Chroma SQLite index is present",
            path=str(sqlite_path),
        )
    )
    try:
        # Immutable: a running update must not turn this check into a failure.
        with closing(open_read_only(sqlite_path, immutable=True)) as connection:
            collection_id = find_collection_id(connection, contracts.collection_name)
            if collection_id is None:
                checks.extend(
                    [
                        _check(
                            "index.chunks",
                            "FAIL",
                            f"Collection {contracts.collection_name!r} is missing",
                        ),
                        _check(
                            "index.fingerprint",
                            "SKIP",
                            "Skipped because collection is missing",
                        ),
                    ]
                )
                return checks, None
            count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM embeddings e "
                    "JOIN segments s ON s.id = e.segment_id "
                    "WHERE s.collection = ? AND s.scope = 'METADATA'",
                    (collection_id,),
                ).fetchone()[0]
            )
            checks.append(
                _check(
                    "index.chunks",
                    "OK" if count > 0 else "WARN",
                    f"Index contains {count} chunks",
                    count=count,
                )
            )
            stored = {
                key: value
                for key, value in read_collection_metadata(connection, collection_id).items()
                if key in _FINGERPRINT_KEYS
            }
            differences = {
                key: {
                    "stored": stored.get(key, "<missing>"),
                    "runtime": runtime,
                }
                for key, runtime in contracts.fingerprint.items()
                if stored.get(key) != runtime
            }
            attested_upgrade = (
                bool(differences)
                and stored.get("embedding_model") == contracts.fingerprint.get("embedding_model")
                and stored.get("pooling") == contracts.fingerprint.get("pooling")
                and is_attested_fastembed_migration(
                    stored.get("fastembed_version"),
                    str(contracts.fingerprint.get("fastembed_version", "")),
                )
            )
            fingerprint_status = "OK" if (not differences or attested_upgrade) else "FAIL"
            fingerprint_message = (
                "Embedding fingerprint matches an attested equivalent runtime "
                "(auto-updates on next open)"
                if attested_upgrade
                else (
                    "Embedding fingerprint mismatch"
                    if differences
                    else "Embedding fingerprint matches the runtime"
                )
            )
            checks.append(
                _check(
                    "index.fingerprint",
                    fingerprint_status,
                    fingerprint_message,
                    stored=stored,
                    runtime=dict(contracts.fingerprint),
                    differences=differences,
                    attested_upgrade=attested_upgrade,
                )
            )

            metadatas = read_passage_metadata(connection, collection_id)
    except (OSError, sqlite3.Error) as exc:
        checks.append(
            _check(
                "index.read",
                "FAIL",
                f"Could not inspect Chroma SQLite read-only: {exc}",
                path=str(sqlite_path),
            )
        )
        return checks, None

    return checks, metadatas


# The freshness statuses of a document that the index no longer matches.
_DIFFERING_STATUSES = frozenset({"stale", "missing", "error"})
# What each freshness status means, in the order they are reported.
_FRESHNESS_WORDS = {
    "fresh": "up to date",
    "stale": "changed since the last update",
    "missing": "no longer on disk",
    "unindexed": "not indexed",
    "unknown": "that cannot be verified",
    "error": "that cannot be read",
}


def _freshness_words(summary: Mapping[str, Any]) -> str:
    counts = [
        (int(summary.get(status, 0)), words) for status, words in _FRESHNESS_WORDS.items()
    ]
    parts = [(number, words) for number, words in counts if number]
    if not parts:
        return "No documents to compare"
    first, words = parts[0]
    noun = "document" if first == 1 else "documents"
    return ", ".join(
        [f"{first} {noun} {words}", *(f"{number} {rest}" for number, rest in parts[1:])]
    )


def _freshness_check(
    config: CortexUserConfig,
    metadatas: Sequence[dict[str, Any]],
    unreachable: Sequence[str] = (),
) -> DiagnosticCheck:
    """Compare the sources with the index.

    ``unreachable`` holds what the status says cannot be read or is missing, or
    the whole folder when it was emptied: when every difference lies there, an
    update clears none of them.
    """
    import freshness

    report = freshness.cortex_freshness_report(
        MetadataCollection(metadatas),
        include_entries=True,
        emit_log=False,
        scope=freshness.FreshnessScope(
            kb_path=config.kb_path,
            included_sections=config.included_sections,
            excluded_dirs=config.excluded_dirs,
            exclude_files=config.exclude_files,
            index_whole_folder=config.index_whole_folder,
            section_roots=config.section_roots,
        ),
    )
    summary = report.get("summary", {})
    differing = [
        entry["path"]
        for entry in report.get("entries", [])
        if entry["status"] in _DIFFERING_STATUSES
    ]
    explained = bool(differing) and all(is_under(path, unreachable) for path in differing)
    return _check(
        "freshness.summary",
        "WARN" if differing else "OK",
        _freshness_words(summary),
        summary=summary,
        entries_included=False,
        read_only=True,
        **({"explained": True} if explained else {}),
    )


def _inspect_lexical_index(
    path: Path,
    *,
    expected_contract_version: str,
    chroma_count: int | None,
) -> list[DiagnosticCheck]:
    """Inspect the derived FTS5 index without creating or repairing it."""
    if not path.is_file():
        return [
            _check(
                "lexical.index",
                "WARN",
                "Lexical index is absent; next sync will rebuild it",
                path=str(path),
                purge_scope=True,
            )
        ]
    try:
        with closing(open_read_only(path)) as connection:
            metadata = dict(connection.execute("SELECT key, value FROM meta"))
            count = int(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
    except (OSError, sqlite3.Error) as exc:
        return [
            _check(
                "lexical.index",
                "FAIL",
                f"Could not inspect lexical index read-only: {exc}",
                path=str(path),
            )
        ]
    compatible = metadata.get("contract_version") == expected_contract_version
    synchronized = chroma_count is not None and count == chroma_count
    status = "OK" if compatible and synchronized else "WARN"
    return [
        _check(
            "lexical.index",
            status,
            "Lexical index matches Chroma"
            if status == "OK"
            else "Lexical index requires a sync rebuild",
            path=str(path),
            count=count,
            chroma_count=chroma_count,
            contract_version=metadata.get("contract_version", "<missing>"),
            expected_contract_version=expected_contract_version,
            compatible=compatible,
            synchronized=synchronized,
            read_only=True,
            purge_scope=True,
        )
    ]


def _default_lock_probe(path: Path) -> tuple[str, int | None, str | None]:
    try:
        if not path.exists():
            return "free", None, None
    except OSError as exc:
        return "unknown", None, str(exc)
    pid: int | None = None
    try:
        text = path.read_text(encoding="ascii", errors="ignore").strip()
        if text.isdigit():
            pid = int(text)
    except OSError:
        pass
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError as exc:
        return "unknown", pid, str(exc)
    try:
        if sys.platform == "win32":
            import msvcrt

            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                return "held", pid, None
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:  # pragma: no cover - Windows is the supported deployment target
            import fcntl

            try:
                flock = getattr(fcntl, "flock")
                flock(fd, getattr(fcntl, "LOCK_EX") | getattr(fcntl, "LOCK_NB"))
            except BlockingIOError:
                return "held", pid, None
            flock(fd, getattr(fcntl, "LOCK_UN"))
    finally:
        os.close(fd)
    return "stale", pid, None


def _write_lock_check(context: DoctorContext, path: Path) -> DiagnosticCheck:
    probe = context.lock_probe or _default_lock_probe
    state, pid, error = probe(path)
    statuses = {"free": "OK", "held": "WARN", "stale": "WARN", "unknown": "UNKNOWN"}
    messages = {
        "free": "Write lock is free; no lock file exists",
        "held": f"Write lock is currently held by PID {pid}"
        if pid is not None
        else "Write lock is currently held (PID unavailable)",
        "stale": "Lock file exists but is not held (stale marker)",
        "unknown": "Write lock state could not be determined",
    }
    return _check(
        "write_lock.state",
        statuses.get(state, "UNKNOWN"),
        messages.get(state, f"Unknown lock state: {state}"),
        state=state,
        path=str(path),
        pid=pid,
        error=error,
    )


def _log_line_timestamp(line: str) -> datetime | None:
    """Return the timestamp a log line starts with, or None when it carries none."""
    token, _, _ = line.partition(" ")
    try:
        return datetime.strptime(token, LOG_TIMESTAMP_FORMAT)
    except ValueError:
        return None


def _clip_log_line(line: str) -> str:
    """Cut a log line to MAX_ERROR_LINE_CHARS characters, marker included."""
    if len(line) <= MAX_ERROR_LINE_CHARS:
        return line
    keep = MAX_ERROR_LINE_CHARS - len(ERROR_LINE_TRUNCATION_MARKER)
    return line[:keep] + ERROR_LINE_TRUNCATION_MARKER


def _log_error_check(
    log_dir: Path, limit: int, now: datetime, max_age_days: int
) -> DiagnosticCheck:
    """Report the sync ERROR lines logged inside the age window, newest last.

    "Recent" is bounded by age, not only by count: a rotated log keeps months of
    lines, and a WARN raised by stale noise would otherwise survive until rotation.
    A line whose timestamp cannot be read keeps its place, because the check must
    never hide an error it cannot date. Older lines are counted so the message says
    what was left out.
    """
    window = f"in the last {max_age_days} day(s)"
    if not os.path.isdir(log_dir):
        return _check(
            "logs.recent_errors",
            "INFO",
            "Log directory does not exist",
            path=str(log_dir),
            lines=[],
        )
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    cutoff = now - timedelta(days=max_age_days)

    live_name = "cortex.log"
    rotating_name = live_name + LOG_ROTATION_TEMP_SUFFIX

    def rotation_order(path: Path) -> tuple[int, int, float]:
        mtime = path.stat().st_mtime
        if path.name == live_name:
            return (_LOG_ORDER_LIVE, 0, mtime)
        if path.name == rotating_name:
            # Holds the most recent rotated content: after every numbered backup.
            return (_LOG_ORDER_NUMBERED, 0, mtime)
        suffix = path.name.removeprefix(live_name + ".")
        if suffix.isdigit():
            return (_LOG_ORDER_NUMBERED, -int(suffix), mtime)
        return (_LOG_ORDER_OTHER, 0, mtime)

    keyed: list[tuple[tuple[int, int, float], Path]] = []
    for candidate in log_dir.glob(live_name + "*"):
        try:
            keyed.append((rotation_order(candidate), candidate))
        except OSError:
            continue  # renamed or removed by a concurrent rotation between glob and stat
    files = [path for _key, path in sorted(keyed, key=lambda item: item[0])]
    errors: list[str] = []
    older = 0
    try:
        for path in files:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if " ERROR " not in line or "cortex.sync" not in line:
                    continue
                stamp = _log_line_timestamp(line)
                if stamp is not None and stamp < cutoff:
                    older += 1
                else:
                    errors.append(line)
    except OSError as exc:
        return _check(
            "logs.recent_errors",
            "UNKNOWN",
            f"Could not read rotated logs: {exc}",
            path=str(log_dir),
            lines=[],
        )
    recent = [_clip_log_line(line) for line in errors[-limit:]]
    message = (
        f"Found {len(recent)} sync ERROR line(s) {window}"
        if recent
        else f"No sync ERROR lines {window}"
    )
    if older:
        message += f"; {older} older line(s) ignored"
    return _check(
        "logs.recent_errors",
        "WARN" if recent else "OK",
        message,
        path=str(log_dir),
        limit=limit,
        max_age_days=max_age_days,
        older_lines=older,
        lines=recent,
    )


def _claude_desktop_binary(context: DoctorContext) -> Path | None:
    local = context.environ.get("LOCALAPPDATA")
    if not local:
        return None
    candidates = [
        Path(local) / "AnthropicClaude" / "claude.exe",
        Path(local) / "Programs" / "Claude" / "Claude.exe",
    ]
    return next((path for path in candidates if path.is_file()), None)


def _claude_no_answer_message(timeout: float) -> str:
    return f"No answer within {timeout:g} seconds; this computer may be busy"


def _claude_code_checks(context: DoctorContext, target: ClientTarget) -> list[DiagnosticCheck]:
    """Ask Claude Code itself for its entry, which also starts the Cortex server."""
    if not target.executable:
        return [
            _check("client.claude-code.entry", "FAIL", "Claude CLI is missing"),
            _check("client.claude-code.paths", "SKIP", "Entry probe failed"),
            _check(
                "client.claude-code.auth",
                "UNKNOWN",
                "Run Claude Code and verify sign-in manually",
            ),
        ]
    limit = context.handshake_timeout_seconds
    entry: DiagnosticCheck | None = None
    paths: DiagnosticCheck | None = None
    try:
        probe_env = dict(context.environ)
        probe_env["CORTEX_DOCTOR_READ_ONLY"] = "1"
        probe_env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = context.runner(
            [target.executable, "mcp", "get", "cortex"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=limit,
            env=probe_env,
        )
    except subprocess.TimeoutExpired as exc:
        # No answer says nothing about the entry: neither missing nor stale.
        result = subprocess.CompletedProcess([], 1, "", str(exc))
        entry = _check(
            "client.claude-code.entry",
            "WARN",
            _claude_no_answer_message(limit),
            timeout_seconds=limit,
        )
        paths = _check("client.claude-code.paths", "SKIP", "Entry probe failed")
    except (OSError, subprocess.SubprocessError) as exc:
        result = subprocess.CompletedProcess([], 1, "", str(exc))
    combined = (result.stdout or "") + (result.stderr or "")
    entry_ok = result.returncode == 0
    expected = [str(target.entry["command"]), *map(str, target.entry["args"])]
    paths_ok = entry_ok and all(value in combined for value in expected)
    return [
        entry
        or _check(
            "client.claude-code.entry",
            "OK" if entry_ok else "FAIL",
            "User-scope Cortex entry is present" if entry_ok else _CLAUDE_ENTRY_MISSING,
        ),
        paths
        or _check(
            "client.claude-code.paths",
            "OK" if paths_ok else "FAIL",
            "Stored command and server paths are valid"
            if paths_ok
            else "Stored command or server path is stale",
        ),
        _check(
            "client.claude-code.auth",
            "OK" if entry_ok else "UNKNOWN",
            f"Claude CLI responded to `{_CLAUDE_PROBE_COMMAND}`"
            if entry_ok
            else "Authentication could not be inferred; run Claude Code manually",
            probe=_CLAUDE_PROBE_COMMAND,
        ),
    ]


def _client_checks(context: DoctorContext) -> list[DiagnosticCheck]:
    import setup_config

    registry = setup_config.client_registry(
        context.python_exe,
        environ=context.environ,
        home=context.home,
        which=context.which,
    )
    checks: list[DiagnosticCheck] = []
    for name, target in registry.items():
        detected = setup_config._client_is_detected(target)
        binary = target.executable
        if name == "claude-desktop":
            desktop_binary = _claude_desktop_binary(context)
            binary = str(desktop_binary) if desktop_binary else None
        if binary:
            checks.append(
                _check(
                    f"client.{name}.binary",
                    "OK",
                    "Client binary is present",
                    executable=str(binary),
                )
            )
        elif detected:
            checks.append(
                _check(
                    f"client.{name}.binary",
                    "INFO",
                    "No reliable binary probe succeeded; client configuration footprint exists",
                )
            )
        else:
            checks.append(
                _check(f"client.{name}.binary", "SKIP", "Client is not installed")
            )

        if name == "gemini":
            extension_roots = [
                context.home / ".vscode" / "extensions",
                context.home / ".vscode-insiders" / "extensions",
            ]
            matches = [
                path
                for root in extension_roots
                if root.is_dir()
                for path in root.glob("google.geminicodeassist*")
                if path.is_dir()
            ]
            checks.append(
                _check(
                    "client.gemini.vscode_extension",
                    "INFO",
                    "Gemini Code Assist extension is installed"
                    if matches
                    else "Gemini Code Assist extension is absent (optional)",
                    installed=bool(matches),
                    matches=[str(path) for path in matches],
                )
            )

        if not detected:
            checks.extend(
                [
                    _check(f"client.{name}.entry", "SKIP", "Client is not installed"),
                    _check(f"client.{name}.paths", "SKIP", "Client is not installed"),
                    _check(f"client.{name}.auth", "SKIP", "Client is not installed"),
                ]
            )
            continue

        if name == "claude-code":
            checks.extend(_claude_code_checks(context, target))
            continue

        try:
            entry = setup_config._entry_from_file(target)
            entry_error = None
        except setup_config.ClientConfigError as exc:
            entry = None
            entry_error = str(exc)
        if entry is None:
            checks.extend(
                [
                    _check(
                        f"client.{name}.entry",
                        "FAIL",
                        entry_error or _CLIENT_ENTRY_MISSING,
                    ),
                    _check(f"client.{name}.paths", "SKIP", "Entry is missing"),
                ]
            )
        else:
            path_error = setup_config._validate_entry_paths(entry)
            checks.extend(
                [
                    _check(f"client.{name}.entry", "OK", "Cortex MCP entry is present"),
                    _check(
                        f"client.{name}.paths",
                        "FAIL" if path_error else "OK",
                        path_error or "Stored server command and arguments are valid",
                    ),
                ]
            )
        actions = {
            "claude-desktop": "Open Claude Desktop and confirm the signed-in profile manually",
            "codex": "Run Codex and confirm authentication manually",
            "gemini": "Run Gemini or Gemini Code Assist and complete the browser sign-in manually",
            "antigravity": "Open Antigravity and confirm the signed-in account manually",
            "lmstudio": "Open LM Studio and confirm the MCP integration is enabled manually",
            "cursor": "Open Cursor and confirm the signed-in account manually",
            "windsurf": "Open Windsurf and confirm the signed-in account manually",
            "vscode": "Open VS Code and confirm MCP server trust and sign-in manually",
        }
        checks.append(
            _check(
                f"client.{name}.auth",
                "UNKNOWN",
                actions[name],
                reliable_probe_available=False,
            )
        )
    return checks


def _read_initialize_response(stream: Any) -> dict[str, Any]:
    while True:
        line = stream.readline()
        if not line:
            raise RuntimeError("server.py closed stdout before initialize response")
        message = json.loads(line)
        if message.get("id") != 1:
            continue
        if "error" in message:
            raise RuntimeError(f"MCP initialize error: {message['error']}")
        result = message.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("MCP initialize response has no result object")
        return result


def _stop_handshake_process(process: subprocess.Popen[str]) -> None:
    if process.stdin is not None and not process.stdin.closed:
        process.stdin.close()
    try:
        process.wait(timeout=2)
        return
    except subprocess.TimeoutExpired:
        process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)


def _handshake_timeout_message(timeout: float) -> str:
    return f"MCP initialize timed out after {timeout:g}s"


def _handshake_timed_out(check: Mapping[str, Any]) -> bool:
    """Tell a server that answered too late from one that failed."""
    timeout = check["details"].get("timeout_seconds")
    return timeout is not None and check["message"] == _handshake_timeout_message(timeout)


def _default_handshake_probe(
    python_exe: str,
    server_path: Path,
    environ: Mapping[str, str],
    timeout: float,
) -> DiagnosticCheck:
    from mcp.types import LATEST_PROTOCOL_VERSION

    child_env = dict(environ)
    child_env["CORTEX_DOCTOR_READ_ONLY"] = "1"
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": LATEST_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "cortex-doctor", "version": "1"},
        },
    }
    process: subprocess.Popen[str] | None = None
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        process = subprocess.Popen(
            [python_exe, str(server_path)],
            cwd=server_path.parent,
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            text=True,
            encoding="utf-8",
        )
        stdin, stdout = process.stdin, process.stdout
        if stdin is None or stdout is None:
            raise RuntimeError("The handshake process exposes no stdio pipes.")
        stdin.write(json.dumps(request, separators=(",", ":")) + "\n")
        stdin.flush()
        result = executor.submit(_read_initialize_response, stdout).result(
            timeout=timeout
        )
        server_info = result.get("serverInfo") or {}
        details = {
            "server_name": server_info.get("name"),
            "server_version": server_info.get("version"),
            "protocol_version": result.get("protocolVersion"),
        }
    except FutureTimeoutError:
        return _check(
            "mcp.handshake",
            "FAIL",
            _handshake_timeout_message(timeout),
            timeout_seconds=timeout,
        )
    except Exception as exc:  # noqa: BLE001 -- diagnostic boundaries must report all failures.
        return _check(
            "mcp.handshake",
            "FAIL",
            f"MCP initialize failed: {exc}",
            timeout_seconds=timeout,
        )
    finally:
        if process is not None:
            _stop_handshake_process(process)
            if process.stdout is not None:
                process.stdout.close()
        executor.shutdown(wait=True, cancel_futures=True)
    return _check(
        "mcp.handshake",
        "OK",
        "Real server.py stdio initialize succeeded in read-only diagnostic mode",
        timeout_seconds=timeout,
        diagnostic_lifespan=True,
        **details,
    )


def _handshake_check(context: DoctorContext, allowed: bool) -> DiagnosticCheck:
    if not allowed:
        return _check(
            "mcp.handshake",
            "SKIP",
            "Skipped because a valid existing index is not safely available",
            timeout_seconds=context.handshake_timeout_seconds,
        )
    probe = context.handshake_probe or _default_handshake_probe
    return probe(
        context.python_exe,
        context.script_dir / "server.py",
        context.environ,
        context.handshake_timeout_seconds,
    )


def _section(section_id: str, title: str, checks: Sequence[DiagnosticCheck]) -> dict[str, Any]:
    return {
        "id": section_id,
        "title": title,
        "checks": [check.as_dict() for check in checks],
    }


def _status_checks(context: DoctorContext) -> tuple[list[DiagnosticCheck], list[str]]:
    """Say whether the index is up to date, as ``cortex status`` does.

    Also return what cannot be read or is missing, for the freshness check.
    """
    from index_status import (
        COLLECTED_NOTICES,
        build_status,
        folder_emptied,
        headline,
        notice_sentence,
        unknown_cause,
    )

    unreadable_paths: list[str] = []
    try:
        report = build_status(
            context.environ,
            config_path=context.config_path,
            lock_probe=context.lock_probe,
            unreadable_paths=unreadable_paths,
        )
    except Exception as exc:  # noqa: BLE001 -- report a failed diagnostic, never crash.
        failed = _check(
            "index.up_to_date",
            "WARN",
            f"Cortex could not check whether the index is up to date: {exc}",
            status_failed=True,
        )
        return [failed], []
    state = report["state"]
    statuses = {"current": "OK", "configuration_invalid": "SKIP"}
    unreadable = report["unreadable"]
    # What changes the advice for an unknown state, named only when it applies.
    details: dict[str, Any] = {}
    cause = unknown_cause(report) if state == "unknown" else None
    if cause in {"walk_cut", "folder_emptied", "no_record", "index_unread"}:
        details[cause] = True
    elif cause == "unreadable" and unreadable["count"]:
        details["explained_by"] = [UNREADABLE_CHECK_ID]
    elif cause == "collected":
        details["explained_by"] = sorted(f"index.{code}" for code in COLLECTED_NOTICES)
    checks = [
        _check(
            "index.up_to_date",
            statuses.get(state, "WARN"),
            headline(report),
            state=state,
            **details,
        )
    ]
    if unreadable["count"]:
        names = ", ".join(unreadable["samples"])
        more = unreadable["count"] - len(unreadable["samples"])
        if more:
            names = f"{names} and {more} more"
        checks.append(
            _check(
                UNREADABLE_CHECK_ID,
                "WARN",
                f"Cannot be read: {names}",
                count=unreadable["count"],
                samples=unreadable["samples"],
            )
        )
    checks.extend(
        _check(f"index.{notice['code']}", "WARN", notice_sentence(notice), path=notice["detail"])
        for notice in report["notices"]
        if notice["code"] in _STATUS_NOTICE_CHECKS
    )
    unsettled = [*unreadable_paths, *report["sections_missing"]]
    # An update removes nothing that was indexed from an emptied folder.
    if folder_emptied(report):
        unsettled.append(ROOT_LOGICAL_PATH)
    return checks, unsettled


def run_doctor(context: DoctorContext | None = None) -> dict[str, Any]:
    """Run every diagnostic without creating, repairing or logging anything."""
    current = default_context() if context is None else context
    system = _system_checks(current)
    configuration, config, kb_accessible = _configuration_checks(current)
    configuration.extend(_confluence_token_checks(current))
    # The server loads the same configuration at import, so an invalid one can
    # only fail the probe after the full timeout and leak its traceback.
    handshake_allowed = (
        config is not None
        and Path(current.python_exe).is_file()
        and (current.script_dir / "server.py").is_file()
    )
    # The client and handshake probes mostly wait on child processes, up to
    # their timeouts; they run beside the index inspection instead of after it.
    # The reranker probe stays on this thread so its latency is measured alone.
    probes = ThreadPoolExecutor(
        max_workers=_SUBPROCESS_PROBE_WORKERS, thread_name_prefix="cortex-doctor"
    )
    clients_future = probes.submit(_client_checks, current)
    handshake_future = probes.submit(_handshake_check, current, handshake_allowed)
    probes.shutdown(wait=False)
    data_checks: list[DiagnosticCheck] = []
    index_checks: list[DiagnosticCheck] = []
    operational: list[DiagnosticCheck] = []
    index_metadata: list[dict[str, Any]] | None = None
    status_checks, unreachable = _status_checks(current)

    if config is None:
        data_checks.append(
            _check("data_home.migration", "SKIP", "Skipped because config is invalid")
        )
        index_checks.extend(
            [
                _check("index.present", "SKIP", "Skipped because config is invalid"),
                _check("index.chunks", "SKIP", "Skipped because config is invalid"),
                _check("index.fingerprint", "SKIP", "Skipped because config is invalid"),
                _check("freshness.summary", "SKIP", "Skipped because config is invalid"),
                _check("lexical.index", "SKIP", "Skipped because config is invalid"),
            ]
        )
        operational.extend(
            [
                _check("write_lock.state", "SKIP", "Skipped because config is invalid"),
                _log_error_check(
                    local_data_home(current.environ) / "logs",
                    current.error_line_limit,
                    current.now(),
                    current.error_max_age_days,
                ),
            ]
        )
    else:
        migration = _guarded_data_home_check(current, config)
        data_checks.append(migration)
        state = str(migration.details["state"])
        safe_location = state in {"ready", "configured_legacy"}
        contracts_provider = current.contracts_provider or _default_contracts
        if safe_location:
            try:
                contracts = contracts_provider()
                inspected, index_metadata = _inspect_index(Path(config.chroma_path), contracts)
                index_checks.extend(inspected)
                chunk_check = next(
                    (check for check in inspected if check.id == "index.chunks"),
                    None,
                )
                chroma_count = (
                    int(chunk_check.details["count"])
                    if chunk_check is not None and "count" in chunk_check.details
                    else None
                )
                index_checks.extend(
                    _inspect_lexical_index(
                        Path(config.chroma_path).parent / "lexical.db",
                        expected_contract_version=contracts.lexical_contract_version,
                        chroma_count=chroma_count,
                    )
                )
            except Exception as exc:  # noqa: BLE001 -- report a failed diagnostic, never crash.
                index_checks.extend(
                    [
                        _check("index.present", "FAIL", f"Index inspection failed: {exc}"),
                        _check("index.chunks", "SKIP", "Index inspection failed"),
                        _check("index.fingerprint", "SKIP", "Index inspection failed"),
                        _check("lexical.index", "SKIP", "Index inspection failed"),
                    ]
                )
        else:
            index_checks.extend(
                [
                    _check("index.present", "SKIP", f"Skipped: migration state is {state}"),
                    _check("index.chunks", "SKIP", f"Skipped: migration state is {state}"),
                    _check("index.fingerprint", "SKIP", f"Skipped: migration state is {state}"),
                    _check("lexical.index", "SKIP", f"Skipped: migration state is {state}"),
                ]
            )
        if kb_accessible and index_metadata is not None:
            try:
                index_checks.append(_freshness_check(config, index_metadata, unreachable))
            except Exception as exc:  # noqa: BLE001 -- report a failed diagnostic, never crash.
                index_checks.append(
                    _check("freshness.summary", "FAIL", f"Freshness summary failed: {exc}")
                )
        else:
            reason = (
                "kb_path is inaccessible"
                if not kb_accessible
                else "index metadata unavailable"
            )
            index_checks.append(_check("freshness.summary", "SKIP", f"Skipped because {reason}"))
        operational.extend(
            [
                _write_lock_check(current, Path(config.write_lock_path)),
                _log_error_check(
                    local_data_home(current.environ) / "logs",
                    current.error_line_limit,
                    current.now(),
                    current.error_max_age_days,
                ),
            ]
        )

    index_checks.extend(status_checks)
    index_checks.append(_reranker_check(current))
    clients = clients_future.result()
    handshake = [handshake_future.result()]
    sections = [
        _section("system", "System", system),
        _section("configuration", "Configuration and knowledge base", configuration),
        _section("data", "Data home and migration", data_checks),
        _section("index", "Index and freshness", index_checks),
        _section("operations", "Write lock and recent errors", operational),
        _section("clients", "Client layers", clients),
        _section(
            "mcp",
            f"Global MCP handshake ({current.handshake_timeout_seconds:g}s timeout; "
            f"normal warmup may take ~{TYPICAL_HANDSHAKE_WARMUP_SECONDS:g}s)",
            handshake,
        ),
    ]
    all_checks = [check for section in sections for check in section["checks"]]
    counts = Counter(check["status"] for check in all_checks)
    summary = {
        "counts": {status: counts.get(status, 0) for status in DOCTOR_STATUSES},
        "failures": counts.get("FAIL", 0),
        "exit_code": 0 if counts.get("FAIL", 0) == 0 else 1,
    }
    return {
        "schema_version": DOCTOR_SCHEMA_VERSION,
        "tool": "cortex doctor",
        "version": __version__,
        "read_only": True,
        "generated_at_utc": current.now().astimezone(UTC).isoformat(),
        "summary": summary,
        "sections": sections,
    }


def render_text(report: Mapping[str, Any]) -> str:
    """Render the stable report for copy/paste into a support ticket."""
    lines = [f"Cortex Doctor v{report['version']} (strictly read-only)", ""]
    for section in report["sections"]:
        lines.append(f"## {section['title']}")
        for check in section["checks"]:
            lines.append(f"[{check['status']}] {check['id']}: {check['message']}")
            if check["id"] == "logs.recent_errors":
                for error_line in check["details"].get("lines", []):
                    lines.append(f"    {error_line}")
        lines.append("")
    counts = report["summary"]["counts"]
    lines.append(
        "Summary: " + " ".join(f"{status}={counts[status]}" for status in DOCTOR_STATUSES)
    )
    lines.append(f"Exit code: {report['summary']['exit_code']}")
    return "\n".join(lines)


_CLIENT_LABELS = {
    "claude-desktop": "Claude Desktop",
    "claude-code": "Claude Code",
    "codex": "Codex",
    "gemini": "Gemini",
    "antigravity": "Antigravity",
    "lmstudio": "LM Studio",
    "cursor": "Cursor",
    "windsurf": "Windsurf",
    "vscode": "VS Code",
}

_FIX_SYNC = "cortex sync"
_FIX_REGISTER = "cortex register"
_FIX_SETUP = "cortex setup"
_FIX_INSTALL = "install Cortex again (from source: python -m pip install -e .)"
_FIX_FOLDER = "restore the folder, or change kb_path in the configuration file"
_FIX_WHEN_LESS_BUSY = "run cortex doctor again when the computer is less busy"
_FIX_INDEX_FOLDER = "check that the index folder can be reached, then run cortex doctor again"
_FIX_UNREADABLE = (
    "open or replace these documents, or restore access to these folders, "
    "then run: cortex sync"
)
_FIX_EMPTIED_FOLDER = (
    "check that the folder holds your documents, or change kb_path in the configuration file"
)

FixRule = str | Callable[[Mapping[str, Any]], str | None]


def _fix_section(check: Mapping[str, Any]) -> str:
    name = str(check["details"]["section"])
    quoted = f'"{name}"' if " " in name else name
    return f"restore the folder, or run: cortex sections remove {quoted}"


def _fix_data_home(check: Mapping[str, Any]) -> str:
    return {
        "required": "cortex register --migrate-data",
        "conflict": "keep one of the two index folders and move the other one away",
        "unreachable": _FIX_INDEX_FOLDER,
    }.get(check["details"]["state"], _FIX_SYNC)


def _fix_up_to_date(check: Mapping[str, Any]) -> str:
    details = check["details"]
    if details.get("status_failed"):
        return "run cortex doctor again; if it fails again, report the message above"
    state = details.get("state", "")
    # An update settles neither a folder too slow to check nor an emptied one.
    if state == "unknown" and details.get("walk_cut"):
        return _FIX_WHEN_LESS_BUSY
    if state == "unknown" and details.get("folder_emptied"):
        return _FIX_EMPTIED_FOLDER
    if state == "unknown" and details.get("index_unread"):
        return _FIX_INDEX_FOLDER
    return {"no_folder": _FIX_SETUP, "folder_missing": _FIX_FOLDER}.get(state, _FIX_SYNC)


def _fix_confluence_token(check: Mapping[str, Any]) -> str:
    if check["details"].get("unreadable"):
        return (
            f"correct {check['details']['path']} (saved as UTF-8) or the "
            "CORTEX_CONFLUENCE_ variables, then run cortex doctor again"
        )
    return "cortex confluence store-credential --expires YYYY-MM-DD"


def _fix_chunks(check: Mapping[str, Any]) -> str:
    # An update already succeeded: the folder has nothing an update can index.
    if check["details"].get("nothing_to_index"):
        return (
            "add Markdown or PDF documents to the folder (a scanned PDF without text is "
            f"not enough), then run: {_FIX_SYNC}"
        )
    return _FIX_SYNC


def _fix_write_lock(check: Mapping[str, Any]) -> str:
    return (
        "wait for the running update to end"
        if check["details"]["state"] == "held"
        else _FIX_SYNC
    )


def _fix_reranker(check: Mapping[str, Any]) -> str | None:
    if check["details"].get("cached") is False:
        return "install Cortex again, or run one search to download the model"
    return None


def _fix_handshake(check: Mapping[str, Any]) -> str:
    if _handshake_timed_out(check):
        return _FIX_WHEN_LESS_BUSY
    return f"run cortex doctor again; if it still fails, {_FIX_INSTALL}"


def _fix_lexical(check: Mapping[str, Any]) -> str:
    # A failure means the file is unreadable or locked by a running tool.
    if check["status"] == "FAIL":
        return f"close your AI tools, then run: {_FIX_SYNC}"
    return _FIX_SYNC


def _is_unanswered(check: Mapping[str, Any]) -> bool:
    return (
        fnmatch.fnmatchcase(check["id"], "client.*.entry")
        and "timeout_seconds" in check["details"]
    )


def _fix_client_entry(check: Mapping[str, Any]) -> str:
    if _is_unanswered(check):
        return (
            f"{_FIX_WHEN_LESS_BUSY}; if there is still no answer, "
            f"run: {_CLAUDE_PROBE_COMMAND}"
        )
    if check["message"] in (_CLIENT_ENTRY_MISSING, _CLAUDE_ENTRY_MISSING):
        return _FIX_REGISTER
    return f"repair the file named above, then run: {_FIX_REGISTER}"


def _fix_client_paths(check: Mapping[str, Any]) -> str:
    # Naming the client is what lets register repair or show a file with comments.
    return f"{_FIX_REGISTER} --clients {check['id'].split('.')[1]}"


def _fix_configured(check: Mapping[str, Any]) -> str:
    if not check["details"].get("relative"):
        return _FIX_SETUP
    if check["details"].get("from_environment"):
        return "give the CORTEX_KB_PATH variable the full path of the folder, or remove it"
    return 'cortex config set --kb-path "<full path of the folder>"'


# What to type or do for each check that can fail or warn. The keys are check ids
# or patterns of them, the specific ones first.
FIXES: dict[str, FixRule] = {
    "python.version": "install a newer Python, or use the Windows installer",
    "package.*": _FIX_INSTALL,
    "network.tls_proxy": "correct or remove SSL_CERT_FILE and REQUESTS_CA_BUNDLE",
    "server.daemon": "close your AI tools, then run: cortex daemon stop --wait",
    "config.valid": "correct the configuration file",
    f"{SECTION_ROOTS_CHECK_ID}.*": _fix_section,
    "kb.configured": _fix_configured,
    "kb.accessible": _FIX_FOLDER,
    f"{SECTION_FOLDER_CHECK_ID}.*": _fix_section,
    CONFLUENCE_TOKEN_CHECK_ID: _fix_confluence_token,
    "data_home.migration": _fix_data_home,
    "index.present": _FIX_SYNC,
    "index.chunks": _fix_chunks,
    "index.fingerprint": f"{_FIX_SYNC} (it explains how to rebuild the index)",
    "index.read": f"close your AI tools, then run: {_FIX_SYNC}",
    "index.up_to_date": _fix_up_to_date,
    "index.private_config_copy": "keep one configuration file and delete the other copy",
    "index.environment_override": (
        "remove the CORTEX_KB_PATH variable if you did not set it on purpose"
    ),
    "freshness.summary": _FIX_SYNC,
    UNREADABLE_CHECK_ID: _FIX_UNREADABLE,
    "index.confluence_settings_unreadable": (
        "correct the settings named above, then run cortex doctor again"
    ),
    "index.confluence_pages_unreadable": "check that the folder named above can be read",
    "lexical.index": _fix_lexical,
    "write_lock.state": _fix_write_lock,
    "reranker.runtime": _fix_reranker,
    "mcp.handshake": _fix_handshake,
    "client.claude-code.paths": (
        f"claude mcp remove --scope user cortex, then run: {_FIX_REGISTER}"
    ),
    "client.*.entry": _fix_client_entry,
    "client.*.paths": _fix_client_paths,
}
# Reported on a line of its own, not as a problem to fix.
CHECKS_WITHOUT_FIX = frozenset({"logs.recent_errors"})

# Sentences for the checks whose message is not written for a user.
_PLAIN_MESSAGES = {
    "config.valid": "The configuration is invalid: {message}",
    f"{SECTION_ROOTS_CHECK_ID}.*": 'Section "{section}": its folder is missing ({path})',
    "kb.configured": "No knowledge base folder is configured",
    "kb.accessible": "The knowledge base folder cannot be reached ({path})",
    f"{SECTION_FOLDER_CHECK_ID}.*": 'Section "{section}": its folder is missing ({path})',
    "index.chunks": "The index holds no documents",
    "index.fingerprint": "The index was built with another model than the installed one",
}


def _matching(table: Mapping[str, Any], check_id: str) -> Any:
    return next(
        (value for key, value in table.items() if fnmatch.fnmatchcase(check_id, key)), None
    )


def _fix_of(check: Mapping[str, Any]) -> str | None:
    rule = _matching(FIXES, check["id"])
    if callable(rule):
        return cast("str | None", rule(check))
    return cast("str | None", rule)


def _client_label(check_id: str) -> str:
    name = check_id.split(".")[1]
    return _CLIENT_LABELS.get(name, name)


def _reranker_message(check: Mapping[str, Any]) -> str:
    if check["details"].get("cached") is False:
        return "The model that sorts search results is not downloaded"
    return "Sorting search results is slow on this computer"


def _handshake_message(check: Mapping[str, Any]) -> str:
    if _handshake_timed_out(check):
        seconds = f"{check['details']['timeout_seconds']:g}"
        return (
            f"The Cortex server did not answer within {seconds} seconds; "
            "this computer may be busy"
        )
    return f"The Cortex server does not start: {check['message']}"


def _lexical_message(check: Mapping[str, Any]) -> str:
    if check["status"] == "FAIL":
        return "The keyword index could not be read"
    return "The keyword index has to be rebuilt"


def _plain_message(check: Mapping[str, Any]) -> str:
    if check["id"] == "mcp.handshake":
        return _handshake_message(check)
    if check["id"] == "lexical.index":
        return _lexical_message(check)
    if check["id"] == "reranker.runtime":
        return _reranker_message(check)
    if check["id"] == "kb.configured" and check["details"].get("relative"):
        return str(check["message"])
    if check["id"].startswith("client."):
        return f"{_client_label(check['id'])}: {check['message']}"
    template = _matching(_PLAIN_MESSAGES, check["id"])
    if template is None:
        return str(check["message"])
    return str(template).format(**{**check["details"], "message": check["message"]})


def _is_unconnected(check: Mapping[str, Any]) -> bool:
    return (
        fnmatch.fnmatchcase(check["id"], "client.*.entry")
        and check["status"] == "FAIL"
        and check["message"] in (_CLIENT_ENTRY_MISSING, _CLAUDE_ENTRY_MISSING)
    )


def _attention(checks: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Return the failures then the warnings, without those that repeat another one."""
    found = [
        check
        for check in checks
        if check["status"] in ("FAIL", "WARN")
        and check["id"] not in CHECKS_WITHOUT_FIX
        and not _is_unconnected(check)
    ]
    shown = {c["id"] for c in found}
    # What explains why Cortex cannot tell, or why documents differ, has its own line.
    found = [
        c
        for c in found
        if not shown.intersection(c["details"].get("explained_by", ()))
        and not (c["id"] == "freshness.summary" and c["details"].get("explained"))
    ]
    # After a successful update, an empty index is not something an update fills.
    if any(c["id"] == "index.up_to_date" and c["status"] == "OK" for c in checks):
        found = [
            {**c, "details": {**c["details"], "nothing_to_index": True}}
            if c["id"] == "index.chunks" and c["status"] == "WARN"
            else c
            for c in found
        ]
    # An index location that refuses has its own failure: the status line repeats it.
    if any(
        c["id"] == "data_home.migration" and c["details"].get("state") == "unreachable"
        for c in found
    ):
        found = [c for c in found if c["id"] != "index.up_to_date"]
    # A folder that is absent is already said by its own failure.
    if any(c["id"] in ("kb.configured", "kb.accessible") for c in found):
        found = [c for c in found if c["id"] != "index.up_to_date"]
    # A missing section folder is why Cortex cannot tell; it has its own failure.
    # A missing record is another cause, which only an update settles.
    section_patterns = (f"{SECTION_FOLDER_CHECK_ID}.*", f"{SECTION_ROOTS_CHECK_ID}.*")
    if any(fnmatch.fnmatchcase(c["id"], p) for c in found for p in section_patterns):
        found = [
            c
            for c in found
            if not (
                c["id"] == "index.up_to_date"
                and c["details"].get("state") == "unknown"
                and not c["details"].get("no_record")
            )
        ]
    # The status line names what is to update; other warnings that the same
    # command clears would only say it again.
    if any(c["id"] == "index.up_to_date" and _fix_of(c) == _FIX_SYNC for c in found):
        found = [
            c
            for c in found
            if c["id"] == "index.up_to_date"
            or c["status"] != "WARN"
            or _fix_of(c) != _FIX_SYNC
        ]
    return sorted(found, key=lambda check: check["status"] != "FAIL")


def _plural(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _recent_errors_line(checks: Sequence[Mapping[str, Any]]) -> str | None:
    check = next((c for c in checks if c["id"] == "logs.recent_errors"), None)
    if check is None or check["status"] != "WARN":
        return None
    lines = check["details"]["lines"]
    count = str(len(lines))
    if len(lines) >= check["details"]["limit"]:
        count = f"at least {count}"
    stamp = _log_line_timestamp(lines[-1])
    last = f", the last on {stamp.date().isoformat()}" if stamp else ""
    return f"Recent errors in the log: {count}{last}."


def render_summary(report: Mapping[str, Any]) -> str:
    """Render what needs attention first, each item with what to do about it."""
    checks = [check for section in report["sections"] for check in section["checks"]]
    items = [
        ("PROBLEM" if c["status"] == "FAIL" else "WARNING", _plain_message(c), _fix_of(c))
        for c in _attention(checks)
    ]
    unconnected = [_client_label(c["id"]) for c in checks if _is_unconnected(c)]
    connected = any(
        fnmatch.fnmatchcase(c["id"], "client.*.entry") and c["status"] == "OK" for c in checks
    )
    # A tool that did not answer may well be connected: do not claim that none is.
    maybe_connected = connected or any(_is_unanswered(c) for c in checks)
    if unconnected and not maybe_connected:
        first_warning = next(
            (index for index, item in enumerate(items) if item[0] == "WARNING"), len(items)
        )
        items.insert(
            first_warning, ("PROBLEM", "No AI tool is connected to Cortex.", _FIX_REGISTER)
        )
    problems = sum(1 for item in items if item[0] == "PROBLEM")
    warnings = len(items) - problems
    counts = [
        _plural(number, noun)
        for number, noun in ((problems, "problem"), (warnings, "warning"))
        if number
    ]
    headline = ", ".join(counts) if counts else "everything works"
    lines = [f"Cortex Doctor {report['version']} - {headline}", ""]
    for label, message, fix in items:
        lines.append(f"{label:<9}{message}")
        if fix:
            lines.append(f"{'':<9}Fix: {fix}")
    if items:
        lines.append("")
    if unconnected and maybe_connected:
        lines.append(
            f"Not connected to Cortex: {', '.join(unconnected)}. "
            f"To connect them: {_FIX_REGISTER}"
        )
    errors = _recent_errors_line(checks)
    if errors:
        lines.append(errors)
    passed = sum(1 for check in checks if check["status"] in ("OK", "SKIP", "INFO"))
    verb = "passed or does not apply" if passed == 1 else "passed or do not apply"
    lines.append(
        f"{passed} other {'check' if passed == 1 else 'checks'} {verb}. "
        "Details: cortex doctor --all"
    )
    if report["summary"]["exit_code"] and not problems:
        lines.append("Exit code 1: some detected AI tools are not connected.")
    return "\n".join(lines)


def render_json(report: Mapping[str, Any]) -> str:
    """Render the stable machine-readable schema."""
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)


def build_parser(prog: str = "cortex doctor") -> argparse.ArgumentParser:
    """Build the doctor command-line parser shared with machine surface checks."""
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--json", action="store_true", help="Emit stable JSON")
    parser.add_argument(
        "--all", action="store_true", help="List every check below the summary"
    )
    parser.add_argument("--python", default=None, help="Python executable to inspect")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the standalone doctor command and return its support exit code."""
    args = build_parser().parse_args(argv)
    report = run_doctor(default_context(python_exe=args.python))
    if args.json:
        print(render_json(report))
    else:
        print(render_summary(report))
        if args.all:
            print()
            print(render_text(report))
    return int(report["summary"]["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
