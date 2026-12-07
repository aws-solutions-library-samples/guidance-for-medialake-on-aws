"""GET/PUT /config/theme-policy — per-tenant theme policy (admin surface).

This is the **administration** surface: it is capability-gated
(``config:read`` / ``config:update`` at the edge) and writes additionally
require tenant admin (``*:*`` in the caller's tenant). The policy is per
tenant and written only for ``ctx.tenant_id``, so this is not a platform
operation. Ordinary users never call it —
their app shell reads the resolved policy from ``GET /me/theme``, which is
self-scoped. Keeping the two apart is deliberate: theme administration is a
config concern, while "which theme applies to me" is a property of the caller.
"""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from handler import app, tracer
from repository import ConfigRepository

from models import ThemePolicyResponse, UpdateThemePolicyRequest
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError, ValidationError

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
repository = ConfigRepository(TABLE_NAME)

# Built-in theme ids shipped by the frontend. A policy may hide any of these
# and may name one as the org default. Mirrors ``BUILT_IN_THEME_IDS`` in
# ``frontend/src/config/theme-types.ts`` — keep in sync when themes are added.
BUILT_IN_THEME_IDS = frozenset(
    {
        "classic",
        "slate",
        "mist",
        "aurora",
        "frost",
        "obsidian",
        "neon",
        "waves",
        "silk",
        "brutalist",
        "catppuccin",
        "tokyo-night",
        "dracula",
        "nord",
    }
)


def _require_tenant_admin():
    """Writes need tenant admin (``*:*``); the edge already required config:update."""
    ctx = get_current_context()
    if not getattr(ctx, "is_admin", False):
        raise ForbiddenError("tenant administrator privileges required")
    return ctx


@app.get("/config/theme-policy")
@tracer.capture_method
def get_theme_policy():
    """Get the calling tenant's theme policy (defaults when unset)."""
    ctx = get_current_context()
    metrics.add_metric(name="GetThemePolicy", unit=MetricUnit.Count, value=1)

    policy = repository.get_theme_policy(ctx.tenant_id)
    response = ThemePolicyResponse.from_domain(policy, ctx.tenant_id)
    return json_response(response.model_dump(mode="json", by_alias=True))


@app.put("/config/theme-policy")
@tracer.capture_method
def update_theme_policy():
    """Merge a partial update into the calling tenant's theme policy."""
    ctx = _require_tenant_admin()
    metrics.add_metric(name="UpdateThemePolicy", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, UpdateThemePolicyRequest)
    # exclude_unset so an omitted key is preserved while an explicit null
    # (lockedPrimaryColor) is applied.
    supplied = request.model_dump(exclude_unset=True)

    hidden = supplied.get("hiddenBuiltInThemes")
    if hidden is not None:
        unknown = sorted(set(hidden) - BUILT_IN_THEME_IDS)
        if unknown:
            raise ValidationError(
                f"hiddenBuiltInThemes contains unknown built-in theme ids: {', '.join(unknown)}"
            )

    changes: dict = {}
    if "defaultThemeId" in supplied:
        changes["default_theme_id"] = supplied["defaultThemeId"]
    if "defaultColorMode" in supplied:
        changes["default_color_mode"] = supplied["defaultColorMode"]
    if "defaultReduceEffects" in supplied:
        changes["default_reduce_effects"] = supplied["defaultReduceEffects"]
    if "lockedPrimaryColor" in supplied:
        changes["locked_primary_color"] = supplied["lockedPrimaryColor"]
    if "hiddenBuiltInThemes" in supplied:
        changes["hidden_built_in_themes"] = list(hidden or [])
    if "branding" in supplied:
        branding = supplied["branding"] or {}
        changes["branding"] = {
            "favicon_url": branding.get("faviconUrl"),
            "small_logo_url": branding.get("smallLogoUrl"),
            "full_logo_url": branding.get("fullLogoUrl"),
            "logo_alt_text": branding.get("logoAltText") or "",
            "org_display_name": branding.get("orgDisplayName") or "",
        }

    policy = repository.update_theme_policy(ctx.tenant_id, changes, actor=ctx.user_id)
    logger.info(
        "Theme policy updated",
        extra={"tenant_id": ctx.tenant_id, "fields": sorted(changes.keys())},
    )
    response = ThemePolicyResponse.from_domain(policy, ctx.tenant_id)
    return json_response(response.model_dump(mode="json", by_alias=True))


@app.get("/config/theme-runtime")
@tracer.capture_method
def get_theme_runtime():
    """Resolved theme context for the CALLING USER (self-scoped, non-admin).

    This is the only theme endpoint ordinary users call, and it is deliberately
    separate from the admin surface above:

    * it is read-only and scoped to the caller's own tenant (no id is accepted
      from the request), so it needs no ``config`` capability — same rationale
      as ``GET /config/onboarding``, whose reads are open to any authenticated
      user while writes stay admin-gated;
    * it returns only what the app shell needs to pick a theme — the effective
      policy plus the tenant's **published** admin themes. Drafts and
      administrative fields never leave the admin surface;
    * it is one request instead of two, replacing the previous client bootstrap
      that fetched ``config/theme-policy`` and ``config/themes`` in parallel.

    It lives on the config Lambda because the config domain owns this data;
    serving it from ``/me`` would require the me service to read a
    config-owned table, which the stack/domain-ownership rules disallow.
    """
    ctx = get_current_context()
    metrics.add_metric(name="GetThemeRuntime", unit=MetricUnit.Count, value=1)

    policy = repository.get_theme_policy(ctx.tenant_id)
    response = ThemePolicyResponse.from_domain(policy, ctx.tenant_id)

    # Published admin themes only. Themes CRUD is not built yet; until the
    # repository can list them this is an empty list, which the client already
    # treats as authoritative ("no admin themes for this tenant").
    themes: list[dict] = []

    return json_response(
        {
            "policy": response.model_dump(mode="json", by_alias=True),
            "themes": themes,
        }
    )
