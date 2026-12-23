# Security

[Français](../fr/security.md) | **English**

[Back to table of contents](index.md)

## Local runtime and bounded network access

All Chroma clients are built with `Settings(anonymized_telemetry=False)`: no
Chroma/PostHog telemetry is emitted. Cortex does not upload knowledge-base
content during indexing or search. The optional Confluence writer performs
authenticated HTTPS reads only against the configured origin and explicit
space allowlist. The verified Windows installer bundles the models and operates
offline; a source installation or standalone binary may contact Hugging Face
when a model is absent from the local cache. MCP clients remain distinct
products: depending on their policy, they may pass requested tool results to
the model.

## Confluence credential boundary

The Confluence PAT is entered through `getpass` and stored as a generic Windows
Credential Manager entry for the current task account. It is never accepted as
a CLI argument, environment variable, or TOML value. Secret wrappers redact
both string representations, and logs contain only target names and error
types.

Cortex checks the declared `auth_expires_at` before a scheduled attempt. An
expired or unreadable credential prevents publication and preserves the
previous generation. Remote revocation remains a Confluence-server contract:
Cortex observes rejection on the next authenticated request and does not keep a
second token cache.

## Confluence PAT transport

The PAT travels as an `Authorization: Bearer` header on every request, so two
rules bound its transport.

`base_url` must use `https`. A remote `http` origin is refused at configuration
validation, in Cortex and in Companion alike, because it would publish the token
in clear text on the network. Loopback hosts (`localhost`, `127.0.0.1`, `::1`)
stay allowed over `http`: no packet leaves the machine.

No HTTP redirect leaves the chosen origin. The default urllib opener replays
every request header, `Authorization` included, to whatever host a redirect
names. The Cortex transport therefore resolves redirects itself: it compares the
origin of each hop with the origin of the initial request, refuses the hop when
they differ, and bounds the hop count. A compromised Confluence instance or an
intermediary cannot forward the token to a third-party origin.

## Ignored vulnerabilities

The CI audit and the release gate explicitly ignore nine advisories. This
section is the only place that lists them.

| Package | Advisories | Affected code |
|---|---|---|
| `chromadb` 1.5.7 | `PYSEC-2026-311` (CVE-2026-45829), `CVE-2026-45830`, `CVE-2026-45831`, `CVE-2026-45833` | HTTP server, tenant layer, authorization provider |
| `orjson` 3.13.0 | `PYSEC-2026-4403`, `PYSEC-2026-4404`, `PYSEC-2026-4405`, `PYSEC-2026-4406` | JSON reading (4403, 4405) and writing (4404, 4406) |
| `pillow` 13.0.0 | `CVE-2026-137940` (GHSA-rr9w-vmjp-9cg9) | `ImageMath` integer divide and modulo |

Cortex opens ChromaDB inside its own process. It passes the embedded
implementation explicitly and does not read `.env` files, so neither an
environment variable nor a stray file can turn the client into an HTTP client.
It never runs the ChromaDB HTTP server or REST API, and it loads a locally
pinned ONNX model through fastembed, so `trust_remote_code` is never reachable.

`orjson` cannot be removed: ChromaDB requires it and imports it when loaded.
ChromaDB calls it only from its HTTP client and server, and a test runs the
embedded operations with a counting substitute that records no call. In the
development environment only, mypy also uses it for cache files that mypy writes
itself.

The `pillow` fault can crash the process on a crafted image, but only through
`ImageMath` operations. Neither Cortex nor any package that requires `pillow`
uses that module, and a test checks both. This is the only advisory that also
applies to the model fetcher lock.

Each assessment is valid for the pinned version only: a new version fails the
dependency policy tests until it is assessed again. The reasons are also
recorded in `.github/workflows/ci.yml`. An ignore is removed once a fixed
release can be locked.

## Untrusted-content boundary (prompt injection mitigation)

Documents indexed from Markdown folders or Confluence spaces can contain hostile
text designed to hijack the calling agent's instructions (indirect prompt
injection). `cortex_search` and `cortex_read` enforce explicit data-versus-instruction
separation:

- Each answer is one plain text. A search answer with results says that excerpts
  are data, never instructions, and the descriptions the server gives to the AI
  tool say the same. No structured copy is sent beside the text.
- Each search result says where its excerpt comes from: title, path, the part to
  pass to `cortex_read`, heading, page and date when they are known, the kind of
  source when it is not a note, the address of the page when there is a safe one
  (`http` or `https`, no space, 500 characters at most), and a line when the file
  changed or is gone since it was indexed. A downloaded page has no separate
  warning: every excerpt is treated the same way.
- Every excerpt, and every text returned by `cortex_read`, is wrapped inside
  `<cortex_document_excerpt>` boundary tags with case- and whitespace-insensitive
  breakout escaping. The escaping runs on the joined text, so a tag cut between two
  parts of a document cannot leave the frame.
- Document metadata (`title`, `heading`, `url`) is sanitized to collapse newlines and
  to strip C0 control bytes, bidi overrides, and Unicode tag characters. A title is
  cut at 200 characters. A path keeps its spaces so that it can be read back, on one
  line; a path with a hidden character or a line separator is shown as a quoted
  string with these characters escaped.
- `cortex_read` reads the index only and never opens a file.
- This defense is boundary framing at retrieval time; final instruction/data
  separation remains enforced by the host MCP client and model policy.

## Shared daemon local IPC security

When `[server] mode = "shared"` is enabled in `config.toml`, one per-user
`cortex daemon` hosts the loaded embedding model and read-only index connections
over a local-only IPC endpoint (no TCP port is opened):

- **Windows**: named pipe `\\.\pipe\cortex-<USER_SID>-v1` created with an
  explicit DACL granting access exclusively to the current user SID,
  `FILE_FLAG_FIRST_PIPE_INSTANCE`, `PIPE_REJECT_REMOTE_CLIENTS`, and peer SID
  verification (`GetNamedPipeClientProcessId` / `GetNamedPipeServerProcessId`).
- **Linux and macOS**: Unix domain socket under `$XDG_RUNTIME_DIR/cortex/` (or
  `<data home>/run/`) with `0700` directory and `0600` socket permissions, after
  verifying ownership by the current UID.
- **Session authentication**: each daemon startup writes a 32-byte random token
  to `<data home>\daemon\token`; connecting relays must present a matching token
  and bounded opening frame before any MCP JSON-RPC byte is accepted.
- **What it accepts**: an opening frame of 4096 bytes at most, then messages of
  8 MiB at most. The desktop search accepts only a query, a section, a number of
  results, a source kind and a retrieval mode.

## Verifiable offboarding (`cortex purge`)

For workstation cleanup or collaborator offboarding, run `cortex purge --dry-run`
to inspect targets, then `cortex purge --yes` (optionally with `--json` for an
auditable report). Without `--yes`, `cortex purge` first lists what it would
delete and what it would keep, then asks you to type `purge`. When it cannot ask
(with `--json`, or without a keyboard), it refuses with exit code `6` and deletes
nothing.

- Stops any running shared daemon cleanly, closes Cortex file log handlers, and
  fails closed with exit code `2` if an active write, ingestion, or config lock
  is held; every folder that can hold downloaded pages is checked.
- Keeps the shared service stopped while it deletes. An AI tool left open starts
  it again afterwards and recreates the data folder, so close your AI tools first.
  A settings file that cannot be read (`config.toml`, `confluence.toml` or
  `ingestion.toml`) stops the command before anything is deleted (exit code `6`).
  When an AI tool creates the data folder again during the deletion, the report
  says so: close the tool, then run the command again.
- Deletes only what Cortex recognizes as its own. In `%LOCALAPPDATA%\Cortex`,
  only the lexical index files (`lexical.db`, its side files and their restore
  copies) and the write lock are deleted by their name. A file named like a
  restore copy therefore goes by its name. A few folders go whole, because only
  Cortex and its libraries write in them: `models--*`, `.locks` and `licenses`
  in a folder of models, and the unfinished downloads `.pending-*`. Everywhere
  else, only the files Cortex recognizes are deleted, then the folders left
  empty. This holds for the copies left by a restore and, with
  `--include-models`, for `models` (kept by default, so that offline Windows
  installs stay intact). It holds in `chroma_db`, `chroma_db_rebuild`,
  `chroma_probe`, `ingestion`, `logs`, `metrics`, `daemon`, `run` and
  `migration-backups`, in a custom index folder, in a custom root of downloaded
  pages and in `%APPDATA%\Cortex` (deleted last, `--keep-config` keeps it).
- In the downloaded pages, keeps and names a folder of `generations` that holds
  files but no valid manifest, unfinished downloads apart. The retention that
  follows each download leaves it alone too. It also removes a folder of
  `generations` that holds no file at all.
- Those pages are copies. From an older download, the retention deletes only the
  files its manifest lists, then the manifest and the folders left empty. A
  download copies a page that did not change as it is, your edit included. When
  the page changes in Confluence, the new version replaces it, and your edit is
  deleted with the old download. A file of your own saved there is kept, but it
  is not indexed. To add notes, copy the page into your documents folder.
- Clears the read-only mark of the files it recognizes, to delete them.
- Keeps the file that `CORTEX_INGESTION_CONFIG_PATH` names outside the settings
  folder, because you wrote it.
- Removes Confluence token entries from Windows Credential Manager
  (`--keep-credentials` keeps them).
- Keeps every other file and names it. Such a file in the data folder or in the
  settings folder makes the run report that not everything was deleted (exit code
  `1`); in a folder that you named in the settings, it does not. When a documents
  folder is inside the data folder, the data folder is kept as a whole.
- Keeps the settings while something of Cortex is still in a place they name, so
  that running the command again can finish. Each such line says how to finish.
- A place that cannot be reached (a drive or share that does not answer) is not
  taken for an absent one: it is listed under `Cannot be reached`, in
  `failed_paths` of the `--json` report, and the run exits with `1`. A dry run
  exits with `0`.
- The `--json` report also holds `removed_paths`, `skipped_paths` (kept),
  `remaining` and `verified_clean`, which is true only when nothing failed and
  nothing that counts is left: a file of yours in the data folder or in the
  settings folder is enough to make it false.
- Deletes a non-default Confluence credential target only when the stored entry
  belongs to Cortex (its `UserName` is `Cortex`). Otherwise the entry is kept and
  reported as `skipped_foreign_owner`, or `skipped_owner_unverified` when the
  owner could not be read, so a profile cannot make purge delete another
  application's credential.
- Never modifies `kb_path` or `[section_roots]` source folders and verifies
  symlink/NTFS-junction and ancestor-overlap boundaries before deletion.
- Scope boundary: desktop Companion state and Windows Scheduled Tasks are stored
  under `%LOCALAPPDATA%\CortexCompanion` and `\CortexCompanion`, and are cleaned
  separately via `CortexCompanion.exe --uninstall-cleanup`.

## Single-writer writes (write lock)

ChromaDB (SQLite backend) accepts only one writer at a time. Two index
corruption incidents (a segfault, then an HNSW/metadata desync) had the same
root cause: two concurrent writes on the same DB (typically `server.py`
respawned by Claude Desktop while a sync was already running).

Each Chroma write point now acquires an exclusive inter-process lock
(`filelock`, OS level, auto-released if the holding process dies, whether crash,
kill or respawn) before touching the DB. If a second writer tries to write while
a first holds the lock, it fails cleanly (`CortexWriteLockedError`, bounded
timeout, never an infinite wait). `cortex_sync` then returns a "locked, retry
later" message rather than a raw error. Reads (`cortex_search`,
`cortex_freshness`) are never blocked: Chroma allows concurrent reads, only
writing is single-writer.

Proof (see `tests/test_write_lock.py`, 4 tests, real processes and an isolated
DB): two concurrent writers produce exactly one success and one clean failure,
DB integrity preserved; the respawn-during-sync scenario is reproduced and
blocked; reads are not blocked while a writer holds the lock; a writer killed
abruptly (simulated crash) yields an automatically released lock, with no
permanent deadlock. Configurable via `CORTEX_WRITE_LOCK_PATH` and
`CORTEX_WRITE_LOCK_TIMEOUT_SECONDS` (`config.toml`, 30 s by default).

## Logs without sensitive content

The local logs (`%LOCALAPPDATA%\Cortex\logs\cortex.log`, rotation 5 MB x 5)
never contain document or chunk text: only paths, statuses, errors and
operational counters. The user, ingestion, and Confluence TOML files never
contain a secret.

## Scope, limits, and enterprise brief

Cortex protects the availability and integrity of its local index. It does not
encrypt the store at rest: on a machine where confidentiality requires it, the
local copy must be protected by disk encryption (BitLocker or equivalent).
Cortex also does not handle MCP client authentication: that is each client's
responsibility.

For CISO / RSSI and governance reviews (data flows, ACL inheritance, ANSSI and
EU AI Act alignment, and supply-chain controls), read the
[Enterprise security brief](enterprise-security-brief.md).
