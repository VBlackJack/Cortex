# Setup

[Français](../fr/setup.md) | **English**

[Back to table of contents](index.md)

## Prerequisites

| Tool | Minimum version |
|---|---|
| Runtime | Standalone Cortex executable, or Python 3.11 to 3.13 |
| Client | Claude Desktop/Code, Codex, Gemini, Antigravity, LM Studio, Cursor, Windsurf or VS Code |
| Disk space | ~500 MB (model + index) |

End users install Cortex with `Cortex-Setup.exe` on Windows (see
[Windows installation](windows-install.md)) or with a standalone archive on any
platform (see [Standalone distribution](distribution.md)). The editable pip
path below is for developing Cortex from a source checkout; it is not the
supported end-user installation.

## Development install from a clone

```powershell
# From the folder where you cloned Cortex
python -m pip install -e .
cortex setup
```

Running `cortex setup` initializes `%APPDATA%\Cortex\config.toml` without
overwriting an existing configuration, registers the MCP clients, then builds
the index. Restart the registered clients after setup.

## Install as a user tool

To verify an editable installation and check client configuration:

```powershell
python -m pip install -e .
cortex doctor
```

`sync.bat` serves development from a source checkout and indexes the folder
section by section without the Confluence documents; `cortex sync` covers both.
For a hash-locked install (byte-for-byte identical dependency chains), see
[Reproducible install](reproducible-install.md).

### One-command setup

Once the package is installed, `cortex setup` chains the three steps in a single
call: initialize the config, register the MCP clients, then build the index. An
indexing failure is reported as deferred and does not undo client registration.

```powershell
# Config + index + registration of every detected client
cortex setup

# Non-interactive (no prompts; --kb-path or CORTEX_KB_PATH creates the config)
cortex setup --yes --kb-path "D:\Documents"

# Skip building the index (useful on a RAM-constrained machine)
cortex setup --no-index

# Reset config and generated index, then set up. A reset does not keep the
# present folder by itself: give it again
cortex setup --reset --yes --kb-path "D:\Documents"

# Target specific clients
cortex setup --clients claude-desktop,codex
```

A reset never deletes your documents. What else it keeps:
[Reinstall and reset](windows-install.md#reinstall-and-reset).

Setup asks for the folder first, then for the clients, then whether to build the
index. The folder must exist; setup records its full path. A whole drive or your whole user profile asks for a
confirmation (`--yes` only warns). A new configuration indexes the whole folder,
whatever its subfolders are called. When a configuration already exists,
`--kb-path` is not applied: setup says which folder stays in use and how to
change it. It also warns when `CORTEX_KB_PATH` differs from that folder, since
the variable wins for every program that sees it. A valid file that names no
folder receives the one given. If the file cannot be read, `setup --kb-path` stops
with the repair commands (exit 1); without `--kb-path`, it connects the AI tools
and ends with `[WARN]`.

Before indexing, setup prints how many Markdown and PDF documents it found. An
empty folder is a success: add documents, then run `cortex sync`. Files that
cannot be read are counted and the first five named; an index that could not be
built ends with `[FAIL]` and exit code 1. A model that is not available yet or a
locked index only defers indexing.

`--clients` accepts `all` (default), `none`, `registered` (only the clients that
already have a Cortex entry), or a list of names. The index is built in a single
process (higher RAM peak than section-by-section `sync.bat`); `--no-index` lets
you run `sync.bat` separately afterwards.

With `all`, `registered` or no list, a client file that cannot be parsed, or a
different Claude Code entry, is reported as `SKIP` with the command to run after
the repair, and the other clients are registered. With explicit names, one
unreadable file aborts the operation before any write. `cortex register` without
named clients skips a client that is too slow or cannot be written, and leaves no
backup.

### Optional ingestion sources

`cortex setup` configures the user-selected document folder and MCP clients. It
does not create a Confluence allowlist, store a PAT, or register a Windows Task
Scheduler task. On Windows, Companion guides allowlist creation from
`My sources`. Configure those explicit operator-owned surfaces separately:

- [Ingestion scheduling](ingestion-scheduling.md) for cadence, retries, health,
  and the ingestion data root.
- [Confluence writer](confluence-writer.md) for the space allowlist, Credential
  Manager entry, and conversion console.

When this command runs from the standalone executable, it registers that
executable with `serve` as the MCP argument. When it runs from a pip or source
installation, it preserves the Python plus `server.py` entry.

The installer passes `CORTEX_INDEX_MODE=whole` while creating a new
configuration. Advanced mode uses `CORTEX_INDEX_MODE=sections` and
`CORTEX_INDEX_SECTIONS=knowledge,projects,notes`; Cortex then creates those
subfolders. These onboarding variables never replace a choice already stored
in `config.toml`.

## Connect Claude, Codex and Gemini

`setup_config.py` detects installed clients, prints a summary, then registers
the `cortex` MCP server. Each modified file gets a timestamped backup and is
replaced atomically; other settings and MCP servers are preserved, as are the
keys you added to the Cortex entry (`env`, `timeout`, `disabled`...). The Codex
entry gets `startup_timeout_sec = 60` when it has no value of its own. A TOML
file with a byte order mark is accepted.

A JSON settings file that holds comments is never edited. VS Code and Gemini are
read with their comments: `cortex register` prints the entry to add by hand, or,
when there is already a `cortex` entry, the `command` and `args` to replace. For
another tool, `cortex register` and `cortex check` report that the file is not
valid JSON, because that tool cannot read it either. `cortex unregister` asks you
to remove the entry by hand. `cortex unregister`
removes the Claude Code entry directly and reports any failure other than "not
found"; in Codex, it also removes the `[mcp_servers.cortex.*]` sub-tables.

| Client | User configuration | Cortex entry |
|---|---|---|
| Claude Desktop | `%APPDATA%\Claude\claude_desktop_config.json` | `mcpServers.cortex` |
| Claude Code | Managed by `claude mcp add --scope user` | never written directly by Cortex |
| Codex CLI and IDE extension | `~/.codex/config.toml` | `[mcp_servers.cortex]` |
| Gemini CLI and Gemini Code Assist (VS Code agent mode) | `~/.gemini/settings.json` | `mcpServers.cortex` |
| Antigravity | `~/.gemini/config/mcp_config.json` | `mcpServers.cortex` |
| LM Studio | `~/.lmstudio/mcp.json` | `mcpServers.cortex` |
| Cursor | `%USERPROFILE%\.cursor\mcp.json` | `mcpServers.cortex` |
| Windsurf | `%USERPROFILE%\.codeium\windsurf\mcp_config.json` | `mcpServers.cortex` |
| VS Code | `%APPDATA%\Code\User\mcp.json` | `servers.cortex` (with `type: stdio`) |

Registration is done at user scope for all nine clients. Antigravity, LM Studio,
Cursor and Windsurf use the same `mcpServers` key as Claude; VS Code uses the
`servers` key with a `type: stdio` field (VS Code's native MCP format).
Antigravity is detected through its live profile directory
(`~/.gemini/antigravity`), so a Gemini CLI installation alone is never
registered as Antigravity.

These locations and formats follow the official documentation for
[Claude Code](https://docs.anthropic.com/en/docs/claude-code/mcp),
[Codex](https://developers.openai.com/codex/mcp/),
[Gemini CLI](https://google-gemini.github.io/gemini-cli/docs/tools/mcp-server.html)
and [Gemini Code Assist](https://docs.cloud.google.com/gemini/docs/codeassist/use-agentic-chat-pair-programmer).

```powershell
# All detected clients (default behavior)
python setup_config.py

# All known targets; missing clients are reported as SKIP
python setup_config.py --clients all

# Explicit selection
python setup_config.py --clients claude-desktop,codex,gemini

# Only the clients that already have a Cortex entry
cortex register --clients registered

# Validation without writing: entry, server command and arguments
python setup_config.py --check --clients all

# Non-interactive (no prompts): register detected clients
python setup_config.py --yes --clients all

# Machine-readable registration from an installed binary (also used by Companion)
cortex register --yes --clients all --json
```

`cortex init`, `cortex register`, `cortex unregister` and `cortex check` each
accept their own options only (`--help` lists them); a flag of another command
is refused with exit code 6. `python setup_config.py` keeps every flag.
`cortex init` asks for the folder, so without a terminal it needs
`CORTEX_KB_PATH`; a folder that does not exist is refused and nothing is
written. On Windows, client files under the user profile are looked for in
`USERPROFILE` first, then `HOME`.

In Cortex Companion, open `Settings` > `AI tools` and click `Check` (or
`Check again`) to see which applications are connected. If `Connect my AI tools`
is shown, click it.

The `--yes` mode asks no questions: it never prompts for a path (`--init --yes`
then requires `CORTEX_KB_PATH`) and never moves an existing index (migration
stays explicit via `--migrate-data`).

Each client launches its own server process: `cortex serve` for a standalone
installation, or `python server.py` for a source/pip installation. Concurrent
reads are safe. All writes to the index are serialized across processes by the
Cortex write lock, already tested under multi-process conditions (see
[Security](security.md)).

## Post-install validation

```powershell
python setup_config.py --check
```

Checks: runtime dependencies, user configuration, single index location or
migration required, `cortex` entry presence for each selected client, and stored
server command/arguments. The output is qualified per client with `[OK]`,
`[SKIP not installed]` or `[FAIL]`.

For a full support diagnostic, then run the
[doctor](user-guide.md#cortex-doctor). `cortex doctor` starts with the problems
and warnings, each with what to type or do. `cortex doctor --all` adds the
complete list of checks, including the sign-ins that only you can verify.

## Tests

```powershell
python -m pytest tests/ -v
```

The unit tests (`tests/test_chunker.py`) always run. The integration tests
(`tests/test_search.py`) are automatically skipped if the resolved `chroma_path`
does not exist yet.

### Local quality gate

```powershell
python -m pip install -e ".[dev]"
python -m pre_commit run --all-files
```

Every commit runs Ruff, mypy in strict mode and the full pytest suite. CI replays
these same hooks, with no parallel quality configuration.
