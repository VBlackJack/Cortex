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
"""Packaging, version, dependency and source-policy contract tests."""

from __future__ import annotations

import re
import runpy
import sys
import tomllib
from pathlib import Path
from types import ModuleType

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from _version import __version__
from confluence_writer.constants import EXIT_INVALID_INPUT
from offline_models import ModelManifestError, OfflineModelsError

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
REQUIREMENTS = ROOT / "requirements.txt"
LAUNCHER = ROOT / "packaging" / "cortex_launcher.py"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
WINDOWS_BUILD_SCRIPT = ROOT / "scripts" / "build_installer.ps1"
POSIX_BUILD_SCRIPT = ROOT / "scripts" / "build_installer.sh"
CANONICAL_BUILD_SCRIPT = ROOT / "packaging" / "build_executable.py"
MODEL_MANIFEST_WORKFLOW = ROOT / ".github" / "workflows" / "generate-model-manifest.yml"

# Human CalVer source format: YYYY.MMDD.XX, zero-padded (e.g. 2026.0714.00).
_CALVER_RE = re.compile(r"^\d{4}\.\d{4}\.\d{2}$")


def test_version_is_calver_and_pyproject_uses_the_single_source() -> None:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))

    # Source of truth is the zero-padded human CalVer used for tags and display.
    assert _CALVER_RE.fullmatch(__version__), __version__
    # It must also parse as a valid PEP 440 version. Note: PEP 440 canonical
    # form strips leading zeros from numeric release segments
    # (2026.0714.00 -> 2026.714.0), so we assert validity and value, never
    # string identity with the canonical public form.
    parsed = Version(__version__)
    assert parsed.release[0] == int(__version__.split(".", 1)[0])
    assert "version" in project["project"]["dynamic"]
    assert project["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "_version.__version__"}


def test_requirements_is_the_single_runtime_dependency_source() -> None:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    dynamic = project["tool"]["setuptools"]["dynamic"]
    requirement_lines = [
        line.strip()
        for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    parsed = [Requirement(line) for line in requirement_lines]

    assert "dependencies" in project["project"]["dynamic"]
    assert dynamic["dependencies"] == {"file": ["requirements.txt"]}
    assert {requirement.name for requirement in parsed} == {
        "mcp",
        "cryptography",
        "chromadb",
        "fastembed",
        "pydantic",
        "pdfplumber",
        "filelock",
        "truststore",
        "pywin32",
    }
    assert all(str(requirement.specifier).startswith("==") for requirement in parsed)


def test_standalone_distribution_contract_is_declared() -> None:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    launcher = LAUNCHER.read_text(encoding="utf-8")
    release = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert project["project"]["optional-dependencies"]["build"] == [
        "build==1.5.0",
        "pyinstaller==6.22.3",
        "twine==7.0.0",
        "wheel==0.47.0",
    ]
    assert "from cli import main" in launcher
    assert launcher.index("truststore.inject_into_ssl()") < launcher.index("from cli import main")
    assert launcher.index("activate_if_embedded()") < launcher.index("from cli import main")
    assert 'tags: ["v*"]' in release
    assert "packaging/build_executable.py" in release
    canonical_builder = CANONICAL_BUILD_SCRIPT.read_text(encoding="utf-8")
    assert '"truststore"' in canonical_builder
    assert '"fastembed"' in canonical_builder
    assert '"--copy-metadata"' in canonical_builder
    assert '"--python-license"' in canonical_builder
    assert (
        "https://raw.githubusercontent.com/python/cpython/"
        "cbc944f4bc59639a444dd971c737788ba2283a91/LICENSE"
    ) in release
    assert "78b12c3a81360b357002334f0e70ea0e92eebf7a9b358805c03c48484945f3bb" in release
    assert release.count('--python-license "${CORTEX_CPYTHON_LICENSE}"') == 2
    assert "packaging\\build_executable.py" in WINDOWS_BUILD_SCRIPT.read_text(encoding="utf-8")
    assert "packaging/build_executable.py" in POSIX_BUILD_SCRIPT.read_text(encoding="utf-8")
    for artifact in (
        "cortex-windows-x64.zip",
        "cortex-macos-arm64.zip",
        "cortex-linux-x64.zip",
    ):
        assert artifact in release
    assert "packaging/archive_portable.py" in release


def test_model_manifest_workflow_is_manual_and_uploads_only_attestation() -> None:
    workflow = MODEL_MANIFEST_WORKFLOW.read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "pip install --require-hashes -r requirements-model.lock" in workflow
    assert 'pip install "huggingface-hub==' not in workflow
    assert 'pip install "fastembed==' not in workflow
    assert 'importlib.metadata.version("fastembed")' in workflow
    assert 'importlib.metadata.version("huggingface-hub")' in workflow
    assert "scripts/model_payload.py fetch" in workflow
    assert "scripts/model_payload.py smoke" in workflow
    assert "scripts/model_payload.py generate" in workflow
    upload_action = "actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f"
    assert upload_action in workflow
    assert "path: model-attestation" in workflow
    upload_step = workflow[workflow.index(f"uses: {upload_action}") :]
    assert "cortex-model-snapshot" not in upload_step


def test_launcher_injects_truststore_before_importing_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: calls.append("inject")  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")

    def activate() -> None:
        calls.append("offline")

    offline_models_module.activate_if_embedded = activate  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    cli_module = ModuleType("cli")
    cli_module.main = lambda: 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "cli", cli_module)

    runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert calls == ["inject", "offline"]


def test_launcher_version_fast_path_skips_runtime_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: calls.append("inject")  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: calls.append("offline")  # type: ignore[attr-defined]
    cli_module = ModuleType("cli")
    cli_module.main = lambda: calls.append("cli") or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "cli", cli_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "--version"])

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert raised.value.code == 0
    assert capsys.readouterr().out == f"{__version__}\n"
    assert calls == []


def test_launcher_forces_utf8_stdio_before_any_other_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    stdio_module = ModuleType("stdio_encoding")
    setattr(stdio_module, "force_utf8_stdio", lambda: calls.append("utf8"))
    truststore_module = ModuleType("truststore")
    setattr(truststore_module, "inject_into_ssl", lambda: calls.append("inject"))
    offline_models_module = ModuleType("offline_models")
    setattr(offline_models_module, "activate_if_embedded", lambda: calls.append("offline"))
    setattr(offline_models_module, "OfflineModelsError", OfflineModelsError)
    cli_module = ModuleType("cli")
    setattr(cli_module, "main", lambda: 0)
    monkeypatch.setitem(sys.modules, "stdio_encoding", stdio_module)
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "cli", cli_module)

    runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert calls == ["utf8", "inject", "offline"]


def test_launcher_forces_utf8_stdio_before_every_fast_path() -> None:
    launcher = LAUNCHER.read_text(encoding="utf-8")
    call = launcher.index("\nforce_utf8_stdio()\n")
    for marker in (
        "\n_write_version_and_exit_if_requested(sys.argv",
        "\n_relay_shared_serve_and_exit_if_configured(sys.argv",
        '\n_run_early_subcommand_if_requested(sys.argv[1:], "purge"',
        "\n_run_daemon_control_if_requested(sys.argv",
    ):
        assert call < launcher.index(marker), marker


def test_launcher_reports_truststore_injection_failure_without_crashing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    truststore_module = ModuleType("truststore")

    def fail_injection() -> None:
        raise RuntimeError("native store unavailable")

    truststore_module.inject_into_ssl = fail_injection  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: None  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    cli_module = ModuleType("cli")
    cli_module.main = lambda: 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "cli", cli_module)

    runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert (
        capsys.readouterr().err
        == "[cortex] truststore injection failed: native store unavailable\n"
    )


def test_launcher_reports_rejected_model_payload_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: None  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")

    def reject() -> None:
        raise ModelManifestError("hash mismatch for model.onnx")

    offline_models_module.activate_if_embedded = reject  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    cli_module = ModuleType("cli")
    cli_module.main = lambda: calls.append("cli") or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "cli", cli_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "handshake"])

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert raised.value.code == EXIT_INVALID_INPUT
    assert capsys.readouterr().err == (
        "[cortex] embedded model payload rejected: hash mismatch for model.onnx\n"
    )
    assert calls == []


def test_launcher_relays_shared_serve_without_loading_truststore_or_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: calls.append("inject")  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: calls.append("offline")  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    user_config_module = ModuleType("user_config")
    user_config_module.CortexConfigError = RuntimeError  # type: ignore[attr-defined]
    user_config_module.load_user_config = lambda: type("_Cfg", (), {"server_mode": "shared"})()  # type: ignore[attr-defined]
    daemon_relay_module = ModuleType("daemon_relay")
    daemon_relay_module.run_relay = lambda: calls.append("relay") or True  # type: ignore[attr-defined]
    cli_module = ModuleType("cli")
    cli_module.main = lambda: calls.append("cli") or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "user_config", user_config_module)
    monkeypatch.setitem(sys.modules, "daemon_relay", daemon_relay_module)
    monkeypatch.setitem(sys.modules, "cli", cli_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "serve"])

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert raised.value.code == 0
    assert calls == ["relay"]


def test_launcher_runs_full_bootstrap_when_shared_relay_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: calls.append("inject")  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: calls.append("offline")  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    user_config_module = ModuleType("user_config")
    user_config_module.CortexConfigError = RuntimeError  # type: ignore[attr-defined]
    user_config_module.load_user_config = lambda: type("_Cfg", (), {"server_mode": "shared"})()  # type: ignore[attr-defined]
    daemon_relay_module = ModuleType("daemon_relay")
    daemon_relay_module.run_relay = lambda: calls.append("relay") or False  # type: ignore[attr-defined]
    cli_module = ModuleType("cli")
    cli_module.main = lambda: calls.append("cli") or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "user_config", user_config_module)
    monkeypatch.setitem(sys.modules, "daemon_relay", daemon_relay_module)
    monkeypatch.setitem(sys.modules, "cli", cli_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "serve"])

    runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert calls == ["relay", "inject", "offline"]
    assert cli_module.relay_already_attempted is True  # type: ignore[attr-defined]


def test_launcher_does_not_flag_a_relay_it_never_attempted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: None  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: None  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    cli_module = ModuleType("cli")
    cli_module.main = lambda: 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "cli", cli_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "handshake"])

    runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert cli_module.relay_already_attempted is False  # type: ignore[attr-defined]


def test_launcher_purge_fast_path_skips_truststore_and_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: calls.append("inject")  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: calls.append("offline")  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    purge_module = ModuleType("purge_command")
    purge_module.main = lambda args: calls.append(f"purge:{','.join(args)}") or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "purge_command", purge_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "purge", "--dry-run"])

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert raised.value.code == 0
    assert calls == ["purge:--dry-run"]


def test_launcher_profile_fast_path_skips_truststore_and_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: calls.append("inject")  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: calls.append("offline")  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    profile_module = ModuleType("profile_command")
    profile_module.main = lambda args: calls.append(f"profile:{','.join(args)}") or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "profile_command", profile_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "profile", "validate", "team.toml"])

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert raised.value.code == 0
    assert calls == ["profile:validate,team.toml"]


def test_launcher_stats_fast_path_skips_truststore_and_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: calls.append("inject")  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: calls.append("offline")  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    stats_module = ModuleType("stats_command")
    stats_module.main = lambda args: calls.append(f"stats:{','.join(args)}") or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "stats_command", stats_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "stats", "--json"])

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert raised.value.code == 0
    assert calls == ["stats:--json"]


def test_launcher_purge_usage_error_maps_to_invalid_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: None  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: None  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    purge_module = ModuleType("purge_command")

    def _usage_fail(_args: list[str]) -> int:
        raise SystemExit(2)

    purge_module.main = _usage_fail  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "purge_command", purge_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "purge", "--bogus"])

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert raised.value.code == EXIT_INVALID_INPUT


def test_launcher_config_and_daemon_control_fast_path_skip_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for argv, mod_name, label in (
        (["cortex.exe", "config", "server", "--json"], "config_command", "config:server,--json"),
        (["cortex.exe", "daemon", "status", "--json"], "daemon_command", "daemon:status,--json"),
        (
            ["cortex.exe", "daemon", "stop", "--wait", "--json"],
            "daemon_command",
            "daemon:stop,--wait,--json",
        ),
    ):
        calls: list[str] = []
        truststore_module = ModuleType("truststore")
        truststore_module.inject_into_ssl = lambda: calls.append("inject")  # type: ignore[attr-defined]
        offline_models_module = ModuleType("offline_models")
        offline_models_module.activate_if_embedded = lambda: calls.append("offline")  # type: ignore[attr-defined]
        offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
        cmd_module = ModuleType(mod_name)

        def _fake_cmd(args: list[str], _lbl: str = label) -> int:
            prefix = _lbl.split(":")[0]
            calls.append(f"{prefix}:{','.join(args)}")
            return 0

        cmd_module.main = _fake_cmd  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "truststore", truststore_module)
        monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
        monkeypatch.setitem(sys.modules, mod_name, cmd_module)
        monkeypatch.setattr(sys, "argv", argv)

        with pytest.raises(SystemExit) as raised:
            runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

        assert raised.value.code == 0
        assert calls == [label]


def test_launcher_daemon_run_keeps_truststore_and_model_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    truststore_module = ModuleType("truststore")
    truststore_module.inject_into_ssl = lambda: calls.append("inject")  # type: ignore[attr-defined]
    offline_models_module = ModuleType("offline_models")
    offline_models_module.activate_if_embedded = lambda: calls.append("offline")  # type: ignore[attr-defined]
    offline_models_module.OfflineModelsError = OfflineModelsError  # type: ignore[attr-defined]
    cli_module = ModuleType("cli")
    cli_module.main = lambda: calls.append("cli") or 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "truststore", truststore_module)
    monkeypatch.setitem(sys.modules, "offline_models", offline_models_module)
    monkeypatch.setitem(sys.modules, "cli", cli_module)
    monkeypatch.setattr(sys, "argv", ["cortex.exe", "daemon", "run"])

    runpy.run_path(str(LAUNCHER), run_name="test_cortex_launcher")

    assert calls == ["inject", "offline"]


def test_every_python_source_has_apache_header() -> None:
    excluded_parts = {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "local",
    }
    # PyInstaller copies third-party sources into these build outputs.
    build_outputs = {"build", "dist"}
    missing: list[str] = []
    for path in ROOT.rglob("*.py"):
        if any(part in excluded_parts for part in path.parts):
            continue
        if path.relative_to(ROOT).parts[0] in build_outputs:
            continue
        opening = "\n".join(path.read_text(encoding="utf-8").splitlines()[:8])
        if (
            "Copyright 2026 Julien Bombled" not in opening
            or "Licensed under the Apache License" not in opening
        ):
            missing.append(path.relative_to(ROOT).as_posix())

    assert missing == []


def test_no_duplicated_chroma_offset_loops_remain() -> None:
    consumers = [
        ROOT / "freshness.py",
        ROOT / "sync_hash_aware.py",
        ROOT / "sync_summary.py",
        ROOT / "scripts" / "b2_delete_missing.py",
    ]
    offset_loop = re.compile(r"\boffset\s*(?:=|\+=)")

    assert {
        path.relative_to(ROOT).as_posix()
        for path in consumers
        if offset_loop.search(path.read_text(encoding="utf-8"))
    } == set()
