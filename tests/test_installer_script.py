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
"""Static contracts for the Windows installer and its release integration."""

from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path

import pytest

import setup_config
import setup_wizard
from folder_guard import reset_refusal

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "packaging" / "windows" / "cortex-installer.iss"
UPGRADE_GUARD = ROOT / "packaging" / "windows" / "upgrade-guard.iss"
UPGRADE_REHEARSAL = UPGRADE_GUARD.with_name("upgrade-rehearsal.iss")
SETUP_ENVIRONMENT = ROOT / "packaging" / "windows" / "setup-environment.iss"
SETUP_OUTPUT = ROOT / "packaging" / "windows" / "setup-output.iss"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
CONVERTER_SOURCE_ARCHIVE = (
    ROOT
    / "packaging"
    / "dependencies"
    / "confluence-console-source-v1.2.0.zip"
)
CONVERTER_SOURCE_SHA256 = (
    "8ea2b538b44022fd32bd2f06add6f3c21c15a9cd29b9e1a60c6e234c8421e86d"
)


def test_inno_script_declares_safe_per_user_install_contract() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    for directive in (
        "PrivilegesRequired=lowest",
        "DefaultDirName={localappdata}\\Programs\\Cortex",
        "ArchitecturesAllowed=x64compatible",
        "ArchitecturesInstallIn64BitMode=x64compatible",
        "ChangesEnvironment=yes",
        "OutputBaseFilename=Cortex-Setup",
    ):
        assert directive in script
    assert 'AppPublisher=Julien Bombled' in script


def test_installer_runs_setup_without_a_shell_and_checks_failure() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert '#include "setup-environment.iss"' in script
    assert "SetEnvironmentVariableW@kernel32.dll stdcall" in SETUP_ENVIRONMENT.read_text(
        encoding="utf-8"
    )
    assert "Parameters := 'setup --yes --clients all --no-index'" in script
    assert "Parameters := 'setup --yes --clients registered --no-index'" in script
    # Only a real upgrade narrows the clients: an uninstall unregistered them all.
    assert (
        "if KeepExistingConfiguration and InstalledProgramReplaced then\n"
        "    Parameters := 'setup --yes --clients registered --no-index'\n"
        "  else\n"
        "    Parameters := 'setup --yes --clients all --no-index';"
    ) in script
    assert "ShouldIndexNow" not in script
    assert "IndexNowCheckBox" not in script
    assert "CustomMessage('IndexAfterInstall')" in script
    assert "CurPageID = wpFinished" in script
    assert "CustomMessage('IndexSwitchUnsupported')" in script
    assert "ewWaitUntilTerminated" in script
    assert "ResultCode <> 0" in script
    assert "GetCustomSetupExitCode" in script
    assert "cmd /c" not in script.lower()


def test_installer_defaults_to_whole_folder_and_supports_advanced_sections() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "IndexModePage.SelectedValueIndex := 0" in script
    assert "Index everything in this folder (recommended)" in script
    assert "Organize into sections (advanced)" in script
    assert "knowledge,projects,notes" in script
    assert "CORTEX_INDEX_MODE" in script
    assert "CORTEX_INDEX_SECTIONS" in script
    assert "CommandLineValue('INDEXMODE')" in script
    assert "CommandLineValue('SECTIONS')" in script


def test_reinstall_defaults_to_keep_and_routes_reset_through_cortex_cli() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "ExistingConfigDetected := FileExists" in script
    assert "{userappdata}\\Cortex\\config.toml" in script
    assert "ReinstallPage.SelectedValueIndex := 0" in script
    assert "Keep my current Cortex configuration (recommended)" in script
    assert "CommandLineSwitchPresent('RESETCONFIG')" in script
    assert "Parameters := Parameters + ' --reset'" in script
    assert "if not KeepExistingConfiguration then" in script
    assert "DelTree(" not in script


def test_uninstaller_unregisters_before_removing_user_path() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    uninstall = script[script.index("procedure CurUninstallStepChanged") :]

    assert "unregister --yes --clients all" in uninstall
    assert uninstall.index("unregister --yes --clients all") < uninstall.index(
        "RemoveAppFromUserPath"
    )
    assert "PathWithoutEntry" in script


def test_uninstaller_cleans_only_the_companion_owned_task_before_unregistering() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    uninstall = script[script.index("procedure CurUninstallStepChanged") :]

    cleanup = script[script.index("procedure RunCompanionUninstallCleanup") :]
    assert "ExecAndCaptureOutput(" in cleanup
    assert "TExecOutput" in cleanup
    assert "--uninstall-cleanup" in cleanup
    assert "CleanupOutput.Error" in cleanup
    assert "GetArrayLength(CleanupOutput.StdErr) <> 0" in cleanup
    assert "GetArrayLength(CleanupOutput.StdOut) <> 1" in cleanup
    for status in (
        "cleanup=deleted",
        "cleanup=absent",
        "cleanup=foreign-preserved",
        "cleanup=failed",
        "cleanup=cancelled",
    ):
        assert status in cleanup
    assert "(ResultCode = 0)" in cleanup
    assert "(ResultCode = 1)" in cleanup
    assert "CompanionCleanupFailed" in script
    assert "schtasks" not in script.casefold()
    assert uninstall.index("RunCompanionUninstallCleanup;") < uninstall.index(
        "unregister --yes --clients all"
    )
    assert uninstall.index("StopCortexDaemon;") < uninstall.index(
        "unregister --yes --clients all"
    )
    assert uninstall.index("unregister --yes --clients all") < uninstall.index(
        "RemoveAppFromUserPath"
    )


def test_installer_stops_daemon_on_upgrade_and_deletes_daemon_state_on_uninstall() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "procedure StopCortexDaemon;" in script
    assert "'daemon stop --wait'" in script
    assert "'daemon stop'" in script
    assert "[UninstallDelete]" in script
    assert 'Type: filesandordirs; Name: "{localappdata}\\Cortex\\daemon"' in script
    prepare = script[
        script.index("function PrepareToInstall") : script.index("function NormalizePathEntry")
    ]
    # One call, after every refusal, for a kept and a new configuration alike.
    assert prepare.count("StopCortexDaemon;") == 1
    for refusal in ("CheckModeSwitches", "StartedInsidePackagedApp", "PrepareUpgrade"):
        assert prepare.index(refusal) < prepare.index("StopCortexDaemon;")


def test_release_builds_and_attaches_windows_installer() -> None:
    workflow = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert "choco install innosetup --version=6.6.0 " in workflow
    assert "packaging\\windows\\build_installer.py" in workflow
    assert "--app-version $version" in workflow
    assert "--model-payload-dir $env:CORTEX_MODEL_PAYLOAD_DIR" in workflow
    assert "--converter-payload-dir dist-converter" in workflow
    assert "--iscc $iscc" in workflow
    assert "& $iscc" not in workflow
    assert "dist-installer\\Cortex-Setup.exe" in workflow
    assert "out/Cortex-Setup.exe" in workflow
    assert "WINDOWS_CERT_PFX_BASE64" in workflow


def test_release_uses_the_verified_pinned_converter_source_archive() -> None:
    workflow = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert "CONFLUENCE_CONVERTER_ARCHIVE" in workflow
    assert CONVERTER_SOURCE_SHA256 in workflow
    assert "Get-FileHash" in workflow
    assert ".Hash.ToLowerInvariant()" in workflow
    assert "Expand-Archive" in workflow
    assert "repository: VBlackJack/confluence-rag-builder" not in workflow

    digest = hashlib.sha256(CONVERTER_SOURCE_ARCHIVE.read_bytes()).hexdigest()
    assert digest == CONVERTER_SOURCE_SHA256
    with zipfile.ZipFile(CONVERTER_SOURCE_ARCHIVE) as archive:
        entries = set(archive.namelist())
    for required in (
        "Directory.Build.props",
        "LICENSE",
        "src/ConfluenceRAGBuilder.Core/ConfluenceRAGBuilder.Core.csproj",
        "src/ConfluenceRAGBuilder.Console/ConfluenceRAGBuilder.Console.csproj",
        "src/ConfluenceRAGBuilder.Console/ConversionApplication.cs",
        "tests/ConfluenceRAGBuilder.Core.Tests/ConfluenceRAGBuilder.Core.Tests.csproj",
        "tests/ConfluenceRAGBuilder.Console.Tests/ConfluenceRAGBuilder.Console.Tests.csproj",
        "tests/ConfluenceRAGBuilder.Console.Tests/Fixtures/nominal/job.json",
    ):
        assert required in entries


def test_installer_copies_the_validated_executable_directory_into_app() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "#ifndef CortexPayloadDir" in script
    assert (
        'Source: "{#CortexPayloadDir}\\*"; DestDir: "{app}"; Excludes: "\\cortex.exe"; '
        "Flags: ignoreversion recursesubdirs createallsubdirs"
    ) in script
    assert 'dist\\cortex.exe"' not in script
    # The program is copied last, so no client can start a half installed version.
    files = script[script.index("[Files]") : script.index("[Icons]")]
    entries = [line for line in files.splitlines() if line.startswith("Source:")]
    assert entries[-1] == (
        'Source: "{#CortexPayloadDir}\\cortex.exe"; DestDir: "{app}"; Flags: ignoreversion'
    )
    assert "UninstallDisplayIcon={app}\\cortex.exe" in script
    assert "ExpandConstant('{app}\\cortex.exe')" in script


def test_installer_embeds_models_in_the_stable_per_user_cache() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "#ifndef ModelPayloadDir" in script
    assert 'Source: "{#ModelPayloadDir}\\*"' in script
    assert 'DestDir: "{localappdata}\\Cortex\\models"' in script
    assert "recursesubdirs createallsubdirs" in script


def test_installer_embeds_and_launches_the_version_checked_companion() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "#ifndef CompanionPayloadDir" in script
    assert "#ifndef CompanionPayloadVersionVerified" in script
    assert "#if !SameStr(AppVersion, CompanionPayloadVersionVerified)" in script
    assert 'Source: "{#CompanionPayloadDir}\\*"' in script
    assert 'DestDir: "{app}\\Companion"' in script
    assert 'Name: "{group}\\Cortex Companion"' in script
    assert 'Filename: "{app}\\Companion\\CortexCompanion.exe"' in script
    assert "Flags: nowait postinstall skipifsilent" in script
    assert "Check: ShouldLaunchCompanion" in script
    assert "CloseApplications=no" in script
    assert "CloseApplicationsFilter" not in script


def test_installer_embeds_the_capability_checked_confluence_converter() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "#ifndef ConverterPayloadDir" in script
    assert "#ifndef ConverterPayloadVerified" in script
    assert 'Source: "{#ConverterPayloadDir}\\*"' in script
    assert 'DestDir: "{app}\\Converters"' in script


def test_installer_embeds_apache_license_and_model_notices() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")

    assert "Apache License" in license_text
    assert "Version 2.0, January 2004" in license_text
    assert 'Source: "..\\..\\LICENSE"' in script
    assert 'DestName: "Apache-2.0.txt"' in script
    assert 'Source: "..\\..\\THIRD_PARTY_NOTICES.md"' in script
    assert 'DestDir: "{localappdata}\\Cortex\\models\\licenses"' in script
    for value in (
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        "qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q",
        "faf4aa4225822f3bc6376869cb1164e8e3feedd0",
        "jinaai/jina-reranker-v1-tiny-en",
        "aca45de6945b5dc6399abcd2a9c55ded5dc9111f",
        "Apache-2.0",
    ):
        assert value in notices


def test_installer_embeds_the_generated_runtime_license_bundle() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    workflow = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert 'Source: "..\\..\\dist\\licenses\\*"' in script
    assert 'DestDir: "{app}\\licenses"' in script
    assert "recursesubdirs createallsubdirs" in script
    for required in (
        "Cortex-LICENSE.txt",
        "PYTHON_LICENSE.txt",
        "THIRD_PARTY_LICENSES.json",
        "SHA256SUMS",
    ):
        assert required in workflow
    assert "packaging\\license_bundle.py `" in workflow
    assert "--verify-only `" in workflow
    assert "--python-license $env:CORTEX_CPYTHON_LICENSE `" in workflow


def test_installer_smoke_requires_all_companion_redistribution_notices() -> None:
    workflow = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    for required in (
        "CortexCompanion-LICENSE.txt",
        "LICENSE.txt",
        "ThirdPartyNotices.txt",
        "WPF-LICENSE.txt",
        "WPF-ThirdPartyNotices.txt",
        "Tomlyn-LICENSE.txt",
    ):
        assert f'(Join-Path $installedCompanionRoot "{required}")' in workflow


def test_release_verifies_a_fresh_fetch_without_generating_its_manifest() -> None:
    workflow = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert "scripts/model_payload.py prepare" in workflow
    assert "CORTEX_MODEL_PAYLOAD_DIR" in workflow
    assert "Compressed Cortex-Setup.exe" in workflow
    assert "model_payload.py generate" not in workflow
    assert "actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f" in workflow


def test_release_publishes_checksums_and_attested_artifacts_once() -> None:
    workflow = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    for pinned_action in (
        "actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09",
        "actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1",
        "actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f",
        "actions/download-artifact@37930b1c2abaa49bbe596cd826c3c89aef350131",
        "actions/attest-build-provenance@977bb373ede98d70efdf65b84cb5f73e068dcc2a",
        "softprops/action-gh-release@3d0d9888cb7fd7b750713d6e236d1fcb99157228",
    ):
        assert pinned_action in workflow
    assert "merge-multiple: true" in workflow
    assert "find . -type f -print0 | sort -z | xargs -0 -r sha256sum" in workflow
    assert "test -s SHA256SUMS" in workflow
    assert "subject-path: 'dist-artifacts/**/*'" in workflow
    assert workflow.count("softprops/action-gh-release@") == 1


def test_release_smokes_installed_embedding_and_reranker_offline() -> None:
    workflow = RELEASE_WORKFLOW.read_text(encoding="utf-8")

    assert "Smoke-test installed models with Hugging Face offline" in workflow
    assert 'HF_HUB_OFFLINE: "1"' in workflow
    assert "Remove-Item -LiteralPath $modelRoot -Recurse -Force" in workflow
    assert "Failed to clean per-user model cache before installation" in workflow
    assert "$installProcess = Start-Process" in workflow
    assert "-Wait -PassThru -WindowStyle Hidden" in workflow
    for argument in ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"):
        assert f'"{argument}"' in workflow
    assert '"/INDEX",' not in workflow
    assert workflow.index("$installProcess.ExitCode") < workflow.index(
        "& $installed sync\n"
    ) < workflow.index(
        'sync --search "offline installer smoke"'
    )
    assert "Offline installer embedding and reranker smoke passed" in workflow
    assert "licenses\\Apache-2.0.txt" in workflow
    assert "licenses\\THIRD_PARTY_NOTICES.md" in workflow


@pytest.mark.parametrize(
    "existing,reset,clients",
    [(False, False, "all"), (True, False, "registered"), (True, True, "all")],
)
def test_installer_setup_command_never_calls_indexer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    existing: bool,
    reset: bool,
    clients: str,
) -> None:
    """Exercise the shipped command through CLI parsing and setup orchestration."""
    config_path = tmp_path / "config.toml"
    monkeypatch.setattr(setup_config, "CORTEX_CONFIG_PATH", config_path)
    if existing:
        config_path.write_text(
            f"schema_version = 1\nkb_path = '{tmp_path}'\n", encoding="utf-8"
        )
    # The installer passes the folder unless it keeps an existing configuration.
    if existing and not reset:
        monkeypatch.delenv("CORTEX_KB_PATH", raising=False)
    else:
        monkeypatch.setenv("CORTEX_KB_PATH", str(tmp_path))
    script = INSTALLER.read_text(encoding="utf-8")
    commands = {
        command.split()[command.split().index("--clients") + 1]: command
        for command in re.findall(r"Parameters := '(setup [^']+)'", script)
    }
    arguments = commands[clients].split()[1:]
    if reset:
        arguments.append("--reset")
    calls: list[str] = []
    original_run = setup_wizard.run_setup

    def forbidden_index() -> dict[str, int]:
        pytest.fail("Installation must never start indexing")

    def run(plan: setup_wizard.SetupPlan) -> setup_wizard.SetupResult:
        assert plan.clients == clients
        assert plan.reset is reset
        return original_run(
            plan,
            init_fn=lambda **kwargs: not existing,
            register_fn=lambda *args, **kwargs: calls.append("register") or [],
            reset_fn=lambda: calls.append("reset"),
            index_fn=forbidden_index,
        )

    monkeypatch.setattr(setup_wizard, "run_setup", run)
    assert setup_wizard.main(arguments) == 0
    assert calls == (["reset", "register"] if reset else ["register"])


def test_installer_supports_validated_profile_switch_and_apply_step() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "CommandLineValue('PROFILE')" in script
    assert "ProfilePath := ExpandFileName(ProfilePath);" in script
    assert "Pos('\"', ProfilePath) > 0" in script
    assert "FileExists(ProfilePath)" in script
    assert "procedure RunProfileApply;" in script
    assert (
        "'profile apply \"' + ProfilePath + '\" --allow-connection-change'" in script
    )
    prepare = script[
        script.index("function PrepareToInstall") : script.index("function NormalizePathEntry")
    ]
    # A profile is read whether or not the configuration is kept.
    assert prepare.index("CommandLineValue('PROFILE')") < prepare.index(
        "if not KeepExistingConfiguration then"
    )
    cur_step = script[
        script.index("procedure CurStepChanged") : script.index("procedure CurPageChanged")
    ]
    assert "RunCortexSetup;" in cur_step
    assert "RunProfileApply;" in cur_step
    assert cur_step.index("RunCortexSetup;") < cur_step.index("RunProfileApply;")


def test_installer_supports_server_mode_and_gui_team_profile_pages() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "ServerModePage: TInputOptionWizardPage;" in script
    assert "ProfilePage: TInputFileWizardPage;" in script
    assert "Shared background service (recommended)" in script
    assert "Service partagé en arrière-plan (recommandé)" in script
    assert "Separate instance per AI app" in script
    assert "Team profile (optional)" in script
    assert "Profil d'équipe (facultatif)" in script
    assert "CommandLineValue('SERVERMODE')" in script
    assert "SetSetupVariable('CORTEX_SERVER_MODE', SelectedServerMode)" in script
    assert "ProfilePage.Values[0] := CommandLineValue('PROFILE');" in script
    assert "ProfilePath := Trim(ProfilePage.Values[0]);" in script


def test_installer_streamlines_wizard_with_advanced_options_and_home_sync_hint() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert "AdvancedOptionsCheckBox: TNewCheckBox;" in script
    assert "not AdvancedOptionsCheckBox.Checked" in script
    assert "Update my documents on the Home screen in Cortex Companion" in script
    assert "Mettre à jour mes documents depuis l'écran Accueil de Cortex Companion" in script
    assert "IndexModePage.ID" in script
    assert "ServerModePage.ID" in script


def test_installer_upgrades_through_the_shared_reversible_step() -> None:
    """The rehearsal proves the routine; this pins the product wiring to it."""
    script = INSTALLER.read_text(encoding="utf-8")

    assert "[InstallDelete]" not in script
    assert "SetupMutex=CortexSetup" in script
    assert '#include "upgrade-guard.iss"' in script
    assert "GuardSkipPackagedAppTest" not in script

    def body(name: str, following: str) -> str:
        return script[script.index(name) : script.index(following)]

    cur_step = body("procedure CurStepChanged", "procedure CurPageChanged")
    assert cur_step.index("ssInstall") < cur_step.index("RetireInstalledVersion")
    assert cur_step.index("RetireInstalledVersion") < cur_step.index("Abort;")
    assert cur_step.index("ssPostInstall") < cur_step.index("CommitUpgrade;")
    assert cur_step.index("CommitUpgrade;") < cur_step.index("RunCortexSetup;")
    deinitialize = body("procedure DeinitializeSetup", "function GetCustomSetupExitCode")
    assert "AbandonUpgrade;" in deinitialize
    uninstall = script[script.index("procedure CurUninstallStepChanged") :]
    assert uninstall.index("unregister --yes --clients all") < uninstall.index(
        "RemoveRunningPrograms;"
    )


def _between(script: str, start: str, end: str) -> str:
    return script[script.index(start) : script.index(end)]


def test_installer_puts_its_variables_back_after_the_last_program_it_runs() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    cur_step = _between(script, "procedure CurStepChanged", "procedure CurPageChanged")

    assert cur_step.index("RunProfileApply;") < cur_step.index("RestoreSetupVariables;")
    # No variable is set behind the back of the include that restores them.
    assert "SetEnvironmentVariable(" not in script


def test_installer_restores_an_interrupted_upgrade_before_it_uninstalls() -> None:
    """The rehearsal proves the sequences; this pins the product wiring to them."""
    script = INSTALLER.read_text(encoding="utf-8")

    initialize = _between(
        script,
        "function InitializeUninstall",
        "procedure CurUninstallStepChanged",
    )
    assert initialize.index("InitCortexUpgradeGuard;") < initialize.index(
        "UninstallMayProceed(UninstallSilent)"
    )
    uninstall = script[script.index("procedure CurUninstallStepChanged") :]
    order = [
        uninstall.index(call)
        for call in (
            "InitCortexUpgradeGuard;",
            "RestoreInterruptedUpgrade;",
            "RunCompanionUninstallCleanup;",
            "StopCortexDaemon;",
            "unregister --yes --clients all",
            "cortex.exe is missing",
            "RemoveRunningPrograms;",
        )
    ]
    assert order == sorted(order)


def test_installer_checks_the_sections_on_their_page_and_before_installing() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    assert '#include "section-list.iss"' in script
    next_click = _between(
        script, "function NextButtonClick", "function RunCortexDaemonStop"
    )
    prepare = _between(
        script, "function PrepareToInstall", "function NormalizePathEntry"
    )
    for body in (next_click, prepare):
        assert "CheckSectionList(SelectedSections, SectionList)" in body
    assert prepare.index("CheckSectionList") < prepare.index("StopCortexDaemon;")
    assert "SetSetupVariable('CORTEX_INDEX_SECTIONS', SectionList)" in script


def test_installer_shows_that_it_is_closing_cortex_only_with_a_window() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    cur_step = _between(script, "procedure CurStepChanged", "procedure CurPageChanged")

    assert cur_step.index("if not WizardSilent then") < cur_step.index(
        "CustomMessage('ClosingCortex')"
    )
    assert cur_step.index("WizardForm.Refresh;") < cur_step.index(
        "RetireInstalledVersion"
    )


def test_installer_says_when_the_team_profile_was_not_applied() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    failure = _between(script, "procedure MarkSetupFailure", "procedure RunCortexSetup")
    cur_step = _between(script, "procedure CurStepChanged", "procedure CurPageChanged")
    apply = _between(script, "procedure RunProfileApply", "procedure CurStepChanged")

    assert "if ProfilePending then" in failure
    assert "CustomMessage('ProfileNotApplied')" in failure
    assert cur_step.index("ProfilePending := ProfilePath <> '';") < cur_step.index(
        "RunCortexSetup;"
    )
    # A failure of the profile itself must not add that sentence.
    assert apply.index("ProfilePending := False;") < apply.index("MarkSetupFailure")
    assert 'cortex profile apply "%1"' in script


def test_upgrade_guard_protects_every_installed_item() -> None:
    guard = UPGRADE_GUARD.read_text(encoding="utf-8")

    for name in (
        '"cortex.exe"',
        '"CortexCompanion.exe"',
        '"ConfluenceRAGBuilder.Console.exe"',
        "'_internal'",
        "'Companion'",
        "'Converters'",
    ):
        assert name in guard
    # The user's folder may hold a licenses folder of its own: never moved or deleted.
    assert "'licenses'" not in guard
    for script in (INSTALLER, UPGRADE_GUARD):
        assert "{app}\\licenses." not in script.read_text(encoding="utf-8")
    uninstall_delete = INSTALLER.read_text(encoding="utf-8")
    uninstall_delete = uninstall_delete[
        uninstall_delete.index("[UninstallDelete]") : uninstall_delete.index("[Files]")
    ]
    assert "licenses" not in uninstall_delete


def test_upgrade_never_moves_or_deletes_the_models_folder() -> None:
    """A person may have saved a document there: Setup only writes in place."""
    assert "models'" not in UPGRADE_GUARD.read_text(encoding="utf-8")
    for script in (INSTALLER, UPGRADE_GUARD, UPGRADE_REHEARSAL):
        assert "models.retired" not in script.read_text(encoding="utf-8")


def test_the_reset_page_names_the_downloaded_confluence_pages() -> None:
    script = INSTALLER.read_text(encoding="utf-8")

    for language, words in (
        ("english", "downloaded Confluence pages"),
        ("french", "pages Confluence téléchargées"),
    ):
        line = re.search(rf"^{language}\.ReinstallSubCaption=(.*)$", script, re.MULTILINE)
        assert line is not None
        assert words in line.group(1)


def test_installer_hands_cortex_setup_an_existing_absolute_folder() -> None:
    """cortex setup refuses a missing folder, and runs from the application folder."""
    script = INSTALLER.read_text(encoding="utf-8")

    selected = script[
        script.index("function SelectedKnowledgeBasePath") : script.index(
            "function ResetConfigurationRequested"
        )
    ]
    assert "Result := ExpandFileName(Result);" in selected
    prepare = script[
        script.index("function PrepareToInstall") : script.index("function NormalizePathEntry")
    ]
    assert "KnowledgeBasePath := SelectedKnowledgeBasePath;" in prepare
    assert "ForceDirectories(KnowledgeBasePath)" in prepare


def _setup_prefix(script: str, name: str) -> str:
    found = re.search(rf"^\s*{name} = '([^']*)';", script, re.MULTILINE)
    assert found is not None, name
    return found.group(1)


def test_installer_reads_the_lines_cortex_setup_prints(
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = SETUP_OUTPUT.read_text(encoding="utf-8")
    result = setup_wizard.SetupResult(
        config_created=False,
        indexed=False,
        index_error=None,
        client_results=[
            setup_config.ClientResult("cursor", "SKIP", "client not installed"),
            setup_config.ClientResult("vscode", "FAIL", "access is denied"),
            setup_config.ClientResult("codex", "SKIP", "unreadable file"),
        ],
        reset=True,
    )
    setup_wizard._render_result(result, settings_problem="bad file")
    lines = capsys.readouterr().out.splitlines()
    setup_wizard._render_result(result)
    plain = capsys.readouterr().out.splitlines()

    def starting(name: str, output: list[str] = lines) -> list[str]:
        prefix = _setup_prefix(script, name)
        return [line for line in output if line.startswith(prefix)]

    assert starting("SetupResetDoneLine") == [setup_wizard.RESET_DONE_LINE]
    assert starting("SetupFailPrefix") == ["[FAIL] vscode: access is denied"]
    assert starting("SetupWarnPrefix") == ["[WARN] bad file"]
    assert starting("SetupNotInstalledPrefix") == [
        "[SKIP not installed] cursor: client not installed"
    ]
    assert starting("SetupSkipPrefix") == [
        "[SKIP] index skipped: the settings cannot be read",
        "[SKIP not installed] cursor: client not installed",
        "[SKIP] codex: unreadable file",
    ]
    assert _setup_prefix(script, "SetupNoIndexLine") == setup_wizard.NO_INDEX_LINE
    assert setup_wizard.NO_INDEX_LINE in plain


def test_installer_shows_why_setup_failed_and_what_it_left_out() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    output = SETUP_OUTPUT.read_text(encoding="utf-8")
    capture = output[output.index("function ExecCortexSetup") :]
    run = _between(script, "procedure RunCortexSetup", "procedure RunProfileApply")
    failure = _between(script, "procedure ReportSetupFailure", "procedure RunCortexSetup")
    remark = _between(output, "function IsSetupRemark", "function SetupLines")
    finished = _between(script, "procedure CurPageChanged", "procedure DeinitializeSetup")

    assert '#include "setup-output.iss"' in script
    assert "ExecCortexSetup(" in run
    assert "ExecAndCaptureOutput(" in capture
    # Without a capture the exit code alone still decides.
    assert "except" in capture and "Result := Exec(" in capture
    assert "LogSetupLines(Output.StdOut);" in run
    assert "SetupRemarks := SetupLines(Output.StdOut, False);" in run
    assert "if ResetConfiguration and not Reset then" in failure
    assert "Reset := ResetWasDone(Output.StdOut);" in failure
    assert "not StartsWith(SetupNotInstalledPrefix, Line)" in remark
    assert "(Line <> SetupNoIndexLine)" in remark
    assert "CustomMessage('SetupNotes')" in finished


def test_installer_page_choice_wins_over_the_reset_switch() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    requested = _between(
        script, "function ResetConfigurationRequested", "function KeepExistingConfiguration"
    )

    assert (
        "if (not WizardSilent) and ExistingConfigDetected then\n"
        "    Result := ReinstallPage.SelectedValueIndex = 1\n"
        "  else\n"
        "    Result := CommandLineSwitchPresent('RESETCONFIG');"
    ) in requested


def test_installer_refuses_a_documents_folder_in_the_data_home_before_installing() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    click = _between(script, "function NextButtonClick", "function RunCortexDaemonStop")

    assert "(CurPageID = KnowledgeBasePage.ID) and ResetConfigurationRequested" in click
    assert "InsideCortexDataFolder(SelectedKnowledgeBasePath)" in click
    assert click.index("InsideCortexDataFolder") < click.index("CurPageID <> SectionsPage.ID")


def test_installer_says_closed_sessions_without_a_number() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    messages = re.findall(r"^\w+\.SessionsClosed=(.*)$", script, re.MULTILINE)

    assert len(messages) == 2
    assert not any("%1" in message for message in messages)
    # The number stays in the Setup log.
    assert "Log('Cortex sessions closed: ' + IntToStr(GuardClosedSessions));" in script


def test_installer_shows_the_whole_refusal_of_a_long_path(tmp_path: Path) -> None:
    script = SETUP_OUTPUT.read_text(encoding="utf-8")
    found = re.search(r"^\s*SetupShownLineLength = (\d+);", script, re.MULTILINE)
    assert found is not None
    environ = {"LOCALAPPDATA": str(tmp_path)}
    data_home = tmp_path / "Cortex"
    data_home.mkdir()
    (data_home / "stray").write_text("mine", encoding="utf-8")
    refusal = reset_refusal(environ, tmp_path / "absent.toml")
    assert refusal is not None
    longest = refusal.replace(str(data_home / "stray"), "x" * 120)

    assert len(f"[FAIL] {longest}") <= int(found.group(1))
