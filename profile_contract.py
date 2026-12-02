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
"""Schema, validation, and canonical TOML serialization for shareable team profiles."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Final, Literal, cast
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from confluence_writer.config import ConfluenceSettings, PageSelection, SpaceMapping
from daemon_contract import ServerMode

PROFILE_SCHEMA_VERSION: Literal[1] = 1
MAX_PROFILE_FILE_BYTES: Final[int] = 1_048_576


class ProfileError(ValueError):
    """Raised when a team profile file is missing, unreadable, or violates schema policy."""


def _coerce_array(value: object, *, label: str) -> object:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be an array")
    return tuple(value)


def _validate_single_segment(segment: str, *, field_name: str) -> str:
    if type(segment) is not str:
        raise ValueError(f"{field_name} entries must be strings")
    cleaned = segment.strip()
    if (
        not cleaned
        or cleaned != segment
        or cleaned in {".", ".."}
        or "/" in cleaned
        or "\\" in cleaned
        or ":" in cleaned
        or "\x00" in cleaned
        or any(ord(ch) < 32 for ch in cleaned)
    ):
        raise ValueError(
            f"{field_name} entry {segment!r} must be a single safe relative segment"
        )
    return cleaned


def _validate_unique_segments(
    values: tuple[str, ...] | None,
    *,
    field_name: str,
) -> tuple[str, ...] | None:
    if values is None:
        return None
    validated = tuple(_validate_single_segment(item, field_name=field_name) for item in values)
    lowered = [item.casefold() for item in validated]
    if len(lowered) != len(set(lowered)):
        raise ValueError(f"{field_name} must not contain duplicate entries")
    return validated


class ProfileKnowledgeBase(BaseModel):  # type: ignore[misc]
    """Shareable non-local `[knowledge_base]` settings for a team profile."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    index_whole_folder: bool | None = None
    included_sections: tuple[str, ...] | None = None
    excluded_dirs: tuple[str, ...] | None = None
    exclude_files: tuple[str, ...] | None = None

    @field_validator("included_sections", "excluded_dirs", "exclude_files", mode="before")  # type: ignore[untyped-decorator]
    @classmethod
    def _coerce_segment_arrays(cls, value: object) -> object:
        return _coerce_array(value, label="knowledge_base array")

    @field_validator("included_sections")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_included_sections(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        return _validate_unique_segments(value, field_name="included_sections")

    @field_validator("excluded_dirs")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_excluded_dirs(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        return _validate_unique_segments(value, field_name="excluded_dirs")

    @field_validator("exclude_files")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_exclude_files(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        return _validate_unique_segments(value, field_name="exclude_files")

    @model_validator(mode="after")  # type: ignore[untyped-decorator]
    def _check_sections_non_empty(self) -> ProfileKnowledgeBase:
        if (
            self.index_whole_folder is False
            and self.included_sections is not None
            and len(self.included_sections) == 0
        ):
            raise ValueError(
                "included_sections must not be empty when index_whole_folder is false"
            )
        return self


class ProfileServer(BaseModel):  # type: ignore[misc]
    """Shareable `[server]` settings for a team profile."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    mode: ServerMode | None = None
    idle_timeout_seconds: int | None = Field(default=None, ge=0)


class ProfileConfluenceSpace(BaseModel):  # type: ignore[misc]
    """Non-secret `[[confluence.spaces]]` entry in a shareable team profile."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    space_key: str
    target: str
    classification: Literal["perso-non-sensible", "pro-confidentiel"]
    selection: Literal["whole_space", "pages", "subtree"] = "whole_space"
    pages: tuple[str, ...] | None = None

    @field_validator("pages", mode="before")  # type: ignore[untyped-decorator]
    @classmethod
    def _coerce_pages(cls, value: object) -> object:
        return _coerce_array(value, label="pages")

    @field_validator("space_key")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_space_key(cls, value: str) -> str:
        return cast("str", SpaceMapping.validate_space_key(value))

    @field_validator("target")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_target(cls, value: str) -> str:
        return cast("str", SpaceMapping.validate_target(value))

    @field_validator("pages")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_pages(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is None:
            return None
        validated = tuple(PageSelection(page_id=item).page_id for item in value)
        if len(validated) != len(set(validated)):
            raise ValueError("pages must not contain duplicate page IDs")
        return validated

    @model_validator(mode="after")  # type: ignore[untyped-decorator]
    def _check_selection_contract(self) -> ProfileConfluenceSpace:
        if self.selection == "whole_space" and self.pages is not None:
            raise ValueError("selection='whole_space' must not include pages")
        if self.selection == "subtree" and not self.pages:
            raise ValueError("selection='subtree' requires a non-empty pages list")
        return self


class ProfileConfluence(BaseModel):  # type: ignore[misc]
    """Non-secret `[confluence]` server and space allowlist settings."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    base_url: str | None = None
    credential_target: str | None = None
    spaces: tuple[ProfileConfluenceSpace, ...] | None = None

    @field_validator("spaces", mode="before")  # type: ignore[untyped-decorator]
    @classmethod
    def _coerce_spaces(cls, value: object) -> object:
        return _coerce_array(value, label="confluence.spaces")

    @field_validator("base_url")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(ord(ch) < 32 or ch.isspace() for ch in value):
            raise ValueError("base_url must not contain whitespace or control characters")
        validated = cast("str | None", ConfluenceSettings.validate_base_url(value))
        if validated is None:
            return None
        parsed = urlsplit(validated)
        if not parsed.hostname:
            raise ValueError("base_url must include a valid hostname")
        return validated

    @field_validator("credential_target")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_credential_target(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return cast("str | None", ConfluenceSettings.validate_credential_target(value))

    @field_validator("spaces")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_unique_spaces(
        cls,
        value: tuple[ProfileConfluenceSpace, ...] | None,
    ) -> tuple[ProfileConfluenceSpace, ...] | None:
        if value is None:
            return None
        keys = [item.space_key.casefold() for item in value]
        targets = [item.target.casefold() for item in value]
        if len(keys) != len(set(keys)):
            raise ValueError("confluence.spaces must not contain duplicate space_key values")
        if len(targets) != len(set(targets)):
            raise ValueError("confluence.spaces must not contain duplicate target values")
        return value


class TeamProfile(BaseModel):  # type: ignore[misc]
    """Validated non-secret shareable team profile (`cortex-profile.toml`)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1] = PROFILE_SCHEMA_VERSION
    name: str | None = None
    description: str | None = None
    knowledge_base: ProfileKnowledgeBase | None = None
    server: ProfileServer | None = None
    confluence: ProfileConfluence | None = None

    @field_validator("name", "description")  # type: ignore[untyped-decorator]
    @classmethod
    def _check_text_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or any(ord(ch) < 32 for ch in cleaned):
            raise ValueError("profile text metadata must be a non-empty printable string")
        return cleaned


def load_profile(path: Path) -> TeamProfile:
    """Read, size-check, parse, and strictly validate a team profile TOML file."""
    target = Path(path)
    if not target.exists():
        raise ProfileError(f"Profile file not found: '{target}'.")
    if target.is_dir():
        raise ProfileError(f"Profile path must be a file, not a directory: '{target}'.")
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise ProfileError(f"Could not inspect profile file '{target}': {exc}") from exc
    if size > MAX_PROFILE_FILE_BYTES:
        raise ProfileError(
            f"Profile file '{target}' exceeds maximum size of {MAX_PROFILE_FILE_BYTES} bytes."
        )
    try:
        raw_bytes = target.read_bytes()
        parsed = tomllib.loads(raw_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ProfileError(f"Could not parse profile TOML '{target}': {exc}") from exc
    if not isinstance(parsed, dict):
        raise ProfileError(f"Profile TOML root must be a table: '{target}'.")
    try:
        return cast("TeamProfile", TeamProfile.model_validate(parsed))
    except ValidationError as exc:
        raise ProfileError(f"Invalid profile schema in '{target}': {exc}") from exc


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_str_array(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(_toml_str(item) for item in sorted(values)) + "]"


def render_profile_toml(profile: TeamProfile) -> bytes:
    """Serialize a validated TeamProfile to canonical UTF-8 TOML with LF line endings."""
    lines = [f"schema_version = {profile.schema_version}"]
    if profile.name is not None:
        lines.append(f"name = {_toml_str(profile.name)}")
    if profile.description is not None:
        lines.append(f"description = {_toml_str(profile.description)}")

    if profile.knowledge_base is not None:
        kb = profile.knowledge_base
        kb_lines: list[str] = []
        if kb.index_whole_folder is not None:
            val = "true" if kb.index_whole_folder else "false"
            kb_lines.append(f"index_whole_folder = {val}")
        if kb.included_sections is not None:
            kb_lines.append(f"included_sections = {_toml_str_array(kb.included_sections)}")
        if kb.excluded_dirs is not None:
            kb_lines.append(f"excluded_dirs = {_toml_str_array(kb.excluded_dirs)}")
        if kb.exclude_files is not None:
            kb_lines.append(f"exclude_files = {_toml_str_array(kb.exclude_files)}")
        if kb_lines:
            lines.extend(["", "[knowledge_base]", *kb_lines])

    if profile.server is not None:
        srv_lines: list[str] = []
        if profile.server.mode is not None:
            srv_lines.append(f"mode = {_toml_str(profile.server.mode)}")
        if profile.server.idle_timeout_seconds is not None:
            srv_lines.append(f"idle_timeout_seconds = {profile.server.idle_timeout_seconds}")
        if srv_lines:
            lines.extend(["", "[server]", *srv_lines])

    if profile.confluence is not None:
        cf = profile.confluence
        cf_lines: list[str] = []
        if cf.base_url is not None:
            cf_lines.append(f"base_url = {_toml_str(cf.base_url)}")
        if cf.credential_target is not None:
            cf_lines.append(f"credential_target = {_toml_str(cf.credential_target)}")
        if cf_lines or cf.spaces is not None:
            lines.extend(["", "[confluence]", *cf_lines])
        if cf.spaces is not None:
            for space in cf.spaces:
                lines.extend(
                    [
                        "",
                        "[[confluence.spaces]]",
                        f"space_key = {_toml_str(space.space_key)}",
                        f"target = {_toml_str(space.target)}",
                        f"classification = {_toml_str(space.classification)}",
                        f"selection = {_toml_str(space.selection)}",
                    ]
                )
                if space.pages is not None:
                    lines.append(f"pages = {_toml_str_array(space.pages)}")

    return ("\n".join(lines) + "\n").encode("utf-8")


__all__ = [
    "MAX_PROFILE_FILE_BYTES",
    "PROFILE_SCHEMA_VERSION",
    "ProfileConfluence",
    "ProfileConfluenceSpace",
    "ProfileError",
    "ProfileKnowledgeBase",
    "ProfileServer",
    "TeamProfile",
    "load_profile",
    "render_profile_toml",
]
