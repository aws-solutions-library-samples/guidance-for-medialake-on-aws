"""Adapt a webhooks-domain callback delivery to the completion shape the router reads.

A parked step that asked for a callback URL (``submit_async_job(callback=True)``) is
resumed by an HTTP POST to that URL. The webhooks ingress verifies it and publishes
``WebhookReceived`` with ``kind=callback``; this module turns that event into the
``media-lake.nodes`` / ``NodeExternalJobCompleted`` shape the rest of the router
already handles, so a callback resumes through exactly the same validation,
checkpointing and boundary checks as any other custom completion.

Trust: ``tenant_id``, ``event_source`` and ``job_id`` come from the CALLBACK ENDPOINT
RECORD (the webhooks domain stamps them from the endpoint, never from the request).
Only ``status`` / ``output`` / ``error`` come from the sender's body — and ``output``
is untrusted input that ``boundary.validate_external_result`` still screens.
"""

from __future__ import annotations

from typing import Any

WEBHOOKS_SOURCE = "media-lake.webhooks"
WEBHOOK_RECEIVED = "WebhookReceived"


def adapt_webhook_callback(event: dict[str, Any]) -> dict[str, Any]:
    """Return ``event`` unchanged unless it is a webhook callback; then translate it."""
    if event.get("source") != WEBHOOKS_SOURCE or event.get("detail-type") != WEBHOOK_RECEIVED:
        return event
    detail = event.get("detail") or {}
    if detail.get("kind") != "callback":
        return event
    fields = detail.get("fields") or {}
    adapted: dict[str, Any] = {
        "event_source": detail.get("event_source", ""),
        "job_id": detail.get("job_id", ""),
        "tenant_id": detail.get("tenant_id", ""),
        "status": str(fields.get("status") or ""),
        "output": fields.get("output") if fields.get("output") is not None else {},
        "callback_endpoint_id": detail.get("endpoint_id", ""),
        "callback_delivery_id": detail.get("delivery_id", ""),
    }
    if fields.get("error"):
        adapted["error"] = str(fields["error"])
    return {
        **event,
        "source": str(detail.get("event_source") or ""),
        "detail-type": "NodeExternalJobCompleted",
        "detail": adapted,
    }
