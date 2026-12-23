"""Segment namespace DISPLAY records, read from the Schema Service and cached.

Why this is a second resolver rather than a field on the existing one: the
namespace ``/config`` endpoint the Asset Service already reads is deliberately
POLICY only — ``writeMode``, thresholds, gate flags, bindings. It carries no
``displayName``, ``group``, ``order``, ``icon``, ``color`` or ``levels``, and
widening a policy contract to carry presentation would couple a hot write-path
read to a cosmetic one.

So this reads the LIST endpoint the frontend already uses
(``GET schemas/blocks?scope=asset&plane=segment``) and caches it per tenant.
The result is presentation-only: schema bindings and write policy always come
from the short-TTL config resolver used by the edit command. In particular,
``latestMajor`` on the display list may be a draft and must never authorize an
edit against a contract whose active major is older.

WHY IT IS SAFE TO CACHE FOR LONGER THAN THE CONFIG RESOLVER
-----------------------------------------------------------
The config resolver's TTL is short (60s) because write_mode is a governance
decision: a stale ``direct`` would let a write bypass a gate an operator just
turned on. Nothing here gates anything. A stale display record means a lane shows
its previous name or colour for a few minutes, so the horizon is chosen for
churn, not for safety.

DEGRADATION IS DECORATION, NEVER A GATE
---------------------------------------
Every failure — timeout, 5xx, 403, no base URL configured — returns an EMPTY
catalog, and the projection then falls back to a humanized namespace, the dotted
group prefix, and a token derived from the namespace hierarchy. The lane list
still renders. That mirrors the frontend contract this replaces, whose own
docstring says a 403 or a missing record "leaves lanes rendering their dotted
names — decoration, never a gate". Failing the marker-bar read because a
cosmetic overlay was unavailable would be strictly worse than rendering it plain.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from shared_utilities.request_context import get_request_context
from shared_utilities.service_urls import base_url_configured, get_base_url

logger = logging.getLogger(__name__)

#: Cache horizon. Display metadata is operator-authored and changes rarely; the
#: frontend caches the same read for 5 minutes.
CATALOG_CACHE_TTL_SECONDS: float = 300.0

#: One page is enough for every realistic tenant, and the endpoint caps at 100.
#: A tenant past that loses the OVERLAY for its least-significant namespaces,
#: not the namespaces themselves — they still render with derived names.
_PAGE_SIZE = 100

_CATALOG_PATH = f"/schemas/blocks?scope=asset&plane=segment&status=active&pageSize={_PAGE_SIZE}"

#: The subset of presentation fields the projection consumes. Copying only
#: these keeps a Schema Service field addition from silently widening this
#: response. Governance fields such as schema bindings and write mode are
#: intentionally excluded; the config resolver is their sole authority.
_RECORD_FIELDS = (
    "namespace",
    "displayName",
    "group",
    "groupOrder",
    "order",
    "icon",
    "color",
    "colorToken",
    "levels",
)

#: The display fields that arrive nested under a block's ``presentation`` and are FLATTENED into
#: the record. Flattened rather than passed through nested because the projection that consumes
#: these reads them flat, and rewriting that to reach one level deeper would spread a wire-shape
#: change into a renderer for no gain.
_PRESENTATION_FIELDS = (
    "group",
    "groupOrder",
    "order",
    "icon",
    "color",
    "colorToken",
    "levels",
)

#: The snake_case spelling of the two multi-word presentation fields, as the blocks list
#: returns them inside ``presentation``.
_SNAKE_PRESENTATION = {
    "groupOrder": "group_order",
    "colorToken": "color_token",
}


class SegmentNamespaceCatalogResolver:
    """Resolves per-tenant segment namespace display records, cached in-process.

    Args:
        http_client: Optional pre-built client exposing ``.get(path)`` (tests
            inject fakes). When omitted a SigV4-signed client is built lazily.
        ttl_seconds: Cache horizon (default 300s).
        clock: Injectable monotonic clock (tests fast-forward the TTL).
    """

    def __init__(
        self,
        *,
        http_client: Any = None,
        ttl_seconds: float = CATALOG_CACHE_TTL_SECONDS,
        clock: Any = time.monotonic,
    ) -> None:
        self._http = http_client
        self._ttl = ttl_seconds
        self._clock = clock
        # tenant_id -> (expires_at_monotonic, {namespace: record})
        self._cache: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}

    def _client(self) -> Any:
        if self._http is not None:
            return self._http
        if not base_url_configured():
            return None
        base_url = get_base_url()
        if not base_url:
            return None
        self._http = _SigV4NamespaceCatalogClient(base_url)
        return self._http

    def resolve(self) -> dict[str, dict[str, Any]]:
        """The ambient tenant's namespace records, keyed by namespace.

        Returns an empty mapping on any failure — see the module docstring.
        """
        tenant_id = get_request_context().tenant_id
        now = self._clock()
        cached = self._cache.get(tenant_id)
        if cached is not None and cached[0] > now:
            return cached[1]

        records = self._fetch()
        self._cache[tenant_id] = (now + self._ttl, records)
        return records

    def _fetch(self) -> dict[str, dict[str, Any]]:
        client = self._client()
        if client is None:
            # No base URL configured is a normal local/test state, not an error
            # worth a warning on every request.
            logger.debug("namespace catalog unavailable: no platform base URL")
            return {}
        try:
            response = client.get(_CATALOG_PATH)
            payload = response.json() or {}
        except Exception:  # noqa: BLE001 — decoration must never fail the read
            logger.warning(
                "namespace catalog read failed; marker bars will render with "
                "derived labels and colours",
                exc_info=True,
            )
            return {}

        return _index_records(payload)


def _index_records(payload: Any) -> dict[str, dict[str, Any]]:
    """Index a namespaces-list envelope by namespace, tolerating its shapes.

    The platform envelope is ``{"data": {"items": [...]}}``, but list endpoints
    have historically also returned a bare list or a top-level ``items``. Reading
    all three is cheaper than coupling this to one and having lane names silently
    vanish if the envelope helper changes.
    """
    if isinstance(payload, dict):
        data = payload.get("data", payload)
        if isinstance(data, dict):
            items = data.get("items") or data.get("namespaces") or []
        else:
            items = data or []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []

    records: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        namespace = item.get("namespace")
        if not isinstance(namespace, str) or not namespace:
            continue
        record = {field: item[field] for field in _RECORD_FIELDS if field in item}

        presentation = item.get("presentation")
        if isinstance(presentation, dict):
            for field in _PRESENTATION_FIELDS:
                # The blocks list serialises `presentation` with the domain model's
                # snake_case names (`group_order`, `color_token`), so a camelCase-only
                # read dropped them.
                key = field if field in presentation else _SNAKE_PRESENTATION.get(field)
                if key in presentation and field not in record:
                    record[field] = presentation[key]

        jobs = _held_jobs(presentation)
        if jobs:
            record["jobs"] = jobs
        # The field naming the ENTITY a row is about: the one that holds the `color_key` job.
        # Marker bars read it as the record's `colorBy`.
        if "color_key" in jobs:
            record["colorBy"] = jobs["color_key"]

        records[namespace] = record
    return records


def _held_jobs(presentation: Any) -> dict[str, str]:
    """Job -> the field that holds it, read off the block's ``field_display`` entries.

    A job is on the display entry and nowhere else (``{name, show, job}``), so a lane's title,
    confidence and colour key are read from the one list. Malformed entries are skipped; the
    first holder of a job wins, though the Schema Service refuses a job held twice.
    """
    if not isinstance(presentation, dict):
        return {}
    entries = presentation.get("field_display")
    if entries is None:
        entries = presentation.get("fieldDisplay")
    jobs: dict[str, str] = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        name, job = entry.get("name"), entry.get("job")
        if isinstance(name, str) and name and isinstance(job, str) and job:
            jobs.setdefault(job, name)
    return jobs


class _SigV4NamespaceCatalogClient:
    """SigV4-signed GET client for the Schema Service namespaces list.

    Same ``.get(path) -> response`` surface the resolver and its test fakes use.
    Sends the ambient tenant plus the source-service identity, because the shared
    API Gateway authorizer answers 401 to an unsigned service-to-service call and
    the NAMESPACE records are tenant-scoped.
    """

    def __init__(self, base_url: str, timeout: float = 5.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def get(self, path: str) -> Any:
        from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy (test seams)

        tenant_id = get_request_context().tenant_id
        response = signed_request(
            "GET",
            f"{self._base_url}{path}",
            headers={"X-Tenant-ID": tenant_id, "X-Source-Service": "asset-service"},
            timeout=self._timeout,
        )
        if not 200 <= response.status_code < 300:
            raise RuntimeError(
                f"schema-service namespace catalog read failed with HTTP {response.status_code}"
            )
        return response


def build_default_catalog_resolver() -> SegmentNamespaceCatalogResolver:
    """Build the module-default namespace catalog resolver for the Asset path."""
    return SegmentNamespaceCatalogResolver()
