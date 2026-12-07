"""GET/PATCH /me/settings — the user's settings."""

import os

from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.metrics import MetricUnit
from domain.events import SettingsUpdated
from handler import app, tracer
from repository import MeRepository

from models import UpdateSettingsRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.request_context import require_tenant_id

# Environment variables
_TABLE_NAME = os.environ.get("ME_TABLE_NAME", "")

# Initialize repository
_repository = MeRepository(_TABLE_NAME)


@app.get("/me/settings")
@tracer.capture_method
def get_settings(
    namespace: str | None = Query(default=None, description="Comma-separated namespaces"),
):
    """Get user settings."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info("Getting settings", extra={"user_id": user_id, "namespace": namespace})
    metrics.add_metric(name="GetSettings", unit=MetricUnit.Count, value=1)

    namespaces = namespace.split(",") if namespace else None
    settings = _repository.get_settings(tenant_id, user_id, namespaces)

    return json_response(settings)


@app.patch("/me/settings")
@tracer.capture_method
def update_settings():
    """Update user settings."""
    ctx = get_current_context()
    user_id = ctx.user_id
    tenant_id = require_tenant_id(ctx)

    from handler import logger, metrics

    logger.info("Updating settings", extra={"user_id": user_id})
    metrics.add_metric(name="UpdateSettings", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, UpdateSettingsRequest)

    updates = request.model_dump(exclude_unset=True, by_alias=True)

    settings = _repository.update_settings(tenant_id, user_id, updates)

    publish_event(
        SettingsUpdated(user_id=user_id, tenant_id=tenant_id, namespaces=list(updates.keys()))
    )

    return json_response(settings)
