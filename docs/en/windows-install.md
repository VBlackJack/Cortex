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
2. In PowerShell, run `Get-FileHash .\Cortex-Setup.exe -Algorithm SHA256`, then
   verify that the digest exactly matches the `Cortex-Setup.exe` line in
   `SHA256SUMS`.
3. Double-click only after that check. Until the binary is signed, SmartScreen
   may still show an unknown-publisher warning; then select `More info` and
   `Run anyway`.
4. On the `Knowledge base folder` page, choose your folder. The default is
   `%USERPROFILE%\Documents\Cortex-KB`; it may start empty.
5. Keep the recommended choices: `Index everything in this folder (recommended)`
   and `Shared background service (recommended)`. Check
   `Customize advanced options (sections, startup mode)` only to choose
   `Organize into sections (advanced)` (`knowledge`, `projects`, `notes`) or
   `Separate instance per AI app`.
6. If your team gave you a profile file, choose it on the
   `Team profile (optional)` page. Otherwise leave it blank.
7. On the last page, keep `Launch Cortex Companion` selected and click
   `Finish`. Installation never starts indexing.
8. In Companion, click `Update my documents` on `Home` (or open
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
3. Paste the link of a page or a space, then click `View the documents to add`.
4. Enter your Confluence access token and its expiry date, then click
   `Save and continue`.
5. Choose what to add, then confirm.
6. Click `Update my documents`.

Companion writes the settings itself. Windows keeps the token safe; Cortex writes
it to no file.

## Terminal-free use

Cortex Companion is in the Start menu.

1. Choose your folder: `Settings` > `Documents folder` > `Browse`, then
   `Save the folder`.
2. Add your documents to it.
3. Click `Update my documents` on `Home`.
4. Connect your AI tools: `Settings` > `AI tools` > `Connect my AI tools`.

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
registers the clients, but does not launch Companion or index documents. The old
`/INDEX` option is rejected before installation. Run synchronization separately
after the installer exits successfully:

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
- `Reset configuration and clear the generated index` removes Cortex's
  configuration and generated data, then applies the folder and mode chosen in
  the wizard.

What a reset never touches:

- your documents;
- the model files;
- files that Cortex did not create in `%LOCALAPPDATA%\Cortex`: they are kept and
  named (`Kept (not created by Cortex)`).

A reset is refused, and nothing is deleted, when:

- your documents folder or a section folder is inside `%LOCALAPPDATA%\Cortex`;
- the settings cannot be read and that folder holds something Cortex did not
  create.

A reset stops the shared Cortex service itself. If something still holds it,
nothing is deleted: close your AI tools, run `cortex daemon stop --wait`, then try
again. In per-client mode, close your AI tools first.

If a reset or the setup fails, the last page of the installer says why, and the
installer log holds the output of the setup.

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

`cortex purge` deletes the settings, the index, the logs, the downloaded
Confluence pages and the stored Confluence token. It keeps your documents, the
downloaded models (`--include-models` deletes them) and what Cortex did not create
(listed under `Kept:`). It deletes nothing when a settings file cannot be read.

Already uninstalled? Delete `%APPDATA%\Cortex` and `%LOCALAPPDATA%\Cortex` by
hand. First check that no document of yours is inside them.
