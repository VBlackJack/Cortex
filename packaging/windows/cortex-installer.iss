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

#ifndef AppVersion
  #error AppVersion must be provided with ISCC /DAppVersion=<version>
#endif
#ifndef CortexPayloadDir
  #error CortexPayloadDir must be provided by build_installer.py
#endif
#ifndef PayloadVersionVerified
  #error Compile through build_installer.py to validate dist/cortex/cortex.exe first
#endif
#if !SameStr(AppVersion, PayloadVersionVerified)
  #error AppVersion does not match the validated dist/cortex/cortex.exe version
#endif
#ifndef CompanionPayloadDir
  #error CompanionPayloadDir must be provided by build_installer.py
#endif
#ifndef CompanionPayloadVersionVerified
  #error Compile through build_installer.py to validate CortexCompanion.exe first
#endif
#if !SameStr(AppVersion, CompanionPayloadVersionVerified)
  #error AppVersion does not match the validated CortexCompanion.exe version
#endif
#ifndef ConverterPayloadDir
  #error ConverterPayloadDir must be provided by build_installer.py
#endif
#ifndef ConverterPayloadVerified
  #error Compile through build_installer.py to validate the Confluence converter probe
#endif

; Direct ISCC compilation is intentionally blocked above. The shared local and
; CI wrapper validates dist/cortex/cortex.exe --version before supplying the proof.

#ifndef ModelPayloadDir
  #error ModelPayloadDir must be provided with ISCC /DModelPayloadDir=<path>
#endif

[Setup]
AppId=Cortex
AppName=Cortex
AppPublisher=Julien Bombled
AppVersion={#AppVersion}
AppVerName=Cortex {#AppVersion}
DefaultDirName={localappdata}\Programs\Cortex
DefaultGroupName=Cortex
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ChangesEnvironment=yes
UninstallDisplayName=Cortex
UninstallDisplayIcon={app}\cortex.exe
OutputDir=..\..\dist-installer
OutputBaseFilename=Cortex-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
; Setup closes Cortex itself; the Restart Manager only closes what is running once.
CloseApplications=no
SetupMutex=CortexSetup
#ifdef InstallerSignTool
SignTool={#InstallerSignTool}
SignedUninstaller=yes
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[CustomMessages]
english.ReinstallCaption=Existing Cortex configuration
english.ReinstallDescription=Choose what this installation should do with your current setup.
english.ReinstallSubCaption=Keep preserves your configuration and index. Reset deletes generated Cortex state, then applies the folder and indexing choices on the next pages.
english.KeepConfig=Keep my current Cortex configuration (recommended)
english.ResetConfig=Reset configuration and clear the generated index
english.KBPageCaption=Knowledge base folder
english.KBPageDescription=Choose where Cortex will read your documents.
english.KBPageSubCaption=You can start with an empty folder and add documents later.
english.IndexAfterInstall=Cortex is installed. To index your documents, finish this wizard, then click Update my documents on the Home screen in Cortex Companion. Duration depends on your documents.
english.AdvancedOptionsCheckbox=Customize advanced options (sections, startup mode)
english.IndexSwitchUnsupported=The /INDEX option is no longer supported. Finish installation, then run cortex sync separately.
english.Configuring=Configuring Cortex and registering clients...
english.IndexModeCaption=Indexing mode
english.IndexModeDescription=Choose how Cortex should read this folder.
english.IndexModeSubCaption=Recommended: everything is searchable automatically. Advanced: only named section folders are indexed.
english.WholeFolderMode=Index everything in this folder (recommended)
english.SectionsMode=Organize into sections (advanced)
english.SectionsCaption=Section folders
english.SectionsDescription=Choose the folders Cortex should create and index.
english.SectionsHelp=knowledge: reference documents; projects: working files; notes: free-form notes. You may edit this list.
english.SectionsList=Section folders (comma-separated):
english.IndexModeFailed=Index mode must be whole or sections.
english.SectionsFailed=Enter at least one comma-separated section folder.
english.SectionNameRefused="%1" cannot be used as a section: a section is the name of one folder.
english.ClosingCortex=Closing Cortex if it is running...
english.ProfileNotApplied=The team profile was not applied. After correcting the problem, run: cortex profile apply "%1"
english.SetupFailed=Cortex was installed, but automatic setup failed. Run Cortex Doctor from the Start menu after correcting the problem. Setup will return a failure exit code.
english.PathFailed=Cortex could not add its application folder to your user PATH.
english.EnvironmentFailed=Cortex could not pass the selected knowledge base folder to the setup process.
english.DirectoryFailed=Cortex could not create the selected knowledge base folder:
english.ResetFailed=Cortex could not reset its configuration and generated index. Close every AI application using Cortex, then run the installer again.
english.ResetFailedBecause=Cortex could not reset its configuration and generated index:
english.SetupNotes=Setup finished with these remarks:
english.DocumentsInDataFolder=The documents folder is inside the Cortex data folder (%1). Move it, then try again. Nothing was deleted.
english.UnregisterFailed=Cortex could not remove every MCP client entry. The uninstall will continue; review the client configurations manually.
english.CompanionCleanupFailed=Cortex Companion could not safely remove its owned ingestion task. The uninstall will continue; review Task Scheduler manually.
english.ProfileInvalid=The /PROFILE path must not contain double quotes.
english.ProfileNotFound=The profile file passed to /PROFILE was not found:
english.ProfileApplyFailed=Applying the team profile passed to /PROFILE failed
english.ServerModeCaption=AI server startup mode
english.ServerModeDescription=Choose how Cortex runs when your AI apps connect.
english.ServerModeSubCaption=Recommended: one shared background service saves memory and starts faster across AI tools.
english.SharedServerMode=Shared background service (recommended)
english.PerClientServerMode=Separate instance per AI app
english.ServerModeFailed=Server mode must be shared or per-client.
english.ProfilePageCaption=Team profile (optional)
english.ProfilePageDescription=Optionally choose a shared team profile file (.toml) prepared by your team.
english.ProfilePageSubCaption=Leave blank to set up your own workspace, or browse for a team profile file.
english.ProfilePageLabel=Team profile file (.toml):
french.ReinstallCaption=Configuration Cortex existante
french.ReinstallDescription=Choisissez ce que cette installation doit faire de votre configuration actuelle.
french.ReinstallSubCaption=Garder conserve la configuration et l'index. Réinitialiser efface les données Cortex générées, puis applique le dossier et le mode choisis aux pages suivantes.
french.KeepConfig=Garder ma configuration Cortex actuelle (recommandé)
french.ResetConfig=Réinitialiser la configuration et effacer l'index généré
french.KBPageCaption=Dossier de base de connaissances
french.KBPageDescription=Choisissez le dossier dans lequel Cortex lira vos documents.
french.KBPageSubCaption=Vous pouvez commencer avec un dossier vide et ajouter des documents plus tard.
french.IndexAfterInstall=Cortex est installé. Pour indexer vos documents, terminez cet assistant, puis cliquez sur Mettre à jour mes documents depuis l'écran Accueil de Cortex Companion. La durée dépend de vos documents.
french.AdvancedOptionsCheckbox=Personnaliser les options avancées (sections, mode de démarrage)
french.IndexSwitchUnsupported=L'option /INDEX n'est plus prise en charge. Terminez l'installation, puis lancez cortex sync séparément.
french.Configuring=Configuration de Cortex et enregistrement des clients...
french.IndexModeCaption=Mode d'indexation
french.IndexModeDescription=Choisissez comment Cortex doit lire ce dossier.
french.IndexModeSubCaption=Recommandé : tout devient cherchable automatiquement. Avancé : seuls les dossiers de sections nommés sont indexés.
french.WholeFolderMode=Tout indexer dans ce dossier (recommandé)
french.SectionsMode=Organiser en sections (avancé)
french.SectionsCaption=Dossiers de sections
french.SectionsDescription=Choisissez les dossiers que Cortex doit créer et indexer.
french.SectionsHelp=knowledge : documents de référence ; projects : dossiers de travail ; notes : notes libres. Vous pouvez modifier cette liste.
french.SectionsList=Dossiers de sections (séparés par des virgules) :
french.IndexModeFailed=Le mode d'indexation doit être whole ou sections.
french.SectionsFailed=Indiquez au moins un dossier de section, séparé par des virgules.
french.SectionNameRefused="%1" ne peut pas servir de section : une section est le nom d'un seul dossier.
french.ClosingCortex=Fermeture de Cortex s'il est en cours d'exécution...
french.ProfileNotApplied=Le profil d'équipe n'a pas été appliqué. Après correction du problème, lancez : cortex profile apply "%1"
french.SetupFailed=Cortex a été installé, mais la configuration automatique a échoué. Lancez Cortex Doctor depuis le menu Démarrer après avoir corrigé le problème. L'installeur retournera un code d'échec.
french.PathFailed=Cortex n'a pas pu ajouter son dossier d'application au PATH utilisateur.
french.EnvironmentFailed=Cortex n'a pas pu transmettre le dossier de base de connaissances au processus de configuration.
french.DirectoryFailed=Cortex n'a pas pu créer le dossier de base de connaissances sélectionné :
french.ResetFailed=Cortex n'a pas pu réinitialiser sa configuration et son index généré. Fermez toutes les applications IA utilisant Cortex, puis relancez l'installeur.
french.ResetFailedBecause=Cortex n'a pas pu réinitialiser sa configuration et son index généré :
french.SetupNotes=La configuration s'est terminée avec les remarques suivantes :
french.DocumentsInDataFolder=Le dossier de documents se trouve dans le dossier de données de Cortex (%1). Déplacez-le, puis réessayez. Rien n'a été supprimé.
french.UnregisterFailed=Cortex n'a pas pu retirer toutes les entrées des clients MCP. La désinstallation continue ; vérifiez manuellement les configurations clientes.
french.CompanionCleanupFailed=Cortex Companion n'a pas pu retirer de façon sûre sa tâche d'ingestion détenue. La désinstallation continue ; vérifiez manuellement le Planificateur de tâches.
french.ProfileInvalid=Le chemin /PROFILE ne doit pas contenir de guillemets doubles.
french.ProfileNotFound=Le fichier de profil passé à /PROFILE est introuvable :
french.ProfileApplyFailed=L'application du profil d'équipe passé à /PROFILE a échoué
french.ServerModeCaption=Mode de démarrage du service IA
french.ServerModeDescription=Choisissez comment Cortex s'exécute lorsque vos outils d'IA se connectent.
french.ServerModeSubCaption=Recommandé : un seul service partagé en arrière-plan économise la mémoire entre plusieurs outils d'IA.
french.SharedServerMode=Service partagé en arrière-plan (recommandé)
french.PerClientServerMode=Instance séparée par outil d'IA
french.ServerModeFailed=Le mode du serveur doit être shared ou per-client.
french.ProfilePageCaption=Profil d'équipe (facultatif)
french.ProfilePageDescription=Importez éventuellement un fichier de profil partagé (.toml) préparé par votre équipe.
french.ProfilePageSubCaption=Laissez vide pour une configuration personnelle, ou sélectionnez un fichier de profil d'équipe.
french.ProfilePageLabel=Fichier de profil d'équipe (.toml) :
english.PackagedAppRefused=Setup was started from inside another application, so Cortex would be installed where nothing else can see it. Close Setup, then start it from File Explorer.
english.IndexUpdateRunning=Cortex is updating your documents right now. Run Setup again when the update is finished.
english.UninstallIndexUpdateRunning=Cortex is updating your documents right now. Uninstall anyway?
english.UpgradeBlockedItem=Setup could not replace %1 because it is in use. Close what is using it, then run Setup again.
english.UpgradeRestored=The previous version is back in place.
english.UpgradeBlockedProgram=Still running: %1 (process %2).
english.UpgradeRestoreFailed=Setup could not put the previous version back completely. Restart the computer, then run Setup again.
english.SessionsClosed=Setup closed the open Cortex sessions: restart your AI applications to use Cortex again.
french.PackagedAppRefused=L'installeur a été lancé depuis une autre application : Cortex serait installé à un endroit que les autres programmes ne voient pas. Fermez l'installeur, puis lancez-le depuis l'Explorateur de fichiers.
french.IndexUpdateRunning=Cortex est en train de mettre à jour vos documents. Relancez l'installeur quand la mise à jour est terminée.
french.UninstallIndexUpdateRunning=Cortex est en train de mettre à jour vos documents. Désinstaller quand même ?
french.UpgradeBlockedItem=L'installeur n'a pas pu remplacer %1, qui est en cours d'utilisation. Fermez ce qui l'utilise, puis relancez l'installeur.
french.UpgradeRestored=La version précédente est de nouveau en place.
french.UpgradeBlockedProgram=Encore en cours d'exécution : %1 (processus %2).
french.UpgradeRestoreFailed=L'installeur n'a pas pu remettre entièrement la version précédente. Redémarrez l'ordinateur, puis relancez l'installeur.
french.SessionsClosed=L'installeur a fermé les sessions Cortex ouvertes : redémarrez vos applications d'IA pour utiliser de nouveau Cortex.

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\Cortex\daemon"
; Leftovers of an upgrade that was interrupted or could not delete the old version.
Type: files; Name: "{app}\upgrade-state.ini*"
Type: filesandordirs; Name: "{app}\cortex.exe.retired*"
Type: filesandordirs; Name: "{app}\_internal.retired*"
Type: filesandordirs; Name: "{app}\Companion.retired*"
Type: filesandordirs; Name: "{app}\Converters.retired*"
Type: filesandordirs; Name: "{localappdata}\Cortex\models.retired*"

[Files]
Source: "{#CortexPayloadDir}\*"; DestDir: "{app}"; Excludes: "\cortex.exe"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\dist\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#CompanionPayloadDir}\*"; DestDir: "{app}\Companion"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#ConverterPayloadDir}\*"; DestDir: "{app}\Converters"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#ModelPayloadDir}\*"; DestDir: "{localappdata}\Cortex\models"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\LICENSE"; DestDir: "{localappdata}\Cortex\models\licenses"; DestName: "Apache-2.0.txt"; Flags: ignoreversion
Source: "..\..\THIRD_PARTY_NOTICES.md"; DestDir: "{localappdata}\Cortex\models\licenses"; Flags: ignoreversion
; Keep last: no client can start the program before everything it needs is there.
Source: "{#CortexPayloadDir}\cortex.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Cortex Companion"; Filename: "{app}\Companion\CortexCompanion.exe"; WorkingDir: "{app}\Companion"
Name: "{group}\Cortex Doctor"; Filename: "{cmd}"; Parameters: "/k """"{app}\cortex.exe"" doctor"""
Name: "{group}\Cortex Sync"; Filename: "{cmd}"; Parameters: "/k """"{app}\cortex.exe"" sync"""

[Run]
Filename: "{app}\Companion\CortexCompanion.exe"; Description: "{cm:LaunchProgram,Cortex Companion}"; WorkingDir: "{app}\Companion"; Flags: nowait postinstall skipifsilent; Check: ShouldLaunchCompanion

[Code]
#include "upgrade-guard.iss"
#include "setup-environment.iss"
#include "section-list.iss"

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

var
  { The remarks of a setup that succeeded, for the last page. }
  SetupRemarks: String;
  ReinstallPage: TInputOptionWizardPage;
  KnowledgeBasePage: TInputDirWizardPage;
  AdvancedOptionsCheckBox: TNewCheckBox;
  IndexModePage: TInputOptionWizardPage;
  SectionsPage: TInputQueryWizardPage;
  ServerModePage: TInputOptionWizardPage;
  ProfilePage: TInputFileWizardPage;
  KnowledgeBasePath: String;
  ProfilePath: String;
  SectionList: String;
  { True while a team profile still waits for a setup that succeeds. }
  ProfilePending: Boolean;
  ExistingConfigDetected: Boolean;
  SetupFailed: Boolean;

function CommandLineSwitchPresent(const Name: String): Boolean;
var
  Index: Integer;
begin
  Result := False;
  for Index := 1 to ParamCount do
  begin
    if CompareText(ParamStr(Index), '/' + Name) = 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

function CommandLineValue(const Name: String): String;
begin
  Result := Trim(ExpandConstant('{param:' + Name + '|}'));
end;

function SelectedKnowledgeBasePath: String;
begin
  if WizardSilent then
    Result := CommandLineValue('KBPATH')
  else
    Result := Trim(KnowledgeBasePage.Values[0]);
  if Result = '' then
    Result := ExpandConstant('{userdocs}\Cortex-KB');
  { cortex setup runs from the application folder and refuses a folder it cannot
    find, so a relative /KBPATH must mean the same place for both. }
  Result := ExpandFileName(Result);
end;

function ResetConfigurationRequested: Boolean;
begin
  { A choice made on the page wins over /RESETCONFIG, which only preselects it. }
  if (not WizardSilent) and ExistingConfigDetected then
    Result := ReinstallPage.SelectedValueIndex = 1
  else
    Result := CommandLineSwitchPresent('RESETCONFIG');
end;

function KeepExistingConfiguration: Boolean;
begin
  Result := ExistingConfigDetected and not ResetConfigurationRequested;
end;

function SelectedIndexMode: String;
begin
  if WizardSilent then
    Result := Lowercase(CommandLineValue('INDEXMODE'))
  else if IndexModePage.SelectedValueIndex = 1 then
    Result := 'sections'
  else
    Result := 'whole';
  if Result = '' then
    Result := 'whole';
end;

function SelectedSections: String;
begin
  if WizardSilent then
  begin
    Result := CommandLineValue('SECTIONS');
    if Result = '' then
      Result := 'knowledge,projects,notes';
  end
  else
    Result := Trim(SectionsPage.Values[0]);
end;

function SelectedServerMode: String;
begin
  if WizardSilent then
    Result := Lowercase(CommandLineValue('SERVERMODE'))
  else if ServerModePage.SelectedValueIndex = 1 then
    Result := 'per-client'
  else
    Result := 'shared';
  if Result = '' then
    Result := 'shared';
end;

procedure InitializeWizard;
var
  InitialPath: String;
  InitialServerMode: String;
begin
  ExistingConfigDetected := FileExists(
    ExpandConstant('{userappdata}\Cortex\config.toml')
  );
  ReinstallPage := CreateInputOptionPage(
    wpWelcome,
    CustomMessage('ReinstallCaption'),
    CustomMessage('ReinstallDescription'),
    CustomMessage('ReinstallSubCaption'),
    True,
    False
  );
  ReinstallPage.Add(CustomMessage('KeepConfig'));
  ReinstallPage.Add(CustomMessage('ResetConfig'));
  if CommandLineSwitchPresent('RESETCONFIG') then
    ReinstallPage.SelectedValueIndex := 1
  else
    ReinstallPage.SelectedValueIndex := 0;

  KnowledgeBasePage := CreateInputDirPage(
    ReinstallPage.ID,
    CustomMessage('KBPageCaption'),
    CustomMessage('KBPageDescription'),
    CustomMessage('KBPageSubCaption'),
    False,
    ''
  );
  KnowledgeBasePage.Add('');
  InitialPath := CommandLineValue('KBPATH');
  if InitialPath = '' then
    InitialPath := ExpandConstant('{userdocs}\Cortex-KB');
  KnowledgeBasePage.Values[0] := InitialPath;

  AdvancedOptionsCheckBox := TNewCheckBox.Create(KnowledgeBasePage);
  AdvancedOptionsCheckBox.Parent := KnowledgeBasePage.Surface;
  AdvancedOptionsCheckBox.Left := KnowledgeBasePage.Edits[0].Left;
  AdvancedOptionsCheckBox.Top :=
    KnowledgeBasePage.Edits[0].Top + KnowledgeBasePage.Edits[0].Height + ScaleY(12);
  AdvancedOptionsCheckBox.Width :=
    KnowledgeBasePage.SurfaceWidth - AdvancedOptionsCheckBox.Left;
  AdvancedOptionsCheckBox.Caption := CustomMessage('AdvancedOptionsCheckbox');
  AdvancedOptionsCheckBox.Checked :=
    (Lowercase(CommandLineValue('INDEXMODE')) = 'sections') or
    (Lowercase(CommandLineValue('SERVERMODE')) = 'per-client');

  IndexModePage := CreateInputOptionPage(
    KnowledgeBasePage.ID,
    CustomMessage('IndexModeCaption'),
    CustomMessage('IndexModeDescription'),
    CustomMessage('IndexModeSubCaption'),
    True,
    False
  );
  IndexModePage.Add(CustomMessage('WholeFolderMode'));
  IndexModePage.Add(CustomMessage('SectionsMode'));
  IndexModePage.SelectedValueIndex := 0;

  SectionsPage := CreateInputQueryPage(
    IndexModePage.ID,
    CustomMessage('SectionsCaption'),
    CustomMessage('SectionsDescription'),
    CustomMessage('SectionsHelp')
  );
  SectionsPage.Add(CustomMessage('SectionsList'), False);
  SectionsPage.Values[0] := 'knowledge,projects,notes';

  ServerModePage := CreateInputOptionPage(
    SectionsPage.ID,
    CustomMessage('ServerModeCaption'),
    CustomMessage('ServerModeDescription'),
    CustomMessage('ServerModeSubCaption'),
    True,
    False
  );
  ServerModePage.Add(CustomMessage('SharedServerMode'));
  ServerModePage.Add(CustomMessage('PerClientServerMode'));
  InitialServerMode := Lowercase(CommandLineValue('SERVERMODE'));
  if InitialServerMode = 'per-client' then
    ServerModePage.SelectedValueIndex := 1
  else
    ServerModePage.SelectedValueIndex := 0;

  ProfilePage := CreateInputFilePage(
    ServerModePage.ID,
    CustomMessage('ProfilePageCaption'),
    CustomMessage('ProfilePageDescription'),
    CustomMessage('ProfilePageSubCaption')
  );
  ProfilePage.Add(
    CustomMessage('ProfilePageLabel'),
    'Team profile files (*.toml)|*.toml|All files (*.*)|*.*',
    '.toml'
  );
  ProfilePage.Values[0] := CommandLineValue('PROFILE');
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  if WizardSilent then
    Result :=
      (PageID = ReinstallPage.ID) or
      (PageID = KnowledgeBasePage.ID) or
      (PageID = IndexModePage.ID) or
      (PageID = SectionsPage.ID) or
      (PageID = ServerModePage.ID) or
      (PageID = ProfilePage.ID)
  else if (PageID = ReinstallPage.ID) then
    Result := not ExistingConfigDetected
  else if KeepExistingConfiguration then
    Result :=
      (PageID = KnowledgeBasePage.ID) or
      (PageID = IndexModePage.ID) or
      (PageID = SectionsPage.ID) or
      (PageID = ServerModePage.ID) or
      (PageID = ProfilePage.ID)
  else
    Result :=
      ((PageID = IndexModePage.ID) or
       (PageID = ServerModePage.ID) or
       (PageID = SectionsPage.ID)) and
      ((not AdvancedOptionsCheckBox.Checked) or
       ((PageID = SectionsPage.ID) and (IndexModePage.SelectedValueIndex = 0)));
end;

function InsideCortexDataFolder(const Folder: String): Boolean;
begin
  Result := Pos(
    Lowercase(AddBackslash(ExpandConstant('{localappdata}\Cortex'))),
    Lowercase(AddBackslash(ExpandFileName(Folder)))
  ) = 1;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Refused: String;
begin
  Result := True;
  { cortex setup refuses this too, but only once Cortex is installed. }
  if (CurPageID = KnowledgeBasePage.ID) and ResetConfigurationRequested and
     InsideCortexDataFolder(SelectedKnowledgeBasePath) then
  begin
    SuppressibleMsgBox(
      FmtMessage(CustomMessage('DocumentsInDataFolder'), [SelectedKnowledgeBasePath]),
      mbError, MB_OK, IDOK);
    Result := False;
    Exit;
  end;
  if CurPageID <> SectionsPage.ID then
    Exit;
  Refused := CheckSectionList(SelectedSections, SectionList);
  if Refused <> '' then
  begin
    SuppressibleMsgBox(Refused, mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

function RunCortexDaemonStop(const Parameters: String): Boolean;
var
  ResultCode: Integer;
begin
  Result := Exec(
    ExpandConstant('{app}\cortex.exe'),
    Parameters,
    ExpandConstant('{app}'),
    SW_HIDE,
    ewWaitUntilTerminated,
    ResultCode
  ) and (ResultCode = 0);
  if not Result then
    Log('Cortex ' + Parameters + ' failed with code ' + IntToStr(ResultCode) + '; continuing.');
end;

procedure StopCortexDaemon;
begin
  if not FileExists(ExpandConstant('{app}\cortex.exe')) then
    Exit;

  { Older versions reject --wait. Whatever survives is closed afterwards. }
  if not RunCortexDaemonStop('daemon stop --wait') then
    RunCortexDaemonStop('daemon stop');
end;

procedure InitCortexUpgradeGuard;
begin
  InitUpgradeGuard(
    ExpandConstant('{app}'),
    ExpandConstant('{localappdata}\Cortex'),
    ExpandConstant('{localappdata}\Cortex\chroma_db.write.lock')
  );
end;

{ Every switch is checked before anything changes, also when it has no effect. }
function CheckModeSwitches: String;
var
  IndexMode: String;
  ServerMode: String;
begin
  Result := '';
  IndexMode := Lowercase(CommandLineValue('INDEXMODE'));
  ServerMode := Lowercase(CommandLineValue('SERVERMODE'));
  if (IndexMode <> '') and (IndexMode <> 'whole') and (IndexMode <> 'sections') then
    Result := CustomMessage('IndexModeFailed')
  else if (ServerMode <> '') and (ServerMode <> 'shared') and
          (ServerMode <> 'per-client') then
    Result := CustomMessage('ServerModeFailed')
  else if KeepExistingConfiguration and
          ((IndexMode <> '') or (ServerMode <> '') or
           (CommandLineValue('SECTIONS') <> '') or (CommandLineValue('KBPATH') <> '')) then
    Log('The configuration is kept: /KBPATH, /INDEXMODE, /SECTIONS and /SERVERMODE have no effect.');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if CommandLineSwitchPresent('INDEX') then
  begin
    Result := CustomMessage('IndexSwitchUnsupported');
    Exit;
  end;
  ProfilePath := CommandLineValue('PROFILE');
  if (ProfilePath = '') and (not WizardSilent) and (not KeepExistingConfiguration) then
    ProfilePath := Trim(ProfilePage.Values[0]);
  if ProfilePath <> '' then
  begin
    if Pos('"', ProfilePath) > 0 then
    begin
      Result := CustomMessage('ProfileInvalid');
      Exit;
    end;
    ProfilePath := ExpandFileName(ProfilePath);
    if not FileExists(ProfilePath) then
    begin
      Result := CustomMessage('ProfileNotFound') + #13#10 + ProfilePath;
      Exit;
    end;
  end;
  Result := CheckModeSwitches;
  if Result <> '' then
    Exit;
  KnowledgeBasePath := '';
  if not KeepExistingConfiguration then
  begin
    KnowledgeBasePath := SelectedKnowledgeBasePath;
    if SelectedIndexMode = 'sections' then
    begin
      Result := CheckSectionList(SelectedSections, SectionList);
      if Result <> '' then
        Exit;
    end;
  end;
  if StartedInsidePackagedApp(ExpandConstant('{userappdata}')) then
  begin
    Result := CustomMessage('PackagedAppRefused');
    Exit;
  end;
  InitCortexUpgradeGuard;
  Result := PrepareUpgrade;
  if Result <> '' then
    Exit;
  if (KnowledgeBasePath <> '') and not DirExists(KnowledgeBasePath) and
     not ForceDirectories(KnowledgeBasePath) then
  begin
    Result := CustomMessage('DirectoryFailed') + #13#10 + KnowledgeBasePath;
    Exit;
  end;
  StopCortexDaemon;
end;

function NormalizePathEntry(const Value: String): String;
begin
  Result := Trim(Value);
  if (Length(Result) >= 2) and (Result[1] = '"') and
     (Result[Length(Result)] = '"') then
  begin
    Delete(Result, Length(Result), 1);
    Delete(Result, 1, 1);
  end;
  StringChangeEx(Result, '/', '\', True);
  while (Length(Result) > 3) and (Result[Length(Result)] = '\') do
    Delete(Result, Length(Result), 1);
end;

function UserPathContains(const UserPath, Entry: String): Boolean;
var
  Remaining: String;
  Part: String;
  SeparatorPosition: Integer;
begin
  Result := False;
  Remaining := UserPath;
  while True do
  begin
    SeparatorPosition := Pos(';', Remaining);
    if SeparatorPosition = 0 then
    begin
      Part := Remaining;
      Remaining := '';
    end
    else
    begin
      Part := Copy(Remaining, 1, SeparatorPosition - 1);
      Delete(Remaining, 1, SeparatorPosition);
    end;
    if CompareText(NormalizePathEntry(Part), NormalizePathEntry(Entry)) = 0 then
    begin
      Result := True;
      Exit;
    end;
    if SeparatorPosition = 0 then
      Exit;
  end;
end;

function AddAppToUserPath: Boolean;
var
  CurrentPath: String;
  AppPath: String;
  NewPath: String;
begin
  AppPath := ExpandConstant('{app}');
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', CurrentPath) then
    CurrentPath := '';
  if UserPathContains(CurrentPath, AppPath) then
  begin
    Result := True;
    Exit;
  end;
  if CurrentPath = '' then
    NewPath := AppPath
  else if CurrentPath[Length(CurrentPath)] = ';' then
    NewPath := CurrentPath + AppPath
  else
    NewPath := CurrentPath + ';' + AppPath;
  Result := RegWriteExpandStringValue(HKCU, 'Environment', 'Path', NewPath);
  if Result then
    Log('Added Cortex application directory to the user PATH.');
end;

function PathWithoutEntry(
  const UserPath, Entry: String;
  var Removed: Boolean
): String;
var
  Remaining: String;
  Part: String;
  SeparatorPosition: Integer;
  Finished: Boolean;
  WrotePart: Boolean;
begin
  Result := '';
  Removed := False;
  Remaining := UserPath;
  Finished := False;
  WrotePart := False;
  while not Finished do
  begin
    SeparatorPosition := Pos(';', Remaining);
    if SeparatorPosition = 0 then
    begin
      Part := Remaining;
      Remaining := '';
      Finished := True;
    end
    else
    begin
      Part := Copy(Remaining, 1, SeparatorPosition - 1);
      Delete(Remaining, 1, SeparatorPosition);
    end;

    if CompareText(NormalizePathEntry(Part), NormalizePathEntry(Entry)) = 0 then
      Removed := True
    else
    begin
      if WrotePart then
        Result := Result + ';';
      Result := Result + Part;
      WrotePart := True;
    end;
  end;
end;

procedure RemoveAppFromUserPath;
var
  CurrentPath: String;
  NewPath: String;
  Removed: Boolean;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', CurrentPath) then
    Exit;
  NewPath := PathWithoutEntry(CurrentPath, ExpandConstant('{app}'), Removed);
  if not Removed then
    Exit;
  if NewPath = '' then
    RegDeleteValue(HKCU, 'Environment', 'Path')
  else
    RegWriteExpandStringValue(HKCU, 'Environment', 'Path', NewPath);
  Log('Removed Cortex application directory from the user PATH.');
end;

procedure MarkSetupFailure(const MessageText: String);
var
  Details: String;
begin
  SetupFailed := True;
  Log('Cortex post-install setup failed: ' + MessageText);
  Details := MessageText + #13#10#13#10 + CustomMessage('SetupFailed');
  if ProfilePending then
  begin
    Log('The team profile was not applied: ' + ProfilePath);
    Details := Details + #13#10#13#10 +
      FmtMessage(CustomMessage('ProfileNotApplied'), [ProfilePath]);
  end;
  SuppressibleMsgBox(
    Details,
    mbError,
    MB_OK,
    IDOK
  );
end;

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
  const Parameters: String;
  var ResultCode: Integer;
  var Output: TExecOutput;
  var Captured: Boolean
): Boolean;
begin
  Captured := False;
  try
    Result := ExecAndCaptureOutput(
      ExpandConstant('{app}\cortex.exe'),
      Parameters,
      ExpandConstant('{app}'),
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
      ExpandConstant('{app}\cortex.exe'),
      Parameters,
      ExpandConstant('{app}'),
      SW_HIDE,
      ewWaitUntilTerminated,
      ResultCode
    );
  end;
end;

procedure ReportSetupFailure(
  ResetConfiguration, Captured: Boolean;
  ResultCode: Integer;
  const Output: TExecOutput
);
var
  Failures: String;
  Reset: Boolean;
  Message: String;
begin
  Failures := '';
  Reset := False;
  if Captured then
  begin
    Failures := SetupLines(Output.StdOut, True);
    Reset := ResetWasDone(Output.StdOut);
  end;
  if ResetConfiguration and not Reset then
  begin
    if Failures = '' then
      Message := CustomMessage('ResetFailed')
    else
      Message := CustomMessage('ResetFailedBecause');
  end
  else
    Message := 'cortex setup returned exit code ' + IntToStr(ResultCode) + '.';
  if Failures <> '' then
    Message := Message + #13#10#13#10 + Failures;
  MarkSetupFailure(Message);
end;

procedure RunCortexSetup;
var
  IndexMode: String;
  Parameters: String;
  ResetConfiguration: Boolean;
  ResultCode: Integer;
  Output: TExecOutput;
  Captured: Boolean;
begin
  if not AddAppToUserPath then
  begin
    MarkSetupFailure(CustomMessage('PathFailed'));
    Exit;
  end;
  ResetConfiguration := ResetConfigurationRequested;
  if not KeepExistingConfiguration then
  begin
    if not SetSetupVariable('CORTEX_KB_PATH', KnowledgeBasePath) then
    begin
      MarkSetupFailure(CustomMessage('EnvironmentFailed'));
      Exit;
    end;
    IndexMode := SelectedIndexMode;
    if not SetSetupVariable('CORTEX_INDEX_MODE', IndexMode) then
    begin
      MarkSetupFailure(CustomMessage('EnvironmentFailed'));
      Exit;
    end;
    if IndexMode = 'sections' then
    begin
      if not SetSetupVariable('CORTEX_INDEX_SECTIONS', SectionList) then
      begin
        MarkSetupFailure(CustomMessage('EnvironmentFailed'));
        Exit;
      end;
    end
    else
      SetSetupVariable('CORTEX_INDEX_SECTIONS', '');
    if not SetSetupVariable('CORTEX_SERVER_MODE', SelectedServerMode) then
    begin
      MarkSetupFailure(CustomMessage('EnvironmentFailed'));
      Exit;
    end;
  end;

  WizardForm.StatusLabel.Caption := CustomMessage('Configuring');
  { An upgrade only refreshes the clients that already use Cortex. After an
    uninstall none does any more, so they are all connected again. }
  if KeepExistingConfiguration and InstalledProgramReplaced then
    Parameters := 'setup --yes --clients registered --no-index'
  else
    Parameters := 'setup --yes --clients all --no-index';
  if ResetConfiguration then
    Parameters := Parameters + ' --reset';
  if not ExecCortexSetup(Parameters, ResultCode, Output, Captured) then
  begin
    MarkSetupFailure('Could not start cortex.exe.');
    Exit;
  end;
  if Captured then
  begin
    LogSetupLines(Output.StdOut);
    LogSetupLines(Output.StdErr);
  end;
  if ResultCode <> 0 then
    ReportSetupFailure(ResetConfiguration, Captured, ResultCode, Output)
  else if Captured then
    SetupRemarks := SetupLines(Output.StdOut, False);
end;

procedure RunProfileApply;
var
  Parameters: String;
  ResultCode: Integer;
begin
  ProfilePending := False;
  if ProfilePath = '' then
    Exit;

  Parameters := 'profile apply "' + ProfilePath + '" --allow-connection-change';
  if not Exec(
    ExpandConstant('{app}\cortex.exe'),
    Parameters,
    ExpandConstant('{app}'),
    SW_HIDE,
    ewWaitUntilTerminated,
    ResultCode
  ) then
    MarkSetupFailure('Could not start cortex.exe to apply profile.')
  else if ResultCode <> 0 then
    MarkSetupFailure(
      CustomMessage('ProfileApplyFailed') + ' (' + IntToStr(ResultCode) + ').'
    );
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Blocked: String;
begin
  if CurStep = ssInstall then
  begin
    if not WizardSilent then
    begin
      WizardForm.StatusLabel.Caption := CustomMessage('ClosingCortex');
      WizardForm.Refresh;
    end;
    Blocked := RetireInstalledVersion;
    if Blocked <> '' then
    begin
      SuppressibleMsgBox(Blocked, mbError, MB_OK, IDOK);
      Abort;
    end;
  end;
  if CurStep = ssPostInstall then
  begin
    { From here the new version is the installed one, even if setup fails. }
    CommitUpgrade;
    if GuardClosedSessions > 0 then
      Log('Cortex sessions closed: ' + IntToStr(GuardClosedSessions));
    ProfilePending := ProfilePath <> '';
    RunCortexSetup;
    if not SetupFailed then
      RunProfileApply;
    { Companion, started from the last page, must not inherit them. }
    RestoreSetupVariables;
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpFinished then
  begin
    if not SetupFailed then
      WizardForm.FinishedLabel.Caption :=
        CustomMessage('IndexAfterInstall');
    if GuardClosedSessions > 0 then
      WizardForm.FinishedLabel.Caption :=
        WizardForm.FinishedLabel.Caption + #13#10#13#10 +
        CustomMessage('SessionsClosed');
    if SetupRemarks <> '' then
    begin
      WizardForm.FinishedLabel.Caption :=
        WizardForm.FinishedLabel.Caption + #13#10#13#10 +
        CustomMessage('SetupNotes') + #13#10 + SetupRemarks;
      { The longer text must not run under the launch checkbox. }
      WizardForm.FinishedLabel.AdjustHeight;
      WizardForm.RunList.Top := WizardForm.FinishedLabel.Top +
        WizardForm.FinishedLabel.Height + ScaleY(12);
    end;
  end;
end;

procedure DeinitializeSetup;
begin
  AbandonUpgrade;
end;

function GetCustomSetupExitCode: Integer;
begin
  if SetupFailed then
    Result := 20
  else
    Result := 0;
end;

function ShouldLaunchCompanion: Boolean;
begin
  Result := not SetupFailed;
end;

procedure ReportCompanionCleanupFailure(const Details: String);
begin
  Log('Cortex Companion uninstall cleanup failed: ' + Details);
  SuppressibleMsgBox(
    CustomMessage('CompanionCleanupFailed'),
    mbError,
    MB_OK,
    IDOK
  );
end;

procedure RunCompanionUninstallCleanup;
var
  CompanionPath: String;
  CleanupOutput: TExecOutput;
  CleanupStatus: String;
  Launched: Boolean;
  ResultCode: Integer;
begin
  CompanionPath := ExpandConstant('{app}\Companion\CortexCompanion.exe');
  if not FileExists(CompanionPath) then
  begin
    ReportCompanionCleanupFailure('CortexCompanion.exe is missing.');
    Exit;
  end;

  Launched := False;
  ResultCode := -1;
  try
    Launched := ExecAndCaptureOutput(
      CompanionPath,
      '--uninstall-cleanup',
      ExpandConstant('{app}\Companion'),
      SW_SHOWNORMAL,
      ewWaitUntilTerminated,
      ResultCode,
      CleanupOutput
    );
  except
    Log('Cortex Companion cleanup capture failed: ' + GetExceptionMessage);
  end;

  if not Launched then
  begin
    ReportCompanionCleanupFailure(
      'process launch failed with code ' + IntToStr(ResultCode) + '.'
    );
    Exit;
  end;
  if CleanupOutput.Error then
  begin
    ReportCompanionCleanupFailure('stdout/stderr capture failed.');
    Exit;
  end;
  if GetArrayLength(CleanupOutput.StdErr) <> 0 then
  begin
    ReportCompanionCleanupFailure('unexpected stderr output.');
    Exit;
  end;
  if GetArrayLength(CleanupOutput.StdOut) <> 1 then
  begin
    ReportCompanionCleanupFailure('stdout was not exactly one status line.');
    Exit;
  end;

  CleanupStatus := CleanupOutput.StdOut[0];
  if (ResultCode = 0) and
     ((CleanupStatus = 'cleanup=deleted') or
      (CleanupStatus = 'cleanup=absent') or
      (CleanupStatus = 'cleanup=foreign-preserved')) then
  begin
    Log('Cortex Companion uninstall cleanup: ' + CleanupStatus);
    Exit;
  end;

  if (ResultCode = 1) and
     ((CleanupStatus = 'cleanup=failed') or
      (CleanupStatus = 'cleanup=cancelled')) then
  begin
    ReportCompanionCleanupFailure(CleanupStatus + '.');
    Exit;
  end;

  ReportCompanionCleanupFailure(
    'unexpected exit/status pair: exit=' + IntToStr(ResultCode) +
    ', stdout=' + CleanupStatus + '.'
  );
end;

function InitializeUninstall: Boolean;
begin
  InitCortexUpgradeGuard;
  Result := UninstallMayProceed(UninstallSilent);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ExecutablePath: String;
  ResultCode: Integer;
begin
  if CurUninstallStep <> usUninstall then
    Exit;

  InitCortexUpgradeGuard;
  RestoreInterruptedUpgrade;
  RunCompanionUninstallCleanup;
  StopCortexDaemon;

  ExecutablePath := ExpandConstant('{app}\cortex.exe');
  if FileExists(ExecutablePath) then
  begin
    if not Exec(
      ExecutablePath,
      'unregister --yes --clients all',
      ExpandConstant('{app}'),
      SW_HIDE,
      ewWaitUntilTerminated,
      ResultCode
    ) then
    begin
      Log('Cortex client unregistration failed during uninstall.');
      SuppressibleMsgBox(
        CustomMessage('UnregisterFailed'),
        mbError,
        MB_OK,
        IDOK
      );
    end
    else if ResultCode <> 0 then
    begin
      Log(
        'Cortex client unregistration returned exit code ' +
        IntToStr(ResultCode) + ' during uninstall.'
      );
      SuppressibleMsgBox(
        CustomMessage('UnregisterFailed'),
        mbError,
        MB_OK,
        IDOK
      );
    end;
  end
  else
  begin
    Log('Cortex client unregistration skipped: cortex.exe is missing.');
    SuppressibleMsgBox(CustomMessage('UnregisterFailed'), mbError, MB_OK, IDOK);
  end;
  RemoveRunningPrograms;
  RemoveAppFromUserPath;
end;
