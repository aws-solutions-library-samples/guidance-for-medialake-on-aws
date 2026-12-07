"""System settings and collection type routes."""

import os

from handler import app, tracer
from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from repository import ConfigRepository
from models import (
    SystemSettingsResponse,
    CollectionTypeResponse,
    UpdateSystemSettingsRequest,
)
from shared_utilities import json_response, get_current_context, parse_request_body
from shared_utilities.exceptions import ForbiddenError

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
repository = ConfigRepository(TABLE_NAME)


def _require_platform_admin():
    """Return the request context if the caller is a platform operator, else 403.

    The edge leaves this write to the handler (no edge permission, as for
    onboarding). The record written below is the PLATFORM default every new
    tenant inherits, so ``config:update`` or ``ctx.is_admin`` (a tenant's ``*:*``)
    is not enough. Only a platform-plane scope passes (``*:*`` never grants
    ``platform.*``), the same gate the onboarding write path uses.
    """
    ctx = get_current_context()
    if not ctx.has_permission("platform.config:update"):
        raise ForbiddenError("platform operator privileges required")
    return ctx


@app.get("/config/system")
@tracer.capture_method
def get_system_settings():
    """Get system settings."""
    metrics.add_metric(name="GetSystemSettings", unit=MetricUnit.Count, value=1)
    response = SystemSettingsResponse.from_domain(repository.read_system_settings("default"))
    return json_response(response.model_dump(mode="json", by_alias=True))


@app.patch("/config/system")
@tracer.capture_method
def update_system_settings():
    """Update platform system settings — the tenant-default feature catalog.

    Platform-plane edit. The handler requires ``platform.config:update`` (the
    edge sets no permission for this route): this writes the shared
    default record every new tenant inherits, so the coarse config capability
    alone is not sufficient authority. Merges the supplied feature-flag toggles
    and returns the full, updated settings so the client can render authoritative
    state without a follow-up read.
    """
    metrics.add_metric(name="UpdateSystemSettings", unit=MetricUnit.Count, value=1)
    ctx = _require_platform_admin()
    request = parse_request_body(app, UpdateSystemSettingsRequest)

    changes: dict = {}
    if request.featureFlags is not None:
        changes["feature_flags"] = {
            "semantic_search": request.featureFlags.semanticSearch,
            "workflow_canvas": request.featureFlags.workflowCanvas,
            "api_keys": request.featureFlags.apiKeys,
        }

    actor = getattr(ctx, "user_id", None) or getattr(ctx, "username", None)
    updated = repository.update_system_settings("default", changes, actor=actor)
    response = SystemSettingsResponse.from_domain(updated)
    return json_response(response.model_dump(mode="json", by_alias=True))


@app.get("/config/collection-types")
@tracer.capture_method
def list_collection_types():
    """List collection types."""
    metrics.add_metric(name="ListCollectionTypes", unit=MetricUnit.Count, value=1)
    types = repository.get_collection_types("default")
    items = [
        CollectionTypeResponse.from_domain(ct).model_dump(mode="json", by_alias=True)
        for ct in types
    ]
    return json_response(items)
