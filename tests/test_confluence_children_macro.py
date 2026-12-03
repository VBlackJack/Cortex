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
"""Tests for Confluence children macro expansion and parent/child resolution."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from confluence_writer.children_macro import expand_children_macros, has_children_macro
from confluence_writer.config import ConfluenceSettings, SpaceMapping
from confluence_writer.models import RemoteAttachment, RemotePage, RemotePageContent
from confluence_writer.rest import ConfluenceRestClient, ConfluenceRestError
from confluence_writer.writer import ConfluenceWriter
from ingestion.credentials import SecretValue
from ingestion.engine import GenerationEngine
from ingestion.storage import IngestionStorage

_NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
_FAKE_SECRET = "token"


def _page(
    page_id: str,
    *,
    title: str | None = None,
    space_key: str = "DOC",
    canonical_uri: str | None = None,
    parent_id: str | None = None,
    version_number: int = 1,
    updated_at: datetime = _NOW,
) -> RemotePage:
    return RemotePage(
        page_id=page_id,
        title=title or f"Page {page_id}",
        space_key=space_key,
        version_number=version_number,
        version_when=updated_at,
        last_updated=updated_at,
        author="Alice",
        occurred_at=_NOW,
        canonical_uri=canonical_uri or f"https://confluence.example.test/display/{space_key}/{page_id}",
        parent_id=parent_id,
    )


class _QueueTransport:
    def __init__(self, payloads: list[dict[str, Any]]) -> None:
        self._payloads = list(payloads)
        self.calls: list[str] = []

    def get_json(self, uri: str, headers: Mapping[str, str]) -> dict[str, Any]:
        del headers
        self.calls.append(uri)
        return self._payloads.pop(0)

    def get_bytes(self, uri: str, headers: Mapping[str, str], *, maximum_bytes: int) -> bytes:
        del uri, headers, maximum_bytes
        return b""


class _StubRestClient:
    def __init__(
        self,
        pages: list[RemotePage],
        xhtml_by_id: dict[str, str],
        *,
        fallback_children: dict[str, tuple[RemotePage, ...]] | None = None,
        fallback_error: Exception | None = None,
    ) -> None:
        self.pages = pages
        self.xhtml_by_id = xhtml_by_id
        self.fallback_children = fallback_children or {}
        self.fallback_error = fallback_error
        self.child_pages_calls: list[tuple[str, str]] = []

    def enumerate_pages(self, space_key: str) -> tuple[RemotePage, ...]:
        return tuple(page for page in self.pages if page.space_key == space_key)

    def page_content(self, page_id: str) -> RemotePageContent:
        return RemotePageContent(xhtml=self.xhtml_by_id[page_id], attachments=())

    def child_pages(self, page_id: str, expected_space: str) -> tuple[RemotePage, ...]:
        self.child_pages_calls.append((page_id, expected_space))
        if self.fallback_error is not None:
            raise self.fallback_error
        return self.fallback_children.get(page_id, ())

    def download_attachment(self, attachment: RemoteAttachment, *, maximum_bytes: int) -> bytes:
        del attachment, maximum_bytes
        return b""


class _RecordingConverter:
    def __init__(self) -> None:
        self.staged_xhtml: dict[str, str] = {}
        self.converted_runs: list[list[str]] = []

    def __call__(self, console_path: Path, working_directory: Path) -> int:
        del console_path
        job = json.loads((working_directory / "job.json").read_text(encoding="utf-8"))
        page_ids: list[str] = []
        results: list[dict[str, object]] = []
        for entry in job["pages"]:
            page_id = entry["page_id"]
            page_ids.append(page_id)
            xhtml_path = working_directory / Path(*entry["xhtml_path"].split("/"))
            self.staged_xhtml[page_id] = xhtml_path.read_text(encoding="utf-8")
            markdown_path = working_directory / "markdown" / f"{page_id}.md"
            markdown_path.parent.mkdir(parents=True, exist_ok=True)
            markdown_path.write_text(f"# {entry['title']}\n\nBody.\n", encoding="utf-8")
            results.append(
                {
                    "page_id": page_id,
                    "status": "converted",
                    "markdown_paths": [f"markdown/{page_id}.md"],
                }
            )
        self.converted_runs.append(page_ids)
        (working_directory / "result.json").write_text(
            json.dumps({"schema_version": 1, "tool_version": "1.0.0", "pages": results}),
            encoding="utf-8",
        )
        return 0


def _settings(tmp_path: Path) -> ConfluenceSettings:
    return ConfluenceSettings(
        base_url="https://confluence.example.test",
        auth_expires_at=_NOW,
        console_path=tmp_path / "converter.exe",
        failure_threshold=0.5,
        spaces=(
            SpaceMapping(
                space_key="DOC",
                target="knowledge/confluence",
                classification="perso-non-sensible",
            ),
        ),
    )


@pytest.mark.parametrize(
    ("xhtml", "expected"),
    [
        (
            '<p>Before</p><ac:structured-macro ac:name="children">'
            '<ac:parameter ac:name="all">true</ac:parameter></ac:structured-macro><p>After</p>',
            True,
        ),
        ('<ac:structured-macro ac:name="ui-children" />', True),
        ('<AC:STRUCTURED-MACRO ac:name=\'UI-CHILDREN-CARDS\'></ac:structured-macro>', True),
        (
            '<ac:structured-macro ac:name="info"><ac:rich-text-body>'
            "<p>Note</p></ac:rich-text-body></ac:structured-macro>",
            False,
        ),
        ("<p>Plain HTML</p>", False),
    ],
)
def test_has_children_macro_detects_supported_macros(xhtml: str, expected: bool) -> None:
    assert has_children_macro(xhtml) is expected


@pytest.mark.parametrize("macro_name", ["children", "ui-children", "ui-children-cards"])
def test_expand_children_macros_replaces_paired_and_self_closing_tags(macro_name: str) -> None:
    children = (_page("20", title="Runbook"),)
    paired = (
        f'<p>Intro</p><ac:structured-macro ac:name="{macro_name}">'
        '<ac:parameter ac:name="depth">1</ac:parameter>'
        "</ac:structured-macro><p>Outro</p>"
    )
    self_closing = f'<p>Intro</p><ac:structured-macro ac:name="{macro_name}" /><p>Outro</p>'
    expected = (
        '<p>Intro</p><ul><li><a href="https://confluence.example.test/display/DOC/20">'
        "Runbook</a></li></ul><p>Outro</p>"
    )
    assert expand_children_macros(paired, children) == expected
    assert expand_children_macros(self_closing, children) == expected


def test_expand_children_macros_balances_nested_macros_and_case_insensitive_tags() -> None:
    children = (_page("20", title="Child"),)
    xhtml = (
        '<AC:STRUCTURED-MACRO ac:name="UI-CHILDREN">'
        '<ac:rich-text-body><ac:structured-macro ac:name="note">'
        "<ac:parameter ac:name=\"title\">Inner</ac:parameter>"
        "</ac:structured-macro></ac:rich-text-body>"
        "</AC:STRUCTURED-MACRO><p>After</p>"
    )
    assert expand_children_macros(xhtml, children) == (
        '<ul><li><a href="https://confluence.example.test/display/DOC/20">Child</a></li></ul>'
        "<p>After</p>"
    )


def test_expand_children_macros_sorts_alphabetically_and_escapes_html() -> None:
    children = (
        _page("30", title="zeta", canonical_uri="https://confluence.example.test/pages/30"),
        _page(
            "10",
            title="Alpha & <One>",
            canonical_uri='https://confluence.example.test/pages/view.action?a=1&b="x"',
        ),
        _page("20", title='beta "Quote"', canonical_uri="https://confluence.example.test/pages/20"),
    )
    xhtml = '<ac:structured-macro ac:name="children" />'
    assert expand_children_macros(xhtml, children) == (
        "<ul>"
        '<li><a href="https://confluence.example.test/pages/view.action?a=1&amp;b=&quot;x&quot;">'
        "Alpha &amp; &lt;One&gt;</a></li>"
        '<li><a href="https://confluence.example.test/pages/20">beta &quot;Quote&quot;</a></li>'
        '<li><a href="https://confluence.example.test/pages/30">zeta</a></li>'
        "</ul>"
    )


def test_expand_children_macros_leaves_xhtml_untouched_when_empty_or_other_macro() -> None:
    children_macro = '<ac:structured-macro ac:name="children" />'
    other_macro = '<ac:structured-macro ac:name="info"><p>Keep</p></ac:structured-macro>'
    assert expand_children_macros(children_macro, ()) == children_macro
    assert expand_children_macros(other_macro, (_page("20"),)) == other_macro


def test_rest_client_requests_ancestors_and_paginates_child_pages() -> None:
    def raw_page(page_id: str, ancestors: list[dict[str, str]] | None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": page_id,
            "title": f"Title {page_id}",
            "space": {"key": "DOC"},
            "version": {"number": 1, "when": "2026-12-03T12:00:00Z"},
            "history": {
                "createdDate": "2026-12-01T10:00:00Z",
                "lastUpdated": {"when": "2026-12-03T12:00:00Z"},
                "createdBy": {"displayName": "Alice"},
            },
            "_links": {"webui": f"/display/DOC/{page_id}"},
        }
        if ancestors is not None:
            payload["ancestors"] = ancestors
        return payload

    transport = _QueueTransport(
        [
            {
                "results": [raw_page("10", []), raw_page("20", [{"id": "5"}, {"id": "10"}])],
                "_links": {},
            },
            {"results": [raw_page("21", [{"id": "10"}])], "_links": {}},
            {
                "results": [raw_page("20", [{"id": "10"}])],
                "_links": {"next": "/rest/api/content/10/child/page?start=250"},
            },
            {"results": [raw_page("21", [{"id": "10"}])], "_links": {}},
        ]
    )
    client = ConfluenceRestClient(
        "https://confluence.example.test",
        SecretValue(_FAKE_SECRET),
        transport=transport,
    )

    space_pages = client.enumerate_pages("DOC")
    subtree_pages = client.enumerate_subtree("10", "DOC")
    children = client.child_pages("10", "DOC")

    assert [page.parent_id for page in space_pages] == [None, "10"]
    assert "ancestors" in transport.calls[0]
    assert subtree_pages[0].parent_id == "10"
    assert "ancestors" in transport.calls[1]
    assert [child.page_id for child in children] == ["20", "21"]
    assert "/rest/api/content/10/child/page" in transport.calls[2]
    assert "/rest/api/content/10/child/page?start=250" in transport.calls[3]


def test_writer_expands_children_macro_and_invalidates_parent_on_child_rename(
    tmp_path: Path,
) -> None:
    storage = IngestionStorage(tmp_path / "state", "doc", retention_generations=2)
    settings = _settings(tmp_path)
    converter = _RecordingConverter()

    parent = _page("100", title="Portal")
    child_b = _page("102", title="Zebra", parent_id="100")
    child_a = _page("101", title="Alpha", parent_id="100")
    xhtml_by_id = {
        "100": '<h1>Hub</h1><ac:structured-macro ac:name="ui-children-cards" />',
        "101": "<p>Alpha content</p>",
        "102": "<p>Zebra content</p>",
    }

    client = _StubRestClient([parent, child_b, child_a], xhtml_by_id)
    writer = ConfluenceWriter(
        settings,
        storage,
        client_factory=lambda _secret: client,  # type: ignore[arg-type]
        converter_runner=converter,
    )
    first_attempt = writer.collect(SecretValue(_FAKE_SECRET), captured_at=_NOW)
    GenerationEngine(storage).run(first_attempt, now=_NOW)

    assert converter.staged_xhtml["100"] == (
        "<h1>Hub</h1><ul>"
        '<li><a href="https://confluence.example.test/display/DOC/101">Alpha</a></li>'
        '<li><a href="https://confluence.example.test/display/DOC/102">Zebra</a></li>'
        "</ul>"
    )
    assert client.child_pages_calls == []

    # Rename child_a (bumps its version/timestamp) without changing parent's own version/timestamp.
    renamed_child_a = _page(
        "101",
        title="Aardvark Guide",
        parent_id="100",
        version_number=2,
        updated_at=_NOW + timedelta(minutes=5),
    )
    writer_after_rename = ConfluenceWriter(
        settings,
        storage,
        client_factory=lambda _secret: _StubRestClient(  # type: ignore[arg-type]
            [parent, child_b, renamed_child_a], xhtml_by_id
        ),
        converter_runner=converter,
    )
    second_attempt = writer_after_rename.collect(SecretValue(_FAKE_SECRET), captured_at=_NOW)
    GenerationEngine(storage).run(second_attempt, now=_NOW)

    assert sorted(converter.converted_runs[-1]) == ["100", "101"]
    assert "Aardvark Guide" in converter.staged_xhtml["100"]


def test_writer_uses_child_pages_fallback_and_survives_rest_error(tmp_path: Path) -> None:
    storage = IngestionStorage(tmp_path / "state", "doc", retention_generations=2)
    settings = _settings(tmp_path)
    converter = _RecordingConverter()
    parent = _page("100", title="Portal")
    fallback_child = _page("200", title="Fallback Child")

    client = _StubRestClient(
        [parent],
        {"100": '<ac:structured-macro ac:name="children" />'},
        fallback_children={"100": (fallback_child,)},
    )
    writer = ConfluenceWriter(
        settings,
        storage,
        client_factory=lambda _secret: client,  # type: ignore[arg-type]
        converter_runner=converter,
    )
    attempt = writer.collect(SecretValue(_FAKE_SECRET), captured_at=_NOW)
    GenerationEngine(storage).run(attempt, now=_NOW)

    assert client.child_pages_calls == [("100", "DOC")]
    assert "Fallback Child" in converter.staged_xhtml["100"]

    failing_storage = IngestionStorage(tmp_path / "state2", "doc", retention_generations=2)
    failing_converter = _RecordingConverter()
    failing_client = _StubRestClient(
        [parent],
        {"100": '<ac:structured-macro ac:name="children" />'},
        fallback_error=ConfluenceRestError("timeout"),
    )
    failing_writer = ConfluenceWriter(
        settings,
        failing_storage,
        client_factory=lambda _secret: failing_client,  # type: ignore[arg-type]
        converter_runner=failing_converter,
    )
    failing_attempt = failing_writer.collect(SecretValue(_FAKE_SECRET), captured_at=_NOW)
    assert len(failing_attempt.documents) == 2
    assert not failing_attempt.failures
    assert '<ac:structured-macro ac:name="children" />' in failing_converter.staged_xhtml["100"]
