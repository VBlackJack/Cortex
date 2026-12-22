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
UpgradeRestoreFailed=Setup could not put the previous version back completely.
IndexUpdateRunning=An index update is running.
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

[Code]
#include "upgrade-guard.iss"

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
begin
  if StartedInsidePackagedApp(DataDir('')) then
  begin
    Result := CustomMessage('PackagedAppRefused');
    Exit;
  end;
  InitRehearsalGuard;
  Result := PrepareUpgrade;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Blocked: String;
begin
  if CurStep = ssInstall then
  begin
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
  end;
end;

procedure DeinitializeSetup;
begin
  AbandonUpgrade;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep <> usUninstall then
    Exit;
  InitRehearsalGuard;
  RemoveRunningPrograms;
end;
