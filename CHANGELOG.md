# Changelog

This file records technical changes to Cortex. User-facing summaries are
available in [French](docs/fr/notes-de-version.md) and
[English](docs/en/release-notes.md). Cortex versions follow CalVer in the
`YYYY.MMDD.PATCH` form.

## [Unreleased]

## [2026.1223.00] - 2026-12-23

**Upgrade notes.**

- Update your documents after the install (`cortex sync`, or "Update my documents" in Companion): the installer indexes nothing.
- Until that first complete update, `cortex status` cannot confirm that the index is up to date.
- Restart your AI tools. They may stay open during the install.
- A script that reads the answers of the MCP tools must be changed: `cortex_search`, `cortex_list_sections` and `cortex_freshness` now answer with text only (`cortex_freshness` puts its JSON in that text and lists only the files that need an action, 50 at most), and `cortex_sync` answers in sentences (files updated, removed, nothing to do; no passage counts), or `Index update still running` after 40 seconds.
- `cortex search --json` and `cortex sync --json` keep their contracts.
- Nothing is rebuilt: the index format does not change, and search keeps working during the update.
- As before, an update reads every document and computes vectors again only for what changed.
- Passages that the current settings would no longer index are not shown any more.
- If your `ingestion.toml` holds `schedule_interval_seconds = 86400`, a daily task downloads every second day: set `72000`.

### Added
- `cortex status`, with `--json` (contract version 1): says whether the index is up to date, what changed, which files could not be read and what to do next. Every update now leaves a record in the lexical index for it.
- `cortex_read`, a fifth MCP tool: an AI tool can read the rest of a document from the index, without opening a file.
- `cortex sections`, `sections add` and `sections remove`, a readable `cortex config`, and `cortex config roots`, `set-root` and `clear-root` without any option.
- `cortex confluence store-credential` asks for the last day the new token is valid and records it (`--expires` without a terminal), so renewing a token no longer needs a file edit.

### Changed
- A first run works on an ordinary folder: `cortex setup` asks for the folder, then the AI tools, then indexes, and a new configuration indexes the whole folder. Before, it created a sections configuration that indexed nothing on such a folder and still reported success. A new configuration also excludes `node_modules`, `venv`, `site-packages`, `__pycache__`, `$RECYCLE.BIN` and `System Volume Information`. Existing configurations are not rewritten.
- `cortex sync` and `cortex search` print a readable result (`--verbose` shows the log lines again). Without `--json`, `cortex search` now exits with 6 for an unknown section, 2 when the index is busy and 1 for another failure. `cortex doctor` shows the problems first, each with its fix (`--all` lists every check). `cortex --help` groups the commands by task.
- Search answers are shorter and plain text: title, path, part, date, heading and a freshness line, without scores or hashes. They say when the index is old, when the documents folder cannot be reached, and why an answer is empty.
- The MCP server answers at once. With one server per AI tool, it loads the model on the first search (in our measurements, about 1.1 GB of memory before, about 100 MB at rest now). The shared service, the default of the Windows installer, still loads the model when it starts, now in the background. Searches answer while an update runs, and `cortex_sync` returns after 40 seconds with "Index update still running" instead of blocking.
- When a document is edited, passages whose text did not change keep their vectors instead of computing them again.
- The daily Confluence download now runs every day: the default interval is 72000 seconds instead of 86400.
- The Windows installer upgrades with AI tools open, restores the previous version when something blocks, keeps your settings and index, and names the reason of a failure. Silent installs report exit codes 3, 7 and 20 (see the installation guide).
- `cortex register` keeps the keys you added to an AI tool entry and no longer waits without limit on a slow client. It reads the comments of the Gemini and VS Code files, as these tools do, and never edits such a file (what to add is printed); a commented file of another tool is reported as invalid JSON. `cortex unregister` asks you to remove the entry by hand from a file with comments.
- A team profile that lists `included_sections` without `index_whole_folder` now selects sections, even on a configuration that indexed the whole folder. The dry run and the apply say so.
- `cortex config set --kb-path` refuses a folder that is not a full path or that contains a double quote (exit code 6).
- `cortex sync --json` has two new error codes, `folder_unreadable` and `vault_empty`, and exits with 1 when the documents folder is empty while the index is not.
- `cortex init`, `register`, `unregister` and `check` refuse options that belong to another command (exit code 6). For example, use `cortex doctor --json` instead of `cortex register --doctor --json`.

### Fixed
- A reset (`cortex setup --reset`, or Reset in the installer) deleted everything in the Cortex data folder except the models, your own files and documents kept there included. It now deletes only what Cortex recognizes as its own, keeps the rest and lists it (a file in `models` is kept without being listed), stops the shared service first, and is refused when a documents folder is inside that folder.
- `cortex purge` deleted whole folders, your own files included: the data folder, the settings folder, a custom index folder and a custom folder of downloaded pages. A second run, or a settings file that could not be read, could delete documents kept inside the data folder. It asked for confirmation without listing anything, and could report as clean a place it could not reach. It now lists what it deletes, keeps and cannot reach, deletes only what Cortex recognizes as its own and then the folders left empty, and stops on an unreadable settings file.
- An update deleted from the index the content of a folder it could not read, and of a documents folder that was empty (for example the empty folder left by a drive that is not mounted). That content is now kept and the update says which folder to check.
- An update started from an AI tool after another program had written to the index could damage the vector index. The index is now reopened before writing.
- Drives that stop answering, refused dates and unreadable settings no longer stop or freeze `cortex doctor`, `cortex sync` or the MCP tools. `config.toml`, `confluence.toml` and `ingestion.toml` may start with a byte order mark.
- The shared service keeps working after two quick configuration changes or a broken settings file, waits longer for a slow start, and a client only attaches to a service that uses the same settings.
- `cortex serve` reports invalid settings in one line instead of a traceback, and `cortex profile apply` names the command that stores the Confluence token (it named one that does not exist).
- `cortex doctor` no longer reports a slow Claude Code as a missing connection, and says what to do when the server answers slowly or the index is locked.
- Removing the last Confluence source ends cleanly, another collection no longer overwrites the health of a source, and a success dated in the future no longer blocks the next download.
- The clean-up that follows each Confluence download deleted any older folder among the downloaded pages, also one that Cortex did not create, and with an old download the files that you had saved in it. It now deletes only the pages it downloaded, then the folders left empty, and keeps the rest.

### Security
- Always open ChromaDB with the embedded implementation and read no `.env` file, so no environment variable or stray file can turn the client into a network client.
- Record the assessment of five more advisories, in `orjson` and `pillow`, none of which this use reaches ([Ignored vulnerabilities](docs/en/security.md#ignored-vulnerabilities)).

### Documentation
- Rewrite the user documentation around the first run, the states of the index, search results, the upgrade, reset and removal, in English and French. The installation guide has an upgrade section: AI tools may stay open.

## [2026.1205.00] - 2026-12-05

### Security
- Make `cortex profile apply` refuse a team profile that changes an existing Confluence `base_url` or `credential_target` unless `--allow-connection-change` is passed, so a shared profile cannot silently redirect a stored token to another server. The same consent is required when a profile sets a first `base_url` while a credential is already stored at the effective credential target, or sets a `credential_target` whose credential exists but was not written by Cortex (a read failure refuses too; a fresh install with no stored credential is unaffected, and non-Windows keeps the overwrite rule only). Add the opt-in `--include-connection-changes` flag to expose a `connection_changes` object in the `--json` report. The Windows installer `/PROFILE=` option passes `--allow-connection-change`, since the administrator supplies the file.
- Make `cortex purge` delete a non-default Confluence credential target only when its stored `UserName` is `Cortex`; other entries are kept and reported as `skipped_foreign_owner` or `skipped_owner_unverified`.

### Fixed
- Harden the shared relay and daemon: a planned drain followed by a successful reconnect no longer counts as a relay failure (a loss with a request in flight still does), the in-process backend unblocks pending sends when its session dies, an oversized daemon response becomes a JSON-RPC error with the same id, and the daemon config monitor survives transient `OSError`s on `config.toml`.
- Check `CORTEX_CONFLUENCE_CREDENTIAL_TARGET` too when `cortex profile apply` decides whether consent is required, since it overrides the stored target at run time.
- Rotate logs through `cortex.log.rotating`, read by `cortex doctor` in order, and stop `doctor` from crashing when a log file vanishes during the scan.
- Stop `cortex purge` from reading `CORTEX_CHROMA_PATH`, and keep full precision for `write_lock_timeout_seconds`.
- Derive index health and the sync recommendation from every error code seen, not the sample capped at 50.
- Normalize lexical queries and text to NFC, run the lexical rebuild in one explicit transaction, and read the freshness generation pointer once.
- Read naive frontmatter timestamps as UTC and stop a UTF-8 BOM from hiding frontmatter (both apply to notes chunked after this change; an edit re-indexes the note), and make a date-only `*_to` filter bound (`occurred_at_to`, `updated_at_to`) include the whole day.
- Accept an attested fastembed migration (stored to runtime only) when reading bundles.
- Make the frozen launcher's single failed relay attempt final, so `cli.main` no longer repeats it.
- Clean the Companion and Converters folders on upgrade so files a newer build no longer ships do not survive.
- Force UTF-8 on stdout and stderr when Cortex output is piped, in both the frozen executable and source installs, so non-ASCII text no longer breaks on legacy Windows code pages.
- Classify vault and ingestion chunks by origin so vault PDFs are reported fresh and can be opened, and notes that declare `source_kind` as `doc` or `message` stay managed by vault sync. No reindex is required.
- Make log rotation safe under concurrent processes on Windows through a `cortex.lock` file next to `cortex.log`.
- Cap each `logs.recent_errors` line in the `cortex doctor --json` report at 500 characters.

### Changed
- Document the `/SERVERMODE=shared|per-client` installer switch (silent default `shared`), correct the "opt-in" wording for shared mode (configuration default `per-client`, installer default `shared`), and align the uninstall and rebuild procedures (stop the shared service first) in the EN/FR documentation.
- Replace the stale per-release README sections with a short pointer to the release notes, make `README.md` links absolute so they resolve on PyPI, and add the missing heading to the English retrieval validation page.
- Regenerate `tests/fixtures/companion_ui_labels.json` (404 labels) from the refreshed Companion UI strings.

### Removed
- Remove `scripts/release.bat`: releases go through a `release/<version>` pull request (version bump with `scripts/bump_version.py`), then a tag after merge.

### CI
- Bound every test subprocess with a timeout, open or update an issue when the scheduled dependency audit fails, and stop `actions/checkout` from persisting credentials.
- Add concurrency and timeouts to the interop and model-manifest workflows.
- Extend the typography guard to scripts, TOML files and `server.json`, and put the full Apache header on the remaining short-header files.

## [2026.1204.00] - 2026-12-04

### Changed
- Switch `DEFAULT_RETRIEVAL_MODE` from `vector` to `hybrid` (bilingual vector + FTS5 RRF fusion) after real-corpus Lot E5 calibration showed +30 points on `Recall@5` (`0.6000` -> `0.9000`, zero recall losses across 30 queries) at `137.81 ms` warm p50 latency, with `vector` and `rerank` kept explicit.

## [2026.1203.00] - 2026-12-03

### Added
- Expose `cortex doctor --json` and `cortex register --clients ... --json` on the machine CLI surface for desktop health diagnostics and one-click MCP client registration.
- Expand Confluence `children` macros into direct links to child pages during Confluence export and conversion.
- Add the read-only real-corpus RAG calibration harness (`eval/calibrate_retrieval.py`) to compare `vector`, `hybrid`, and `rerank` retrieval without mutating a live index.
- Add a GUI team profile page and shared server mode recommendation in the Windows Inno Setup installer, plus an `AdvancedOptionsCheckBox` that skips advanced section and startup screens by default for a streamlined 3-click setup.

### Changed
- Retire legacy `install.bat` and point setup documentation to the Windows installer and editable `pip` developer installation.
- Fast-path `cortex config` and `cortex daemon` control subcommands in the launcher, add `cortex daemon stop --json`, and return accurate exit codes from `cortex purge`.
- Synchronize `tests/fixtures/companion_ui_labels.json` (396 labels) and EN/FR documentation with the refreshed Companion UX, and expand `release-pair` with daemon, stats/profile, doctor/clients, and shared daemon pipe interoperability proofs.

### Fixed
- Preserve shared daemon sessions and relay resilience across host sleep/wake cycles, guard the startup drain race, and handle Windows named pipe errors cleanly.
- Harden `cortex purge` daemon-active checks and untrusted search-excerpt framing.

## [2026.1202.01] - 2026-12-02

The 2026.1202.00 build stopped in the release workflow before publication when .NET SDK 10.0.404 rejected `dotnet sln add` on `ConsoleRelease.slnx`. Published artifacts use 2026.1202.01.

### Added
- Frame untrusted knowledge-base excerpts returned by `cortex_search` with explicit prompt-injection boundary delimiters, and add `docs/en/enterprise-security-brief.md` and `docs/fr/dossier-securite-entreprise.md`.
- Add `cortex purge` to remove local index data, configuration, runtime state, and stored Windows Credential Manager entries (`CredDeleteW`) with verifiable reporting.
- Add shareable non-secret team profiles (`cortex profile` CLI), Windows installer `/PROFILE=` onboarding support, and the `network.tls_proxy` diagnostic check in `cortex doctor`.
- Add local anonymized usage metrics and `cortex stats --json`.
- Add the `desktop` JSON-RPC search channel to the shared Cortex daemon, plus the cross-process `daemon_pipe_proof.py` interoperability gate.
- Add `cortex doctor` diagnostics for shared daemon status and attested embedding-fingerprint migrations.

### Changed
- Upgrade `fastembed` from `0.8.0` to `0.9.1` with attested bit-for-bit embedding-fingerprint migration so existing indexes do not rebuild unnecessarily; upgrade Pillow to `13.0.0` (removing all eight Pillow CVE ignores), upgrade `filelock` to `4.3.2`, and declare `pywin32`.
- Speed up incremental and full synchronization: hash-first skip before Markdown/PDF chunking, single-pass Chroma collection snapshot, strict vault-PDF vs ingested-document domain isolation, re-entrant batched SQLite writes in `LexicalIndex`, and vector-first hit hydration.
- Upgrade the lexical index contract to `v3` (`LEXICAL_INDEX_CONTRACT_VERSION = "v3"`): weighted FTS5 `title` and `header` BM25 scoring, `chunk_paths` B-tree lookup table, bilingual FR/EN stopwords with NFD accent folding, two-phase `AND` / `min_match=2 OR` retrieval, and heading deduplication in reranker input.
- Upgrade the Markdown chunking contract to `v4` (`CHUNKING_CONTRACT_VERSION = "v4"`): lossless CommonMark code-fence-aware header splitting, plus PDF ligature expansion, soft-hyphen/NUL removal, and per-page `flush_cache()`.
- Synchronize `tests/fixtures/companion_ui_labels.json` (333 labels) with Companion retrieval mode controls.

### Fixed
- Write `converter-source\ConsoleRelease.slnx` directly in the Windows release workflow instead of calling `dotnet sln add` so the pinned Confluence console converter builds cleanly on .NET SDK 10.0.404.
- Harden the shared daemon relay fallback, 300-second drain timeout, launcher fast path, and Windows installer shutdown of an active shared daemon.
- Fix empty-collection lexical rebuild handling in `prepare_lexical_index`, guard non-finite reranker scores, and reset `_load_attempt_failed` in reranker test hooks.

## [2026.1021.03] - 2026-10-21

### Added
- Mount a section outside `kb_path` with the optional `[section_roots]` table in `config.toml` (sections mode only, keys from `included_sections`, absolute normalized folders). Sync, freshness, search freshness verdicts and search open targets resolve through the mount, while the logical path stored in the index stays `<section>/<path>`, so a section moved and then mounted keeps every chunk id and republishes nothing.
- Add `cortex config roots --json`, `cortex config set-root <section> <path> --json` and `cortex config clear-root <section> --json`, a new `contract_version: 1` surface that lists each section's resolved root and changes mounts through the same compare-and-swap path, error codes and exit codes as `cortex config set`. The `config get` and `config set` documents are unchanged.
- Report one `config.section_roots.<section>` doctor check per mounted section, FAIL with the path when its folder is missing; a sync reports `section_unavailable` with the resolved mount path.
- Add the optional `[server]` table to `config.toml`: `mode` (`per-client`, the default, or `shared`) and `idle_timeout_seconds` (900 by default, 0 disables the idle stop). The table is written only when it departs from the defaults, so a file that never opted in stays readable by older versions. `cortex config server --json` reports it in a new contract (`contract_version` 1) and `cortex config set-server-mode <mode> --json --expected-hash <hash>` changes the mode through the same compare-and-swap path, error codes and exit codes as `cortex config set-root`; the `cortex config get` document is unchanged.
- Add `cortex daemon run|status|stop`: one shared MCP server per user behind a local endpoint, never a TCP port. On Windows a named pipe `\\.\pipe\cortex-<SID>-v1` created with a DACL granting the current user only, `FILE_FLAG_FIRST_PIPE_INSTANCE` and `PIPE_REJECT_REMOTE_CLIENTS`, and a same-user check of the peer process on both sides; elsewhere a Unix socket in a 0700 directory with a peer uid check. A single instance is held by `<data home>/daemon/daemon.lock`, a fresh 32-byte token in `<data home>/daemon/token` must open every connection, the opening frame is versioned and bounded to 4 KiB and each JSON-RPC line to 8 MiB. Each connection is one MCP session on the shared FastMCP instance; synchronous tools run in worker threads (reads one at a time, `cortex_sync` beside them under a process-level lock that answers "locked" immediately), with one Chroma client and one read-only lexical connection for the process. The daemon reopens its Chroma client after an external write once the write lock is free again, because a long-lived client does not see vectors written by another process. It drains and exits after `idle_timeout_seconds` without a session, when `config.toml` changes, on `cortex daemon stop`, or when a newer relay asks. `cortex daemon status --json` is a new contract (`contract_version` 1).
- Relay `cortex serve` to the shared daemon when `[server] mode = "shared"`, with the command line written into MCP clients unchanged. The relay loads neither the server nor the model: it reaches the daemon (starting it detached, outside the client's job, within 10 s), copies JSON-RPC lines both ways, answers a JSON-RPC error for a request in flight when the connection closes, and otherwise reconnects and replays the remembered `initialize` exchange. It serves the session in its own process after three losses within five minutes, and hands over to the unchanged per-client server when the daemon cannot be reached, the endpoint belongs to another process, the `CORTEX_*` environment differs from the daemon's, or the daemon is newer; an older daemon is asked to drain and replaced. `per-client` mode, the default, runs exactly as before.
- Add `scripts/measure_sessions.py`: starts N concurrent `cortex serve` sessions in a throwaway data home, in either mode, and records the time from launch to the first `cortex_search` result of each session and the total private memory and working set of every Cortex process involved, as JSON.
- Report the configured server mode as a `server.mode` INFO check in `cortex doctor`, and document the shared mode in the configuration, architecture, specification and user guide pages.

### Changed
- Rehearse the release build chain on every push: a new Windows `build-chain` CI job freezes the executable, generates the license bundle, stages the portable archive, builds the wheel and smoke-tests it, with the commands of `release.yml`, without compiling the installer, signing or publishing. The two failed tags of 2026-10-21 broke in exactly those steps. `tests/test_ci_build_chain.py` holds the two workflows to the same command lines.
- Run `cortex doctor` in about 12 seconds instead of two to six minutes on a 165,000-chunk index. Freshness now tells `unindexed` from `no_chunks` without chunking: a source is `no_chunks` when it is empty, above its size limit, or a note whose body after front matter is too short to chunk, and a PDF is never extracted in a diagnostic (three cached PDFs alone took 169 seconds of pdfplumber extraction). The freshness scan walks each folder once with `os.scandir` and resolves each root once, the doctor pivots chunk metadata in SQLite instead of in Python, and the client and MCP handshake probes run beside the index inspection. The freshness categories and the `cortex_freshness` summary keys are unchanged.
- Read only chunk ids, not metadata, when the lexical index compares itself with Chroma before a sync.

### Fixed
- A long-running MCP session now sees documents indexed after it started. A `cortex serve` kept open for days used to miss every chunk that a later `cortex sync` (from Companion, the scheduled task or the console) wrote, until its client restarted: the server now reopens its index before a search or a freshness report once the index files changed and the write lock is free, at the cost of two file status checks per request.
- Report a sync whose only errors are configuration errors (`section_unavailable`, `vault_unavailable`, `invalid_section`, `invalid_configuration`) as `partial` with both indexes `ok` and the new `fix_configuration` recommendation, instead of a degraded or failed Chroma index with `retry_sync`, which no retry could satisfy. Error codes now fall into three internal kinds (index, configuration, source) and the most serious kind present decides; exit codes are unchanged.
- Print one `Cortex sync recommendation:` line on stderr after a human-mode `cortex sync` whose recommendation is not `none`, saying what to do.

## [2026.1021.02] - 2026-10-21

### Fixed
- Pin the build backend to the setuptools version the locked toolchain installs (84.2.1): the wheel is built without isolation from requirements-dev.lock, and the refreshed lock had moved setuptools while `[build-system]` still required 83.0.0. A test now holds the two pins together.
- Cover tokenizers 0.23.3 in the vendored redistribution licenses: the refreshed lock moved the embedded version while the reviewed manifest still named 0.23.1, and the license bundle refused the release build on every platform. A test now holds every vendored license to the version requirements.lock pins.
- Stop the Codex client registration at the next `[[array.of.tables]]` header: `cortex setup` no longer rewrites the command of a following table and `--unregister` no longer deletes everything after the Cortex entry. A rewrite that would change any other table is refused.
- Keep the installer-owned model payload in `%LOCALAPPDATA%\Cortex\models` during `cortex setup --reset`, and say so in the reset explanation.
- Run `cortex doctor` to completion on a malformed `config.toml`: it now reports `config.valid` as failed (valid JSON with `--json`) instead of crashing with a traceback, and skips the MCP handshake that cannot succeed with that configuration.
- Report a sync whose only errors are unreadable source files as `partial` with a healthy Chroma index and the new `check_sources` recommendation, instead of `failed` with `retry_sync` on every run.
- Give the human-mode `cortex sync` the same exception handling and exit codes as `--json` (2 when locked, 6 for invalid input, 1 otherwise), with a one-line `Cortex sync error:` message instead of a traceback.
- Treat a rejected certificate, an unresolvable Confluence host and a refused connection as permanent failures instead of retrying them as transient, and log the underlying cause type and message at every retry and exhaustion point.
- Write a knowledge-base path containing an emoji or another character outside the Basic Multilingual Plane as valid TOML; `cortex setup` and `cortex init` now read the new configuration back and refuse to commit one that Cortex could not load.
- Reject `inf` and `nan` for `write_lock_timeout_seconds`, in the file and in `CORTEX_WRITE_LOCK_TIMEOUT_SECONDS`, instead of waiting for the write lock forever.
- Report a rejected embedded model payload in the standalone `cortex.exe` as one `[cortex] embedded model payload rejected:` line with the invalid-input exit code, instead of a traceback on every command.
- Close Markdown front matter only at a `---` line that stands alone; a `----` or `---text` line no longer ends the metadata block early.
- Stop leaving orphaned `_MEI*` extraction directories in `%TEMP%`: the standalone executable no longer unpacks itself at each start, so a `cortex.exe` killed by its MCP client or by a Companion timeout leaves nothing behind.

The 2026.1021.00 and 2026.1021.01 builds failed in the release workflow before publication, on the vendored license check and then on the wheel build described above. Published artifacts use 2026.1021.02.

### Changed
- Move to MCP Python SDK 1.30.0 (CVE-2026-59951) and regenerate the three hash-locked dependency trees, which clears the advisories reported against the previous locks; no runtime behaviour change.
- Require Python 3.11 or newer: Python 3.10 reached end of life in October 2026. CI now tests 3.11 to 3.13, and the standalone executables embed CPython 3.13 instead of 3.12.
- Build the standalone executable as a directory (`cortex.exe` beside `_internal\`) instead of a single self-extracting file, which removes the per-invocation extraction to `%TEMP%` from every start. The installer copies the whole directory into the installation folder and clears a previous `_internal\` first; the portable archives now unpack to a `cortex/` folder with the executable, its runtime and its licenses.
- Remember a failed reranker load for the life of the process, so `rerank` queries degrade immediately with the recorded reason instead of reloading the model on every request.
- Describe the items excluded from a portable bundle in English.
- Scan the three locked dependency trees every Monday in CI, in addition to every push, so an advisory published between two releases is seen before the next tag. Accept the eight Pillow 12.3.0 image-decoder advisories with a written justification until fastembed accepts Pillow 13: Cortex never decodes images and only extracts PDF text.
- Guard the documentation, workflows and sources against typographic substitutes (dashes, curly quotes, ellipsis and no-break characters) with a recursive test, and present `install.bat` and `sync.bat` as the source-checkout development path rather than a supported installation.

## [2026.0909.04] - 2026-09-09

### Fixed
- Finish Windows installation without starting document indexing, including upgrades and resets. The completion page directs users to synchronize in Companion.

The 2026.0909.03 build was cancelled before publication to correct the offline smoke recipe. Published artifacts use 2026.0909.04.

### Changed
- Run an explicit synchronization after installer exit in the offline release smoke test.
- Reject the legacy installer `/INDEX` switch before installation. Automated deployments must run `cortex sync` separately after a successful installer exit.

## [2026.0909.02] - 2026-09-09

### Fixed
- Select only executable and Python artifacts for GitHub publication. Evaluation reports remain CI evidence and cannot enter the downloadable release assets.

This release includes the ingestion and search fixes from 2026.0909.01. That version reached PyPI and the MCP Registry, but the exact asset-set guard stopped its GitHub binary publication when the retrieval report was included.

## [2026.0909.01] - 2026-09-09

### Fixed
- Reconcile generated documents independently of their configured target prefix, including stale versions left by earlier syncs and complete source removal in both indexes.
- Refuse publication when a selected Confluence subtree cannot be enumerated, preserving its previously published descendants.
- Regenerate pages, artifacts and zone metadata when publication settings change; keep the previous configuration receipt on partial carry-forward so unapplied changes are retried.

### Changed
- Default to multilingual vector search. Select hybrid fusion or reranking explicitly with `cortex search --retrieval-mode hybrid|rerank` or the MCP `retrieval_mode` argument. Reranker loading is deferred until requested.
- Gate actual default retrieval separately for French and English in CI and release using the corpus-bound acceptance policy. The synthetic corpus remains a regression fixture, not a production relevance estimate.

## [2026.0909.00] - 2026-09-09

### Changed
- Ship Companion's unified source inventory, guided document update, readiness-based home screen, resizable search preview and progressive settings.
- Align English and French setup guides with the current interface and synchronize the Companion label fixture.

### Fixed
- Read large source catalogues without silent truncation in Companion; reject output exceeding the bounded transport budget explicitly.
- Confirm successful local-only indexing without Confluence and invalidate readiness when the saved folder or configuration changes, including after restart.
- Virtualize the source tree and keep review preparation cancellable with draft recovery and no write on cancellation.

Existing indexing history without configuration identity requires a new successful update before Companion confirms readiness. Upgrade both components with the combined installer.

## [2026.0908.01] - 2026-09-08

### Fixed
- Remove the generation a change of index mode left behind. A chunk is labelled with the
  section that published it, the folder name in sections mode or the root in whole-folder
  mode, and its id ignores that label. The sync read the existing chunks of a path through
  the current label alone, so after a change of mode a file changed in between kept its
  previous generation under the other label, invisible to every later sync: on the
  developer's machine, 1888 stale chunks of eleven `_memory` notes sat next to their live
  version, the doctor blamed the lexical index for the difference, and the next sync would
  have copied them into it. The sync now reads both labels for the paths a section owns,
  removes the superseded generation, and republishes an unchanged file whose label is wrong
  instead of skipping it, so the label follows the mode.
- Stop the doctor's freshness summary from counting ingestion documents as missing vault
  files. The read-only inspector loaded the index metadata without `source_kind`, so every
  Confluence document chunk, whose path names a document in Cortex's own store and never a
  file of the vault, was judged against the vault on disk and reported `missing`: 2381 of
  them on the developer's machine, one WARN with nothing wrong. The key is loaded and the
  documents leave the vault comparison, as they already did for the freshness tool.
- Write the rotating log during the index build that `cortex setup` runs, so the sync the
  installer starts after an update leaves the same trace as `cortex sync`.
- Keep the semantic search integration tests off the developer's real index unless
  `CORTEX_TEST_REAL_INDEX=1` asks for them: opening the vector store writes to its SQLite
  file, and the full suite was touching the production index on every run.
- Bound the doctor's "recent" sync errors by age. `logs.recent_errors` read the last ten
  ERROR lines of the rotated logs whatever their date, so a WARN raised by old noise, here
  two test runs from before the log isolation, survived until rotation. The check now keeps
  the lines of the last seven days, says the window and how many older lines it left out,
  and still keeps a line it cannot date.

## [2026.0908.00] - 2026-09-08

### Changed
- Say in the preview document whether the configured space already collects the page.
  `preview` moves to contract version 2 and gains `coverage` (`none`, `page`, `subtree` or
  `whole_space`) and `covering_root`, the listed page that covers it. The desktop client
  refused a page it already tracked only after the user had chosen a scope, and could not
  see a page that a configured subtree already covered; with the answer in the document it
  can offer to widen or replace the selection instead. A whole-space or listed-page answer
  costs no request and a subtree answer costs one, for the ancestors of the page. `resolve`
  keeps its contract and derives `configured` from the same answer.
- Keep the test suite off the developer's real write lock. Its path resolves like the
  knowledge base path, and a `cortex sync` running on the machine, here the one the
  installer starts after an update, held it for minutes: six sync tests failed on the lock
  timeout with nothing wrong in the code. The bootstrap now gives the suite a throwaway
  lock, as it already gave it a knowledge base and a log directory.

## [2026.0907.03] - 2026-09-07

### Added
- Expose the command lines a desktop client builds to the parsers that run them, without
  running anything. `cli_surface.parse_invocation` parses a complete `cortex` line with the
  root parser and then the real parser of the selected command, and reports a command that
  has no machine contract as unsupported rather than as a usage error. The Companion
  interoperability proof captures the sixteen lines the desktop builds and parses each one
  here; until now the JSON answers were proved against their consumer while the questions
  were proved against nothing, so a renamed subcommand or a parent option moved after its
  subcommand stayed green on both sides and broke the desktop at run time.

### Changed
- Build each machine command line in a function of its own. The `sync` and `search` parsers
  lived inside the indexer, which loads the user configuration when it is imported, so
  neither parser could be reached on a machine without one; they now live in
  `sync_command` and `search_command`, and the Confluence, ingestion, configuration and root
  parsers are exposed as `build_parser` next to the `main` that uses them. `SOURCE_KINDS`
  moves to the index contract for the same reason, and stays importable from the chunker.
  Tests hold every `main` to its exposed builder, so the seam cannot drift back.

## [2026.0907.02] - 2026-09-07

### Added
- Prove the resolve, preview, pages and catalog documents against the desktop consumer
  that actually parses them. Each is produced here and piped through the shipped C#
  records, which refuse an unmapped member and pin the contract version; the proof was
  verified to reject an added field, a renamed field and a bumped version. Both
  interoperability workflows and the paired release gate run it.


- Synchronize the documented Companion labels from the Companion resources themselves.
  The documentation guard reads an extract of those resources that lives here, so a label
  renamed next door left the guard checking a name nobody ships and the pages quoting it.
  `scripts/sync_companion_labels.py` regenerates the extract, and answers non-zero with the
  exact keys that moved when it no longer matches. Both interoperability workflows and the
  paired release gate run it in check mode, so drift fails in whichever repository caused
  it rather than waiting for someone to notice. It fails closed on unreadable or empty
  resources, since an empty extract would silently disarm the guard it feeds.

### Fixed
- Quote the Windows SmartScreen button with its accents, and spell the link to the French
  documentation the way the French pages spell their own name.

### Changed
- Read the catalogue without the space expansion and report its progress. The query
  already filters on the space, so the expansion only fed an assertion that could never
  fire, while the server clamps a page of results from 250 to 200 as soon as any
  expansion is present. Measured on a 5918 page space, a full read drops from 123 to 112
  seconds over the same thirty requests. That is a real saving and it is not a fix: the
  read still passes the desktop client's default timeout and leaves eight seconds under its
  highest one, which is why it now emits
  CORTEX_PROGRESS records for the enumeration phase, counted against an indexed estimate
  obtained in one extra request. A deployment that cannot answer that estimate still gets
  its catalogue, without progress.

## [2026.0907.01] - 2026-09-07

### Changed

- Quote Companion controls in the language of the page. Companion shipped only in French,
  so the English pages named its controls in French with an English gloss in parentheses;
  paired with a bilingual Companion, an English reader was sent after a control that does
  not exist under that name in their interface. The French pages keep the French labels,
  now spelled with their accents so they match the interface exactly.
- Guard the labels against the resource files themselves rather than a hand-picked pair.
  The previous guard covered two labels in six documents and required the French spelling
  everywhere, which is what made the English pages wrong; a label quoted in the other
  language now fails the suite in any document, accents stripped or not.

## [2026.0907.00] - 2026-09-07

### Fixed

- Measure the `preview` subtree and whole-space scopes with one indexed count each
  instead of enumerating the space. On a 5916-page space the command took 3 min 19 s
  and every graphical caller killed it first, showing the user nothing. The emitted
  document keeps contract version 1 and its field shape, so no paired release is
  needed, but two whole-space values change: the resolved root is no longer folded in,
  and an empty space now measures zero rather than one.
- Report a deployment that cannot answer the indexed count as a permanent failure
  (exit `1`) rather than as a retryable remote fault (exit `5`), with a message naming
  the query that failed.

### Added

- Log a completion record for `catalog` enumeration, matching the space and subtree
  records, so a run that finishes leaves the same evidence as its two siblings.
- Pin the whole `preview --json` document and its request cost with a CLI-level test,
  and name its contract version instead of writing the literal at the construction site.

## [2026.0906.02] - 2026-09-06

- Add bounded allowlisted `catalog --json` page ancestry for Companion tree editing
  and effective impact review, plus local-only `source-status --json` evidence.

- Support Companion's confirmed removal of the last Confluence source: explicit
  `spaces = []` in schema v2/v3 can publish an empty generation with tombstones.
  A missing allowlist remains invalid, and rendering preserves that distinction.
- Document the paired My sources editor, removal and collection/indexing flow.

## [2026.0906.01] - 2026-09-06

- Resolve Confluence space links through their verified homepage for Companion's
  measured scope preview. Validate the origin and allowlisted space before network
  access, and reject malformed or mismatched homepage responses.

## [2026.0906.00] - 2026-09-06

### Added

- Desktop JSON search contract with bounded excerpts and constrained source targets.
- Isolated bilingual relevance and performance benchmarks with optional regression gates.
- Exact paired-commit interoperability workflow and desktop search contract proof.
- Recovery tests for disk-full, killed-worker restart and failed enumeration retry.

### Fixed

- Reject lexical candidates no longer present in Chroma and fall back explicitly
  to vector search when their authoritative metadata cannot be read.
- Scope lexical replacement and deletion to the source kind so local notes and
  ingested documents with the same relative path can coexist.
- Preserve a committed generation when retention cleanup fails, reporting degraded
  maintenance health instead of an uncommitted run failure.
- Exclude nested checkouts from the source-size gate.

### Changed

- Run cross-repository byte-lock and canonical TOML interoperability checks in CI.
  The peer defaults to `main`; manual runs can select its revision with `peer_ref`.

## [2026.0904.03] - 2026-09-04

### Fixed

- Kept the test suite out of the real Cortex data home. Entry points run
  in-process or as a child of a test used to open the rotating log under
  `%LOCALAPPDATA%\Cortex\logs`, so fixture errors showed up in `cortex doctor`
  on a developer machine. `configure_logging` now resolves its directory at call
  time and the suite redirects it; the child-process test also redirects
  `LOCALAPPDATA`. An in-process entry point no longer leaves its handlers on
  the `cortex` logger for the tests that follow.

### Changed

- Replaced the `assert` statements that narrowed optional fields in production
  code with explicit errors, so they hold under `python -O` as well.

## [2026.0904.02] - 2026-09-04

### Added

- Added `cortex search QUERY [--section] [--top-k]`, the console twin of the
  MCP tool. Search used to hide under `cortex sync --search`, a sync command
  that did not sync, and the guide showed `python indexer.py --search`, which
  the installed executable cannot run. The old flag stays as an alias.
- Exited `130` with a one-line message on Ctrl+C instead of a Python
  traceback. The write lock is a context manager and was already released.
- Emitted `CORTEX_PROGRESS` records with the new `indexation` phase during
  `cortex sync --json`, one per file within a section or generation, so
  Companion can show a counter instead of an indeterminate bar. The human
  run logs `indexing_progress` about ten times per domain instead.

### Changed

- Made the human-facing `cortex sync` return the same exit codes as `--json`:
  a partial or failed sync exits `1` and an unknown section `6`. It used to
  exit `0` after logging the error, so `sync.bat` and the Start menu
  shortcut never reported a failure.
- Named the installed command in the missing `kb_path` error and in the
  doctor check: `cortex setup` replaces `python setup_config.py --init`,
  which users of the installer cannot run.
- Described every option of `sync`, `config`, `bundle`, `confluence` and
  `ingestion` in `--help`; the mandatory `--json` flags now say that the
  command is a machine contract with no human output.
- Restored the French accents on the installer wizard pages; the script is
  UTF-8 with a byte-order mark, which Inno Setup 6 requires to read it as
  Unicode.

## [2026.0904.01] - 2026-09-04

### Changed

- Documented that page identifiers have one shape, `[[spaces.pages]]` tables.
  An explicit selection with no page omits the key, which both readers already
  treat as empty; `pages = []` survives only for `selection = "subtree"`, where
  the key is mandatory and TOML cannot spell an empty list of tables.

## [2026.0904.00] - 2026-09-04

### Changed

- Reported every configured Confluence space at collection time instead of only
  the aggregate. A space whose selection resolves to zero pages now logs
  `space_selection_empty` and degrades the published source health with a
  dedicated code; the collection line separates `spaces_configured` from
  `spaces_with_pages`. A space that collects nothing used to leave no log line
  at all, count as a success, and keep the health at `ok`.

## [2026.0903.02] - 2026-09-03

### Changed

- Documented that a Confluence space is allowlisted from Cortex Companion
  rather than by editing the TOML by hand, and what the interface refuses.

## [2026.0903.01] - 2026-09-03

### Added

- Counted documents with no indexable body in the synchronization report. The
  new `empty_files` counter is exposed by the sync CLI contract, the MCP sync
  summary, and the completion log line; each such document is now logged as
  `file_not_indexable` instead of disappearing silently into `skipped_files`.
  Existing counters keep their exact values and the contract version stays 1.

## [2026.0903.00] - 2026-09-03

### Fixed

- Translated the argparse usage-error exit status of every subcommand to the
  Cortex invalid-input code. The raw status collided with the lock-contention
  code that machine clients such as Cortex Companion act on.
- Made `cortex sync --search` render vault text on a console whose encoding
  lacks a character, such as cp1252 on Windows, by escaping it instead of
  aborting the whole listing.

### Changed

- Ran the `ci` workflow on every pushed branch instead of a fixed prefix list.
- Added the Apache 2.0 header to the Windows batch entry points and completed
  two truncated test headers.
- Silenced the fastembed pooling migration notice under pytest, matching the
  runtime filter.

## [2026.0902.01] - 2026-09-02

### Fixed

- Fixed Cortex Companion failing before its window appeared because WPF treated
  the read-only synchronization progress property as a two-way binding target.
  The progress value is now explicitly one-way.
- Made the application icon URI name the Companion assembly explicitly, so the
  complete shell can also be loaded reliably by the release smoke test.
- Added the exception type and message to the fatal startup dialog while keeping
  the exact local log directory and the honest warning that the log may be
  unavailable.

### Tests

- Added an STA smoke test that composes and shows the real `MainWindow`; this
  reproduces invalid runtime WPF bindings that XAML compilation alone does not
  detect.

## [2026.0902.00] - 2026-09-02

### Security

- Stopped the Confluence bearer credential from ever reaching an origin the
  operator did not choose. The default urllib opener follows a redirect to any
  host and replays every request header, `Authorization` included, so the
  transport now resolves redirects itself, compares each hop against the origin
  of the initial request, refuses a hop that changes origin, and bounds the hop
  count.
- Required `https` for `base_url` outside loopback, in the Cortex configuration
  model, in the Companion TOML parser, and at the moment a page URL is pasted
  into Companion. The PAT rides every request as a bearer header, so a cleartext
  remote origin published it on the network.
- Declared a read-only default `GITHUB_TOKEN` scope on the Cortex `ci` and
  `release` workflows, so a job that omits its own block cannot write.
- Added a `dotnet list package --vulnerable --include-transitive` gate to the
  Cortex Companion workflow, matching the pip-audit gate on the Cortex side.

### Added

- Added a Companion action that stops a running collection. It confirms first,
  states the exact consequence, then terminates the detached worker and the
  Cortex process it owns. Termination reaches only the worker whose recorded
  process identity still matches, so a reused process identifier is never
  killed, and the run is recorded as stopped rather than failed.
- Added a confirmation before the Companion window closes during a run, because
  the detached worker outlives the window and only the progress display is lost.
- Added `F5` on every Companion screen and `Ctrl+S` on Settings, with the
  shortcut shown in the button tooltip.
- Added a per-subcommand description to `cortex --help` and made every
  subcommand parser carry its own program name, so `cortex sync --help` prints
  `usage: cortex sync` instead of a usage line the user cannot type.
- Added `cortex setup --kb-path`, so a prompt-free installation no longer
  requires setting `CORTEX_KB_PATH` in the environment first.
- Added `README.fr.md` to Cortex Companion, mirroring the English README.
- Added guards for the invariants this release established: a dependency policy
  test binding the suppressed advisories to the audited chromadb pin, a function
  length ratchet, a design-token test refusing raw layout values in views, a
  localization test refusing a string that silently renders its own key, and a
  non-text contrast test for borders and focus rings.

### Changed

- Moved the Companion Confluence collection action onto the main card of the
  local knowledge base screen, next to local synchronization. It previously sat
  inside a collapsed advanced drawer while the documentation presented it as a
  main step.
- Rendered every Companion label and value as a single formatted string instead
  of separate text blocks glued with punctuation, so a narrow window can no
  longer separate a value from its label and screen readers stop announcing the
  separators.
- Moved the last raw layout values in the Companion views into named theme
  tokens, and made the card style use the border token rather than a spacing
  token, which had been giving every card a four-pixel frame.
- Moved the Confluence transport timeout and response size bound into
  `confluence_writer/constants.py`.
- Extracted the search hit renderer out of the `cortex_search` MCP tool.

### Fixed

- Fixed a Companion border that sat at 2.51:1 against highlighted rows, below
  the WCAG 1.4.11 non-text floor of 3:1. The border color now clears 3:1 against
  every surface a bordered container uses.
- Stated in the Companion diagnostics panel that the raw stream is the Cortex
  command line output and is in English, inside an otherwise French interface.
- Configured Cortex logging only once `cortex sync` arguments have parsed, so
  rendering help or reporting a usage error no longer installs a process-wide
  log handler on the way out.

## [2026.0901.05] - 2026-09-01

### Added

- Added `cortex confluence preview <reference> --json`, which resolves the root,
  counts the page-only, subtree, and whole-space choices, estimates their local
  storage, and reports the physical ingestion root and generation retention.
- Added versioned stderr progress records for enumeration, staging, conversion,
  and publication. Companion displays the phase and `current/total`, and shows a
  separate indeterminate indexing phase for local document synchronization.
- Added per-space scope summaries to `confluence pages --json` contract v2 so
  Companion can expose excluded descendants and offer a one-click subtree fix.
- Added a validated Companion action that opens the current immutable generation
  documents directory and explains that `target` is a logical index prefix.

### Changed

- Made subtree the default measured choice when a pasted root has descendants;
  page-only and whole-space collection remain explicit choices with page and
  storage estimates before the configuration write.
- Made every manual Companion collection force an immediate run. Scheduled runs
  still honor cadence, while a changed canonical selection fingerprint also
  makes Cortex due without waiting for the previous interval.
- Exposed the configured generation retention and physical storage root in
  Companion. The existing atomic publisher continues to prune older generations
  to the configured bound.
- Constrained ingestion source kinds to the `doc` enum and made unknown on-disk
  source directories produce an invalid freshness entry instead of a false empty
  report.

### Fixed

- Made a successful narrow `pages` collection report how many descendants were
  excluded instead of presenting the page count without its measured scope.
- Made failure-threshold rejection state the failed and requested counts, actual
  rate, configured threshold, preserved previous generation, and recovery choices.
- Added a conservative startup sweep for direct, non-link
  `%TEMP%\cortex-confluence-*` workspaces left orphaned for at least 24 hours.

## [2026.0901.04] - 2026-09-01

### Changed

- Made the Windows release independent of private cross-repository checkout
  permissions by pinning the minimal Confluence console 1.2.0 source archive
  in-tree with its SHA-256 and Apache-2.0 license.
- The release workflow now verifies that archive, rebuilds and tests its Core
  and Console projects, and probes the published executable before embedding
  it. This is the publishable replacement for the failed `2026.0901.03`
  pipeline and contains all of that version's user-facing fixes.

## [2026.0901.03] - 2026-09-01

### Added

- Embedded the self-contained `ConfluenceRAGBuilder.Console.exe` 1.2.0 payload
  and its license under the stable Windows installation path
  `Converters\ConfluenceRAGBuilder.Console.exe`.
- Added a five-second JSON capability probe used by Companion and Cortex before
  any converter path is accepted or any conversion job is launched.

### Changed

- Made `console_path` optional for installed Windows builds. Cortex resolves the
  embedded converter by default; the TOML and environment values remain
  developer overrides.
- Made Companion populate new configurations with the embedded path and
  atomically repair existing schema-v2 configurations that omitted it.
- Accepted `confluence` as a user-facing alias for the canonical `doc`
  ingestion health source while rejecting unknown source names.

### Fixed

- Rejected the windowed `ConfluenceRAGBuilder.exe` before it can open and block
  a collection without producing `result.json`.
- Added the effective converter path and stable refusal reason to diagnostics,
  and deterministically removes `cortex-confluence-*` workspaces on success or
  failure.

## [2026.0901.02] - 2026-09-01

### Changed

- Applied Companion's selected 15, 30, 60, or 120 second CLI timeout to the
  compatibility handshake, Cortex configuration operations, and Confluence
  page reads and resolutions. Existing settings remain compatible with the
  persisted property used by previous releases.
- Added configured and elapsed durations to timeout logs without recording CLI
  arguments, paths, or secrets.

### Fixed

- Removed the hidden five-second Confluence read limit and fifteen-second
  Cortex configuration limit that could terminate the bundled CLI on slower
  Windows computers even when the user had selected 120 seconds.
- Replaced the misleading "The CLI refused the read" timeout path with an
  explicit message that directs the user to increase the shared limit in
  Settings.

## [2026.0901.01] - 2026-09-01

### Added

- Added a guided Confluence first-run card to Cortex Companion. A user can paste
  one supported page URL, declare the PAT expiry and classification, optionally
  select the external converter, and initialize the space allowlist without
  editing TOML.
- Added local inference for every page URL form already accepted by Cortex,
  including modern `/spaces/.../pages/...`, `/display/...`, legacy
  `viewpage.action`, and short `/x/...` links while preserving a `/wiki` context
  path.

### Security

- Kept the PAT exclusively in the DPAPI-protected Windows Credential Manager.
  The generated configuration contains only non-secret metadata and starts from
  the fail-closed `pro-confidentiel` classification.
- Reused the existing mutation lock, validation round-trip, exact absence check,
  and atomic replacement for first-file creation.

### Fixed

- Removed the first-run dead end where Companion told non-technical users to
  initialize `confluence.toml` manually before the Pages screen could work.

## [2026.0901.00] - 2026-09-01

### Changed

- Allowed Cortex Companion to save a Confluence PAT before `confluence.toml`
  exists by using Cortex's canonical `cortex-spike` Windows credential target.
- Kept page mutations disabled until `confluence.toml` exists, with an explicit
  prerequisite instead of launching a child CLI process that cannot resolve a
  page yet.

### Fixed

- Classified incomplete Confluence configuration as invalid input (exit code
  6), so Companion no longer reports the generic "CLI refused the read" error
  when `base_url` or `auth_expires_at` is missing.
- Isolated section-policy tests from the operator's `index_whole_folder`
  setting so the release suite is deterministic on configured workstations.

## [2026.0831.01] - 2026-08-31

### Added

- Added a masked Confluence PAT field to Companion Settings. Once a valid
  Confluence configuration exists, users can store or rotate the credential
  without opening a terminal.

### Security

- Stored the PAT directly in the DPAPI-protected Windows Credential Manager
  entry named by the validated `credential_target`. The current Windows
  account owns the generic credential; Companion never writes the secret to
  its settings, the Confluence TOML file, or application logs.

### Fixed

- Made the Confluence force-collection test await the complete asynchronous
  command before deleting its temporary configuration, removing an
  intermittent locked-file failure from the Windows release gate.

## [2026.0831.00] - 2026-08-31

### Added

- Added a bounded Cortex startup timeout setting to Companion. Users can choose
  15, 30, 60, or 120 seconds; 30 seconds is the default for both new and legacy
  settings, and unsupported stored values fall back to that default.

### Changed

- Changed the packaged `cortex --version` path so it returns the public version
  before truststore setup or offline-model verification. Companion no longer
  pays the model bootstrap cost merely to verify that Cortex is compatible.
- Separated the configurable startup handshake timeout from the five-second
  timeout used by Companion's Confluence read operations.

### Fixed

- Prevented the Pages screen from launching Cortex a second time after a failed
  startup handshake has already placed Companion in read-only mode.

## [2026.0827.03] - 2026-08-27

### Fixed

- Fixed `confluence pages --json` reporting a null page table for a subtree
  space. The contract now lists the configured roots, as it already did for the
  explicit page selection. Graphical clients validate a non-null table for both
  modes, so the Pages screen rejected the whole document as invalid JSON as
  soon as one space used the subtree mode shipped in 2026.0827.02.

## [2026.0827.02] - 2026-08-27

### Added

- Added Confluence schema v3 and its `selection = "subtree"` collection mode.
  The `pages` table then lists subtree roots: each root is collected together
  with every current descendant page, resolved at collection time rather than
  frozen in the file. Roots whose subtrees overlap collect each page once, and
  the table may be empty exactly like the `pages` selection.
- Added `ConfluenceRestClient.enumerate_subtree`, which reads descendants
  through the CQL `ancestor` search. The documented
  `content/{id}/descendant/page` endpoint answers HTTP 500 on measured Kazan
  deployments and is deliberately not used.
- Added ancestry-aware `configured` reporting to `confluence resolve`. In a
  subtree space a page counts as configured when it is a root or descends from
  one; a root still answers without any extra request.

### Changed

- Changed the Companion mode switch from a two-state toggle to a three-state
  cycle: whole space, then explicit pages, then subtree. Explicit identifiers
  survive the pages-to-subtree step and become the roots whose descendants the
  next collection adds. Every other step clears the list, and the typed
  space-key confirmation names the target mode.
- Changed Companion page removal so a subtree root can be removed the same way
  an explicit page identifier already could.

## [2026.0827.01] - 2026-08-27

### Added

- Added a Companion toggle that forces one Confluence collection past the
  Cortex due interval. A collection that had already succeeded inside the
  interval previously left the screen with no way to collect again until the
  schedule elapsed, because the worker never passed `--force`.

### Changed

- Changed the Companion message for exit code 3 on a Confluence collection. It
  now states that nothing is due, names the schedule as the reason, and points
  at the force toggle. The exit code is kept at the end of the sentence for
  support, instead of leading the message like a failure.

## [2026.0827.00] - 2026-08-27

### Added

- Added the `/spaces/SPACE/pages/ID/Title` page URL to the references accepted
  by `cortex confluence resolve`. The optional `/wiki` path prefix and a missing
  title slug are both accepted. Numeric page IDs, `viewpage` URLs, `/display/`
  URLs, and tiny links keep resolving unchanged. The space key carried by the
  URL is ignored on purpose: the REST answer stays the only authority on which
  space owns the page.

### Changed

- Changed the rejection message for a `/spaces/` URL that addresses no page,
  such as a space overview. It now names the expected `/pages/<numeric id>`
  shape instead of reporting a generic unsupported URL.
- Changed the Companion refusal shown when a resolved page belongs to a space
  absent from the configuration. It now states that Companion never creates a
  space and that the space must first be declared in the TOML file.

### Fixed

- Fixed six user-facing Companion messages that were written directly in the
  service code instead of the localization resources.

### Security

- Accepted three further chromadb advisories in the dependency audit gate:
  CVE-2026-45830, CVE-2026-45831, and CVE-2026-45833. They join the already
  accepted PYSEC-2026-311. Every one of them requires the chromadb HTTP server,
  its tenants, or its authorization provider, and Cortex embeds
  `PersistentClient` only. Chromadb 1.5.9 carries the same advisories, so no
  upgrade closes them. The ignores are removed once a fixed release ships.

## [2026.0808.00] - 2026-08-08

### Added

- Added one Windows installer containing the Cortex CLI, verified offline
  models, and the self-contained Cortex Companion application.
- Added the versioned encrypted `.cortexbundle` format with `describe` and
  `verify` inspection commands.
- Added atomic `cortex config get` and `cortex config set` JSON operations for
  graphical clients.
- Added locked PyPI package publication for `cortex-local-rag` and MCP Registry
  publication to the release chain.
- Added a canonical PyInstaller builder and distribution tests that build,
  install, and import the real wheel outside the source tree.
- Added separate hash-locked runtime, development/build, and model dependency
  contracts with reproducible installation documentation.
- Added this technical changelog and bilingual user-facing release notes, linked
  from both documentation indexes and README files.
- Deferred database export, import, and rollback. The local index remains
  reconstructible from the Vault and configured sources through synchronization.

### Changed

- Made Cortex Companion the primary terminal-free Windows experience for
  configuration, synchronization, scheduling, and diagnostics.
- Made release publication build and smoke-test the unified Windows installer
  before publishing packages, registry metadata, or GitHub assets.
- Updated package metadata and the public package name to
  `cortex-local-rag`.
- Bumped the Cortex and Companion version to `2026.0808.00`.

### Security

- Made Windows credential access fail closed when native credential APIs are
  unavailable.

## Notice - 2026-08-06 - published history rewritten

The published Cortex history was rewritten on 2026-08-06 because seven April
commits exposed a personal email address in their author and committer fields,
and six trailers exposed a second address. The addresses are intentionally not
reproduced here.

All commit identifiers changed. A clone created before 2026-08-06 now diverges
from `origin/main`. Either create a fresh clone, or run:

```console
git fetch origin
git reset --hard origin/main
```

Warning: `git reset --hard` destroys local modifications. Save any work that
must be retained before running it.

The rewrite changed no content bytes and introduced no functional or behavioral
change. The 121 trees remain byte-identical and in the same order, author and
committer dates are unchanged, and `git fsck` completed with exit code 0. All
five tags were repointed. The five GitHub Releases and their 30 downloadable
assets remain available.

## [2026.0805.00] - 2026-08-05

44 commits.

### Added

- Registered Antigravity and LM Studio as user-scoped MCP clients.
- Added explanatory setup prompts and a bilingual FAQ for common installation,
  data, synchronization, and diagnostic questions.
- Added a bilingual public specification derived from the implemented MCP,
  indexing, data, and distribution contracts.
- Added fail-closed ingestion generations with locking, scheduling, credential
  handling, atomic publication, and preserved source artifacts.
- Exposed two-stage ingestion freshness through the MCP server.
- Added an incremental, allowlisted Confluence writer with credential storage,
  Markdown conversion, attachments, and atomic generation publication.
- Added structured metadata v2 for search filters and a reversible one-pass
  migration with backup and restore support.
- Added indexing of documents from the current published ingestion generation.
- Added Confluence page selection, atomic configuration mutation, and a
  machine-readable CLI surface for external consumers.
- Added release checksums and provenance attestations with pinned publication
  actions.

### Changed

- Made installer compilation fail closed and forced the running application to
  close before replacement.
- Made setup prompts more explicit for non-technical users.
- Preserved ingestion document artifacts across generation publication.
- Updated the bilingual guides to match the implemented ingestion, Confluence,
  metadata, setup, and search behavior.
- Included the setup wizard in packaged distributions.
- Aligned search candidate-budget assertions with the restored configured
  limits.
- Isolated Confluence metadata and ingestion freshness test state so technical
  gates do not depend on execution order.
- Bumped the package version to `2026.0805.00`.

### Fixed

- Restored configured search candidate-pool budgets after the metadata v2 work.
- Batched Confluence console conversion jobs instead of starting one process per
  item.
- Accepted empty Confluence storage bodies.
- Sanitized staged Confluence attachment names.
- Resolved freshness for document hits against the current published generation.

### Security

- Updated the MCP dependency line to `1.28.x` to address CVE-2026-52869,
  CVE-2026-52870, and CVE-2026-59950.

## [2026.0716.01] - 2026-07-16

5 commits.

### Added

- Added a manifest-gated offline model runtime.
- Embedded a pinned model payload in the Windows distribution and recorded its
  inventory and third-party notices.
- Added a manual model-attestation workflow and payload verification tooling.

### Changed

- Bumped the package version to `2026.0716.01`.

## [2026.0716.00] - 2026-07-16

5 commits.

### Changed

- Updated the bilingual README files to lead with the Windows installer and
  standalone binary installation paths.
- Registered MCP clients before initial indexing and made an initial indexing
  failure non-fatal to client registration.
- Bumped the package version to `2026.0716.00`.

### Fixed

- Used the operating system certificate store in packaged runtimes through
  `truststore`, including enterprise certificate authorities.

## [2026.0715.01] - 2026-07-15

5 commits.

### Added

- Added `cortex unregister` to remove Cortex MCP client entries.
- Added the Windows Inno Setup installer and its release artifact.

### Changed

- Made whole-folder indexing the default onboarding mode.
- Let reinstallations keep or reset existing Cortex state.
- Bumped the package version to `2026.0715.01`.

## [2026.0715.00] - 2026-07-15

Initial release, 62 commits. It established the local multilingual RAG MCP
server, portable configuration, incremental and freshness-aware indexing,
hybrid vector and lexical search, ONNX reranking, single-writer safety, setup
and diagnostic commands, bilingual documentation, standalone distribution,
and the CalVer release workflow.
