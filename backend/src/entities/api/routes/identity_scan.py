"""``POST /entities/identity/name-variant-scan`` — a one-off name-variant scan (person-faces).

A tenant administrator (``entities.identity:scan``, held through the Admin set's ``*:*``)
asks the identity resolution worker to compare every pair of persons that share a name
token or a 4-character token prefix and to propose each pair scoring at least 0.60 as a
``name.variant`` review item. The route only publishes ``IdentityNameScanRequested``; the
scan runs asynchronously and never merges anyone.

"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from domain.events import IdentityNameScanRequested
from handler import app, logger, tracer
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import DependencyUnavailableError
from shared_utilities.models import BaseRequest


class NameVariantScanRequest(BaseRequest):
    """Body: ``{"entityTypeId": "person"}`` (the only type the scan supports)."""

    entity_type_id: Literal["person"] = Field(default="person")


@app.post("/entities/identity/name-variant-scan")
@tracer.capture_method
def request_name_variant_scan():
    """Publish the scan request; 202 with the request time."""
    ctx = get_current_context()
    req = parse_request_body(app, NameVariantScanRequest)
    requested_at = datetime.now(UTC).isoformat()
    event_id = publish_event(
        IdentityNameScanRequested(
            tenant_id=ctx.tenant_id,
            entity_type_id=req.entity_type_id,
            requested_by=ctx.user_id or "",
            requested_at=requested_at,
        )
    )
    if event_id is None:
        raise DependencyUnavailableError(
            "event bus", "the name-variant scan could not be requested; retry the request"
        )
    logger.info(
        "Name-variant scan requested",
        extra={"tenant_id": ctx.tenant_id, "requested_by": ctx.user_id or ""},
    )
    return json_response(
        {"requested": True, "requestedAt": requested_at, "entityTypeId": req.entity_type_id},
        status_code=202,
    )
