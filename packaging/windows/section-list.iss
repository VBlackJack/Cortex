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

// The list of section folders typed in the wizard or passed with /SECTIONS.
// Included inside the [Code] section of the installer and of the upgrade
// rehearsal, which provide the custom messages SectionsFailed and
// SectionNameRefused.

const
  { What a single folder name cannot hold. }
  SectionForbiddenChars = '/\:*?"<>|';

function SectionNameAllowed(const Name: String): Boolean;
var
  Index: Integer;
begin
  Result := (Name <> '.') and (Name <> '..');
  for Index := 1 to Length(SectionForbiddenChars) do
    if Pos(Copy(SectionForbiddenChars, Index, 1), Name) > 0 then
      Result := False;
end;

{ Returns an empty text and the list without spaces around names and without
  empty items, or the reason why the list is refused. }
function CheckSectionList(const Value: String; var Cleaned: String): String;
var
  Remaining: String;
  Name: String;
  Position: Integer;
begin
  Result := '';
  Cleaned := '';
  Remaining := Value;
  while Remaining <> '' do
  begin
    Position := Pos(',', Remaining);
    if Position = 0 then
      Position := Length(Remaining) + 1;
    Name := Trim(Copy(Remaining, 1, Position - 1));
    Delete(Remaining, 1, Position);
    if Name = '' then
      Continue;
    if not SectionNameAllowed(Name) then
    begin
      Result := FmtMessage(CustomMessage('SectionNameRefused'), [Name]);
      Exit;
    end;
    if Cleaned <> '' then
      Cleaned := Cleaned + ',';
    Cleaned := Cleaned + Name;
  end;
  if Cleaned = '' then
    Result := CustomMessage('SectionsFailed');
end;
