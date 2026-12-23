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
4. Choose the knowledge-base folder. The default is
   `%USERPROFILE%\Documents\Cortex-KB`; it may start empty.
5. By default, Cortex uses `Index everything in this folder` and the shared
   background service. Check `Customize advanced options` on the folder page
   only if you want to switch to `Organize into sections` (`knowledge`,
   `projects`, `notes`) or change the startup mode.
6. On the completion page, keep `Launch Cortex Companion` selected and click
   `Finish`. Installation never starts indexing.
7. In Companion, click `Update my documents` on the `Home` screen when ready
   (or open `Synchronization`). Duration depends on the number and size of
   your documents; follow the result there. Then restart the registered AI
   applications.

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

After Companion connects to Cortex:

1. Save the masked Confluence PAT under `Settings`.
2. Open `My sources`, select `Add a source`, and paste a full page URL.
3. Choose the PAT expiry and classification, then verify the inferred space key.
4. Select `View the documents to add`, then confirm the page.

Companion creates and validates `%APPDATA%\Cortex\confluence.toml`; manual
editing is not required. The PAT stays in the DPAPI-protected Windows
Credential Manager and is never copied into TOML.
The delivered converter is selected and validated automatically. Advanced
options exist only for developers who need to test another binary.

## Terminal-free use

Cortex Companion is added to the Start menu and opens after a guided install.
For first use:

1. Open `Settings`. Companion normally detects the `cortex.exe` installed in the
   parent folder of the same Cortex installation. If the path needs correction,
   select `%LOCALAPPDATA%\Programs\Cortex\cortex.exe`, then `Save and connect`.
   On a slow computer, also select a 15, 30, 60, or 120 second maximum Cortex
   command timeout; the default is 30 seconds. Since `2026.0901.02`, this value
   applies to the compatibility check, Cortex settings reads, and
   `My sources` commands. If it expires, Companion keeps mutations
   disabled and directs the user back to `Settings` to increase the value.
2. Verify the `Knowledge base folder`. To change it, choose an existing folder,
   then select `Save the folder`.
3. Add documents to that folder.
4. Click `Update my documents` on `Home` (or open `Synchronization` and select
   `Synchronize local documents`). The screen remains available to follow the
   result and inspect details if the operation fails.

Companion follows the Windows language and theme. To change them, open
`Appearance and language` in `Settings`; `Follow Windows` restores the default.
A language change applies the next time Companion starts.

Two technical shortcuts remain available in the Start menu:

- `Cortex Sync` indexes new documents and keeps the console open to show the
  result.
- `Cortex Doctor` validates the installation and also keeps its result visible.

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

- `Keep my current configuration` is the conservative default. The existing
  folder, mode, and index stay intact, and nothing is indexed. An upgrade
  refreshes the clients that already use Cortex; an installation after an
  uninstall connects them all again.
- `Reset configuration` removes only Cortex's configuration and generated data
  under `%LOCALAPPDATA%\Cortex`, then applies the folder and mode selected in
  the wizard. The document folder is never deleted.

Close AI applications before a reset: an active server may hold the index open
and make the operation fail safely. Silent installs still default to Keep;
`/RESETCONFIG` explicitly requests a reset:

```powershell
Cortex-Setup.exe /VERYSILENT /RESETCONFIG /KBPATH="C:\Docs\Cortex-KB" /INDEXMODE=whole
```

## Uninstallation

If an upgrade was interrupted (power cut, Setup stopped by hand), run Setup again
before uninstalling.

Uninstall Cortex from `Settings > Apps`. While your documents are being indexed,
the uninstaller asks whether to go on; a silent uninstall waits a few seconds and
goes on. The uninstaller:

- removes Companion's scheduled task, only when the ownership token matches; an
  absent or foreign task is never deleted;
- stops the shared service (`cortex daemon stop`);
- runs `cortex unregister --yes --clients all` before deleting the binary;
- deletes the installed files, including the offline models under
  `%LOCALAPPDATA%\Cortex\models`, and the daemon folder
  `%LOCALAPPDATA%\Cortex\daemon`;
- removes only its own entry from the user PATH.

The Cortex configuration, local Companion settings, index, and document folder
are preserved so that an uninstall never destroys user data. Run
`cortex purge` before uninstalling to also remove the Cortex configuration
and index.
