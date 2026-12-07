"""The asset service's one way to touch bytes on a connector bucket: ask the Worker.

``POST /connectors/{id}/tier-object`` puts a ``restore_archived`` / ``set_tier`` /
``copy_class`` command on the connector's queue: the connector Worker owns bucket writes. SigV4-signed as ``asset-service``,
which holds ``connectors:tier_object`` in its ceiling (``ApiStack._seed_service_registry``).
"""

from __future__ import annotations

import json
from typing import Any

from shared_utilities.service_urls import ServicePaths, service_url

#: The identity the connectors API sees on the call.
SOURCE_SERVICE = "asset-service"


def request_tier_object(tenant_id: str, *, connector_id: str, body: dict) -> tuple[int, Any]:
    """Send the command; ``(status, json body)``. Network failures raise."""
    from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy (test seams)

    response = signed_request(
        "POST",
        service_url(ServicePaths.CONNECTORS, f"{connector_id}/tier-object"),
        headers={
            "X-Tenant-ID": tenant_id,
            "X-Source-Service": SOURCE_SERVICE,
            "Content-Type": "application/json",
        },
        body=json.dumps({k: v for k, v in body.items() if v is not None}),
        timeout=10.0,
    )
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    return response.status_code, payload
