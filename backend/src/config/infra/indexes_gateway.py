"""Indexes Service gateway for Search Profile authoring.

The profile editor's Semantic channels picker needs the tenant's vector indexes. Reading
``GET /indexes/vector-indexes`` directly requires ``platform.indexes:read``, which a tenant
``*:*`` never holds (the platform carve-out), so only a platform admin could author a
semantic channel. Config reads the list server-to-server instead and serves the authoring
projection behind the same ``search:read`` gate as the field catalog.

Only what a channel is built from leaves this module: no physical index names, aliases,
buckets or error text. Those are the operator's business, not an author's.

Config time only; the search QUERY path never calls this.
"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger
from infra.sigv4 import signed_request

from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

#: Fields of a vector index record an author may see. Everything a channel is built from
#: (``vectorChannelFromIndex`` on the client) plus the display name and lifecycle state.
_AUTHORING_FIELDS = (
    "slug",
    "name",
    "description",
    "modality",
    "representation",
    "granularity",
    "embeddingSpace",
    "expectedModels",
    "status",
)

_MAX_PAGES = 5


class IndexesUnavailable(RuntimeError):
    """The Indexes Service could not be read; the caller answers 503, never an empty list.

    An empty list would read as "this tenant has no vector indexes", which is a different,
    actionable statement — conflating the two is how the editor said "could not be loaded"
    for a permission problem.
    """


def _project(record: dict[str, Any]) -> dict[str, Any]:
    out = {key: record.get(key) for key in _AUTHORING_FIELDS}
    geometry = record.get("geometry") or {}
    out["geometry"] = {"dimension": geometry.get("dimension")}
    return out


def authoring_vector_indexes(tenant_id: str) -> list[dict[str, Any]]:
    """The tenant's ACTIVE vector indexes, projected for the channel picker.

    Raises:
        IndexesUnavailable: No service URL, transport failure, or a non-2xx response.
    """
    if not base_url_configured():
        raise IndexesUnavailable("no Indexes Service URL is configured")

    base = get_base_url()
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(_MAX_PAGES):
        url = f"{base}/indexes/vector-indexes?status=active&limit=100"
        if cursor:
            from urllib.parse import quote  # noqa: PLC0415

            url = f"{url}&cursor={quote(cursor, safe='')}"
        try:
            response = signed_request("GET", url, tenant_id=tenant_id, timeout=5.0)
        except Exception as exc:  # noqa: BLE001
            raise IndexesUnavailable(f"transport failed: {exc}") from exc
        if response.status_code != 200:
            raise IndexesUnavailable(f"indexes service returned {response.status_code}")
        try:
            data = (json.loads(response.text).get("data") or {}) or {}
        except (ValueError, AttributeError) as exc:
            raise IndexesUnavailable(f"unparseable body: {exc}") from exc
        items.extend(_project(r) for r in data.get("items") or [] if isinstance(r, dict))
        cursor = (data.get("pagination") or {}).get("nextCursor")
        if not cursor:
            break
    return items
