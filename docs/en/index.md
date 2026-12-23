# Cortex documentation

[Français](../fr/index.md) | **English**

Cortex is an MCP (Model Context Protocol) server that exposes hybrid search
over a local knowledge base and current generated document generations. It lets
Claude, Codex and Gemini query internal documentation without wasting their
context window.

## Mental model

Cortex is the librarian of your knowledge base: it has read everything and
retrieves the right passages even when the question is phrased differently from
the source text. Search combines meaning and exact words, in
French and in English. The meaning comes from the multilingual ONNX model
`paraphrase-multilingual-MiniLM-L12-v2`.

The vector index (ChromaDB), lexical index (SQLite FTS5), and Cortex processing
stay on your machine. The optional Confluence writer only downloads explicitly
allowlisted spaces. Cortex does not upload knowledge-base content; the MCP
client may still pass requested chunks to its model under its own policy.

## Table of contents

- [Windows installation](windows-install.md): one Python-free installer for
  Cortex, Companion, and the models, plus silent deployment. The recommended
  path for end users.
- [Standalone distribution](distribution.md): portable executable folders,
  local PyInstaller builds and release artifacts.
- [Setup](setup.md): prerequisites, editable development install from a clone,
  connecting MCP clients (Claude, Codex, Gemini).
- [User guide](user-guide.md): commands, updates, search, the five MCP tools,
  the doctor, logs.
- [FAQ](faq.md): connect an AI tool, documents up to date, failed update, search
  that finds nothing, local data.
- [Release notes](release-notes.md): user-visible changes by version and the
  published-history notice.
- [Configuration](configuration.md): `config.toml`, environment variables,
  sections, data home, index migration.
- [Ingestion scheduling](ingestion-scheduling.md): source health, catch-up,
  retries, and Windows Task Scheduler.
- [Metadata v2 migration](metadata-v2-migration.md): storage contract,
  one-pass rechunk, measured backup and restore.
- [Reproducible install](reproducible-install.md): `requirements.lock`,
  `pip install --require-hashes`, regenerating the lock.
- [Public specification](spec.md): MCP surface, index contracts, data,
  distribution, and limits.
- [Architecture](architecture.md): end-to-end behavior and technical choices.
- [Security](security.md): local runtime, telemetry disabled, bounded
  logs, single-writer writes, prompt-injection framing, and `cortex purge`.
- [Enterprise security brief](enterprise-security-brief.md): CISO/RSSI summary
  of data flows, ACL inheritance, verifiable offboarding, and compliance posture.
- [Confluence writer](confluence-writer.md): allowlisted REST ingestion,
  interactive PAT storage, conversion, and scheduling.

- [Retrieval validation](retrieval-validation.md): desktop JSON contract, isolated
  relevance and performance evaluation, exact paired-commit checks.

## At a glance

| Item | Value |
|---|---|
| Type | Local MCP server (FastMCP) |
| Search | Hybrid vector + lexical, FR and EN |
| Index | ChromaDB + SQLite FTS5 in `%LOCALAPPDATA%\Cortex` |
| Runtime | Standalone executable (CPython 3.13 inside), or Python 3.11 to 3.13 |
| Clients | Claude Desktop/Code, Codex, Gemini, Antigravity, LM Studio, Cursor, Windsurf, VS Code |
| License | Apache 2.0 |
