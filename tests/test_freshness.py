# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Tests for the autonomous freshness contract and read-only report."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

import freshness
import source_walk
from chunker_utils import sha256_bytes
from config import (
    FRESHNESS_CONTRACT_ID,
    FRESHNESS_CONTRACT_VERSION,
    INGESTION_DOCUMENT_SECTION,
    INGESTION_DOCUMENT_SOURCE_KIND,
)
from ingestion.config import IngestionConfigError, IngestionSettings
from ingestion.constants import DOCUMENTS_DIRECTORY_NAME, SCHEMA_VERSION
from ingestion.storage import IngestionStorage


class FakeCollection:
    def __init__(self, metadatas: list[dict[str, Any]]) -> None:
        self.metadatas = metadatas
        self.calls = 0

    def get(self, **_kwargs: object) -> dict[str, list[dict[str, Any]]]:
        self.calls += 1
        return {"metadatas": self.metadatas if self.calls == 1 else []}


def _configure_document_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, dict[str, int]]:
    settings = IngestionSettings(data_root=tmp_path / "ingestion")
    storage = IngestionStorage(
        settings.data_root,
        INGESTION_DOCUMENT_SOURCE_KIND,
        settings.retention_generations,
    )
    generation_id = "test-generation"
    documents_root = storage.generation_path(generation_id) / DOCUMENTS_DIRECTORY_NAME
    documents_root.mkdir(parents=True)
    storage.current_pointer_path.write_text(
        json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "generation_id": generation_id,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    calls = {"count": 0}

    def load_settings() -> IngestionSettings:
        calls["count"] += 1
        return settings

    monkeypatch.setattr(freshness, "load_ingestion_settings", load_settings)
    return documents_root, calls


def test_shared_vectors_hash_exact_written_bytes(tmp_path: Path) -> None:
    manifest_path = Path(__file__).parent / "fixtures" / "freshness-contract-v1.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["contract"] == FRESHNESS_CONTRACT_ID
    for vector in manifest["vectors"]:
        target = tmp_path / f"{vector['id']}.md"
        target.write_bytes(base64.b64decode(vector["base64"], validate=True))
        assert sha256_bytes(target.read_bytes()) == vector["sha256"]


def test_freshness_taxonomy_is_read_only_and_autonomous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    memory = root / "_memory"
    memory.mkdir(parents=True)
    fresh = memory / "fresh.md"
    stale = memory / "stale.md"
    unknown = memory / "unknown.md"
    fresh.write_bytes(b"# Fresh\r\nbody\r\n")
    stale.write_bytes(b"# Stale\nbody\n")
    unknown.write_bytes(b"# Unknown\nbody\n")
    fresh_hash = sha256_bytes(fresh.read_bytes())
    collection = FakeCollection(
        [
            {
                "path": "_memory\\fresh.md",
                "content_hash": fresh_hash,
                "contract_id": FRESHNESS_CONTRACT_ID,
                "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
            },
            {
                "path": "_memory/stale.md",
                "content_hash": "0" * 64,
                "contract_id": FRESHNESS_CONTRACT_ID,
                "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
            },
            {"path": "_memory/unknown.md", "file_hash": "legacy"},
            {
                "path": "_memory/missing.md",
                "content_hash": "1" * 64,
                "contract_id": FRESHNESS_CONTRACT_ID,
                "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
            },
            {
                "path": "_memory/_archive/old.md",
                "content_hash": "3" * 64,
                "contract_id": FRESHNESS_CONTRACT_ID,
                "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
            },
            {"path": "../escape.md", "content_hash": "2" * 64},
        ]
    )
    monkeypatch.setattr(freshness, "KB_PATH", str(root))

    report = freshness.cortex_freshness_report(collection, section="_memory")

    statuses = {entry["path"]: entry["status"] for entry in report["entries"]}
    assert statuses["_memory/fresh.md"] == "fresh"
    assert statuses["_memory/stale.md"] == "stale"
    assert statuses["_memory/unknown.md"] == "unknown"
    assert statuses["_memory/missing.md"] == "missing"
    # Regression guard: an indexed-but-off-disk path under an excluded dir
    # must report "excluded", not "missing" - this is the exact branch
    # (freshness.py's is_excluded_path check in the leftover-indexed loop)
    # that previously crashed with NameError (orphaned "_is_excluded" call).
    assert statuses["_memory/_archive/old.md"] == "excluded"
    assert statuses["../escape.md"] == "error"
    assert report["read_only"] is True
    assert report["freshness_is_not_completeness"] is True


def test_whole_vault_scan_restricted_to_included_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """section=None (whole vault) must only scan INCLUDED_SECTIONS folders -
    an out-of-policy dir (neither included nor structurally excluded) must
    not be silently treated as a normal section (no per-file fresh/
    unindexed status), but must still be surfaced as present."""
    root = tmp_path / "kb"
    included = root / "knowledge"
    included.mkdir(parents=True)
    (included / "note.md").write_bytes(b"# Note\nReal content long enough to chunk.\n")

    excluded = root / "_archive"
    excluded.mkdir(parents=True)
    (excluded / "old.md").write_bytes(b"# Old\nArchived content.\n")

    unknown = root / "newthing"
    unknown.mkdir(parents=True)
    (unknown / "mystery.md").write_bytes(b"# Mystery\nUnclassified content.\n")

    monkeypatch.setattr(freshness, "KB_PATH", str(root))
    monkeypatch.setattr(freshness, "INDEX_WHOLE_FOLDER", False)

    report = freshness.cortex_freshness_report(FakeCollection([]), section=None)

    statuses = {entry["path"]: entry["status"] for entry in report["entries"]}
    assert statuses["knowledge/note.md"] == "unindexed"
    assert statuses["_archive/old.md"] == "excluded"
    assert "newthing/mystery.md" not in statuses
    assert "newthing" in report["scope"]["out_of_policy_dirs"]


def test_whole_folder_scope_scans_root_and_arbitrary_subfolders(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    nested = root / "arbitrary"
    archive = nested / "_archive"
    archive.mkdir(parents=True)
    (root / "root.md").write_bytes(b"# Root\nReal root content long enough to chunk.\n")
    (nested / "nested.md").write_bytes(
        b"# Nested\nReal nested content long enough to chunk.\n"
    )
    (archive / "old.md").write_bytes(b"# Old\nArchived content.\n")
    scope = freshness.FreshnessScope(
        kb_path=str(root),
        included_sections=frozenset({"knowledge"}),
        excluded_dirs=frozenset({"_archive"}),
        exclude_files=frozenset(),
        index_whole_folder=True,
    )

    report = freshness.cortex_freshness_report(
        FakeCollection([]), section=None, scope=scope
    )

    statuses = {entry["path"]: entry["status"] for entry in report["entries"]}
    assert statuses["root.md"] == "unindexed"
    assert statuses["arbitrary/nested.md"] == "unindexed"
    assert statuses["arbitrary/_archive/old.md"] == "excluded"
    assert report["scope"]["index_whole_folder"] is True
    assert report["scope"]["out_of_policy_dirs"] == []


def test_no_chunks_is_distinct_from_unindexed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    drafts = root / "_drafts"
    drafts.mkdir(parents=True)
    empty_index_page = drafts / "index-stub.md"
    real_gap = drafts / "real-draft.md"
    empty_index_page.write_bytes(b"# Stub\n")
    real_gap.write_bytes(b"# Real draft\nThis body is long enough to chunk.\n")
    monkeypatch.setattr(freshness, "KB_PATH", str(root))

    report = freshness.cortex_freshness_report(FakeCollection([]), section="_drafts")

    statuses = {entry["path"]: entry["status"] for entry in report["entries"]}
    assert statuses["_drafts/index-stub.md"] == "no_chunks"
    assert statuses["_drafts/real-draft.md"] == "unindexed"


def test_summary_mode_omits_per_file_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    section = root / "knowledge"
    section.mkdir(parents=True)
    (section / "note.md").write_bytes(
        b"# Note\nThis body is long enough to be an unindexed source.\n"
    )
    monkeypatch.setattr(freshness, "KB_PATH", str(root))

    report = freshness.cortex_freshness_report(
        FakeCollection([]),
        section="knowledge",
        include_entries=False,
    )

    assert report["summary"] == {"unindexed": 1}
    assert "entries" not in report


def test_classify_hash_fresh_stale_unknown() -> None:
    coherent_meta = [
        {
            "content_hash": "a" * 64,
            "contract_id": FRESHNESS_CONTRACT_ID,
            "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
        }
    ]
    assert freshness.classify_hash("a" * 64, coherent_meta) == "fresh"
    assert freshness.classify_hash("b" * 64, coherent_meta) == "stale"
    # Legacy row: no contract fields at all.
    assert freshness.classify_hash("a" * 64, [{"file_hash": "legacy"}]) == "unknown"
    # Contract id/version mismatch.
    mismatched = [
        {
            "content_hash": "a" * 64,
            "contract_id": "some-other-contract",
            "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
        }
    ]
    assert freshness.classify_hash("a" * 64, mismatched) == "unknown"


def test_annotate_search_hits_fresh_and_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    section = root / "knowledge"
    section.mkdir(parents=True)
    note = section / "note.md"
    note.write_bytes(b"# Note\nbody content here.\n")
    live_hash = sha256_bytes(note.read_bytes())
    monkeypatch.setattr(freshness, "KB_PATH", str(root))
    monkeypatch.setattr(
        freshness,
        "load_ingestion_settings",
        lambda: pytest.fail("vault-only annotation must not load ingestion settings"),
    )

    fresh_hit = {
        "text": "chunk text",
        "metadata": {
            "path": "knowledge/note.md",
            "content_hash": live_hash,
            "contract_id": FRESHNESS_CONTRACT_ID,
            "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
        },
        "distance": 0.1,
    }
    hits = freshness.annotate_search_hits([dict(fresh_hit)])
    assert hits[0]["freshness"] == "fresh"

    note.write_bytes(note.read_bytes() + b"more\n")
    hits = freshness.annotate_search_hits([dict(fresh_hit)])
    assert hits[0]["freshness"] == "stale"


def test_annotate_document_hits_use_current_generation_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    documents_root, settings_calls = _configure_document_generation(tmp_path, monkeypatch)
    fresh = documents_root / "fresh.md"
    stale = documents_root / "stale.md"
    fresh.write_bytes(b"# Fresh\ncurrent content.\n")
    stale.write_bytes(b"# Stale\nchanged content.\n")
    common_metadata = {
        "source_kind": INGESTION_DOCUMENT_SOURCE_KIND,
        "section": INGESTION_DOCUMENT_SECTION,
        "contract_id": FRESHNESS_CONTRACT_ID,
        "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
    }
    hits = [
        {
            "metadata": {
                **common_metadata,
                "path": "fresh.md",
                "content_hash": sha256_bytes(fresh.read_bytes()),
            }
        },
        {
            "metadata": {
                **common_metadata,
                "path": "stale.md",
                "content_hash": sha256_bytes(b"# Stale\nold content.\n"),
            }
        },
        {
            "metadata": {
                **common_metadata,
                "path": "missing.md",
                "content_hash": "a" * 64,
            }
        },
    ]

    annotated = freshness.annotate_search_hits(hits)

    assert settings_calls["count"] == 1
    assert [hit["freshness"] for hit in annotated] == ["fresh", "stale", "missing"]


def test_annotate_document_hits_are_unavailable_on_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_settings() -> IngestionSettings:
        raise IngestionConfigError("invalid test configuration")

    monkeypatch.setattr(freshness, "load_ingestion_settings", fail_settings)
    monkeypatch.setattr(freshness, "KB_PATH", None)
    hits = [
        {
            "metadata": {
                "source_kind": INGESTION_DOCUMENT_SOURCE_KIND,
                "section": INGESTION_DOCUMENT_SECTION,
                "path": "document.md",
                "content_hash": "a" * 64,
            }
        }
    ]

    annotated = freshness.annotate_search_hits(hits)

    assert annotated[0]["freshness"] == "unavailable"


def test_annotate_mixed_hits_keeps_domain_verdicts_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_root = tmp_path / "kb"
    vault_source = vault_root / "same" / "note.md"
    vault_source.parent.mkdir(parents=True)
    vault_source.write_bytes(b"# Vault\ncurrent vault content.\n")
    monkeypatch.setattr(freshness, "KB_PATH", str(vault_root))
    documents_root, _settings_calls = _configure_document_generation(tmp_path, monkeypatch)
    document_source = documents_root / "same" / "note.md"
    document_source.parent.mkdir(parents=True)
    document_source.write_bytes(b"# Document\ncurrent document content.\n")
    common_metadata = {
        "path": "same/note.md",
        "contract_id": FRESHNESS_CONTRACT_ID,
        "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
    }
    hits = [
        {
            "metadata": {
                **common_metadata,
                "source_kind": INGESTION_DOCUMENT_SOURCE_KIND,
                "section": INGESTION_DOCUMENT_SECTION,
                "content_hash": sha256_bytes(b"# Document\nold document content.\n"),
            }
        },
        {
            "metadata": {
                **common_metadata,
                "content_hash": sha256_bytes(vault_source.read_bytes()),
            }
        },
    ]

    annotated = freshness.annotate_search_hits(hits)

    assert [hit["freshness"] for hit in annotated] == ["stale", "fresh"]


def _pdf_chunk_metadata(root: Path, pdf: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Return the metadata the real PDF chunker emits for one vault PDF."""
    import chunker as chunker_module
    import chunker_pdf as chunker_pdf_module

    class FakePage:
        def extract_text(self) -> str:
            return "Vault PDF operational page content."

    class FakePdf:
        pages = [FakePage()]

        def __enter__(self) -> FakePdf:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(chunker_module, "KB_PATH", str(root))
    monkeypatch.setattr(chunker_pdf_module, "KB_PATH", str(root))
    monkeypatch.setattr(chunker_pdf_module.pdfplumber, "open", lambda _bio: FakePdf())
    result = chunker_pdf_module.chunk_pdf_file(pdf)
    assert result.status == "ok"
    return dict(result.chunks[0]["metadata"])


def test_pdf_freshness_hashes_bytes_without_utf8_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    section = root / "knowledge"
    section.mkdir(parents=True)
    pdf = section / "binary.pdf"
    pdf.write_bytes(b"%PDF-\xff\x00binary")
    metadata = _pdf_chunk_metadata(root, pdf, monkeypatch)
    # A vault PDF is stamped like an ingested document: the real shape matters.
    assert metadata["source_kind"] == INGESTION_DOCUMENT_SOURCE_KIND
    assert metadata["format"] == "pdf"
    assert metadata["section"] == "knowledge"
    monkeypatch.setattr(freshness, "KB_PATH", str(root))

    report = freshness.cortex_freshness_report(
        FakeCollection([metadata]), section="knowledge"
    )
    hits = freshness.annotate_search_hits([{"metadata": metadata}])

    assert report["entries"] == [
        {"path": "knowledge/binary.pdf", "status": "fresh", "chunks": "1"}
    ]
    assert hits[0]["freshness"] == "fresh"
    # The lexical index drops the format: the section alone must still route it.
    lexical_shape = {
        key: value for key, value in metadata.items() if key not in {"format", "source_system"}
    }
    assert freshness.annotate_search_hits([{"metadata": lexical_shape}])[0]["freshness"] == "fresh"

    pdf.write_bytes(b"%PDF-\xff\x00changed")
    assert freshness.annotate_search_hits([{"metadata": metadata}])[0]["freshness"] == "stale"


def test_annotate_search_hits_missing_and_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    root.mkdir()
    monkeypatch.setattr(freshness, "KB_PATH", str(root))

    missing_hit = {"metadata": {"path": "knowledge/gone.md", "content_hash": "a" * 64}}
    outside_hit = {"metadata": {"path": "../escape.md", "content_hash": "a" * 64}}
    malformed_hit = {"metadata": {"path": None}}

    hits = freshness.annotate_search_hits(
        [dict(missing_hit), dict(outside_hit), dict(malformed_hit)]
    )
    assert hits[0]["freshness"] == "missing"
    assert hits[1]["freshness"] == "error"
    assert hits[2]["freshness"] == "error"


def test_search_annotation_without_kb_keeps_hits_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(freshness, "KB_PATH", None)
    hits = [{"text": "indexed content", "metadata": {"path": "knowledge/note.md"}}]

    annotated = freshness.annotate_search_hits(hits)

    assert annotated[0]["text"] == "indexed content"
    assert annotated[0]["freshness"] == "unavailable"


def test_annotate_search_hits_dedups_shared_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    section = root / "knowledge"
    section.mkdir(parents=True)
    note = section / "shared.md"
    note.write_bytes(b"# Shared\nbody content here.\n")
    live_hash = sha256_bytes(note.read_bytes())
    monkeypatch.setattr(freshness, "KB_PATH", str(root))

    calls = {"count": 0}
    original = freshness.read_markdown_snapshot

    def counting_snapshot(path: Path, kb_root: Path) -> freshness.FileSnapshot:
        calls["count"] += 1
        return original(path, kb_root)

    monkeypatch.setattr(freshness, "read_markdown_snapshot", counting_snapshot)

    metadata = {
        "path": "knowledge/shared.md",
        "content_hash": live_hash,
        "contract_id": FRESHNESS_CONTRACT_ID,
        "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
    }
    hits = [
        {"metadata": dict(metadata), "distance": 0.1},
        {"metadata": dict(metadata), "distance": 0.2},
        {"metadata": dict(metadata), "distance": 0.3},
    ]
    annotated = freshness.annotate_search_hits(hits)

    assert calls["count"] == 1
    assert all(hit["freshness"] == "fresh" for hit in annotated)


def test_strict_decode_and_containment_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    root.mkdir()
    invalid = root / "invalid.md"
    invalid.write_bytes(b"\xff")
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")

    try:
        freshness.read_markdown_snapshot(invalid, root)
    except UnicodeDecodeError:
        pass
    else:
        raise AssertionError("invalid UTF-8 must fail strictly")
    try:
        freshness.read_markdown_snapshot(outside, root)
    except ValueError:
        pass
    else:
        raise AssertionError("outside source must be rejected")


def test_controlled_byte_mutations_have_no_false_freshness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    memory = root / "_memory"
    memory.mkdir(parents=True)
    manifest_path = Path(__file__).parent / "fixtures" / "freshness-contract-v1.json"
    vectors = json.loads(manifest_path.read_text(encoding="utf-8"))["vectors"]
    metadatas: list[dict[str, Any]] = []
    for vector in vectors:
        target = memory / f"{vector['id']}.md"
        target.write_bytes(base64.b64decode(vector["base64"], validate=True))
        metadatas.append(
            {
                "path": f"_memory/{target.name}",
                "content_hash": vector["sha256"],
                "contract_id": FRESHNESS_CONTRACT_ID,
                "content_hash_contract_version": FRESHNESS_CONTRACT_VERSION,
            }
        )
    monkeypatch.setattr(freshness, "KB_PATH", str(root))

    fresh = freshness.cortex_freshness_report(
        FakeCollection(metadatas), section="_memory"
    )
    assert {entry["status"] for entry in fresh["entries"]} == {"fresh"}

    for vector in vectors:
        target = memory / f"{vector['id']}.md"
        target.write_bytes(target.read_bytes() + b"x")
    stale = freshness.cortex_freshness_report(
        FakeCollection(metadatas), section="_memory"
    )
    assert {entry["status"] for entry in stale["entries"]} == {"stale"}


def _refuse_chunking(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any chunking or PDF extraction during a freshness report fail the test."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("freshness must not chunk or extract a source")

    import chunker
    import chunker_pdf

    monkeypatch.setattr(chunker, "chunk_markdown_file", refuse)
    monkeypatch.setattr(chunker_pdf, "chunk_pdf_file", refuse)
    monkeypatch.setattr(chunker_pdf.pdfplumber, "open", refuse)


def _unindexed_statuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes]
) -> dict[str, str]:
    root = tmp_path / "kb"
    section = root / "knowledge"
    section.mkdir(parents=True)
    for name, content in files.items():
        (section / name).write_bytes(content)
    monkeypatch.setattr(freshness, "KB_PATH", str(root))
    _refuse_chunking(monkeypatch)
    report = freshness.cortex_freshness_report(FakeCollection([]), section="knowledge")
    return {entry["path"]: entry["status"] for entry in report["entries"]}


def test_empty_and_whitespace_notes_are_no_chunks_without_chunking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statuses = _unindexed_statuses(
        tmp_path,
        monkeypatch,
        {
            "empty.md": b"",
            "blank.md": b"  \r\n\t\n   \n",
            "front-matter-only.md": b"---\ntitle: Stub\n---\n\n",
            "real.md": b"# Real\nThis body is long enough to produce a chunk.\n",
        },
    )

    assert statuses == {
        "knowledge/blank.md": "no_chunks",
        "knowledge/empty.md": "no_chunks",
        "knowledge/front-matter-only.md": "no_chunks",
        "knowledge/real.md": "unindexed",
    }


def test_pdf_without_metadata_is_unindexed_without_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statuses = _unindexed_statuses(
        tmp_path,
        monkeypatch,
        {"scan.pdf": b"%PDF-1.7\nnot a real document", "empty.pdf": b""},
    )

    assert statuses == {
        "knowledge/empty.pdf": "no_chunks",
        "knowledge/scan.pdf": "unindexed",
    }


def test_sources_above_the_size_limits_are_no_chunks_without_reading_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(freshness, "MAX_PDF_SIZE_BYTES", 8)
    monkeypatch.setattr(freshness, "MAX_MARKDOWN_FILE_SIZE_BYTES", 8)

    statuses = _unindexed_statuses(
        tmp_path,
        monkeypatch,
        {"large.pdf": b"%PDF-1.7 large", "large.md": b"# Large note body"},
    )

    assert statuses == {
        "knowledge/large.md": "no_chunks",
        "knowledge/large.pdf": "no_chunks",
    }


def test_note_with_invalid_utf8_stays_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statuses = _unindexed_statuses(tmp_path, monkeypatch, {"bad.md": b"# Bad \xff\n"})

    assert statuses == {"knowledge/bad.md": "error"}


def test_excluded_and_source_scans_walk_each_folder_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "kb"
    (root / "knowledge" / "_archive").mkdir(parents=True)
    (root / "knowledge" / "note.md").write_bytes(b"# Note\nLong enough body to chunk.\n")
    (root / "knowledge" / "_archive" / "old.md").write_bytes(b"# Old\nArchived.\n")
    (root / "knowledge" / "image.png").write_bytes(b"\x89PNG")
    scanned: list[str] = []
    real_scandir = source_walk.os.scandir

    def counting_scandir(path: Any) -> Any:
        scanned.append(Path(path).name)
        return real_scandir(path)

    monkeypatch.setattr(source_walk.os, "scandir", counting_scandir)
    scope = freshness.FreshnessScope(
        kb_path=str(root),
        included_sections=frozenset({"knowledge"}),
        excluded_dirs=frozenset({"_archive"}),
        exclude_files=frozenset(),
    )

    report = freshness.cortex_freshness_report(FakeCollection([]), scope=scope)

    statuses = {entry["path"]: entry["status"] for entry in report["entries"]}
    assert statuses == {
        "knowledge/_archive/old.md": "excluded",
        "knowledge/note.md": "unindexed",
    }
    assert scanned.count("knowledge") == 1
    assert scanned.count("_archive") == 1
