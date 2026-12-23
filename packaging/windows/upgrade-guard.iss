// Copyright 2026 Julien Bombled
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Upgrade as one reversible step. Included inside the [Code] section of the
// installer and of the upgrade rehearsal. Pascal code only, no wizard object,
// so that the uninstaller can use it too.
//
// The including script calls InitUpgradeGuard first and provides the custom
// messages UpgradeBlockedItem, UpgradeBlockedProgram, UpgradeRestored,
// UpgradeRestoreFailed, SessionsClosed, IndexUpdateRunning and
// UninstallIndexUpdateRunning.

// File names and delays. The rehearsal overrides the program names, so that no
// rehearsal can ever match a program of an installed Cortex.
#ifndef GuardCortexExe
  #define GuardCortexExe "cortex.exe"
#endif
#ifndef GuardCompanionExe
  #define GuardCompanionExe "CortexCompanion.exe"
#endif
#ifndef GuardConverterExe
  #define GuardConverterExe "ConfluenceRAGBuilder.Console.exe"
#endif
#ifndef GuardRetireTimeoutMs
  #define GuardRetireTimeoutMs "30000"
#endif
#ifndef GuardLockWaitMs
  #define GuardLockWaitMs "5000"
#endif

const
  GuardCortexExeName = '{#GuardCortexExe}';
  GuardCompanionExeName = '{#GuardCompanionExe}';
  GuardConverterExeName = '{#GuardConverterExe}';
  GuardRuntimeDirName = '_internal';
  GuardCompanionDirName = 'Companion';
  GuardConvertersDirName = 'Converters';
  GuardModelsDirName = 'models';
  GuardMarkerName = 'upgrade-state.ini';
  { With the program, the sign that a folder holds an installation. }
  GuardUninstallerName = 'unins000.exe';
  GuardMarkerDraftSuffix = '.new';
  GuardMarkerSection = 'retired';
  GuardRetiredSuffix = '.retired';
  { What Setup leaves behind when it is killed while writing a file. }
  GuardPartialCopyPattern = 'is-*.tmp';
  GuardMaxRetiredNames = 20;
  GuardItemCount = 5;
  GuardModelsItem = 4;
  GuardRetireTimeout = {#GuardRetireTimeoutMs};
  GuardLockWait = {#GuardLockWaitMs};
  GuardParentExitWaitMs = 3000;
  GuardTerminateWaitMs = 5000;
  GuardRetryMs = 250;
  GuardRestoreAttempts = 20;
  GuardMaxPathChars = 1024;

  GuardSnapshotProcesses = $00000002;
  GuardProcessTerminate = $00000001;
  GuardProcessQueryLimited = $00001000;
  GuardSynchronize = $00100000;
  GuardWaitSignaled = 0;
  GuardInvalidHandle = $FFFFFFFF;
  GuardGenericReadWrite = $C0000000;
  GuardShareAll = $00000007;
  GuardOpenExisting = 3;
  GuardBackupSemantics = $02000000;

type
  TGuardProcessEntry = record
    dwSize: DWORD;
    cntUsage: DWORD;
    th32ProcessID: DWORD;
    th32DefaultHeapID: DWORD;
    th32ModuleID: DWORD;
    cntThreads: DWORD;
    th32ParentProcessID: DWORD;
    pcPriClassBase: Longint;
    dwFlags: DWORD;
    szExeFile: array[0..259] of Char;
  end;

  TGuardProcess = record
    Handle: THandle;
    Name: String;
    Id: DWORD;
    ParentId: DWORD;
    IsCortex: Boolean;
  end;

var
  GuardAppDir: String;
  GuardDataDir: String;
  GuardLockPath: String;
  GuardRetired: Boolean;
  GuardFoundProgram: Boolean;
  GuardClosedSessions: Integer;
  GuardBlockerName: String;
  GuardBlockerId: DWORD;

function GuardCreateSnapshot(Flags, ProcessId: DWORD): THandle;
  external 'CreateToolhelp32Snapshot@kernel32.dll stdcall';
function GuardProcessFirst(Snapshot: THandle; var Entry: TGuardProcessEntry): BOOL;
  external 'Process32FirstW@kernel32.dll stdcall';
function GuardProcessNext(Snapshot: THandle; var Entry: TGuardProcessEntry): BOOL;
  external 'Process32NextW@kernel32.dll stdcall';
function GuardOpenProcess(Access: DWORD; Inherit: BOOL; ProcessId: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function GuardQueryImageName(Process: THandle; Flags: DWORD; ExeName: String;
  var Size: DWORD): BOOL;
  external 'QueryFullProcessImageNameW@kernel32.dll stdcall';
function GuardTerminateProcess(Process: THandle; ExitCode: DWORD): BOOL;
  external 'TerminateProcess@kernel32.dll stdcall';
function GuardWaitForObject(Handle: THandle; Milliseconds: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function GuardCloseHandle(Handle: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';
function GuardTickCount: DWORD;
  external 'GetTickCount@kernel32.dll stdcall';
function GuardCreateFile(FileName: String; Access, Share, Security, Disposition,
  Flags, Template: DWORD): THandle;
  external 'CreateFileW@kernel32.dll stdcall';
function GuardLockFile(Handle: THandle; OffsetLow, OffsetHigh, LengthLow,
  LengthHigh: DWORD): BOOL;
  external 'LockFile@kernel32.dll stdcall';
function GuardUnlockFile(Handle: THandle; OffsetLow, OffsetHigh, LengthLow,
  LengthHigh: DWORD): BOOL;
  external 'UnlockFile@kernel32.dll stdcall';
function GuardFinalPath(Handle: THandle; FilePath: String; Size, Flags: DWORD): DWORD;
  external 'GetFinalPathNameByHandleW@kernel32.dll stdcall';
function GuardLongPath(ShortPath, LongPath: String; Size: DWORD): DWORD;
  external 'GetLongPathNameW@kernel32.dll stdcall';

procedure InitUpgradeGuard(const AppDir, DataDir, LockPath: String);
begin
  GuardAppDir := RemoveBackslashUnlessRoot(AppDir);
  GuardDataDir := RemoveBackslashUnlessRoot(DataDir);
  GuardLockPath := LockPath;
end;

{ The licenses folder is deliberately not listed: the folder the user picked may
  hold one of its own, so Setup never moves or deletes it. Its texts are small,
  never locked and overwritten in place, so after a restored upgrade they may be
  those of the newer version. }
function GuardItemName(Index: Integer): String;
begin
  case Index of
    0: Result := GuardCortexExeName;
    1: Result := GuardRuntimeDirName;
    2: Result := GuardCompanionDirName;
    3: Result := GuardConvertersDirName;
  else
    Result := GuardModelsDirName;
  end;
end;

function GuardItemRoot(Index: Integer): String;
begin
  if Index = GuardModelsItem then
    Result := GuardDataDir
  else
    Result := GuardAppDir;
end;

function GuardItemPath(Index: Integer): String;
begin
  Result := AddBackslash(GuardItemRoot(Index)) + GuardItemName(Index);
end;

function GuardPathExists(const Path: String): Boolean;
begin
  Result := FileExists(Path) or DirExists(Path);
end;

function GuardDeletePath(const Path: String): Boolean;
begin
  if DirExists(Path) then
    DelTree(Path, True, True, True)
  else if FileExists(Path) then
    DeleteFile(Path);
  Result := not GuardPathExists(Path);
end;

function GuardMarkerPath: String;
begin
  Result := AddBackslash(GuardAppDir) + GuardMarkerName;
end;

function GuardRetiredName(Index, Number: Integer): String;
begin
  Result := GuardItemName(Index) + GuardRetiredSuffix;
  if Number > 0 then
    Result := Result + '-' + IntToStr(Number);
end;

{ The first name that is free, or that a leftover holds but can give back. }
function GuardFreeRetiredName(Index: Integer): String;
var
  Number: Integer;
begin
  for Number := 0 to GuardMaxRetiredNames do
  begin
    Result := GuardRetiredName(Index, Number);
    if GuardDeletePath(AddBackslash(GuardItemRoot(Index)) + Result) then
      Exit;
  end;
end;

{ A name nothing holds. Deletes nothing: during a restore the other retired
  names hold the version being brought back. }
function GuardUnusedRetiredName(Index: Integer): String;
var
  Number: Integer;
begin
  for Number := 0 to GuardMaxRetiredNames do
  begin
    Result := GuardRetiredName(Index, Number);
    if not GuardPathExists(AddBackslash(GuardItemRoot(Index)) + Result) then
      Exit;
  end;
end;

function GuardExpandedPath(const Path: String): String;
var
  Buffer: String;
  Size: DWORD;
begin
  Result := Path;
  SetLength(Buffer, GuardMaxPathChars);
  Size := GuardLongPath(Path, Buffer, GuardMaxPathChars);
  if (Size > 0) and (Size < GuardMaxPathChars) then
    Result := Copy(Buffer, 1, Size);
end;

{ The path Windows really resolves a folder to, or an empty text. }
function GuardResolvedFolder(const Folder: String): String;
var
  Handle: THandle;
  Buffer: String;
  Size: DWORD;
begin
  Result := '';
  Handle := GuardCreateFile(
    Folder, 0, GuardShareAll, 0, GuardOpenExisting, GuardBackupSemantics, 0);
  if Handle = GuardInvalidHandle then
    Exit;
  SetLength(Buffer, GuardMaxPathChars);
  Size := GuardFinalPath(Handle, Buffer, GuardMaxPathChars, 0);
  GuardCloseHandle(Handle);
  if (Size = 0) or (Size >= GuardMaxPathChars) then
    Exit;
  Result := Copy(Buffer, 1, Size);
  if Pos('\\?\', Result) = 1 then
    Delete(Result, 1, 4);
end;

function GuardIsUnderAppDir(const Path: String): Boolean;
var
  Candidate: String;
  Resolved: String;
begin
  Candidate := Lowercase(GuardExpandedPath(Path));
  Result := Pos(Lowercase(AddBackslash(GuardExpandedPath(GuardAppDir))), Candidate) = 1;
  if not Result then
  begin
    Resolved := GuardResolvedFolder(GuardAppDir);
    if Resolved <> '' then
      Result := Pos(Lowercase(AddBackslash(Resolved)), Candidate) = 1;
  end;
end;

function GuardWithoutRetiredSuffix(const Name: String): String;
var
  Position: Integer;
begin
  Result := Name;
  Position := Pos(GuardRetiredSuffix, Lowercase(Name));
  if Position > 0 then
    Result := Copy(Name, 1, Position - 1);
end;

function GuardIsKnownName(const Name: String): Boolean;
var
  Base: String;
begin
  Base := GuardWithoutRetiredSuffix(Name);
  Result :=
    (CompareText(Base, GuardCortexExeName) = 0) or
    (CompareText(Base, GuardCompanionExeName) = 0) or
    (CompareText(Base, GuardConverterExeName) = 0);
end;

function GuardEntryName(const Entry: TGuardProcessEntry): String;
var
  Index: Integer;
begin
  Result := '';
  Index := 0;
  while (Index < 260) and (Entry.szExeFile[Index] <> #0) do
  begin
    Result := Result + Entry.szExeFile[Index];
    Index := Index + 1;
  end;
end;

function GuardImagePath(Process: THandle): String;
var
  Buffer: String;
  Size: DWORD;
begin
  Result := '';
  SetLength(Buffer, GuardMaxPathChars);
  Size := GuardMaxPathChars;
  if GuardQueryImageName(Process, 0, Buffer, Size) then
    Result := Copy(Buffer, 1, Size);
end;

{ A program is ours only when its full path lies in the application folder. A
  Cortex that runs from any other folder is left alone. }
function GuardIsOurProgram(const Path: String): Boolean;
begin
  Result := (Path <> '') and GuardIsKnownName(ExtractFileName(Path)) and
    GuardIsUnderAppDir(Path);
end;

procedure GuardAddProcess(var List: array of TGuardProcess;
  const Entry: TGuardProcessEntry);
var
  Handle: THandle;
  Path: String;
  Count: Integer;
begin
  Handle := GuardOpenProcess(
    GuardProcessTerminate or GuardProcessQueryLimited or GuardSynchronize,
    False, Entry.th32ProcessID);
  if Handle = 0 then
  begin
    { It cannot be closed; remember it so that a failure can name it. }
    Handle := GuardOpenProcess(GuardProcessQueryLimited, False, Entry.th32ProcessID);
    if Handle <> 0 then
    begin
      Path := GuardImagePath(Handle);
      if GuardIsOurProgram(Path) then
      begin
        GuardBlockerName := ExtractFileName(Path);
        GuardBlockerId := Entry.th32ProcessID;
      end;
      GuardCloseHandle(Handle);
    end;
    Exit;
  end;
  Path := GuardImagePath(Handle);
  if not GuardIsOurProgram(Path) then
  begin
    GuardCloseHandle(Handle);
    Exit;
  end;
  Count := GetArrayLength(List);
  SetArrayLength(List, Count + 1);
  List[Count].Handle := Handle;
  List[Count].Name := ExtractFileName(Path);
  List[Count].Id := Entry.th32ProcessID;
  List[Count].ParentId := Entry.th32ParentProcessID;
  List[Count].IsCortex := CompareText(
    GuardWithoutRetiredSuffix(ExtractFileName(Path)), GuardCortexExeName) = 0;
end;

function GuardIndexOfProcess(const List: array of TGuardProcess; Id: DWORD): Integer;
var
  Index: Integer;
begin
  Result := -1;
  for Index := 0 to GetArrayLength(List) - 1 do
    if List[Index].Id = Id then
    begin
      Result := Index;
      Exit;
    end;
end;

procedure GuardStopProcess(const Item: TGuardProcess);
begin
  if GuardWaitForObject(Item.Handle, 0) <> GuardWaitSignaled then
    GuardTerminateProcess(Item.Handle, 1);
end;

{ Close every program of this installation, each one through the handle its
  path was read from. A child whose parent is also listed goes first, so that an
  older one-file parent can remove its temporary folder by itself. }
procedure TerminateKnownPrograms;
var
  List: array of TGuardProcess;
  Entry: TGuardProcessEntry;
  Snapshot: THandle;
  Found: BOOL;
  Index, Parent: Integer;
  Start: DWORD;
begin
  SetArrayLength(List, 0);
  Snapshot := GuardCreateSnapshot(GuardSnapshotProcesses, 0);
  if Snapshot = GuardInvalidHandle then
    Exit;
  Entry.dwSize := SizeOf(Entry);
  Found := GuardProcessFirst(Snapshot, Entry);
  while Found do
  begin
    if GuardIsKnownName(GuardEntryName(Entry)) then
      GuardAddProcess(List, Entry);
    Found := GuardProcessNext(Snapshot, Entry);
  end;
  GuardCloseHandle(Snapshot);

  Start := GuardTickCount;
  for Index := 0 to GetArrayLength(List) - 1 do
  begin
    Parent := GuardIndexOfProcess(List, List[Index].ParentId);
    if Parent >= 0 then
      GuardStopProcess(List[Index]);
  end;
  for Index := 0 to GetArrayLength(List) - 1 do
  begin
    Parent := GuardIndexOfProcess(List, List[Index].ParentId);
    if Parent >= 0 then
      while (GuardWaitForObject(List[Parent].Handle, 0) <> GuardWaitSignaled) and
            (GuardTickCount - Start < GuardParentExitWaitMs) do
        Sleep(GuardRetryMs);
  end;
  for Index := 0 to GetArrayLength(List) - 1 do
    GuardStopProcess(List[Index]);

  for Index := 0 to GetArrayLength(List) - 1 do
  begin
    if GuardWaitForObject(List[Index].Handle, GuardTerminateWaitMs) <> GuardWaitSignaled then
    begin
      GuardBlockerName := List[Index].Name;
      GuardBlockerId := List[Index].Id;
      Log('Cortex upgrade: could not close process ' + IntToStr(List[Index].Id) + '.');
    end
    else
    begin
      Log('Cortex upgrade: closed process ' + IntToStr(List[Index].Id) + '.');
      { A parent and child pair is one session. }
      Parent := GuardIndexOfProcess(List, List[Index].ParentId);
      if List[Index].IsCortex and (Parent < 0) then
        GuardClosedSessions := GuardClosedSessions + 1;
    end;
  end;
  for Index := 0 to GetArrayLength(List) - 1 do
    GuardCloseHandle(List[Index].Handle);
end;

{ Bring the retired version back. Safe to run twice, and after a power cut at
  any step: only a pair whose retired item exists is touched. The program goes
  back last, so no client can start an incomplete version. }
function RestoreRetiredVersion: Boolean;
var
  Index, Attempt: Integer;
  Original, Retired, Name: String;
begin
  Result := True;
  if not FileExists(GuardMarkerPath) then
  begin
    GuardRetired := False;
    Exit;
  end;
  TerminateKnownPrograms;
  DelTree(AddBackslash(GuardAppDir) + GuardPartialCopyPattern, False, True, False);
  for Index := GuardItemCount - 1 downto 0 do
  begin
    Name := GetIniString(GuardMarkerSection, GuardItemName(Index), '', GuardMarkerPath);
    Retired := AddBackslash(GuardItemRoot(Index)) + Name;
    if (Name = '') or not GuardPathExists(Retired) then
      Continue;
    Original := GuardItemPath(Index);
    for Attempt := 1 to GuardRestoreAttempts do
    begin
      if not GuardDeletePath(Original) then
        RenameFile(Original,
          AddBackslash(GuardItemRoot(Index)) + GuardUnusedRetiredName(Index));
      if not GuardPathExists(Original) then
        if RenameFile(Retired, Original) then
          Break;
      TerminateKnownPrograms;
      Sleep(GuardRetryMs);
    end;
    if GuardPathExists(Retired) then
    begin
      Log('Cortex upgrade: could not restore ' + Original + '.');
      Result := False;
    end
    else
      Log('Cortex upgrade: restored ' + Original + '.');
  end;
  if Result then
  begin
    DeleteFile(GuardMarkerPath);
    GuardRetired := False;
  end;
end;

function GuardWriteMarker(const Names: array of String): Boolean;
var
  Content: String;
  Draft: String;
  Index: Integer;
begin
  Content := '[' + GuardMarkerSection + ']' + #13#10;
  for Index := 0 to GuardItemCount - 1 do
    Content := Content + GuardItemName(Index) + '=' + Names[Index] + #13#10;
  Draft := GuardMarkerPath + GuardMarkerDraftSuffix;
  Result := SaveStringToFile(Draft, Content, False) and
    RenameFile(Draft, GuardMarkerPath);
end;

{ What is said once the previous version is complete again. }
function GuardRestoredText: String;
begin
  Result := CustomMessage('UpgradeRestored');
  if GuardClosedSessions > 0 then
    Result := Result + #13#10 +
      FmtMessage(CustomMessage('SessionsClosed'), [IntToStr(GuardClosedSessions)]);
end;

{ Built after the restore, so that it says how that ended. The blocking program
  is passed in: the restore closes programs again and may find another one. }
function GuardBlockedText(const Item, Blocker: String; BlockerId: DWORD;
  Restored: Boolean): String;
begin
  Result := FmtMessage(CustomMessage('UpgradeBlockedItem'), [Item]);
  if Blocker <> '' then
    Result := Result + #13#10 + FmtMessage(CustomMessage('UpgradeBlockedProgram'), [
      Blocker, IntToStr(BlockerId)]);
  if Restored then
    Result := Result + #13#10 + GuardRestoredText
  else
    Result := Result + #13#10 + CustomMessage('UpgradeRestoreFailed');
end;

{ True while another program holds the index write lock after the whole wait. }
function IndexUpdateRunning: Boolean;
var
  Handle: THandle;
  Start: DWORD;
begin
  Start := GuardTickCount;
  while True do
  begin
    Result := False;
    if not FileExists(GuardLockPath) then
      Exit;
    Handle := GuardCreateFile(
      GuardLockPath, GuardGenericReadWrite, GuardShareAll, 0, GuardOpenExisting, 0, 0);
    if Handle <> GuardInvalidHandle then
    begin
      if GuardLockFile(Handle, 0, 0, 1, 0) then
      begin
        GuardUnlockFile(Handle, 0, 0, 1, 0);
        GuardCloseHandle(Handle);
        Exit;
      end;
      GuardCloseHandle(Handle);
    end;
    Result := True;
    if GuardTickCount - Start >= GuardLockWait then
      Exit;
    Sleep(GuardRetryMs);
  end;
end;

{ True when this run found an installed program to replace; a leftover folder or
  an uninstalled version does not count. Known once RetireInstalledVersion ran. }
function InstalledProgramReplaced: Boolean;
begin
  Result := GuardFoundProgram;
end;

{ Move the installed version aside. Returns an empty text on success. On failure
  the version is put back and the text says what is in the way. }
function RetireInstalledVersion: String;
var
  Names: array of String;
  Done: array of Boolean;
  Index: Integer;
  Present: Boolean;
  Pending: String;
  Blocker: String;
  BlockerId: DWORD;
  Start: DWORD;
begin
  Result := '';
  { An update may have started since the first test. }
  if IndexUpdateRunning then
  begin
    Result := CustomMessage('IndexUpdateRunning');
    Exit;
  end;
  SetArrayLength(Names, GuardItemCount);
  SetArrayLength(Done, GuardItemCount);
  Present := False;
  GuardFoundProgram := FileExists(GuardItemPath(0));
  { Without an installation here, folders of these names belong to the user:
    nothing is moved and the copy writes beside what is there. }
  if not GuardFoundProgram and
     not FileExists(AddBackslash(GuardAppDir) + GuardUninstallerName) then
    Exit;
  for Index := 0 to GuardItemCount - 1 do
  begin
    Done[Index] := not GuardPathExists(GuardItemPath(Index));
    if not Done[Index] then
      Present := True;
  end;
  if not Present then
    Exit;
  for Index := 0 to GuardItemCount - 1 do
    Names[Index] := GuardFreeRetiredName(Index);
  if not ForceDirectories(GuardAppDir) or not GuardWriteMarker(Names) then
  begin
    Result := GuardBlockedText(
      GuardMarkerPath, GuardBlockerName, GuardBlockerId, True);
    Exit;
  end;
  GuardRetired := True;

  Start := GuardTickCount;
  while True do
  begin
    Pending := '';
    GuardBlockerName := '';
    if not Done[0] then
      Done[0] := RenameFile(GuardItemPath(0),
        AddBackslash(GuardItemRoot(0)) + Names[0]);
    TerminateKnownPrograms;
    if not Done[0] then
      Pending := GuardItemPath(0)
    else
      for Index := 1 to GuardItemCount - 1 do
      begin
        if not Done[Index] then
          Done[Index] := RenameFile(GuardItemPath(Index),
            AddBackslash(GuardItemRoot(Index)) + Names[Index]);
        if not Done[Index] and (Index <> GuardModelsItem) then
          Pending := GuardItemPath(Index);
      end;
    if Pending = '' then
      Break;
    if GuardTickCount - Start >= GuardRetireTimeout then
    begin
      Blocker := GuardBlockerName;
      BlockerId := GuardBlockerId;
      Result := GuardBlockedText(Pending, Blocker, BlockerId, RestoreRetiredVersion);
      Log('Cortex upgrade: ' + Result);
      Exit;
    end;
    Sleep(GuardRetryMs);
  end;
  { A program started from a folder just before it was renamed. }
  TerminateKnownPrograms;
  if not Done[GuardModelsItem] then
    Log('Cortex upgrade: ' + GuardItemPath(GuardModelsItem) +
      ' is in use; it will be overwritten in place.');
  Log('Cortex upgrade: the installed version is set aside.');
end;

{ The new version is complete. The marker goes first: once it is gone nothing
  may be restored from a partly deleted item. }
procedure CommitUpgrade;
var
  Index, Number: Integer;
  Leftover: String;
begin
  GuardRetired := False;
  if FileExists(GuardMarkerPath) and not DeleteFile(GuardMarkerPath) then
  begin
    Log('Cortex upgrade: could not delete ' + GuardMarkerPath + '.');
    Exit;
  end;
  for Index := 0 to GuardItemCount - 1 do
    for Number := 0 to GuardMaxRetiredNames do
    begin
      Leftover := AddBackslash(GuardItemRoot(Index)) + GuardRetiredName(Index, Number);
      if not GuardDeletePath(Leftover) then
        Log('Cortex upgrade: ' + Leftover + ' stays until the next run.');
    end;
end;

{ Called when Setup ends, whatever the outcome. }
procedure AbandonUpgrade;
begin
  if not GuardRetired then
    Exit;
  Log('Cortex upgrade: Setup did not finish; restoring the previous version.');
  if not RestoreRetiredVersion then
    SuppressibleMsgBox(
      CustomMessage('UpgradeRestoreFailed'), mbError, MB_OK, IDOK)
  else if GuardClosedSessions > 0 then
  begin
    Log('Cortex upgrade: ' + GuardRestoredText);
    SuppressibleMsgBox(GuardRestoredText, mbInformation, MB_OK, IDOK);
  end;
end;

{ Checks that precede any change: finish a previous interrupted upgrade, then
  refuse while the index is being written. Returns an empty text to go on. }
function PrepareUpgrade: String;
begin
  Result := '';
  if FileExists(GuardMarkerPath) then
  begin
    Log('Cortex upgrade: a previous upgrade was interrupted; restoring it first.');
    if not RestoreRetiredVersion then
    begin
      Result := CustomMessage('UpgradeRestoreFailed');
      Exit;
    end;
  end;
  if IndexUpdateRunning then
    Result := CustomMessage('IndexUpdateRunning');
end;

{ Uninstall: an index update in progress is worth a question. A silent uninstall
  waits, then goes on: it must not be blocked for ever by data that Cortex can
  build again. }
function UninstallMayProceed(Silent: Boolean): Boolean;
begin
  Result := True;
  if not IndexUpdateRunning then
    Exit;
  if Silent then
    Log('Cortex uninstall: an index update is running; continuing.')
  else
    Result := SuppressibleMsgBox(
      CustomMessage('UninstallIndexUpdateRunning'),
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
end;

{ Uninstall, before anything runs a program of the installation: an interrupted
  upgrade left it under other names. A failure never stops the uninstall. }
procedure RestoreInterruptedUpgrade;
begin
  if not FileExists(GuardMarkerPath) then
    Exit;
  Log('Cortex uninstall: a previous upgrade was interrupted; restoring it first.');
  if not RestoreRetiredVersion then
    Log('Cortex uninstall: the previous version is not complete; continuing.');
end;

{ Uninstall: a client that relaunches the program must not keep the folder. }
procedure RemoveRunningPrograms;
var
  Retired: String;
  Start: DWORD;
begin
  Retired := AddBackslash(GuardAppDir) + GuardFreeRetiredName(0);
  if FileExists(GuardItemPath(0)) then
    if not RenameFile(GuardItemPath(0), Retired) then
      Log('Cortex uninstall: could not rename ' + GuardItemPath(0) + '.');
  Start := GuardTickCount;
  repeat
    TerminateKnownPrograms;
    if GuardDeletePath(Retired) then
      Exit;
    Sleep(GuardRetryMs);
  until GuardTickCount - Start >= GuardRetireTimeout;
  Log('Cortex uninstall: ' + Retired + ' could not be deleted.');
end;

{ An application packaged for the Store gives the programs it starts a private
  copy of AppData: an install made from there would be invisible elsewhere. }
function StartedInsidePackagedApp(const RoamingDir: String): Boolean;
var
  Folder: String;
  Resolved: String;
begin
  Result := False;
#ifdef GuardSkipPackagedAppTest
  { The rehearsal may itself be started from inside such an application. }
  Exit;
#endif
  Folder := AddBackslash(RoamingDir) + 'cortex-setup-probe-' + IntToStr(GuardTickCount);
  if not CreateDir(Folder) then
    Exit;
  Resolved := Lowercase(GuardResolvedFolder(Folder));
  RemoveDir(Folder);
  Result := (Pos('\packages\', Resolved) > 0) and (Pos('\localcache\', Resolved) > 0);
end;
