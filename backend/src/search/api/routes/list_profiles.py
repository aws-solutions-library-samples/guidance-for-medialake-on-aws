"""GET /search/profiles — the profiles the CALLER may select.

Distinct from the Config-owned admin list at
``/config/settings/search/profiles``: that one is the authoring surface and shows
every profile regardless of who can use it. This one is the *runtime* surface and
is permission-filtered.

An unauthorized profile is ABSENT, never returned-and-disabled — a disabled entry
still discloses that the profile exists and what it is called.

Reads Search's own projected read model, so it never calls Config.

"""

from __future__ import annotations

from domain.profile import ProfileStatus, selectable_profiles
from handler import app, tracer
from infra import profile_store

from shared_utilities import get_current_context, paginated_response


@app.get("/search/profiles")
@tracer.capture_method
def list_selectable_profiles():
    """Profiles the CALLER may select.

    An unauthorized profile is ABSENT, never returned-and-disabled: a disabled
    entry still discloses that the profile exists.
    """
    ctx = get_current_context()
    profiles = profile_store.list_profiles(ctx.tenant_id)
    visible = selectable_profiles(profiles, has_permission=ctx.has_permission)
    default_id = profile_store.get_default_profile_id(ctx.tenant_id)
    items = [
        {
            "profileId": p.profile_id,
            "name": p.name,
            "description": p.description,
            "icon": p.icon,
            "status": p.status.value,
            "isTenantDefault": p.profile_id == default_id,
            "degraded": p.status is ProfileStatus.PUBLISHED_DEGRADED,
        }
        for p in visible
    ]
    return paginated_response(items=items, next_cursor=None, has_more=False, page_size=len(items))
