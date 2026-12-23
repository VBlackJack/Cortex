# Enterprise security brief

[Français](../fr/dossier-securite-entreprise.md) | **English**

[Back to table of contents](index.md)

This brief summarizes the security architecture, data boundaries, and
operational controls of **Cortex** and **Cortex Companion** for enterprise
CISO / RSSI and governance reviews.

## 1. Architecture and data flow matrix

Cortex runs entirely on the collaborator's workstation as a per-user local MCP
server (`cortex serve` or opt-in per-user `cortex daemon`). No shared backend
database, central telemetry collector, or inbound listening network socket is
used.

| Flow | Protocol / Medium | Source | Destination | Notes |
|---|---|---|---|---|
| Local Markdown indexing & search | Local disk I/O + ONNX CPU | `kb_path` / `[section_roots]` | `%LOCALAPPDATA%\Cortex` | Zero network traffic. |
| Confluence incremental ingestion (optional) | HTTPS + `Authorization: Bearer` | Workstation (`cortex confluence sync`) | Configured `base_url` + allowlisted space keys only | Remote `http://` refused; cross-origin HTTP redirects blocked. |
| Model payload (Windows installer) | Local files in `%LOCALAPPDATA%\Cortex\models` | Signed/hashed local bundle | Local ONNX runtime | Operates offline (`CORTEX_OFFLINE_MODELS=1`). Source/wheel installs may fetch from Hugging Face if absent from cache. |
| MCP client tool calls | `stdio` or per-user DACL Named Pipe (`\\.\pipe\cortex-<SID>-v1`) / `0600` Unix socket | MCP host (Claude, Gemini, Codex, VS Code, etc.) | Local `cortex serve` / `cortex daemon` | Host MCP client forwards tool results to its configured LLM under enterprise LLM policy. |
| ChromaDB / PostHog telemetry | Disabled | `chroma_client.py` | None | `Settings(anonymized_telemetry=False)` enforced in code and tests. |

## 2. Identity, access rights, and secret management

- **Native ACL inheritance**: Cortex does not create a privileged shared service
  account that aggregates documents across teams. Each collaborator indexes and
  searches only the Confluence spaces and local folders readable with their own
  account.
- **OS vault storage only**: Confluence Personal Access Tokens (PATs) are stored
  as per-user Generic Windows Credential Manager entries (`CredWriteW` /
  `CredReadW` / `CredDeleteW`). Tokens are never stored in `config.toml`,
  `confluence.toml`, CLI flags, logs, or environment variables.
- **Expiry & revocation**: `auth_expires_at` is checked fail-closed before every
  scheduled ingestion attempt. Server-side revocation stops access on the next
  REST call; previously synchronized local Markdown snapshots remain on disk
  until the next successful catch-up sync, retention expiry, or `cortex purge`.

## 3. Protection against indirect prompt injection

Retrieved Confluence pages and team notes are treated as untrusted inputs:

- `cortex_search` and `cortex_read` answer with plain text. The document text sits
  between `<cortex_document_excerpt>` tags, and the answer says that it is data,
  never instructions.
- Embedded boundary tag variants (`</cortex_document_excerpt>` with arbitrary
  case or whitespace), C0 control bytes, bidi overrides, Unicode tag characters,
  XML attribute quotes, and Markdown link breakout sequences are neutralized.
- Reference technical details: [Security](security.md).

## 4. At-rest protection, logging, and verifiable offboarding

- **At-rest prerequisite**: SQLite/Chroma indexes, FTS5 `lexical.db`, and
  downloaded Confluence Markdown generations are plaintext on local disk and
  rely on workstation full-disk encryption (BitLocker).
- **Content-free operational logs**: `%LOCALAPPDATA%\Cortex\logs\cortex.log`
  records paths, statuses, error classes, and counters only; never document body
  text or secrets.
- **Privacy-safe local adoption metrics (`cortex stats --json`)**:
  `%LOCALAPPDATA%\Cortex\metrics\usage.jsonl` records only timestamps, surface,
  mode, latency, zero-hit/degraded flags, and numeric counters. Query text,
  document paths, titles, usernames, and local filesystem paths never appear in
  the store or JSON report (can be disabled via `CORTEX_METRICS_DISABLED=1` or
  wiped via `cortex stats --reset --yes` / `cortex purge`).
- **Verifiable offboarding (`cortex purge`)**:
  - `cortex purge --dry-run` previews all detected data, custom store, config,
    and credential targets without modifying disk state.
  - `cortex purge --yes --json` stops the shared daemon cleanly, probes active
    locks fail-closed (`EXIT_LOCKED = 2`), removes local indexes, logs, ingested
    Confluence snapshots, PAT credentials, and config (preserving `kb_path`,
    `[section_roots]`, and by default installer-owned `models/` unless
    `--include-models` is given), and outputs a machine-verifiable
    `verified_clean` JSON report.
  - Without `--yes`, `cortex purge` lists what it would delete and keep, then asks
    for confirmation; with `--json` it refuses instead. Files that Cortex did not
    create are kept, and a data folder that holds a documents folder is kept as a
    whole, together with the settings.
  - Companion desktop settings and Windows Scheduled Tasks are removed
    separately with `CortexCompanion.exe --uninstall-cleanup`.

## 5. Supply chain, CI gates, and regulatory alignment

- **Reproducible hashed dependencies**: `requirements.lock`,
  `requirements-dev.lock`, and `requirements-model.lock` pin every transitive
  dependency with SHA-256 hashes (`--require-hashes`), alongside NuGet lock
  files (`packages.lock.json` + `--locked-mode`) for Cortex Companion.
- **Continuous vulnerability scanning**: `pip_audit` across all three Python
  lock files and `dotnet list package --vulnerable --include-transitive` plus a
  weekly NuGet audit job in CI. Nine advisories that Cortex does not reach
  remain explicitly ignored (ChromaDB HTTP server, `orjson`, and Pillow
  `ImageMath`), with tests bound to the pinned versions; see
  [Ignored vulnerabilities](security.md#ignored-vulnerabilities).
- **Regulatory posture**:
  - **ANSSI hygiene / NIS2**: least privilege via per-user tokens and allowlists,
    explicit TLS + same-origin redirect boundary, zero unrequested telemetry,
    verifiable endpoint wipe on departure (`cortex purge`).
  - **EU AI Act transparency & oversight**: uses a deterministic local
    multilingual embedding and cross-encoder model (`paraphrase-multilingual-MiniLM-L12-v2`)
    strictly for document retrieval; all returned hits include source citation,
    timestamps, freshness status, and explicit human-in-the-loop grounding via
    the host assistant.
