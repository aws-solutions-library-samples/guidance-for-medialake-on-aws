"""Dashboard domain services — pure Python, no AWS imports.

Resolution chain, enforcement evaluation, copy-on-write, governing-update
banner computation, and layout validation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from .models import (
    DashboardLayouts,
    DashboardSource,
    DefaultPointer,
    PersonalDashboard,
    PlatformDefault,
    TenantStandard,
    WidgetConfig,
)

# ---------------------------------------------------------------------------
# Widget constraints
# ---------------------------------------------------------------------------


@dataclass
class WidgetConstraint:
    """Size constraints (in grid units) for a widget type."""

    default_w: int
    default_h: int
    min_w: int
    min_h: int
    max_w: int
    max_h: int


WIDGET_CONSTRAINTS: dict[str, WidgetConstraint] = {
    "favorites": WidgetConstraint(default_w=6, default_h=4, min_w=3, min_h=2, max_w=12, max_h=8),
    "my-collections": WidgetConstraint(
        default_w=6, default_h=4, min_w=3, min_h=2, max_w=12, max_h=8
    ),
    "shared-collections": WidgetConstraint(
        default_w=6, default_h=4, min_w=3, min_h=2, max_w=12, max_h=8
    ),
    "recent-assets": WidgetConstraint(
        default_w=12, default_h=4, min_w=4, min_h=2, max_w=12, max_h=8
    ),
    "workflow-status": WidgetConstraint(
        default_w=6, default_h=4, min_w=4, min_h=2, max_w=12, max_h=6
    ),
}

# react-grid-layout responsive column counts per breakpoint (lg/md/sm), aligned
# with the frontend grid (COLS). Width bounds below are expressed in the
# 12-column ``lg`` coordinate space; a breakpoint with fewer columns than a
# widget's min width renders that widget full-width (necessarily narrower than
# ``min_w``), so the width bounds must not be enforced there.
BREAKPOINT_COLS: dict[str, int] = {"lg": 12, "md": 6, "sm": 1}

# Resolution tiers / source types
TIER_USER = "user"
TIER_TENANT_STANDARD = "tenant-standard"
TIER_PLATFORM_DEFAULT = "platform-default"

PLATFORM_DEFAULT_ID = "platform-default"

# ---------------------------------------------------------------------------
# Enforcement evaluation
# ---------------------------------------------------------------------------


@dataclass
class EffectiveEnforcement:
    """Enforcement flags after combining platform and tenant tiers."""

    allow_user_customization: bool


def is_user_customization_allowed(
    platform_default: PlatformDefault | None,
    tenant_standard: TenantStandard | None,
) -> bool:
    """User customization is allowed when BOTH the platform allows it AND
    either no tenant standard exists or the tenant allows it."""
    platform_allows = (
        platform_default is None or platform_default.enforcement.allow_user_customization
    )
    tenant_allows = tenant_standard is None or tenant_standard.enforcement.allow_user_customization
    return platform_allows and tenant_allows


def _is_tenant_standard_allowed(platform_default: PlatformDefault | None) -> bool:
    return platform_default is None or platform_default.enforcement.allow_tenant_standard


# ---------------------------------------------------------------------------
# Resolution chain
# ---------------------------------------------------------------------------


@dataclass
class ResolutionResult:
    """Outcome of the dashboard resolution chain."""

    dashboard: PersonalDashboard | TenantStandard | PlatformDefault
    source_tier: str  # "user" | "tenant-standard" | "platform-default"
    enforcement: EffectiveEnforcement


def resolve_dashboard(
    personal_default: PersonalDashboard | None,
    default_pointer: DefaultPointer | None,
    tenant_standard: TenantStandard | None,
    platform_default: PlatformDefault | None,
) -> ResolutionResult:
    """Resolve the effective dashboard: user > tenant-standard > platform-default.

    The user tier is selected only when ``personal_default`` and
    ``default_pointer`` agree on the dashboard id: ``personal_default`` may be
    a denormalized shadow read, and a shadow left over from a race must never
    be served as the active personal default.
    """
    allow_customization = is_user_customization_allowed(platform_default, tenant_standard)
    enforcement = EffectiveEnforcement(allow_user_customization=allow_customization)

    if (
        allow_customization
        and personal_default is not None
        and default_pointer is not None
        and personal_default.dashboard_id == default_pointer.dashboard_id
    ):
        return ResolutionResult(
            dashboard=personal_default,
            source_tier=TIER_USER,
            enforcement=enforcement,
        )

    if _is_tenant_standard_allowed(platform_default) and tenant_standard is not None:
        return ResolutionResult(
            dashboard=tenant_standard,
            source_tier=TIER_TENANT_STANDARD,
            enforcement=enforcement,
        )

    return ResolutionResult(
        dashboard=platform_default if platform_default is not None else PlatformDefault(),
        source_tier=TIER_PLATFORM_DEFAULT,
        enforcement=enforcement,
    )


# ---------------------------------------------------------------------------
# Copy-on-write
# ---------------------------------------------------------------------------


def build_copy_from_governing(
    governing: TenantStandard | PlatformDefault,
    dashboard_id: str,
    tenant_id: str,
    user_id: str,
    name: str = "My Dashboard",
) -> PersonalDashboard:
    """Build a personal dashboard as a copy of a governing tier record.

    Stamps ``source`` with the governing tier type, identifier, and version
    so governing-update banners can be computed later.
    """
    if isinstance(governing, TenantStandard):
        source_type = TIER_TENANT_STANDARD
        source_id = governing.tenant_id or tenant_id
    else:
        source_type = TIER_PLATFORM_DEFAULT
        source_id = PLATFORM_DEFAULT_ID

    return PersonalDashboard(
        dashboard_id=dashboard_id,
        tenant_id=tenant_id,
        user_id=user_id,
        name=name,
        widgets=[w.model_copy(deep=True) for w in governing.widgets],
        layouts=governing.layouts.model_copy(deep=True),
        source=DashboardSource(
            type=source_type,
            id=source_id,
            version=governing.version,
        ),
    )


# ---------------------------------------------------------------------------
# Governing-update banner computation
# ---------------------------------------------------------------------------


@dataclass
class GoverningUpdate:
    """Signals that the governing tier changed since this dashboard was copied."""

    tier: str  # "tenant-standard" | "platform-default"
    current_version: int
    copied_version: int


def compute_governing_update(
    dashboard: PersonalDashboard,
    tenant_standard: TenantStandard | None,
    platform_default: PlatformDefault | None,
) -> GoverningUpdate | None:
    """Return a GoverningUpdate if the dashboard's governing source has a
    newer, non-dismissed version; otherwise None."""
    source = dashboard.source
    if source is None or source.type not in (TIER_TENANT_STANDARD, TIER_PLATFORM_DEFAULT):
        return None

    if source.type == TIER_TENANT_STANDARD:
        governing_version = tenant_standard.version if tenant_standard is not None else None
    else:
        governing_version = platform_default.version if platform_default is not None else None

    if governing_version is None:
        return None

    if governing_version <= source.version:
        return None

    dismissed = dashboard.dismissed_governing_version
    if dismissed is not None and governing_version <= dismissed:
        return None

    return GoverningUpdate(
        tier=source.type,
        current_version=governing_version,
        copied_version=source.version,
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

ERROR_CODE_INVALID_LAYOUT = "INVALID_LAYOUT"
ERROR_CODE_MAX_WIDGETS_EXCEEDED = "MAX_WIDGETS_EXCEEDED"
ERROR_CODE_MAX_DASHBOARDS_EXCEEDED = "MAX_DASHBOARDS_EXCEEDED"

MAX_WIDGETS = 20
MAX_WIDGET_CONFIG_BYTES = 4096
MAX_DASHBOARD_BYTES = 32768
MAX_DASHBOARDS = 100


@dataclass
class ValidationError:
    """A single validation failure."""

    field: str
    message: str


@dataclass
class ValidationResult:
    """Outcome of a validation pass."""

    valid: bool
    errors: list[ValidationError] = field(default_factory=list)
    error_code: str | None = None  # "INVALID_LAYOUT" | "MAX_WIDGETS_EXCEEDED"


def validate_layout(
    widgets: list[WidgetConfig],
    layouts: DashboardLayouts,
    constraints: dict[str, WidgetConstraint] | None = None,
    max_widgets: int = MAX_WIDGETS,
    max_widget_config_bytes: int = MAX_WIDGET_CONFIG_BYTES,
    max_dashboard_bytes: int = MAX_DASHBOARD_BYTES,
) -> ValidationResult:
    """Validate widgets and layouts against constraints and size caps.

    ``constraints`` is injectable so callers can supply widget definitions
    loaded from storage; defaults to the built-in V1.0 table.
    """
    if constraints is None:
        constraints = WIDGET_CONSTRAINTS

    errors: list[ValidationError] = []

    # 1. Widget count cap
    if len(widgets) > max_widgets:
        return ValidationResult(
            valid=False,
            errors=[
                ValidationError(
                    field="widgets",
                    message=f"Dashboard has {len(widgets)} widgets; maximum is {max_widgets}",
                )
            ],
            error_code=ERROR_CODE_MAX_WIDGETS_EXCEEDED,
        )

    widget_types: dict[str, str] = {}

    for index, widget in enumerate(widgets):
        # 2. Unknown widget type
        if widget.type not in constraints:
            errors.append(
                ValidationError(
                    field=f"widgets[{index}].type",
                    message=f"Unknown widget type: {widget.type}",
                )
            )
        else:
            widget_types[widget.id] = widget.type

        # 4. Per-widget config cap
        config_bytes = len(json.dumps(widget.config).encode("utf-8"))
        if config_bytes > max_widget_config_bytes:
            errors.append(
                ValidationError(
                    field=f"widgets[{index}].config",
                    message=(
                        f"Widget config is {config_bytes} bytes; "
                        f"maximum is {max_widget_config_bytes}"
                    ),
                )
            )

    # 3. Per-type size bounds across all breakpoints
    for breakpoint_name in ("lg", "md", "sm"):
        cols = BREAKPOINT_COLS.get(breakpoint_name, 12)
        for item in getattr(layouts, breakpoint_name):
            widget_type = widget_types.get(item.i)
            if widget_type is None:
                continue
            constraint = constraints[widget_type]
            # Width bounds are in the 12-column space and only apply on a
            # breakpoint with at least as many columns as the widget's min
            # width. On a narrower responsive breakpoint (e.g. the 1-column
            # ``sm`` stack) the widget is legitimately full-width and narrower
            # than ``min_w`` — enforcing the bounds there previously rejected
            # every newly-added widget (its ``sm`` item is width 1 < min_w).
            if cols >= constraint.min_w and not (constraint.min_w <= item.w <= constraint.max_w):
                errors.append(
                    ValidationError(
                        field=f"layouts.{breakpoint_name}.{item.i}.w",
                        message=(
                            f"Width {item.w} is outside bounds "
                            f"[{constraint.min_w}, {constraint.max_w}] for {widget_type}"
                        ),
                    )
                )
            if not (constraint.min_h <= item.h <= constraint.max_h):
                errors.append(
                    ValidationError(
                        field=f"layouts.{breakpoint_name}.{item.i}.h",
                        message=(
                            f"Height {item.h} is outside bounds "
                            f"[{constraint.min_h}, {constraint.max_h}] for {widget_type}"
                        ),
                    )
                )

    # 5. Total dashboard size cap
    total_payload = {
        "widgets": [w.model_dump() for w in widgets],
        "layouts": layouts.model_dump(),
    }
    total_bytes = len(json.dumps(total_payload).encode("utf-8"))
    if total_bytes > max_dashboard_bytes:
        errors.append(
            ValidationError(
                field="dashboard",
                message=(
                    f"Dashboard payload is {total_bytes} bytes; maximum is {max_dashboard_bytes}"
                ),
            )
        )

    if errors:
        return ValidationResult(valid=False, errors=errors, error_code=ERROR_CODE_INVALID_LAYOUT)
    return ValidationResult(valid=True)


def check_dashboard_limit(
    current_count: int, max_dashboards: int = MAX_DASHBOARDS
) -> ValidationResult:
    """Check whether the user can create another dashboard."""
    if current_count >= max_dashboards:
        return ValidationResult(
            valid=False,
            errors=[
                ValidationError(
                    field="dashboards",
                    message=(f"User has {current_count} dashboards; maximum is {max_dashboards}"),
                )
            ],
            error_code=ERROR_CODE_MAX_DASHBOARDS_EXCEEDED,
        )
    return ValidationResult(valid=True)
