# Release notes

[Français](../fr/notes-de-version.md) | **English**

[Back to the table of contents](index.md)

This page summarizes user-visible changes. See the
[technical changelog](../../CHANGELOG.md) for complete details.

Interface controls are named as the current version shows them, including in entries
about earlier versions, so a control quoted here can be found on screen today.

<!-- release:2026-1223-00 -->
## 2026.1223.00 - 2026-12-23

- A reset or `cortex purge` no longer deletes your own files: the last version could erase documents and other files kept in Cortex folders. Both remove only what Cortex recognizes as its own, and purge lists what it deletes and keeps before asking. After a Confluence download, only the old pages that Cortex downloaded are removed, no longer whole folders with your files in them.
- A folder that cannot be read, or a documents folder found empty, no longer removes its content from the index.
- `cortex status` says whether the index is up to date, what changed, which files could not be read and what to do next.
- A first `cortex setup` on an ordinary folder now indexes it: the command asks for the folder, the AI tools, then indexes.
- Search answers are shorter and readable, and AI tools can read the rest of a document with `cortex_read`.
- The server answers at once and searches keep working during an update. With one server per AI tool, it uses far less memory at rest.
- The installer upgrades with AI tools open and puts the previous version back when something blocks.

Paired Companion 2026.1223.00:

- The automatic update now updates your documents, not only the Confluence pages, and works without Confluence.
- Home says the state of your documents in one sentence, offers one useful action and lists what needs a look.
- Synchronization shows the steps of an update, and History says in words what each one did and which files could not be read.
- My sources asks for the folder first, and says when your changes are not applied yet.
- Search keeps your results while you edit the question and shows a readable excerpt.
- A failed action is now reported instead of staying silent.

Click "Update my documents" in Companion after installing with the combined installer: the index is kept, but the installer does not index. Until that first update ends, Cortex cannot confirm that the index is up to date. Restart your AI tools. If Companion updates every hour, each run now reads your whole documents folder: with a large folder, prefer once a day (page Schedule). A script that reads the answers of the MCP tools must be changed: they are now text only, and the update answers in sentences.

Known limit: an AI tool that stays open can stop getting answers from Cortex when the shared service is lost several times within five minutes (for example after several settings changes in a row), when it cannot start again in time, or when another version of Cortex takes it over. Your documents and your index are not affected: close the AI tool completely and open it again. Version 2026.1205.00 has the same limit.

<!-- release:2026-1205-00 -->
## 2026.1205.00 - 2026-12-05

- Cortex output sent to a pipe or a file is now always UTF-8, in both the installed executable and source installs, so accented paths and Confluence titles no longer break Companion screens on machines that use a legacy Windows code page.
- `cortex profile apply` refuses a team profile that changes the Confluence server (`base_url`) or the Windows credential entry (`credential_target`) unless `--allow-connection-change` is passed, and `--include-connection-changes` reports the old and new values in `--json`. `cortex purge` now deletes a non-default credential entry only when Cortex wrote it.
- Vault PDFs are reported fresh and can be opened from search results, and notes that declare `source_kind` as `doc` or `message` stay managed by vault sync. No reindex is required.
- Search and indexing fixes: queries are normalized to NFC, a date-only `occurred_at_to` or `updated_at_to` bound includes the whole day, and index health reflects every error code seen. Naive frontmatter timestamps are read as UTC and a UTF-8 BOM no longer hides frontmatter; both apply to notes indexed after this release (editing a note re-indexes it).
- The shared daemon and its relays are more resilient: planned drains no longer push clients to the in-process fallback, log rotation is safe across concurrent processes, and `cortex doctor --json` caps each recent error line at 500 characters.
- The Windows installer removes stale Companion and Converters files on upgrade, and the user documentation now covers the `/SERVERMODE=shared|per-client` switch and stopping the shared service before an uninstall or a rebuild.

Paired Companion 2026.1205.00:

- Importing a team profile shows the old and new Confluence server and credential entry before you confirm, warns that the stored credential will be sent to the new server, and applies exactly the previewed file.
- The `AI tools and health` card no longer always reports a failure, and a successful AI client registration is no longer reported as a failure when the follow-up health check fails.
- Sync cancellation, worker startup and background service stop are more reliable; profile errors, version and service status messages are localized and plain-language; row buttons and the source tree have accessible names, and sync progress announcements are throttled for screen readers.
- Updates the paired minimum CLI version floor to `2026.1205.00`.

Upgrade Cortex and Companion together with the combined installer: Companion 2026.1205.00 requires Cortex 2026.1205.00 or newer.

<!-- release:2026-1204-00 -->
## 2026.1204.00 - 2026-12-04

- Default search retrieval switches from `vector` to bilingual `hybrid` (vector plus FTS5 RRF fusion) across `cortex_search`, `cortex search`, and the shared Cortex daemon after real-corpus calibration measured +30 points on `Recall@5` (`0.6000` to `0.9000`, zero recall regressions) at `137.81 ms` warm p50 latency.
- Explicit `vector` and `rerank` modes remain available whenever lowest latency or cross-encoder precision is preferred; if a local lexical index is missing or incompatible, searches automatically fall back to `vector-only` with a structured degraded flag rather than failing.

Paired Companion 2026.1204.00:

- The `Auto (Default)` option in `Retrieval mode` automatically inherits Cortex's new `hybrid` default without extra configuration, while `Vector`, `Hybrid`, and `Hybrid + Rerank` remain selectable directly on the `Search` screen.
- Updates the paired minimum CLI version floor to `2026.1204.00`.

Upgrade Cortex and Companion together with the combined installer: Companion 2026.1204.00 requires Cortex 2026.1204.00 or newer.

<!-- release:2026-1203-00 -->
## 2026.1203.00 - 2026-12-03

- `cortex doctor --json` and `cortex register --json` add machine-readable health checks and one-click MCP client registration for desktop diagnostics and onboarding.
- Confluence `children` macros now expand into direct links to child pages during export and conversion so parent overview pages remain navigable and searchable.
- The Windows installer (`Cortex-Setup.exe`) streamlines first-time setup to three clicks by default (hiding advanced section and startup screens behind an optional checkbox), recommends shared server mode, and supports a team profile selection page during installation.
- The shared Cortex daemon preserves active MCP sessions and relay resilience across host sleep/wake cycles, fast-paths `cortex config` and `cortex daemon` control commands, adds `cortex daemon stop --json`, and strengthens `cortex purge` daemon-active checks and untrusted search-excerpt framing.
- `eval/calibrate_retrieval.py` provides a read-only calibration harness to compare `vector`, `hybrid`, and `rerank` strategies on custom anonymized queries against a local index, while legacy `install.bat` has been retired in favor of the Windows installer and editable source setup.

Paired Companion 2026.1203.00:

- Light, Dark, and `Follow Windows` themes join a top-level `Appearance and language` card in `Settings`, persisting preferences immediately without reconnecting the CLI.
- `Settings` promotes `AI tools and health` (one-click MCP client registration, read-only diagnostics, and copyable support report) alongside collapsible `Sections`, `Team profiles` (import/export), `Confluence credentials`, and `Background AI service` expanders.
- Navigation is reordered by daily frequency and terminology unifies around `Synchronization` instead of `Local database`; `Search` is compacted with automatic selection of the first result and double-click opening, `Home` adds an optional AI-tool connection step with `Versions and updates` collapsed unless an update is available, `History` displays local anonymized usage statistics, and `Confluence scheduling` offers `02:00`, `08:00`, `12:30`, and `18:00` quick presets.

Upgrade Cortex and Companion together with the combined installer: Companion 2026.1203.00 requires Cortex 2026.1203.00 or newer.

<!-- release:2026-1202-01 -->
## 2026.1202.01 - 2026-12-02

The 2026.1202.00 build stopped in the Windows release workflow before anything was published, when `.NET SDK 10.0.404` rejected generating the Confluence converter solution file with `dotnet sln add`. The published version is 2026.1202.01, with the same content plus that workflow fix.

- Excerpts returned by `cortex_search` are now explicitly framed with prompt-injection boundary delimiters so AI clients can distinguish retrieved knowledge-base text from tool instructions, accompanied by an enterprise security brief.
- `cortex purge` cleanly removes local index files, configuration, runtime state, and stored Windows credentials with verifiable reporting.
- Shareable non-secret team profiles are now supported through `cortex profile` and the Windows installer `/PROFILE=` switch, while `cortex doctor` adds the `network.tls_proxy` check and inspects shared daemon and embedding-fingerprint status.
- Local anonymized usage metrics are available through `cortex stats --json`.
- Desktop search requests from Companion can now use the shared Cortex daemon `desktop` JSON-RPC channel over the local endpoint, with hardened relay fallback, a 300-second drain timeout, launcher fast path, and clean installer shutdown.
- `fastembed` moves to `0.9.1` with an attested bit-for-bit fingerprint migration so existing indexes are preserved without unnecessary rebuilds, and Pillow moves to `13.0.0`, clearing all eight prior image-decoder CVE ignores.
- Full and incremental synchronizations are significantly faster thanks to hash-first skips before Markdown/PDF chunking, single-pass Chroma snapshots, vault-PDF domain isolation, batched lexical writes, and vector-first hit hydration.
- Lexical search moves to `v3` (`title` and `header` BM25 weights, bilingual English/French stopwords with accent folding, two-phase query matching, and heading deduplication before reranking), improving bilingual hybrid retrieval quality.
- Markdown chunking moves to `v4` with lossless CommonMark code-fence-aware splitting, alongside PDF ligature normalization and per-page cache cleanup. The next `cortex sync` automatically upgrades your local lexical database to `v3` and re-chunks documents to `v4`.

Paired Companion 2026.1202.01:

- Search requests route through the shared Cortex daemon named pipe (`CortexDaemonClient`) when available, falling back automatically to the CLI process runner.
- Search adds a `Retrieval mode` selector (`Auto (Default)`, `Vector`, `Hybrid`, `Hybrid + Rerank`) and displays a localized latency summary after each search.
- Catalog progress lines stream into the source selection dialog with localized 5-minute timeout guidance.

Upgrade Cortex and Companion together with the combined installer: Companion 2026.1202.01 requires Cortex 2026.1202.01 or newer.

<!-- release:2026-1021-03 -->
## 2026.1021.03 - 2026-10-21

- A section can now live outside the knowledge base folder. When a section folder moves, mount it where it now lives instead of rebuilding the index: `cortex config roots --json` lists every section with the folder Cortex reads it from, `cortex config set-root <section> <path>` mounts a section on another folder, and `cortex config clear-root <section>` reads it from the knowledge base folder again (both take `--json` and the hash returned by the listing, as described in the user guide). The index stays valid after the move: the documents keep their identity, so the next synchronisation skips the unchanged files instead of indexing them again. `cortex doctor` flags a mounted section whose folder is missing. Mounts apply when the knowledge base is indexed by sections; restart the AI applications after a change.
- Synchronisation statuses now tell a configuration problem from a damaged index. A run whose only errors come from the configuration, such as a section folder that cannot be found, is reported as partial with both indexes healthy and the new `fix_configuration` recommendation, instead of a damaged index and a `retry_sync` that no retry could satisfy. Read such a partial run this way: the index is intact and searchable, the content already indexed for the unreachable section is kept, and nothing improves until the knowledge base path, section folder or setting named in the errors is corrected. Each recommendation now says one thing: `retry_sync` or `repair_lexical`, the index itself needs attention; `fix_configuration`, correct the configuration first; `check_sources`, some files could not be read; `none`, nothing to do. Without `--json`, `cortex sync` ends with one line saying what to do.
- `cortex doctor` runs in about ten seconds on a large index: 12 seconds on 165,000 chunks, where it used to take two to six minutes. It no longer extracts PDF files to judge their freshness, and its report keeps the same categories.
- An MCP session that stays open for days now sees the documents indexed after it started. Until now, an AI application kept open for a long time missed everything that a later synchronisation, from Companion, the scheduled task or the console, had added, until the application restarted; the server now reopens its index when it has changed.
- A shared server is available as an opt-in. Each AI application normally starts its own Cortex server, which loads the model and the index for itself, and with many applications and agents open those copies add up. With the shared mode, Cortex runs one server per user instead of one per AI application, and the configurations of the AI applications do not change. Measured on the author's machine with 30 sessions: about 2 GB of memory and 2 seconds to the first search result, instead of about 35 GB and 23 seconds. Turn it on with `cortex config set-server-mode shared` (with `--json` and the hash from `cortex config server --json`) or with `mode = "shared"` in the `[server]` table of `config.toml`, then restart the AI applications; `cortex daemon status` shows the shared server. The default does not change. To come back, set the mode to `per-client`, restart the AI applications and run `cortex daemon stop`. A session that cannot reach the shared server runs its own server, as before. Known limit: a shared server started from inside some AI applications stops when that application closes; the next session, from any application, starts a new one within a few seconds.
- The release build chain now runs on every push, so the steps that stopped the 2026.1021.00 and 2026.1021.01 builds are rehearsed before a version is tagged rather than discovered after.

Paired Companion 2026.1021.03:

- Settings has a new Sections card that lists every indexed section with the folder Cortex reads it from, marks the sections mounted outside the document folder, and warns when a section folder cannot be found, since that section is then no longer indexed.
- Each section can be mounted on another folder with `Mount elsewhere`, or read from the document folder again with `Use the default location`. Both actions ask for confirmation, since they change what the next update indexes; after a saved change, restart the applications that use Cortex.
- History answers the `fix_configuration` recommendation with `Fix the configured section roots` instead of suggesting a retry.
- A local update that is partial only because a configured section could not be reached, with both indexes healthy, counts as a usable index, with a notice on the run result and on the overview.

Upgrade Cortex and Companion together with the combined installer: Companion 2026.1021.03 requires Cortex 2026.1021.03 or newer.

<!-- release:2026-1021-02 -->
## 2026.1021.02 - 2026-10-21

The 2026.1021.00 and 2026.1021.01 builds stopped in the release workflow before anything
was published: the refreshed dependency lock had moved the `tokenizers` library to 0.23.3
while the bundled license still named 0.23.1, then the wheel build met a `setuptools`
version other than the one the project declared. The published version is 2026.1021.02,
with the same content plus those two corrections and tests that keep the files aligned.

- The Cortex executable now ships as a folder instead of a single self-extracting file. It starts in one to three seconds instead of 13 to 18, no longer unpacks itself into the temporary folder at every start, and no longer leaves orphaned `_MEI` folders behind when an AI application or Companion stops it. The portable archives now unpack to a `cortex/` folder that holds the executable, its runtime and its licenses; keep that folder whole.
- Cortex moves to the MCP Python SDK 1.30.0 and refreshed dependencies, which clears the security advisories reported against the previous versions.
- Installing from source now requires Python 3.11 to 3.13; Python 3.10, which reached end of life, is no longer supported. The standalone executables embed CPython 3.13.
- `cortex doctor` now runs on a damaged configuration file: it reports the configuration as invalid instead of stopping with a Python traceback.
- `cortex setup` no longer damages the configuration of an AI application that contains array tables, as Codex can: it used to rewrite the next entry or, on removal, delete everything after the Cortex entry.
- A source file that cannot be read now gives a partial synchronisation with the `check_sources` recommendation and a healthy index, instead of a failure on every run that no retry could fix.
- `cortex sync` returns the documented exit codes without `--json` too, with a one-line error message instead of a traceback.
- A rejected certificate, an unknown Confluence host or a refused connection is now reported as a permanent failure instead of being retried as a temporary one, and the underlying cause is written to the log.
- `cortex setup --reset` keeps the model files installed by the Windows installer, so search keeps working offline after a reset.
- A knowledge base folder whose path contains an emoji is now written as a valid configuration; Cortex refuses to save a configuration it could not read back.
- The executable reports a rejected embedded model payload in one clear line instead of a traceback on every command.
- `release.bat` now commits `server.json` with the version, and the dependencies are scanned for new advisories every week.

Paired Companion 2026.1021.00:

- Screen readers announce which scope is being confirmed when adding a source, and the scheduling screen announces its outcomes as they happen.
- Every control shows the theme focus ring, and the selection colours of search results and the source tree, as well as the date picker, follow the theme.
- A scheduled task stays conforming after the interface language changes: its description is now the same in every language.
- An invalid, locked or unreadable Confluence configuration is explained in the interface language, with the profile path.
- The configured command line delay is honoured everywhere, including the configuration check of a document update and the scheduled task.
- A document update whose only errors are unreadable sources counts the documents as ready and says how many sources could not be read.
- Two French labels that were left in English are translated.

Upgrade Cortex and Companion together with the combined installer, which replaces the previous single-file executable with the new folder. A portable installation must be replaced by the new `cortex/` folder as a whole.

<!-- release:2026-0909-04 -->
## 2026.0909.04 - 2026-09-09

Windows installation now finishes without indexing documents in a hidden process. After clicking Finish, start synchronization in Cortex Companion to follow its result. Upgrades and resets also leave indexing to this separate step. Automated deployments must replace the old `/INDEX` switch with a separate `cortex sync` after successful installation.

<!-- release:2026-0909-02 -->
## 2026.0909.02 - 2026-09-09

Publishes the ingestion and multilingual search fixes from 2026.0909.01 with the correct binary asset set. The previous version reached PyPI and the MCP Registry; its GitHub binary publication was stopped by the artifact-set check. Benchmark reports remain CI evidence.

<!-- release:2026-0909-01 -->
## 2026.0909.01 - 2026-09-09

- Removed Confluence documents are reconciled for custom targets as well as the standard target. An unreadable subtree preserves the last published generation.
- Changes to a Confluence target or classification regenerate the affected material. Partial failures remain pending instead of reporting the new configuration fully applied.
- Search defaults to multilingual vector retrieval. Hybrid and reranked search remain available through `--retrieval-mode` in the CLI and `retrieval_mode` in MCP. Existing clients use the new default without changing their commands.
- After upgrading, the next successful collection refreshes legacy publication revisions once; the following index sync removes accumulated obsolete versions. No manual deletion of the index is required.

<!-- release:2026-0909-00 -->
## 2026.0909.00 - 2026-09-09

- My sources brings local documents and Confluence together. Update my documents collects configured sources and then indexes them, with a clear next action on Home.
- Search has a resizable preview and recovery actions when no result matches. Settings puts documents and Confluence first and makes unsaved folder changes visible.
- Large source catalogues load completely within their safety limit. The page tree renders visible rows, keeps the selection summary available and reveals matching branches while filtering.
- Cancelling a page read or review preparation preserves the draft without saving changes. Failed edits can be reopened while the saved configuration is unchanged.
- A successful local-only update now finishes ready without requiring Confluence. Changing the saved document folder or configuration requires a new index, including after restarting Companion.
- The English and French guides now use the current interface labels.

Upgrade Cortex and Companion together with the combined installer. Run a document update once after upgrading: older indexing history does not contain the configuration evidence needed to confirm readiness.

<!-- release:2026-0908-01 -->
## 2026.0908.01 - 2026-09-08

- Switching the indexing mode no longer leaves stale copies in the index. A note changed after the switch kept its previous version next to the current one, and a search could return both; the next synchronisation removes those copies and keeps the current version only.
- Cortex Doctor no longer reports the Confluence documents as missing files. They live in Cortex's own store, not in the knowledge base folder, and the freshness summary now leaves them out.
- Cortex Doctor counts as recent only the synchronisation errors of the last seven days, says how many older lines it left out, and no longer warns about old noise.
- The synchronisation the installer starts after an update now writes to the log like a manual one.
- Companion's history keeps a run whose report lacks a counter. It says that detailed counters are not available instead of showing an unreadable entry.

Upgrade Cortex and Companion together with the combined installer.

<!-- release:2026-0908-00 -->
## 2026.0908.00 - 2026-09-08

- Pasting a page that a source already collects no longer ends in a refusal. The scope window says so up front, and once the scope is chosen Companion shows the two ways to merge it, side by side: widen the source, or replace its selection, each with the documents it adds and removes. A page under a tracked subtree is recognised as well; it used to look new and be refused later.
- Search no longer has a version requirement of its own. It follows the startup check like every other feature, and the message that asked for a particular Cortex version is gone.
- The preview document of the command line says whether the configured space already collects the page, and through which listed page.

Upgrade Cortex and Companion together with the combined installer.

<!-- release:2026-0907-03 -->
## 2026.0907.03 - 2026-09-07

- Nothing changes on screen. This version carries the checks that keep Cortex and Companion in step: every command line Companion sends to Cortex is now verified against Cortex itself before a release, so a renamed command fails the build instead of the desktop.
- Two tests that depended on how busy the machine was no longer do.

Upgrade Cortex and Companion together with the combined installer.

<!-- release:2026-0907-02 -->
## 2026.0907.02 - 2026-09-07

- Loading the page tree of a large space finishes instead of stopping partway. Reading a whole space takes about two minutes on six thousand pages, well past the default delay and with only seconds to spare under the highest one, so that read now has its own allowance; if it still runs out of time, the message says how many pages it had read.
- The scope window says when a page is already tracked, so the choice is made knowing it rather than refused afterwards.
- Companion refuses a Cortex older than the one it ships with, and says so, instead of failing later without an explanation.

Upgrade Cortex and Companion together with the combined installer.

<!-- release:2026-0907-01 -->
## 2026.0907.01 - 2026-09-07

- Companion speaks English. Its interface existed only in French, whatever the language of Windows; it now follows the Windows language and offers an explicit choice in Settings, applied the next time it starts.
- A language Companion does not ship falls back to English rather than to French.
- The English documentation names Companion controls in English, and the French documentation keeps the French names, so a control quoted in a page can be found on screen.

Upgrade Cortex and Companion together with the combined installer.

<!-- release:2026-0907-00 -->
## 2026.0907.00 - 2026-09-07

- Adding a Confluence source answers in about a second, whatever the size of the space. Measuring the scope no longer reads the space page by page, which took more than three minutes on a large one and left Companion showing nothing at all.
- The scope window is readable again. Its three options were drawn in the system text colour over the dark background.
- A timeout now says that it is a timeout. Loading a page tree no longer blames the network connection, and the advice names the highest delay you can actually select instead of suggesting an increase that silently reverts.
- Whole-space page counts can shift by one. The page you paste is no longer counted twice, and a space where you can see no page now reads zero instead of one.

Upgrade Cortex and Companion together with the combined installer. A Confluence deployment whose search does not answer with a total cannot measure a scope, and now says so instead of retrying.

<!-- release:2026-0906-02 -->
## 2026.0906.02 - 2026-09-06

- Manage followed sources directly from My sources, with search and a page tree.
- Review affected pages and subpages before saving; update search immediately or save for later.
- Undo the last removal during the session if configuration is unchanged. Remote originals are never deleted.
- See explicit readiness and recover with retry or Confluence reconnection.

Upgrade Cortex and Companion together with the combined installer. User acceptance and native accessibility checks remain manual.

<!-- release:2026-0906-01 -->
## 2026.0906.01 - 2026-09-06

- Companion starts with a guided overview and retained operation history.
- Add Confluence content by pasting one page or space link; connect in the same screen when needed.
- Review measured page counts before confirming the collection scope. Cancelling or authentication failure preserves configured sources.
- Guided collection starts indexing only after a successful collection; unknown freshness stays explicit.
- Search previews support copying excerpts and references; update checks are available on demand.

Upgrade both Cortex and Companion together using the combined installer. Live Confluence account, Narrator and physical DPI checks remain manual.

<!-- release:2026-0906-00 -->
## 2026.0906.00 - 2026-09-06

- Companion offers indexed search with excerpts, filters and explicit source
  opening through the new `cortex search --json` contract.
- Search supports Escape cancellation and discards responses to edited criteria.
  Sources that cannot be opened display an explanation.
- Unsaved settings and scheduling edits survive refresh; freshness and recovery
  actions are directly accessible.
- Published generation and latest observed successful indexing are displayed
  separately; missing evidence remains unconfirmed.
- Log failures no longer block workers, and cleanup failure after publication
  is reported as degraded maintenance.
- Search rejects lexical candidates absent from Chroma and preserves separate
  source domains with identical relative paths.
- A bilingual corpus, isolated benchmarks and recovery tests extend validation.
  The `release-pair` workflow verifies two explicit commit SHAs.

See [the validation guide](retrieval-validation.md) for commands and limits,
including the remaining manual Narrator and physical multi-monitor checks.

<!-- release:2026-0904-03 -->
## 2026.0904.03 - 2026-09-04

- Running the Cortex test suite on a developer machine no longer writes into
  the real Cortex log, so `cortex doctor` on that machine no longer lists
  errors that came from test fixtures.
- Cortex Companion: the two interoperability proofs kept under `tests/interop`
  are described in the README, with what they check and how to run them.

<!-- release:2026-0904-02 -->
## 2026.0904.02 - 2026-09-04

- `cortex sync` run from a console or from `sync.bat` now returns the same exit
  code as `--json`: a partial or failed sync no longer exits `0` silently, and
  Ctrl+C stops cleanly with exit code `130`.
- New `cortex search "your question"` command to query the index from the
  console, with `--section` and `--top-k`. The old `cortex sync --search` form
  is still accepted.
- Every command-line option is explained in `--help`, and the message shown
  when no folder is configured points to `cortex setup`.
- Cortex Companion shows a file counter during the local synchronization
  instead of an indeterminate bar; this Cortex is required to see it.
- Companion: the Confluence PAT is stored from Settings only, navigation and
  button labels are consistent, Enter submits the field being edited, a blocked
  screen says which screen to open, and a successful scheduling operation is no
  longer shown as a warning.
- The French installer pages have their accents back.

<!-- release:2026-0904-01 -->
## 2026.0904.01 - 2026-09-04

- The Confluence configuration file now writes page identifiers one way. They
  are `[[spaces.pages]]` tables, and a space configured with no page simply
  leaves the key out instead of writing an inline empty list. Files written
  before this release keep working unchanged; only `selection = "subtree"`
  still carries `pages = []`, because the key is required there and TOML has no
  way to write an empty list of tables.

<!-- release:2026-0904-00 -->
## 2026.0904.00 - 2026-09-04

- A Confluence space that collects nothing no longer looks healthy. A space
  whose page selection is empty is named in the log, counted apart from the
  spaces that did produce pages, and marks the source health as degraded. It
  used to enumerate nothing, log nothing, count as a success, and leave the
  health at `ok` - a space could stay unindexed for hours with every signal
  saying the synchronization went fine.
- Cortex Companion no longer leaves a space authorized with nothing to collect
  without telling you. Authorizing a space and adding its page are now one
  gesture: if the page is not added, Companion asks whether to keep a space
  that will collect nothing and removes it when you decline. First-run setup
  asks the same question, and so does removing the last page of a selection.
- Every space card states what the last collection covered, so a space sitting
  at zero pages reads as zero without opening a log or a configuration file.

<!-- release:2026-0903-02 -->
## 2026.0903.02 - 2026-09-03

- Cortex Companion can authorize a new Confluence space from the `Pages`
  screen. Paste the URL of any page of the space, pick its classification, and
  confirm; editing `confluence.toml` by hand is no longer the only way. Only
  the first-run screen could do this before, and it disappears once the file
  exists.
- Adding a page from a space that is not authorized yet no longer stops at an
  error. The card is filled in with the URL you just pasted, names the space it
  would authorize, and confirming adds your page in the same gesture.
- Error messages no longer end with the log lines Cortex wrote while it worked.
  Only the sentence meant for you is shown.

<!-- release:2026-0903-01 -->
## 2026.0903.01 - 2026-09-03

- The synchronization report now counts documents with no indexable body. A
  page that holds only a Confluence children macro, or no text at all, used to
  be reported as skipped alongside unchanged files and logged nowhere. It now
  has its own counter and its own log line, so you can find it.
- Cortex Companion stops watching a synchronization run when the screen that
  watches it is replaced. The abandoned screen used to keep reading local state
  in the background.
- Cortex Companion renames three theme colors so each one matches the brush
  that reads it. No visible change.

<!-- release:2026-0903-00 -->
## 2026.0903.00 - 2026-09-03

- A command-line usage error, such as a mistyped flag, now exits with the
  invalid-input code (6). It used to exit with 2, which Cortex Companion reads
  as "another operation holds the index".
- `cortex sync --search` no longer stops on a Windows console that cannot
  display a character from your notes, such as an emoji. The character is
  written as an escape sequence and the rest of the listing follows.
- Cortex Companion drops nine interface strings that no screen displayed. No
  visible change.

<!-- release:2026-0902-01 -->
## 2026.0902.01 - 2026-09-02

- Cortex Companion opens normally again. Version `2026.0902.00` could stop
  before displaying its window because of an invalid progress-bar binding.
- If an unexpected startup failure happens, the dialog now includes the
  exception type and message as well as the local log directory.
- The release gate now opens the complete Companion window so this class of WPF
  runtime failure is caught before publication.

<!-- release:2026-0902-00 -->
## 2026.0902.00 - 2026-09-02

- The Confluence token can no longer leave the instance you chose. An HTTP
  redirect to another host is now refused instead of being followed with the
  authentication header attached.
- The Confluence address must now use `https`, except for a local test instance.
  A cleartext address exposed the token on the network. Companion says so as
  soon as you paste the first page URL.
- Companion can finally stop a running collection. The `Stop` button asks for
  confirmation, states what will happen, then stops the operation. The already
  published generation stays intact.
- Closing Companion during a run now asks for confirmation and reminds you that
  the operation keeps running in the background.
- `Collect Confluence` moved up onto the main card of `Local database`, next to
  local synchronization, instead of hiding under the advanced options.
- `F5` reloads the current screen and `Ctrl+S` saves from Settings. The shortcut
  appears in the button tooltip.
- Companion borders are easier to see: their contrast fell below the
  accessibility floor on highlighted rows.
- `cortex --help` now describes every subcommand, and `cortex sync --help` prints
  a usage line you can copy as it stands.
- `cortex setup --kb-path` makes a prompt-free installation possible without
  setting an environment variable first.

<!-- release:2026-0901-05 -->
## 2026.0901.05 - 2026-09-01

- When a page URL is pasted, Companion now counts the page-only, subtree, and
  whole-space scopes before saving the choice. When descendants exist, subtree
  collection is selected and recommended by default.
- Every choice shows its page count, estimated storage, physical location, and
  configured retention. The `target` field is identified as a logical prefix,
  with an action to open the current generation directory.
- A manual collection always starts immediately. Changing the effective scope
  also invalidates cadence for automated invocations.
- During long collections, Companion displays the current phase and numeric
  progress. After collection, an overly narrow scope reports excluded
  descendants and offers a one-click subtree correction.
- A `failure_threshold` rejection now explains the failed count and rate, the
  configured threshold, and recovery choices. Old orphaned Confluence temporary
  directories are swept conservatively at startup.

<!-- release:2026-0901-04 -->
## 2026.0901.04 - 2026-09-01

- This replacement build publishes the Confluence fixes from `2026.0901.03`,
  whose build was blocked before publication.
- The installer supplies the console converter automatically, and Companion
  repairs existing configurations without asking users for a path.
- The release now verifies the converter source, tests, and `--probe`
  capability locally before adding it to the installer.

<!-- release:2026-0901-03 -->
## 2026.0901.03 - 2026-09-01

- The installer now provides the actual windowless Confluence console
  converter. A standard installation no longer asks for a converter path.
- Companion verifies the converter in under five seconds before saving it. The
  windowed `ConfluenceRAGBuilder.exe` is rejected immediately instead of
  opening a window and waiting without a result.
- Existing schema-v2 `confluence.toml` files that omit `console_path` are
  repaired automatically and atomically on first load.
- Failures record the effective converter path in diagnostics, and every
  `cortex-confluence-*` temporary workspace is removed on exit.

<!-- release:2026-0901-02 -->
## 2026.0901.02 - 2026-09-01

- The timeout selected in `Settings` now applies to every short CLI command
  launched by Companion: connection, Cortex configuration reads, and Confluence
  page management.
- On a slow computer, selecting 60 or 120 seconds and then `Save and connect`
  prevents Companion from terminating `cortex.exe` while it is still starting.
- A real timeout now provides a clear explanation and recovery action instead
  of the misleading `CLI refused the read` message.
- Existing settings are reused automatically; the update does not require the
  user to re-enter TOML configuration or the PAT.

<!-- release:2026-0901-01 -->
## 2026.0901.01 - 2026-09-01

- Initial Confluence setup now happens directly in `Confluence pages`. Paste a
  page URL, choose the PAT expiry date and classification, then select
  `Initialize and add the page`.
- Companion detects the instance address and space key from URLs that expose
  them. Legacy `viewpage.action` URLs and short links remain accepted; enter the
  Confluence space key when those links do not contain it.
- `confluence.toml` is created through the locked, validated, atomic writer. The
  PAT remains only in the DPAPI-protected Windows Credential Manager and is
  never written to that file.
- The external converter can be selected on the same screen. It is optional for
  managing pages but still required to collect them.

<!-- release:2026-0901-00 -->
## 2026.0901.00 - 2026-09-01

- The Confluence PAT can now be saved on first use, before `confluence.toml` is
  created. Companion then uses Cortex's matching default Windows target,
  `cortex-spike`.
- Until `confluence.toml` exists, page additions stay disabled and the screen
  explains the prerequisite instead of launching a command that cannot
  resolve a page. Refreshing the screen enables the action once the file is
  created.
- Incomplete configuration is now reported as invalid with useful detail such
  as a missing `base_url` or `auth_expires_at`, instead of the generic "CLI
  refused the read" message.

<!-- release:2026-0831-01 -->
## 2026.0831.01 - 2026-08-31

- `Settings > Confluence authentication` now provides a masked field for the
  Personal Access Token (PAT). Configure Confluence first, then save the PAT
  before the first collection or whenever the token is rotated.
- Companion reads the configured `credential_target` and stores the PAT for
  the current Windows account in Windows Credential Manager, protected by
  DPAPI. The secret is never written to Companion settings, the Confluence
  TOML file, or logs.
- The terminal command `cortex confluence store-credential` remains available
  for command-line administration and uses the same credential entry.

<!-- release:2026-0831-00 -->
## 2026.0831.00 - 2026-08-31

- On a slow computer, `Settings` now lets you choose how long Companion waits
  for Cortex to start: 15, 30, 60, or 120 seconds. The default is 30 seconds.
- Cortex version verification no longer loads the offline models. Initial
  connection is therefore faster, while a longer timeout remains available for
  computers where Cortex needs more time to start.
- If Cortex still does not answer before the selected limit, Companion stays
  read-only and the Pages screen does not launch Cortex a second time.

<!-- release:2026-0827-03 -->
## 2026.0827.03 - 2026-08-27

- Fix: the Pages screen reported an invalid response as soon as a space used
  the subtree mode, because its roots never reached the interface. Update
  before using the subtree mode introduced in 2026.0827.02.

<!-- release:2026-0827-02 -->
## 2026.0827.02 - 2026-08-27

- A third collection mode arrives: the subtree. Each listed page becomes a
  root, and Cortex also collects every page below it. Useful when you want a
  whole branch of a space without taking the complete space.
- The tree is resolved at every collection rather than frozen in the file, so
  pages added later under a root are picked up on their own.
- In Companion, the mode button now cycles through all three modes: whole
  space, then explicit pages, then subtree. Moving from pages to subtree turns
  the pages you already listed into the roots.
- A subtree root is removed the same way any explicit page already was.

<!-- release:2026-0827-01 -->
## 2026.0827.01 - 2026-08-27

- A "Force collection" checkbox now starts a Confluence
  collection without waiting for the schedule Cortex applies. A collection that
  had already succeeded inside the interval used to block the button until the
  schedule elapsed, with no way out from the interface.
- The message shown in that case now explains what is happening and points at
  the checkbox, instead of presenting a bare exit code next to genuine
  failures.

<!-- release:2026-0827-00 -->
## 2026.0827.00 - 2026-08-27

- Adding a Confluence page now accepts the address recent Confluence versions
  show in the browser, of the `/spaces/SPACE/pages/ID/Title` form. Looking up
  the numeric page ID by hand is no longer necessary. Every previously accepted
  form keeps working.
- Pasting the address of a space home, rather than a page, now states what is
  expected instead of reporting a plain refusal.
- When the page belongs to a space missing from the configuration file,
  Companion explains that the space must be declared there first, and that
  Companion does not create it.

<!-- release:2026-0808-00 -->
## 2026.0808.00 - 2026-08-08

- One Windows installer now provides Cortex, the offline models, and Cortex
  Companion. No separate Python or .NET runtime is required.
- Companion becomes the recommended terminal-free path: `Settings` detects
  Cortex and selects the document folder. In `Local database`,
  `Synchronize local documents` starts and follows a synchronization.
- Database export, import, and rollback are deferred from this release. The
  local index is reconstructible from the Vault and configured sources by
  running a synchronization.
- Advanced Python users can install the public `cortex-local-rag` package from
  PyPI. Releases also publish the server declaration to the MCP Registry.
- The release chain builds and smoke-tests the unified installer before
  publishing packages and artifacts.

<!-- release:notice-2026-08-06 -->
## Notice - 2026-08-06 - published history rewritten

The published Cortex history was rewritten on 2026-08-06. Seven April commits
exposed a personal email address in their author and committer fields, and six
trailers exposed a second address. The addresses are intentionally not
reproduced here.

All commit identifiers changed. A clone created before 2026-08-06 now diverges
from `origin/main`. The simplest remedy is a fresh clone. Alternatively, run:

```console
git fetch origin
git reset --hard origin/main
```

Warning: `git reset --hard` destroys local modifications. Save any work that
must be retained before running it.

The rewrite changed no content bytes and introduced no behavioral change. The
121 trees remain byte-identical and in the same order, author and committer
dates are unchanged, and `git fsck` completed with exit code 0. All five tags
were repointed. The five GitHub Releases and their downloadable artifacts remain
available.

<!-- release:2026-0805-00 -->
## 2026.0805.00 - 2026-08-05

- Cortex can now produce atomic document generations, report their freshness,
  and index documents from the current published generation.
- The optional Confluence writer collects only allowlisted spaces or pages,
  preserves source artifacts, and publishes Markdown by generation.
- The writer handles empty pages, sanitizes attachment names, and batches
  conversions.
- Page selection, atomic configuration mutations, and a machine-readable CLI
  surface for external interfaces are available.
- Search metadata v2 adds structured filters and a reversible migration with
  backup and restore support.
- Antigravity and LM Studio join the MCP clients detected by setup.
- The installer closes the application before replacement and refuses to
  continue if compilation fails. Setup prompts explain their effects more
  clearly.
- MCP dependencies address CVE-2026-52869, CVE-2026-52870, and CVE-2026-59950.
  Releases provide checksums and a provenance attestation.
- A FAQ, public specification, and the FR/EN guides cover these new workflows.

<!-- release:2026-0716-01 -->
## 2026.0716.01 - 2026-07-16

- The Windows installer includes a pinned offline model payload.
- The runtime verifies the model manifest before loading it.

<!-- release:2026-0716-00 -->
## 2026.0716.00 - 2026-07-16

- Documentation now leads with the Windows installer and standalone binaries.
- Setup registers MCP clients before initial indexing. An indexing failure no
  longer cancels client registration.
- The packaged runtime uses the operating system certificate store, including
  enterprise certificate authorities.

<!-- release:2026-0715-01 -->
## 2026.0715.01 - 2026-07-15

- A Windows Inno Setup installer is available.
- Whole-folder indexing becomes the default choice.
- Reinstallation can preserve or reset existing Cortex state.
- `cortex unregister` removes Cortex entries from MCP clients.

<!-- release:2026-0715-00 -->
## 2026.0715.00 - 2026-07-15

Initial public release: local multilingual search, hybrid vector and lexical
indexing, incremental synchronization, MCP tools, setup and diagnostics, FR/EN
documentation, and standalone binaries.
