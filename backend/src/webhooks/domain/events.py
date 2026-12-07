"""The ``WebhookReceived`` event — the webhooks domain's only output.

Every field a consumer's rule matches on (``tenant_id``, ``kind``, the target keys) is
taken from the ENDPOINT RECORD, never from the request. The body itself is not on the
event; consumers read it from ``body`` if they need more than the mapped fields.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.trigger_envelope import OriginKind, build_envelope

from .mapping import MappingResult
from .models import BodyRef, Endpoint, EndpointKind

__all__ = ["EVENT_SOURCE", "WEBHOOK_RECEIVED", "build_webhook_received"]

EVENT_SOURCE = "media-lake.webhooks"
WEBHOOK_RECEIVED = "WebhookReceived"


def build_webhook_received(
    *,
    endpoint: Endpoint,
    delivery_id: str,
    received_at: str,
    mapped: MappingResult,
    body: BodyRef,
    sender_delivery_id: str | None,
    sender_principal: str | None,
    execution_name: str | None,
) -> dict[str, Any]:
    """The event ``detail``. ``execution_name`` is set for trigger endpoints only."""
    target = endpoint.target.model_dump(exclude_none=True)
    detail: dict[str, Any] = {
        "tenant_id": endpoint.tenant_id,
        "endpoint_id": endpoint.endpoint_id,
        "kind": endpoint.kind.value,
        "delivery_id": delivery_id,
        "received_at": received_at,
        **target,
        "fields": mapped.params,
        "body": body.model_dump(),
    }
    if sender_delivery_id:
        detail["sender_delivery_id"] = sender_delivery_id
    if sender_principal:
        detail["sender_principal"] = sender_principal

    if endpoint.kind is EndpointKind.TRIGGER:
        envelope = build_envelope(
            origin=OriginKind.WEBHOOK,
            subject_asset_ids=mapped.subject_asset_ids,
            params=mapped.params,
            triggered_by=endpoint.endpoint_id,
        )
        envelope["origin"]["endpointId"] = endpoint.endpoint_id
        envelope["origin"]["deliveryId"] = delivery_id
        detail["envelope"] = envelope
        if execution_name:
            detail["execution_name"] = execution_name
    return detail
