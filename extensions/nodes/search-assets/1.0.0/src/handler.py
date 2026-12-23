"""search-assets 1.0.0 — run a Media Lake search and hand the hits to the next step.

``POST /search`` answers at most 100 hits a page and a cursor for the next. The node pages
until it holds ``limit`` hits (at most 1000) or the search has no more, then turns each hit
into an ``items`` entry. Assets only, unless ``include_moments`` asks for moments too.

How the route reads the request (``backend/src/search/api/routes/content_search.py``):

* ``types`` narrows the kinds the profile searches; ``["asset"]`` is "assets only".
  ``["asset", "segment"]`` adds moments. It never adds a kind the profile lacks.
* ``mergeMoments`` can only be switched OFF, so the node leaves it out: merged moments
  are what the search page shows too.
* ``semantic`` is sent only when the node is told on or off; absent, the profile decides.

``searchPlan.partial`` is the service's own signal that a channel did not answer; it is
passed through as ``partial``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.service_errors import (  # noqa: E402
    ServiceFailedError,
    error_for_response,
)
from medialake_node_core.service_urls import ServicePaths, service_url  # noqa: E402
from medialake_node_core.targets import to_items  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler", "hit_to_item", "parse_limit"]

logger = logging.getLogger(__name__)

PRESENTATION_KEYS = frozenset({"label"})

#: The route's own page ceiling (``_MAX_PAGE_SIZE``).
PAGE_SIZE = 100
MAX_LIMIT = 1000
DEFAULT_LIMIT = 50
#: shortcut: a hard stop on pages so a service that answers empty pages with a cursor
#: cannot loop. 1000 hits need 10 pages; the rest is slack for short pages. Raise it with
#: the manifest's timeout_seconds.
MAX_PAGES = 20
#: Above this the step fails: a result that is not inline would reach the next step as
#: "nothing wired". Same size as list-ops' inline limit.
INLINE_RESULT_BYTES = 128 * 1024

_NO_PROFILE_CODE = "PROFILE_UNAVAILABLE"


def parse_limit(raw: Any) -> int:
    """``limit`` as an int in 1..MAX_LIMIT; empty takes the default."""
    if raw is None or raw == "":
        return DEFAULT_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(
            f"search-assets: limit must be a whole number, got {raw!r}"
        ) from exc
    if value < 1 or value > MAX_LIMIT:
        raise NodeContractError(f"search-assets: limit must be 1 to {MAX_LIMIT}, got {value}")
    return value


def _purposes_of(hit: dict[str, Any]) -> list[str]:
    """Every purpose the hit's representations carry (an asset row, or a moment's owner)."""
    owner = hit.get("owningAsset") if isinstance(hit.get("owningAsset"), dict) else hit
    found: set[str] = {str(p) for p in owner.get("purposes") or () if p}
    for rep in owner.get("representations") or ():
        if isinstance(rep, dict):
            found.update(str(p) for p in rep.get("purposes") or () if p)
    return sorted(found)


def hit_to_item(hit: dict[str, Any], wanted_purposes: set[str] | None) -> dict[str, Any] | None:
    """One ``items`` entry for a search hit, or ``None`` when it is not kept.

    Not kept: a row with no asset (an entity), a kind that is neither asset nor moment, or
    a row with no wanted purpose. With ``wanted_purposes`` the entry's ``purposes`` is the
    matching subset, so a later step with ``scope: representations`` picks exactly those.
    Without it (``None``) ``purposes`` is empty and the later step's own settings decide. A
    given but empty set keeps no hit.
    """
    asset_id = hit.get("assetId")
    kind_raw = hit.get("documentKind")
    if not asset_id or kind_raw not in ("asset", "segment"):
        return None
    # An item names purposes only when the search itself was filtered by purposes, and then
    # only the matching ones. Purposes on an item beat a later node's own `purposes` setting,
    # so stamping every purpose of an unfiltered hit would widen what that node acts on.
    purposes: list[str] = []
    if wanted_purposes is not None:
        purposes = [p for p in _purposes_of(hit) if p in wanted_purposes]
        if not purposes:
            return None
    entries = to_items([{"asset_id": str(asset_id), "purposes": purposes}])
    item = entries[0]
    score = hit.get("score")
    item["kind"] = "moment" if kind_raw == "segment" else "asset"
    item["score"] = float(score) if isinstance(score, (int, float)) else None
    item["name"] = str(hit.get("title") or hit.get("assetTitle") or "")
    item["asset_type"] = str(hit.get("assetType") or "")
    item["purposes"] = purposes
    if item["kind"] == "moment":
        item["ref"] = {
            "segment_id": hit.get("segmentId"),
            "start_ms": hit.get("startMs"),
            "end_ms": hit.get("endMs"),
        }
    return item


def _filters(raw: Any) -> dict[str, Any] | None:
    if raw in (None, "", {}):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise NodeContractError("search-assets: filters is not valid JSON") from exc
    if not isinstance(raw, dict):
        raise NodeContractError("search-assets: filters must be an object")
    return raw or None


def _purposes(raw: Any) -> set[str] | None:
    """``None`` when not set (no filter); a set, possibly empty, when given.

    Given but empty keeps no hit, the same rule as an empty ``items``.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, str):
        raw = raw.split(",")
    return {str(p).strip() for p in raw or () if str(p).strip()}


def _request_body(config: dict[str, Any], *, page_size: int, cursor: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "q": str(config.get("query") or ""),
        "pageSize": page_size,
        "sort": str(config.get("sort") or "relevance"),
        "order": str(config.get("order") or "desc"),
        "types": ["asset", "segment"] if read_flag(config, "include_moments") else ["asset"],
    }
    profile = _profile(config)
    if profile:
        body["profileId"] = profile
    filters = _filters(config.get("filters"))
    if filters:
        body["filters"] = filters
    semantic = str(config.get("semantic") or "profile")
    if semantic in ("on", "off"):
        body["semantic"] = semantic == "on"
    if cursor:
        body["cursor"] = cursor
    return body


def _search_page(ctx: NodeContext, body: dict[str, Any]) -> dict[str, Any]:
    response = ctx.http.post(service_url(ServicePaths.SEARCH), json=body)
    if not 200 <= int(response.status_code) < 300:
        error = error_for_response(response, service="search", action="search assets")
        if isinstance(error, ServiceFailedError) and error.code == _NO_PROFILE_CODE:
            # A 5xx, but waiting does not publish a profile: do not retry.
            raise NodePermanentError(
                "search-assets: no search profile is available. Publish a profile and set "
                "the tenant default, or pick one in the node."
            ) from error
        raise error
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise NodeContractError("search-assets: the search answered without data.items")
    return data


def _profile(config: dict[str, Any]) -> str:
    """The profile the author named, stripped once; blank means none."""
    return str(config.get("profile") or "").strip()


def _check_profile_used(config: dict[str, Any], plan: dict[str, Any]) -> None:
    """Fail when the author named a profile and the search ran another one.

    The search route falls back to a default profile when the requested one is unknown or
    not selectable. The answer's ``searchPlan.profile.profileId`` names the profile it ran,
    so the node compares it with the one it asked for.
    """
    asked = _profile(config)
    if not asked:
        return
    profile = plan.get("profile") if isinstance(plan.get("profile"), dict) else {}
    used = str(profile.get("profileId") or "")
    if used != asked:
        raise NodePermanentError(
            f"search-assets: the search profile {asked!r} is not available (the search used "
            f"{used or 'no named profile'!r}). Publish that profile or pick another one in the node."
        )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001 — config-driven
    """Page ``POST /search`` up to ``limit`` hits and emit them as items."""
    config = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    if ctx.http is None:
        raise NodePermanentError("search-assets: the platform HTTP client is not configured")
    limit = parse_limit(config.get("limit"))
    wanted = _purposes(config.get("purposes"))

    hits: list[dict[str, Any]] = []
    cursor: str | None = None
    more = False
    partial = False
    pages = 0
    while len(hits) < limit and pages < MAX_PAGES:
        data = _search_page(
            ctx,
            _request_body(config, page_size=min(PAGE_SIZE, limit - len(hits)), cursor=cursor),
        )
        pages += 1
        plan = data.get("searchPlan") if isinstance(data.get("searchPlan"), dict) else {}
        if pages == 1:
            _check_profile_used(config, plan)
        hits.extend(h for h in data["items"] if isinstance(h, dict))
        partial = partial or bool(plan.get("partial"))
        pagination = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
        next_cursor = pagination.get("nextCursor")
        more = bool(pagination.get("hasMore")) and bool(next_cursor)
        if not more:
            break
        if next_cursor == cursor:  # a cursor that does not advance would loop
            more = False
            break
        cursor = str(next_cursor)
    # A page never returns more than asked; trim anyway so "up to limit" always holds.
    truncated = more or len(hits) > limit
    hits = hits[:limit]

    items = [it for it in (hit_to_item(h, wanted) for h in hits) if it is not None]
    count_moments = sum(1 for it in items if it["kind"] == "moment")
    if not items and read_flag(config, "fail_when_empty", False):
        raise NodePermanentError("search-assets: the search found nothing.")

    out: dict[str, Any] = {
        "items": items,
        "count_assets": len(items) - count_moments,
        "count_moments": count_moments,
        "truncated": truncated,
        "partial": partial,
    }
    size = len(json.dumps(items, separators=(",", ":"), default=str).encode())
    if size > INLINE_RESULT_BYTES:
        raise NodePermanentError(
            f"search-assets: {len(items)} hit(s) are {size} bytes, over the {INLINE_RESULT_BYTES} "
            "byte limit for one step. Lower limit."
        )
    (ctx.logger or logger).info(
        "search-assets: %d hit(s) over %d page(s)",
        len(items),
        pages,
        extra={"execution_id": ctx.execution_id, "correlation_id": ctx.correlation_id},
    )
    return NodeOutput(data=out)
