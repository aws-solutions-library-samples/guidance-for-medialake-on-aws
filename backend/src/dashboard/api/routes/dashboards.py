"""Dashboard routes — personal dashboards, resolution, default pointer, reset.

Route registration order matters: literal paths (``/dashboards/active``,
``/dashboards/reset``) are registered before the dynamic
``/dashboards/<dashboard_id>`` routes so they are matched first.
"""

import os
from decimal import Decimal

from aws_lambda_powertools.event_handler.openapi.params import Query
from aws_lambda_powertools.metrics import MetricUnit
from domain.events import (
    DashboardCreated,
    DashboardDeleted,
    DashboardLayoutUpdated,
    WidgetAdded,
    WidgetRemoved,
)
from domain.models import (
    DashboardLayouts,
    DefaultPointer,
    PersonalDashboard,
    PlatformDefault,
    TenantStandard,
    WidgetConfig,
)
from domain.realtime import publish_layout_updated
from domain.services import (
    TIER_USER,
    WIDGET_CONSTRAINTS,
    WidgetConstraint,
    build_copy_from_governing,
    check_dashboard_limit,
    compute_governing_update,
    is_user_customization_allowed,
    resolve_dashboard,
    validate_layout,
)
from handler import app, logger, metrics, tracer
from infra.repositories import (
    DashboardRepository,
    PointerExistsError,
    VersionConflictError,
)
from pydantic import Field

from shared_utilities import (
    get_current_context,
    json_response,
    new_id,
    no_content_response,
    paginated_response,
    parse_request_body,
    utc_iso,
)
from shared_utilities.api_helpers import to_snake_case_dict
from shared_utilities.events import publish_event
from shared_utilities.exceptions import (
    ConflictError,
    ErrorCodes,
    ForbiddenError,
    MediaLakeError,
    NotFoundError,
)
from shared_utilities.exceptions import ValidationError as AppValidationError
from shared_utilities.models import BaseRequest, BaseResponse

_TABLE_NAME = os.environ.get("DASHBOARD_TABLE_NAME", "")
_repository = DashboardRepository(_TABLE_NAME)

# Widget ``config`` payloads are opaque user data — never case-convert them
# at the response boundary.
_PRESERVE_KEYS = frozenset({"config"})

# Governing-tier identifiers accepted by ``copyFrom``
_COPY_FROM_TENANT_STANDARD = "tenant-standard"
_COPY_FROM_PLATFORM_DEFAULT = "platform-default"


# ---------------------------------------------------------------------------
# Errors with dashboard-specific error codes
# ---------------------------------------------------------------------------


class LayoutValidationError(MediaLakeError):
    """Layout/widget validation failed (400 INVALID_LAYOUT / MAX_WIDGETS_EXCEEDED)."""

    def __init__(
        self,
        message: str,
        error_code: str = ErrorCodes.INVALID_LAYOUT,
        details: list | None = None,
    ):
        super().__init__(message, error_code=error_code, status_code=400)
        self.details = details


class MaxDashboardsError(MediaLakeError):
    """User hit the dashboard count cap (400 MAX_DASHBOARDS_EXCEEDED)."""

    def __init__(self):
        super().__init__(
            "Maximum of 100 dashboards reached",
            error_code=ErrorCodes.MAX_DASHBOARDS_EXCEEDED,
            status_code=400,
        )


class DashboardVersionConflictError(MediaLakeError):
    """Optimistic concurrency failure (409 VERSION_CONFLICT)."""

    def __init__(self, message: str = "Dashboard was modified by another request"):
        super().__init__(message, error_code=ErrorCodes.VERSION_CONFLICT, status_code=409)


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class CreateDashboardRequest(BaseRequest):
    name: str = Field(default="My Dashboard", max_length=255)
    description: str = Field(default="", max_length=1000)
    copy_from: str | None = Field(
        default=None
    )  # dashboardId | "tenant-standard" | "platform-default"
    widgets: list[dict] | None = Field(default=None)
    layouts: dict | None = Field(default=None)
    set_default: bool = Field(default=False)


class UpdateDashboardRequest(BaseRequest):
    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=1000)
    widgets: list[dict] | None = Field(default=None)
    layouts: dict | None = Field(default=None)
    version: int = Field(...)  # Required for optimistic concurrency


class DashboardResponse(BaseResponse):
    dashboard_id: str
    name: str = ""
    description: str = ""
    widgets: list[dict] = Field(default_factory=list)
    layouts: dict = Field(default_factory=dict)
    source: dict | None = None
    version: int = 1
    is_default: bool = False
    created_at: str = ""
    updated_at: str = ""


class ActiveDashboardResponse(BaseResponse):
    dashboard_id: str = ""
    name: str = ""
    description: str = ""
    widgets: list[dict] = Field(default_factory=list)
    layouts: dict = Field(default_factory=dict)
    source: str = ""  # "user" | "tenant-standard" | "platform-default"
    enforcement: dict = Field(default_factory=dict)
    governing_update: dict | None = None
    is_default: bool = False
    version: int = 1
    created_at: str = ""
    updated_at: str = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _plain(value):
    """Recursively convert DynamoDB ``Decimal`` values to int/float.

    Opaque widget ``config`` payloads bypass Pydantic coercion, so Decimals
    read from DynamoDB would otherwise leak into the pure-Python domain layer
    (where ``json.dumps`` rejects them).
    """
    if isinstance(value, Decimal):
        return int(value) if value == int(value) else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _dynamo_safe(value):
    """Recursively convert floats to ``Decimal`` for DynamoDB writes.

    Opaque widget ``config`` values from request JSON may be floats, which
    boto3's resource layer rejects.
    """
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _dynamo_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_dynamo_safe(v) for v in value]
    return value


def _get_governing(tenant_id: str) -> tuple[TenantStandard | None, PlatformDefault | None]:
    """Fetch and hydrate the governing-tier records for enforcement/resolution."""
    ts_item = _repository.get_tenant_standard(tenant_id)
    pd_item = _repository.get_platform_default()
    tenant_standard = TenantStandard.model_validate(_plain(ts_item)) if ts_item else None
    platform_default = PlatformDefault.model_validate(_plain(pd_item)) if pd_item else None
    return tenant_standard, platform_default


def _hydrate_content(
    widgets: list[dict] | None, layouts: dict | None
) -> tuple[list[WidgetConfig], DashboardLayouts]:
    """Hydrate request widgets/layouts (camelCase wire format) into domain models.

    Widget fields (``id``/``type``/``config``) are case-invariant and the
    ``config`` subtree is opaque user data, so widgets are validated verbatim.
    Layout items carry camelCase keys (``minW``) that must become snake_case.
    """
    widget_models = [WidgetConfig.model_validate(w) for w in widgets or []]
    layouts_model = DashboardLayouts.model_validate(to_snake_case_dict(layouts or {}))
    return widget_models, layouts_model


def _load_widget_constraints() -> dict[str, WidgetConstraint]:
    """Build layout constraints from the widget-definitions catalog.

    Admin changes to widget definitions (PUT /dashboards/widgets/definitions)
    must drive write-time layout validation. Falls back to the built-in
    ``WIDGET_CONSTRAINTS`` table when the definitions read fails or yields
    no usable definitions.
    """
    try:
        definitions = _repository.list_widget_definitions()
    except Exception:
        logger.warning("Failed to load widget definitions — using built-in constraints")
        return WIDGET_CONSTRAINTS

    constraints: dict[str, WidgetConstraint] = {}
    for defn in definitions:
        defn = _plain(defn)
        try:
            constraints[defn["type"]] = WidgetConstraint(
                default_w=int(defn["default_size"]["w"]),
                default_h=int(defn["default_size"]["h"]),
                min_w=int(defn["min_size"]["w"]),
                min_h=int(defn["min_size"]["h"]),
                max_w=int(defn["max_size"]["w"]),
                max_h=int(defn["max_size"]["h"]),
            )
        except (KeyError, TypeError, ValueError):
            logger.warning(
                "Skipping malformed widget definition",
                extra={"widget_type": defn.get("type")},
            )
    return constraints or WIDGET_CONSTRAINTS


def _require_valid_layout(widgets: list[WidgetConfig], layouts: DashboardLayouts) -> None:
    result = validate_layout(widgets, layouts, constraints=_load_widget_constraints())
    if not result.valid:
        raise LayoutValidationError(
            "; ".join(f"{e.field}: {e.message}" for e in result.errors),
            error_code=result.error_code or ErrorCodes.INVALID_LAYOUT,
            details=[{"field": e.field, "message": e.message} for e in result.errors],
        )


def _dashboard_out(item: dict, *, is_default: bool, read_only: bool | None = None) -> dict:
    """Shape a stored dashboard item into the response dict (snake_case).

    ``json_response``/``paginated_response`` convert keys to camelCase at the
    boundary, so nested widget/layout keys stay recursive-converted too.
    """
    out = DashboardResponse.model_validate({**item, "is_default": is_default}).model_dump(
        by_alias=False
    )
    if read_only is not None:
        out["read_only"] = read_only
    return out


# ---------------------------------------------------------------------------
# Collection routes
# ---------------------------------------------------------------------------


@app.get("/dashboards")
@tracer.capture_method
def list_dashboards(
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    cursor: str | None = Query(default=None),
):
    ctx = get_current_context()
    items, next_cursor = _repository.list_dashboards(
        ctx.tenant_id, ctx.user_id, limit=page_size, cursor=cursor
    )
    pointer_id = _repository.get_default_pointer(ctx.tenant_id, ctx.user_id)
    tenant_standard, platform_default = _get_governing(ctx.tenant_id)
    customization_allowed = is_user_customization_allowed(platform_default, tenant_standard)

    shaped = [
        _dashboard_out(
            item,
            is_default=item.get("dashboard_id") == pointer_id,
            read_only=True if not customization_allowed else None,
        )
        for item in items
    ]
    return paginated_response(
        items=shaped,
        next_cursor=next_cursor,
        page_size=page_size,
        preserve_keys=_PRESERVE_KEYS,
    )


@app.post("/dashboards")
@tracer.capture_method
def create_dashboard():
    ctx = get_current_context()
    body = parse_request_body(app, CreateDashboardRequest)

    tenant_standard, platform_default = _get_governing(ctx.tenant_id)
    if not is_user_customization_allowed(platform_default, tenant_standard):
        raise ForbiddenError("Dashboard customization is not permitted")

    count = _repository.count_dashboards(ctx.tenant_id, ctx.user_id)
    if not check_dashboard_limit(count).valid:
        raise MaxDashboardsError()

    dashboard_id = new_id()
    source: dict | None = None

    if body.copy_from == _COPY_FROM_TENANT_STANDARD:
        if tenant_standard is None:
            raise NotFoundError("Tenant standard dashboard not found")
        copy = build_copy_from_governing(
            tenant_standard, dashboard_id, ctx.tenant_id, ctx.user_id, name=body.name
        )
        widget_models, layouts_model = copy.widgets, copy.layouts
        source = copy.source.model_dump() if copy.source else None
    elif body.copy_from == _COPY_FROM_PLATFORM_DEFAULT:
        if platform_default is None:
            raise NotFoundError("Platform default dashboard not found")
        copy = build_copy_from_governing(
            platform_default, dashboard_id, ctx.tenant_id, ctx.user_id, name=body.name
        )
        widget_models, layouts_model = copy.widgets, copy.layouts
        source = copy.source.model_dump() if copy.source else None
    elif body.copy_from:
        src = _repository.get_dashboard(ctx.tenant_id, ctx.user_id, body.copy_from)
        if src is None:
            raise NotFoundError(f"Dashboard {body.copy_from} not found")
        src = _plain(src)
        widget_models = [WidgetConfig.model_validate(w) for w in src.get("widgets") or []]
        layouts_model = DashboardLayouts.model_validate(src.get("layouts") or {})
        source = {"type": "copy", "id": body.copy_from, "version": int(src.get("version") or 1)}
    else:
        widget_models, layouts_model = _hydrate_content(body.widgets, body.layouts)

    _require_valid_layout(widget_models, layouts_model)

    now = utc_iso()
    dashboard = _dynamo_safe(
        {
            "dashboard_id": dashboard_id,
            "tenant_id": ctx.tenant_id,
            "user_id": ctx.user_id,
            "name": body.name,
            "description": body.description,
            "widgets": [w.model_dump(exclude_none=True) for w in widget_models],
            "layouts": layouts_model.model_dump(exclude_none=True),
            "source": source,
            "version": 1,
            "created_at": now,
            "updated_at": now,
        }
    )

    if body.set_default:
        if _repository.get_default_pointer(ctx.tenant_id, ctx.user_id) is None:
            # Copy-on-write path: dashboard + DEFAULT pointer in one transaction.
            try:
                _repository.create_with_pointer(ctx.tenant_id, ctx.user_id, dashboard)
            except PointerExistsError as exc:
                raise ConflictError("A default dashboard was created concurrently") from exc
        else:
            _repository.put_dashboard(ctx.tenant_id, ctx.user_id, dashboard)
            _repository.set_default_pointer(ctx.tenant_id, ctx.user_id, dashboard_id)
    else:
        _repository.put_dashboard(ctx.tenant_id, ctx.user_id, dashboard)

    publish_event(
        DashboardCreated(
            dashboard_id=dashboard_id,
            tenant_id=ctx.tenant_id,
            name=body.name,
            widget_count=len(widget_models),
            copied_from=body.copy_from or "",
        )
    )
    metrics.add_metric(name="DashboardCreated", unit=MetricUnit.Count, value=1)
    logger.info(
        "Dashboard created",
        extra={"dashboard_id": dashboard_id, "copied_from": body.copy_from},
    )

    return json_response(
        _dashboard_out(dashboard, is_default=body.set_default),
        status_code=201,
        preserve_keys=_PRESERVE_KEYS,
    )


# ---------------------------------------------------------------------------
# Literal routes — MUST be registered before /dashboards/<dashboard_id>
# ---------------------------------------------------------------------------


@app.get("/dashboards/active")
@tracer.capture_method
def get_active_dashboard():
    ctx = get_current_context()
    data = _plain(_repository.resolve_batch(ctx.tenant_id, ctx.user_id))

    personal = PersonalDashboard.model_validate(data["personal"]) if data["personal"] else None
    pointer = DefaultPointer.model_validate(data["pointer"]) if data["pointer"] else None
    tenant_standard = (
        TenantStandard.model_validate(data["tenant_standard"]) if data["tenant_standard"] else None
    )
    platform_default = (
        PlatformDefault.model_validate(data["platform_default"])
        if data["platform_default"]
        else None
    )

    result = resolve_dashboard(personal, pointer, tenant_standard, platform_default)
    resolved = result.dashboard

    if result.source_tier == TIER_USER:
        governing_update = compute_governing_update(resolved, tenant_standard, platform_default)
        dashboard_id = resolved.dashboard_id
        name = resolved.name
        description = resolved.description
        is_default = True
    else:
        governing_update = None
        dashboard_id = result.source_tier
        name = ""
        description = ""
        is_default = False

    payload = ActiveDashboardResponse.model_validate(
        {
            "dashboard_id": dashboard_id,
            "name": name,
            "description": description,
            "widgets": [w.model_dump(exclude_none=True) for w in resolved.widgets],
            "layouts": resolved.layouts.model_dump(exclude_none=True),
            "source": result.source_tier,
            "enforcement": {
                "allow_user_customization": result.enforcement.allow_user_customization
            },
            "governing_update": (
                {
                    "tier": governing_update.tier,
                    "current_version": governing_update.current_version,
                    "copied_version": governing_update.copied_version,
                }
                if governing_update
                else None
            ),
            "is_default": is_default,
            "version": resolved.version,
            "created_at": resolved.created_at,
            "updated_at": resolved.updated_at,
        }
    ).model_dump(by_alias=False)

    return json_response(payload, preserve_keys=_PRESERVE_KEYS)


@app.post("/dashboards/reset")
@tracer.capture_method
def reset_dashboard():
    ctx = get_current_context()

    tenant_standard, platform_default = _get_governing(ctx.tenant_id)
    if not is_user_customization_allowed(platform_default, tenant_standard):
        raise ForbiddenError("Dashboard customization is not permitted")

    pointer_id = _repository.get_default_pointer(ctx.tenant_id, ctx.user_id)
    if pointer_id is None:
        raise AppValidationError("No personal default dashboard exists to reset")

    personal = _repository.get_dashboard(ctx.tenant_id, ctx.user_id, pointer_id)
    if personal is None:
        raise NotFoundError(f"Dashboard {pointer_id} not found")
    personal = _plain(personal)

    # Resolve the governing dashboard (resolution without the user tier).
    governing_result = resolve_dashboard(None, None, tenant_standard, platform_default)
    copy = build_copy_from_governing(
        governing_result.dashboard,
        pointer_id,
        ctx.tenant_id,
        ctx.user_id,
        name=personal.get("name") or "My Dashboard",
    )

    updated = {
        **personal,
        "widgets": [w.model_dump(exclude_none=True) for w in copy.widgets],
        "layouts": copy.layouts.model_dump(exclude_none=True),
        "source": copy.source.model_dump() if copy.source else None,
    }
    # Reset re-stamps source to the current governing version, so any prior
    # banner dismissal is obsolete.
    updated.pop("dismissed_governing_version", None)
    updated = _dynamo_safe(updated)

    try:
        stored = _repository.put_dashboard(
            ctx.tenant_id,
            ctx.user_id,
            updated,
            expected_version=int(personal.get("version") or 1),
        )
    except VersionConflictError as exc:
        raise DashboardVersionConflictError() from exc

    publish_event(
        DashboardLayoutUpdated(
            dashboard_id=pointer_id,
            tenant_id=ctx.tenant_id,
            widget_count=len(copy.widgets),
            action="reset",
        )
    )
    publish_layout_updated(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, dashboard_id=pointer_id, action="reset"
    )
    metrics.add_metric(name="DashboardReset", unit=MetricUnit.Count, value=1)
    logger.info(
        "Dashboard reset to governing tier",
        extra={"dashboard_id": pointer_id, "tier": governing_result.source_tier},
    )

    return json_response(_dashboard_out(stored, is_default=True), preserve_keys=_PRESERVE_KEYS)


# ---------------------------------------------------------------------------
# Item routes
# ---------------------------------------------------------------------------


@app.get("/dashboards/<dashboard_id>")
@tracer.capture_method
def get_dashboard(dashboard_id: str):
    ctx = get_current_context()
    item = _repository.get_dashboard(ctx.tenant_id, ctx.user_id, dashboard_id)
    if item is None:
        raise NotFoundError(f"Dashboard {dashboard_id} not found")
    pointer_id = _repository.get_default_pointer(ctx.tenant_id, ctx.user_id)
    return json_response(
        _dashboard_out(item, is_default=dashboard_id == pointer_id),
        preserve_keys=_PRESERVE_KEYS,
    )


@app.put("/dashboards/<dashboard_id>")
@tracer.capture_method
def update_dashboard(dashboard_id: str):
    ctx = get_current_context()
    body = parse_request_body(app, UpdateDashboardRequest)

    tenant_standard, platform_default = _get_governing(ctx.tenant_id)
    if not is_user_customization_allowed(platform_default, tenant_standard):
        raise ForbiddenError("Dashboard customization is not permitted")

    existing = _repository.get_dashboard(ctx.tenant_id, ctx.user_id, dashboard_id)
    if existing is None:
        raise NotFoundError(f"Dashboard {dashboard_id} not found")
    existing = _plain(existing)

    if body.widgets is not None or body.layouts is not None:
        widget_models, layouts_model = _hydrate_content(
            body.widgets if body.widgets is not None else existing.get("widgets") or [],
            body.layouts if body.layouts is not None else existing.get("layouts") or {},
        )
    else:
        widget_models = [WidgetConfig.model_validate(w) for w in existing.get("widgets") or []]
        layouts_model = DashboardLayouts.model_validate(existing.get("layouts") or {})

    _require_valid_layout(widget_models, layouts_model)

    updated = {
        **existing,
        "widgets": [w.model_dump(exclude_none=True) for w in widget_models],
        "layouts": layouts_model.model_dump(exclude_none=True),
    }
    if body.name is not None:
        updated["name"] = body.name
    if body.description is not None:
        updated["description"] = body.description
    updated = _dynamo_safe(updated)

    try:
        stored = _repository.put_dashboard(
            ctx.tenant_id, ctx.user_id, updated, expected_version=body.version
        )
    except VersionConflictError as exc:
        raise DashboardVersionConflictError() from exc

    publish_event(
        DashboardLayoutUpdated(
            dashboard_id=dashboard_id,
            tenant_id=ctx.tenant_id,
            widget_count=len(widget_models),
            action="save",
        )
    )
    publish_layout_updated(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, dashboard_id=dashboard_id, action="save"
    )

    # Widget add/remove diff events
    old_types = {w.get("id"): w.get("type", "") for w in existing.get("widgets") or []}
    new_types = {w.id: w.type for w in widget_models}
    for widget_id in new_types.keys() - old_types.keys():
        publish_event(
            WidgetAdded(
                dashboard_id=dashboard_id,
                tenant_id=ctx.tenant_id,
                widget_id=widget_id,
                widget_type=new_types[widget_id],
            )
        )
    for widget_id in old_types.keys() - new_types.keys():
        publish_event(
            WidgetRemoved(
                dashboard_id=dashboard_id,
                tenant_id=ctx.tenant_id,
                widget_id=widget_id,
                widget_type=old_types[widget_id],
            )
        )

    metrics.add_metric(name="DashboardUpdated", unit=MetricUnit.Count, value=1)

    pointer_id = _repository.get_default_pointer(ctx.tenant_id, ctx.user_id)
    return json_response(
        _dashboard_out(stored, is_default=dashboard_id == pointer_id),
        preserve_keys=_PRESERVE_KEYS,
    )


@app.delete("/dashboards/<dashboard_id>")
@tracer.capture_method
def delete_dashboard(dashboard_id: str):
    ctx = get_current_context()

    tenant_standard, platform_default = _get_governing(ctx.tenant_id)
    if not is_user_customization_allowed(platform_default, tenant_standard):
        raise ForbiddenError("Dashboard customization is not permitted")

    # When the dashboard is the current default, the repository deletes the
    # dashboard, DEFAULT pointer, and shadow in one transaction so resolution
    # falls back to the governing tiers (F1.4 — deleting the last dashboard
    # is allowed).
    deleted = _repository.delete_dashboard(ctx.tenant_id, ctx.user_id, dashboard_id)
    if not deleted:
        raise NotFoundError(f"Dashboard {dashboard_id} not found")

    publish_event(DashboardDeleted(dashboard_id=dashboard_id, tenant_id=ctx.tenant_id))
    metrics.add_metric(name="DashboardDeleted", unit=MetricUnit.Count, value=1)
    logger.info("Dashboard deleted", extra={"dashboard_id": dashboard_id})

    return no_content_response()


@app.post("/dashboards/<dashboard_id>/set-default")
@tracer.capture_method
def set_default_dashboard(dashboard_id: str):
    ctx = get_current_context()

    tenant_standard, platform_default = _get_governing(ctx.tenant_id)
    if not is_user_customization_allowed(platform_default, tenant_standard):
        raise ForbiddenError("Dashboard customization is not permitted")

    item = _repository.get_dashboard(ctx.tenant_id, ctx.user_id, dashboard_id)
    if item is None:
        raise NotFoundError(f"Dashboard {dashboard_id} not found")

    # Pointer + shadow committed in one transaction — the dashboard
    # record itself is untouched.
    _repository.set_default_pointer(ctx.tenant_id, ctx.user_id, dashboard_id)

    publish_event(
        DashboardLayoutUpdated(
            dashboard_id=dashboard_id,
            tenant_id=ctx.tenant_id,
            widget_count=len(item.get("widgets") or []),
            action="set-default",
        )
    )
    publish_layout_updated(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        dashboard_id=dashboard_id,
        action="set-default",
    )
    logger.info("Default dashboard set", extra={"dashboard_id": dashboard_id})

    return json_response(_dashboard_out(item, is_default=True), preserve_keys=_PRESERVE_KEYS)


@app.post("/dashboards/<dashboard_id>/dismiss-update")
@tracer.capture_method
def dismiss_governing_update(dashboard_id: str):
    ctx = get_current_context()

    item = _repository.get_dashboard(ctx.tenant_id, ctx.user_id, dashboard_id)
    if item is None:
        raise NotFoundError(f"Dashboard {dashboard_id} not found")

    source = item.get("source") or {}
    source_type = source.get("type")
    if source_type == _COPY_FROM_TENANT_STANDARD:
        governing = _repository.get_tenant_standard(ctx.tenant_id)
    elif source_type == _COPY_FROM_PLATFORM_DEFAULT:
        governing = _repository.get_platform_default()
    else:
        raise AppValidationError("Dashboard has no governing source to dismiss")

    if governing is None:
        raise AppValidationError("Governing dashboard no longer exists")

    # Persists dismissal only — no version bump, no updated_at change.
    _repository.dismiss_update(
        ctx.tenant_id,
        ctx.user_id,
        dashboard_id,
        int(governing.get("version") or 1),
    )

    return no_content_response()
