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

// What Setup reads of the output of cortex setup. Included inside the [Code]
// section of the installer and of the upgrade rehearsal.

const
  { The lines of cortex setup that Setup reads: keep them in step with
    setup_wizard.py. }
  SetupFailPrefix = '[FAIL]';
  SetupWarnPrefix = '[WARN]';
  SetupSkipPrefix = '[SKIP';
  SetupNotInstalledPrefix = '[SKIP not installed]';
  SetupNoIndexLine = '[SKIP] index skipped (--no-index)';
  SetupResetDoneLine = '[OK] previous config and generated index reset';
  { What a page or a message box can show and stay readable. }
  SetupShownLines = 3;
  SetupShownLineLength = 300;

function StartsWith(const Prefix, Line: String): Boolean;
begin
  Result := Pos(Prefix, Line) = 1;
end;

function IsSetupRemark(const Line: String): Boolean;
begin
  Result := StartsWith(SetupWarnPrefix, Line) or
    (StartsWith(SetupSkipPrefix, Line) and
     not StartsWith(SetupNotInstalledPrefix, Line) and
     (Line <> SetupNoIndexLine));
end;

{ The first failure lines, or remark lines, each once: cortex setup prints a
  client line when it happens and again in its summary. }
function SetupLines(const Lines: TArrayOfString; Failures: Boolean): String;
var
  Index: Integer;
  Count: Integer;
  Line: String;
  Wanted: Boolean;
begin
  Result := '';
  Count := 0;
  for Index := 0 to GetArrayLength(Lines) - 1 do
  begin
    Line := Lines[Index];
    if Failures then
      Wanted := StartsWith(SetupFailPrefix, Line)
    else
      Wanted := IsSetupRemark(Line);
    if Length(Line) > SetupShownLineLength then
      Line := Copy(Line, 1, SetupShownLineLength) + '...';
    if Wanted and (Pos(#13#10 + Line + #13#10, #13#10 + Result) = 0) and
       (Count < SetupShownLines) then
    begin
      Result := Result + Line + #13#10;
      Count := Count + 1;
    end;
  end;
  Result := Trim(Result);
end;

function ResetWasDone(const Lines: TArrayOfString): Boolean;
var
  Index: Integer;
begin
  Result := False;
  for Index := 0 to GetArrayLength(Lines) - 1 do
    if StartsWith(SetupResetDoneLine, Lines[Index]) then
      Result := True;
end;

procedure LogSetupLines(const Lines: TArrayOfString);
var
  Index: Integer;
begin
  for Index := 0 to GetArrayLength(Lines) - 1 do
    Log('cortex setup: ' + Lines[Index]);
end;

{ Captured is False when only the exit code is known. }
function ExecCortexSetup(
  const ProgramPath, Parameters: String;
  var ResultCode: Integer;
  var Output: TExecOutput;
  var Captured: Boolean
): Boolean;
begin
  Captured := False;
  try
    Result := ExecAndCaptureOutput(
      ProgramPath,
      Parameters,
      ExtractFileDir(ProgramPath),
      SW_HIDE,
      ewWaitUntilTerminated,
      ResultCode,
      Output
    );
    Captured := Result and not Output.Error;
  except
    { Raised when the redirection cannot be set up, before anything runs. }
    Log('cortex setup output capture failed: ' + GetExceptionMessage);
    Result := Exec(
      ProgramPath,
      Parameters,
      ExtractFileDir(ProgramPath),
      SW_HIDE,
      ewWaitUntilTerminated,
      ResultCode
    );
  end;
end;
