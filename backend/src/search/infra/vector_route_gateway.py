"""Query a vector route, through the Indexes Service.

Search does NOT read the vector indexes from OpenSearch directly, and that is a
constraint rather than a preference. OpenSearch FGAC is granted per category role,
and the ``vectors`` category's role belongs to the Indexes Service — the same reason
pipeline nodes write vectors through the API instead of the cluster. Search holds
``platform.indexes:read`` and calls the route.

The route indirection is what makes this survive a revision cutover: the alias is
stable, and repointing it moves every reader — including this one — onto a new
index without a profile edit or a deploy.

**semantic retrieval)**
"""

from __future__ import annotations

import json
import time
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

__all__ = ["VectorRouteError", "query_route", "route_names"]


class VectorRouteError(RuntimeError):
    """Raised when a route cannot be queried. The reason reaches the channel outcome."""


def query_route(
    *,
    alias: str,
    vector: list[float],
    k: int,
    tenant_id: str,
    asset_ids: list[str] | None = None,
    timeout_seconds: float = 10.0,
) -> list[dict[str, Any]]:
    """Nearest neighbours for ``vector`` on the route ``alias``.

    Args:
        alias: The route alias the channel pins.
        vector: The query embedding, already in the index's space.
        k: Clip budget.
        tenant_id: Scopes the query. The Indexes Service filters on it INSIDE the
            k-NN clause, so this is not advisory.
        asset_ids: Optional restriction ("more like this, within these assets").
        timeout_seconds: Transport budget.

    Returns:
        Hit dicts as the API returns them: ``assetId``, ``score``, ``startSeconds``,
        ``endSeconds``, ``representation``, ``modality``, ``granularity``, ``key``.

    Raises:
        VectorRouteError: No Indexes Service URL configured, transport failed, or a
            non-2xx response.
    """
    if not base_url_configured():
        raise VectorRouteError(
            "no Indexes Service URL is configured, so a vector route cannot be queried"
        )

    from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy, and the test seam

    url = service_url(ServicePaths.INDEXES, f"/vector-routes/{alias}/query")
    headers = {
        "X-Source-Service": "search-service",
        "X-Tenant-ID": tenant_id,
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {"vector": vector, "k": k}
    if asset_ids:
        payload["assetIds"] = asset_ids

    try:
        response = signed_request(
            "POST", url, headers=headers, body=json.dumps(payload), timeout=timeout_seconds
        )
    except Exception as exc:  # noqa: BLE001
        raise VectorRouteError(f"route {alias!r} query failed in transport: {exc}") from exc

    if not 200 <= response.status_code < 300:
        # The statuses worth naming, because each has a different owner:
        #   403 — the service registry ceiling does not grant `platform.indexes:read`
        #   404 — no active route carries this alias (a profile pins a stale one)
        #   422 — the query vector's width does not match the index's geometry
        raise VectorRouteError(
            f"route {alias!r} query returned {response.status_code}: {(response.text or '')[:200]}"
        )

    data = (response.json() or {}).get("data") or {}
    hits = data.get("hits")
    if not isinstance(hits, list):
        raise VectorRouteError(f"route {alias!r} query returned no hits array")

    logger.debug(
        "Vector route queried",
        extra={"alias": alias, "k": k, "hits": len(hits), "strategy": data.get("strategy")},
    )
    return [hit for hit in hits if isinstance(hit, dict)]


#: Route display names change only when an operator renames an index, so a short
#: per-container cache keeps the "why these results" labels off the query's hot path.
_NAME_CACHE_TTL_SECONDS = 300.0
#: A FAILED lookup is remembered too, briefly. The lookup runs after retrieval on every
#: search, so without this an Indexes outage added the full lookup timeout to every
#: query for a label nobody needs - fail-open in correctness, fail-slow in latency.
_NAME_FAILURE_TTL_SECONDS = 30.0
_name_cache: dict[str, tuple[float, dict[str, str]]] = {}


def route_names(tenant_id: str, *, timeout_seconds: float = 2.0) -> dict[str, str]:
    """``{alias: display name}`` for the tenant's vector routes.

    Used only to LABEL plan channels ("Video · Visual · Segment (Marengo 3.5)" rather
    than ``vector-video-visual-segment-m35``), so it is fail-open: any transport or
    status failure returns an empty map and the plan keeps its channel ids. A label is
    never worth failing, or slowing, a search for.
    """
    now = time.monotonic()
    cached = _name_cache.get(tenant_id)
    if cached is not None and now < cached[0]:
        return cached[1]
    if not base_url_configured():
        return {}

    from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy, and the test seam

    url = service_url(ServicePaths.INDEXES, "/vector-routes?limit=100")
    headers = {"X-Source-Service": "search-service", "X-Tenant-ID": tenant_id}
    try:
        response = signed_request("GET", url, headers=headers, timeout=timeout_seconds)
        if not 200 <= response.status_code < 300:
            logger.info("Vector route names unavailable", extra={"status": response.status_code})
            _name_cache[tenant_id] = (now + _NAME_FAILURE_TTL_SECONDS, {})
            return {}
        items = ((response.json() or {}).get("data") or {}).get("items") or []
    except Exception as exc:  # noqa: BLE001 — labels are best-effort
        logger.info("Vector route names unavailable", extra={"error": str(exc)})
        _name_cache[tenant_id] = (now + _NAME_FAILURE_TTL_SECONDS, {})
        return {}

    names = {
        str(item["alias"]): str(item["name"])
        for item in items
        if isinstance(item, dict) and item.get("alias") and item.get("name")
    }
    _name_cache[tenant_id] = (now + _NAME_CACHE_TTL_SECONDS, names)
    return names
