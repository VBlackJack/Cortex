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
"""Tests for shareable non-secret team profiles and CLI operations."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

import profile_command
from confluence_writer.config import ConfluenceSettings
from confluence_writer.config_mutation import (
    read_confluence_config_snapshot,
    render_confluence_settings,
)
from confluence_writer.constants import EXIT_INVALID_INPUT, EXIT_OK
from profile_contract import MAX_PROFILE_FILE_BYTES, ProfileError, load_profile
from user_config import user_config_path
from user_config_mutation import read_user_config_snapshot


def _seed_user_environment(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    app_data = tmp_path / "roaming"
    local_app_data = tmp_path / "local"
    kb_path = tmp_path / "kb"
    kb_path.mkdir(parents=True)
    cfg_dir = app_data / "Cortex"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "config.toml"
    cfg_path.write_text(
        f'schema_version = 1\nkb_path = "{kb_path.as_posix()}"\n',
        encoding="utf-8",
    )
    environ = {
        "APPDATA": str(app_data),
        "LOCALAPPDATA": str(local_app_data),
    }
    return environ, cfg_path, kb_path


@pytest.mark.parametrize(
    "bad_toml",
    [
        'schema_version = 1\nkb_path = "C:/docs"\n',
        'schema_version = 1\n[confluence]\npat = "secret"\n',
        'schema_version = 1\n[confluence]\nauth_expires_at = "2027-01-01T00:00:00Z"\n',
        'schema_version = 1\n[knowledge_base]\nincluded_sections = ["../../Windows"]\n',
        'schema_version = 1\n[knowledge_base]\nindex_whole_folder = 1\n',
        'schema_version = 1\n[server]\nidle_timeout_seconds = true\n',
        'schema_version = 1\n[confluence]\nbase_url = "http://wiki.corp.local"\n',
        (
            'schema_version = 1\n[confluence]\nbase_url = "https://wiki.corp.local"\n'
            '[[confluence.spaces]]\nspace_key = "RUN"\ntarget = "../escape"\n'
            'classification = "pro-confidentiel"\n'
        ),
        (
            'schema_version = 1\n[confluence]\nbase_url = "https://wiki.corp.local"\n'
            '[[confluence.spaces]]\nspace_key = "RUN"\ntarget = "run"\n'
            'classification = "pro-confidentiel"\nselection = "subtree"\npages = []\n'
        ),
    ],
)
def test_profile_rejects_secrets_paths_coercion_and_traversal(
    tmp_path: Path,
    bad_toml: str,
) -> None:
    profile_file = tmp_path / "bad.toml"
    profile_file.write_text(bad_toml, encoding="utf-8")

    with pytest.raises(ProfileError):
        load_profile(profile_file)


def test_profile_rejects_oversized_file(tmp_path: Path) -> None:
    oversized = tmp_path / "huge.toml"
    oversized.write_bytes(b"#" * (MAX_PROFILE_FILE_BYTES + 1))

    with pytest.raises(ProfileError, match="maximum size"):
        load_profile(oversized)


def test_validate_emits_valid_json_report(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    profile_file = tmp_path / "team.toml"
    profile_file.write_text(
        """
schema_version = 1
name = "Runbooks Team"

[knowledge_base]
index_whole_folder = false
included_sections = ["knowledge", "runbooks"]

[server]
mode = "shared"
idle_timeout_seconds = 900

[confluence]
base_url = "https://wiki.company.example"

[[confluence.spaces]]
space_key = "RUN"
target = "run"
classification = "pro-confidentiel"
selection = "whole_space"
""",
        encoding="utf-8",
    )

    code = profile_command.main(["validate", str(profile_file), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == EXIT_OK
    assert payload["valid"] is True
    assert payload["sections_count"] == 2
    assert payload["confluence_spaces_count"] == 1


def test_export_drops_secrets_local_paths_and_warns_on_section_roots(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ, cfg_path, kb_path = _seed_user_environment(tmp_path)
    extra_mount = tmp_path / "mounted_ops"
    extra_mount.mkdir()
    cfg_path.write_text(
        f'schema_version = 1\nkb_path = "{kb_path.as_posix()}"\n'
        f'index_whole_folder = false\nincluded_sections = ["knowledge", "ops"]\n'
        f'[section_roots]\nops = "{extra_mount.as_posix()}"\n',
        encoding="utf-8",
    )
    cf_path = user_config_path(environ).with_name("confluence.toml")
    cf_settings = ConfluenceSettings(
        schema_version=1,
        base_url="https://wiki.company.example",
        credential_target="cortex-team-pat",
        auth_expires_at=datetime(2027, 6, 1, tzinfo=UTC),
        spaces=(),
    )
    cf_path.write_bytes(render_confluence_settings(cf_settings))
    environ["CORTEX_KB_PATH"] = str(tmp_path / "env_override_ignored")
    out_file = tmp_path / "exported.toml"

    code = profile_command.main(
        ["export", "--output", str(out_file), "--name", "CPDC", "--json"],
        environ=environ,
    )
    payload = json.loads(capsys.readouterr().out)
    exported = out_file.read_text(encoding="utf-8")

    assert code == EXIT_OK
    assert payload["warnings"]
    assert "kb_path" not in exported
    assert "section_roots" not in exported
    assert "auth_expires_at" not in exported
    assert "env_override_ignored" not in exported
    load_profile(out_file)


def test_apply_merges_confluence_spaces_preserves_personal_fields_and_dry_run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ, cfg_path, _kb_path = _seed_user_environment(tmp_path)
    cf_path = user_config_path(environ).with_name("confluence.toml")
    cf_path.write_text(
        'schema_version = 1\nbase_url = "https://wiki.company.example"\n'
        'credential_target = "personal-pat"\n'
        'auth_expires_at = "2027-05-01T00:00:00+00:00"\n'
        '\n[[spaces]]\nspace_key = "OLD"\ntarget = "old"\nclassification = "pro-confidentiel"\n'
        '\n[[spaces]]\nspace_key = "RUN"\ntarget = "run"\nclassification = "perso-non-sensible"\n',
        encoding="utf-8",
    )
    profile_file = tmp_path / "team.toml"
    profile_file.write_text(
        """
schema_version = 1
name = "ATLAS Run"

[knowledge_base]
index_whole_folder = false
included_sections = ["knowledge", "runbooks"]

[server]
mode = "shared"

[confluence]
base_url = "https://wiki.company.example"

[[confluence.spaces]]
space_key = "run"
target = "run"
classification = "pro-confidentiel"
selection = "subtree"
pages = ["12345"]

[[confluence.spaces]]
space_key = "BUILD"
target = "build"
classification = "pro-confidentiel"
selection = "whole_space"
""",
        encoding="utf-8",
    )

    dry_code = profile_command.main(
        ["apply", str(profile_file), "--dry-run", "--json"],
        environ=environ,
    )
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_code == EXIT_OK
    assert dry_payload["dry_run"] is True
    assert dry_payload["spaces_added"] == 1
    assert dry_payload["spaces_updated"] == 1
    assert dry_payload["spaces_preserved"] == 1
    assert read_confluence_config_snapshot(cf_path).settings.schema_version == 1

    apply_code = profile_command.main(
        ["apply", str(profile_file), "--json"],
        environ=environ,
    )
    apply_payload = json.loads(capsys.readouterr().out)
    assert apply_code == EXIT_OK
    assert apply_payload["config_changed"] is True
    assert apply_payload["confluence_changed"] is True

    user_cfg = read_user_config_snapshot(cfg_path, environ=environ).config
    assert user_cfg is not None
    assert user_cfg.server_mode == "shared"
    assert user_cfg.included_sections == frozenset({"knowledge", "runbooks"})

    cf_cfg = read_confluence_config_snapshot(cf_path).settings
    assert cf_cfg.schema_version == 3
    assert cf_cfg.credential_target == "personal-pat"
    assert cf_cfg.auth_expires_at is not None
    assert [s.space_key for s in cf_cfg.spaces] == ["OLD", "run", "BUILD"]


def test_apply_refuses_base_url_switch_and_section_root_conflicts(
    tmp_path: Path,
) -> None:
    environ, cfg_path, kb_path = _seed_user_environment(tmp_path)
    extra_mount = tmp_path / "mounted"
    extra_mount.mkdir()
    cfg_path.write_text(
        f'schema_version = 1\nkb_path = "{kb_path.as_posix()}"\n'
        f'index_whole_folder = false\nincluded_sections = ["knowledge", "mounted"]\n'
        f'[section_roots]\nmounted = "{extra_mount.as_posix()}"\n',
        encoding="utf-8",
    )
    cf_path = user_config_path(environ).with_name("confluence.toml")
    cf_path.write_text(
        'schema_version = 2\nbase_url = "https://wiki-a.example"\n'
        '[[spaces]]\nspace_key = "A"\ntarget = "a"\nclassification = "pro-confidentiel"\n'
        'selection = "whole_space"\n',
        encoding="utf-8",
    )

    conflict_profile = tmp_path / "conflict.toml"
    conflict_profile.write_text(
        'schema_version = 1\n[knowledge_base]\nindex_whole_folder = true\n',
        encoding="utf-8",
    )
    assert (
        profile_command.main(["apply", str(conflict_profile)], environ=environ)
        == EXIT_INVALID_INPUT
    )

    url_profile = tmp_path / "switch.toml"
    url_profile.write_text(
        'schema_version = 1\n[confluence]\nbase_url = "https://wiki-b.example"\n'
        '[[confluence.spaces]]\nspace_key = "B"\ntarget = "b"\n'
        'classification = "pro-confidentiel"\nselection = "whole_space"\n',
        encoding="utf-8",
    )
    assert (
        profile_command.main(["apply", str(url_profile)], environ=environ)
        == EXIT_INVALID_INPUT
    )
    assert profile_command.main(
        ["apply", str(url_profile), "--replace-spaces"],
        environ=environ,
    ) == EXIT_OK
    assert os.path.isfile(cf_path)
