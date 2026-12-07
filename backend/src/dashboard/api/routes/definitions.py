"""Widget definitions routes — catalog and admin management.

GET /dashboards/widgets/definitions returns only widget types where:
(a) available is true AND (b) the caller holds the data_source_permission.

PUT /dashboards/widgets/definitions/{type} requires platform.dashboards:manage.
"""

import os
from decimal import Decimal

from aws_lambda_powertools.metrics import MetricUnit
from handler import app, logger, metrics, tracer
from infra.repositories import DashboardRepository
from pydantic import Field, field_validator

from shared_utilities import (
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.models import BaseRequest

_TABLE_NAME = os.environ.get("DASHBOARD_TABLE_NAME", "")
_repository = DashboardRepository(_TABLE_NAME)


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------


class WidgetDefinitionSize(BaseRequest):
    w: int = Field(..., ge=1, le=12)
    h: int = Field(..., ge=1)


class WidgetDefinitionRequest(BaseRequest):
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=1000)
    icon: str = Field(default="", max_length=100)
    default_size: WidgetDefinitionSize
    min_size: WidgetDefinitionSize
    max_size: WidgetDefinitionSize
    config_schema: dict = Field(default_factory=dict)
    filter_schema: dict = Field(default_factory=dict)
    data_source_permission: str | None = Field(default=None)
    available: bool = Field(default=True)
    default_config: dict = Field(default_factory=dict)

    @field_validator("max_size")
    @classmethod
    def validate_sizes(cls, max_size, info):
        values = info.data
        min_size = values.get("min_size")
        default_size = values.get("default_size")
        if min_size and default_size:
            if min_size.w > default_size.w or min_size.h > default_size.h:
                raise ValueError("min_size must be <= default_size")
            if default_size.w > max_size.w or default_size.h > max_size.h:
                raise ValueError("default_size must be <= max_size")
        return max_size


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _plain(value):
    """Recursively convert DynamoDB Decimal values to int/float."""
    if isinstance(value, Decimal):
        return int(value) if value == int(value) else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _dynamo_safe(value):
    """Recursively convert floats to Decimal for DynamoDB writes."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _dynamo_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_dynamo_safe(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/dashboards/widgets/definitions")
@tracer.capture_method
def list_widget_definitions():
    """Return available widget definitions filtered by caller permissions.

    A definition is included when:
    - available is True
    - data_source_permission is None (authenticated is enough), OR
      the caller holds the specified permission.
    """
    ctx = get_current_context()
    all_defs = _repository.list_widget_definitions()

    filtered = []
    for defn in all_defs:
        defn = _plain(defn)
        if not defn.get("available", True):
            continue
        permission = defn.get("data_source_permission")
        if permission and not ctx.has_permission(permission):
            continue
        filtered.append(defn)

    return json_response({"items": filtered})


@app.put("/dashboards/widgets/definitions/<widget_type>")
@tracer.capture_method
def put_widget_definition(widget_type: str):
    """Create or replace a widget definition (platform admin only)."""
    ctx = get_current_context()

    if not ctx.has_permission("platform.dashboards:manage"):
        raise ForbiddenError("Requires platform.dashboards:manage permission")

    body = parse_request_body(app, WidgetDefinitionRequest)

    record = _dynamo_safe(
        {
            "title": body.title,
            "description": body.description,
            "icon": body.icon,
            "default_size": body.default_size.model_dump(),
            "min_size": body.min_size.model_dump(),
            "max_size": body.max_size.model_dump(),
            "config_schema": body.config_schema,
            "filter_schema": body.filter_schema,
            "data_source_permission": body.data_source_permission,
            "available": body.available,
            "default_config": body.default_config,
            "last_modified_via": "api",
        }
    )

    stored = _repository.put_widget_definition(widget_type, record)

    metrics.add_metric(name="WidgetDefinitionUpdated", unit=MetricUnit.Count, value=1)
    logger.info(
        "Widget definition updated",
        extra={"widget_type": widget_type},
    )

    return json_response(_plain(stored))
