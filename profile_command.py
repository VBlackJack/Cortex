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
"""`cortex profile`: validate, export, and apply non-secret team profiles."""

from __future__ import annotations

import argparse
import os
import stat
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from confluence_writer.config import (
    ConfluenceConfigError,
    ConfluenceSettings,
    PageSelection,
    SpaceMapping,
    parse_confluence_settings_bytes,
)
from confluence_writer.config_mutation import (
    ConfluenceConfigConflictError,
    ConfluenceConfigLockedError,
    ConfluenceConfigMutationError,
    read_confluence_config_snapshot,
    render_confluence_settings,
    write_confluence_config_cas,
)
from confluence_writer.constants import (
    DEFAULT_CREDENTIAL_TARGET,
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_INVALID_INPUT,
    EXIT_LOCKED,
    EXIT_OK,
)
from ingestion.credentials import (
    CORTEX_CREDENTIAL_USER_NAME,
    CredentialOwnerReader,
    CredentialReadError,
    WindowsCredentialOwnerReader,
)
from profile_contract import (
    ProfileConfluence,
    ProfileConfluenceSpace,
    ProfileError,
    ProfileKnowledgeBase,
    ProfileServer,
    TeamProfile,
    load_profile,
    render_profile_toml,
)
from user_config import CortexConfigError, CortexUserConfig, render_user_config, user_config_path
from user_config_mutation import (
    UserConfigConflictError,
    UserConfigInvalidBaseError,
    UserConfigLockedError,
    UserConfigMutationError,
    UserConfigSnapshot,
    _check_section_roots_compatibility,
    profile_index_whole_folder,
    read_user_config_snapshot,
    write_profile_user_settings_cas,
)

_REPARSE_POINT_FLAG = 0x400
_FIELD_BASE_URL = "base_url"
_FIELD_CREDENTIAL_TARGET = "credential_target"
_ENV_CREDENTIAL_TARGET = "CORTEX_CONFLUENCE_CREDENTIAL_TARGET"
_FLAG_ALLOW_CONNECTION_CHANGE = "--allow-connection-change"
_FLAG_INCLUDE_CONNECTION_CHANGES = "--include-connection-changes"
_MSG_CONNECTION_CHANGE_REFUSED = (
    "Profile changes the Confluence connection ({fields}); a profile is an untrusted file "
    "and the stored credential would be sent to the new server. "
    f"Review the change and pass {_FLAG_ALLOW_CONNECTION_CHANGE} to accept it."
)
_MSG_STORED_CREDENTIAL_NEW_SERVER = (
    "Profile sets Confluence base_url ({url!r}) while a credential is already stored at "
    "{target!r}; a profile is an untrusted file and that credential would be sent to the new "
    f"server. Review the change and pass {_FLAG_ALLOW_CONNECTION_CHANGE} to accept it."
)
_MSG_FOREIGN_CREDENTIAL_TARGET = (
    "Profile sets Confluence credential_target {target!r}, which holds a credential not "
    "written by Cortex; a profile is an untrusted file and that foreign secret would be sent "
    f"to the Confluence server. Review the change and pass {_FLAG_ALLOW_CONNECTION_CHANGE} "
    "to accept it."
)
_MSG_CREDENTIAL_UNVERIFIABLE = (
    "Profile sets Confluence {field} but the stored credential at {target!r} could not be "
    "inspected; a profile is an untrusted file. Pass "
    f"{_FLAG_ALLOW_CONNECTION_CHANGE} to accept the change without that check."
)
_MSG_BASE_URL_WITH_SPACES = (
    "Profile changes Confluence base_url while existing spaces remain; "
    "pass --replace-spaces to replace existing spaces."
)
_MSG_SWITCHES_TO_SECTIONS = (
    "The profile lists included_sections without index_whole_folder: indexing changes "
    "from the whole folder to those sections."
)


class ProfileValidateReport(BaseModel):  # type: ignore[misc]
    """`cortex profile validate --json`, contract version 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: Literal[1] = 1
    operation: Literal["profile_validate"] = "profile_validate"
    valid: bool
    path: str
    name: str | None
    sections_count: int
    confluence_spaces_count: int
    errors: list[str]


class ProfileExportReport(BaseModel):  # type: ignore[misc]
    """`cortex profile export --json`, contract version 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: Literal[1] = 1
    operation: Literal["profile_export"] = "profile_export"
    output_path: str | None
    toml: str | None
    name: str | None
    included_confluence: bool
    warnings: list[str]


class ProfileConnectionChange(BaseModel):  # type: ignore[misc]
    """One Confluence connection field whose value the profile would change."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    old: str | None
    new: str


class ProfileConnectionChanges(BaseModel):  # type: ignore[misc]
    """Connection fields a profile would change; null means the field is unchanged."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: ProfileConnectionChange | None
    credential_target: ProfileConnectionChange | None

    def overwritten(self) -> list[tuple[str, str, str]]:
        """Return (field, old, new) for each change that replaces an existing value."""
        entries: list[tuple[str, str, str]] = []
        for name, change in (
            (_FIELD_BASE_URL, self.base_url),
            (_FIELD_CREDENTIAL_TARGET, self.credential_target),
        ):
            if change is not None and change.old is not None:
                entries.append((name, change.old, change.new))
        return entries


class ProfileApplyReport(BaseModel):  # type: ignore[misc]
    """`cortex profile apply --json`, contract version 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: Literal[1] = 1
    operation: Literal["profile_apply"] = "profile_apply"
    dry_run: bool
    profile_path: str
    profile_name: str | None
    config_changed: bool
    confluence_changed: bool
    spaces_added: int
    spaces_updated: int
    spaces_preserved: int
    restart_required: bool
    reindex_required: bool
    next_steps: list[str]
    # Only serialized when --include-connection-changes is passed (see _render_apply_json).
    connection_changes: ProfileConnectionChanges | None = None


@dataclass(frozen=True)
class _PlannedUserUpdate:
    changed: bool
    expected_hash: str | None
    reindex_required: bool
    restart_required: bool
    # The profile lists sections and names no mode, on a whole-folder file.
    switches_to_sections: bool = False


@dataclass(frozen=True)
class _PlannedConfluenceUpdate:
    changed: bool
    settings: ConfluenceSettings | None
    expected_hash: str | None
    spaces_added: int
    spaces_updated: int
    spaces_preserved: int
    connection_changes: ProfileConnectionChanges


def build_parser(prog: str = "cortex profile") -> argparse.ArgumentParser:
    """Build the `cortex profile` CLI parser."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Validate, export, or apply non-secret team configuration profiles.",
    )
    subparsers = parser.add_subparsers(dest="operation", required=True)

    validate_p = subparsers.add_parser("validate", help="Validate a team profile TOML file")
    validate_p.add_argument("file", help="Path to the profile TOML file")
    validate_p.add_argument("--json", action="store_true", help="Emit JSON output")

    export_p = subparsers.add_parser(
        "export",
        help="Export local non-secret configuration as a shareable team profile",
    )
    export_p.add_argument("--output", help="Destination TOML file (defaults to stdout)")
    export_p.add_argument("--name", help="Optional human-readable profile name")
    export_p.add_argument("--description", help="Optional profile description")
    export_p.add_argument(
        "--no-confluence",
        action="store_true",
        help="Omit Confluence settings and spaces from the exported profile",
    )
    export_p.add_argument("--json", action="store_true", help="Emit JSON output")

    apply_p = subparsers.add_parser("apply", help="Apply a team profile safely to local config")
    apply_p.add_argument("file", help="Path to the profile TOML file")
    apply_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and preview changes without modifying configuration files",
    )
    apply_p.add_argument(
        "--replace-spaces",
        action="store_true",
        help="Replace existing Confluence spaces instead of merging by space_key",
    )
    apply_p.add_argument(
        _FLAG_ALLOW_CONNECTION_CHANGE,
        action="store_true",
        help="Accept a profile that changes the Confluence base_url or credential_target",
    )
    apply_p.add_argument(
        _FLAG_INCLUDE_CONNECTION_CHANGES,
        action="store_true",
        help="Add a connection_changes object to the JSON report",
    )
    apply_p.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT_FLAG)


def _has_reparse_ancestor(path: Path) -> bool:
    candidate = Path(os.path.abspath(path))
    for current in (candidate, *candidate.parents):
        if current == current.parent:
            break
        if _is_reparse_or_symlink(current):
            return True
    return False


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    target = Path(path)
    if target.exists() and target.is_dir():
        raise ProfileError(f"Output path is a directory: '{target}'.")
    if _is_reparse_or_symlink(target) or _has_reparse_ancestor(target):
        raise ProfileError(f"Refusing to write through symlink or junction: '{target}'.")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError as exc:
        raise ProfileError(f"Could not write profile '{target}': {exc}") from exc
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()


def _confluence_config_file(environ: Mapping[str, str]) -> Path:
    override = environ.get("CORTEX_CONFLUENCE_CONFIG_PATH")
    if override and override.strip():
        return Path(override.strip())
    return user_config_path(environ).with_name("confluence.toml")


def _handle_validate(file_path: Path) -> tuple[int, ProfileValidateReport]:
    try:
        profile = load_profile(file_path)
    except ProfileError as exc:
        return EXIT_INVALID_INPUT, ProfileValidateReport(
            valid=False,
            path=str(file_path),
            name=None,
            sections_count=0,
            confluence_spaces_count=0,
            errors=[str(exc)],
        )
    sections_count = (
        len(profile.knowledge_base.included_sections)
        if profile.knowledge_base and profile.knowledge_base.included_sections is not None
        else 0
    )
    spaces_count = (
        len(profile.confluence.spaces)
        if profile.confluence and profile.confluence.spaces is not None
        else 0
    )
    return EXIT_OK, ProfileValidateReport(
        valid=True,
        path=str(file_path),
        name=profile.name,
        sections_count=sections_count,
        confluence_spaces_count=spaces_count,
        errors=[],
    )


def _export_confluence_section(
    confluence_path: Path,
    warnings: list[str],
) -> ProfileConfluence | None:
    if not confluence_path.exists():
        return None
    snap = read_confluence_config_snapshot(confluence_path)
    if snap.settings.console_path is not None:
        warnings.append("Local console_path omitted from exported profile.")
    if snap.settings.auth_expires_at is not None:
        warnings.append("Personal auth_expires_at omitted from exported profile.")
    spaces = tuple(
        ProfileConfluenceSpace(
            space_key=item.space_key,
            target=item.target,
            classification=item.classification,
            selection=item.effective_selection,
            pages=item.selected_page_ids if item.effective_selection != "whole_space" else None,
        )
        for item in snap.settings.spaces
    )
    return ProfileConfluence(
        base_url=snap.settings.base_url,
        credential_target=snap.settings.credential_target,
        spaces=spaces if spaces else None,
    )


def _handle_export(
    namespace: argparse.Namespace,
    environ: Mapping[str, str],
) -> tuple[int, ProfileExportReport | None, bytes | None]:
    warnings: list[str] = []
    cfg_path = user_config_path(environ)
    user_snap = read_user_config_snapshot(cfg_path, environ=environ)
    if not user_snap.present or user_snap.config is None:
        raise ProfileError("Valid local user configuration is required to export a team profile.")
    cfg = user_snap.config
    if cfg.section_roots:
        warnings.append(
            "Local [section_roots] mounts are machine-specific and were omitted: "
            + ", ".join(sorted(cfg.section_roots))
        )
    kb = ProfileKnowledgeBase(
        index_whole_folder=cfg.index_whole_folder,
        included_sections=tuple(sorted(cfg.included_sections)),
        excluded_dirs=tuple(sorted(cfg.excluded_dirs)),
        exclude_files=tuple(sorted(cfg.exclude_files)),
    )
    srv = ProfileServer(
        mode=cfg.server_mode,
        idle_timeout_seconds=cfg.server_idle_timeout_seconds,
    )
    confluence: ProfileConfluence | None = None
    if not namespace.no_confluence:
        confluence = _export_confluence_section(_confluence_config_file(environ), warnings)

    profile = TeamProfile(
        name=namespace.name,
        description=namespace.description,
        knowledge_base=kb,
        server=srv,
        confluence=confluence,
    )
    rendered = render_profile_toml(profile)
    # Round-trip check against strict parser before returning.
    import tomllib

    TeamProfile.model_validate(tomllib.loads(rendered.decode("utf-8")))

    output_path: str | None = None
    if namespace.output:
        dest = Path(namespace.output)
        _atomic_write_bytes(dest, rendered)
        output_path = str(dest)
    report = ProfileExportReport(
        output_path=output_path,
        toml=None if output_path is not None or not namespace.json else rendered.decode("utf-8"),
        name=profile.name,
        included_confluence=confluence is not None,
        warnings=warnings,
    )
    return EXIT_OK, report, rendered


def _plan_user_update(profile: TeamProfile, snapshot: UserConfigSnapshot) -> _PlannedUserUpdate:
    if profile.knowledge_base is None and profile.server is None:
        return _PlannedUserUpdate(False, snapshot.content_hash, False, False)
    if not snapshot.present or snapshot.config is None:
        raise ProfileError(
            "User configuration is absent or invalid; run `cortex setup` "
            "before applying a profile."
        )
    base: CortexUserConfig = snapshot.config
    if base.kb_path is None:
        raise ProfileError(
            "User configuration records no kb_path; run `cortex setup` before applying a profile."
        )
    kb = profile.knowledge_base
    srv = profile.server
    next_whole = profile_index_whole_folder(
        base.index_whole_folder,
        None if kb is None else kb.index_whole_folder,
        None if kb is None else kb.included_sections,
    )
    next_sections = (
        base.included_sections
        if kb is None or kb.included_sections is None
        else frozenset(kb.included_sections)
    )
    try:
        _check_section_roots_compatibility(base.section_roots, next_whole, next_sections)
    except UserConfigMutationError as exc:
        raise ProfileError(str(exc)) from exc
    next_excluded_dirs = (
        base.excluded_dirs
        if kb is None or kb.excluded_dirs is None
        else frozenset(kb.excluded_dirs)
    )
    next_exclude_files = (
        base.exclude_files
        if kb is None or kb.exclude_files is None
        else frozenset(kb.exclude_files)
    )
    next_mode = base.server_mode if srv is None or srv.mode is None else srv.mode
    next_idle = (
        base.server_idle_timeout_seconds
        if srv is None or srv.idle_timeout_seconds is None
        else srv.idle_timeout_seconds
    )
    requested = replace(
        base,
        index_whole_folder=next_whole,
        included_sections=next_sections,
        excluded_dirs=next_excluded_dirs,
        exclude_files=next_exclude_files,
        server_mode=next_mode,
        server_idle_timeout_seconds=next_idle,
    )
    rendered = render_user_config(requested).encode("utf-8")
    changed = snapshot.content != rendered
    reindex_required = (
        next_whole != base.index_whole_folder
        or next_sections != base.included_sections
        or next_excluded_dirs != base.excluded_dirs
        or next_exclude_files != base.exclude_files
    )
    restart_required = (
        next_mode != base.server_mode or next_idle != base.server_idle_timeout_seconds
    )
    switches_to_sections = (
        base.index_whole_folder
        and not next_whole
        and kb is not None
        and kb.index_whole_folder is None
    )
    return _PlannedUserUpdate(
        changed,
        snapshot.content_hash,
        reindex_required,
        restart_required,
        switches_to_sections,
    )


def _to_space_mapping(space: ProfileConfluenceSpace) -> SpaceMapping:
    pages = (
        tuple(PageSelection(page_id=page_id) for page_id in space.pages)
        if space.pages is not None
        else None
    )
    return SpaceMapping(
        space_key=space.space_key,
        target=space.target,
        classification=space.classification,
        selection=space.selection,
        pages=pages,
    )


def _upgrade_existing_space(mapping: SpaceMapping) -> SpaceMapping:
    if mapping.selection is not None:
        return mapping
    return SpaceMapping(
        space_key=mapping.space_key,
        target=mapping.target,
        classification=mapping.classification,
        selection="whole_space",
        pages=None,
    )


_NO_CONNECTION_CHANGES = ProfileConnectionChanges(base_url=None, credential_target=None)


def _same_base_url(left: str, right: str) -> bool:
    return left.rstrip("/").casefold() == right.rstrip("/").casefold()


def _detect_connection_changes(
    profile_cf: ProfileConfluence,
    existing: ConfluenceSettings | None,
) -> ProfileConnectionChanges:
    """Compare the connection fields a profile sets with the stored ones."""
    base_url_change: ProfileConnectionChange | None = None
    old_url = existing.base_url if existing is not None else None
    new_url = profile_cf.base_url
    if new_url is not None and (old_url is None or not _same_base_url(old_url, new_url)):
        base_url_change = ProfileConnectionChange(old=old_url, new=new_url)
    target_change: ProfileConnectionChange | None = None
    old_target = existing.credential_target if existing is not None else None
    new_target = profile_cf.credential_target
    if new_target is not None and new_target != old_target:
        target_change = ProfileConnectionChange(old=old_target, new=new_target)
    return ProfileConnectionChanges(base_url=base_url_change, credential_target=target_change)


def _default_owner_reader() -> CredentialOwnerReader | None:
    """Return the vault owner reader, or None where no vault reader exists.

    On non-Windows platforms there is no Credential Manager to inspect, so the
    stored-credential consent checks are skipped there and only the existing
    overwrite rule applies. Tests inject a stub reader on every platform.
    """
    return WindowsCredentialOwnerReader() if sys.platform == "win32" else None


def _check_stored_credential_consent(
    profile_cf: ProfileConfluence,
    existing: ConfluenceSettings | None,
    connection_changes: ProfileConnectionChanges,
    owner_reader: CredentialOwnerReader | None,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Refuse a profile whose new connection would expose a credential already stored.

    Two cases need consent even though no existing value is overwritten: a first
    base_url paired with a credential that already exists at the effective target,
    and a credential_target that points at a credential Cortex did not write.
    A read failure fails closed. Absent credentials (fresh install) are allowed.
    """
    if owner_reader is None:
        return
    effective_target = (
        profile_cf.credential_target
        if profile_cf.credential_target is not None
        else (existing.credential_target if existing is not None else DEFAULT_CREDENTIAL_TARGET)
    )
    url_change = connection_changes.base_url
    first_url = url_change is not None and url_change.old is None
    target_change = connection_changes.credential_target
    if not first_url and target_change is None:
        return
    # The environment overrides the TOML at runtime, so the credential that would
    # actually be sent is the one stored at the environment target.
    targets = [effective_target]
    env_target = (environ or {}).get(_ENV_CREDENTIAL_TARGET, "").strip()
    if env_target and env_target != effective_target:
        targets.append(env_target)
    for target in targets:
        try:
            user_name = owner_reader.read_user_name(target)
        except CredentialReadError as exc:
            field = _FIELD_BASE_URL if first_url else _FIELD_CREDENTIAL_TARGET
            raise ProfileError(
                _MSG_CREDENTIAL_UNVERIFIABLE.format(field=field, target=target)
            ) from exc
        if user_name is None:
            continue
        if target_change is not None and user_name != CORTEX_CREDENTIAL_USER_NAME:
            raise ProfileError(_MSG_FOREIGN_CREDENTIAL_TARGET.format(target=target))
        if first_url and url_change is not None:
            raise ProfileError(
                _MSG_STORED_CREDENTIAL_NEW_SERVER.format(url=url_change.new, target=target)
            )


def _enforce_confluence_guards(
    profile_cf: ProfileConfluence,
    existing: ConfluenceSettings | None,
    connection_changes: ProfileConnectionChanges,
    *,
    replace_spaces: bool,
    allow_connection_change: bool,
    owner_reader: CredentialOwnerReader | None,
    environ: Mapping[str, str] | None,
) -> None:
    """Refuse a profile whose connection or space changes lack the required consent."""
    overwritten = connection_changes.overwritten()
    if overwritten and not allow_connection_change:
        raise ProfileError(
            _MSG_CONNECTION_CHANGE_REFUSED.format(
                fields=", ".join(f"{name}: {old!r} -> {new!r}" for name, old, new in overwritten)
            )
        )
    if not allow_connection_change:
        _check_stored_credential_consent(
            profile_cf, existing, connection_changes, owner_reader, environ
        )
    if (
        existing is not None
        and existing.spaces
        and existing.base_url is not None
        and profile_cf.base_url is not None
        and existing.base_url.rstrip("/").casefold() != profile_cf.base_url.rstrip("/").casefold()
        and not replace_spaces
    ):
        raise ProfileError(_MSG_BASE_URL_WITH_SPACES)


def _plan_confluence_update(
    profile_cf: ProfileConfluence | None,
    confluence_path: Path,
    *,
    replace_spaces: bool,
    allow_connection_change: bool,
    owner_reader: CredentialOwnerReader | None = None,
    environ: Mapping[str, str] | None = None,
) -> _PlannedConfluenceUpdate:
    if profile_cf is None:
        return _PlannedConfluenceUpdate(False, None, None, 0, 0, 0, _NO_CONNECTION_CHANGES)

    existing_snap = (
        read_confluence_config_snapshot(confluence_path) if confluence_path.exists() else None
    )
    existing = existing_snap.settings if existing_snap is not None else None
    connection_changes = _detect_connection_changes(profile_cf, existing)
    _enforce_confluence_guards(
        profile_cf,
        existing,
        connection_changes,
        replace_spaces=replace_spaces,
        allow_connection_change=allow_connection_change,
        owner_reader=owner_reader,
        environ=environ,
    )

    next_base_url = (
        profile_cf.base_url
        if profile_cf.base_url is not None
        else (existing.base_url if existing is not None else None)
    )
    next_target = (
        profile_cf.credential_target
        if profile_cf.credential_target is not None
        else (existing.credential_target if existing is not None else DEFAULT_CREDENTIAL_TARGET)
    )
    added = 0
    updated = 0
    preserved = 0

    merged_spaces: tuple[SpaceMapping, ...]
    if profile_cf.spaces is None:
        merged_spaces = existing.spaces if existing is not None else ()
        preserved = len(merged_spaces)
    elif replace_spaces or existing is None:
        merged_spaces = tuple(_to_space_mapping(item) for item in profile_cf.spaces)
        added = len(merged_spaces)
    else:
        incoming_by_key = {
            item.space_key.casefold(): _to_space_mapping(item) for item in profile_cf.spaces
        }
        seen_keys: set[str] = set()
        merged_list: list[SpaceMapping] = []
        for cur in existing.spaces:
            folded = cur.space_key.casefold()
            if folded in incoming_by_key:
                merged_list.append(incoming_by_key[folded])
                seen_keys.add(folded)
                updated += 1
            else:
                merged_list.append(_upgrade_existing_space(cur))
                preserved += 1
        for item in profile_cf.spaces:
            folded = item.space_key.casefold()
            if folded not in seen_keys:
                merged_list.append(incoming_by_key[folded])
                added += 1
        merged_spaces = tuple(merged_list)

    base_ver: int = existing.schema_version if existing is not None else 2
    if profile_cf.spaces is not None and base_ver < 2:
        base_ver = 2
    target_ver: Literal[1, 2, 3] = (
        3
        if any(item.selection == "subtree" for item in merged_spaces)
        else (2 if base_ver >= 2 else 1)
    )

    kwargs: dict[str, Any] = {
        "schema_version": target_ver,
        "base_url": next_base_url,
        "credential_target": next_target,
    }
    if existing is not None:
        kwargs["auth_expires_at"] = existing.auth_expires_at
        kwargs["console_path"] = existing.console_path
        kwargs["max_attachment_size_mb"] = existing.max_attachment_size_mb
        kwargs["failure_threshold"] = existing.failure_threshold
    # Never emit `spaces = []` unless the caller explicitly replaced spaces with an empty array.
    if merged_spaces or (replace_spaces and profile_cf.spaces == ()):
        kwargs["spaces"] = merged_spaces

    try:
        next_settings = ConfluenceSettings(**kwargs)
        rendered = render_confluence_settings(next_settings)
        parse_confluence_settings_bytes(rendered, source=confluence_path)
    except (ValidationError, ConfluenceConfigError) as exc:
        raise ProfileError(f"Merged Confluence settings are invalid: {exc}") from exc

    changed = existing_snap is None or existing_snap.content != rendered
    return _PlannedConfluenceUpdate(
        changed=changed,
        settings=next_settings,
        expected_hash=existing_snap.content_hash if existing_snap is not None else None,
        spaces_added=added,
        spaces_updated=updated,
        spaces_preserved=preserved,
        connection_changes=connection_changes,
    )


def _next_steps(
    *,
    profile: TeamProfile,
    user_plan: _PlannedUserUpdate,
    cf_plan: _PlannedConfluenceUpdate,
) -> list[str]:
    steps: list[str] = []
    if profile.confluence is not None and cf_plan.settings is not None:
        steps.append(
            "Ensure Confluence PAT is stored via `cortex confluence store-credential` "
            "or Companion Settings."
        )
    if user_plan.switches_to_sections:
        steps.append(_MSG_SWITCHES_TO_SECTIONS)
    if user_plan.restart_required:
        steps.append("Restart connected MCP clients (and run `cortex daemon stop` if running).")
    if user_plan.reindex_required:
        steps.append("Run `cortex sync` to apply updated sections and exclusions to the index.")
    return steps


def _handle_apply(
    namespace: argparse.Namespace,
    environ: Mapping[str, str],
    owner_reader: CredentialOwnerReader | None = None,
) -> tuple[int, ProfileApplyReport]:
    profile_path = Path(namespace.file)
    profile = load_profile(profile_path)
    cfg_path = user_config_path(environ)
    cf_path = _confluence_config_file(environ)
    user_snap = read_user_config_snapshot(cfg_path, environ=environ)

    user_plan = _plan_user_update(profile, user_snap)
    cf_plan = _plan_confluence_update(
        profile.confluence,
        cf_path,
        replace_spaces=bool(namespace.replace_spaces),
        allow_connection_change=bool(namespace.allow_connection_change),
        owner_reader=owner_reader,
        environ=environ,
    )

    if not namespace.dry_run:
        if user_plan.changed and user_plan.expected_hash is not None:
            kb = profile.knowledge_base
            srv = profile.server
            write_profile_user_settings_cas(
                cfg_path,
                index_whole_folder=kb.index_whole_folder if kb else None,
                included_sections=kb.included_sections if kb else None,
                excluded_dirs=kb.excluded_dirs if kb else None,
                exclude_files=kb.exclude_files if kb else None,
                server_mode=srv.mode if srv else None,
                server_idle_timeout_seconds=srv.idle_timeout_seconds if srv else None,
                expected_hash=user_plan.expected_hash,
                environ=environ,
            )
        if cf_plan.changed and cf_plan.settings is not None:
            write_confluence_config_cas(
                cf_path,
                cf_plan.settings,
                expected_hash=cf_plan.expected_hash,
            )

    report = ProfileApplyReport(
        dry_run=bool(namespace.dry_run),
        profile_path=str(profile_path),
        profile_name=profile.name,
        config_changed=user_plan.changed,
        confluence_changed=cf_plan.changed,
        spaces_added=cf_plan.spaces_added,
        spaces_updated=cf_plan.spaces_updated,
        spaces_preserved=cf_plan.spaces_preserved,
        restart_required=user_plan.restart_required,
        reindex_required=user_plan.reindex_required,
        next_steps=_next_steps(profile=profile, user_plan=user_plan, cf_plan=cf_plan),
        connection_changes=(
            cf_plan.connection_changes if namespace.include_connection_changes else None
        ),
    )
    return EXIT_OK, report


def _render_apply_json(report: ProfileApplyReport) -> str:
    """Serialize the apply report; connection_changes appears only when it was requested."""
    rendered: str
    if report.connection_changes is None:
        rendered = report.model_dump_json(indent=2, exclude={"connection_changes"})
    else:
        rendered = report.model_dump_json(indent=2)
    return rendered


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str | None = None,
    environ: Mapping[str, str] | None = None,
    credential_owner_reader: CredentialOwnerReader | None = None,
) -> int:
    """CLI entrypoint for `cortex profile`."""
    del prog
    namespace = build_parser().parse_args(argv)
    values = dict(os.environ if environ is None else environ)
    if namespace.operation == "validate":
        code, val_report = _handle_validate(Path(namespace.file))
        if namespace.json:
            sys.stdout.write(val_report.model_dump_json(indent=2) + "\n")
        elif val_report.valid:
            sys.stdout.write(f"Profile valid: {val_report.path}\n")
        else:
            sys.stderr.write(f"Profile invalid: {'; '.join(val_report.errors)}\n")
        return code

    try:
        if namespace.operation == "export":
            code, exp_report, raw_toml = _handle_export(namespace, values)
            if namespace.json and exp_report is not None:
                sys.stdout.write(exp_report.model_dump_json(indent=2) + "\n")
            elif (
                exp_report is not None and exp_report.output_path is None and raw_toml is not None
            ):
                sys.stdout.write(raw_toml.decode("utf-8"))
            elif exp_report is not None:
                sys.stdout.write(f"Exported profile to {exp_report.output_path}\n")
                for warning in exp_report.warnings:
                    sys.stderr.write(f"Warning: {warning}\n")
            return code

        code, apply_report = _handle_apply(
            namespace,
            values,
            credential_owner_reader
            if credential_owner_reader is not None
            else _default_owner_reader(),
        )
    except (UserConfigLockedError, ConfluenceConfigLockedError) as exc:
        sys.stderr.write(f"Cortex profile error: {exc}\n")
        return EXIT_LOCKED
    except (UserConfigConflictError, ConfluenceConfigConflictError) as exc:
        sys.stderr.write(f"Cortex profile conflict: {exc}\n")
        return EXIT_CONFLICT
    except (
        # A settings file that cannot be read is bad input, as an invalid one is.
        CortexConfigError,
        ProfileError,
        UserConfigInvalidBaseError,
        UserConfigMutationError,
        ConfluenceConfigMutationError,
        ConfluenceConfigError,
    ) as exc:
        sys.stderr.write(f"Cortex profile error: {exc}\n")
        is_input = isinstance(
            exc, (CortexConfigError, ProfileError, UserConfigInvalidBaseError)
        )
        return EXIT_INVALID_INPUT if is_input else EXIT_ERROR

    if namespace.json:
        sys.stdout.write(_render_apply_json(apply_report) + "\n")
    else:
        mode_label = "dry-run" if apply_report.dry_run else "applied"
        sys.stdout.write(
            f"Cortex profile ({mode_label}): config_changed={apply_report.config_changed}, "
            f"confluence_changed={apply_report.confluence_changed}\n"
        )
        for step in apply_report.next_steps:
            sys.stdout.write(f"  Next: {step}\n")
    return code


__all__ = [
    "ProfileApplyReport",
    "ProfileExportReport",
    "ProfileValidateReport",
    "build_parser",
    "main",
]
