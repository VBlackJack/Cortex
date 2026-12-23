# Windows installation

[Français](../fr/installation-windows.md) | **English**

[Back to table of contents](index.md)

The Windows installer is the recommended way to use Cortex without Python or a
terminal. The same file installs the Cortex CLI, offline models, and Cortex
Companion, the graphical interface. It adds Cortex to PATH and configures the
supported MCP clients.

## Guided installation

1. Download `Cortex-Setup.exe` and `SHA256SUMS` from the matching
   [GitHub Release](https://github.com/VBlackJack/Cortex/releases).
2. Check the file before you run it. In PowerShell, run
   `Get-FileHash "$HOME\Downloads\Cortex-Setup.exe" -Algorithm SHA256` (change
   the folder if you saved it elsewhere). Open `SHA256SUMS` with Notepad and find
   the line that ends with `Cortex-Setup.exe`. The two codes must be the same;
   capital or small letters do not matter.
3. Double-click only after that check. Until the binary is signed, SmartScreen
   may still show an unknown-publisher warning; then select `More info` and
   `Run anyway`.
4. On the `Knowledge base folder` page, choose your folder. The default is
   `%USERPROFILE%\Documents\Cortex-KB`; it may start empty.
5. On the same page, leave `Customize advanced options (sections, startup mode)`
   unchecked: Cortex will search the whole folder and use one shared background
   service. Check it only to choose, on the next pages,
   `Organize into sections (advanced)` (`knowledge`, `projects`, `notes`) or
   `Separate instance per AI app`.
6. If your team gave you a profile file, choose it on the
   `Team profile (optional)` page. Otherwise leave it blank.
7. On the `Select Destination Location` page, change nothing: this is the folder
   of the program, not of your documents. Click `Next`, then `Install`.
8. On the last page, keep `Launch Cortex Companion` selected and click
   `Finish`. Installation never starts indexing.
9. In Companion, click `Update my documents` on `Home` (or open
   `Synchronization`). Then close your AI tools and open them again.

Installation does not require administrator privileges. Cortex is installed
under `%LOCALAPPDATA%\Programs\Cortex`. New terminals opened after installation
can resolve the `cortex` command through PATH.

`cortex.exe` is built as a folder: it sits next to an `_internal` folder that
holds the Python runtime and its libraries, so nothing is extracted to `%TEMP%`
at startup. The portable archive `cortex-windows-x64.zip` unpacks the same way,
to a `cortex\` folder containing `cortex.exe`, `_internal\` and `licenses\`.
Keep these items together and run `cortex\cortex.exe`, or add the `cortex`
folder to PATH; copying `cortex.exe` alone does not work.

The installer bundles Cortex Companion, the windowless Confluence converter,
and FastEmbed/ONNX models verified against its manifest. The first
synchronization therefore works offline and downloads no model. The corpus and
generated index remain local.

### First Confluence configuration

One route, in Companion:

1. Open `My sources`.
2. Click `Add Confluence pages`.
3. Paste the link of a page or a space, check `Type of documents`
   (`Work - confidential` or `Personal - not sensitive`), then click
   `View the documents to add`.
4. Enter your Confluence access token and its expiry date, then click
   `Save and continue`.
5. Choose what to add, then click `Save and update`. Companion downloads the
   pages and updates the search.
6. Only if you clicked `Save for later`: click `Update my documents` in
   `My sources` when you are ready.

Companion writes the settings itself. Windows keeps the token safe; Cortex writes
it to no file.

## Terminal-free use

Cortex Companion is in the Start menu.

1. The installer already asked for your folder. To change it: `Settings` >
   `Documents folder` > `Browse`, choose another folder, then `Save the folder`
   (this button appears only after a change).
2. Add your documents to it.
3. Open `Synchronization` and click `Update my documents`.
4. Check your AI tools: `Settings` > `AI tools` > `Check` (or `Check again`).
   If `Connect my AI tools` is shown, click it.

If Companion does not find Cortex, choose
`%LOCALAPPDATA%\Programs\Cortex\cortex.exe` in `Settings`, then click
`Save and connect`.

The Start menu also holds `Cortex Sync` (updates the documents) and
`Cortex Doctor` (checks the installation). Both keep their result visible.

## Silent installation

For automated per-user deployment:

```powershell
Cortex-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /KBPATH="C:\Docs\Cortex-KB"
```

Silent mode creates the folder when needed, installs Cortex and Companion, and
registers the clients, but does not launch Companion or index documents. When a
configuration already exists, `/KBPATH`, `/INDEXMODE`, `/SECTIONS` and
`/SERVERMODE` have no effect: see [Reinstall and reset](#reinstall-and-reset).
The old `/INDEX` option is rejected before installation. Run synchronization
separately after the installer exits successfully:

```powershell
$installation = Start-Process .\Cortex-Setup.exe -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /KBPATH="C:\Docs\Cortex-KB"' -Wait -PassThru -WindowStyle Hidden
if ($installation.ExitCode -ne 0) { throw "Cortex installation failed." }
& "$env:LOCALAPPDATA\Programs\Cortex\cortex.exe" sync
if ($LASTEXITCODE -ne 0) { throw "Cortex synchronization failed." }
```

Silent mode defaults to `/INDEXMODE=whole`. It also defaults to the shared
server (`/SERVERMODE=shared`: one per-user daemon serves every MCP client). Pass
`/SERVERMODE=per-client` to keep one server per client instead. Any other value
stops the installation with an error; omitting the switch selects shared:

```powershell
Cortex-Setup.exe /VERYSILENT /KBPATH="C:\Docs\Cortex-KB" /SERVERMODE=per-client
```

The interactive wizard offers the same choice under its advanced options. This
installer default differs from the configuration default (`per-client`) that
applies when no installer ran. For advanced sections:

```powershell
Cortex-Setup.exe /VERYSILENT /KBPATH="C:\Docs\Cortex-KB" /INDEXMODE=sections /SECTIONS="knowledge,projects,notes"
```

To apply a shareable non-secret team profile right after setup succeeds, pass
`/PROFILE` (Setup stops before any change only when the file is missing or its
path holds a double quote; the content of the file is checked after the copy):

```powershell
Cortex-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /KBPATH="C:\Docs\Cortex-KB" /PROFILE="C:\Deploy\team-profile.toml"
```

The installer applies the profile with `--allow-connection-change`: the
administrator who supplies `/PROFILE` explicitly accepts any Confluence
`base_url` or `credential_target` it sets, including replacing an existing one.

The process returns a non-zero exit code if automatic setup fails. The profile
is then not applied: run `cortex profile apply "<file>"` after correcting the
problem.

Each name given to `/SECTIONS` must be the name of one folder. Setup removes the
spaces around names and ignores empty items, and refuses a name such as `..` or
`docs/2026` before changing anything.

## Upgrade

Running a newer `Cortex-Setup.exe` over an existing installation upgrades it in
place. With the default Keep choice (see Reinstall and reset below), it keeps
the configuration, the index, and the document folder.

The first update after an upgrade may read every document again. It happens once,
and the search keeps working meanwhile. On an index made by an earlier version,
`cortex status` and Companion cannot confirm that your documents are up to date
until that update.

Your AI applications may stay open. Setup closes Cortex, says so at the end and
in its log, and you then restart those applications to use Cortex again. If
something in the installation folder blocks the upgrade, Setup names it, puts the
previous version back and says whether that succeeded.

Setup does not start while your documents are being indexed. It only sees the
standard index lock: with `write_lock_path` or `CORTEX_WRITE_LOCK_PATH` set,
wait for the update to finish yourself.

Start Setup from File Explorer, not from inside an AI application: it refuses to
run there, because Cortex would be installed where nothing else can see it.

The exit codes of a silent upgrade:

- `7`: Setup refused before changing anything, for example while your documents
  are being indexed;
- `3`: something in the installation folder was in use, or an index update
  started in the meantime; the previous version is kept and the log says why;
- `20`: the new version is installed, but the automatic setup failed. Run
  Cortex Doctor.

## Reinstall and reset

When `%APPDATA%\Cortex\config.toml` already exists, the wizard offers two
choices:

- `Keep my current Cortex configuration (recommended)` is the default. The
  folder, the mode and the index stay, and nothing is indexed. An upgrade
  refreshes the AI tools that already use Cortex; an installation after an
  uninstall connects them all again.
- `Reset configuration and clear the generated index` deletes `config.toml`, the index, the logs, the usage figures and the
  downloaded Confluence pages. It says when pages are deleted. The Confluence
  settings stay. The folder and mode chosen in the wizard are then applied.

What a reset never touches:

- your documents;
- the model files in use (`models`). Old copies in `models.retired*` are deleted;
- files in `%LOCALAPPDATA%\Cortex` that Cortex does not recognize, even inside
  its own folders: they are kept and named (`Kept (not created by Cortex)`). A file of yours in
  `models` stays too, but is not named;
- an index or downloaded pages that you placed outside that folder. The reset
  names a previous index (`The previous index was not deleted`). That folder can
  also hold your documents. To remove the index, delete only the files and
  folders listed between the parentheses, never the folder itself.

A reset is refused, and nothing is deleted, when:

- your documents folder or a section folder is inside `%LOCALAPPDATA%\Cortex`;
- the settings do not say where your documents are (`config.toml` missing,
  damaged or without a folder), and that folder holds something Cortex did not
  create;
- `config.toml` cannot be changed (read-only, or held by a program);
- `%LOCALAPPDATA%\Cortex` or `%APPDATA%\Cortex` is a link or a mounted volume;
- a download of Confluence pages is running;
- an AI tool has the index open.

The message says what to do.

A reset stops the shared Cortex service itself. If something still holds it,
nothing is deleted: close your AI tools, run `cortex daemon stop --wait`, then try
again.

If a reset or the setup fails, a message window says why before the last page:
read it before you close it. The installer log holds the output of the setup.
With `/SUPPRESSMSGBOXES`, only the log says it.

A silent installation keeps the configuration. `/RESETCONFIG` asks for a reset
(with a window, it only preselects it: your choice on the page wins):

```powershell
Cortex-Setup.exe /VERYSILENT /RESETCONFIG /KBPATH="C:\Docs\Cortex-KB" /INDEXMODE=whole
```

Without the installer:

```powershell
cortex setup --reset
```

## Uninstallation

If an upgrade was interrupted (power cut, Setup stopped by hand), run Setup again
before uninstalling.

**To remove the program only:**

1. Open `Settings > Apps` in Windows.
2. Uninstall Cortex.

While your documents are being indexed, the uninstaller asks whether to go on; a
silent uninstall waits a few seconds and goes on. The uninstaller:

- removes Companion's scheduled task, only when the ownership token matches; an
  absent or foreign task is never deleted;
- stops the shared service (`cortex daemon stop`);
- runs `cortex unregister --yes --clients all` before deleting the binary;
- deletes the installed files, including the offline models under
  `%LOCALAPPDATA%\Cortex\models`, and the daemon folder
  `%LOCALAPPDATA%\Cortex\daemon`;
- removes only its own entry from the user PATH.

Your documents, settings and index are kept.

**To remove the data too**, do this **before** uninstalling:

1. Close your AI tools. An open one starts Cortex again and recreates its folder.
2. Look at what would be deleted:

```powershell
cortex purge --dry-run
```

3. Delete it. Cortex lists the plan and asks you to type `purge`:

```powershell
cortex purge
```

Your documents are never deleted.

`cortex purge` deletes what Cortex wrote: the settings, the index, the logs, the
downloaded Confluence pages and the stored Confluence token.

It keeps the downloaded models (`--include-models` deletes them) and your own
files, wherever they are, listed under `Kept:`. It deletes nothing when a settings file cannot be
read.

Something of Cortex can stay: a drive that is not connected
(`Cannot be reached:`), an index inside your documents folder, a link. The
settings then stay too, and each line says how to finish:

1. Do what the line says.
2. Run `cortex purge` again.

Already uninstalled? Install Cortex again, then run `cortex purge`: it deletes
only what Cortex wrote.
