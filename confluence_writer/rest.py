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
"""Sequential Confluence REST v1 client with bounded downloads."""

from __future__ import annotations

import json
import logging
import re
import socket
import ssl
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Protocol, cast, final
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from confluence_writer.constants import (
    COUNT_PAGE_LIMIT,
    HTTP_TIMEOUT_SECONDS,
    MAX_JSON_RESPONSE_BYTES,
    MAX_REDIRECTS,
    PAGE_LIMIT,
)
from confluence_writer.models import (
    CatalogPageContract,
    RemoteAttachment,
    RemotePage,
    RemotePageContent,
)
from ingestion.credentials import SecretValue
from ingestion.scheduling import TransientIngestionError

_LOG = logging.getLogger("cortex.confluence_writer.rest")
_TRANSIENT_HTTP_STATUS = {408, 425, 429, 500, 502, 503, 504}
# URL encoding is not CQL escaping. A count query interpolates a space key and a
# page id into the query language itself, so both are matched against the shapes
# the configuration already guarantees before they are placed there.
_CQL_SPACE_KEY = re.compile(r"^[A-Za-z0-9._-]+$")
_CQL_PAGE_ID = re.compile(r"^[0-9]+$")
_REDIRECT_HTTP_STATUS = range(300, 400)
_PERMANENT_TRANSPORT_ERRORS = (ssl.SSLError, socket.gaierror, ConnectionRefusedError)
# SSLError subclasses that report a peer closing the stream, i.e. a reset.
_TRANSIENT_TLS_ERRORS = (ssl.SSLEOFError, ssl.SSLZeroReturnError)


class ConfluenceRestError(RuntimeError):
    """Raised for a permanent or malformed Confluence response."""


class ConfluenceAuthError(ConfluenceRestError):
    """Raised when Confluence rejects the supplied credential."""


class ConfluenceNotFoundError(ConfluenceRestError):
    """Raised when Confluence cannot find a requested page."""


class ConfluenceCapabilityError(ConfluenceRestError):
    """Raised when the deployment cannot answer a query this client depends on.

    This is permanent for a given server, so it must not be reported through the
    retryable remote path: a caller that retries it will fail identically forever.
    """


class HttpTransport(Protocol):
    """Minimal synchronous transport used by the sequential source adapter."""

    def get_json(self, uri: str, headers: Mapping[str, str]) -> dict[str, Any]:
        """Return one decoded JSON object."""
        ...

    def get_bytes(
        self,
        uri: str,
        headers: Mapping[str, str],
        *,
        maximum_bytes: int,
    ) -> bytes:
        """Return one response body no larger than the declared limit."""
        ...

    def get_redirect(self, uri: str, headers: Mapping[str, str]) -> str:
        """Return the Location value from one redirect response."""
        ...


class _NoRedirectHandler(HTTPRedirectHandler):
    """Expose a redirect response without following an unchecked origin."""

    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


@final
class UrlLibTransport:
    """Standard-library HTTP transport without implicit credential persistence."""

    def get_json(self, uri: str, headers: Mapping[str, str]) -> dict[str, Any]:
        """Read strict UTF-8 JSON while classifying retryable failures."""
        payload = self.get_bytes(uri, headers, maximum_bytes=MAX_JSON_RESPONSE_BYTES)
        try:
            value = json.loads(payload.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConfluenceRestError("Confluence returned invalid UTF-8 JSON.") from exc
        if not isinstance(value, dict):
            raise ConfluenceRestError("Confluence returned a non-object JSON response.")
        return cast(dict[str, Any], value)

    @staticmethod
    def _origin_of(uri: str) -> str:
        parsed = urlsplit(uri)
        return f"{parsed.scheme.casefold()}://{parsed.netloc.casefold()}"

    def _open_same_origin(self, uri: str, headers: Mapping[str, str]) -> Any:
        """Follow bounded redirects, refusing every hop that leaves the first origin.

        The default urllib opener replays all request headers, Authorization
        included, to whatever host a redirect names. The bearer credential must
        only ever reach the origin the operator allowlisted, so redirects are
        resolved here and validated before the request is sent again.
        """
        opener = build_opener(_NoRedirectHandler())
        origin = self._origin_of(uri)
        current = uri
        for _ in range(MAX_REDIRECTS + 1):
            request = Request(current, headers=dict(headers), method="GET")
            try:
                return opener.open(request, timeout=HTTP_TIMEOUT_SECONDS)  # noqa: S310
            except HTTPError as exc:
                if exc.code not in _REDIRECT_HTTP_STATUS:
                    raise
                location = exc.headers.get("Location")
                if not isinstance(location, str) or not location:
                    raise ConfluenceRestError(
                        "Confluence returned a redirect without a Location."
                    ) from exc
                target = urljoin(current, location)
                if self._origin_of(target) != origin:
                    _LOG.error(
                        "confluence_redirect_refused origin=%s target_origin=%s",
                        origin,
                        self._origin_of(target),
                    )
                    raise ConfluenceRestError(
                        "Confluence redirected an authenticated request to another origin."
                    ) from exc
                current = target
        raise ConfluenceRestError("Confluence exceeded the redirect limit.")

    def get_bytes(
        self,
        uri: str,
        headers: Mapping[str, str],
        *,
        maximum_bytes: int,
    ) -> bytes:
        """Read a bounded response and never include authentication in errors."""
        try:
            with self._open_same_origin(uri, headers) as response:
                declared = response.headers.get("Content-Length")
                if declared is not None and int(declared) > maximum_bytes:
                    raise ConfluenceRestError("Confluence response exceeds the configured limit.")
                payload = cast(bytes, response.read(maximum_bytes + 1))
        except HTTPError as exc:
            self._raise_http_error(exc)
        except (URLError, TimeoutError, OSError) as exc:
            raise _transport_error(exc) from exc
        except ValueError as exc:
            raise ConfluenceRestError("Confluence returned an invalid Content-Length.") from exc
        if len(payload) > maximum_bytes:
            raise ConfluenceRestError("Confluence response exceeds the configured limit.")
        return payload

    def get_redirect(self, uri: str, headers: Mapping[str, str]) -> str:
        """Read one Location header without following it automatically."""
        request = Request(uri, headers=dict(headers), method="GET")
        try:
            opener = build_opener(_NoRedirectHandler())
            with opener.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
                final_uri = cast(str, response.geturl())
        except HTTPError as exc:
            if 300 <= exc.code < 400:
                location = exc.headers.get("Location")
                if isinstance(location, str) and location:
                    return location
                raise ConfluenceRestError(
                    "Confluence tiny link redirect omitted Location."
                ) from exc
            self._raise_http_error(exc)
            raise AssertionError("unreachable")
        except (URLError, TimeoutError, OSError) as exc:
            raise _transport_error(exc) from exc
        if final_uri == uri:
            raise ConfluenceRestError("Confluence tiny link did not redirect.")
        return final_uri

    @staticmethod
    def _raise_http_error(exc: HTTPError) -> None:
        if exc.code in {401, 403}:
            raise ConfluenceAuthError(
                f"Confluence rejected authentication with HTTP status {exc.code}."
            ) from exc
        if exc.code == 404:
            raise ConfluenceNotFoundError("Confluence page was not found.") from exc
        if exc.code in _TRANSIENT_HTTP_STATUS:
            raise TransientIngestionError(
                f"Confluence returned transient HTTP status {exc.code}."
            ) from exc
        raise ConfluenceRestError(f"Confluence returned HTTP status {exc.code}.") from exc


def _transport_error(exc: OSError) -> Exception:
    """Classify a transport failure by its cause, never by its wrapper.

    A rejected certificate, an unresolvable host or a refused connection does
    not recover by waiting, so retrying it only delays the real diagnosis.
    Timeouts, resets and a TLS stream closed mid-handshake stay transient.
    """
    reason: object = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(reason, _TRANSIENT_TLS_ERRORS):
        return TransientIngestionError("Confluence request failed transiently.")
    if isinstance(reason, _PERMANENT_TRANSPORT_ERRORS):
        return ConfluenceRestError(
            f"Confluence could not be reached ({type(reason).__name__}). Check base_url, "
            "the proxy and certificate trust; retrying will not help."
        )
    return TransientIngestionError("Confluence request failed transiently.")


def _object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfluenceRestError(f"Confluence response field '{label}' must be an object.")
    return cast(dict[str, Any], value)


def _list(value: object, label: str) -> list[object]:
    if not isinstance(value, list):
        raise ConfluenceRestError(f"Confluence response field '{label}' must be an array.")
    return cast(list[object], value)


def _string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfluenceRestError(f"Confluence response field '{label}' must be a string.")
    return value


def _string_allow_empty(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise ConfluenceRestError(f"Confluence response field '{label}' must be a string.")
    return value


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _datetime(value: object, label: str) -> datetime | None:
    if value is None:
        return None
    raw = _string(value, label)
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ConfluenceRestError(f"Confluence field '{label}' is not RFC 3339.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ConfluenceRestError(f"Confluence field '{label}' lacks a UTC offset.")
    return parsed


class ConfluenceRestClient:
    """Enumerate and download one allowlisted Confluence source sequentially."""

    def __init__(
        self,
        base_url: str,
        secret: SecretValue,
        *,
        transport: HttpTransport | None = None,
    ) -> None:
        """Bind an ephemeral bearer value to a source origin."""
        self._base_url = base_url.rstrip("/")
        self._origin = self._origin_of(self._base_url)
        self._headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {secret.reveal()}",
        }
        self._transport = UrlLibTransport() if transport is None else transport

    @staticmethod
    def _origin_of(uri: str) -> str:
        parsed = urlsplit(uri)
        return f"{parsed.scheme}://{parsed.netloc}"

    def _resolve(self, link: str, *, current: str | None = None) -> str:
        base = self._base_url + "/" if current is None else current
        resolved = urljoin(base, link)
        if self._origin_of(resolved) != self._origin:
            raise ConfluenceRestError("Confluence response link changed origin.")
        return resolved

    def _api_uri(self, relative: str) -> str:
        return self._base_url + "/" + relative.lstrip("/")

    def page_catalog(
        self,
        space_key: str,
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[CatalogPageContract, ...]:
        """Read a bounded complete tree, rejecting cycles and incomplete ancestor data.

        This reads the content listing rather than the search index on purpose. Measured
        against the deployment, the index misses pages the listing returns: two current
        pages of a 5918 page space were absent from it, and a tree picker that cannot show
        a page cannot let anyone select it. The index is not merely behind, so a retry
        would not settle the difference.

        The space expansion is not requested. The query already filters on the space, so
        it only fed an assertion that could never fire, while the server clamps a page of
        results from 250 to 200 as soon as an expansion is present and the ancestors are
        needed. Dropping it removes about a fifth of the wall clock on a large space.
        """
        from confluence_writer.constants import CATALOG_PAGE_LIMIT

        total = self._catalog_total(space_key) if on_progress is not None else None
        uri: str | None = self._api_uri(
            "rest/api/content"
            f"?spaceKey={quote(space_key, safe='')}"
            "&type=page&status=current&expand=ancestors"
            f"&limit={PAGE_LIMIT}"
        )
        visited: set[str] = set()
        pages: dict[str, CatalogPageContract] = {}
        while uri is not None:
            if uri in visited:
                raise ConfluenceRestError("Confluence catalogue pagination returned a cycle.")
            visited.add(uri)
            payload = self._transport.get_json(uri, self._headers)
            for raw in _list(payload.get("results"), "results"):
                value = _object(raw, "results[]")
                page = self._parse_page(value, space_key)
                ancestors = tuple(
                    _string(_object(item, "ancestor").get("id"), "ancestor.id")
                    for item in _list(value.get("ancestors"), "ancestors")
                )
                if (
                    not page.page_id.isascii()
                    or not page.page_id.isdigit()
                    or page.page_id in pages
                    or page.page_id in ancestors
                    or len(set(ancestors)) != len(ancestors)
                    or any(not item.isascii() or not item.isdigit() for item in ancestors)
                ):
                    raise ConfluenceRestError("Confluence catalogue has invalid page identities.")
                pages[page.page_id] = CatalogPageContract(
                    page_id=page.page_id, title=page.title, ancestor_ids=ancestors
                )
                if len(pages) > CATALOG_PAGE_LIMIT:
                    raise ConfluenceRestError("Confluence catalogue exceeds the supported size.")
            if on_progress is not None and total is not None:
                on_progress(min(len(pages), total), total)
            next_link = _optional_string(_object(payload.get("_links", {}), "_links").get("next"))
            uri = None if next_link is None else self._resolve(next_link, current=uri)
        if on_progress is not None and total is not None:
            # The listing can return more pages than the index counted, so the last record
            # states the real total rather than leaving the caller short of its own end.
            on_progress(max(len(pages), total), max(len(pages), total))
        _LOG.info(
            "confluence_catalog_enumerated space_key=%s pages=%d requests=%d",
            space_key,
            len(pages),
            len(visited),
        )
        return tuple(pages.values())

    @staticmethod
    def _cql_space_key(space_key: str) -> str:
        """Return one space key safe to place inside a CQL string literal."""
        if not _CQL_SPACE_KEY.fullmatch(space_key):
            raise ConfluenceRestError("Confluence space key is not safe inside a CQL query.")
        return space_key

    @staticmethod
    def _cql_page_id(page_id: str) -> str:
        """Return one page id safe to place inside a CQL clause."""
        if not _CQL_PAGE_ID.fullmatch(page_id):
            raise ConfluenceRestError("Confluence page id is not safe inside a CQL query.")
        return page_id

    def _count(self, cql: str, *, subject: str) -> int:
        """Read one indexed total without paging through the matching content.

        The query carries no `status` clause: the measured deployment answers one with
        HTTP 400, because CQL exposes no such field. Whether CQL therefore counts the
        same set as the `status=current` listing is an assumption, not a measurement.
        It held for one 41-page space, where a count and a full enumeration agreed.
        """
        uri = self._api_uri(
            f"rest/api/content/search?cql={quote(cql, safe='')}&limit={COUNT_PAGE_LIMIT}"
        )
        payload = self._transport.get_json(uri, self._headers)
        total = payload.get("totalSize")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise ConfluenceCapabilityError(
                f"Confluence returned no usable total for {subject}. This deployment does "
                "not answer the indexed scope count, so the scope cannot be measured."
            )
        return total

    def _catalog_total(self, space_key: str) -> int | None:
        """Return an indexed page count to measure progress against, or None.

        A caller that cannot be told how far along a read is has no honest choice but to
        kill it at a fixed delay. One indexed count buys that denominator for well under a
        second. It is only an estimate, and a deployment that cannot answer it must still
        get its catalogue, so every failure here means progress goes unreported.
        """
        try:
            return self.count_pages(space_key)
        except ConfluenceRestError:
            _LOG.info("confluence_catalog_total_unavailable space_key=%s", space_key)
            return None

    def count_pages(self, space_key: str) -> int:
        """Count the current pages of one space with a single request.

        The scope preview needs the number and never the pages themselves. Paging
        the whole space to reach it cost minutes on a large space, which is why the
        preview could not return inside a caller's timeout.
        """
        count = self._count(
            f'space="{self._cql_space_key(space_key)}" and type=page',
            subject=f"space {space_key}",
        )
        _LOG.info("confluence_space_counted space_key=%s pages=%d", space_key, count)
        return count

    def count_subtree(self, root_id: str, expected_space: str) -> int:
        """Count the current descendant pages of one root with a single request.

        A count cannot inspect a page, so the cross-space check that reading every
        descendant performs is unavailable here. The space clause narrows the query
        instead, which silently excludes a foreign descendant rather than refusing it:
        the preview can therefore measure a subtree that the sync path, which keeps
        the enumeration and its refusal, will later decline to collect.
        """
        cql = (
            f"ancestor={self._cql_page_id(root_id)} and type=page "
            f'and space="{self._cql_space_key(expected_space)}"'
        )
        count = self._count(cql, subject=f"the subtree of page {root_id}")
        _LOG.info(
            "confluence_subtree_counted root_id=%s space_key=%s pages=%d",
            root_id,
            expected_space,
            count,
        )
        return count

    def _collect_paginated_pages(
        self, initial_uri: str, expected_space: str | None
    ) -> tuple[tuple[RemotePage, ...], int]:
        """Follow every `_links.next` cursor once and return ``(pages, request_count)``."""
        uri: str | None = initial_uri
        visited: set[str] = set()
        pages: list[RemotePage] = []
        while uri is not None:
            if uri in visited:
                raise ConfluenceRestError("Confluence pagination returned a cycle.")
            visited.add(uri)
            payload = self._transport.get_json(uri, self._headers)
            for raw in _list(payload.get("results"), "results"):
                pages.append(self._parse_page(_object(raw, "results[]"), expected_space))
            links = _object(payload.get("_links", {}), "_links")
            next_link = _optional_string(links.get("next"))
            uri = None if next_link is None else self._resolve(next_link, current=uri)
        return tuple(pages), len(visited)

    def enumerate_pages(self, space_key: str) -> tuple[RemotePage, ...]:
        """Follow every `_links.next` page at the fixed measured cadence."""
        uri = self._api_uri(
            "rest/api/content"
            f"?spaceKey={quote(space_key, safe='')}"
            "&type=page&status=current"
            "&expand=version,history.lastUpdated,history.createdBy,ancestors"
            f"&limit={PAGE_LIMIT}"
        )
        pages, requests = self._collect_paginated_pages(uri, space_key)
        _LOG.info(
            "confluence_space_enumerated space_key=%s pages=%d requests=%d",
            space_key,
            len(pages),
            requests,
        )
        return pages

    def enumerate_subtree(self, root_id: str, expected_space: str) -> tuple[RemotePage, ...]:
        """Enumerate every current descendant page of one root at the fixed cadence.

        Kazan answers `content/{id}/descendant/page` with HTTP 500 on the measured
        deployment, so the subtree is read through the CQL ancestor search instead.
        """
        cql = f"ancestor={self._cql_page_id(root_id)} and type=page"
        uri = self._api_uri(
            "rest/api/content/search"
            f"?cql={quote(cql, safe='')}"
            "&expand=space,version,history.lastUpdated,history.createdBy,ancestors"
            f"&limit={PAGE_LIMIT}"
        )
        pages, requests = self._collect_paginated_pages(uri, expected_space)
        _LOG.info(
            "confluence_subtree_enumerated root_id=%s space_key=%s pages=%d requests=%d",
            root_id,
            expected_space,
            len(pages),
            requests,
        )
        return pages

    def child_pages(self, page_id: str, expected_space: str) -> tuple[RemotePage, ...]:
        """Return direct child pages of one page."""
        uri = self._api_uri(
            f"rest/api/content/{quote(page_id, safe='')}/child/page"
            "?expand=space,version,history.lastUpdated,history.createdBy,ancestors"
            f"&limit={PAGE_LIMIT}"
        )
        pages, _ = self._collect_paginated_pages(uri, expected_space)
        return pages

    def get_page_by_id(self, page_id: str) -> RemotePage:
        """Fetch one page by numeric ID and retain its declared space."""
        uri = self._api_uri(
            f"rest/api/content/{quote(page_id, safe='')}"
            "?expand=space,version,history.lastUpdated,history.createdBy"
        )
        payload = self._transport.get_json(uri, self._headers)
        _object(payload.get("space"), "space")
        page = self._parse_page(payload, None)
        if page.page_id != page_id:
            raise ConfluenceRestError("Confluence returned a different page ID.")
        return page

    def get_space_homepage(self, space_key: str) -> RemotePage:
        """Resolve an allowlisted space through its declared homepage."""
        uri = self._api_uri(f"rest/api/space/{quote(space_key, safe='')}?expand=homepage")
        payload = self._transport.get_json(uri, self._headers)
        if _string(payload.get("key"), "space.key") != space_key:
            raise ConfluenceRestError("Confluence returned another space.")
        homepage = _object(payload.get("homepage"), "homepage")
        page_id = _string(homepage.get("id"), "homepage.id")
        if not page_id.isascii() or not page_id.isdigit():
            raise ConfluenceRestError("Confluence homepage ID must be numeric.")
        return self.get_page(page_id, space_key)

    def ancestor_ids(self, page_id: str) -> tuple[str, ...]:
        """Return the ancestor page IDs of one page, closest root first."""
        uri = self._api_uri(f"rest/api/content/{quote(page_id, safe='')}?expand=ancestors")
        payload = self._transport.get_json(uri, self._headers)
        return tuple(
            _string(_object(raw, "ancestors[]").get("id"), "ancestors[].id")
            for raw in _list(payload.get("ancestors", []), "ancestors")
        )

    def get_page(self, page_id: str, expected_space: str) -> RemotePage:
        """Fetch one selected page and validate its declared space before staging."""
        page = self.get_page_by_id(page_id)
        if page.space_key != expected_space:
            raise ConfluenceRestError("Confluence returned a page from another space.")
        return page

    def find_page(self, space_key: str, title: str) -> RemotePage:
        """Resolve one exact current page by allowlisted space key and title."""
        uri = self._api_uri(
            "rest/api/content"
            f"?spaceKey={quote(space_key, safe='')}"
            f"&title={quote(title, safe='')}"
            "&type=page&status=current"
            "&expand=space,version,history.lastUpdated,history.createdBy"
            "&limit=2"
        )
        payload = self._transport.get_json(uri, self._headers)
        candidates = [
            self._parse_page(_object(raw, "results[]"), space_key)
            for raw in _list(payload.get("results"), "results")
        ]
        exact = [page for page in candidates if page.title == title]
        if not exact:
            raise ConfluenceNotFoundError("Confluence page was not found.")
        if len(exact) != 1:
            raise ConfluenceRestError("Confluence returned multiple exact page matches.")
        return exact[0]

    def resolve_tiny_link(self, uri: str) -> str:
        """Return one same-origin tiny-link redirect target."""
        tiny_uri = self._resolve(uri)
        location = self._transport.get_redirect(tiny_uri, self._headers)
        return self._resolve(location, current=tiny_uri)

    def _parse_page(self, value: dict[str, Any], expected_space: str | None) -> RemotePage:
        page_id = _string(value.get("id"), "id")
        title = _string(value.get("title"), "title")
        default_space = {} if expected_space is None else {"key": expected_space}
        space = _object(value.get("space", default_space), "space")
        space_key = _string(space.get("key"), "space.key")
        if expected_space is not None and space_key != expected_space:
            raise ConfluenceRestError("Confluence returned a page from another space.")
        version = _object(value.get("version", {}), "version")
        version_number = version.get("number", 1)
        if type(version_number) is not int or version_number < 1:
            raise ConfluenceRestError("Confluence version.number must be a positive integer.")
        history = _object(value.get("history", {}), "history")
        last_updated = _object(history.get("lastUpdated", {}), "history.lastUpdated")
        author_object = last_updated.get("by", version.get("by"))
        author = None
        if author_object is not None:
            author = _optional_string(_object(author_object, "author").get("displayName"))
        links = _object(value.get("_links", {}), "_links")
        webui = _optional_string(links.get("webui"))
        canonical = self._api_uri(f"pages/{quote(page_id, safe='')}")
        if webui is not None:
            canonical = self._resolve(webui)
        ancestors = value.get("ancestors")
        parent_id: str | None = None
        if isinstance(ancestors, list) and ancestors:
            last_ancestor = ancestors[-1]
            if isinstance(last_ancestor, dict):
                parent_id = _optional_string(last_ancestor.get("id"))
        return RemotePage(
            page_id=page_id,
            title=title,
            space_key=space_key,
            version_number=version_number,
            version_when=_datetime(version.get("when"), "version.when"),
            last_updated=_datetime(last_updated.get("when"), "history.lastUpdated.when"),
            author=author,
            occurred_at=_datetime(history.get("createdDate"), "history.createdDate"),
            canonical_uri=canonical,
            parent_id=parent_id,
        )

    def page_content(self, page_id: str) -> RemotePageContent:
        """Download XHTML and enumerate attachment descriptors for one changed page."""
        uri = self._api_uri(f"rest/api/content/{quote(page_id, safe='')}?expand=body.storage")
        payload = self._transport.get_json(uri, self._headers)
        body = _object(payload.get("body"), "body")
        storage = _object(body.get("storage"), "body.storage")
        xhtml = _string_allow_empty(storage.get("value"), "body.storage.value")
        return RemotePageContent(xhtml=xhtml, attachments=self._attachments(page_id))

    def _attachments(self, page_id: str) -> tuple[RemoteAttachment, ...]:
        uri: str | None = self._api_uri(
            f"rest/api/content/{quote(page_id, safe='')}/child/attachment?limit={PAGE_LIMIT}"
        )
        attachments: list[RemoteAttachment] = []
        visited: set[str] = set()
        while uri is not None:
            if uri in visited:
                raise ConfluenceRestError("Confluence attachment pagination returned a cycle.")
            visited.add(uri)
            payload = self._transport.get_json(uri, self._headers)
            for raw in _list(payload.get("results"), "results"):
                value = _object(raw, "results[]")
                extensions = _object(value.get("extensions", {}), "extensions")
                metadata = _object(value.get("metadata", {}), "metadata")
                links = _object(value.get("_links", {}), "_links")
                raw_size = extensions.get("fileSize", 0)
                if type(raw_size) is not int or raw_size < 0:
                    raise ConfluenceRestError(
                        "Attachment fileSize must be a non-negative integer."
                    )
                file_name = _string(value.get("title"), "attachment.title")
                media_type = _optional_string(metadata.get("mediaType")) or (
                    "application/octet-stream"
                )
                attachments.append(
                    RemoteAttachment(
                        attachment_id=_string(value.get("id"), "attachment.id"),
                        file_name=file_name,
                        media_type=media_type,
                        file_size=raw_size,
                        download_uri=self._resolve(
                            _string(links.get("download"), "attachment._links.download")
                        ),
                        is_drawio_source=file_name.casefold().endswith((".drawio", ".xml")),
                    )
                )
            links = _object(payload.get("_links", {}), "_links")
            next_link = _optional_string(links.get("next"))
            uri = None if next_link is None else self._resolve(next_link, current=uri)
        return tuple(attachments)

    def download_attachment(self, attachment: RemoteAttachment, *, maximum_bytes: int) -> bytes:
        """Download one attachment after validating declared and actual size."""
        if attachment.file_size > maximum_bytes:
            raise ConfluenceRestError("Attachment exceeds the configured maximum size.")
        return self._transport.get_bytes(
            attachment.download_uri,
            self._headers,
            maximum_bytes=maximum_bytes,
        )


__all__ = [
    "ConfluenceAuthError",
    "ConfluenceNotFoundError",
    "ConfluenceRestClient",
    "ConfluenceRestError",
    "HttpTransport",
    "UrlLibTransport",
]
