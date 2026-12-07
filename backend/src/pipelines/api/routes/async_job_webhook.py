"""POST /pipelines/async-jobs/{event_source}/{job_id}/complete — Webhook for external job completions.

**Deprecated** in favour of single-use callback URLs (``submit_async_job(callback=True)``,
served by the webhooks domain), which an external system can call without a Media Lake
credential and which resume exactly one job. Calls are logged with the caller's
principal type so remaining users can be found before removal.

Publishes a NodeExternalJobCompleted event to the custom EventBridge bus
with source "media-lake.nodes", enabling external services to signal
async job completion via HTTP.

"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_detail
from shared_utilities.models import BaseRequest

logger = Logger(child=True)
tracer = Tracer()

EVENT_BUS_NAME = os.environ.get("EVENT_BUS_NAME", "")


class AsyncJobWebhookRequest(BaseRequest):
    """Request body for POST /pipelines/async-jobs/{event_source}/{job_id}/complete."""

    status: str = Field(
        ..., min_length=1, description="Job completion status (e.g., completed, failed)"
    )
    output: dict = Field(
        default_factory=dict, description="Optional output data from the completed job"
    )
    error: str | None = Field(default=None, description="Error message if job failed")


def register_async_job_webhook_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/async-jobs/{event_source}/{job_id}/complete route."""

    @app.post("/pipelines/async-jobs/<event_source>/<job_id>/complete")
    @tracer.capture_method
    def async_job_webhook_complete(event_source: str, job_id: str):
        """Handle external async job completion webhook.

        Publishes a NodeExternalJobCompleted event to the custom EventBridge bus.
        """
        ctx = get_current_context()
        body = parse_request_body(app, AsyncJobWebhookRequest)

        # Publish through the shared publisher: envelope + rejected-entry check.
        detail = {
            "event_source": event_source,
            "job_id": job_id,
            "tenant_id": ctx.tenant_id,
            "status": body.status,
            "output": body.output,
        }
        if body.error:
            detail["error"] = body.error

        publish_detail(
            "media-lake.nodes",
            "NodeExternalJobCompleted",
            detail,
            tenant_id=ctx.tenant_id,
            event_bus_name=EVENT_BUS_NAME,
        )

        logger.info(
            "Async job webhook published",
            extra={
                "event_source": event_source,
                "job_id": job_id,
                "status": body.status,
                "tenant_id": ctx.tenant_id,
                # Who still calls this route. It is superseded by single-use callback
                # URLs (submit_async_job(callback=True) → POST /webhooks/callbacks),
                # and is deprecated once this shows no remaining callers.
                "deprecated_route": True,
                "principal_type": "service"
                if getattr(ctx, "is_service", False)
                else ("api_key" if getattr(ctx, "is_api_key", False) else "user"),
                "principal_id": getattr(ctx, "principal_id", "") or getattr(ctx, "user_id", ""),
            },
        )

        return json_response(
            data={
                "event_source": event_source,
                "job_id": job_id,
                "status": body.status,
                "published": True,
            }
        )
