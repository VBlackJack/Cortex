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
"""Confluence CLI secret-boundary, config precedence, and root routing tests."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import cli
import confluence_writer.cli as confluence_cli
import confluence_writer.config as confluence_config
import confluence_writer.writer as confluence_writer_module
from confluence_writer.config import ConfluenceConfigError, load_confluence_settings
from confluence_writer.config_mutation import read_confluence_config_snapshot
from confluence_writer.constants import EXIT_NOT_DUE
from ingestion.credentials import SecretValue
from ingestion.engine import GenerationEngine
from ingestion.models import CollectedDocument, GenerationAttempt
from ingestion.storage import IngestionStorage

_FAKE_SECRET = "fixture-only-fake-secret-confluence-cli-47bf"


@pytest.fixture(autouse=True)
def restore_cortex_logger() -> Iterator[None]:
    """Prevent CLI logging handlers from leaking across the existing suite."""
    target = logging.getLogger("cortex")
    previous_level = target.level
    previous_propagate = target.propagate
    previous_handlers = list(target.handlers)
    try:
        yield
    finally:
        for handler in list(target.handlers):
            if handler not in previous_handlers:
                target.removeHandler(handler)
                handler.close()
        target.setLevel(previous_level)
        target.propagate = previous_propagate


class FakeCredentialWriter:
    """Record only target and redacted representation from the CLI prompt."""

    def __init__(self) -> None:
        self.target: str | None = None
        self.secret_repr: str | None = None

    def write(self, target_name: str, secret: SecretValue) -> None:
        self.target = target_name
        self.secret_repr = repr(secret)


def test_config_uses_environment_over_toml_over_defaults(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 1\n"
        'base_url = "https://toml.example.test"\n'
        "max_attachment_size_mb = 40\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n',
        encoding="utf-8",
    )

    settings = load_confluence_settings(
        path=config_path,
        environ={
            "CORTEX_CONFLUENCE_BASE_URL": "https://env.example.test",
            "CORTEX_CONFLUENCE_MAX_ATTACHMENT_SIZE_MB": "60",
        },
    )

    assert settings.base_url == "https://env.example.test"
    assert settings.max_attachment_size_mb == 60
    assert settings.failure_threshold == 0.10
    assert settings.spaces[0].space_key == "DOC"

    with pytest.raises(ConfluenceConfigError, match="CORTEX_CONFLUENCE_PAT"):
        load_confluence_settings(
            path=tmp_path / "absent.toml",
            environ={"CORTEX_CONFLUENCE_PAT": _FAKE_SECRET},
        )


def test_frozen_install_defaults_to_the_embedded_console(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = tmp_path / "cortex.exe"
    executable.write_bytes(b"MZ")
    monkeypatch.setattr(confluence_config.sys, "frozen", True, raising=False)
    monkeypatch.setattr(confluence_config.sys, "executable", str(executable))

    settings = load_confluence_settings(path=tmp_path / "absent.toml", environ={})

    assert settings.console_path == (tmp_path / "Converters" / "ConfluenceRAGBuilder.Console.exe")


def test_v1_config_loads_as_whole_space_without_rewriting(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 1\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n',
        encoding="utf-8",
    )
    before = config_path.read_bytes()

    settings = load_confluence_settings(path=config_path, environ={})

    assert settings.schema_version == 1
    assert settings.spaces[0].effective_selection == "whole_space"
    assert settings.spaces[0].pages is None
    assert config_path.read_bytes() == before


def test_v2_requires_explicit_selection_for_every_space(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 2\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfluenceConfigError, match="requires selection for every space"):
        load_confluence_settings(path=config_path, environ={})


def test_v2_whole_space_rejects_present_pages_table(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 2\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n'
        'selection = "whole_space"\n'
        "pages = []\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfluenceConfigError, match="must not include a pages table"):
        load_confluence_settings(path=config_path, environ={})


def test_v3_subtree_keeps_its_roots_as_selected_page_ids(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 3\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n'
        'selection = "subtree"\n'
        "[[spaces.pages]]\n"
        'page_id = "1001"\n'
        "[[spaces.pages]]\n"
        'page_id = "1002"\n',
        encoding="utf-8",
    )

    settings = load_confluence_settings(path=config_path, environ={})

    assert settings.schema_version == 3
    assert settings.spaces[0].effective_selection == "subtree"
    assert settings.spaces[0].selected_page_ids == ("1001", "1002")


def test_v2_rejects_the_subtree_selection_reserved_for_v3(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 2\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n'
        'selection = "subtree"\n'
        "[[spaces.pages]]\n"
        'page_id = "1001"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfluenceConfigError, match="requires schema_version=3"):
        load_confluence_settings(path=config_path, environ={})


def test_v3_subtree_accepts_an_empty_root_selection(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 3\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n'
        'selection = "subtree"\n'
        "pages = []\n",
        encoding="utf-8",
    )

    settings = load_confluence_settings(path=config_path, environ={})

    assert settings.spaces[0].effective_selection == "subtree"
    assert settings.spaces[0].selected_page_ids == ()


def test_v3_subtree_requires_an_explicit_pages_table(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 3\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n'
        'selection = "subtree"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfluenceConfigError, match="requires an explicit pages table"):
        load_confluence_settings(path=config_path, environ={})


def test_v2_pages_accepts_an_empty_selection(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 2\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n'
        'selection = "pages"\n'
        "pages = []\n",
        encoding="utf-8",
    )

    settings = load_confluence_settings(path=config_path, environ={})

    assert settings.spaces[0].effective_selection == "pages"
    assert settings.spaces[0].selected_page_ids == ()


@pytest.mark.parametrize("page_id", ["", "page-1001"])
def test_v2_pages_rejects_non_numeric_or_empty_page_ids(
    tmp_path: Path,
    page_id: str,
) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 2\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n'
        'selection = "pages"\n'
        "[[spaces.pages]]\n"
        f'page_id = "{page_id}"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfluenceConfigError, match="non-empty numeric string"):
        load_confluence_settings(path=config_path, environ={})


def test_v2_pages_rejects_duplicate_ids_within_one_space(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 2\n"
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n'
        'selection = "pages"\n'
        "[[spaces.pages]]\n"
        'page_id = "1001"\n'
        "[[spaces.pages]]\n"
        'page_id = "1001"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfluenceConfigError, match="duplicate page_id"):
        load_confluence_settings(path=config_path, environ={})


def test_store_credential_accepts_secret_only_from_getpass_and_redacts_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    writer = FakeCredentialWriter()
    monkeypatch.setattr(confluence_cli.getpass, "getpass", lambda _prompt: _FAKE_SECRET)
    monkeypatch.setattr(confluence_cli, "WindowsCredentialWriter", lambda: writer)

    # The settings of the computer would make the command ask for an expiry date.
    absent = tmp_path / "confluence.toml"
    exit_code = confluence_cli.main(["--config", str(absent), "store-credential"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert writer.target == "cortex-spike"
    assert writer.secret_repr == "SecretValue('[REDACTED]')"
    assert _FAKE_SECRET not in captured.out
    assert _FAKE_SECRET not in captured.err


def test_sync_stops_before_credentials_when_metadata_v2_is_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(
        "schema_version = 1\n"
        'base_url = "https://confluence.example.test"\n'
        'auth_expires_at = "2026-11-01T00:00:00+01:00"\n'
        'console_path = "fixture-console.exe"\n'
        "[[spaces]]\n"
        'space_key = "DOC"\n'
        'target = "knowledge/doc"\n'
        'classification = "perso-non-sensible"\n',
        encoding="utf-8",
    )
    ingestion_root = tmp_path / "ingestion"
    ingestion_config_path = tmp_path / "ingestion.toml"
    ingestion_config_path.write_text(
        f'schema_version = 1\ndata_root = "{ingestion_root.as_posix()}"\n',
        encoding="utf-8",
    )

    def unexpected_boundary_call(*_args: object, **_kwargs: object) -> None:
        pytest.fail("metadata gate crossed a credential or network boundary")

    monkeypatch.setattr(confluence_cli, "_rechunk_v2_ready", lambda: False)
    monkeypatch.setattr(confluence_cli, "WindowsCredentialReader", unexpected_boundary_call)
    monkeypatch.setattr(confluence_cli, "ConfluenceWriter", unexpected_boundary_call)

    exit_code = confluence_cli.main(
        [
            "--config",
            str(config_path),
            "--ingestion-config",
            str(ingestion_config_path),
            "sync",
            "--force",
        ]
    )

    assert exit_code == 1
    assert "metadata v2 rechunk is not deployed" in capsys.readouterr().err
    assert not ingestion_root.exists()


def test_root_cli_routes_confluence_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[str] = []

    def run(arguments: list[str]) -> int:
        received.extend(arguments)
        return 7

    monkeypatch.setattr(confluence_cli, "main", run)

    assert cli.main(["confluence", "store-credential"]) == 7
    assert received == ["store-credential"]


def test_catalog_refuses_unconfigured_space_before_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from confluence_writer.config import ConfluenceSettings

    monkeypatch.setattr(
        confluence_cli, "load_confluence_settings", lambda **_kwargs: ConfluenceSettings()
    )

    def unexpected() -> None:
        raise AssertionError("Credentials must not be read outside the allowlist")

    monkeypatch.setattr(confluence_cli, "WindowsCredentialReader", unexpected)
    assert confluence_cli.main(["catalog", "FOREIGN", "--json"]) == 8


def test_source_status_uses_local_publication_evidence_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    from types import SimpleNamespace

    from confluence_writer.config import ConfluenceSettings

    settings = ConfluenceSettings()
    health = SimpleNamespace(
        selection_fingerprint=settings.selection_fingerprint(), status=SimpleNamespace(value="ok")
    )
    storage = SimpleNamespace(
        load_health=lambda: health, current_generation_id=lambda: "generation"
    )
    monkeypatch.setattr(confluence_cli, "load_confluence_settings", lambda **_kwargs: settings)
    monkeypatch.setattr(confluence_cli, "load_ingestion_settings", lambda **_kwargs: None)
    monkeypatch.setattr(confluence_cli, "_storage", lambda _: storage)

    def unexpected() -> None:
        raise AssertionError("Status must not read credentials")

    monkeypatch.setattr(confluence_cli, "WindowsCredentialReader", unexpected)
    assert confluence_cli.main(["source-status", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["selection_current"] is True
    assert result["generation_id"] == "generation"
    health.selection_fingerprint = "different"
    assert confluence_cli.main(["source-status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["selection_current"] is False


_EXPIRY_CONFIG = (
    "schema_version = 2\n"
    'base_url = "https://confluence.example.test"\n'
    'auth_expires_at = "2020-01-01T00:00:00+00:00"\n'
    "[[spaces]]\n"
    'space_key = "DOC"\n'
    'target = "knowledge/doc"\n'
    'classification = "perso-non-sensible"\n'
    'selection = "whole_space"\n'
)


def _expiry_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, terminal: bool
) -> tuple[Path, FakeCredentialWriter]:
    path = tmp_path / "confluence.toml"
    path.write_text(_EXPIRY_CONFIG, encoding="utf-8")
    writer = FakeCredentialWriter()
    monkeypatch.setattr(confluence_cli.getpass, "getpass", lambda _prompt: _FAKE_SECRET)
    monkeypatch.setattr(confluence_cli, "WindowsCredentialWriter", lambda: writer)
    monkeypatch.setattr(confluence_cli.sys.stdin, "isatty", lambda: terminal)
    return path, writer


@pytest.mark.parametrize("typed", [False, True])
def test_store_credential_saves_the_end_of_the_day_in_local_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    typed: bool,
) -> None:
    path, writer = _expiry_setup(tmp_path, monkeypatch, terminal=typed)
    day = (datetime.now() + timedelta(days=30)).date()
    monkeypatch.setattr("builtins.input", lambda _prompt: day.isoformat())
    extra = [] if typed else ["--expires", day.isoformat()]

    code = confluence_cli.main(["--config", str(path), "store-credential", *extra])

    assert code == 0
    assert writer.target == "cortex-spike"
    saved = load_confluence_settings(path=path, environ={})
    expected = datetime(day.year, day.month, day.day, 23, 59, 59).astimezone()
    assert saved.auth_expires_at == expected
    assert saved.auth_expires_at is not None
    assert saved.auth_expires_at.utcoffset() == expected.utcoffset()
    assert [space.space_key for space in saved.spaces] == ["DOC"]
    assert "Next: cortex confluence sync --force" in capsys.readouterr().out


@pytest.mark.parametrize("value", ["2020-01-01", "next week", "20991231"])
def test_store_credential_refuses_a_bad_date_before_storing_the_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    path, writer = _expiry_setup(tmp_path, monkeypatch, terminal=False)
    before = path.read_bytes()

    code = confluence_cli.main(["--config", str(path), "store-credential", "--expires", value])

    assert code == 6
    assert writer.target is None
    assert path.read_bytes() == before
    assert "The token was not stored." in capsys.readouterr().err


def test_store_credential_without_terminal_says_the_date_did_not_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path, writer = _expiry_setup(tmp_path, monkeypatch, terminal=False)
    before = path.read_bytes()

    assert confluence_cli.main(["--config", str(path), "store-credential"]) == 0
    assert writer.target == "cortex-spike"
    assert path.read_bytes() == before
    assert "The expiry date did not change." in capsys.readouterr().out


def test_store_credential_tells_when_only_the_token_was_saved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path, writer = _expiry_setup(tmp_path, monkeypatch, terminal=False)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(confluence_cli, "write_confluence_config_cas", refuse)

    code = confluence_cli.main(
        ["--config", str(path), "store-credential", "--expires", "2099-12-31"]
    )

    assert code == 1
    assert writer.target == "cortex-spike"
    captured = capsys.readouterr()
    assert "the token is stored, but the expiry date was not saved" in captured.err
    assert _FAKE_SECRET not in captured.out + captured.err


def test_catalog_with_an_expired_token_says_so(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path, _writer = _expiry_setup(tmp_path, monkeypatch, terminal=False)

    assert confluence_cli.main(["--config", str(path), "catalog", "DOC", "--json"]) == 4
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "credential unavailable or expired" in captured.err


def _removal_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str
) -> tuple[list[str], IngestionStorage]:
    """Publish one page, then forbid every credential and network boundary."""
    data_root = tmp_path / "state"
    storage = IngestionStorage(data_root, "doc", 2)
    GenerationEngine(storage).run(
        GenerationAttempt(
            documents=(
                CollectedDocument(source_uid="1001", path="doc/1001.md", content=b"page\n"),
            ),
            remote_seen_source_uids=frozenset({"1001"}),
            enumeration_complete=True,
            enumeration_succeeded=True,
        )
    )
    config_path = tmp_path / "confluence.toml"
    config_path.write_text(config, encoding="utf-8")
    ingestion_config = tmp_path / "ingestion.toml"
    ingestion_config.write_text(
        f'schema_version = 1\ndata_root = "{data_root.as_posix()}"\n', encoding="utf-8"
    )

    class UnreadableCredentials:
        def read(self, _target_name: str) -> SecretValue:
            raise AssertionError("No credential may be read")

    def unexpected(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("No request may be sent")

    monkeypatch.setattr(confluence_cli, "_rechunk_v2_ready", lambda: True)
    monkeypatch.setattr(confluence_cli, "WindowsCredentialReader", UnreadableCredentials)
    monkeypatch.setattr(confluence_cli, "ConfluenceRestClient", unexpected)
    monkeypatch.setattr(confluence_writer_module, "ConfluenceRestClient", unexpected)
    arguments = [
        "--config",
        str(config_path),
        "--ingestion-config",
        str(ingestion_config),
        "sync",
    ]
    return arguments, storage


@pytest.mark.parametrize(
    "connection",
    [
        "",
        'base_url = "https://confluence.example.test"\n'
        'auth_expires_at = "2020-01-01T00:00:00+00:00"\n',
    ],
    ids=["no-connection-settings", "expired-token"],
)
def test_explicit_empty_allowlist_removes_the_pages_without_a_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    connection: str,
) -> None:
    arguments, storage = _removal_setup(
        tmp_path, monkeypatch, f"schema_version = 2\n{connection}spaces = []\n"
    )
    previous_id = storage.current_generation_id()

    assert confluence_cli.main(arguments) == 0

    assert storage.current_generation_id() != previous_id
    manifest = storage.load_current_manifest()
    assert manifest is not None
    assert manifest.documents == ()
    assert [item.source_uid for item in manifest.tombstones] == ["1001"]
    health = storage.load_health()
    assert health is not None
    assert health.selection_fingerprint == load_confluence_settings(
        path=Path(arguments[1]), environ={}
    ).selection_fingerprint()
    assert confluence_cli.main(arguments) == EXIT_NOT_DUE
    assert confluence_cli.main([*arguments, "--force"]) == 0


@pytest.mark.parametrize(
    "allowlist",
    ["schema_version = 2\n", "schema_version = 1\nspaces = []\n"],
    ids=["missing", "schema-1-empty"],
)
def test_an_incomplete_allowlist_is_refused_and_removes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    allowlist: str,
) -> None:
    arguments, storage = _removal_setup(
        tmp_path,
        monkeypatch,
        allowlist + 'base_url = "https://confluence.example.test"\n'
        'auth_expires_at = "2099-01-01T00:00:00+00:00"\n'
        'console_path = "fixture-console.exe"\n',
    )
    previous_id = storage.current_generation_id()

    assert confluence_cli.main([*arguments, "--force"]) == 6

    assert "spaces allowlist" in capsys.readouterr().err
    assert storage.current_generation_id() == previous_id


@pytest.mark.parametrize("typed", [False, True])
def test_store_credential_explains_a_date_too_far_away(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    typed: bool,
) -> None:
    path, writer = _expiry_setup(tmp_path, monkeypatch, terminal=typed)

    class FarAway(datetime):
        """Refuse the local time of a far day, as Windows does, on every system."""

        def astimezone(self, *_args: object) -> datetime:  # type: ignore[override]
            raise OSError(22, "Invalid argument")

    monkeypatch.setattr(confluence_cli, "datetime", FarAway)
    monkeypatch.setattr("builtins.input", lambda _prompt: "9999-12-31")
    if not typed:
        monkeypatch.setattr(
            confluence_cli.getpass, "getpass", lambda _prompt: pytest.fail("token asked")
        )
    extra = [] if typed else ["--expires", "9999-12-31"]

    code = confluence_cli.main(["--config", str(path), "store-credential", *extra])

    assert code == 6
    assert writer.target is None
    assert "9999-12-31 is too far in the future." in capsys.readouterr().err


def test_store_credential_without_a_settings_file_names_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, writer = _expiry_setup(tmp_path, monkeypatch, terminal=False)
    missing = tmp_path / "absent" / "confluence.toml"

    code = confluence_cli.main(["--config", str(missing), "store-credential"])

    assert code == 0
    assert writer.target is not None
    output = capsys.readouterr().out
    assert str(missing) in output
    assert "sync --force" not in output


def test_a_settings_file_with_a_byte_order_mark_is_accepted(tmp_path: Path) -> None:
    config_path = tmp_path / "confluence.toml"
    config_path.write_bytes(b"\xef\xbb\xbfschema_version = 1\nmax_attachment_size_mb = 40\n")

    loaded = load_confluence_settings(path=config_path, environ={})
    snapshot = read_confluence_config_snapshot(config_path)

    assert loaded.max_attachment_size_mb == 40
    assert snapshot.settings.max_attachment_size_mb == 40
    # The hash that guards a write stays the one of the bytes on the disk.
    assert snapshot.content_hash == hashlib.sha256(config_path.read_bytes()).hexdigest()
