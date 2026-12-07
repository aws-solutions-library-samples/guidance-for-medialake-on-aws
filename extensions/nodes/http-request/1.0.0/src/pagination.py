"""Pagination for http-request 1.1.0 — pure, no I/O.

Servers page in a handful of ways, and the response says which:

``link_header``
    RFC 8288 ``Link: <…>; rel="next"`` (GitHub, GitLab).
``next_url``
    A next-page URL in the body (``next``, ``links.next``, ``paging.next``, ``@odata.nextLink``).
``cursor``
    A token in the body sent back as a query parameter (``next_cursor``, ``nextToken``,
    ``NextToken``, ``cursor``, ``continuation``, ``pageToken``; Stripe's ``has_more`` with the
    last item's id as ``starting_after``).
``page``
    A page number or offset query parameter, stopping on an empty or short page or a known
    total.

:func:`detect` reads the FIRST response (status, headers, body) and returns the style it
shows plus the settings it inferred, so ``mode: auto`` needs nothing more from the author;
an explicit mode with explicit settings always wins. :func:`next_request` turns one page
into the next request, or ``None`` when there are no more.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field, replace
from typing import Any

__all__ = ["MODES", "PageStyle", "detect", "extract_items", "next_request", "parse_link_header"]

MODES = ("none", "auto", "link_header", "next_url", "cursor", "page")

#: Where a next-page URL lives in a body, most specific first.
_NEXT_URL_PATHS = (
    "links.next",
    "_links.next.href",
    "paging.next",
    "pagination.next",
    "meta.next",
    "@odata.nextLink",
    "next",
    "next_url",
    "nextUrl",
    "next_page_url",
)
#: Where a cursor lives in a body, and the query parameter it usually goes back as.
_CURSORS = (
    ("next_cursor", "cursor"),
    ("nextCursor", "cursor"),
    ("meta.next_cursor", "cursor"),
    ("response_metadata.next_cursor", "cursor"),
    ("pagination.next_cursor", "cursor"),
    ("nextToken", "nextToken"),
    ("NextToken", "NextToken"),
    ("nextPageToken", "pageToken"),
    ("continuation", "continuation"),
    ("cursor", "cursor"),
)
#: Where the page's items are, when the author did not say.
_ITEM_KEYS = ("items", "data", "results", "records", "values", "entries", "hits.hits", "value")
_PAGE_PARAMS = ("page", "page_number", "pageNumber", "p")
_OFFSET_PARAMS = ("offset", "skip", "start")
_LIMIT_PARAMS = ("per_page", "page_size", "pageSize", "limit", "size", "count")
_LINK = re.compile(r"<([^>]+)>\s*;\s*([^,]*)")


@dataclass(frozen=True)
class PageStyle:
    """How to page. ``mode`` is one of :data:`MODES` minus ``auto``."""

    mode: str = "none"
    #: next_url / cursor: where the value is in the body (dot path).
    path: str = ""
    #: cursor / page: the query parameter that carries it.
    param: str = ""
    #: page: ``number`` (1, 2, 3 …) or ``offset`` (0, n, 2n …).
    counter: str = "number"
    #: page: the first page's value, and the page size for offsets.
    start: int = 1
    size: int = 0
    #: Stripe-style: a boolean saying whether there is more (cursor = last item's ``id``).
    has_more_path: str = ""
    #: Where the items are in each page body ("" = the body is the list).
    items_path: str = ""
    detected: bool = False
    #: What detection saw, for the step output.
    evidence: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _get(data: Any, path: str) -> Any:
    if not path:
        return data
    if isinstance(data, dict) and path in data:
        # A key that itself contains a dot (``@odata.nextLink``).
        return data[path]
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def parse_link_header(value: str) -> dict[str, str]:
    """``rel`` → URL from an RFC 8288 ``Link`` header."""
    out: dict[str, str] = {}
    for url, params in _LINK.findall(value or ""):
        rel = re.search(r'rel\s*=\s*"?([^";]+)"?', params)
        if rel:
            for name in rel.group(1).split():
                out.setdefault(name.lower(), url.strip())
    return out


def extract_items(body: Any, items_path: str) -> list[Any] | None:
    """The page's items, or ``None`` when ``items_path`` names no list."""
    value = _get(body, items_path) if items_path else body
    return value if isinstance(value, list) else None


def _guess_items_path(body: Any) -> str:
    if isinstance(body, list):
        return ""
    for key in _ITEM_KEYS:
        if isinstance(_get(body, key), list):
            return key
    if isinstance(body, dict):
        lists = [k for k, v in body.items() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
    return ""


def detect(request_url: str, headers: dict[str, str], body: Any) -> PageStyle:
    """Infer the paging style from the first response. ``none`` when nothing shows."""
    items_path = _guess_items_path(body)
    links = parse_link_header(headers.get("link", ""))
    if "next" in links:
        return PageStyle(
            "link_header",
            items_path=items_path,
            detected=True,
            evidence='Link header with rel="next"',
        )
    if isinstance(body, dict):
        for path in _NEXT_URL_PATHS:
            value = _get(body, path)
            if isinstance(value, str) and value.startswith(("https://", "/", "?")):
                return PageStyle(
                    "next_url",
                    path=path,
                    items_path=items_path,
                    detected=True,
                    evidence=f"next-page URL at {path}",
                )
        if isinstance(body.get("has_more"), bool):
            return PageStyle(
                "cursor",
                param="starting_after",
                has_more_path="has_more",
                items_path=items_path or "data",
                detected=True,
                evidence="has_more with item ids (starting_after)",
            )
        for path, param in _CURSORS:
            value = _get(body, path)
            if isinstance(value, str | int) and value not in ("", 0):
                return PageStyle(
                    "cursor",
                    path=path,
                    param=param,
                    items_path=items_path,
                    detected=True,
                    evidence=f"cursor at {path}",
                )
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request_url).query))
    size = next((int(query[p]) for p in _LIMIT_PARAMS if str(query.get(p, "")).isdigit()), 0)
    for param in _PAGE_PARAMS:
        if str(query.get(param, "")).isdigit():
            return PageStyle(
                "page",
                param=param,
                counter="number",
                start=int(query[param]),
                size=size,
                items_path=items_path,
                detected=True,
                evidence=f"page number in ?{param}=",
            )
    for param in _OFFSET_PARAMS:
        if str(query.get(param, "")).isdigit() and size:
            return PageStyle(
                "page",
                param=param,
                counter="offset",
                start=int(query[param]),
                size=size,
                items_path=items_path,
                detected=True,
                evidence=f"offset in ?{param}= with a page size",
            )
    if isinstance(body, dict):
        for key in ("total_pages", "totalPages", "page_count", "last_page"):
            if isinstance(body.get(key), int) and body[key] > 1:
                return PageStyle(
                    "page",
                    param="page",
                    counter="number",
                    start=1,
                    items_path=items_path,
                    detected=True,
                    evidence=f"{key} in the body",
                    extra={"pages_key": key},
                )
    return PageStyle(
        "none",
        items_path=items_path,
        detected=True,
        evidence="no paging signal in the first response",
    )


def _with_query(url: str, **params: Any) -> str:
    parts = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
    query.update({k: str(v) for k, v in params.items()})
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def next_request(
    style: PageStyle,
    *,
    current_url: str,
    page_index: int,
    headers: dict[str, str],
    body: Any,
    items: list[Any],
) -> str | None:
    """The next page's URL, or ``None`` when this was the last page.

    ``page_index`` is 0 for the first page. A next URL may be relative; it is resolved
    against the current one (same-host enforcement is the caller's).
    """
    if style.mode == "link_header":
        nxt = parse_link_header(headers.get("link", "")).get("next")
        return urllib.parse.urljoin(current_url, nxt) if nxt else None
    if style.mode == "next_url":
        nxt = _get(body, style.path)
        return urllib.parse.urljoin(current_url, nxt) if isinstance(nxt, str) and nxt else None
    if style.mode == "cursor":
        if style.has_more_path:
            if _get(body, style.has_more_path) is not True or not items:
                return None
            last = items[-1]
            token = last.get("id") if isinstance(last, dict) else None
        else:
            token = _get(body, style.path)
        if token in (None, "", 0, False):
            return None
        return _with_query(current_url, **{style.param: token})
    if style.mode == "page":
        if not items:
            return None
        pages_key = style.extra.get("pages_key")
        total_pages = _get(body, pages_key) if pages_key else None
        if isinstance(total_pages, int) and page_index + style.start >= total_pages:
            return None
        if style.size and len(items) < style.size:
            return None
        if style.counter == "offset":
            step = style.size or len(items)
            return _with_query(current_url, **{style.param: style.start + (page_index + 1) * step})
        return _with_query(current_url, **{style.param: style.start + page_index + 1})
    return None


def explicit(config: dict[str, Any]) -> PageStyle | None:
    """The author's explicit style, or ``None`` for ``auto``/``none``/unset."""
    mode = str(config.get("paginate") or "none")
    if mode in ("none", "auto"):
        return None
    if mode not in MODES:
        raise ValueError(f"paginate must be one of {', '.join(MODES)}")
    style = PageStyle(
        mode,
        path=str(config.get("pageNextPath") or ""),
        param=str(config.get("pageParam") or ""),
        counter=str(config.get("pageCounter") or "number"),
        start=int(
            config.get("pageStart")
            if config.get("pageStart") not in (None, "")
            else (0 if config.get("pageCounter") == "offset" else 1)
        ),
        size=int(config.get("pageSize") or 0),
        items_path=str(config.get("itemsPath") or ""),
    )
    if mode == "next_url" and not style.path:
        raise ValueError("paginate next_url needs pageNextPath (where the next URL is in the body)")
    if mode == "cursor" and not (style.path and style.param):
        raise ValueError("paginate cursor needs pageNextPath and pageParam")
    if mode == "page" and not style.param:
        raise ValueError("paginate page needs pageParam")
    return style


def with_items_path(style: PageStyle, items_path: str) -> PageStyle:
    return replace(style, items_path=items_path) if items_path else style
