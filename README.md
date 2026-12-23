# Cortex - RAG MCP for a knowledge base

<!-- mcp-name: io.github.VBlackJack/cortex -->

**English** | [Français](https://github.com/VBlackJack/Cortex/blob/main/README.fr.md)

Cortex is an MCP (Model Context Protocol) server that exposes semantic search
over a local knowledge base. It lets Claude, Codex and Gemini find the right
passage in your documents without wasting their context window. Search is bilingual hybrid by default (combining semantic meaning and
exact lexical matching), in French and in English. Cortex processes
and indexes the knowledge base locally without sending its content; the MCP
client may still pass requested chunks to its model under its own policy.
The optional Confluence writer only downloads explicitly allowlisted spaces;
the generated Markdown, vector index, and lexical index remain local.

Companion offers a guided home screen, operation history, **My sources** (local
documents and Confluence pages or spaces, added from one link) and a single
`Update my documents` action; Confluence collection is followed by indexing.
Search uses bilingual hybrid retrieval (vector + FTS5 lexical RRF) by default
across CLI, MCP, and the shared daemon; callers can explicitly select `vector`
or `rerank`. Use the combined installer to keep Cortex and Companion compatible.
See the [Confluence contracts](https://github.com/VBlackJack/Cortex/blob/main/docs/en/confluence-writer.md)
and the [release notes](https://github.com/VBlackJack/Cortex/blob/main/docs/en/release-notes.md)
for per-release changes.

## Installation

### Windows, no Python (recommended)

The simplest path: one installer for Cortex, Cortex Companion, the windowless
Confluence converter, and the offline models. No separate Python or .NET
runtime is required.

1. Download `Cortex-Setup.exe` and `SHA256SUMS` from the
   [latest release](https://github.com/VBlackJack/Cortex/releases/latest).
2. Before running the unsigned installer, calculate its digest with
   `Get-FileHash .\Cortex-Setup.exe -Algorithm SHA256` in PowerShell and verify
   that it exactly matches the `Cortex-Setup.exe` line in `SHA256SUMS`.
3. Double-click only after that check. If SmartScreen still warns, select
   `More info`, then `Run anyway`.
4. Choose the folder that holds your documents, keep `Index everything in this
   folder`, and finish. Cortex Companion opens when installation completes.
   Indexing only starts when you request synchronization in Companion.
5. In Companion, open `Settings` and verify the knowledge-base folder. The
   Cortex executable installed with Companion is detected automatically.
6. Drop your documents in that folder, click `Update my documents` on `Home` (or
   open `Synchronization` and select `Synchronize local documents`).
7. Restart your AI application: Cortex shows up there as an MCP server.

Companion then lets you synchronize, schedule, diagnose, and configure Cortex
without a terminal. Details, silent mode and reinstall:
[Windows install](https://github.com/VBlackJack/Cortex/blob/main/docs/en/windows-install.md).

### Standalone archives (Windows x64, macOS Apple Silicon, Linux x64)

Every release also ships one ZIP archive per platform. It unpacks to a `cortex/`
folder holding the `cortex` or `cortex.exe` executable (MCP server + CLI, no
Python), its runtime, and the licenses for every embedded dependency; keep the
folder whole. See [Standalone distribution](https://github.com/VBlackJack/Cortex/blob/main/docs/en/distribution.md).

### From PyPI (Python, advanced)

```powershell
py -m pip install --upgrade cortex-local-rag
cortex setup
```

This path installs the CLI and MCP server, but not Cortex Companion. The model
is downloaded on first use if its cache is empty.

### From source (development)

```powershell
py -m pip install -e .
cortex setup
```

`sync.bat` and editable installs (`py -m pip install -e .`) are the
development path for a source checkout, not a supported end-user installation.
To use Cortex on a workstation, install `Cortex-Setup.exe` or a standalone
archive instead. Details: [Setup](https://github.com/VBlackJack/Cortex/blob/main/docs/en/setup.md).

## How it works

```
Documents folder (.md, .pdf)       Optional Confluence writer (REST)
      |                                      |
      |                              current Markdown generation
      +------------------+-------------------+
                         |
                         v
  cortex sync           <- Split, hash, vectorize, update FTS5
                         |
                         v
  %LOCALAPPDATA%\Cortex\  <- ChromaDB + lexical.db
      |
      v
  cortex serve          <- MCP server (FastMCP)
      |
      v
  MCP clients           <- Claude / Codex / Gemini / Antigravity / LM Studio / Cursor / Windsurf / VS Code
```

The embedding model is the multilingual ONNX
`paraphrase-multilingual-MiniLM-L12-v2`. The Windows installer bundles it; a
source installation or standalone binary downloads it when the local cache is
empty.

## Two indexing modes

- **Whole folder** (default): anything you place in the chosen folder, at the
  root or in any subfolder, becomes searchable. Nothing to configure.
- **Sections** (advanced): limits indexing to named subfolders you can search
  separately (defaults `knowledge`, `projects`, `notes`).

These modes govern the user-selected document folder. Generated ingestion
documents are indexed separately from the current published generation with
`source_kind=doc` and section `sources`.

Details: [Configuration](https://github.com/VBlackJack/Cortex/blob/main/docs/en/configuration.md).

## The `cortex` command

The installed package exposes a single command:

| Subcommand | Purpose |
|---|---|
| `cortex setup` | Config + index + client registration in one go (`--kb-path`, `--yes`, `--no-index`, `--reset`). |
| `cortex serve` | Runs the MCP server (used by clients). |
| `cortex sync` | Incremental index synchronization. |
| `cortex status` | Says whether the index is up to date and, if not, what changed (`--json`; writes nothing). |
| `cortex search` | Searches the index from the console (debugging aid). |
| `cortex sections` | Lists, adds or removes the folders that are searched. |
| `cortex ingestion` | Shows source health and whether catch-up is due. |
| `cortex confluence` | Stores the access token and its expiry date, or runs the allowlisted writer. |
| `cortex config` | Shows or changes the settings; with `--json`, the atomic contract used by Companion. |
| `cortex daemon` | Runs, inspects or stops the shared per-user server used when `[server] mode = "shared"` (configuration default `per-client`; the Windows installer selects `shared`). |
| `cortex bundle` | Describes or verifies an encrypted portable archive. |
| `cortex doctor` | Installation diagnostics (read-only). |
| `cortex profile` | Validates, exports, or applies non-secret team configuration profiles. |
| `cortex purge` | Verifiable removal of local Cortex indexes, snapshots, logs, config, and credentials. |
| `cortex stats` | Displays local anonymized search and sync adoption metrics (`--days`, `--all`, `--json`, `--reset`). |
| `cortex register` / `cortex unregister` | Adds or removes Cortex from MCP clients. |
| `cortex init` | Creates the single per-user configuration. |
| `cortex check` | Verifies the installation. |

`cortex --help` describes every subcommand and `cortex <command> --help` describes
its options. A prompt-free installation scripts as:

```powershell
cortex setup --yes --kb-path "D:\Documents\Knowledge"
```

## Exposed MCP tools

| Tool | Description |
|---|---|
| `cortex_search` | Bilingual hybrid search (`vector` + lexical RRF) by default; optional `retrieval_mode` (`hybrid`, `vector`, `rerank`). Parameters: `query`, `section`, `top_k` (1-10), source/author filters, and occurred/updated date ranges. |
| `cortex_sync` | Triggers an incremental sync of the selected folder and, on a full sync, the current published document generation. |
| `cortex_read` | Reads an indexed document, or the rest of it, part by part. Parameters: `path`, `part`, `source_kind`, `max_chars`. |
| `cortex_list_sections` | Lists included sections and "out of policy" folders. |
| `cortex_freshness` | Read-only vault and ingestion freshness summary. Parameters: `section` (optional), `include_entries` (`false` by default). |

## Documentation

- [Table of contents](https://github.com/VBlackJack/Cortex/blob/main/docs/en/index.md)
- [Windows install](https://github.com/VBlackJack/Cortex/blob/main/docs/en/windows-install.md): unified Cortex + Companion +
  Confluence converter + models installer, corpus choice, silent mode,
  reinstall.
- [Standalone distribution](https://github.com/VBlackJack/Cortex/blob/main/docs/en/distribution.md): per-platform archives and reproducible builds.
- [Install from source](https://github.com/VBlackJack/Cortex/blob/main/docs/en/setup.md): prerequisites, MCP clients.
- [User guide](https://github.com/VBlackJack/Cortex/blob/main/docs/en/user-guide.md): sync, search, tools, doctor, logs.
- [FAQ](https://github.com/VBlackJack/Cortex/blob/main/docs/en/faq.md): installation, local data, sync, and diagnostics.
- [Release notes](https://github.com/VBlackJack/Cortex/blob/main/docs/en/release-notes.md): user-visible changes by version and
  the published-history notice.
- [Technical changelog](https://github.com/VBlackJack/Cortex/blob/main/CHANGELOG.md): complete changes by version.
- [Configuration](https://github.com/VBlackJack/Cortex/blob/main/docs/en/configuration.md): `config.toml`, indexing modes,
  sections, data home, migration.
- [Ingestion scheduling](https://github.com/VBlackJack/Cortex/blob/main/docs/en/ingestion-scheduling.md): source health,
  catch-up, retries, and Task Scheduler.
- [Metadata v2 migration](https://github.com/VBlackJack/Cortex/blob/main/docs/en/metadata-v2-migration.md): structured search
  metadata, backup, migration, and restore.
- [Confluence writer](https://github.com/VBlackJack/Cortex/blob/main/docs/en/confluence-writer.md): allowlisted REST ingestion,
  Windows Credential Manager, conversion, and atomic generations.
- [Reproducible install](https://github.com/VBlackJack/Cortex/blob/main/docs/en/reproducible-install.md): `requirements.lock`,
  `--require-hashes`, regenerating the lock.
- [Public specification](https://github.com/VBlackJack/Cortex/blob/main/docs/en/spec.md): MCP surface, index contracts, data,
  distribution, and limits.
- [Architecture](https://github.com/VBlackJack/Cortex/blob/main/docs/en/architecture.md): end-to-end and technical choices.
- [Security](https://github.com/VBlackJack/Cortex/blob/main/docs/en/security.md): local runtime, telemetry off,
  single-writer.

## Prerequisites

| Path | Requirements |
|---|---|
| Windows installer | No separate Python or .NET runtime. At least ~500 MB of space (applications, model + index). |
| Standalone archive | No Python. ~500 MB of space (model + index). |
| From source | Python 3.11 to 3.13. ~500 MB of space. |
| Client | Claude Desktop/Code, Codex, Gemini, Antigravity, LM Studio, Cursor, Windsurf or VS Code (MCP support). |

## License

Apache 2.0. See [LICENSE](https://github.com/VBlackJack/Cortex/blob/main/LICENSE).

## Retrieval validation

See [the validation guide](https://github.com/VBlackJack/Cortex/blob/main/docs/en/retrieval-validation.md) for the desktop JSON search contract, the isolated FR/EN relevance corpus, performance measurements and exact paired-commit checks.
