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

// Environment variables Setup sets for the programs it runs, and puts back before
// it starts anything for the user. Included inside the [Code] section of the
// installer and of the upgrade rehearsal.

type
  TSetupVariable = record
    Name: String;
    Previous: String;
  end;

var
  SetupVariables: array of TSetupVariable;

function WriteEnvironmentVariable(lpName, lpValue: String): BOOL;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';
{ The same function with a null value: the variable ceases to exist. }
function RemoveEnvironmentVariable(lpName: String; lpValue: DWORD): BOOL;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

{ An empty value counts as absent: an empty variable is not the same as none
  for the programs that read it. }
function PutEnvironmentVariable(const Name, Value: String): Boolean;
begin
  if Value <> '' then
    Result := WriteEnvironmentVariable(Name, Value)
  else
  begin
    RemoveEnvironmentVariable(Name, 0);
    Result := True;
  end;
end;

function SetSetupVariable(const Name, Value: String): Boolean;
var
  Count: Integer;
begin
  Count := GetArrayLength(SetupVariables);
  SetArrayLength(SetupVariables, Count + 1);
  SetupVariables[Count].Name := Name;
  SetupVariables[Count].Previous := GetEnv(Name);
  Result := PutEnvironmentVariable(Name, Value);
end;

{ Newest first, so that a variable set twice ends with its first state. }
procedure RestoreSetupVariables;
var
  Index: Integer;
begin
  for Index := GetArrayLength(SetupVariables) - 1 downto 0 do
    if not PutEnvironmentVariable(
      SetupVariables[Index].Name, SetupVariables[Index].Previous) then
      Log('Cortex setup: could not put back ' + SetupVariables[Index].Name + '.');
  SetArrayLength(SetupVariables, 0);
end;
