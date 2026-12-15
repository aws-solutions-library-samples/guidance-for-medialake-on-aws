"""``list_available_sources`` — the store's Sources a person can choose to watch.

Read page by page from ``GET /sources``. ``query`` keeps the Sources whose label or
id contains it (case-insensitive) — the store's own ``label`` filter is an exact match,
which a search box cannot use, and it has no id filter at all. A Source that another Source collects (a split source's
per-essence video or audio Source, ``collected_by`` set) is part of that Source, not a
source of its own, and is left out.

A Source this deployment created for a derived asset (the Default TAMS Pipeline's
``derived-source-write`` node, ``shared_utilities.tams.derived_source``: its
``medialake.deployment`` tag is this deployment's) is already an asset here. Its top
Source is listed with ``createdByMediaLake`` (``assetId`` when the asset is in this
tenant, ``originLabel``, ``originSourceRef``, and the derived range as ``cutStart`` and
``cutEnd``, the keys the picker already reads), so the picker shows it as a derived asset
and does not offer it; its member Sources are left out. A Source another Media Lake
deployment created is listed like any other.

The cursor is opaque to the caller: the store's page key plus how many matches of that
page were already answered, so a page split across two answers loses nothing.
"""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any

from errors import invalid
from shared_utilities.tams.derived_source import (
    ROLE_DERIVED,
    ROLE_MEMBER,
    TAG_ASSET_ID,
    TAG_DERIVED_END,
    TAG_DERIVED_START,
    TAG_ORIGIN_LABEL,
    TAG_ORIGIN_SOURCE_ID,
    TAG_ROLE,
    TAG_TENANT_ID,
    DerivedSourceContext,
)
from shared_utilities.tams.derived_source import created_by_this_deployment as _ours

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
#: Store pages one answer may read while filtering, so a rare match never makes an
#: unbounded scan; the cursor resumes where the read stopped.
MAX_STORE_PAGES = 10
STORE_PAGE_SIZE = 300


def _tag(tags: Any, name: str) -> str | None:
    value = (tags or {}).get(name)
    if isinstance(value, list | tuple):
        value = value[0] if value else None
    return value if isinstance(value, str) and value else None


def catalog_marker(source: Any, ctx: DerivedSourceContext) -> dict[str, Any] | None:
    """``createdByMediaLake`` for "Add source": this deployment's derived Source only.

    ``assetId`` is named only when the derived asset is in this connector's tenant, so the
    picker links to an asset the reader can open.
    """
    if not _ours(source, ctx.deployment):
        return None
    tags = getattr(source, "tags", None) or {}
    if _tag(tags, TAG_ROLE) != ROLE_DERIVED:
        return None
    marker: dict[str, Any] = {}
    if _tag(tags, TAG_TENANT_ID) == ctx.tenant_id:
        marker["assetId"] = _tag(tags, TAG_ASSET_ID)
    for key, tag in (
        ("originLabel", TAG_ORIGIN_LABEL),
        ("originSourceRef", TAG_ORIGIN_SOURCE_ID),
        ("cutStart", TAG_DERIVED_START),
        ("cutEnd", TAG_DERIVED_END),
    ):
        value = _tag(tags, tag)
        if value is not None:
            marker[key] = value
    return marker


def _encode(page: str | None, skip: int) -> str:
    raw = json.dumps({"p": page, "s": skip}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(cursor: Any) -> tuple[str | None, int]:
    if cursor is None or cursor == "":
        return None, 0
    if not isinstance(cursor, str) or len(cursor) > 2048:
        raise invalid("cursor is not one this connector issued")
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        page, skip = data["p"], int(data["s"])
    except (binascii.Error, ValueError, KeyError, TypeError) as exc:
        raise invalid("cursor is not one this connector issued") from exc
    if (page is not None and not isinstance(page, str)) or skip < 0:
        raise invalid("cursor is not one this connector issued")
    return page, skip


def _limit(value: Any) -> int:
    if value is None:
        return DEFAULT_LIMIT
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise invalid("limit must be a positive whole number")
    return min(value, MAX_LIMIT)


def _query(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid("query must be text")
    return value.strip().casefold() or None


def _item(source: Any, ctx: DerivedSourceContext | None) -> dict[str, Any]:
    item: dict[str, Any] = {"sourceRef": source.id, "label": source.label or source.id}
    if source.description:
        item["description"] = source.description
    marker = catalog_marker(source, ctx) if ctx is not None else None
    if marker is not None:
        item["createdByMediaLake"] = marker
    return item


def _listed(source: Any, ctx: DerivedSourceContext | None) -> bool:
    """A Source of its own: not collected by another, and not a member Source of a
    derived asset's own store Source this deployment wrote."""
    if source.collected_by:
        return False
    tags = getattr(source, "tags", None) or {}
    return not (
        ctx is not None and _ours(source, ctx.deployment) and tags.get(TAG_ROLE) == ROLE_MEMBER
    )


def list_available_sources(
    client: Any,
    *,
    query: Any = None,
    cursor: Any = None,
    limit: Any = None,
    ctx: DerivedSourceContext | None = None,
) -> dict[str, Any]:
    wanted = _limit(limit)
    needle = _query(query)
    page, skip = _decode(cursor)
    items: list[dict[str, Any]] = []
    for _ in range(MAX_STORE_PAGES):
        answer = client.list_sources_page(limit=STORE_PAGE_SIZE, page=page)
        matches = [
            source
            for source in answer.items
            if _listed(source, ctx)
            and (
                needle is None
                or needle in (source.label or "").casefold()
                or needle in str(source.id).casefold()
            )
        ]
        remaining = matches[skip:]
        room = wanted - len(items)
        if len(remaining) > room:
            items.extend(_item(s, ctx) for s in remaining[:room])
            return {"items": items, "nextCursor": _encode(page, skip + room)}
        items.extend(_item(s, ctx) for s in remaining)
        skip = 0
        if answer.next_page is None:
            return {"items": items}
        page = answer.next_page
        if len(items) == wanted:
            break
    return {"items": items, "nextCursor": _encode(page, 0)}
