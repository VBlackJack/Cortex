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
"""The command lines a desktop client builds, parsed by the parsers that run them."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

import cli
import cli_surface
import config_command
import search_command
import sync_command
from _version import __version__
from confluence_writer import cli as confluence_cli
from ingestion import cli as ingestion_cli

_CONFIG = str(Path("C:/fixtures/confluence.toml"))
_INGESTION = str(Path("C:/fixtures/ingestion.toml"))
_HASH = "a" * 64


@pytest.mark.parametrize(
    ("arguments", "command", "expected"),
    [
        (["sync", "--json"], "sync", {"section": None, "json": True, "search": None}),
        (
            ["search", "plan d'action", "--json", "--section", "docs", "--source-kind", "doc"],
            "search",
            {"query": "plan d'action", "json": True, "section": "docs", "source_kind": "doc"},
        ),
        (
            ["search", "plan d'action", "--json"],
            "search",
            {"query": "plan d'action", "json": True, "section": None, "source_kind": None},
        ),
        (
            ["ingestion", "--config", _INGESTION, "due", "doc"],
            "ingestion",
            {"command": "due", "config": Path(_INGESTION), "source_kind": "doc"},
        ),
        (
            ["confluence", "--config", _CONFIG, "catalog", "PN", "--json"],
            "confluence",
            {"command": "catalog", "config": Path(_CONFIG), "space_key": "PN", "json": True},
        ),
        (
            ["confluence", "--config", _CONFIG, "source-status", "--json"],
            "confluence",
            {"command": "source-status", "config": Path(_CONFIG), "json": True},
        ),
        (
            ["confluence", "--config", _CONFIG, "pages", "--json"],
            "confluence",
            {"command": "pages", "config": Path(_CONFIG), "json": True},
        ),
        (
            ["confluence", "--config", _CONFIG, "resolve", "https://wiki.test/x/AA", "--json"],
            "confluence",
            {"command": "resolve", "reference": "https://wiki.test/x/AA", "json": True},
        ),
        (
            ["confluence", "--config", _CONFIG, "preview", "2134730685", "--json"],
            "confluence",
            {"command": "preview", "reference": "2134730685", "json": True},
        ),
        (
            ["confluence", "--config", _CONFIG, "sync"],
            "confluence",
            {"command": "sync", "config": Path(_CONFIG), "force": False},
        ),
        (
            ["confluence", "--config", _CONFIG, "sync", "--force"],
            "confluence",
            {"command": "sync", "force": True},
        ),
        (
            ["confluence", "--config", _CONFIG, "--ingestion-config", _INGESTION, "sync"],
            "confluence",
            {"command": "sync", "config": Path(_CONFIG), "ingestion_config": Path(_INGESTION)},
        ),
        (["config", "get", "--json"], "config", {"operation": "get", "json": True}),
        (
            ["config", "set", "--json", "--expected-hash", _HASH, "--kb-path", "C:/kb"],
            "config",
            {"operation": "set", "expected_hash": _HASH, "kb_path": "C:/kb"},
        ),
        (
            ["config", "set", "--json", "--expect-absent", "--kb-path", "C:/kb"],
            "config",
            {"operation": "set", "expect_absent": True, "expected_hash": None},
        ),
        (["config", "roots", "--json"], "config", {"operation": "roots", "json": True}),
        (
            [
                "config",
                "set-root",
                "_memory",
                "D:/moved/_memory",
                "--json",
                "--expected-hash",
                _HASH,
            ],
            "config",
            {
                "operation": "set-root",
                "section": "_memory",
                "root": "D:/moved/_memory",
                "expected_hash": _HASH,
                "json": True,
            },
        ),
        (
            ["config", "clear-root", "_memory", "--json", "--expected-hash", _HASH],
            "config",
            {"operation": "clear-root", "section": "_memory", "expected_hash": _HASH},
        ),
        (["config", "server", "--json"], "config", {"operation": "server", "json": True}),
        (
            ["config", "set-server-mode", "shared", "--json", "--expected-hash", _HASH],
            "config",
            {"operation": "set-server-mode", "mode": "shared", "expected_hash": _HASH},
        ),
        (["daemon", "status", "--json"], "daemon", {"operation": "status", "json": True}),
        (
            ["daemon", "stop", "--wait"],
            "daemon",
            {"operation": "stop", "wait": True, "json": False},
        ),
        (
            ["daemon", "stop", "--wait", "--json"],
            "daemon",
            {"operation": "stop", "wait": True, "json": True},
        ),
        (["stats", "--json"], "stats", {"days": None, "all": False, "json": True}),
        (["stats", "--days", "7", "--json"], "stats", {"days": 7, "all": False, "json": True}),
        (["stats", "--all", "--json"], "stats", {"days": None, "all": True, "json": True}),
        (
            ["stats", "--reset", "--yes", "--json"],
            "stats",
            {"reset": True, "yes": True, "json": True},
        ),
    ],
)
def test_every_desktop_line_lands_its_values_in_the_right_slots(
    arguments: list[str], command: str, expected: dict[str, Any]
) -> None:
    invocation = cli_surface.parse_invocation(arguments)
    assert invocation.command == command
    assert {key: getattr(invocation.namespace, key) for key in expected} == expected


def test_version_flag_prints_exactly_the_package_version() -> None:
    invocation = cli_surface.parse_invocation(["--version"])
    assert invocation.command is None
    assert invocation.output == __version__


@pytest.mark.parametrize(
    "arguments",
    [
        ["catalogue", "PN", "--json"],
        ["confluence", "catalog", "--config", _CONFIG, "PN", "--json"],
        ["confluence", "--config", _CONFIG, "catalog", "PN"],
        ["config", "set", "--json", "--kb-path", "C:/kb", "--expected-sha", _HASH],
        ["config", "set-root", "_memory", "D:/moved/_memory", "--json"],
        ["config", "clear-root", "--json", "--expected-hash", _HASH],
        ["config", "roots"],
        ["search", "plan", "--json", "--source-kind", "confluence"],
        ["ingestion", "due", "doc", "--config", _INGESTION],
        ["stats", "--days", "0"],
        ["--release"],
    ],
)
def test_a_line_the_console_would_refuse_is_refused_here(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as refusal:
        cli_surface.parse_invocation(arguments)
    assert refusal.value.code == cli._ARGPARSE_USAGE_EXIT


def test_a_command_without_machine_parser_is_reported_as_such_not_as_a_usage_error() -> None:
    with pytest.raises(cli_surface.UnsupportedInvocationError, match="cortex check"):
        cli_surface.parse_invocation(["check", "--clients", "all"])


def test_doctor_and_register_are_exposed_as_machine_commands() -> None:
    parsed_doctor = cli_surface.parse_invocation(["doctor", "--json"])
    assert parsed_doctor.command == "doctor"
    assert parsed_doctor.namespace.json is True

    parsed_register = cli_surface.parse_invocation(
        ["register", "--yes", "--clients", "all", "--json"]
    )
    assert parsed_register.command == "register"
    assert parsed_register.namespace.yes is True
    assert parsed_register.namespace.clients == "all"
    assert parsed_register.namespace.json is True


def test_machine_commands_are_a_subset_of_the_root_commands() -> None:
    root = {name for name, _ in cli._COMMANDS}
    assert set(cli_surface.machine_commands()) <= root


class _ParserUsed(Exception):
    """Raised by a spy parser so a test can prove which builder the command went through."""


def _spy(monkeypatch: pytest.MonkeyPatch, module: Any) -> None:
    class SpyParser(argparse.ArgumentParser):
        def parse_args(self, *args: Any, **kwargs: Any) -> Any:  # type: ignore[override]
            raise _ParserUsed

        def parse_known_args(self, *args: Any, **kwargs: Any) -> Any:  # type: ignore[override]
            raise _ParserUsed

    monkeypatch.setattr(module, "build_parser", lambda *args, **kwargs: SpyParser())


def test_the_root_dispatcher_parses_through_the_exposed_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _spy(monkeypatch, cli)
    with pytest.raises(_ParserUsed):
        cli.main(["--version"])


@pytest.mark.parametrize(
    ("module", "arguments"),
    [
        (confluence_cli, ["pages", "--json"]),
        (config_command, ["get", "--json"]),
        (ingestion_cli, ["due", "doc"]),
    ],
)
def test_each_command_parses_through_its_exposed_builder(
    monkeypatch: pytest.MonkeyPatch, module: Any, arguments: list[str]
) -> None:
    _spy(monkeypatch, module)
    with pytest.raises(_ParserUsed):
        module.main(arguments)


def test_purge_is_exposed_as_a_machine_command() -> None:
    parsed = cli_surface.parse_invocation(["purge", "--dry-run", "--json"])
    assert parsed.command == "purge"
    assert parsed.namespace.dry_run is True
    assert parsed.namespace.json is True


def test_profile_subcommands_are_exposed_as_machine_commands() -> None:
    parsed = cli_surface.parse_invocation(["profile", "apply", "team.toml", "--dry-run", "--json"])
    assert parsed.command == "profile"
    assert parsed.namespace.operation == "apply"
    assert parsed.namespace.file == "team.toml"
    assert parsed.namespace.dry_run is True
    assert parsed.namespace.json is True


def test_profile_apply_connection_flags_are_exposed_to_clients() -> None:
    parsed = cli_surface.parse_invocation(
        [
            "profile",
            "apply",
            "team.toml",
            "--json",
            "--allow-connection-change",
            "--include-connection-changes",
        ]
    )
    assert parsed.namespace.allow_connection_change is True
    assert parsed.namespace.include_connection_changes is True


@pytest.mark.parametrize(
    ("module", "entry_point", "arguments"),
    [
        (sync_command, "main", ["--json"]),
        (search_command, "search_main", ["plan", "--json"]),
    ],
)
def test_the_indexer_entry_points_parse_through_the_exposed_builders(
    monkeypatch: pytest.MonkeyPatch, module: Any, entry_point: str, arguments: list[str]
) -> None:
    indexer = pytest.importorskip("indexer")
    _spy(monkeypatch, module)
    with pytest.raises(_ParserUsed):
        getattr(indexer, entry_point)(arguments)
