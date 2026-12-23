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
"""Desktop search contract and safe source opening tests."""

import json
from pathlib import Path

import pytest

import indexer
from search_command import EXCERPT_LIMIT, emit_search, present_hit, safe_document_path


def test_open_target_rejects_escape_and_executable(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    root.mkdir()
    (tmp_path / "outside.md").write_text("outside")
    (root / "run.exe").write_text("not a document")
    (root / "ok.md").write_text("document")
    assert safe_document_path(root, "../outside.md") is None
    assert safe_document_path(root, "run.exe") is None
    assert safe_document_path(root, "ok.md") == str(root / "ok.md")


def test_result_bounds_content_and_rejects_credentials_in_url() -> None:
    hit = present_hit(
        {
            "id": "id",
            "text": "x" * 5000,
            "metadata": {"source_url": "https://user:secret@example.org/a"},
        },
        None,
    )
    assert len(hit["excerpt"]) == EXCERPT_LIMIT
    assert hit["open_target"] is None


def test_json_envelope_preserves_degradation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("reranker.warmup_reranker", lambda: None)
    monkeypatch.setattr(
        indexer,
        "search",
        lambda *a, **kw: indexer.SearchResults(
            [{"id": "a", "text": "answer", "metadata": {}}],
            mode="vector-only",
            fallback_reason="unavailable",
        ),
    )
    assert emit_search("test", None, 5, None) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["contract_version"] == 1
    assert report["degraded"] is True
    assert len(report["results"]) == 1


@pytest.mark.parametrize("mode", ["vector", "hybrid", "rerank"])
@pytest.mark.parametrize("json_output", [False, True])
def test_console_search_routes_the_explicit_strategy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    mode: str, json_output: bool,
) -> None:
    calls = []

    def search(*args: object, **kwargs: object) -> indexer.SearchResults:
        calls.append(kwargs)
        return indexer.SearchResults([], mode="vector-only")

    monkeypatch.setattr(indexer, "search", search)
    monkeypatch.setattr(indexer, "_cli_index_empty", lambda _hits: False)
    monkeypatch.setattr(indexer, "_cli_search_notices", lambda _hits, _section: ([], ""))
    arguments = ["test", "--retrieval-mode", mode] + (["--json"] if json_output else [])
    assert indexer.search_main(arguments) == 0
    assert calls[0]["retrieval_mode"] == mode
    capsys.readouterr()


def test_default_json_search_does_not_warm_the_unused_reranker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from tests.test_indexer_search import Collection, Lexical

    monkeypatch.setattr(indexer, "index_exists", lambda: True)
    monkeypatch.setattr(indexer, "get_collection", Collection)
    monkeypatch.setattr(indexer, "warmup_reranker", lambda: pytest.fail("unused reranker"))
    monkeypatch.setattr(indexer, "LexicalIndex", Lexical)
    assert emit_search("question", None, 5, None) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "hybrid"
    assert payload["degraded"] is False

    monkeypatch.setattr(indexer, "LexicalIndex", lambda: pytest.fail("unused lexical index"))
    assert emit_search("question", None, 5, None, retrieval_mode="vector") == 0
    vector_payload = json.loads(capsys.readouterr().out)
    assert vector_payload["mode"] == "vector-only"
    assert vector_payload["degraded"] is False


def test_open_target_covers_vault_pdf_but_not_ingested_documents(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import config

    kb = tmp_path / "kb"
    (kb / "knowledge").mkdir(parents=True)
    pdf = kb / "knowledge" / "manual.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    note = kb / "knowledge" / "note.md"
    note.write_text("# Note\n", encoding="utf-8")
    (kb / "sources").mkdir()
    ingested_twin = kb / "sources" / "page.md"
    ingested_twin.write_text("# Same relative path in the vault\n", encoding="utf-8")
    monkeypatch.setattr(config, "KB_PATH", str(kb))
    monkeypatch.setattr(config, "SECTION_ROOTS", {})
    monkeypatch.setattr("reranker.warmup_reranker", lambda: None)
    hits = [
        {
            "id": "pdf",
            "text": "pdf body",
            "metadata": {
                "path": "knowledge/manual.pdf",
                "section": "knowledge",
                "source_kind": "doc",
                "format": "pdf",
                "source_system": "vault",
            },
        },
        {
            "id": "pdf-lexical",
            "text": "pdf body from the lexical index, which drops the format",
            "metadata": {
                "path": "knowledge/manual.pdf",
                "section": "knowledge",
                "source_kind": "doc",
            },
        },
        {
            "id": "note",
            "text": "note body",
            "metadata": {
                "path": "knowledge/note.md",
                "section": "knowledge",
                "source_kind": "note",
            },
        },
        {
            "id": "ingested",
            "text": "ingested body",
            "metadata": {
                "path": "page.md",
                "section": config.INGESTION_DOCUMENT_SECTION,
                "source_kind": "doc",
            },
        },
        {
            "id": "ingested-vault-path",
            "text": "an ingested document must never open a vault file",
            "metadata": {
                "path": "sources/page.md",
                "section": config.INGESTION_DOCUMENT_SECTION,
                "source_kind": "doc",
            },
        },
    ]
    monkeypatch.setattr(
        indexer,
        "search",
        lambda *a, **kw: indexer.SearchResults(hits, mode="hybrid"),
    )

    assert emit_search("manual", None, 5, None) == 0
    results = {
        item["id"]: item["open_target"]
        for item in json.loads(capsys.readouterr().out)["results"]
    }

    assert results["pdf"] == str(pdf.resolve())
    assert results["pdf-lexical"] == str(pdf.resolve())
    assert results["note"] == str(note.resolve())
    assert results["ingested"] is None
    assert results["ingested-vault-path"] is None
