; Copyright 2026 Julien Bombled
;
; Licensed under the Apache License, Version 2.0 (the "License");
; you may not use this file except in compliance with the License.
; You may obtain a copy of the License at
;
;     http://www.apache.org/licenses/LICENSE-2.0
;
; Unless required by applicable law or agreed to in writing, software
; distributed under the License is distributed on an "AS IS" BASIS,
; WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
; See the License for the specific language governing permissions and
; limitations under the License.

; A small installer that runs the upgrade routine of the real one on stand-in
; programs, inside the folders given by /DIR and /GUARDDATA only. Built and
; driven by tests/test_installer_upgrade_rehearsal.py.

#ifndef PayloadDir
  #error PayloadDir must be provided by the rehearsal test
#endif
#ifndef PayloadVersion
  #error PayloadVersion must be provided by the rehearsal test
#endif
; The stand-in programs never share a name with a program of an installed Cortex.
#ifndef GuardCortexExe
  #error GuardCortexExe must be provided by the rehearsal test
#endif
#ifndef GuardCompanionExe
  #error GuardCompanionExe must be provided by the rehearsal test
#endif
#ifndef GuardConverterExe
  #error GuardConverterExe must be provided by the rehearsal test
#endif

[Setup]
AppId=CortexUpgradeRehearsal
AppName=Cortex upgrade rehearsal
AppVersion={#PayloadVersion}
DefaultDirName={tmp}\app
UsePreviousAppDir=no
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
CreateUninstallRegKey=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
SetupMutex=CortexUpgradeRehearsal
OutputBaseFilename=rehearsal
Compression=none
SetupLogging=yes

[CustomMessages]
UpgradeBlockedItem=Setup could not replace %1 because it is in use.
UpgradeBlockedProgram=Still running: %1 (process %2).
UpgradeRestored=The previous version is back in place.
UpgradeRestoreFailed=Setup could not put the previous version back completely.
IndexUpdateRunning=An index update is running.
UninstallIndexUpdateRunning=An index update is running. Uninstall anyway?
SectionsFailed=Enter at least one section folder.
SectionNameRefused="%1" cannot be used as a section.
PackagedAppRefused=Setup was started from inside a packaged application.
SessionsClosed=Sessions closed: %1.

[UninstallDelete]
Type: files; Name: "{app}\upgrade-state.ini*"
Type: filesandordirs; Name: "{app}\{#GuardCortexExe}.retired*"
Type: filesandordirs; Name: "{app}\_internal.retired*"
Type: filesandordirs; Name: "{app}\Companion.retired*"
Type: filesandordirs; Name: "{app}\Converters.retired*"
Type: filesandordirs; Name: "{code:DataDir}\models.retired*"

[Files]
Source: "{#PayloadDir}\cortex\*"; DestDir: "{app}"; Excludes: "\{#GuardCortexExe}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\companion\*"; DestDir: "{app}\Companion"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\converters\*"; DestDir: "{app}\Converters"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#PayloadDir}\models\*"; DestDir: "{code:DataDir}\models"; Flags: ignoreversion recursesubdirs createallsubdirs
#ifdef CopyFault
; The test puts a folder where this file must go: a copy that fails half way.
Source: "{#PayloadDir}\cortex\_internal\version.txt"; DestDir: "{code:DataDir}"; DestName: "copy-fault"; Flags: ignoreversion
#endif
Source: "{#PayloadDir}\cortex\{#GuardCortexExe}"; DestDir: "{app}"; Flags: ignoreversion; BeforeInstall: PauseBeforeProgram

[Run]
; Like the Companion of the real installer: a program started once Setup is done.
Filename: "{app}\{#GuardCortexExe}"; Parameters: "--environment ""{code:DataDir}\environment.txt"""; Flags: postinstall waituntilterminated

[Code]
#include "upgrade-guard.iss"
#include "setup-environment.iss"
#include "section-list.iss"
#include "setup-output.iss"

const
  HoldPollMs = 100;
  HoldPolls = 600;

function DataDir(Param: String): String;
begin
  Result := ExpandConstant('{param:GUARDDATA|}');
end;

procedure PauseBeforeProgram;
begin
#ifdef PauseBeforeProgram
  SaveStringToFile(AddBackslash(DataDir('')) + 'paused', 'paused', False);
  Sleep({#PauseBeforeProgram});
#endif
end;

{ Lets the test act between the checks and the upgrade itself. }
procedure HoldBeforeRetire;
var
  Poll: Integer;
begin
  if ExpandConstant('{param:HOLDBEFORERETIRE|}') = '' then
    Exit;
  SaveStringToFile(AddBackslash(DataDir('')) + 'holding', 'holding', False);
  for Poll := 1 to HoldPolls do
  begin
    if FileExists(AddBackslash(DataDir('')) + 'resume') then
      Exit;
    Sleep(HoldPollMs);
  end;
end;

function InitializeSetup: Boolean;
begin
  { Never write anywhere the caller did not name. }
  Result := (DataDir('') <> '') and (ExpandConstant('{param:DIR|}') <> '');
end;

procedure InitRehearsalGuard;
begin
  InitUpgradeGuard(
    ExpandConstant('{app}'),
    DataDir(''),
    AddBackslash(DataDir('')) + 'chroma_db.write.lock'
  );
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Sections: String;
begin
  Result := '';
  if ExpandConstant('{param:SECTIONS|}') <> '' then
  begin
    Result := CheckSectionList(ExpandConstant('{param:SECTIONS|}'), Sections);
    if Result <> '' then
      Exit;
    Log('Sections: [' + Sections + ']');
  end;
  if StartedInsidePackagedApp(DataDir('')) then
  begin
    Result := CustomMessage('PackagedAppRefused');
    Exit;
  end;
  InitRehearsalGuard;
  Result := PrepareUpgrade;
end;

{ Reads a stand-in for cortex setup the way the product installer does. }
procedure ReadSetupStandIn;
var
  Output: TExecOutput;
  Captured: Boolean;
  ResultCode: Integer;
begin
  if ExpandConstant('{param:SETUPSTUB|}') = '' then
    Exit;
  if not ExecCortexSetup(
    ExpandConstant('{param:SETUPSTUB|}'),
    ExpandConstant('{param:STUBEXIT|0}') + ' "' +
      AddBackslash(DataDir('')) + 'grandchild.pid"',
    ResultCode, Output, Captured
  ) then
  begin
    Log('Stand-in not started');
    Exit;
  end;
  Log('Stand-in exit code: ' + IntToStr(ResultCode));
  if not Captured then
    Exit;
  LogSetupLines(Output.StdOut);
  LogSetupLines(Output.StdErr);
  if ResetWasDone(Output.StdOut) then
    Log('Reset done: yes');
  Log('Failures shown: <' + SetupLines(Output.StdOut, True) + '>');
  Log('Remarks shown: <' + SetupLines(Output.StdOut, False) + '>');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Blocked: String;
begin
  if CurStep = ssInstall then
  begin
    HoldBeforeRetire;
    Blocked := RetireInstalledVersion;
    if Blocked <> '' then
    begin
      SuppressibleMsgBox(Blocked, mbError, MB_OK, IDOK);
      Abort;
    end;
  end;
  if CurStep = ssPostInstall then
  begin
    CommitUpgrade;
    if InstalledProgramReplaced then
      Log('Installed program replaced: yes')
    else
      Log('Installed program replaced: no');
    if GuardClosedSessions > 0 then
      Log(FmtMessage(CustomMessage('SessionsClosed'), [IntToStr(GuardClosedSessions)]));
    SetSetupVariable('CORTEX_KB_PATH', ExpandConstant('{app}'));
    SetSetupVariable('CORTEX_INDEX_MODE', 'sections');
    SetSetupVariable('CORTEX_INDEX_SECTIONS', 'notes');
    SetSetupVariable('CORTEX_SERVER_MODE', 'shared');
    RestoreSetupVariables;
    ReadSetupStandIn;
  end;
end;

procedure DeinitializeSetup;
begin
  AbandonUpgrade;
end;

function InitializeUninstall: Boolean;
begin
  InitRehearsalGuard;
  Result := UninstallMayProceed(UninstallSilent);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep <> usUninstall then
    Exit;
  InitRehearsalGuard;
  RestoreInterruptedUpgrade;
  { Where the real uninstaller runs the program to unregister the clients. }
  if FileExists(ExpandConstant('{app}\{#GuardCortexExe}')) then
    Log('Program present before the clean-up: yes')
  else
    Log('Program present before the clean-up: no');
  RemoveRunningPrograms;
end;
