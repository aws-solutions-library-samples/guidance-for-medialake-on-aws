"""Capabilities-document read for one entity type.

The location write needs the TYPE's field map — which field is the geoPoint,
which fields are declared, which are editable. The compiled artifact
(``CompiledSchemaValidator.resolve_entity_artifact``) is the first source. On a
deployment where the seeded entity types have no V2 block (the system type
seeder writes legacy ``sch-*`` definitions; ``/schemas/blocks/{id}/versions/{n}/
artifact`` only serves ``blk-*`` blocks — observed on a test deployment, where every
``sch-system-entity-*`` artifact resolve 404s), there is no artifact to resolve.

The capabilities document (``GET /v1/schemas/capabilities``) is the SECOND
source. It is built by the Schema Service from the same catalog, it is what the
UI's edit affordance already gates on (``resolvableTypes[type].keys``), and it
carries ``type`` and ``editable`` per key — exactly the two facts this route
needs. What it lacks is the JSON Schema itself, so a write that falls back to it
is *unvalidated* by the compiled schema, which is precisely how the generic
metadata route already behaves for these types (``_artifacts_for`` skips an
unpinned namespace). The fallback therefore makes the location route no LESS
strict than its sibling, and strictly more than nothing: editability, grants
and the declared-field check all still run.

Same transport as ``project_read_plane/capabilities_gateway.py`` (IAM SigV4,
``X-Source-Service: entity-service``, explicit ``X-Tenant-ID``); duplicated
rather than imported because ``workers/**`` is excluded from the API package.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import (
    ServicePaths,
    base_url_configured,
    get_base_url,
    service_url,
)

logger = Logger(child=True)

_TIMEOUT_SECONDS = 10.0


def type_capabilities_from_document(tenant_id: str, type_token: str) -> dict[str, dict] | None:
    """The ``x-medialake-capabilities``-shaped field map for one entity type, from
    the capabilities document — or ``None`` when the document cannot be read or
    does not enumerate the type.

    Each entry mirrors the compiled block's per-field shape for the facts its two
    readers need: ``fieldType`` and ``editable`` (the location route), ``filterable``
    and ``sortable`` (list filters and sorts).
    """
    base_url = (get_base_url() if base_url_configured() else "").rstrip("/")
    if not base_url:
        logger.warning("No shared API base URL configured; capabilities unreadable")
        return None
    from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy (test seams)

    try:
        response = signed_request(
            "GET",
            service_url(ServicePaths.SCHEMAS, "capabilities"),
            headers={"X-Tenant-ID": tenant_id, "X-Source-Service": "entity-service"},
            timeout=_TIMEOUT_SECONDS,
        )
    except Exception:  # noqa: BLE001 — every transport failure degrades the same way
        logger.warning("Capabilities read failed", extra={"tenant_id": tenant_id}, exc_info=True)
        return None
    if not 200 <= response.status_code < 300:
        logger.warning(
            "Capabilities read returned non-2xx",
            extra={"tenant_id": tenant_id, "status_code": response.status_code},
        )
        return None
    try:
        data = (response.json() or {}).get("data")
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return None
    return capabilities_from_document(data, type_token)


def capabilities_from_document(document: dict[str, Any], type_token: str) -> dict[str, dict] | None:
    """Pure: project ``resolvableTypes[type].keys`` onto the compiled-block field
    shape. ``None`` when the document does not classify the type."""
    entry = (document.get("resolvableTypes") or {}).get(type_token)
    if not isinstance(entry, dict):
        return None
    keys = entry.get("keys")
    if not isinstance(keys, dict):
        return None
    out: dict[str, dict] = {}
    for name, key in keys.items():
        if not isinstance(key, dict):
            continue
        out[name] = {
            "fieldType": key.get("type"),
            "editable": key.get("editable", True),
            # For list filters and sorts (routes/entity_query.py).
            "filterable": bool(key.get("filterable")),
            "sortable": bool(key.get("sortable")),
        }
    return out
