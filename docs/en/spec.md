# Cortex - Public MCP Server and Index Contract

[Français](../fr/spec.md) | **English**

> **Status**: Spec v2.1 - normative, synchronized with `main`
> **Author**: Julien Bombled
> **Date**: 2026-08-05
> **License**: [Apache 2.0](../../LICENSE)
> **Scope**: This document defines the observable surfaces, formats, and
> invariants of Cortex. Detailed design choices remain in
> [architecture.md](architecture.md).

The words "must", "must not", and "never" express contracts of the current
implementation. This document does not describe future or aspirational
behavior.

---

<!-- spec:identity -->
## 1. Product identity and read boundary

Cortex is a local, multi-client RAG server exposed through MCP. It indexes
user-selected Markdown and PDF files plus Markdown from the current published
ingestion generation, then returns the passages considered relevant to
clients. Files under `kb_path` remain authoritative for the `note` domain;
the current immutable generation is authoritative for the `doc` domain.
ChromaDB and the lexical index are reconstructible derived data.

| Surface | Observable contract |
|---|---|
| User documents | Read-only: no MCP tool creates, modifies, renames, or deletes a Markdown or PDF file under `kb_path` |
| Generated documents | Source writers publish immutable generations outside `kb_path`; only `current.json` selects the served generation |
| Derived index | `cortex_sync` can create and modify the local vector and lexical indexes from both domains |
| Search | Reads the index and returns chunks, source labels, and a freshness verdict |
| Runtime | Local CPU processing; Cortex forces `CUDA_VISIBLE_DEVICES` to an empty value |

The MCP client surface is therefore read-only with respect to the corpus, but
not with respect to derived data: `cortex_sync` is an index write operation.
Cortex provides no content editing tool, document mutation journal, or write
mechanism for `kb_path`. The separate operator CLI may publish generated source
content through an explicitly configured writer.

<!-- spec:mcp-tools -->
## 2. Transport and five-tool MCP surface

The `cortex serve` entry point starts FastMCP through `mcp.run()` over stdio.
With `[server] mode = "shared"`, it relays the same stdio session to one daemon
per user (`cortex daemon run`) over a local endpoint restricted to that user, a
Windows named pipe or a Unix domain socket; the tools, their parameters and
their results are the same in both modes. The Cortex CLI exposes no HTTP or
WebSocket transport and opens no network listener. The server code registers exactly five tools and no Cortex-specific
MCP resource or prompt.

| Tool | Parameters | Behavior | Response format |
|---|---|---|---|
| `cortex_search` | `query: str`, optional `section`, `top_k`, `source_kinds`, `authors`, and occurred/updated RFC 3339 bounds | Bilingual hybrid search (`vector` + lexical RRF) by default, optional `retrieval_mode` (`hybrid`, `vector`, `rerank`), metadata filters, vector fallback, and domain-aware freshness | Text only: for each excerpt its title, path, part, date, heading, address when safe, freshness when not fresh, and the framed text |
| `cortex_read` | `path: str`, optional `part`, `source_kind`, `max_chars` (6000, clamped to 500..20000) | Joins the indexed passages of one document from a part, without the overlaps; opens no file | Text only: title, path, parts shown, framed text, then the call that continues, `End of document.`, or, when parts are missing from the index, `Only N of M parts are in the index: an update is running or did not finish.` A path with a hidden character or a line separator is shown as a quoted string |
| `cortex_sync` | `section: Optional[str] = None` | Incremental reconciliation of one section or the full configured scope | Text: a title, how many files were updated, removed and had nothing to do, at most five named problems and the next step; `Index update still running` when the update takes more than 40 seconds (it goes on). The counters are in `cortex sync --json` only |
| `cortex_list_sections` | none | Lists included sections and top-level folders outside policy | Markdown: indexable sections followed by `out of policy` folders |
| `cortex_freshness` | `section: Optional[str] = None`, `include_entries: bool = False` | Compares live sources with index metadata without modifying them | JSON sent as text (no structured object); see the field list in section 5. A call that cannot report returns `error` alone |

Section names are resolved case-insensitively. An unknown section returns an
error with the available sections; a configured section whose folder is gone stays
listed, marked `(folder missing)`, and can still be searched. Configuration, migration, fingerprint, and
lock errors are converted into explicit responses; they do not become raw
traces on the client side.

The operator command `cortex sync --json` derives `status`, `indexes`, and
`recommendation` from an internal kind of each error code, which is not a
report field. The most serious kind present decides: index over configuration
over source.

- **index** (`chroma_publication_failed`, `inconsistent_generation`,
  `lexical_preparation_failed`, `lexical_publication_failed`, and any other
  code): `failed` without any publication or removal, otherwise `partial`;
  indexes `degraded` or `failed`; `repair_lexical` if the lexical index is
  unhealthy, otherwise `retry_sync`.
- **configuration met during the update** (`section_unavailable`,
  `vault_unavailable`, or `invalid_configuration` when only `ingestion.toml` is
  refused): `partial`, both indexes `ok`, `fix_configuration`.
- **refused before the update** (`invalid_section`, `invalid_configuration`,
  `incompatible_index`, `data_migration_required`): `failed`, both indexes
  `failed`, `none`; nothing was written.
- **busy index** (`lock_unavailable`): `locked`, both indexes `ok`, `retry_sync`,
  exit code `2`.
- **source** (`extraction_failed`, `folder_unreadable`, `vault_empty`):
  `partial`, both indexes `ok`, `check_sources`. What was already indexed is
  kept; an index is emptied on purpose with
  `cortex purge --keep-config --keep-credentials`.
- **no error**: `succeeded`, both indexes `ok`, `none`.

Apart from the busy index, exit codes do not depend on the kind: `1` for `partial` or `failed`, `6` when
an error carries an invalid-input code (`invalid_configuration`,
`invalid_section`, `invalid_arguments`, `incompatible_index`).

<!-- spec:search -->
## 3. Search contract

`cortex_search` always clamps `top_k` between 1 and 10. In hybrid mode, each
branch retrieves at most 40 candidates. ChromaDB vector results and SQLite FTS5
lexical results are merged with Reciprocal Rank Fusion using `k = 60`, then the
first 20 candidates are offered to the
`jinaai/jina-reranker-v1-tiny-en` ONNX reranker only in explicit `rerank` mode.
The default is `hybrid` (bilingual vector + FTS5 lexical RRF); explicit `vector` skips the lexical index, and the reranker loads
on demand. CLI callers select a strategy with `--retrieval-mode`; MCP callers
use `retrieval_mode`.

| Returned mode | Condition | Final order |
|---|---|---|
| `hybrid+rerank` | Explicit `rerank`, compatible lexical index and available reranker | Cross-encoder score, with stable order for ties |
| `hybrid` | Default or explicit `hybrid`, or reranker failure in `rerank` mode | RRF order; degradation reason only on failure |
| `vector-only` | Explicit `vector` (no fallback reason); lexical failure in default or optional mode | ChromaDB cosine distance; fallback reason only on failure |

The lexical index neutralizes FTS5 query syntax by retaining only word tokens,
each placed in quotes. It is derived exclusively from ChromaDB chunks. ChromaDB
remains authoritative: a lexical failure degrades search but does not invalidate
the vector index.

The answer of `cortex_search` is one text. Each excerpt shows its title (the first
level 1 heading when the stored title is only the file name), its path, its part and
the number of parts, the date, the headings of its passage and, when it is not fresh,
what is known of the file. No score and no hash is shown. Above the excerpts, one line
each tells when it applies that the index is older than 7 days or its date unknown,
that a configured section has no folder, that keyword search is not available, that
no document matches the words, or that the documents folder cannot be reached. An
empty answer says whether nothing is indexed, the filters excluded everything, what
was found is no longer searched, or nothing matches.

A passage is shown only when it is a collected document or a file that the current
settings would index: its section is included and no folder or file rule excludes it.
The rule is applied to each branch before the fusion. When it leaves fewer than
`top_k` results, the search runs once more with 200 candidates per branch.

<!-- spec:indexing -->
## 4. Indexing and synchronization pipeline

| Stage | Observable contract |
|---|---|
| Vault selection | Only `.md` and `.pdf` files inside the configured `kb_path` scope are candidates; dot directories and denylisted paths are excluded |
| Ingestion selection | Only manifest-listed `.md` files under `documents/` in the generation selected by `current.json` are candidates |
| Snapshot | Markdown is decoded as strict UTF-8; a PDF is read and extracted from the same immutable binary snapshot |
| Chunking | H1-H3 for Markdown, pages for PDF, 512-character window, overlap of 64, and merging of small tails below 300 characters |
| Identity | `{path}::{content_hash}::{chunking_contract_version}::{ordinal}` with relative POSIX path, SHA-256 of exact bytes, and version `v4` |
| Vector publication | ChromaDB upsert in batches of 100, followed by read-back and verification of all expected IDs and metadata |
| Deletion | Old IDs are deleted only after verified publication of the new version |
| Lexical index | SQLite FTS5 is updated after ChromaDB and rebuilt from ChromaDB if absent, incompatible, or out of sync, or after a change of settings or a failed lexical update; a damaged file is deleted and built again |

A Markdown chunk keeps the simple frontmatter title when present, otherwise the
file stem. A PDF chunk uses a title derived from the filename and a `Page N`
heading. Every chunk carries metadata schema v2, including `source_kind`,
`source_system`, stable source/container IDs, title, author, source dates,
canonical URI, relative path, section, capture date, logical `content_hash`,
and `chunk_index`. Internal index metadata additionally carries the exact-file
hash, expected chunk count, freshness contract, and chunking contract version.

Sync is hash-aware. An already complete and coherent version is skipped. A file
that becomes missing, excluded, empty, or too large is removed from both
indexes. Every document whose body is empty or too large to chunk increments
`empty_files`, whether or not it had indexed content to remove, and each one is
logged as `file_not_indexable`. A document without indexable content is not an
error: `errors` stays untouched. A read, decode, extraction, or publication
error increments `errors` and preserves the old vector version. Reconciliation remains bounded to the
current section; in whole-folder mode, the reserved internal section `.`
represents all of `kb_path`. A full sync also reconciles `source_kind=doc` in
section `sources`. It reads only the current complete generation and preserves
existing document rows when the source, pointer, manifest, or documents
directory is unavailable or incomplete.

<!-- spec:freshness -->
## 5. Freshness contract v1

The observable contract has identifier `freshness-contract-v1` and hash version
`v1`. Internal `file_content_hash` is the lowercase SHA-256 of the exact bytes
read: no line ending, BOM, or Unicode normalization is applied. For a generated
Markdown document, public `content_hash` may instead carry the producer's valid
frontmatter hash of the normalized Markdown body; file identity and freshness
still use `file_content_hash`. PDF bytes are hashed as-is; Markdown must
additionally be valid UTF-8.

| Status | Meaning |
|---|---|
| `fresh` | All indexed chunks use the current contract and their hash equals the live snapshot |
| `stale` | The contract is coherent but the live hash differs |
| `unknown` | Legacy, incomplete, inconsistent, or out-of-contract metadata |
| `unindexed` | Eligible source with no indexed chunk that is not `no_chunks`; a PDF is never extracted to decide, so one whose text a sync cannot read still counts here |
| `no_chunks` | Present source with no indexed chunk that is empty, above the size limit, or a note whose body after front matter is too short to chunk |
| `missing` | Indexed path absent from the live corpus |
| `excluded` | Live source or indexed path now excluded by policy |
| `error` | Untrusted indexed path, unreadable source, or invalid UTF-8 |

The report always contains `contract_id`, `read_only: true`,
`freshness_is_not_completeness: true`, the scope, a per-status summary, and
`duration_ms`. Detailed entries are absent by default from the MCP tool and are
added only with `include_entries=true`. Out-of-policy folders are listed in the
scope without being presented as indexable sources.

Freshness is diagnosed and never repaired automatically. Cortex itself installs no
watcher and performs no implicit sweep before a read; the index changes on its own
only when the automatic update of Cortex Companion is turned on. Otherwise run
`cortex sync`, `sync.bat`, or `cortex_sync` after changing the corpus. `cortex_search` rehashes
each unique returned path against its own domain: `kb_path` for vault hits and
the current generation's `documents/` root for `doc` hits. An unavailable root
preserves the hit and marks freshness as `unavailable`.

With `include_entries=true`, the MCP tool lists only the entries that call for an
action (neither `fresh`, `excluded` nor `no_chunks`), 50 at most per list, and
`entries_left_out` counts the others.

When ingestion state exists, `cortex_freshness` also returns two-stage
freshness. The source stage reports remote-to-disk health; the index stage folds
in a dedicated `ingestion_index` comparison between the current generation and
indexed `doc` rows. The ingestion report is omitted when that domain is absent.

The other fields of `cortex_freshness` are `contract_id`, `read_only`,
`freshness_is_not_completeness`, `scope` (`index_whole_folder`,
`included_sections`, `excluded_dirs`, `out_of_policy_dirs`, `pdf`), `summary` (a
count per status) and `duration_ms`. `entries` comes with `include_entries=true`,
limited to the entries that need an action, 50 at most per list, the rest counted
in `entries_left_out`. When a documents folder is gone or empty, `folders_gone` or
`folder_empty` comes with a `note` sentence. The two stages are
`two_stage_freshness` (`schema_version`, `status`, `source_stage`, `index_stage`,
`carry_forward`), and `ingestion_index` holds `source_kind`, `read_only`,
`status`, `generation_id`, `summary` and, when they apply, `entries` and `error`.
When the collected pages cannot be checked, `ingestion_error` says why and the
result for the local documents is kept.

<!-- spec:integrity-concurrency -->
## 6. Index integrity and concurrency

The `cortex` ChromaDB collection uses cosine distance and a fingerprint made of
the embedding model, FastEmbed version, and `mean` pooling. A mismatch rejects
search and writes because the vector spaces are incompatible. An unstamped
legacy index is stamped only when its attested contract exactly matches the
current runtime.

| Operation | Lock and behavior |
|---|---|
| Search and freshness report | No sync lock on steady-state reads |
| Collection creation or stamping | Exclusive lock before any ChromaDB mutation |
| Vector and lexical sync | One exclusive lock covers the complete call and is reentrant within the process |
| Contention | Wait bounded to 30 seconds by default, then `CortexWriteLockedError` with no write |
| Abnormal writer termination | The OS-level file lock is released automatically |

Multiple clients can search concurrently. Only one sync operation can write at
a time; other writers must wait or retry after the timeout. The lock path and
timeout are configurable. If the lexical update fails after a valid vector
publication, ChromaDB remains authoritative and the next lexical preparation
detects the ID mismatch and rebuilds FTS5. It also rebuilds after a change of
settings, and it deletes a damaged file and builds it again.

<!-- spec:clients -->
## 7. Nine user-scope MCP clients

The setup registry contains exactly nine IDs. Cortex defines no project-scope
configuration target.

| CLI ID | Client | User target | Format |
|---|---|---|---|
| `claude-desktop` | Claude Desktop | `%APPDATA%\Claude\claude_desktop_config.json` | JSON `mcpServers.cortex` |
| `claude-code` | Claude Code | `claude mcp add --scope user` | Claude CLI, `user` scope |
| `codex` | Codex CLI and IDE extension | `~/.codex/config.toml` | TOML `[mcp_servers.cortex]` |
| `gemini` | Gemini CLI and Gemini Code Assist | `~/.gemini/settings.json` | JSON `mcpServers.cortex` |
| `antigravity` | Antigravity | `~/.gemini/config/mcp_config.json` | JSON `mcpServers.cortex` |
| `lmstudio` | LM Studio | `~/.lmstudio/mcp.json` | JSON `mcpServers.cortex` |
| `cursor` | Cursor | `~/.cursor/mcp.json` | JSON `mcpServers.cortex` |
| `windsurf` | Windsurf | `~/.codeium/windsurf/mcp_config.json` | JSON `mcpServers.cortex` |
| `vscode` | VS Code | `%APPDATA%\Code\User\mcp.json` | JSON `servers.cortex`, `type: stdio` |

A Python installation registers the absolute interpreter with `server.py`. A
standalone binary registers its own path with the `serve` argument.
Registration and uninstallation change only the `cortex` entry, preserve other
servers, and create a backup before modifying an existing file. A JSON file that
contains comments is read only for Gemini and VS Code, as these tools read it, and
is never edited: the entry to add is printed instead. For another tool such a file
is reported as invalid JSON. To unregister from a file with comments, remove the
entry by hand. Detection is
best-effort; Antigravity requires its live `~/.gemini/antigravity` profile to
avoid a Gemini false positive.

<!-- spec:data-locations -->
## 8. Configuration and data locations

| Data | Default location | Contract |
|---|---|---|
| Knowledge base | Path selected as `kb_path` | User source, never deleted by setup or reset; reset also keeps the files of the data home that Cortex did not create |
| Mounted sections | Optional `[section_roots]` table: section name to absolute folder | Sections mode only, keys from `included_sections`, no environment override |
| Configuration | Windows: `%APPDATA%\Cortex\config.toml`; others: `~/.config/Cortex/config.toml` | Strict TOML, `schema_version = 1`, unknown keys rejected |
| Data home | Windows: `%LOCALAPPDATA%\Cortex`; others: `$XDG_DATA_HOME/Cortex` or `~/.local/share/Cortex` | Root for generated machine-local data |
| Vector index | `<data_home>/chroma_db` | Overridable with `chroma_path` |
| Lexical index | `<parent of chroma_path>/lexical.db` | SQLite FTS5 derived from ChromaDB |
| Lock | `<data_home>/chroma_db.write.lock` | Overridable through configuration or environment |
| Models | `<data_home>/models` | FastEmbed cache shared by embedding and reranker |
| Logs | `<data_home>/logs/cortex.log` | 5,000,000 bytes per file, five backups |

Configuration precedence is environment, then TOML, then product default.
`CORTEX_KB_PATH` can override the corpus. Default limits are 1,000,000 bytes for
Markdown and 50,000,000 for PDF. Indexed paths are stored relative to `kb_path`
with POSIX separators. A file of a mounted section keeps the logical path
`<section>/<path inside the mount>`, the path it would have under `kb_path`, so
mounting a moved section changes no chunk id.

### CLI contracts

With `--json`, the configuration commands emit one JSON document each. Without it,
they print a readable text, which is not a contract. Each document is a strict record: a client must reject unknown
members, so a new member requires a new contract version.

These five carry `contract_version: 1`:

- `cortex config get --json`: operation `config_get`;
- `cortex config set --json --kb-path <path>` with `--expected-hash <hash>` or
  `--expect-absent`: operation `config_set`; `<path>` must be a full path without a
  double quote, otherwise `invalid_argument` (exit code 6);
- `cortex config roots --json`: operation `config_roots`;
- `cortex config set-root <section> <path> --json --expected-hash <hash>`:
  operation `config_set_root`;
- `cortex config clear-root <section> --json --expected-hash <hash>`: operation
  `config_clear_root`.

`config roots` lists every section of the configuration, or the root section
`.` in whole-folder mode, and always exits with code 0; an invalid file is
reported with `valid: false` and an empty list:

```json
{"contract_version": 1, "operation": "config_roots", "status": "succeeded",
 "present": true, "content_hash": "<sha256>", "valid": true, "error": null,
 "kb_path": "D:\\Knowledge", "index_whole_folder": false,
 "sections": [{"section": "_memory", "root": "G:\\_DATACRON\\_memory", "mounted": true, "exists": true},
              {"section": "knowledge", "root": "D:\\Knowledge\\knowledge", "mounted": false, "exists": true}]}
```

`config set-root` and `config clear-root` share one document. `root` is the
normalized persisted mount after a success, `null` after `clear-root` or a
failure. Statuses, error codes and exit codes are those of `config set`:
`invalid_argument` (6), `hash_mismatch` (9), `locked` (2), `validation_failed`
and `write_failed` (1), plus `invalid_configuration` (1) when the existing file
is absent or invalid, which a mount never repairs:

```json
{"contract_version": 1, "operation": "config_set_root", "status": "succeeded",
 "section": "_memory", "root": "G:\\_DATACRON\\_memory", "changed": true,
 "previous_content_hash": "<sha256>", "content_hash": "<sha256>",
 "backup_written": true, "restart_required": true, "error": null}
```

The shared server adds three documents, each a separate contract with
`contract_version: 1`:

- `cortex config server --json`: operation `config_server`, the resolved
  `[server]` table; always exit code 0, an invalid file is reported with
  `valid: false` and `values: null`;
- `cortex config set-server-mode <per-client|shared> --json --expected-hash <hash>`:
  operation `config_set_server_mode`, with the statuses, error codes and exit
  codes of `config set-root`;
- `cortex daemon status --json`: operation `daemon_status`; `state` is
  `running`, `stopped` (no daemon, a valid state, exit code 0) or `unavailable`
  (the endpoint answered but refused, with `reason`); the live members are
  `null` unless the daemon runs.

```json
{"contract_version": 1, "operation": "config_server", "status": "succeeded",
 "present": true, "content_hash": "<sha256>", "valid": true, "error": null,
 "values": {"mode": "shared", "idle_timeout_seconds": 900}}
```

```json
{"contract_version": 1, "operation": "config_set_server_mode",
 "status": "succeeded", "changed": true, "previous_content_hash": "<sha256>",
 "content_hash": "<sha256>", "backup_written": true, "restart_required": true,
 "error": null, "values": {"mode": "shared", "idle_timeout_seconds": 900}}
```

```json
{"contract_version": 1, "operation": "daemon_status", "state": "running",
 "reason": null, "endpoint": "\\\\.\\pipe\\cortex-<SID>-v1",
 "configured_mode": "shared", "protocol_version": 1, "pid": 4242,
 "product_version": "<version>", "started_at": "<RFC 3339>",
 "uptime_seconds": 12.5, "sessions": 2, "in_flight": 0, "sync_running": false,
 "draining": false, "idle_timeout_seconds": 900}
```

`cortex daemon stop [--wait] [--json]` asks the daemon to drain and exit; it prints
one human line, or one JSON document (operation `daemon_stop`) with `--json`, and
exits with 0, or 1 when the endpoint refuses or `--wait` times
out. `cortex daemon run` runs the daemon in the foreground; relays start it on
their own.

`cortex status --json` emits one document, operation `status`, with
`contract_version: 1`. Exit code 0 means a report was produced, whatever the
state; 6 means the configuration is invalid or cannot be read, and the document is
still printed.

```json
{"contract_version": 1, "operation": "status", "state": "outdated",
 "checked_at": "2026-12-22T18:04:05Z", "cortex_version": "<version>",
 "knowledge_base": {"path": "D:\\Docs", "exists": true, "origin": "config",
                    "mode": "whole_folder", "sections": []},
 "index": {"present": true, "documents": 3922, "passages": 165363},
 "last_update": {"started_at": "<RFC 3339>", "completed_at": "<RFC 3339>",
                 "result": "succeeded", "section": null, "recommendation": "none"},
 "last_usable_update_at": "<RFC 3339>", "update_in_progress": false,
 "changes": {"complete": true, "added": 12, "modified": 560, "removed": 3, "samples": ["a.md"]},
 "unreadable": {"count": 2, "samples": ["x.pdf"]}, "sections_missing": [],
 "configuration_changed": false,
 "rebuild": {"required": false, "reasons": [], "documents": 0},
 "confluence": {"published": "<generation>", "indexed": "<generation>", "pending": false},
 "service_configuration": "<sha256>",
 "notices": [{"code": "environment_override", "detail": "D:\\Other"}]}
```

`state` is the first that applies: `configuration_invalid`, `no_folder`,
`folder_missing`, `never` (no index, an empty or deleted vector index, or no
passage and no record; an index on a drive or share that cannot be reached is not
taken for an absent one),
`rebuild_required` (`rebuild.reasons` among `chunking` and `embedding`),
`outdated` (a change, a pending Confluence generation, other settings, an
interrupted sync, or a last sync that did not finish cleanly), then `current`,
or `unknown` when the index cannot be read, when there is no record and nothing
differs, when the walk stopped
at its 10 second limit (no next step is then advised), when indexed content sits
under a folder that cannot be read, when the collected Confluence pages cannot be
checked, or when the whole documents folder is empty and the index is not.
`last_update`, `last_usable_update_at`, `changes`, `confluence`,
`confluence.indexed`, `index.documents`, `index.passages`, `knowledge_base.path` and
`service_configuration` may be `null`; `samples` hold five names at most.
`service_configuration` is the value the shared server sends in its opening
reply, so a client can tell whether a running server would answer with these
settings. Notice codes are `environment_override`, `private_config_copy`,
`update_interrupted`, `folder_empty` (the documents folder, named in `detail`,
holds no file and is the folder of the last complete update: a sync keeps what was
indexed from it), `confluence_settings_unreadable` and
`confluence_pages_unreadable` (the state is then `unknown`, or `outdated` when
something else changed), `index_unread` (the index, named in `detail`, cannot be
read, so it was not checked) and `files_without_record` (some indexed files of the
folder named in `detail` were never recorded by an update: run `cortex sync`);
readers must ignore a code they do not know.

Each sync leaves a record in the lexical index: in the `meta` table when it started
and ended, its result, the sections it covered and the documents folder; in the
`seen_files` table one row per file seen, with its size, date, outcome and chunking
version. Writing it never fails a sync.

If a legacy index exists next to the code, Cortex refuses to create a second
active index. Migration uses an atomic rename with no copy fallback; if both the
legacy source and target exist, Cortex refuses to choose or merge them.

<!-- spec:distribution -->
## 9. Distribution, models, and release

| Channel | Content and contract |
|---|---|
| Python source | Python 3.11 to 3.13, direct pins in `requirements.txt`, universal transitively resolved and hashed tree in `requirements.lock` |
| Standalone binaries | Windows x64, macOS arm64, and Linux x64; a `cortex/` executable folder embedding CPython 3.13, CLI and stdio server without Python, models not embedded |
| Windows installer | `Cortex-Setup.exe`, x64 compatible, no elevation, binary plus model payload in `%LOCALAPPDATA%\Cortex\models` |
| Release metadata | `SHA256SUMS` for artifacts and GitHub build provenance attestation |

The package version follows UTC CalVer `YYYY.MMDD.XX`; the two-digit counter
distinguishes multiple releases on the same day. A `v*` tag triggers builds for
all three platforms. Only a tagged run reaches the publication job;
`workflow_dispatch` builds without publishing.

The Windows chain fails closed. The model payload is acquired from the
revisions in `models.lock`, compared with the committed SHA-256 manifest,
materialized with only the declared files, then verified again. The build
wrapper rejects a missing executable, a mismatched binary version, a missing or
empty model payload, and direct compilation without valid defines. At runtime,
the presence of `manifest.json` requires verification of every file before ML
imports, then enables `HF_HUB_OFFLINE=1`.

Bare standalone binaries and source installations do not embed the models. If
their cache is empty, first use may download them. The release workflow
separately smoke-tests the Windows installer with Hugging Face networking
forced offline.

<!-- spec:limits-security -->
## 10. Security and accepted limits

| Limit | Current contract |
|---|---|
| MCP transport | stdio only; no Cortex HTTP or WebSocket endpoint |
| Document writing | No MCP tool writes source content; `cortex_sync` writes derived indexes, while explicit source CLIs may publish immutable generated generations outside `kb_path` |
| Client scope | User registration only; no project scope |
| Source formats | UTF-8 Markdown and native PDF only, with configured size limits |
| Change detection | No watcher; an explicit sync, or the automatic update of Cortex Companion when it is turned on |
| Encryption and authentication | No Cortex encryption at rest and no MCP client authentication |
| Network | The verified installer operates offline; source and bare binary may download missing models; the optional Confluence writer reads its configured HTTPS origin |
| Secrets | Confluence PATs are accepted only through an interactive prompt and stored in Windows Credential Manager, never TOML, environment, arguments, or logs |

ChromaDB is always opened through `chromadb.PersistentClient` with the embedded
implementation set explicitly, no `.env` file read, and
`anonymized_telemetry=False`. Cortex never starts the ChromaDB HTTP server, does
not use `HttpClient`, and does not pass `trust_remote_code=true`. CI temporarily
ignores advisories that this use does not reach; they are listed in
[Ignored vulnerabilities](security.md#ignored-vulnerabilities).

Cortex does not send corpus content to a remote service. An MCP client is a
separate product, however: it may send requested chunks to its model according
to its own policy. Machine confidentiality, disk encryption, and client
authorization remain outside the Cortex boundary. See
[security.md](security.md) and [faq.md](faq.md).

<!-- spec:version-license -->
## 11. Spec version, documentation boundary, and license

| Spec version | Date | Change |
|---|---|---|
| 2.1 | 2026-08-05 | Metadata v2 filters, ingestion generations, Confluence writer, and two-stage freshness |
| 2.0 | 2026-07-21 | First public specification aligned with the implementation on `main` |

This spec is the reference for observable contracts of the MCP server, indexes,
setup, and distribution. Internal topology and design rationale remain in
[architecture.md](architecture.md); operational settings remain in
[configuration.md](configuration.md), and the user journey remains in the
[guide](user-guide.md).

This spec and the [Cortex](../../README.md) reference implementation are
released under the [Apache License, Version 2.0](../../LICENSE).
