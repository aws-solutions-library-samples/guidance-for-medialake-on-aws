"""Schema Service gateway — the DECLARED field catalog for profile authoring.

Resolves ``GET /v1/schemas/blocks/{blockId}/versions/{major}/artifact`` and reads the
compiled artifact's ``x-medialake-capabilities`` block, which carries each field's
declared search ceiling (``keywordEligible``, ``facetEligible``, ``sortable``,
``valueSuggestEligible``) plus its minted ``fieldId``.

WHY A CROSS-DOMAIN CALL HERE, AND ONLY HERE
-------------------------------------------
The projection's activated bindings are the wrong catalog for an author. They
describe what is currently *queryable*, which is a strict subset of what Schema
*declares* — on a freshly seeded tenant the projection binds 6 fields while Schema
declares 33. Offering only the 6 means an author can never reach ``Duration``,
``Codec``, ``Camera Make`` or any other declared field, so the profile editor can
only ever re-describe the seed.

This call is on the CONFIG path exclusively. The search query path resolves
profiles from Search's own event-fed projection and makes no synchronous
cross-domain call — so if the Schema Service is unavailable, profile
*authoring* degrades and search itself is untouched.

Degradation is explicit, not silent: an unreachable Schema Service yields the
projection-only catalog with ``schemaAvailable: false``, so the UI can say "showing
bound fields only" instead of quietly presenting a short list as complete.

"""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger
from infra.sigv4 import signed_request

from shared_utilities.service_urls import base_url_configured, get_base_url

logger = Logger(child=True)

# Endpoint resolution lives in shared_utilities.service_urls — the base URL
# already carries the /v1 stage, so the paths below are bare resource paths.

#: The V2 block collection. V1 addressed whole-asset schemas as the ``asset-schemas`` typed
#: sub-collection and derived ``(scope, grain)`` from that URL segment; V2 has ONE collection
#: and the filters below carry what the segment used to encode.
_BLOCKS = "blocks"

#: ``scope=asset`` + ``plane=asset`` is exactly what ``asset-schemas`` meant: the asset family,
#: on the whole-asset plane. Both filters are needed — ``scope`` alone would include
#: segment-plane lanes, whose fields belong to ``segment`` rather than this projection,
#: and ``plane`` alone would include entity, collection and relationship blocks, which became
#: creatable when scope was wired.
_ASSET_BLOCK_FILTERS = "scope=asset&plane=asset"

#: The SEEDED asset blocks, by NAMESPACE. ``descriptive.base`` applies to every asset; the
#: media-specific ones apply to their own type. All are offered because a profile spans an asset
#: library of mixed types — a video-only field simply resolves to nothing on an
#: image, which the publish gate reports as a degradation rather than an error.
#:
#: Two roles, both deliberate:
#:
#: 1. **Resolve order.** ``declared_fields`` dedupes by ``fieldId`` first-wins, so
#:    whichever schema is resolved first decides a composed field's displayName
#:    and declared ceiling. Discovery order comes from a DynamoDB index, which
#:    must not be allowed to decide that; resolving the seeded ids in THIS order
#:    first keeps the catalog deterministic.
#: 2. **Fallback.** When the listing call fails, these namespaces are resolved to their
#:    blocks through ``GET /schemas/blocks/by-namespace/{ns}`` and offered anyway. An
#:    incomplete picker is far better than a blank one.
#: Namespaces rather than ids, because a namespace IS the block's identity and the ids are
#: minted uuid4 literals nothing should hardcode. There is no ``document`` block in the seeded
#: catalog, so the tuple omits it — a fallback naming a block that does not exist would log a
#: resolve failure per call.
_SEEDED_ASSET_NAMESPACES: tuple[str, ...] = (
    "descriptive.base",
    "technical.general",
    "technical.video",
    "technical.image",
    "technical.audio",
    "technical.model",
    "subtitle.summary",
    "segmentation.objects",
    "segmentation.concepts",
)

#: Max page size the listing route honours (it clamps above this).
_LIST_PAGE_SIZE = 100

#: Page ceiling for cursor following — 1,000 asset schemas for one tenant. A
#: bound is needed because a misbehaving cursor would otherwise loop forever;
#: hitting it is logged rather than silently truncating the catalog.
_MAX_LIST_PAGES = 10

#: Compiled schemas are immutable per (schema_id, major), but a new MINOR under the
#: same major changes the document — so this is a bounded TTL, not forever.
_CACHE_TTL_SECONDS = 300.0

_cache: dict[str, tuple[float, dict[str, Any]]] = {}

#: Discovered schema-id lists, keyed by tenant. Separate from ``_cache`` because
#: this caches WHICH schemas exist (a mutable fact) rather than a compiled
#: artifact. Keyed per tenant so one tenant never sees another's schema ids.
_ids_cache: dict[str, tuple[float, tuple[str, ...]]] = {}


def _endpoint() -> str:
    """The shared API base URL, or "" when unconfigured (callers degrade)."""
    return get_base_url() if base_url_configured() else ""


def _resolve_schema(schema_id: str, tenant_id: str, *, major: int = 1) -> dict[str, Any] | None:
    """Resolve one schema's compiled artifact. ``None`` when unavailable.

    Returns None rather than raising: a single unresolvable schema (e.g. a tenant
    with no document schema) must not blank the whole catalog.
    """
    cache_key = f"{tenant_id}:{schema_id}:{major}"
    cached = _cache.get(cache_key)
    now = time.monotonic()
    if cached and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]

    base = _endpoint()
    if not base:
        logger.warning("Platform API base URL is not configured", extra={"schema": schema_id})
        return None

    # The major is a path segment: it identifies the artifact rather than parameterising a
    # resolve. The response key is `compiledSchema`, which the consumers read.
    url = f"{base}/schemas/{_BLOCKS}/{schema_id}/versions/{major}/artifact"
    try:
        response = signed_request("GET", url, tenant_id=tenant_id, timeout=5.0)
    except Exception as exc:  # noqa: BLE001 — a dependency failure degrades, never 500s
        logger.warning("Schema resolve failed", extra={"schema": schema_id, "error": str(exc)})
        return None

    if response.status_code != 200:
        # 404 is normal: not every tenant has every media schema.
        logger.info(
            "Schema resolve returned non-200",
            extra={"schema": schema_id, "status": response.status_code},
        )
        return None

    try:
        compiled = (json.loads(response.text).get("data") or {}).get("compiledSchema") or {}
    except (ValueError, AttributeError) as exc:
        logger.warning("Schema resolve returned unparseable body", extra={"error": str(exc)})
        return None

    _cache[cache_key] = (now, compiled)
    return compiled


def _seeded_block_ids(tenant_id: str) -> tuple[str, ...]:
    """The seeded asset blocks' ids, resolved by NAMESPACE, for the degraded path.

    The artifact route is addressed by id, and a namespace IS a block's identity, so
    each seeded namespace is resolved through ``GET /schemas/blocks/by-namespace/{ns}`` rather
    than read from a mirrored id list that would have to track the catalog's id mint. A
    namespace that does not resolve is skipped (logged): the listing already failed, so a
    second failure here means the catalog degrades to what does answer.
    """
    base = _endpoint()
    if not base:
        return ()
    ids: list[str] = []
    for namespace in _SEEDED_ASSET_NAMESPACES:
        url = f"{base}/schemas/{_BLOCKS}/by-namespace/{quote(namespace, safe='')}"
        try:
            response = signed_request("GET", url, tenant_id=tenant_id, timeout=5.0)
        except Exception as exc:  # noqa: BLE001 — a dependency failure degrades, never 500s
            logger.warning(
                "Seeded block lookup failed", extra={"namespace": namespace, "error": str(exc)}
            )
            continue
        if response.status_code != 200:
            logger.info(
                "Seeded block lookup returned non-200",
                extra={"namespace": namespace, "status": response.status_code},
            )
            continue
        try:
            block_id = (json.loads(response.text).get("data") or {}).get("blockId")
        except (ValueError, AttributeError) as exc:
            logger.warning(
                "Seeded block lookup returned unparseable body",
                extra={"namespace": namespace, "error": str(exc)},
            )
            continue
        if block_id:
            ids.append(str(block_id))
    return tuple(ids)


def _list_asset_schema_ids(tenant_id: str) -> tuple[str, ...]:
    """Every active ``grain=whole`` asset schema id for this tenant.

    Discovery rather than a hardcoded tuple, so a TENANT-AUTHORED asset schema's
    fields can be bound in a Search Profile. Without it the picker offered only
    the five seeded schemas — the same "you can only re-describe what shipped"
    gap this catalog exists to close, one level up.

    ``scope=asset&plane=asset`` is what ``asset-schemas`` used to mean, so segment-plane lanes
    cannot appear here by construction — correct, because their fields belong to
    ``segment`` rather than the asset projection. Seeded and tenant blocks arrive
    together: the block list merges the system catalog in.

    Ordering is normalised — seeded ids first, in their declared order, then the
    rest sorted — because ``declared_fields`` dedupes first-wins and the listing
    order comes from a DynamoDB index.

    Falls back to the seeded namespaces, resolved to their block ids
    (:func:`_seeded_block_ids`), when the listing is unavailable: an incomplete picker beats
    a blank one.
    """
    cached = _ids_cache.get(tenant_id)
    now = time.monotonic()
    if cached and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]

    base = _endpoint()
    if not base:
        return ()

    # (block_id, namespace) pairs: the id is what the artifact route needs, the namespace is
    # what the ordering contract is expressed in — see the ordering note below.
    discovered: list[tuple[str, str]] = []
    cursor: str | None = None
    pages = 0
    listed = False

    while pages < _MAX_LIST_PAGES:
        pages += 1
        url = (
            f"{base}/schemas/{_BLOCKS}?{_ASSET_BLOCK_FILTERS}"
            f"&status=active&pageSize={_LIST_PAGE_SIZE}"
        )
        if cursor:
            # Percent-encoded: a standard-base64 cursor can contain `+`, which decodes
            # as a SPACE in a query string, so the service would look up a cursor that
            # is not the one emitted and page 2 would silently restart or 400. `safe=""`
            # keeps the value opaque regardless of whether the route emits base64 or
            # base64url today.
            url = f"{url}&cursor={quote(cursor, safe='')}"
        try:
            response = signed_request("GET", url, tenant_id=tenant_id, timeout=5.0)
        except Exception as exc:  # noqa: BLE001 — a dependency failure degrades, never 500s
            logger.warning("Schema listing failed", extra={"error": str(exc)})
            break
        if response.status_code != 200:
            logger.warning(
                "Schema listing returned non-200", extra={"status": response.status_code}
            )
            break
        try:
            data = (json.loads(response.text).get("data") or {}) or {}
        except (ValueError, AttributeError) as exc:
            logger.warning("Schema listing returned unparseable body", extra={"error": str(exc)})
            break

        for item in data.get("items") or []:
            # `blockId` — the artifact route is addressed by id, not by namespace.
            block_id = (item or {}).get("blockId") or (item or {}).get("block_id")
            if block_id:
                discovered.append((str(block_id), str((item or {}).get("namespace") or "")))
        listed = True

        cursor = ((data.get("pagination") or {}).get("nextCursor")) or None
        if not cursor:
            break
    else:
        # Loop exhausted its page budget with a cursor still outstanding. Say so —
        # a silent cap reads as "covered everything" when it did not.
        logger.warning(
            "Schema listing truncated at the page cap; the field catalog may be "
            "incomplete for this tenant",
            extra={"pages": pages, "maxPages": _MAX_LIST_PAGES, "found": len(discovered)},
        )

    if not listed:
        # Never cached: a transient failure must not pin the tenant to the seeded
        # set for the whole TTL.
        return _seeded_block_ids(tenant_id)

    # Ordered by NAMESPACE, not by id. `declared_fields` dedupes first-wins, so whichever block
    # resolves first decides a composed field's displayName and declared ceiling — and the
    # listing order comes from a DynamoDB index, which must not be allowed to decide that. V1
    # ordered against a tuple of `sch-system-asset-*` ids; V2 block ids are minted uuid4
    # literals, so hardcoding them in another service would couple this file to the catalog's
    # id mint. The namespace is the stable identity and is what the seeded tuple names.
    by_namespace = {namespace: block_id for block_id, namespace in discovered if namespace}
    seeded_first = [
        by_namespace[namespace]
        for namespace in _SEEDED_ASSET_NAMESPACES
        if namespace in by_namespace
    ]
    remainder = sorted(
        block_id
        for namespace, block_id in by_namespace.items()
        if namespace not in _SEEDED_ASSET_NAMESPACES
    )
    # Blocks the listing returned with no namespace at all: kept rather than dropped, because
    # an id that resolves is usable even when it cannot be ordered.
    unnamed = sorted(block_id for block_id, namespace in discovered if not namespace)
    ordered = tuple(seeded_first + remainder + unnamed)

    # An empty result is a real answer (every block archived), but resolving nothing would
    # report schemaAvailable=false and hide the reason, so fall back rather than present an
    # empty catalog as authoritative.
    if not ordered:
        return _seeded_block_ids(tenant_id)

    _ids_cache[tenant_id] = (now, ordered)
    return ordered


def declared_fields(tenant_id: str) -> tuple[list[dict[str, Any]], bool]:
    """Every field this tenant's asset schemas declare, with its search ceiling.

    Sources the schema list from :func:`_list_asset_schema_ids`, so
    tenant-authored asset schemas are included alongside the seeded ones.

    Returns ``(fields, schema_available)``. ``schema_available`` is False when no
    schema resolved at all, which the caller surfaces so the UI can distinguish
    "this tenant declares few fields" from "Schema did not answer".

    Each entry is keyed by the MINTED ``fieldId`` — the same key a Search Profile
    binds — so the caller can join against the projection without reconstructing
    ids by string convention (the binding rule forbids that).
    """
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    any_resolved = False

    for schema_id in _list_asset_schema_ids(tenant_id):
        compiled = _resolve_schema(schema_id, tenant_id)
        if compiled is None:
            continue
        any_resolved = True

        capabilities = compiled.get("x-medialake-capabilities") or {}
        for name, cap in capabilities.items():
            field_id = cap.get("fieldId")
            if not field_id or field_id in seen:
                # A field with no minted id cannot be bound — and a duplicate
                # means two schemas compose the same field, where first wins.
                continue
            seen.add(field_id)
            fields.append(
                {
                    "fieldId": field_id,
                    "displayName": cap.get("displayName") or name,
                    "schemaId": schema_id,
                    "fieldName": name,
                    "fieldType": cap.get("fieldType"),
                    # The DECLARED ceiling. A profile may narrow it, never elevate
                    # it.
                    "keywordEligible": cap.get("keywordEligible", "none"),
                    "facetEligible": bool(cap.get("facetEligible", False)),
                    "sortable": bool(cap.get("sortable", False)),
                    "suggestEligible": bool(cap.get("valueSuggestEligible", False)),
                    "filterEligible": bool(cap.get("inlineFilterEligible", False)),
                }
            )

    return fields, any_resolved
