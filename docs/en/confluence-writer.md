---
verified: 2026-09-01
tested_on: "CortexCompanion 2026.0901.05 / Windows / .NET 10"
---

<!--
Copyright 2026 Julien Bombled

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
-->

# Confluence writer

[Français](../fr/writer-confluence.md) | **English**

[Back to table of contents](index.md)

The Confluence writer enumerates an explicit space allowlist through REST v1,
downloads only new or updated pages, and runs one or more sequential
ConfluenceRAGBuilder console jobs per generation. Each job stays within the
page-count and serialized-byte limits read from the frozen schema. The common
ingestion engine owns locking, retry, atomic generations, carry-forward,
tombstones, retention, and health state.

## Source management in Companion (2026.0906.02)

Paired version 2026.0906.02 provides visible **My sources** cards, a prefilled
selection editor, confirmed page/space removal and browser links to originals.
Removal only changes Cortex tracking; search reflects it after successful
collection and indexing.

Removing the final source explicitly writes `spaces = []` in a schema v2 or v3
configuration. This intentional empty allowlist permits an empty publication
with tombstones for prior documents. An absent `spaces` key remains incomplete
configuration and collection is refused. With the explicit empty list, no token
is read and no request is sent, and `base_url`, `auth_expires_at` and
`console_path` are not required: the empty publication succeeds even when the
token has expired or was deleted. Publication safeguards still apply. Both
updated components are required;
this capability is absent from the installed 2026.0906.01 release.


## Configuration

The optional writer file is `%APPDATA%\Cortex\confluence.toml`. Environment
variables prefixed with `CORTEX_CONFLUENCE_` override TOML, and TOML overrides
safe defaults. No space is enabled by default.

### Guided initialization with Companion

When the file does not exist, open `My sources` in Companion:

1. Select `Add Confluence pages` (`Add pages` when a source already exists), then
   paste the full URL of a page in `Confluence link`.
2. Choose the `Type of documents`. The secure default is `Work - confidential`
   (`pro-confidentiel` in the file).
3. Select `View the documents to add`. If Companion then asks for the space key
   (`viewpage.action` URLs and short links do not contain it), enter it and select
   `View the documents to add` again. If Companion asks for the access token expiry
   date, choose it, enter the token if it is not saved yet, then select
   `Save and continue`.
4. Companion measures page-only, subtree, and whole-space scope before asking for
   confirmation. When descendants exist, `Page and subtree` is the recommended and
   preselected choice.

The Windows installer includes the console converter under
`%LOCALAPPDATA%\Programs\Cortex\Converters`. Companion discovers it, verifies
its `--probe` contract, and writes the path automatically. Manual selection is
kept inside collapsed developer options. A WPF application or incompatible
binary is rejected before the path is saved.

Companion preserves an instance context such as `/wiki` and writes the source,
under `confluence/<SPACE_KEY>`, only after you confirm the scope. All three choices display their page count and an
estimated storage cost before any write. Creation takes the mutation lock,
verifies that the file is still absent, validates the rendered result, and
replaces it atomically. The PAT never enters this file; it remains in Windows
Credential Manager for the current account.

The manual TOML below remains available for advanced configurations and
non-Windows environments.

On a slow computer, the value selected under
`Settings > Connection to Cortex > Time allowed for Cortex to answer (seconds)`
also applies to reading this page list and resolving a page. Select 60 or 120
seconds, then `Save and connect`, when Cortex needs several seconds to start.
Companion now reports an expired timeout explicitly instead of describing it as
a CLI read refusal.

`base_url` must use `https` unless the host is loopback. The PAT goes out as an
`Authorization` header on every request, so a cleartext origin would publish it
on the network. Redirects that change origin are refused, never followed. See
[Security](security.md).

```toml
schema_version = 2
base_url = "https://confluence.example.test"
credential_target = "cortex-spike"
auth_expires_at = "2026-11-01T00:00:00+01:00"
max_attachment_size_mb = 50
failure_threshold = 0.10

[[spaces]]
space_key = "DOC"
target = "knowledge/confluence"
classification = "perso-non-sensible"
selection = "whole_space"

[[spaces]]
space_key = "RUN"
target = "knowledge/runbooks"
classification = "pro-confidentiel"
selection = "pages"

[[spaces.pages]]
page_id = "379465380"

[[spaces.pages]]
page_id = "379465381"
```

On installed Windows builds, `console_path` is optional: Cortex uses its
delivered converter. A TOML path or `CORTEX_CONFLUENCE_CONSOLE_PATH` overrides
that default only for development and must implement console probe schema 1.

`classification` accepts `perso-non-sensible` or `pro-confidentiel`. A
`pro-confidentiel` target remains strictly local and must never be committed or
shared.

Schema v2 requires `selection` on every space. `whole_space` keeps the existing
enumeration path and rejects any present `pages` key or table, including an
empty one. `pages` fetches only the listed numeric page IDs. IDs must be unique
within their space, and every fetched page is checked against `space_key`
before content or attachments are staged.

An empty page selection is legal. Page identifiers are always
`[[spaces.pages]]` tables, so an explicit selection with nothing in it simply
omits the key:

```toml
[[spaces]]
space_key = "EMPTY"
target = "knowledge/empty"
classification = "perso-non-sensible"
selection = "pages"
```

`pages = []` is still read as the same empty selection, and remains the shape
Companion writes for `selection = "subtree"`, where both readers require the
key to be present and TOML cannot spell an empty list of tables. Outside that
one case the inline form no longer appears in a file Companion wrote.

This mode enumerates no space and collects zero Confluence pages. Removing a
page ID from a complete successful selection removes that page from the next
generation and records its existing document tombstone. A failed selected page
is counted against `failure_threshold`; it is never staged under another
space, and the common generation engine applies its existing carry-forward and
publication rules.

Schema v3 adds `selection = "subtree"`. The `pages` table then lists subtree
roots instead of the complete page set: each root is collected together with
every current descendant page, resolved at collection time. A root with no
descendants collects exactly itself. Roots whose subtrees overlap collect each
page once. The `pages` table must be present and may be empty, exactly like the
`pages` selection, and `subtree` is refused under schema v1 and v2.

```toml
[[spaces]]
space_key = "DOC"
target = "knowledge/doc"
classification = "perso-non-sensible"
selection = "subtree"

[[spaces.pages]]
page_id = "1001"
```

Descendants are read through the CQL `ancestor` search rather than the
`content/{id}/descendant/page` endpoint, which answers HTTP 500 on measured
Kazan deployments.

### Scope, storage, and retention

`cortex confluence preview <reference> --json` resolves the root and measures
all three choices before a mutation: one page, its subtree, and the whole space.
The estimate deliberately uses 384 KiB per page; attachments and actual content
may produce a different volume.

The `target` field, such as `confluence/CCSP`, is a logical prefix inside the
generation and index. It is not a directory created in the user's Vault.
Published documents live under the ingestion root at
`doc/generations/<generation_id>/documents`. Companion displays that root and
`retention_generations`, and can open the current generation directory. After a
successful publication the atomic publisher keeps at most that many
generations; the default is `2`.

These pages are copies. A later download copies a page that did not change as it
is, your edit included. When the page changes in Confluence, the new version
replaces it, and your edit is deleted with the old download. A file of your own
saved there is kept. It is not indexed, and it stays in the folder of that old
download. To add notes, copy the page into your documents folder.

Schema v1 remains supported without migration. A v1 space entry has no
`selection` or `pages` field, continues to mean `whole_space`, and the file is
not rewritten while loading.

### Atomic programmatic updates

The shared mutation API reads one byte snapshot, validates the model from those
same bytes, and uses the lowercase SHA-256 of the exact content as its CAS
token. It then acquires `<confluence.toml>.mutation.lock`, rechecks the current
bytes, writes and `fsync`s a same-directory temporary file, validates that
temporary without environment overrides, and atomically replaces the target.

An update writes the exact previous bytes to `confluence.toml.bak` before the
target replace. Initial creation writes no backup. Canonical rewriting uses
UTF-8 and LF endings; comments are not retained in the new target, but remain
available byte-for-byte in the backup. The serializer round-trips Windows
backslashes, apostrophes, and URLs with explicit ports. CAS conflict and lock
contention never fall back to last-write-wins.

This mutation lock is only for TOML writers. It is distinct from the ingestion
sync lock and the Chroma write lock. Two commands write this file through the same
API: `cortex confluence store-credential` (the expiry date) and
`cortex profile apply` (the Confluence settings of a team profile).

The console path, base URL, credential target, declared expiry, attachment
limit, and failure threshold also have matching uppercase
`CORTEX_CONFLUENCE_...` environment overrides. Space allowlisting stays in
TOML so an inherited environment cannot silently broaden the source scope.

To add a source without editing TOML, open `My sources`, select `Add pages`
(`Add Confluence pages` when there is no source yet), paste a page URL, and select
`View the documents to add`. Companion checks the
server and space, measures the available scope choices, and saves only the
selection confirmed by the user through the shared CAS lock. `Save for later`
keeps the selection pending; `Save and update` collects and then indexes it.
A cancelled preview does not create an empty source.

## Store the PAT

Store the PAT before the first Confluence sync and repeat the operation whenever
the token is rotated. When `CONFLUENCE.toml` does not exist yet, Cortex and
Companion use the same default Windows target, `cortex-spike`. The file is still
required before adding pages or starting a collection because it supplies
`base_url`, `auth_expires_at`, and the space allowlist.

With Cortex Companion, open `Settings`, open `Confluence access token`, enter the
token in the masked field, then select `Save the token`. To renew a token, select
`Change the token and its expiry date` in the same place: Companion then asks for
both in `My sources`. While there is no Confluence configuration, this section only
shows `Open My sources`: add pages there first, and Companion asks for the token
during that step. Companion writes the generic credential for the current Windows
account directly to Windows Credential Manager, under the target named in the
Confluence configuration. The value is protected by DPAPI
and is never copied to Companion settings, TOML, or logs. If a later
configuration selects another target, save the PAT again for the target
Companion displays.

For command-line administration, run the interactive command in a
human-controlled terminal:

```powershell
cortex confluence store-credential
```

The prompt uses `getpass`; the PAT is written as a generic Windows Credential
Manager entry. It is never accepted as an argument, environment variable, or
file value, and it is never printed. `auth_expires_at` is configuration, not a
secret.

To renew a token, run the same command: it asks for the new token, then for the
last day it is valid, and records that day (end of day, local time) in
`auth_expires_at`. A date in the past is refused before anything is stored.
Without a terminal, pass `--expires YYYY-MM-DD`; without it, the recorded date
does not change. Then run `cortex confluence sync --force`. When there is no
`confluence.toml` yet, the token is stored and the command names the missing file.
The file may start with a byte order mark.

## Sync and scheduling

Metadata schema v2 is required before a real publication. The current build
declares `METADATA_SCHEMA_VERSION = 2`; the CLI still verifies that gate before
reading credentials or contacting Confluence and fails closed if a future or
older deployment does not satisfy it.

After that prerequisite is deployed, Task Scheduler may run:

```powershell
cortex confluence sync
```

Use `--force` only for an operator-requested run. Companion's
`Download from Confluence only` button (Synchronization screen, under
`Run one step only`) always uses it, so cadence never blocks an explicit action. Scheduled
invocations keep the common missed-window catch-up decision. A canonical hash
of the effective selection also makes a run due as soon as its scope changes.
The task account needs access to its Credential Manager entry and to the
configured ingestion data root.

During collection, stderr emits JSON lines prefixed with `CORTEX_PROGRESS ` for
the `enumeration`, `staging`, `conversion`, and `publication` phases. Companion
renders the phase and `current/total`. The separate local `cortex sync` action
shows its indexing phase.

Declared credential expiry is checked before the writer runs. An expired or
unavailable credential records an error and leaves the previous generation
served. Remote PAT revocation is enforced by the Confluence server: Cortex
observes it on the next authenticated request, so the synchronization cadence,
not local token caching, bounds how long already indexed content can remain.

Published zone `README.md` files declare the generated content read-only for
humans. Manual edits are replaced by the next successful generation.

## Machine-readable CLI

Resolve a numeric page ID, a `viewpage` URL, a `/spaces/SPACE/pages/ID/Title`
URL, a `/display/SPACE/Title` URL, or a Kazan `/x/KEY` tiny link:

```powershell
cortex confluence resolve "https://kazan.example.test/display/DOC/Run+Book" --json
```

On success, stdout contains exactly one JSON document. Errors and logs never
share stdout with this contract:

```json
{
  "contract_version": 1,
  "page_id": "379465380",
  "title": "Run Book",
  "space_key": "DOC",
  "configured": true
}
```

`configured` is true for a page in an allowlisted `whole_space` mapping. For a
`pages` mapping, it is true only when that page ID is already listed. A page
resolved in a non-allowlisted space is refused.

Measure scope before changing configuration:

```powershell
cortex confluence preview "https://kazan.example.test/display/DOC/Run+Book" --json
```

`cortex confluence catalog <space> --json` reads the complete page tree from the
content listing, never from the search index, because a tree the picker cannot
show is a page nobody can select. It costs one request per 200 pages and takes
about two minutes on a space of six thousand, so it emits `CORTEX_PROGRESS`
records on stderr for the `enumeration` phase, counted against an indexed
estimate obtained in one extra request. A deployment that cannot answer that
estimate still gets its catalogue, silently and without progress.

Preview contract v2 supplies `page_only`, `subtree`, and `whole_space`, each
with `page_count` and `estimated_bytes`, together with
`recommended_selection`, `storage_root`, and `retention_generations`. It also
says whether the configured space already collects the page: `coverage` is
`none`, `page` (the page is listed), `subtree` (a listed root is one of its
ancestors) or `whole_space`, and `covering_root` names the listed page that
covers it, or is null. Only the subtree answer costs a request, for the
ancestors of the page. A desktop client uses it to offer a merge instead of a
refusal.

The subtree and whole-space figures are counts read from the Confluence search
index, one request each. Enumerating a large space to reach the same two
integers took minutes and exceeded the timeout of every graphical caller. Three
consequences follow.

- The counts are index backed and permission filtered, while `sync` and
  `catalog` read the content listing. The two do disagree, and not only after a
  bulk import or during a reindex: on the measured deployment the index holds
  5916 pages of a space whose listing returns 5918, and the two missing pages are
  current pages several months old, so no retry settles it. Expect
  `last_sync.scope_summaries[].available_page_count` to differ from a preview
  taken moments earlier, by a small number rather than by a category.
- `whole_space` no longer folds in the resolved root. A root that is not a
  current page of the space is no longer counted twice, and a space holding no
  visible page now measures zero rather than one. `page_only` and `subtree`
  still count the root itself.
- The subtree count narrows its query to the resolved space, so a descendant the
  server reports in another space is silently excluded. The enumeration `sync`
  performs refuses that subtree instead. A preview can therefore measure a scope
  that a later collection declines to collect.

A deployment whose search endpoint returns no `totalSize` cannot answer a
preview. The command exits `1` with a message naming the query, rather than
falling back to the enumeration it exists to avoid; exit `5` is reserved for
failures a retry can plausibly clear.

List the configured spaces, explicitly selected pages, locally known titles,
and global sync state without network or credential access:

```powershell
cortex confluence pages --json
```

```json
{
  "contract_version": 2,
  "spaces": [
    {
      "space_key": "RUN",
      "selection": "pages",
      "target": "knowledge/runbooks",
      "classification": "pro-confidentiel",
      "pages": [
        {"page_id": "379465380", "title": "Run Book"},
        {"page_id": "379465381", "title": null}
      ]
    }
  ],
  "last_sync": {
    "last_success_at": "2026-08-05T10:00:00Z",
    "status": "ok",
    "error_code": null,
    "scope_summaries": [
      {
        "space_key": "RUN",
        "selection": "pages",
        "selected_page_count": 2,
        "available_page_count": 14,
        "excluded_descendant_count": 12
      }
    ]
  }
}
```

For `whole_space`, `pages` is `null`. Without a current generation, configured
page titles are `null`; without source health, the primary `last_sync` fields
are `null` and `scope_summaries` is empty. A `pages` selection that excludes
known descendants produces the summary behind the warning that Companion shows on the source. Its
`Change` button opens the selection, where
`The checked pages and their child pages` adds the missing subpages.

The process exit contract is stable and does not require parsing human text:

| Code | Meaning |
|---:|---|
| `0` | Success, including a published sync or valid JSON result |
| `1` | General error |
| `2` | Ingestion sync lock already held |
| `3` | Sync not due |
| `4` | Credential unavailable/expired or remote authentication rejected |
| `5` | Network or Confluence REST failure |
| `6` | Invalid settings, command option, expiry date or page reference |
| `7` | Page not found |
| `8` | Resolved page outside the space allowlist |

Codes `0`, `1`, and `3` retain their existing meanings. All failures remain
non-zero for Task Scheduler, while dedicated codes expose actionable causes.

## Converter contract

The package vendors `job.schema.json` and `result.schema.json` byte-for-byte
from ConfluenceRAGBuilder commit
`fceda69da9246e9cf927ca7b8ad68a330f5a7b9b`. Both payloads are validated with
JSON Schema draft 2020-12. A provenance hash mismatch or payload divergence
fails closed.

The writer splits work into stable `batch-0001`, `batch-0002`, and subsequent
directories, invokes the console sequentially, and applies the failure
threshold across the whole generation. A single page whose serialized record
cannot fit the schema byte limit fails with `job_payload_too_large`; other pages
continue.

When the failure rate exceeds `failure_threshold`, no new generation is
published and the previous one remains active. Health state then reports the
failed and requested page counts, measured rate, configured threshold, and two
recovery choices: fix and retry, or deliberately raise the threshold to permit
partial publication.

A configured space that collected nothing is reported, never passed over in
silence. Each space gets a `confluence_space_collected` line naming what it
selected and what was available; a space whose selection resolves to zero pages
adds a `space_selection_empty` warning, and a space that leaves descendants
behind adds `space_selection_narrow`. The published health is then `degraded`
with error code `space_selection_empty`, because a space with no page has no
document to fail and would otherwise keep the run looking healthy. Real
failures keep precedence: `partial_failure` still wins when documents failed or
were carried forward. The collection line ends with `spaces_configured` and
`spaces_with_pages` rather than a single space count, so a space that
contributed nothing is never counted as a success.

At the start of each collection, Cortex sweeps only direct, non-link directories
named `%TEMP%\cortex-confluence-*` that are at least 24 hours old. Newer
workspaces may belong to an active collection and are preserved.

Confluence `children` macros are expanded into direct links to child pages during export and conversion so parent overview pages remain navigable and searchable in Markdown.

An explicitly present empty `body.storage.value` is a valid page body. A
missing, null, or non-string field still fails closed. Attachment bytes are
staged under an ID-prefixed Windows-safe name while `file_name` keeps the
original Confluence title for macro resolution. Invalid Windows characters,
reserved device names, trailing dots/spaces, and the 255-character component
limit are handled before the console starts.

Only `markdown_paths` belonging to `converted` pages are consumed. Attachments
left in the console work directory for a `failed` page never enter a published
generation.


## Companion source links (2026.0906.01)

The resolver and scope preview accept `/spaces/KEY`, `/spaces/KEY/overview`, `/spaces/KEY/pages` and `/display/KEY/`, including the configured context path. They resolve the space homepage through REST v1, validate the returned space and numeric page identifier, then use the existing measured page/subtree/whole-space preview. Whole-space scope can include pages outside the homepage tree. Foreign origins and spaces outside the candidate allowlist are rejected before network access. This support requires Cortex and Companion 2026.0906.01 or newer.

REST reference: [Atlassian space API](https://developer.atlassian.com/server/confluence/rest/v9210/api-group-space/).

## Source management contracts (2026.0906.02)

`cortex confluence --config <file> catalog <SPACE_KEY> --json` reads titles and
ancestor chains within an already allowlisted space. Contract version 1 contains
`space_key` and `pages` (`page_id`, `title`, `ancestor_ids`). REST pagination stays
on origin, is bounded to 10,000 pages, and rejects incomplete data. Page bodies
and attachments are not downloaded.

`cortex confluence --config <file> source-status --json` is local, without PAT or
network access. Contract version 1 exposes `selection_current`, `generation_id`
and `status`. Companion additionally compares observed indexed generation identity
before displaying availability. Existing pages/resolve/preview contracts are unchanged.

Generated indexing reconciles all configured target folders, including targets outside `sources/`. A failed subtree enumeration rejects the entire attempt and preserves the served generation. Changing a target or classification rematerializes unchanged remote pages and the zone README. The revision format triggers one regeneration after upgrading. A partial attempt retains the previous settings receipt until a complete retry succeeds.
