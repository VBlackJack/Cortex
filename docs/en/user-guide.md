# User guide

[Français](../fr/user-guide.md) | **English**

[Back to table of contents](index.md)

## Indexing (sync)

### Full sync (all sections)

```powershell
cortex sync
```

Companion's `Synchronize local documents` action does the same without a
terminal. `sync.bat` is the equivalent for a source checkout (development).

The sync is incremental: only new or modified files (detected via SHA-256 and
the chunking contract version) are reprocessed. Deleted, emptied or newly
excluded files are removed from the index.

A full sync also reconciles Markdown from the current published ingestion
generation. Pending or incomplete generations are never indexed, and an
unavailable generation preserves the already indexed `doc` rows.

On a new Windows installation, this sync covers the entire knowledge-base
folder recursively. The section filtering below only applies to advanced mode.

### Sync a single section

```powershell
cortex sync operations
```

### From an MCP client

```
cortex_sync                       # all sections
cortex_sync section="operations"  # a single section
```

### A section moved

When a section folder leaves `kb_path`, sync keeps its indexed content but
reports `section_unavailable` with the path it looked for, and `cortex doctor`
flags it. Mount the section where it now lives instead of rebuilding:

```powershell
cortex config roots --json                 # note content_hash
cortex config set-root _memory "G:\_DATACRON\_memory" --json --expected-hash <content_hash>
cortex sync
```

Restart the MCP clients after the change. The sync skips unchanged files, since
their logical paths and chunk ids do not change; see
[Mount a section outside kb_path](configuration.md#mount-a-section-outside-kb_path).

### Start from scratch (model changed, index corrupted)

1. Quit all MCP clients connected to Cortex.
2. If the shared server is enabled, stop it so it releases the index:
   `cortex daemon stop --wait`.
3. Delete the `%LOCALAPPDATA%\Cortex\chroma_db\` folder (or the configured
   `chroma_path`).
4. Run `cortex sync`.
5. Restart the MCP clients.

## Is the index up to date?

```powershell
cortex status          # the answer first, then the details
cortex status --json   # the same report for a program
```

The command compares the folder with the index and takes about a second. It
loads neither the vector database nor the model, writes nothing and never starts
a sync. It reports the files that are new, changed or deleted since the last
sync, the folders it could not read, an interrupted or failed update, changed
settings, collected Confluence pages still to index, and when documents must be
indexed again or the index rebuilt. It compares file dates, not contents: a file that was only touched
counts as changed until the next sync. When it cannot be sure, it says so
instead of answering "up to date"; an index built before this record existed
stays in that state until its next sync. `cortex doctor` carries the same answer
in its `index.up_to_date` check.

## Search

### From an MCP client

The client may call `cortex_search` automatically when a question relates to
internal documentation. You can also request it explicitly, for example:
"Search Cortex for how to configure Zabbix alerts".

### On the command line (debug)

```powershell
# Global search
cortex search "zabbix alerts"

# Search within a section
cortex search "deployment procedure" --section knowledge

# Number of results
cortex search "OSCARE" --top-k 10

# Explicit retrieval mode (default: hybrid)
cortex search "OSCARE" --retrieval-mode rerank
```

The console prints each result with its title, then its path, the page of a PDF, the
part and the date of the last change, the address of a Confluence page when it is safe
to show, the heading, and the start of the text:

```text
2 results for "write lock"

1. Configuration
   docs/en/configuration.md - part 4 of 38 - modified 2026-12-01
   Locking
   The lock is released when the process that holds it ends. A second writer waits...

2. VPN manual
   manuals/vpn.pdf - page 4 - part 7 of 21 - modified 2026-03-02
   The client keeps a lock on its profile while it is connected.
```

`--top-k` returns 10 results at most. Section names are accepted whatever their case.
A search that finds nothing says so, names the filter to remove when there is one, and
exits `0`; an index that was never filled is told apart. What a person needs to know
about the index is printed above the results: the documents folder cannot be reached,
the index is old, the folder of a section is missing, keyword search or the finer ranking was not available. An unknown section
exits `6`, a locked index `2`, any other failure `1`, each with one sentence on stderr.
`cortex sync --search` prints the same and returns the same codes. None of this applies
to `--json`.

Searches can filter on `section`, `source_kinds`, `authors`, `occurred_at_from`,
`occurred_at_to`, `updated_at_from`, and `updated_at_to`. Dates are written
`2026-12-22` or RFC 3339 with an offset. The answer to an MCP client is a short text:
for each excerpt, its document, the part it is and the text. The client reads the rest
with `cortex_read`.

A folder or a section removed from the settings is no longer shown, even before the
next update. An AI tool that is already open takes the change into account once it is
restarted; the shared service follows by itself.

## The five MCP tools

| Tool | Description |
|---|---|
| `cortex_search` | Bilingual hybrid search (`vector` + lexical RRF) by default; optional `retrieval_mode` (`hybrid`, `vector`, `rerank`). Parameters: `query`, `section`, `top_k` (1-10), source/author filters, and occurred/updated date ranges. |
| `cortex_read` | Reads an indexed document, or the rest of it, from the part a search showed. Parameters: `path`, `part`, `source_kind`, `max_chars`. It opens no file. |
| `cortex_sync` | Triggers an incremental sync and includes the current document generation on a full sync. Parameter: `section` (optional). |
| `cortex_list_sections` | Lists included sections and "out of policy" folders. |
| `cortex_freshness` | Read-only vault and two-stage ingestion freshness. Parameters: `section` (optional), `include_entries` (`false` by default). |

When ingestion exists, `cortex_freshness` reports remote-to-disk source health,
the current generation ID, and disk-to-index status. The dedicated
`ingestion_index` summary is omitted when no document generation is available.

## Shared server

Each MCP client normally starts its own Cortex server, which loads the model and
the index for itself. With many editors and agents open, those copies add up.
The shared mode runs one daemon per user instead; every `cortex serve` started
by a client becomes a light relay to it. Nothing changes in the clients: no
re-registration, the same five tools, the same results.

The configuration default is `per-client`, but the Windows installer selects
shared mode unless you choose otherwise (see
[Windows install](windows-install.md)). To choose the mode yourself, use the
configuration file, `%APPDATA%\Cortex\config.toml`:

```toml
[server]
mode = "shared"
```

or with the machine command, which refuses to overwrite a file that changed
since you read it:

```powershell
cortex config server --json          # note "content_hash"
cortex config set-server-mode shared --json --expected-hash <content_hash>
```

The new mode applies to the MCP sessions started afterwards: restart the
clients, or let them open new sessions. The first relay starts the daemon; it
stops by itself after 15 minutes without a session (`idle_timeout_seconds`).

```powershell
cortex daemon status          # running or stopped, pid, sessions, version
cortex daemon status --json   # the same, as a contract_version 1 document
cortex daemon stop --wait     # drain and stop now, for example before an update
cortex daemon stop --json     # stop and print the machine-readable result
```

The shared daemon also preserves active sessions and resets its idle clock across host sleep/wake cycles, and can be enabled or stopped from Companion under `Settings` > `Background AI service`.

To come back, set `mode = "per-client"` (or remove the `[server]` table), or
run `cortex config set-server-mode per-client --json --expected-hash <hash>`,
then restart the clients and run `cortex daemon stop`. Sessions already
attached to the daemon keep it until they close.

A change to `config.toml` makes the daemon drain and exit; the next request
starts a fresh one with the new settings. A session falls back to the
per-client mode on its own when the daemon does not answer within 20 seconds at
start (45 when it reconnects), or when the client resolves other settings than
the running service. Details:
[Configuration](configuration.md#shared-server) and
[Architecture](architecture.md#per-client-or-shared-server).

## Ingestion operations

The generic ingestion CLI reports the latest atomic source health and whether a
missed-window catch-up is due. The Confluence adapter stores its PAT
interactively and runs through the same locking, retry, expiry, and generation
engine. The PAT can be saved without a terminal from
`Settings > Confluence connection` in Companion, even before the file exists
by using the default `cortex-spike` target. Then open `My sources`: the
guided card creates the configuration from a page URL, the PAT expiry, the
space, and the classification. The command-line path remains available:

```powershell
cortex ingestion status doc
cortex ingestion due doc
cortex confluence store-credential   # asks for the token, then for its expiry date
cortex confluence sync
cortex confluence sync --force
```

See [Ingestion scheduling](ingestion-scheduling.md) for exit codes and settings,
and [Confluence writer](confluence-writer.md) for the allowlist and converter
contract.

## Cortex Doctor

The first tool to run for a support diagnostic is strictly read-only: it does
not repair, create or write anything, not even an application log. The index is
inspected via SQLite `mode=ro&immutable=1` rather than through
`PersistentClient`.

```powershell
# Human-readable report to copy and paste
python setup_config.py --doctor
cortex doctor

# Stable JSON schema (schema_version = 1)
python setup_config.py --doctor --json
```

The report covers Python and dependencies, the configuration and `kb_path`, the
migration state, the chunk count, the fingerprint, freshness in summary mode,
the write lock, the last sync errors, then each client in layers: binary,
optional VS Code extension, MCP entry, paths and authentication. `UNKNOWN`
always means "not automatically probeable" and provides the manual action to
take; it is never presented as OK.

A single global handshake actually launches `server.py`, sends MCP `initialize`,
checks the response, then terminates the process with a 20-second timeout. For
this probe the server uses a diagnostic lifespan that does not open Chroma
(`PersistentClient` would modify SQLite on open alone), since the index was
already checked separately in read-only mode.

The exit code is `0` when there is no `[FAIL]`. The `[WARN]`, `[UNKNOWN]`,
`[INFO]` and `[SKIP]` statuses remain informational.

The installed subcommands are thin dispatchers to the same entry points as the
historical scripts:

```powershell
cortex setup [--clients all] [--no-index] [--reset] [--yes]
cortex sync [section] [--json] [--verbose]
cortex search QUERY [--section SECTION] [--top-k N] [--verbose]
cortex status [--json]
cortex sections [add NAME [--folder PATH] | remove NAME]
cortex config [get|set|roots|set-root|clear-root|server|set-server-mode]
cortex purge [--dry-run] [--yes]
cortex stats [--days N | --all] [--json]
cortex ingestion [--config FILE] {status,due} SOURCE_KIND
cortex confluence [--config FILE] [--ingestion-config FILE] {store-credential,sync}
cortex doctor [--json]
cortex init
cortex register [--clients all]
cortex check [--clients all]
```

`cortex sync --json` writes exactly one versioned JSON document to stdout while
operational logs remain on stderr. Its process exit code is `0` for a successful
sync, `1` for a partial or failed sync, `2` when a writer lock is unavailable,
and `6` for invalid input or configuration. Search is not available in JSON
mode. Without `--json`, the sync words its result for a person and returns the
same exit codes: a partial or failed sync no longer exits `0`. While it runs, a
running count is written on stderr; the result goes to stdout, and a failure or
a lock to stderr. The log lines go to the log file only, and `--verbose` also
shows them. Ctrl+C exits `130` without a traceback. `cortex sync --search`
remains accepted as an alias of `cortex search`.

```text
Updated 35 files, removed 2, nothing to do for 1410, in 12 s.
2 problems:
  procedures              its folder is missing. Older content from it is still searchable. (D:\Notes\procedures)
  operations/guide.pdf    could not be read. Its older version, if there is one, is still searchable.
Next: restore the folder, or run: cortex sections remove procedures
Details: C:\Users\me\AppData\Local\Cortex\logs\cortex.log
```

The report's `status`, `indexes` and `recommendation` follow from the kind of
each error code. The kind is not a field of the report; the most serious kind
present decides, index over configuration over source:

| Error kind | Codes | Status | Indexes | Recommendation |
|---|---|---|---|---|
| index | `chroma_publication_failed`, `inconsistent_generation`, `lexical_preparation_failed`, `lexical_publication_failed`, any other code | `failed` when nothing was published or removed, otherwise `partial` | `degraded` or `failed` | `repair_lexical` when the lexical index is unhealthy, otherwise `retry_sync` |
| configuration | `section_unavailable`, `vault_unavailable`, `invalid_section`, `invalid_configuration` | `partial` | `ok` | `fix_configuration`: correct the knowledge-base path, section root or setting named in the errors; a retry cannot succeed before that |
| source | `extraction_failed`, `folder_unreadable`, `vault_empty` | `partial` | `ok` | `check_sources`: the listed files or folders could not be read, or the knowledge folder is empty; what was already indexed is kept |
| no error | none | `succeeded` | `ok` | `none` |

To empty an index on purpose, for example after removing every document from
the knowledge folder, run `cortex purge --keep-config --keep-credentials`.

Without `--json`, a run that ends with a recommendation other than `none`
writes one `Next:` line saying what to do, after the list of problems.

`cortex setup` chains init, index and client registration in a single call (see
[Setup](setup.md#one-command-setup)).

## Bounded local logs

Each Cortex process writes to `%LOCALAPPDATA%\Cortex\logs\cortex.log` and keeps
the stderr output expected by MCP clients. The text form of `cortex sync` and
`cortex search` is the exception: its log lines go to the file only, unless
`--verbose` is given. Rotation is bounded to 5 MB
per file and 5 backups. The logs never contain document or chunk text: only
paths, statuses, errors and operational counters.

## Local adoption metrics (`cortex stats`)

Cortex records strictly local, content-free operational metrics under
`%LOCALAPPDATA%\Cortex\metrics\usage.jsonl` (rotated atomically when exceeding
2 MiB): timestamp, surface (`mcp`, `desktop`, `cli`), retrieval mode, latency in
milliseconds, hit count, zero-hit flag, degraded flag, filter flags, and sync
outcome counters. Queries, document paths, titles, and user identifiers are
never stored or transmitted anywhere.

```powershell
cortex stats                  # 30-day rolling summary
cortex stats --days 7         # 7-day rolling summary
cortex stats --all --json     # All-time machine-readable JSON contract
cortex stats --reset --yes    # Delete the local metrics file
```

Set `CORTEX_METRICS_DISABLED=1` to stop recording new events while still allowing
`cortex stats` reads or `--reset --yes` cleanup.

## Tests

```powershell
python -m pytest tests/ -v
```

The unit tests (`tests/test_chunker.py`) always run. The integration tests
(`tests/test_search.py`) are automatically skipped if the resolved
`chroma_path` does not exist yet.

### Local quality gate

```powershell
python -m pip install -e ".[dev]"
python -m pre_commit run --all-files
```

Every commit runs Ruff, mypy in strict mode and the full pytest suite. CI
replays these same hooks, with no parallel quality configuration.
