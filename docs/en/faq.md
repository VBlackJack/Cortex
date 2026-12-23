# Frequently asked questions

[Français](../fr/faq.md) | **English**

[Back to table of contents](index.md)

These answers describe the current Cortex behavior. For detailed procedures,
see [Windows installation](windows-install.md), [installation from source](setup.md),
[configuration](configuration.md), the [user guide](user-guide.md), and
[security](security.md).

<!-- faq:install-or-source -->
## Should I use the Windows installer or install Cortex from source?

Use `Cortex-Setup.exe` for a standard Windows installation. It does not require
Python, installs the application under `%LOCALAPPDATA%\Programs\Cortex`, adds the
shortcuts and user `PATH`, and provides the verified model payload. This is the
recommended path for a user workstation.

Installing from source requires Python 3.11 to 3.13. Choose it only to develop
Cortex, modify the code, or test a revision that has not been released yet.
Using `py -m pip install -e .` followed by `cortex setup` installs editable
dependencies, initializes configuration, and registers MCP clients; it is a
development path, not the supported end-user installation. The standalone macOS
and Linux binaries do not require Python either.

<!-- faq:connect-ai-tool -->
<a id="connect-ai-tool"></a>
## I installed an AI tool after Cortex. How do I connect it?

1. Open Cortex Companion.
2. Open `Settings`, then find `AI tools`.
3. Click `Check` (or `Check again`).
4. If `Connect my AI tools` is shown, click it. If it is not, read the message:
   every tool found is already connected, no tool was found, or a tool did not
   answer in time (click `Check again` later).
5. Close the AI tool, then open it again.

Without Companion:

```powershell
cortex register
```

Cortex connects Claude Desktop, Claude Code, Codex, Gemini, Antigravity, LM Studio, Cursor, Windsurf and VS Code.

**A JSON settings file with comments** is never edited:

- VS Code and Gemini: `cortex register` prints the entry. Add it by hand. If
  there is already a `cortex` entry, replace its `command` and `args`.
- Other tools: `cortex register` and `cortex check` say that the file is not
  valid JSON. The tool cannot read it either.
- To disconnect, `cortex unregister` asks you to remove the entry by hand.

<!-- faq:up-to-date -->
<a id="up-to-date"></a>
## Are my documents up to date?

1. Open Cortex Companion.
2. Read the first message on `Home`.
3. If it offers `Update my documents`, click it.

Without Companion (it writes nothing):

```powershell
cortex status
```

| `cortex status` answers | What it means | What to do |
|---|---|---|
| `Up to date.` | The search holds your documents. | Nothing. |
| `... to update: ...` | Files are new, changed or deleted. | Update. |
| `The settings changed ...` | The choices changed. | Update. |
| `The last update was interrupted.` | It stopped before the end. | Update. |
| `The last update did not finish ...` | Something went wrong. | Update, then [read why](#update-failed). |
| `Collected Confluence pages are waiting to be indexed.` | The pages are downloaded, not yet searchable. | Update. |
| `This version of Cortex must index ... again. Searches keep working meanwhile.` | Once, after some upgrades. | Update. |
| `The index must be rebuilt: ...` | The search cannot use the index. | [Start from scratch](user-guide.md#start-from-scratch-model-changed-index-corrupted). |
| `Cortex cannot tell whether the index is up to date: ...` | A check could not be done. The reason follows. | See below. |
| `Nothing has been indexed yet.` | No update ran. | Update. |
| `No folder is configured.` | Cortex has no documents folder. | [Choose it](#change-kb). |
| `The configured folder cannot be reached.` | A drive or a share is away. | Connect it, or [choose another folder](#change-kb). |
| `The configuration is invalid.` | The settings file is damaged. | Run `cortex doctor`. |

"Update" means: `Update my documents` in Companion, or `cortex sync`. The button
is called `Read my documents again` when everything must be indexed again, and
`Try again` after a failure.

When Cortex cannot tell:

- the folder answers too slowly: check again later;
- the folder is empty: connect the drive; what was indexed before is kept;
- some folders cannot be read: restore your access. If the answer also shows
  `Missing sections:`, put that folder back, or run `cortex sections` to see the
  list;
- the collected Confluence pages cannot be checked: correct the file or folder named below the answer;
- no complete update is on record: update once. This is normal right after an upgrade from an earlier version.

<!-- faq:update-failed -->
<a id="update-failed"></a>
## My update failed. What do I do?

1. Open `History` in Companion.
2. Open `What happened` under the update.
3. Read which file is named, and why.
4. Correct the cause.
5. If `History` shows a button, click it. Otherwise open `Synchronization` and
   click `Update my documents`. After a complete failure, the button is called
   `Try again`.

`History` lists only the updates made by Companion. For another update (AI tool,
`Cortex Sync`, command line), run `cortex sync`: its result lists the problems.

Without Companion, the result of this command lists the same problems:

```powershell
cortex sync
```

| Frequent cause | What to do |
|---|---|
| A file is open in another program, access is refused, it is damaged or protected by a password | Close or repair it, then update. |
| A text file is not saved in UTF-8 | Save it in UTF-8, then update. |
| A folder cannot be found | Connect the drive or the share, or choose another folder. |
| Another update is running | Wait for it to finish. |
| The Confluence access token is missing, expired or refused | Save a new one in `My sources`. |
| Confluence did not answer | Check your network, then update. |
| The index was built with another search model | [Start from scratch](user-guide.md#start-from-scratch-model-changed-index-corrupted). |

**What stays searchable:**

- the older version of a file that could not be read;
- the content of a folder that is missing or cannot be read;
- the Confluence pages downloaded before;
- after a stopped update, what was already added. The next update does the rest.

Still failing? Run `cortex doctor`. It says what is wrong and what to run.

<!-- faq:nothing-found -->
<a id="nothing-found"></a>
## The search finds nothing. Why?

Check these points in order.

**1. Is the document indexed?**

- Open `Home` in Companion, or run `cortex status`.
- If an update is needed, run it.

**2. Can Cortex read this file?**

- Cortex reads Markdown (`.md`) and PDF files.
- A scanned PDF holds images, no text: it cannot be searched.
- A Markdown file with almost no text is left out.
- By default, a Markdown file over 1 MB or a PDF over 50 MB is left out.
- Some folders are never read, `_archive` or `_trash` for example, and the file `00_INDEX.md`. `cortex config` lists them. A folder whose name starts
  with a dot is never read either.

**3. Is a filter set?**

- In Companion, remove the filters of `Search`.
- On the command line, remove `--section` and `--source-kind`.

**4. Is it the right folder?**

- Look at `Settings` > `Documents folder`, or run `cortex config`.
- With sections, only the named folders are searched. `cortex sections` lists them.

**5. Was the AI tool open while you changed the settings?**

- Close it, then open it again.

<!-- faq:data-locations -->
## Where do configuration, the index, models, and logs live, and how much space is needed?

Lightweight configuration lives in `%APPDATA%\Cortex\config.toml`. By default,
generated local data lives under `%LOCALAPPDATA%\Cortex`:

- `chroma_db\` and `lexical.db` hold the search index;
- `ingestion\` holds the downloaded Confluence pages;
- `models\` contains the ONNX models;
- `logs\cortex.log` and its rotations contain logs;
- `chroma_db.write.lock` coordinates writes.

The attested model payload contains 12 files totaling 386,522,634 bytes
(368.62 MiB). Index size depends on the corpus. Each log file is capped at
5,000,000 bytes, with at most five backups. Source documents remain in the
selected knowledge-base folder.

<!-- faq:change-kb -->
<a id="change-kb"></a>
## How do I change the knowledge-base path after installation?

1. Open `Settings` in Companion.
2. Under `Documents folder`, click `Browse` and choose the folder.
3. Click `Save the folder`.
4. Open `Synchronization` and click `Update my documents`.
5. Close your AI tools, then open them again.

Without Companion:

```powershell
cortex config set --kb-path "D:\NewKnowledgeBase"
cortex sync
```

Give the full path of the folder. The update adds the files of the new folder and removes from the search those that are no longer there. Your files are never deleted.

The `CORTEX_KB_PATH` variable, when it exists, wins over this choice for every program that sees it. Give it the full path of the folder.

To start again with new settings and a new index, see [Reinstall and reset](windows-install.md#reinstall-and-reset).

<!-- faq:sync-after-edits -->
<a id="sync-after-edits"></a>
## Must I reindex after adding, changing, or deleting documents?

Yes. Cortex does not watch your files. Choose one way:

- **Now:** in Companion, open `Synchronization` and click `Update my documents`.
- **Automatically:** open `Schedule`, then click `Turn on automatic update`.
- **Command:**

```powershell
cortex sync
```

An AI tool can also run the update with `cortex_sync`.

An update reads new and changed files, and removes from the search the files you deleted, emptied or excluded.

To rebuild the index after a model change or a corruption, follow [Start from scratch](user-guide.md#start-from-scratch-model-changed-index-corrupted).

<!-- faq:client-not-seeing-cortex -->
<a id="client-not-seeing-cortex"></a>
## My client cannot see Cortex. What should I check?

1. Close the AI tool completely, then open it again.
2. In Companion, open `Settings` > `AI tools` and click `Check` (or `Check again`).
3. If the tool is not connected, click `Connect my AI tools`.

Without Companion:

```powershell
cortex check --clients all
cortex doctor
```

`cortex check` verifies the connections of the AI tools. `cortex doctor` changes nothing: it says first what is wrong, and what to run for each problem. `cortex doctor --all` lists every check.

When Claude Code does not answer in time, the doctor says so as a warning (exit code 0). It does not call the connection missing.

If the entry is missing, run `cortex register`, then restart the AI tool. Your other MCP servers are kept.

<!-- faq:uninstall -->
<a id="uninstall"></a>
## What does Windows uninstall remove, and how do I clean everything?

The uninstaller removes the program and keeps your documents, settings and index: see [Uninstallation](windows-install.md#uninstallation) for what it removes.

To delete the data too, run `cortex purge` before you uninstall. Look first with
`cortex purge --dry-run`. Your documents are never deleted.

<!-- faq:logs -->
## Where are the logs, and how do I read them?

The main log is `%LOCALAPPDATA%\Cortex\logs\cortex.log`. Cortex also writes
operational messages to stderr. Logs rotate at 5,000,000 bytes per file with
five backups, and never contain document or chunk text: only paths, statuses,
errors, and counters.

In PowerShell, show the latest lines with:

```powershell
Get-Content "$env:LOCALAPPDATA\Cortex\logs\cortex.log" -Tail 100
```

For a shareable diagnostic, start with `cortex doctor` and include only relevant
log lines.

<!-- faq:offline-models -->
## Does Cortex work offline, and how are models managed?

The Windows installer provides the embedding and reranker payload under
`%LOCALAPPDATA%\Cortex\models`. At startup, Cortex verifies every file against
the embedded SHA-256 manifest, then forces `HF_HUB_OFFLINE=1`. An installation
made with this installer can therefore index and search without Hugging Face
access.

An installation from source or a raw standalone binary must download models on
first use if its cache is empty. Revisions and required files are pinned in
`models.lock`. Dependency installation and that first download use the network,
but knowledge-base content is not sent.

<!-- faq:pip-audit -->
## Why does pip-audit ignore some vulnerabilities?

Some advisories against locked packages have no usable fixed release and concern
code that Cortex never runs: the ChromaDB HTTP server, the `orjson` functions
that ChromaDB calls only for HTTP, and the `ImageMath` module of Pillow. The list and the reasons are in
[Ignored vulnerabilities](security.md#ignored-vulnerabilities).

The audit still covers the entire locked transitive dependency tree, and any
other vulnerability fails the job. An ignore is removed as soon as a fix can be
pinned.

<!-- faq:parallel-clients -->
<a id="parallel-clients"></a>
## Can I use multiple Cortex clients in parallel?

Yes. Searches run side by side.

Only one update writes at a time. When a second one starts:

- it waits up to 30 seconds, then stops without changing anything;
- Companion says `Another update is already running. Wait for it to finish.`;
- `cortex sync` says it and ends with code 2;
- an AI tool is told that the update was not started, and to try again.

With the shared service, an AI tool that asks for an update already running gets the result of that update.

If a program stops or crashes, Windows releases its lock: there is nothing to clean up.
