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
"""SQLite FTS5 indexing, sanitization, rebuild and filtering tests."""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any

import pytest

from config import LEXICAL_INDEX_CONTRACT_VERSION
from lexical_index import (
    LexicalIndex,
    build_fts5_queries,
    chroma_ids,
    extract_search_tokens,
    prepare_lexical_index,
    sanitize_fts5_query,
)


class Collection:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def get(self, *, limit: int, offset: int, include: list[str]) -> dict[str, Any]:
        del include
        selected = self.rows[offset : offset + limit]
        return {
            "ids": [row["id"] for row in selected],
            "documents": [row["text"] for row in selected],
            "metadatas": [row["metadata"] for row in selected],
        }


def _chunk(
    chunk_id: str,
    text: str,
    *,
    path: str = "knowledge/note.md",
    section: str = "knowledge",
) -> dict[str, Any]:
    return {
        "id": chunk_id,
        "text": text,
        "metadata": {"path": path, "section": section},
    }


def test_sanitize_fts5_query_neutralizes_operators(tmp_path: Path) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(Collection([_chunk("one", "NEAR exact café alpha beta")]))

    assert sanitize_fts5_query('"alpha" * NEAR(beta) - café') == (
        '"alpha" OR "NEAR" OR "beta" OR "café"'
    )
    assert sanitize_fts5_query('"*-') is None
    for query in ('"alpha"', "alpha*", "NEAR(alpha beta)", "-alpha", "café", ""):
        index.search(query)


def test_incremental_replace_delete_and_section_filter(tmp_path: Path) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(
        Collection(
            [
                _chunk("old", "obsolete token"),
                _chunk(
                    "other",
                    "replacement token",
                    path="projects/other.md",
                    section="projects",
                ),
            ]
        )
    )

    index.replace_file([_chunk("new", "replacement token")])

    assert index.ids() == {"new", "other"}
    assert [hit["id"] for hit in index.search("replacement", section="knowledge")] == [
        "new"
    ]
    assert [hit["id"] for hit in index.search("replacement", section="projects")] == [
        "other"
    ]
    index.delete_path("knowledge/note.md")
    assert index.ids() == {"other"}


def test_rebuild_repairs_missing_and_incompatible_index(tmp_path: Path) -> None:
    path = tmp_path / "lexical.db"
    rows = [_chunk("one", "first"), _chunk("two", "second")]

    rebuilt = prepare_lexical_index(Collection(rows), path)

    assert rebuilt.count() == 2
    assert rebuilt.ids() == {"one", "two"}
    with rebuilt._connect_write() as connection:
        connection.execute(
            "UPDATE meta SET value = 'unexpected' WHERE key = 'contract_version'"
        )
    repaired = prepare_lexical_index(Collection(rows), path)
    assert repaired.metadata()["contract_version"] == LEXICAL_INDEX_CONTRACT_VERSION  # type: ignore[index]


def test_replace_file_rolls_back_on_sqlite_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(Collection([_chunk("old", "old text")]))

    class BrokenConnection:
        def __enter__(self) -> BrokenConnection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, *_args: object) -> None:
            raise RuntimeError("sqlite failed")

        def close(self) -> None:
            return None

    monkeypatch.setattr(index, "_connect_write", lambda: BrokenConnection())
    with pytest.raises(RuntimeError, match="sqlite failed"):
        index.replace_file([_chunk("new", "new text")])
    assert index.ids() == {"old"}


@pytest.mark.parametrize("first,second", [("note", "doc"), ("doc", "note")])
def test_homonymous_source_domains_survive_replace_and_delete(
    tmp_path: Path, first: str, second: str,
) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(Collection([]))
    for kind in (first, second):
        chunk = _chunk(kind, "shared content")
        chunk["metadata"]["source_kind"] = kind
        index.replace_file([chunk])
    assert index.ids() == {"note", "doc"}
    replacement = _chunk("updated", "replacement")
    replacement["metadata"]["source_kind"] = first
    index.replace_file([replacement])
    assert index.ids() == {"updated", second}
    index.delete_path("knowledge/note.md", source_kind=first)
    assert index.ids() == {second}


def test_legacy_note_rows_are_replaced_without_removing_documents(tmp_path: Path) -> None:
    legacy = _chunk("legacy", "old")
    document = _chunk("document", "doc")
    document["metadata"]["source_kind"] = "doc"
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(Collection([legacy, document]))
    note = _chunk("note", "new")
    note["metadata"]["source_kind"] = "note"
    index.replace_file([note])
    assert index.ids() == {"note", "document"}


def test_chroma_ids_reads_ids_without_metadata() -> None:
    requested: list[list[str]] = []

    class IdsOnlyCollection(Collection):
        def get(self, *, limit: int, offset: int, include: list[str]) -> dict[str, Any]:
            requested.append(include)
            return {"ids": [row["id"] for row in self.rows[offset : offset + limit]]}

    ids = chroma_ids(IdsOnlyCollection([_chunk("one", "a"), _chunk("two", "b")]))

    assert ids == {"one", "two"}
    assert requested == [[]]


def test_prepare_lexical_index_does_not_rebuild_compatible_empty_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "lexical.db"
    prepare_lexical_index(Collection([]), path)

    def fail_rebuild(*_args: object, **_kwargs: object) -> None:
        pytest.fail("compatible empty index should not be rebuilt")

    monkeypatch.setattr(LexicalIndex, "rebuild", fail_rebuild)
    prepared = prepare_lexical_index(Collection([]), path)

    assert prepared.count() == 0


def test_batch_write_batches_commits_supports_reentrancy_and_savepoint_rollback(
    tmp_path: Path,
) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(Collection([]))

    with index.batch_write():
        index.replace_file([_chunk("a0", "alpha content", path="knowledge/a.md")])
        # Reads within an open batch see uncommitted changes.
        assert index.ids() == {"a0"}
        # Re-entrant batch_write must not deadlock or open a conflicting writer.
        with index.batch_write():
            index.replace_file([_chunk("b0", "beta content", path="knowledge/b.md")])
        # A failing single-file op rolls back to its SAVEPOINT only.
        with pytest.raises(ValueError, match="no chunks"):
            index.replace_file([])
        index.replace_file([_chunk("c0", "gamma content", path="knowledge/c.md")])

    assert index.ids() == {"a0", "b0", "c0"}
    with index.batch_write():
        index.delete_path("knowledge/b.md")
    assert index.ids() == {"a0", "c0"}


def test_bilingual_stopwords_and_two_phase_and_or_prevent_noise(
    tmp_path: Path,
) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(
        Collection(
            [
                _chunk(
                    "unrelated-fr",
                    "Une procedure standard pour configurer la sauvegarde et les journaux.",
                    path="knowledge/unrelated.md",
                ),
                _chunk(
                    "partial",
                    "Monitoring Zabbix des disques.",
                    path="knowledge/partial.md",
                ),
                _chunk(
                    "exact",
                    "Configuration du proxy Zabbix et rotation TLS.",
                    path="knowledge/exact.md",
                ),
            ]
        )
    )

    assert extract_search_tokens("Comment configurer le proxy Zabbix ?") == [
        "configurer",
        "proxy",
        "Zabbix",
    ]
    strict_q, relaxed_q, folded = build_fts5_queries("Comment configurer le proxy Zabbix ?")
    assert strict_q == '"configurer" AND "proxy" AND "Zabbix"'
    assert relaxed_q == '"configurer" OR "proxy" OR "Zabbix"'
    assert folded == frozenset({"configurer", "proxy", "zabbix"})

    # All-stopword query retains fallback tokens instead of returning nothing.
    assert extract_search_tokens("le de la") == ["le", "de", "la"]

    hits = index.search("Comment configurer le proxy Zabbix ?", limit=5)
    ids = [hit["id"] for hit in hits]
    assert ids[0] == "exact"
    assert "unrelated-fr" not in ids


def test_title_and_header_bm25_weighting_outranks_body_mentions(
    tmp_path: Path,
) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(
        Collection(
            [
                {
                    "id": "body-only",
                    "text": "See certificate details below in appendix.",
                    "metadata": {
                        "path": "knowledge/body.md",
                        "section": "knowledge",
                        "title": "General Operations",
                        "header": "# Overview",
                    },
                },
                {
                    "id": "title-hit",
                    "text": "Step-by-step operator verification checklist.",
                    "metadata": {
                        "path": "knowledge/title.md",
                        "section": "knowledge",
                        "title": "Certificate Renewal Checklist",
                        "header": "## Renewal Verification",
                    },
                },
            ]
        )
    )

    hits = index.search("certificate renewal checklist", limit=5)
    assert [hit["id"] for hit in hits] == ["title-hit"]
    assert hits[0]["metadata"]["title"] == "Certificate Renewal Checklist"


def test_underscore_tokens_and_elisions_match_consistently_in_phase2(
    tmp_path: Path,
) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(
        Collection(
            [
                _chunk(
                    "underscore-doc",
                    "Configure foo_bar_service during approbation workflow.",
                    path="knowledge/u.md",
                ),
                _chunk(
                    "noise-doc",
                    "Completely different topic about workflows.",
                    path="knowledge/n.md",
                ),
            ]
        )
    )

    # Extra unindexed word ("manquante") pushes search into Phase 2 OR coverage.
    hits = index.search("d'approbation foo_bar_service manquante", limit=5)
    assert [hit["id"] for hit in hits] == ["underscore-doc"]


def test_chunk_paths_stays_synchronized_across_replace_delete_and_rollback(
    tmp_path: Path,
) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    doc_chunk = _chunk("d0", "document token", path="sources/a.md", section="sources")
    doc_chunk["metadata"]["source_kind"] = "doc"
    note_chunk = _chunk("n0", "legacy note token", path="sources/a.md", section="sources")
    index.rebuild(Collection([doc_chunk, note_chunk]))

    replacement = _chunk("d1", "updated token", path="sources/a.md", section="sources")
    replacement["metadata"]["source_kind"] = "doc"
    index.replace_file([replacement])

    with index.batch_write():
        with pytest.raises(ValueError, match="no chunks"):
            index.replace_file([])
        index.delete_path("sources/a.md")  # legacy note domain only

    with index._read() as conn:
        path_rows = conn.execute(
            "SELECT chunk_rowid, path, source_kind FROM chunk_paths"
        ).fetchall()
        chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert chunk_count == 1
    assert len(path_rows) == 1
    assert path_rows[0][1:] == ("sources/a.md", "doc")


def test_batch_savepoint_rollback_keeps_old_rows_after_failed_insert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(Collection([_chunk("old", "old text")]))
    original_delete = index._delete_path_rows
    deleted: list[str] = []

    def delete_then_fail(*args: Any, **kwargs: Any) -> None:
        original_delete(*args, **kwargs)
        deleted.append("done")
        raise RuntimeError("failure after delete")

    monkeypatch.setattr(index, "_delete_path_rows", delete_then_fail)
    with index.batch_write():
        with pytest.raises(RuntimeError, match="failure after delete"):
            index.replace_file([_chunk("new", "new text")])
    assert deleted == ["done"]
    assert index.ids() == {"old"}


def test_nfd_query_matches_composed_text(tmp_path: Path) -> None:
    nfd_query = unicodedata.normalize("NFD", "élève")
    assert extract_search_tokens(nfd_query) == ["élève"]
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(Collection([_chunk("one", "un élève studieux")]))
    assert [hit["id"] for hit in index.search(nfd_query)] == ["one"]


def test_nfd_stored_text_counts_toward_coverage(tmp_path: Path) -> None:
    nfd_text = unicodedata.normalize("NFD", "sécurité réseau")
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(Collection([_chunk("one", nfd_text)]))
    hits = index.search("securite reseau")
    assert [hit["id"] for hit in hits] == ["one"]


def test_failed_rebuild_keeps_previous_tables(tmp_path: Path) -> None:
    index = LexicalIndex(tmp_path / "lexical.db")
    index.rebuild(Collection([_chunk("old", "old text")]))

    class BrokenCollection:
        def get(self, **_kwargs: Any) -> dict[str, Any]:
            return {"ids": ["bad"], "documents": [None], "metadatas": [{}]}

    with pytest.raises(ValueError, match="invalid lexical source row"):
        index.rebuild(BrokenCollection())
    assert index.ids() == {"old"}
    assert index.is_compatible()
