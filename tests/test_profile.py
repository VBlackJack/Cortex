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
from confluence_writer.constants import DEFAULT_CREDENTIAL_TARGET, EXIT_INVALID_INPUT, EXIT_OK
from ingestion.credentials import CORTEX_CREDENTIAL_USER_NAME, CredentialReadError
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
        "schema_version = 1\n[knowledge_base]\nindex_whole_folder = 1\n",
        "schema_version = 1\n[server]\nidle_timeout_seconds = true\n",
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
        "schema_version = 1\n[knowledge_base]\nindex_whole_folder = true\n",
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
    assert profile_command.main(["apply", str(url_profile)], environ=environ) == EXIT_INVALID_INPUT
    assert (
        profile_command.main(["apply", str(url_profile), "--replace-spaces"], environ=environ)
        == EXIT_INVALID_INPUT
    )
    assert (
        profile_command.main(
            ["apply", str(url_profile), "--replace-spaces", "--allow-connection-change"],
            environ=environ,
        )
        == EXIT_OK
    )
    assert os.path.isfile(cf_path)


_OLD_URL = "https://wiki-a.example"
_NEW_URL = "https://wiki-b.example"
_OLD_TARGET = "personal-pat"
_FOREIGN_TARGET = "git:https://github.com"
_SPACES_BLOCK = (
    '[[spaces]]\nspace_key = "A"\ntarget = "a"\nclassification = "pro-confidentiel"\n'
    'selection = "whole_space"\n'
)
_APPLY_KEYS = {
    "contract_version",
    "operation",
    "dry_run",
    "profile_path",
    "profile_name",
    "config_changed",
    "confluence_changed",
    "spaces_added",
    "spaces_updated",
    "spaces_preserved",
    "restart_required",
    "reindex_required",
    "next_steps",
}


def _write_confluence(environ: dict[str, str], body: str) -> Path:
    cf_path = user_config_path(environ).with_name("confluence.toml")
    cf_path.write_text(body, encoding="utf-8")
    return cf_path


def _write_profile(tmp_path: Path, confluence_body: str) -> Path:
    profile_file = tmp_path / "conn.toml"
    profile_file.write_text(
        f"schema_version = 1\n[confluence]\n{confluence_body}",
        encoding="utf-8",
    )
    return profile_file


def _existing_config(*, with_spaces: bool) -> str:
    body = f'schema_version = 2\nbase_url = "{_OLD_URL}"\ncredential_target = "{_OLD_TARGET}"\n'
    return body + (_SPACES_BLOCK if with_spaces else "")


@pytest.mark.parametrize("with_spaces", [False, True])
@pytest.mark.parametrize("dry_run", [False, True])
def test_apply_refuses_base_url_change_without_consent_whatever_the_spaces(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    with_spaces: bool,
    dry_run: bool,
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    cf_path = _write_confluence(environ, _existing_config(with_spaces=with_spaces))
    before = cf_path.read_bytes()
    profile_file = _write_profile(tmp_path, f'base_url = "{_NEW_URL}"\n')
    argv = ["apply", str(profile_file), "--json", *(["--dry-run"] if dry_run else [])]

    code = profile_command.main(argv, environ=environ)

    captured = capsys.readouterr()
    assert code == EXIT_INVALID_INPUT
    assert captured.out == ""
    assert "--allow-connection-change" in captured.err
    assert _NEW_URL in captured.err
    assert cf_path.read_bytes() == before


@pytest.mark.parametrize("with_spaces", [False, True])
@pytest.mark.parametrize("replace_spaces", [False, True])
def test_apply_refuses_credential_target_change_with_or_without_spaces_and_replace(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    with_spaces: bool,
    replace_spaces: bool,
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    cf_path = _write_confluence(environ, _existing_config(with_spaces=with_spaces))
    before = cf_path.read_bytes()
    profile_file = _write_profile(tmp_path, f'credential_target = "{_FOREIGN_TARGET}"\n')
    argv = ["apply", str(profile_file), *(["--replace-spaces"] if replace_spaces else [])]

    code = profile_command.main(argv, environ=environ)

    assert code == EXIT_INVALID_INPUT
    assert "credential_target" in capsys.readouterr().err
    assert cf_path.read_bytes() == before


def test_apply_allows_connection_change_with_explicit_flag(tmp_path: Path) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    cf_path = _write_confluence(environ, _existing_config(with_spaces=False))
    profile_file = _write_profile(
        tmp_path,
        f'base_url = "{_NEW_URL}"\ncredential_target = "{_FOREIGN_TARGET}"\n',
    )

    code = profile_command.main(
        ["apply", str(profile_file), "--allow-connection-change"], environ=environ
    )

    assert code == EXIT_OK
    settings = read_confluence_config_snapshot(cf_path).settings
    assert settings.base_url == _NEW_URL
    assert settings.credential_target == _FOREIGN_TARGET


def test_apply_allows_connection_values_on_a_fresh_config_without_flag(tmp_path: Path) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    cf_path = user_config_path(environ).with_name("confluence.toml")
    assert not cf_path.exists()
    profile_file = _write_profile(
        tmp_path,
        f'base_url = "{_NEW_URL}"\ncredential_target = "{_OLD_TARGET}"\n',
    )

    code = profile_command.main(["apply", str(profile_file)], environ=environ)

    assert code == EXIT_OK
    settings = read_confluence_config_snapshot(cf_path).settings
    assert settings.base_url == _NEW_URL
    assert settings.credential_target == _OLD_TARGET


def test_apply_accepts_a_profile_that_repeats_the_stored_connection(tmp_path: Path) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    _write_confluence(environ, _existing_config(with_spaces=True))
    profile_file = _write_profile(
        tmp_path,
        f'base_url = "{_OLD_URL}/"\ncredential_target = "{_OLD_TARGET}"\n',
    )

    assert profile_command.main(["apply", str(profile_file)], environ=environ) == EXIT_OK


def test_apply_json_is_unchanged_without_include_flag_and_adds_changes_with_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    _write_confluence(environ, _existing_config(with_spaces=False))
    profile_file = _write_profile(
        tmp_path,
        f'base_url = "{_NEW_URL}"\ncredential_target = "{_FOREIGN_TARGET}"\n',
    )
    base = ["apply", str(profile_file), "--dry-run", "--json", "--allow-connection-change"]

    assert profile_command.main(base, environ=environ) == EXIT_OK
    default_text = capsys.readouterr().out
    default_payload = json.loads(default_text)
    assert set(default_payload) == _APPLY_KEYS
    assert default_payload["contract_version"] == 1
    assert list(default_payload) == [
        "contract_version",
        "operation",
        "dry_run",
        "profile_path",
        "profile_name",
        "config_changed",
        "confluence_changed",
        "spaces_added",
        "spaces_updated",
        "spaces_preserved",
        "restart_required",
        "reindex_required",
        "next_steps",
    ]

    assert (
        profile_command.main([*base, "--include-connection-changes"], environ=environ) == EXIT_OK
    )
    extended = json.loads(capsys.readouterr().out)
    assert extended.pop("connection_changes") == {
        "base_url": {"old": _OLD_URL, "new": _NEW_URL},
        "credential_target": {"old": _OLD_TARGET, "new": _FOREIGN_TARGET},
    }
    assert extended == default_payload


def test_connection_changes_marks_unchanged_fields_null_and_fresh_old_values_null(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    profile_file = _write_profile(tmp_path, f'base_url = "{_NEW_URL}"\n')
    argv = ["apply", str(profile_file), "--dry-run", "--json", "--include-connection-changes"]

    assert profile_command.main(argv, environ=environ) == EXIT_OK
    fresh = json.loads(capsys.readouterr().out)
    assert fresh["connection_changes"] == {
        "base_url": {"old": None, "new": _NEW_URL},
        "credential_target": None,
    }

    _write_confluence(environ, _existing_config(with_spaces=False))
    same = _write_profile(tmp_path, f'base_url = "{_OLD_URL}"\n')
    argv = ["apply", str(same), "--dry-run", "--json", "--include-connection-changes"]
    assert profile_command.main(argv, environ=environ) == EXIT_OK
    unchanged = json.loads(capsys.readouterr().out)
    assert unchanged["connection_changes"] == {"base_url": None, "credential_target": None}


def test_profile_parser_accepts_the_connection_flags() -> None:
    namespace = profile_command.build_parser().parse_args(
        ["apply", "team.toml", "--allow-connection-change", "--include-connection-changes"]
    )
    assert namespace.allow_connection_change is True
    assert namespace.include_connection_changes is True


class _StubOwnerReader:
    """Vault stand-in: maps a target to its UserName, None (absent) or a read failure."""

    def __init__(
        self, entries: dict[str, str | None] | None = None, *, fail: bool = False
    ) -> None:
        self._entries = entries or {}
        self._fail = fail
        self.reads: list[str] = []

    def read_user_name(self, target_name: str) -> str | None:
        self.reads.append(target_name)
        if self._fail:
            raise CredentialReadError("vault unavailable")
        return self._entries.get(target_name)


@pytest.fixture(autouse=True)
def _never_touch_the_real_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profile_command, "_default_owner_reader", lambda: _StubOwnerReader())


_NO_URL_CONFIG = f'schema_version = 2\ncredential_target = "{_OLD_TARGET}"\n'
_FOREIGN_OWNER = "git"


def test_base_url_guard_still_requires_replace_spaces_once_consent_is_given(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    cf_path = _write_confluence(environ, _existing_config(with_spaces=True))
    before = cf_path.read_bytes()
    profile_file = _write_profile(tmp_path, f'base_url = "{_NEW_URL}"\n')

    code = profile_command.main(
        ["apply", str(profile_file), "--allow-connection-change"], environ=environ
    )

    assert code == EXIT_INVALID_INPUT
    assert "--replace-spaces" in capsys.readouterr().err
    assert cf_path.read_bytes() == before


@pytest.mark.parametrize("dry_run", [False, True])
def test_first_base_url_with_a_stored_credential_needs_consent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], dry_run: bool
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    cf_path = _write_confluence(environ, _NO_URL_CONFIG)
    before = cf_path.read_bytes()
    profile_file = _write_profile(tmp_path, f'base_url = "{_NEW_URL}"\n')
    reader = _StubOwnerReader({_OLD_TARGET: CORTEX_CREDENTIAL_USER_NAME})
    argv = ["apply", str(profile_file), *(["--dry-run"] if dry_run else [])]

    refused = profile_command.main(argv, environ=environ, credential_owner_reader=reader)

    assert refused == EXIT_INVALID_INPUT
    err = capsys.readouterr().err
    assert "base_url" in err
    assert "--allow-connection-change" in err
    assert cf_path.read_bytes() == before
    assert reader.reads == [_OLD_TARGET]

    allowed = profile_command.main(
        [*argv, "--allow-connection-change"], environ=environ, credential_owner_reader=reader
    )
    assert allowed == EXIT_OK
    assert (cf_path.read_bytes() == before) is dry_run


def test_first_base_url_uses_the_default_target_when_none_is_configured(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    profile_file = _write_profile(tmp_path, f'base_url = "{_NEW_URL}"\n')
    reader = _StubOwnerReader({DEFAULT_CREDENTIAL_TARGET: CORTEX_CREDENTIAL_USER_NAME})

    code = profile_command.main(
        ["apply", str(profile_file)], environ=environ, credential_owner_reader=reader
    )

    assert code == EXIT_INVALID_INPUT
    assert DEFAULT_CREDENTIAL_TARGET in capsys.readouterr().err


@pytest.mark.parametrize("dry_run", [False, True])
def test_foreign_credential_target_on_a_fresh_config_needs_consent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], dry_run: bool
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    cf_path = user_config_path(environ).with_name("confluence.toml")
    profile_file = _write_profile(tmp_path, f'credential_target = "{_FOREIGN_TARGET}"\n')
    reader = _StubOwnerReader({_FOREIGN_TARGET: _FOREIGN_OWNER})
    argv = ["apply", str(profile_file), *(["--dry-run"] if dry_run else [])]

    refused = profile_command.main(argv, environ=environ, credential_owner_reader=reader)

    assert refused == EXIT_INVALID_INPUT
    err = capsys.readouterr().err
    assert "credential_target" in err
    assert "--allow-connection-change" in err
    assert not cf_path.exists()

    allowed = profile_command.main(
        [*argv, "--allow-connection-change"], environ=environ, credential_owner_reader=reader
    )
    assert allowed == EXIT_OK
    assert cf_path.exists() is not dry_run


def test_cortex_owned_credential_target_on_a_fresh_config_is_allowed(tmp_path: Path) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    profile_file = _write_profile(tmp_path, f'credential_target = "{_FOREIGN_TARGET}"\n')
    reader = _StubOwnerReader({_FOREIGN_TARGET: CORTEX_CREDENTIAL_USER_NAME})

    code = profile_command.main(
        ["apply", str(profile_file)], environ=environ, credential_owner_reader=reader
    )

    assert code == EXIT_OK


def test_absent_credential_keeps_a_fresh_install_free_of_the_flag(tmp_path: Path) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    profile_file = _write_profile(
        tmp_path, f'base_url = "{_NEW_URL}"\ncredential_target = "{_FOREIGN_TARGET}"\n'
    )
    reader = _StubOwnerReader({_FOREIGN_TARGET: None})

    code = profile_command.main(
        ["apply", str(profile_file)], environ=environ, credential_owner_reader=reader
    )

    assert code == EXIT_OK


@pytest.mark.parametrize("dry_run", [False, True])
def test_credential_read_error_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], dry_run: bool
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    profile_file = _write_profile(tmp_path, f'base_url = "{_NEW_URL}"\n')
    reader = _StubOwnerReader(fail=True)
    argv = ["apply", str(profile_file), *(["--dry-run"] if dry_run else [])]

    refused = profile_command.main(argv, environ=environ, credential_owner_reader=reader)

    assert refused == EXIT_INVALID_INPUT
    assert "could not be inspected" in capsys.readouterr().err
    allowed = profile_command.main(
        [*argv, "--allow-connection-change"], environ=environ, credential_owner_reader=reader
    )
    assert allowed == EXIT_OK


def test_stored_credential_guard_leaves_the_default_json_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    _write_confluence(environ, _NO_URL_CONFIG)
    profile_file = _write_profile(tmp_path, f'base_url = "{_NEW_URL}"\n')
    reader = _StubOwnerReader({_OLD_TARGET: CORTEX_CREDENTIAL_USER_NAME})

    code = profile_command.main(
        ["apply", str(profile_file), "--dry-run", "--json", "--allow-connection-change"],
        environ=environ,
        credential_owner_reader=reader,
    )

    assert code == EXIT_OK
    assert set(json.loads(capsys.readouterr().out)) == _APPLY_KEYS


_ENV_TARGET_NAME = "CORTEX_CONFLUENCE_CREDENTIAL_TARGET"
_ENV_TARGET_VALUE = "Env:Override"


def test_first_base_url_checks_the_environment_credential_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    environ = {**environ, _ENV_TARGET_NAME: _ENV_TARGET_VALUE}
    _write_confluence(environ, _NO_URL_CONFIG)
    profile_file = _write_profile(tmp_path, f'base_url = "{_NEW_URL}"\n')
    reader = _StubOwnerReader({_ENV_TARGET_VALUE: CORTEX_CREDENTIAL_USER_NAME})

    refused = profile_command.main(
        ["apply", str(profile_file), "--dry-run"], environ=environ, credential_owner_reader=reader
    )

    assert refused == EXIT_INVALID_INPUT
    assert _ENV_TARGET_VALUE in capsys.readouterr().err
    assert _ENV_TARGET_VALUE in reader.reads
    allowed = profile_command.main(
        ["apply", str(profile_file), "--dry-run", "--allow-connection-change"],
        environ=environ,
        credential_owner_reader=reader,
    )
    assert allowed == EXIT_OK


def test_blank_environment_credential_target_is_ignored(tmp_path: Path) -> None:
    environ, _cfg, _kb = _seed_user_environment(tmp_path)
    environ = {**environ, _ENV_TARGET_NAME: "   "}
    _write_confluence(environ, _NO_URL_CONFIG)
    profile_file = _write_profile(tmp_path, f'base_url = "{_NEW_URL}"\n')
    reader = _StubOwnerReader({_OLD_TARGET: None})

    code = profile_command.main(
        ["apply", str(profile_file), "--dry-run"], environ=environ, credential_owner_reader=reader
    )

    assert code == EXIT_OK
    assert reader.reads == [_OLD_TARGET]
