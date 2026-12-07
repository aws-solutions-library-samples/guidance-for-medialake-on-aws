"""GET /entity-views/overview — the management surface's read model.

One row per entity TYPE, with lifecycle status, resolution truth, lineage and the drift
plane's flags already folded in. Four bounded reads, no per-row fan-out:

1. the SYSTEM partition's entity types, then the tenant's (tenant wins on slug collision,
   matching the resolution ladder);
2. the tenant partition's view rows — DRAFT / ACTIVE / VERSION / FLAGS, **bodies excluded**;
3. the SYSTEM partition's, for the platform-default rung;
4. that is all.

## Why this route exists instead of joining onto `GET /entity-views`

The drift plane wrote the FLAGS rows and explicitly declined to put them on the list, recording
why: it would be a point-read per item on a paginated query. It named this route as the
place to build the projection instead. So this is a surface-shaped read model, the same
shape ``GET /entities/{id}/context-summary`` already takes — a route whose job is to answer
one screen's whole question in one request.

It is a SEPARATE route rather than a richer `GET /entity-views` because the two list
different things. `GET /entity-views` lists view ROWS in a partition; this lists entity
TYPES, including the ones that have no view at all — which is the row a view-row-shaped
list structurally cannot show, and the one "resolution truth per type" most needs.

## The fifth read, and why it cannot be one of the four

Version currency is a **live** read of the Templates currency surface: one
bulk call for the whole page, because Templates owns lineage, targeting and availability
and the Templates ownership rule forbids caching its answer here — a denormalised ``update_available`` would have
to re-implement targeting to stay true, and would go stale the first time an availability
admin retargets an entry.

It is additive to the four, not one of them: it fails soft. A Templates outage costs this
surface one column (every row reads ``unknown``), never the render. That is the whole
reason the currency vocabulary carries a member for "the seam failed" distinct from "there
is no source".

## Not paginated, deliberately

The caller needs the whole set to render one row per type, filter it and count the filter
chips; a page boundary would make "2 need attention" a lie about the page rather than a
fact about the tenant. A partition holds a single digit of entity types — the same bound
``list_active_views`` already relies on. A deployment large enough to break that assumption
needs server-side search and a different surface, not a cursor bolted onto this one.

"""

import logging

import rbac
from domain.view_definitions import SYSTEM_PARTITION_TENANT_ID
from domain.view_overview import build_overview, partition_rows
from handler import app, tracer
from infra.repositories import EntityRepository
from infra.templates_gateway import TemplatesGateway
from infra.views_repository import ViewsRepository

from models import ViewOverviewItemResponse
from shared_utilities import json_response

logger = logging.getLogger(__name__)

_views = ViewsRepository()
_entities = EntityRepository()
_templates = TemplatesGateway()


@app.get("/entity-views/overview")
@tracer.capture_method
def list_overview():
    """Return every entity type's view state for the caller's tenant."""
    ctx = rbac.require_any_permission(*rbac.READ_PERMISSIONS)

    # SYSTEM first so a tenant row of the same slug overwrites it in the index — a tenant
    # that has imported its own version of a platform type is looking at its own.
    entity_types = _entities.list_entity_types(SYSTEM_PARTITION_TENANT_ID)
    if ctx.tenant_id != SYSTEM_PARTITION_TENANT_ID:
        entity_types = entity_types + _entities.list_entity_types(ctx.tenant_id)

    tenant_rows = partition_rows(_views.list_overview_rows(ctx.tenant_id))
    platform_rows = partition_rows(_views.list_active_views(SYSTEM_PARTITION_TENANT_ID))

    rows = build_overview(
        entity_types=entity_types,
        tenant=tenant_rows,
        platform=platform_rows,
        currency=_currency_for(ctx.tenant_id, entity_types, tenant_rows, platform_rows),
    )

    items = [
        ViewOverviewItemResponse.from_row(row.to_dict()).model_dump(by_alias=True) for row in rows
    ]
    # `exclude_none` is deliberately NOT used: the surface distinguishes "no version" from
    # "version unknown" and "never checked" from "checked clean", and dropping the null
    # keys would collapse both pairs into an absence the client cannot read.
    return json_response({"items": items, "count": len(items)})


def _currency_for(tenant_id, entity_types, tenant_rows, platform_rows):
    """Ask Templates about every type this page will render.

    The SYSTEM partition is skipped entirely rather than asked: lineage is stored per
    tenant, so ``SYSTEM`` has none by construction, and the authorizer refuses a service
    call naming ``SYSTEM`` as its tenant (the SYSTEM-tenant fence — the same one that made the
    drift plane's platform-seed resolve unanswerable). Asking would spend a call to be
    told nothing, and every row would read ``unknown`` either way.
    """
    if tenant_id == SYSTEM_PARTITION_TENANT_ID:
        return {}
    ids = sorted(
        {
            row.get("entity_type_id")
            for row in (entity_types if isinstance(entity_types, list) else [])
            if isinstance(row, dict) and row.get("entity_type_id")
        }
        | tenant_rows.entity_type_ids
        | platform_rows.entity_type_ids
    )
    try:
        return _templates.currency(ids, tenant_id=tenant_id)
    except Exception:  # noqa: BLE001
        # The gateway is written never to raise, and its own tests hold that line at the
        # transport seam. This catch is not a second owner of the rule: it is the
        # statement that THIS surface — the tenant's only map of their views — outranks a
        # secondary column. A bug in the gateway costs the column and is logged with a
        # stack; it does not cost the page.
        logger.exception("Template currency read raised; rendering the page without it")
        return {}
