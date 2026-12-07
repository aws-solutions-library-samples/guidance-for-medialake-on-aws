"""Tenant display route — the tenant's presentational identity, and nothing else.

Exists so another domain never has to read this domain's table. The tenant CONFIG
item (`PK=TENANT#{id}, SK=CONFIG`) belongs to the tenants domain, but the display
NAME and branding on it are needed by surfaces that have no business holding
platform-admin authority over tenants — the `/me` tenant switcher chief among them,
which renders `tenant.name` and a logo for every tenant the signed-in user belongs
to.

**Why not `GET /tenants/{id}`.** That route is gated on `platform.tenants:read` and
answers with the whole record — status, limits, feature flags, delegation posture.
Granting it to a display surface would hand out authority over the platform tenant
plane to render a chip. This route returns presentational fields and an availability flag, so the
capability it needs (`tenants.display:read`) can be granted to exactly the callers
that render a tenant and to nothing else.

**Why not scoped to the caller's own tenant.** The switcher lists every tenant the
user is a member of and needs a name for each, so a caller legitimately asks about
tenants other than the active one. Membership is the *caller's* fact and is checked
where it lives (the Me service reads its own `USER#{id}/MEMBERSHIP#TENANT#{tid}`
records and only asks about tenants it found there). This route therefore answers
for any tenant id — which is safe precisely because of what it does not return: a
name, a default flag, branding and whether members can enter it, all of which the tenant shows to its own users
anyway.

The tenants half of the `/me` display-name path.
"""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from handler import app, tracer
from infra.repository import TenantRepository
from shared_utilities import json_response

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("TENANTS_TABLE_NAME", "")

repository = TenantRepository(TABLE_NAME)

# Upper bound on one batch. The switcher asks about a user's memberships, which is a
# handful — the cap exists so a pathological caller cannot turn one request into an
# unbounded fan-out of GetItems, and so the query string stays well inside any URL
# length limit. The client chunks above this.
MAX_BATCH_IDS = 50


def _display_payload(tenant) -> dict:
    """The display projection — built field by field, deliberately.

    A ``model_dump()`` here would start serving any attribute ``Tenant`` gains later
    (status, limits, a future secret) to every holder of a display-only capability,
    and nothing would fail to say so.
    """
    branding = tenant.branding
    return {
        "tenantId": tenant.tenant_id,
        "name": tenant.name,
        "isDefault": tenant.is_default,
        # Whether members can enter the tenant, and nothing about why not: the
        # switcher greys out a suspended or inactive tenant instead of offering a
        # switch the token would refuse. The status itself stays unserved.
        "available": tenant.status == "active",
        "branding": {
            "logoUrl": branding.logo_url,
            "primaryColor": branding.primary_color,
            "appName": branding.app_name,
        },
    }


@app.get("/tenants/displays")
@tracer.capture_method
def list_tenant_displays():
    """Resolve MANY tenants' display records in one request.

    Exists for latency, and the latency is structural rather than incidental:
    ``GET /me/tenants`` renders one row per membership, so a per-id route made the
    switcher cost N signed round trips — each with its own TLS handshake — where the
    table read it replaced cost one query. Batching returns it to a single round trip
    regardless of how many tenants the user belongs to.

    Unknown ids are OMITTED rather than erroring: a membership pointing at a deleted
    tenant must not fail the whole switcher, and the caller already falls back to the
    raw id for anything absent. Callers therefore cannot use this to probe existence
    any more precisely than the per-id route already allows.

    Registration order does not matter here: ``tenants/displays`` is an exact key in
    the authorizer's route table, and exact matches beat the ``tenants/*`` wildcard
    (``get_required_permission`` tries the literal first), so this does not
    accidentally inherit ``platform.tenants:read``.
    """
    raw_ids = (app.current_event.get_query_string_value(name="ids", default_value="") or "").strip()
    requested = [part.strip() for part in raw_ids.split(",") if part.strip()]

    # De-duplicate while preserving order: a caller sending the same id twice must not
    # buy two GetItems.
    seen: set[str] = set()
    tenant_ids: list[str] = []
    for tenant_id in requested:
        if tenant_id not in seen:
            seen.add(tenant_id)
            tenant_ids.append(tenant_id)

    metrics.add_metric(name="ListTenantDisplays", unit=MetricUnit.Count, value=1)

    if not tenant_ids:
        return json_response({"items": []})

    if len(tenant_ids) > MAX_BATCH_IDS:
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        raise BadRequestError(
            f"at most {MAX_BATCH_IDS} tenant ids per request, got {len(tenant_ids)}"
        )

    items = []
    for tenant_id in tenant_ids:
        tenant = repository.get_tenant(tenant_id)
        if tenant:
            items.append(_display_payload(tenant))

    logger.info(
        "Tenant displays resolved",
        extra={"requested": len(tenant_ids), "found": len(items)},
    )
    return json_response({"items": items})


@app.get("/tenants/<tenant_id>/display")
@tracer.capture_method
def get_tenant_display(tenant_id: str):
    """Get a tenant's presentational identity (name, default flag, branding).

    No return annotation: the resolver runs with ``enable_validation=True``, so an
    annotation makes Powertools validate the response against it — and this returns
    ``json_response(...)``, a ``Response`` whose body is a JSON *string*. Annotated
    ``-> dict[str, Any]`` the route would do all its work and then answer
    ``422 {"detail": [{"loc": ["response"], "type": "dict_type"}]}``. Every sibling
    route in this domain is unannotated for the same reason.
    """
    metrics.add_metric(name="GetTenantDisplay", unit=MetricUnit.Count, value=1)

    tenant = repository.get_tenant(tenant_id)
    if not tenant:
        raise NotFoundError(f"Tenant '{tenant_id}' not found")

    return json_response(_display_payload(tenant))
