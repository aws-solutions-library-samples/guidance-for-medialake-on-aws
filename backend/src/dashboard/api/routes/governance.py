"""Governance routes — tenant-standard and platform-default dashboard management.

Governance records live in the tenant or PLATFORM partition and are version-
conditional. Every write snapshots prior content to history (capped 5).
"""

import os
from decimal import Decimal

from aws_lambda_powertools.metrics import MetricUnit
from domain.events import (
    PlatformDefaultUpdated,
    TenantStandardRemoved,
    TenantStandardUpdated,
)
from domain.models import (
    DashboardLayouts,
    PlatformDefault,
    PlatformEnforcement,
    TenantEnforcement,
    WidgetConfig,
)
from domain.services import _is_tenant_standard_allowed
from handler import app, logger, metrics, tracer
from infra.repositories import DashboardRepository, VersionConflictError
from pydantic import Field
from routes.dashboards import _require_valid_layout

from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    parse_request_body,
)
from shared_utilities.api_helpers import to_snake_case_dict
from shared_utilities.events import publish_event
from shared_utilities.exceptions import (
    ErrorCodes,
    ForbiddenError,
    MediaLakeError,
    NotFoundError,
    ValidationError,
)
from shared_utilities.models import BaseRequest

_TABLE_NAME = os.environ.get("DASHBOARD_TABLE_NAME", "")
_repository = DashboardRepository(_TABLE_NAME)

_PRESERVE_KEYS = frozenset({"config"})


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class GovernanceVersionConflictError(MediaLakeError):
    """Optimistic concurrency failure (409 VERSION_CONFLICT)."""

    def __init__(self, message: str = "Record was modified by another request"):
        super().__init__(message, error_code=ErrorCodes.VERSION_CONFLICT, status_code=409)


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class TenantStandardRequest(BaseRequest):
    widgets: list[dict] = Field(default_factory=list)
    layouts: dict = Field(default_factory=dict)
    enforcement: dict = Field(default_factory=dict)
    version: int = Field(default=0)


class PlatformDefaultRequest(BaseRequest):
    widgets: list[dict] = Field(default_factory=list)
    layouts: dict = Field(default_factory=dict)
    enforcement: dict = Field(default_factory=dict)
    version: int = Field(default=0)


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
# Tenant standard routes
# ---------------------------------------------------------------------------


@app.get("/dashboards/tenant-standard")
@tracer.capture_method
def get_tenant_standard():
    ctx = get_current_context()
    item = _repository.get_tenant_standard(ctx.tenant_id)
    if item is None:
        # ``?ifPresent=true`` is the admin menu's existence probe: "no tenant standard" is
        # its normal answer, and a 404 is logged as a failed request by every browser
        # console on every dashboard load. Without the flag the 404 stays.
        params = app.current_event.query_string_parameters or {}
        if str(params.get("ifPresent") or "").strip().lower() == "true":
            return no_content_response()
        # Not configured is the normal state of a tenant, read on every Home load: answer
        # it as data (``{"data": null}``), not as a 404 every browser console reports.
        return json_response(None)
    return json_response(_plain(item), preserve_keys=_PRESERVE_KEYS)


@app.put("/dashboards/tenant-standard")
@tracer.capture_method
def put_tenant_standard():
    ctx = get_current_context()
    body = parse_request_body(app, TenantStandardRequest)

    pd_item = _repository.get_platform_default()
    platform_default = PlatformDefault.model_validate(_plain(pd_item)) if pd_item else None
    if not _is_tenant_standard_allowed(platform_default):
        raise ForbiddenError("Platform does not allow tenant standard dashboards")

    # Widget objects are validated verbatim — the ``config`` subtree is opaque
    # user data whose keys must round-trip unchanged (no case conversion).
    widget_models = [WidgetConfig.model_validate(w) for w in body.widgets]
    layouts_model = DashboardLayouts.model_validate(to_snake_case_dict(body.layouts))
    enforcement_model = TenantEnforcement.model_validate(to_snake_case_dict(body.enforcement))

    _require_valid_layout(widget_models, layouts_model)

    record = _dynamo_safe(
        {
            "widgets": [w.model_dump(exclude_none=True) for w in widget_models],
            "layouts": layouts_model.model_dump(exclude_none=True),
            "enforcement": enforcement_model.model_dump(),
            "last_modified_via": "api",
            "created_by": ctx.user_id,
        }
    )

    expected_version = body.version if body.version > 0 else None

    try:
        stored = _repository.put_tenant_standard(ctx.tenant_id, record, expected_version)
    except VersionConflictError as exc:
        raise GovernanceVersionConflictError() from exc

    publish_event(
        TenantStandardUpdated(
            tenant_id=ctx.tenant_id,
            version=int(stored.get("version", 1)),
            allow_user_customization=enforcement_model.allow_user_customization,
        )
    )
    metrics.add_metric(name="TenantStandardUpdated", unit=MetricUnit.Count, value=1)
    logger.info(
        "Tenant standard updated",
        extra={"tenant_id": ctx.tenant_id, "version": stored.get("version")},
    )

    return json_response(_plain(stored), preserve_keys=_PRESERVE_KEYS)


@app.delete("/dashboards/tenant-standard")
@tracer.capture_method
def delete_tenant_standard():
    ctx = get_current_context()

    pd_item = _repository.get_platform_default()
    platform_default = PlatformDefault.model_validate(_plain(pd_item)) if pd_item else None
    if not _is_tenant_standard_allowed(platform_default):
        raise ForbiddenError("Platform does not allow tenant standard dashboards")

    # Optional optimistic guard: ``?expectedVersion=N`` lets a client refuse to
    # delete a record it has not seen. Even without it the repository conditions
    # the delete on the version it snapshotted, so a concurrent update is never
    # erased with only stale history left behind.
    params = app.current_event.query_string_parameters or {}
    raw_expected = params.get("expectedVersion") or params.get("expected_version")
    expected_version: int | None = None
    if raw_expected not in (None, ""):
        try:
            expected_version = int(raw_expected)
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                "expectedVersion must be an integer", field="expectedVersion"
            ) from exc

    try:
        deleted = _repository.delete_tenant_standard(ctx.tenant_id, expected_version)
    except VersionConflictError as exc:
        raise GovernanceVersionConflictError() from exc
    if deleted is None:
        raise NotFoundError("Tenant standard dashboard not found")

    publish_event(
        TenantStandardRemoved(
            tenant_id=ctx.tenant_id,
            last_version=int(deleted.get("version", 1)),
        )
    )
    metrics.add_metric(name="TenantStandardRemoved", unit=MetricUnit.Count, value=1)
    logger.info("Tenant standard deleted", extra={"tenant_id": ctx.tenant_id})

    return no_content_response()


@app.get("/dashboards/tenant-standard/versions")
@tracer.capture_method
def list_tenant_standard_versions():
    ctx = get_current_context()
    items = _repository.list_tenant_standard_versions(ctx.tenant_id)
    return json_response({"items": [_plain(i) for i in items]}, preserve_keys=_PRESERVE_KEYS)


# ---------------------------------------------------------------------------
# Platform default routes
# ---------------------------------------------------------------------------


@app.get("/dashboards/platform-default")
@tracer.capture_method
def get_platform_default():
    item = _repository.get_platform_default()
    if item is None:
        raise NotFoundError("Platform default dashboard not found")
    return json_response(_plain(item), preserve_keys=_PRESERVE_KEYS)


@app.put("/dashboards/platform-default")
@tracer.capture_method
def put_platform_default():
    ctx = get_current_context()
    # Defensive in-handler gate for the cross-tenant PLATFORM partition —
    # never rely solely on edge authorizer / route-permission wiring.
    if not ctx.has_permission("platform.dashboards:manage"):
        raise ForbiddenError("Requires platform.dashboards:manage permission")

    body = parse_request_body(app, PlatformDefaultRequest)

    # Widget objects are validated verbatim — the ``config`` subtree is opaque
    # user data whose keys must round-trip unchanged (no case conversion).
    widget_models = [WidgetConfig.model_validate(w) for w in body.widgets]
    layouts_model = DashboardLayouts.model_validate(to_snake_case_dict(body.layouts))
    enforcement_model = PlatformEnforcement.model_validate(to_snake_case_dict(body.enforcement))

    _require_valid_layout(widget_models, layouts_model)

    record = _dynamo_safe(
        {
            "widgets": [w.model_dump(exclude_none=True) for w in widget_models],
            "layouts": layouts_model.model_dump(exclude_none=True),
            "enforcement": enforcement_model.model_dump(),
            "last_modified_via": "api",
        }
    )

    expected_version = body.version if body.version > 0 else None

    try:
        stored = _repository.put_platform_default(record, expected_version)
    except VersionConflictError as exc:
        raise GovernanceVersionConflictError() from exc

    publish_event(
        PlatformDefaultUpdated(
            version=int(stored.get("version", 1)),
            allow_tenant_standard=enforcement_model.allow_tenant_standard,
            allow_user_customization=enforcement_model.allow_user_customization,
        )
    )
    metrics.add_metric(name="PlatformDefaultUpdated", unit=MetricUnit.Count, value=1)
    logger.info(
        "Platform default updated",
        extra={"version": stored.get("version")},
    )

    return json_response(_plain(stored), preserve_keys=_PRESERVE_KEYS)


@app.get("/dashboards/platform-default/versions")
@tracer.capture_method
def list_platform_default_versions():
    items = _repository.list_platform_default_versions()
    return json_response({"items": [_plain(i) for i in items]}, preserve_keys=_PRESERVE_KEYS)
