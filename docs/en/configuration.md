# Configuration

[Français](../fr/configuration.md) | **English**

[Back to table of contents](index.md)

## Environment variables

| Variable | Role | Default |
|---|---|---|
| `CORTEX_KB_PATH` | Optional override of `kb_path` (full path) | none |
| `CORTEX_WRITE_LOCK_PATH` | Override the lock path | `<data_home>/chroma_db.write.lock` |
| `CORTEX_WRITE_LOCK_TIMEOUT_SECONDS` | Override the lock timeout | `30` |
| `CORTEX_MAX_MARKDOWN_FILE_SIZE_BYTES` | Override the Markdown size limit | `1000000` |

The user configuration lives in `%APPDATA%\Cortex\config.toml` with
`schema_version = 1`. It never contains a secret. Precedence is environment
variable > TOML file > product default. Historical environment variables remain
compatible for existing setups. The three TOML files of the next section may
start with a byte order mark.

`cortex config` shows the settings file, the documents folder and where that
folder comes from:

```powershell
cortex config
```

The folder line ends with `(from the settings file)` or
`(from the CORTEX_KB_PATH variable)`. While that variable is set, it wins:
`cortex config set --kb-path` warns that the new folder is not used until you
remove the variable. It also warns when the folder does not exist yet, and it
refuses a path that is not a full path.

A settings file that is there and cannot be read, for example because access is
refused, is treated as invalid, not as absent. A command that only reads says so
and exits with code `6`; a `cortex config` command that writes exits with `1`
(`invalid_configuration`). The `--json` reads of `cortex config` still exit with
`0`, with `present: true` and `content_hash: null`.

If the settings file is damaged, `cortex config set --kb-path` writes a new one
that keeps only this folder, and keeps the damaged bytes beside it, under a name
ending in `.invalid.bak`.

### A private copy of the settings

An application installed from the Microsoft Store can keep its own copy of the
settings under `%LOCALAPPDATA%\Packages`. That copy may differ from the one you
edit. `cortex status` then names its path, and `cortex doctor` asks you to keep
one configuration file and delete the other copy.

Schema v1 accepts the optional `chroma_path` and `index_whole_folder` keys, so
any existing v1 file stays valid. By default the lightweight configuration
stays roaming in `%APPDATA%\Cortex`, while
the index, the lock and the bulky logs live locally in `%LOCALAPPDATA%\Cortex`.

## Separate source configuration

Cortex keeps three strict TOML surfaces separate. Unknown keys fail closed, and
none of these files accepts a secret:

| File | Scope | Details |
|---|---|---|
| `%APPDATA%\Cortex\config.toml` | User-selected Markdown/PDF folder and derived indexes | This page |
| `%APPDATA%\Cortex\ingestion.toml` | Shared generations, retention, retry, lock, credential lifetime, and cadence | [Ingestion scheduling](ingestion-scheduling.md) |
| `%APPDATA%\Cortex\confluence.toml` | Confluence URL, console, declared expiry, limits, and whole-space, page or subtree selection | [Confluence writer](confluence-writer.md) |

Environment variables override the matching TOML values. The PAT is stored
interactively in Windows Credential Manager, never in a TOML file or an
environment variable. Without `confluence.toml`, interactive storage uses the
default `cortex-spike` Windows target, while page additions and collection stay
disabled until the file is created.

`confluence.toml` accepts schema v1, v2 and v3. Existing schema v1 files remain
whole-space allowlists and are never rewritten while loading. Schema v2
requires each space to declare `selection = "whole_space"` or
`selection = "pages"`; page mode may deliberately contain an empty list. Schema v3
adds `selection = "subtree"` (the listed pages and their child pages). Companion
writes it when you choose `Page and subtree`.

Programmatic updates use a dedicated mutation lock beside `confluence.toml`,
not the ingestion sync lock or the Chroma lock. The writer compares the SHA-256
of the exact bytes previously read before replacing the file. A stale hash or a
busy lock fails closed and requires the caller to reload. Each successful
update keeps the exact previous bytes in `confluence.toml.bak`.

The machine-readable Confluence surface uses the same two configuration files:

```powershell
cortex confluence pages --json
cortex confluence resolve 379465380 --json
```

`pages --json` reads only `confluence.toml`, the current local `doc`
generation, and its source health. It does not read a credential or contact
Confluence. `resolve` needs `base_url`, `auth_expires_at`, the named Windows
credential, and an authenticated Confluence REST request. Incomplete
configuration is classified as invalid input (exit code 6), rather than a
general error. A command-line usage error, such as an unknown flag, also exits
with code 6, so a machine client never mistakes it for lock contention (code
2). See the
[Confluence writer](confluence-writer.md#machine-readable-cli) for the JSON and
exit-code contracts.

## Example config.toml

```toml
schema_version = 1
kb_path = "D:\\Knowledge"
chroma_path = "C:\\Users\\me\\AppData\\Local\\Cortex\\chroma_db"
index_whole_folder = true
included_sections = ["knowledge", "projects", "notes"]
excluded_dirs = [".datacron", "_archive", "_trash", "_attachments", "zzz_Corbeille", "_inbox", "_journal"]
exclude_files = ["00_INDEX.md"]
max_markdown_file_size_bytes = 1000000
max_pdf_size_bytes = 50000000
write_lock_path = "C:\\Users\\me\\AppData\\Local\\Cortex\\chroma_db.write.lock"
write_lock_timeout_seconds = 30
```

Create the file manually or run `cortex init` (from a clone of the repository:
`python setup_config.py --init`):

```powershell
cortex init
```

`kb_path` is required for `cortex_sync` and `cortex_freshness`, with no default.
Search keeps working on the existing index when it is absent.

`chroma_path` and `write_lock_path` can be omitted to use the local data home,
or set explicitly for a specific operational need.

## Whole folder or sections

With `index_whole_folder = true`, Cortex recursively indexes all of `kb_path`
while still honoring `excluded_dirs` and `exclude_files`. This is the default of
every new configuration (`cortex setup`, the Windows installer and
`cortex config set --expect-absent`). For `cortex setup` and the installer,
`CORTEX_INDEX_MODE` can choose otherwise; `cortex config set` ignores it. `included_sections` remains in the file but is not used in this mode.

A new file also excludes `node_modules`, `venv`, `site-packages`, `__pycache__`,
`$RECYCLE.BIN` and `System Volume Information`. A file that does not set
`excluded_dirs` keeps the shorter historical list. A damaged file rebuilt by
`cortex config set` keeps sections mode, so a repair never widens the index.

An existing configuration without `index_whole_folder` keeps its historical
behavior: the absent value means `false` and enables sections.

Changing the mode relabels every indexed file at the next synchronisation, which
republishes the whole knowledge base once and removes the generation the previous
mode left behind.

To change modes safely on an existing installation, on the installer page
`Existing Cortex configuration`, select
`Reset configuration and clear the generated index`, or run:

```powershell
$env:CORTEX_KB_PATH = "D:\Knowledge"
$env:CORTEX_INDEX_MODE = "whole"
cortex setup --reset --yes
```

Reset first checks the new choices and stops the shared service, then removes
`config.toml` and what Cortex recognizes as its own in its data folder before
rebuilding the index. The `models` folder stays; the model files that Cortex
recognizes in old `models.retired*` folders are deleted. It never deletes
`kb_path`. Everything else is kept and named (`Kept (not created by Cortex)`),
except a file of yours in `models`: it is kept but not named. A link is removed
without entering it, and the reset says where its content is. An index kept
outside the data folder is not deleted: the reset names it. Reset is refused
when a documents folder is inside the Cortex data folder, when the settings do
not say where your documents are (`config.toml` missing, damaged or without a
documents folder) and that folder holds something Cortex did not create, or
while an update holds the write lock. It also refuses, before deleting anything,
when `config.toml` cannot be changed, when the data folder or the settings
folder is a link or a mounted volume, while pages are being downloaded and while
a program has the index open. Without `--reset`, an existing configuration
remains untouched. The full procedure is in
[Reinstall and reset](windows-install.md#reinstall-and-reset).

Indexable sections are defined by `included_sections` in `config.toml`. A
top-level folder absent from both the allowlist and the denylist is never
indexed automatically: `cortex_list_sections` reports it as "out of policy"
until an explicit decision. MCP validation is case-insensitive (`KNOWLEDGE`
becomes `knowledge`).

From Claude, the `cortex_list_sections` MCP tool lists all available sections.

### Add a new section

1. Put the folder directly under the documents folder (`kb_path`).
2. Run `cortex sections add NAME`.
3. Run `cortex sync` (or `cortex_sync` from Claude).

`cortex sections` lists the searched folders, the missing ones and those that are
not searched. `cortex sections add NAME --folder PATH` searches a folder that
lives elsewhere, and `cortex sections remove NAME` stops searching one without
touching its files. The last searched folder cannot be removed. The command
applies to sections mode only.

Without this opt-in, the folder stays visible as "out of policy" but is never
sent to the embedding model.

### Mount a section outside kb_path

A section is normally the folder of the same name under `kb_path`. When one
section moves to another drive or folder, mount it there with the optional
`[section_roots]` table instead of moving `kb_path` or rebuilding the index:

```toml
[section_roots]
_memory = "G:\\_DATACRON\\_memory"
```

Rules, checked when the file is loaded:

- sections mode only: the table is refused with `index_whole_folder = true`;
- every key must already be listed in `included_sections`;
- every value must be an absolute directory; it is stored normalized;
- there is no environment variable for this table, and `CORTEX_KB_PATH` does
  not change it.

Only the location on disk moves. The logical path stored in the index and used
in chunk ids stays `<section>/<path inside the section root>`, exactly as if the
section still lived under `kb_path`. A section indexed under `kb_path`, moved,
then mounted keeps every chunk: the next sync skips its unchanged files instead
of republishing them. Sync, freshness, search freshness verdicts and search
open targets all resolve through the mount.

A mounted folder that does not exist is never silently skipped: `cortex doctor`
reports one `config.section_roots.<section>` check per mount, FAIL with the
path when the folder is missing, and a sync reports `section_unavailable` with
the mount path while it preserves the indexed content.

By hand, `cortex config roots`, `cortex config set-root NAME PATH` and
`cortex config clear-root NAME` need no option. Without `--json`, `cortex config`
shows the settings and a change reads the current file itself before writing.

Two machine commands read and change the table through the same
compare-and-swap protection as `cortex config set` (exit code 0 on success, 9
for a stale hash, 2 when locked, 6 for invalid input, 1 otherwise):

```powershell
cortex config roots --json
cortex config set-root _memory "G:\_DATACRON\_memory" --json --expected-hash <hash>
cortex config clear-root _memory --json --expected-hash <hash>
```

`roots` lists every section with its resolved root, whether it is mounted and
whether the folder exists; the hash it returns is the one `set-root` and
`clear-root` expect. Their documents carry `contract_version: 1` and are
described in the [specification](spec.md#cli-contracts).

Cortex Companion shows and changes mounts too, in `Settings > Sections`
(`Mount elsewhere`, `Use the default location`). Restart the MCP clients after a
change.

## Shared server

The optional `[server]` table chooses how `cortex serve`, the command every MCP
client starts, runs:

```toml
[server]
mode = "shared"
idle_timeout_seconds = 900
```

| Key | Values | Default | Effect |
|---|---|---|---|
| `mode` | `"per-client"`, `"shared"` | `"per-client"` | `per-client`: each MCP client starts its own complete server, as before. `shared`: `cortex serve` becomes a light relay to one daemon per user that hosts every session. |
| `idle_timeout_seconds` | integer, 0 or more | `900` | The daemon stops after this many seconds without an open session; `0` keeps it running. |

Any other key in the table is refused. The table is written only when it departs
from the defaults, so a file that never opted in stays readable by an older
Cortex. No environment variable changes it in an existing file; `CORTEX_SERVER_MODE`
(`shared` or `per-client`) only chooses the mode while no settings file exists.

Two machine commands read and change it through the same compare-and-swap
protection and exit codes as `cortex config set-root`:

```powershell
cortex config server --json
cortex config set-server-mode shared --json --expected-hash <hash>
```

`server` returns the hash that `set-server-mode` expects. A new mode applies to
the MCP sessions started afterwards; sessions already open keep the mode they
started with. The documents are described in the
[specification](spec.md#cli-contracts), and the shared mode itself in the
[architecture](architecture.md#per-client-or-shared-server).

## Team profiles (`cortex profile`)

Teams can share non-secret configuration templates (`cortex-profile.toml`)
across Build and Run teams or silent workstation rollouts without committing
local folder paths, PAT secrets, or personal token expiry timestamps:

```powershell
cortex profile validate team-profile.toml --json
cortex profile export --output team-profile.toml --name "Runbooks"
cortex profile apply team-profile.toml --dry-run --json
cortex profile apply team-profile.toml
```

A `schema_version = 1` profile may include `[knowledge_base]`
(`index_whole_folder`, `included_sections`, `excluded_dirs`, `exclude_files`),
`[server]` (`mode`, `idle_timeout_seconds`), and `[confluence]` (`base_url`,
`credential_target`, `[[confluence.spaces]]`). Machine paths (`kb_path`,
`chroma_path`, `section_roots`, `console_path`) and credentials/expiry fields
(`pat`, `token`, `auth_expires_at`) are rejected strictly. A profile that lists
`included_sections` without `index_whole_folder` selects sections mode, and both
the dry run and the apply say so. Applying a profile
preserves local paths, `[section_roots]` mounts (failing closed on conflict),
and personal Confluence expiry dates, merging spaces by `space_key` unless
`--replace-spaces` is passed.

A profile that would change an existing Confluence `base_url` or
`credential_target` is refused (nothing is written), because
redirecting a configured connection could send the stored token to another
server. Review the change, then pass `--allow-connection-change` to accept it.
The flag is also required when a profile sets a first `base_url` while a
credential is already stored at the target that would be used (the stored token
would follow the new server), or sets a `credential_target` whose credential
exists but was not written by Cortex (a foreign secret would be read and sent).
If the stored credential cannot be inspected, the profile is refused too. On a
machine with no stored credential, first-time values are applied without the
flag; on non-Windows systems, where there is no credential vault to inspect,
only the overwrite rule applies. Add `--include-connection-changes` to the `--json` report to
get a `connection_changes` object that lists the old and new values; it is
omitted by default.

```powershell
cortex profile apply team-profile.toml --dry-run --json --include-connection-changes
cortex profile apply team-profile.toml --allow-connection-change
```

## Index contracts (not user-editable)

Index contracts stay centralized in `config.py` and are not user-editable:

```python
COLLECTION_NAME = "cortex"
EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
EMBEDDING_POOLING = "mean"
CHUNK_SIZE = 512
CHUNK_OVERLAP = 64
CHUNKING_CONTRACT_VERSION = "v4"
METADATA_SCHEMA_VERSION = 2
LEXICAL_INDEX_CONTRACT_VERSION = "v3"
SEARCH_TOP_K_MIN = 1
SEARCH_TOP_K_MAX = 10
SEARCH_HYBRID_CANDIDATES = 40
SEARCH_RERANK_CANDIDATES = 20
INGESTION_DOCUMENT_SOURCE_KIND = "doc"
INGESTION_DOCUMENT_SECTION = "sources"
```

`CHUNK_SIZE` is sized to stay under the MiniLM model's 128-token limit with a
safety margin. See "Why 512 characters per chunk?" in the
[architecture](architecture.md).

## Migrating the old index

If `chroma_db` still exists next to the code and the data home target does not,
Cortex asks you to move it. Run `cortex register --migrate-data` (from a clone:
`python setup_config.py --migrate-data`):

```powershell
cortex register --migrate-data
```

The move uses an atomic rename and never creates a silent copy. If source and
target are on different volumes, Cortex refuses the copy fallback: close all
clients, move the folder manually, or temporarily set `chroma_path` to the
source volume. If the old and new index exist simultaneously, Cortex refuses to
choose or merge them. The fingerprint is contained in the moved folder; the
write lock uses the data home by default, while an existing explicit override is
strictly respected. To roll back, close the clients and move the folder back the
other way.
