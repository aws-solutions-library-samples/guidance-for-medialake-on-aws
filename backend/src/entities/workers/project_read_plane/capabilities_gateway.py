"""Cold-path Schema Service capabilities read.

ONE authoritative read of ``GET /v1/schemas/capabilities`` per
``SchemaVersionPublished`` scope=asset event, refreshing the tenant's asset
predicate-field set (the ``filterable=true`` keys of the asset family). The architecture
sanctions cold-path reads of another domain's public surface; the transport is
the entities domain's existing IAM SigV4 execute-api pattern
(``infra/sigv4.py`` — same identity contract as the namespace-config
resolver: ``X-Source-Service: entity-service`` + explicit ``X-Tenant-ID``;
the ``entity-service`` identity is seeded with ``schemas:read``).

On ANY failure the caller keeps the tenant's existing ASSETPRED# row, falling
back to the platform default set only when none exists — unavailability never
erases a previously-authoritative set.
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

logger = Logger()

#: Same env var the API Lambda's schema adapters use.

_TIMEOUT_SECONDS = 10.0


def fetch_capabilities_document(tenant_id: str) -> dict[str, Any] | None:
    """Fetch the tenant's intrinsic capabilities document, or ``None`` on failure.

    Returns the ``data`` body of ``GET /v1/schemas/capabilities`` (the
    tenant-scoped capability truth). Every failure shape — missing endpoint
    config, network error, non-2xx, malformed body — returns ``None`` so the
    caller can keep the existing predicate set.
    """
    # One REST API, one variable — see `shared_utilities.service_urls`.
    base_url = (get_base_url() if base_url_configured() else "").rstrip("/")
    if not base_url:
        logger.warning(
            "No shared API base URL configured; capabilities unreadable",
            extra={"tenant_id": tenant_id},
        )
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
        logger.warning(
            "Capabilities read failed; keeping existing predicate set",
            extra={"tenant_id": tenant_id},
            exc_info=True,
        )
        return None

    if not 200 <= response.status_code < 300:
        logger.warning(
            "Capabilities read returned non-2xx; keeping existing predicate set",
            extra={"tenant_id": tenant_id, "status_code": response.status_code},
        )
        return None

    try:
        data = (response.json() or {}).get("data")
    except ValueError:
        data = None
    if not isinstance(data, dict):
        logger.warning(
            "Capabilities response body malformed; keeping existing predicate set",
            extra={"tenant_id": tenant_id},
        )
        return None
    return data
