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
"""Interactive credential storage and scheduled Confluence sync commands."""

from __future__ import annotations

import argparse
import getpass
import logging
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time
from pathlib import Path

from pydantic import BaseModel

from confluence_writer.config import (
    ConfluenceConfigError,
    confluence_config_path,
    load_confluence_settings,
    require_sync_settings,
)
from confluence_writer.config_mutation import (
    ConfluenceConfigMutationError,
    read_confluence_config_snapshot,
    write_confluence_config_cas,
)
from confluence_writer.constants import (
    EXIT_AUTH,
    EXIT_ERROR,
    EXIT_INVALID_INPUT,
    EXIT_LOCKED,
    EXIT_NOT_DUE,
    EXIT_NOT_FOUND,
    EXIT_OK,
    EXIT_OUTSIDE_ALLOWLIST,
    EXIT_REMOTE,
    SOURCE_KIND,
)
from confluence_writer.converter import ConverterContractError
from confluence_writer.models import SourceCatalogContract, SourceStatusContract
from confluence_writer.progress import emit_progress
from confluence_writer.resolver import (
    InvalidPageReferenceError,
    OutsideAllowlistError,
    build_pages_contract,
    preview_scope,
    resolve_page,
    validate_page_reference,
)
from confluence_writer.rest import (
    ConfluenceAuthError,
    ConfluenceCapabilityError,
    ConfluenceNotFoundError,
    ConfluenceRestClient,
    ConfluenceRestError,
)
from confluence_writer.writer import ConfluenceWriter, ConfluenceWriterError
from ingestion.cli import execute_scheduled_attempt
from ingestion.config import IngestionConfigError, IngestionSettings, load_ingestion_settings
from ingestion.constants import ERROR_AUTH_EXPIRED, ERROR_LOCKED
from ingestion.credentials import (
    CredentialReadError,
    CredentialWriteError,
    SecretValue,
    WindowsCredentialReader,
    WindowsCredentialWriter,
)
from ingestion.engine import GenerationContractError
from ingestion.models import AttemptResult, GenerationAttempt
from ingestion.scheduling import TransientIngestionError, describe_cause
from ingestion.storage import IngestionStorage, IngestionStorageError
from user_config import CortexConfigError

_LOG = logging.getLogger("cortex.confluence_writer.cli")
# The machine commands have no human rendering, so the mandatory flag says so
# instead of leaving argparse's bare 'required' error as the only hint.
_JSON_HELP = "Required: emit the machine-readable JSON contract; this command has no human output."
_CREDENTIAL_ERROR_CODES = {
    ERROR_AUTH_EXPIRED,
    "credential_unavailable",
}
_EXPIRED_CREDENTIAL_MESSAGE = "Cortex Confluence error: credential unavailable or expired.\n"
_EXPIRY_FORMAT = "YYYY-MM-DD"
_END_OF_DAY = time(23, 59, 59)
_NEXT_FORCED_SYNC = "Next: cortex confluence sync --force"


def _rechunk_v2_ready() -> bool:
    """Detect either v2 metadata marker allowed by the parent contract."""
    import config

    metadata_version = getattr(config, "METADATA_SCHEMA_VERSION", 0)
    chunking_version = getattr(config, "CHUNKING_CONTRACT_VERSION", "v3")
    metadata_ready = isinstance(metadata_version, int) and metadata_version >= 2
    return metadata_ready or chunking_version != "v3"


def _parse_expiry(text: str) -> datetime:
    """Return the end, in local time, of the day a token expires; refuse a past day."""
    value = text.strip()
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"'{value}' is not a date written as {_EXPIRY_FORMAT}.") from exc
    if day.isoformat() != value:
        raise ValueError(f"'{value}' is not a date written as {_EXPIRY_FORMAT}.")
    if day < date.today():
        raise ValueError(f"{value} is in the past.")
    try:
        return datetime.combine(day, _END_OF_DAY).astimezone()
    except (OverflowError, OSError) as exc:
        raise ValueError(f"{value} is too far in the future.") from exc


def _save_expiry(path: Path, expires_at: datetime) -> None:
    snapshot = read_confluence_config_snapshot(path)
    write_confluence_config_cas(
        path,
        snapshot.settings.model_copy(update={"auth_expires_at": expires_at}),
        expected_hash=snapshot.content_hash,
    )


def _store_credential(target_name: str, config_path: Path, expires: str | None) -> int:
    try:
        expires_at = None if expires is None else _parse_expiry(expires)
        secret = SecretValue(getpass.getpass("Confluence PAT: "))
        # Without a settings file there is nowhere to record a date: do not ask.
        if expires_at is None and sys.stdin.isatty() and config_path.exists():
            expires_at = _parse_expiry(input(f"Token expiry date ({_EXPIRY_FORMAT}): "))
        WindowsCredentialWriter().write(target_name, secret)
    except (ValueError, EOFError) as exc:
        sys.stderr.write(f"Cortex Confluence error: {exc} The token was not stored.\n")
        return EXIT_INVALID_INPUT
    except (CredentialReadError, CredentialWriteError) as exc:
        _LOG.error("confluence_credential_store_failed error_type=%s", type(exc).__name__)
        sys.stderr.write(f"Cortex Confluence error: {exc}\n")
        return EXIT_ERROR
    sys.stdout.write(f"Credential stored in Windows Credential Manager as '{target_name}'.\n")
    if expires_at is None and not config_path.exists():
        # A forced sync would only fail: say what is missing instead.
        sys.stdout.write(f"The Confluence settings file is missing: {config_path}\n")
        return EXIT_OK
    if expires_at is None:
        sys.stdout.write("The expiry date did not change.\n")
    else:
        try:
            _save_expiry(config_path, expires_at)
        except (OSError, ConfluenceConfigError, ConfluenceConfigMutationError) as exc:
            _LOG.error("confluence_expiry_save_failed error_type=%s", type(exc).__name__)
            sys.stderr.write(
                "Cortex Confluence error: the token is stored, but the expiry date "
                f"was not saved in {config_path}: {exc}\n"
            )
            return EXIT_ERROR
        sys.stdout.write(f"Expiry date saved: {expires_at.date().isoformat()}\n")
    sys.stdout.write(_NEXT_FORCED_SYNC + "\n")
    return EXIT_OK


def _storage(ingestion_settings: IngestionSettings) -> IngestionStorage:
    return IngestionStorage(
        ingestion_settings.data_root,
        SOURCE_KIND,
        ingestion_settings.retention_generations,
    )


def _sync_result_exit_code(result: AttemptResult) -> int:
    """Map persisted machine error codes without parsing human output."""
    error_code = result.health.error_code
    if result.published:
        return EXIT_OK
    if error_code == ERROR_LOCKED:
        return EXIT_LOCKED
    if error_code in _CREDENTIAL_ERROR_CODES:
        return EXIT_AUTH
    if error_code == "transient_retries_exhausted":
        return EXIT_REMOTE
    return EXIT_ERROR


def _collect_with_progress(
    writer: ConfluenceWriter,
    secret: SecretValue | None,
) -> GenerationAttempt:
    attempt = writer.collect(_required_secret(secret))
    emit_progress("publication", 0, 1)
    return attempt


def _removal_attempt(selection_fingerprint: str) -> GenerationAttempt:
    """Return the complete, empty enumeration of a selection with no source left."""
    emit_progress("publication", 0, 1)
    return GenerationAttempt(
        enumeration_complete=True,
        enumeration_succeeded=True,
        selection_fingerprint=selection_fingerprint,
    )


def _write_json(model: BaseModel) -> None:
    payload = model.model_dump_json(indent=2)
    sys.stdout.write(payload + "\n")


def build_parser() -> argparse.ArgumentParser:
    """Build the Confluence command line the desktop client and the proofs share."""
    parser = argparse.ArgumentParser(
        prog="cortex confluence",
        description="Store the Confluence PAT, or run and inspect the allowlisted writer.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="CONFLUENCE.toml to use instead of the per-user file",
    )
    parser.add_argument(
        "--ingestion-config",
        type=Path,
        help="INGESTION.toml to use instead of the per-user file",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    store_parser = subparsers.add_parser(
        "store-credential",
        help="Prompt for the PAT and store it in Windows Credential Manager",
    )
    store_parser.add_argument(
        "--expires",
        metavar=_EXPIRY_FORMAT,
        help="Last day the token is valid; asked at the console when absent",
    )
    sync_parser = subparsers.add_parser(
        "sync",
        help="Collect the allowlisted pages when the cadence says a run is due",
    )
    sync_parser.add_argument(
        "--force",
        action="store_true",
        help="Collect now, even when the cadence says the run is not due",
    )
    resolve_parser = subparsers.add_parser(
        "resolve",
        help="Resolve a page URL or ID to its space, title and allowlist verdict",
    )
    resolve_parser.add_argument("reference", help="Page URL, or numeric page ID")
    resolve_parser.add_argument("--json", action="store_true", required=True, help=_JSON_HELP)
    pages_parser = subparsers.add_parser(
        "pages",
        help="Print the configured spaces and pages with their local state",
    )
    pages_parser.add_argument("--json", action="store_true", required=True, help=_JSON_HELP)
    preview_parser = subparsers.add_parser(
        "preview",
        help="Measure the page-only, subtree and whole-space scopes of a page",
    )
    preview_parser.add_argument("reference", help="Page URL, or numeric page ID")
    preview_parser.add_argument("--json", action="store_true", required=True, help=_JSON_HELP)
    catalog_parser = subparsers.add_parser(
        "catalog", help="Read the complete allowlisted page tree"
    )
    catalog_parser.add_argument("space_key")
    catalog_parser.add_argument("--json", action="store_true", required=True, help=_JSON_HELP)
    status_parser = subparsers.add_parser(
        "source-status", help="Read local selection publication evidence"
    )
    status_parser.add_argument("--json", action="store_true", required=True, help=_JSON_HELP)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Store a PAT interactively or run the scheduled Confluence adapter."""
    namespace = build_parser().parse_args(argv)

    try:
        from cortex_logging import configure_logging

        configure_logging()
        settings = load_confluence_settings(path=namespace.config)
        if namespace.command == "store-credential":
            return _store_credential(
                settings.credential_target,
                namespace.config or confluence_config_path(),
                namespace.expires,
            )
        if namespace.command == "catalog":
            mapping = next(
                (item for item in settings.spaces if item.space_key == namespace.space_key), None
            )
            if mapping is None:
                raise OutsideAllowlistError("Space is not allowlisted.")
            if settings.base_url is None or settings.auth_expires_at is None:
                raise ConfluenceConfigError("Catalogue requires base_url and auth_expires_at.")
            if settings.auth_expires_at <= datetime.now(UTC):
                sys.stderr.write(_EXPIRED_CREDENTIAL_MESSAGE)
                return EXIT_AUTH
            secret = WindowsCredentialReader().read(settings.credential_target)
            client = ConfluenceRestClient(settings.base_url, secret)
            _write_json(
                SourceCatalogContract(
                    space_key=mapping.space_key,
                    pages=client.page_catalog(
                        mapping.space_key,
                        on_progress=lambda current, total: emit_progress(
                            "enumeration", current, total
                        ),
                    ),
                )
            )
            return EXIT_OK
        if namespace.command in {"resolve", "preview"}:
            if settings.base_url is None or settings.auth_expires_at is None:
                raise ConfluenceConfigError(
                    "Confluence resolve requires: base_url, auth_expires_at"
                )
            validate_page_reference(namespace.reference, base_url=settings.base_url)
            if settings.auth_expires_at <= datetime.now(UTC):
                sys.stderr.write(_EXPIRED_CREDENTIAL_MESSAGE)
                return EXIT_AUTH
            secret = WindowsCredentialReader().read(settings.credential_target)
            client = ConfluenceRestClient(settings.base_url, secret)
            if namespace.command == "resolve":
                _write_json(resolve_page(namespace.reference, settings=settings, client=client))
                return EXIT_OK
            ingestion_settings = load_ingestion_settings(path=namespace.ingestion_config)
            _write_json(
                preview_scope(
                    namespace.reference,
                    settings=settings,
                    client=client,
                    storage_root=str(ingestion_settings.data_root.resolve()),
                    retention_generations=ingestion_settings.retention_generations,
                )
            )
            return EXIT_OK
        ingestion_settings = load_ingestion_settings(path=namespace.ingestion_config)
        storage = _storage(ingestion_settings)
        if namespace.command == "source-status":
            health = storage.load_health()
            generation_id = storage.current_generation_id()
            _write_json(
                SourceStatusContract(
                    selection_current=health is not None
                    and generation_id is not None
                    and health.selection_fingerprint == settings.selection_fingerprint(),
                    generation_id=generation_id,
                    status=None if health is None else health.status.value,
                )
            )
            return EXIT_OK
        if namespace.command == "pages":
            _write_json(build_pages_contract(settings, storage))
            return EXIT_OK
        require_sync_settings(settings)
        if not _rechunk_v2_ready():
            sys.stderr.write(
                "Cortex Confluence error: metadata v2 rechunk is not deployed; "
                "real publication is blocked.\n"
            )
            return EXIT_ERROR
        fingerprint = settings.selection_fingerprint()
        attempt_factory: Callable[[SecretValue | None], GenerationAttempt]
        credential_reader: WindowsCredentialReader | None = None
        if settings.spaces:
            writer = ConfluenceWriter(settings, storage)
            credential_reader = WindowsCredentialReader()

            def attempt_factory(secret: SecretValue | None) -> GenerationAttempt:
                return _collect_with_progress(writer, secret)

        else:
            # Only an explicit empty allowlist passes require_sync_settings. No
            # request is made, so no credential is read.
            def attempt_factory(secret: SecretValue | None) -> GenerationAttempt:
                return _removal_attempt(fingerprint)

        result = execute_scheduled_attempt(
            storage,
            ingestion_settings,
            attempt_factory,
            force=namespace.force,
            credential_reader=credential_reader,
            credential_target=settings.credential_target,
            auth_expires_at=settings.auth_expires_at,
            selection_fingerprint=fingerprint,
        )
    except CortexConfigError as exc:
        _LOG.error("confluence_invalid_user_configuration")
        sys.stderr.write(f"Cortex Confluence error: {exc}\n")
        return EXIT_INVALID_INPUT
    except InvalidPageReferenceError as exc:
        _LOG.error("confluence_resolve_invalid")
        sys.stderr.write(f"Cortex Confluence error: {exc}\n")
        return EXIT_INVALID_INPUT
    except ConfluenceNotFoundError as exc:
        _LOG.error("confluence_resolve_not_found")
        sys.stderr.write(f"Cortex Confluence error: {exc}\n")
        return EXIT_NOT_FOUND
    except OutsideAllowlistError as exc:
        _LOG.error("confluence_resolve_outside_allowlist")
        sys.stderr.write(f"Cortex Confluence error: {exc}\n")
        return EXIT_OUTSIDE_ALLOWLIST
    except (CredentialReadError, ConfluenceAuthError) as exc:
        _LOG.error("confluence_auth_failed error_type=%s", type(exc).__name__)
        sys.stderr.write("Cortex Confluence error: authentication failed.\n")
        return EXIT_AUTH
    except ConfluenceCapabilityError as exc:
        # Ahead of the remote clause on purpose: EXIT_REMOTE reads as retryable, and a
        # deployment that cannot answer the query answers no differently next time.
        _LOG.error("confluence_capability_missing error_type=%s", type(exc).__name__)
        sys.stderr.write(f"Cortex Confluence error: {exc}\n")
        return EXIT_ERROR
    except (TransientIngestionError, ConfluenceRestError) as exc:
        cause_type, cause_message = describe_cause(exc)
        _LOG.error(
            "confluence_remote_failed error_type=%s cause_type=%s cause=%s",
            type(exc).__name__,
            cause_type,
            cause_message,
        )
        sys.stderr.write(f"Cortex Confluence error: {exc}\n")
        return EXIT_REMOTE
    except (ConfluenceConfigError, IngestionConfigError) as exc:
        _LOG.error("confluence_invalid_configuration error_type=%s", type(exc).__name__)
        sys.stderr.write(f"Cortex Confluence error: {exc}\n")
        return EXIT_INVALID_INPUT
    except (
        ConfluenceWriterError,
        ConverterContractError,
        GenerationContractError,
        IngestionStorageError,
    ) as exc:
        _LOG.error(
            "confluence_cli_refused error_type=%s reason=%s",
            type(exc).__name__,
            str(exc),
        )
        sys.stderr.write(f"Cortex Confluence error: {exc}\n")
        return EXIT_ERROR
    if result is None:
        sys.stdout.write("Confluence sync is not due.\n")
        return EXIT_NOT_DUE
    if result.published:
        emit_progress("publication", 1, 1)
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return _sync_result_exit_code(result)


def _required_secret(secret: SecretValue | None) -> SecretValue:
    if secret is None:
        raise RuntimeError("Confluence sync requires a credential reader.")
    return secret


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["build_parser", "main"]
