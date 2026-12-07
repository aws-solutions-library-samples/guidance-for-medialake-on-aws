"""GET /entities/<entity_id>/context-summary — the page-open aggregation.

One read delivers everything the jump bar and header need to render without
waterfalls: per-(relationshipType, direction)
counts + per-assetType counts (ONE OpenSearch msearch, read-plane
indexes), the hierarchy-contract ancestry chains (walker over the SoR
``REL#`` rows), the server-evaluated action set (fail-closed booleans), and
the ``{scope, entityType, version}`` view echo — shaped exactly per
``contracts/entity-context-summary/``.

Response decisions (mirroring the 1.3 resolve precedent):
- Payload is a plain camelCase dict via ``json_response(convert_case=False)``
  — the fallback view echo needs EXPLICIT nulls (``scope``/``version``) and
  ``BaseResponse`` serializes ``exclude_none``, which would drop them.
- ``Cache-Control: private`` on the 200: the counts are caller-permission
  scoped and the actions are per-principal — a shared cache must never serve
  one principal's summary to another. NO ETag: evaluated fresh per
  navigation (the echo tracks what was evaluated, never a cache).

View echo: the view-resolution ladder over the shared domain layer — tenant
ACTIVE → SYSTEM ACTIVE → fallback (null scope/version, rung ``fallback``) —
same vocabulary as 1.3's resolve. The echo names what THIS response was
evaluated against; a publish between two summaries moves the second echo.

Actions (fail-closed): only server-evaluated affordances are present; absent
evaluation = omitted affordance.

``actionSlots`` is the workflow half of that, and it is
a sibling key rather than a member of ``actions`` because the contract pins every
``actions`` value to a boolean: an array there would silently break every consumer
reading ``actions[k] === true``. It is the effective SET, evaluated per authored slot
against the caller's claims, the author's reserved rule blocks, and the projection's
deletion tombstones — see ``domain/action_slots.py`` for why the existence term
refutes on evidence rather than failing closed on absence.

``actions.runWorkflow`` USED to sit beside it: one tenant-wide boolean ANDing
``pipelines:execute`` with "this tenant has at least one live workflow", costing a
``Limit=1`` query on every page open. It is gone, and its removal finishes
the move to per-slot actions rather than reducing what this response answers. That change deleted the
boolean's only readers (``shouldRenderWorkflowMenu`` / ``canRunWorkflow``) precisely
BECAUSE a tenant-wide "some workflow exists" draws a menu item for a workflow that has
since been deleted — the broken affordance the contract forbids. What it left behind was an
emitted key with no reader and a per-page-open query nobody spent. Reviving a reader is
not an option on the table: the coarse answer is the one the contract rules out.

The evaluation adds NO read for the definition: the view-resolution ladder's ACTIVE
pointer row already embeds the published body (``build_active_row``), which the
view echo was reading and discarding. The deletion check is ONE batched read
(``BatchGetItem``, chunked at the 100-key service limit) over the distinct bound
ids, and no read at all for a caller without ``pipelines:execute``.

## What that saving is, and what it is NOT

It is a COST saving and an ordering discipline: a principal with no claim on the
launch route causes no lookup, and ``withheld_reason`` refuses on the claim before
it reads anything from the document, so the reason census cannot name a workflow
to a caller who has no business asking.

It is **not** confidentiality about the definition. An earlier version of this
comment said such a caller "is told nothing about which workflows the definition
names", which is true of THIS response and false of the page: the same page open
calls ``GET /entity-views/resolve``, gated on ``entities:read``, which returns the
published body verbatim — ``actions[].workflowId`` and ``actions[].label``
included. So a reader already has the authored list; what they do not have is the
server's judgement about which of those they may run.

Closing the wider gap would mean stripping ``actions`` from the resolve payload for
callers without ``pipelines:execute``, which is a change to a CACHEABLE per-type
response (it carries an ETag) and would make it per-principal. Filed rather than
half-done.
"""

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.action_slots import (
    EXECUTE_PERMISSION,
    evaluate_action_slots,
    referenced_workflow_ids_for_evaluation,
)
from domain.hierarchy import build_ancestry
from domain.view_definitions import SYSTEM_PARTITION_TENANT_ID, scope_for_partition
from domain.workflow_projection import deleted_workflow_ids
from handler import app, logger, tracer
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository
from infra.search_gateway import context_summary_counts
from infra.views_repository import ViewsRepository

from shared_utilities import get_current_context, json_response

_repository = EntityRepository()
_views_repository = ViewsRepository()

#: Rung vocabulary — matches the 1.3 resolve endpoint exactly.
_RUNG_TENANT = "tenant"
_RUNG_PLATFORM = "platform"
_RUNG_FALLBACK = "fallback"

#: Ancestry depth cap: <=5 hops, page entity not counted.
_MAX_ANCESTRY_DEPTH = 5


def _hierarchy_types(tenant_id: str) -> set[str]:
    """Active hierarchy-contract type slugs from BOTH RELTYPE# partitions."""
    rows = _repository.list_relationship_types(SYSTEM_TENANT_ID)
    if tenant_id != SYSTEM_TENANT_ID:
        rows = rows + _repository.list_relationship_types(tenant_id)
    return {
        row["relationship_type_id"]
        for row in rows
        if row.get("relationship_type_id")
        and bool(row.get("hierarchy", False))
        and (row.get("status") or "active") == "active"
    }


def _deleted_workflows(tenant_id: str, workflow_ids: frozenset[str]) -> frozenset[str]:
    """Ids among ``workflow_ids`` the projection has POSITIVE evidence were deleted.

    Point reads, one per DISTINCT bound id, and none at all when the set is empty — which
    is every page whose definition binds no action and every caller without
    ``pipelines:execute``.

    ## A read failure is treated as NO EVIDENCE, not as a refusal

    This asks "which of these bound ids are PROVEN gone". A failure proves nothing, and
    treating it as proof would withhold EVERY slot on the page — so a transient table blip
    would read to a user exactly like a permissions change, on every entity page at once.
    Returning the empty set instead means the page offers what the author authored for the
    duration of the blip, and the launch is re-authorized by the pipelines domain, which
    owns existence, the per-pipeline grant and DEPLOYED status. The bounded cost is one
    attributed refusal at launch time.

    This paragraph used to add "the coarse ``runWorkflow`` gate still applies" to that
    list. It did not: the move to per-slot actions deleted every reader of that boolean, so the gate had
    already stopped applying and the sentence was a safety argument resting on a removed
    mechanism. The re-authorization at launch is the whole net, which is why it is the
    only thing named here now.
    """
    if not workflow_ids:
        return frozenset()
    try:
        rows = _repository.workflow_tombstones(tenant_id, sorted(workflow_ids))
    except Exception:
        logger.warning(
            "workflow tombstone read failed; action slots evaluated without deletion evidence",
            extra={"tenant_id": tenant_id, "workflow_ids": len(workflow_ids)},
        )
        return frozenset()
    return deleted_workflow_ids(rows)


def _view_echo(tenant_id: str, entity_type_id: str | None) -> tuple[dict, dict | None]:
    """The view-resolution ladder echo AND the resolved body: tenant ACTIVE → SYSTEM ACTIVE → fallback.

    Same two point-reads (at most) and the same wire vocabulary as 1.3's
    resolve; the fallback keeps EXPLICIT null scope/version.

    Returns the body alongside the echo because the ACTIVE pointer row already embeds it
    (``build_active_row`` — that embedding is what keeps resolution at ≤2 point reads), and
    the action-slot evaluation needs exactly that body. Reading the row twice, or issuing a
    resolve call from here, would pay again for something already in hand.
    """
    row = None
    rung = _RUNG_FALLBACK
    scope: str | None = None
    if entity_type_id:
        row = _views_repository.get_active(tenant_id, entity_type_id)
        if row is not None:
            rung = _RUNG_TENANT
            scope = scope_for_partition(tenant_id)
        else:
            row = _views_repository.get_active(SYSTEM_PARTITION_TENANT_ID, entity_type_id)
            if row is not None:
                rung = _RUNG_PLATFORM
                scope = scope_for_partition(SYSTEM_PARTITION_TENANT_ID)
    raw_version = row.get("version") if row else None
    version = raw_version if isinstance(raw_version, int) else None
    raw_definition = row.get("definition") if row else None
    definition = raw_definition if isinstance(raw_definition, dict) else None
    return (
        {
            "entityType": entity_type_id or None,
            "scope": scope,
            "version": version,
            "rung": rung,
        },
        definition,
    )


@app.get("/entities/<entity_id>/context-summary")
@tracer.capture_method
def get_context_summary(entity_id: str):
    """Return the context summary: counts + ancestry + actions + slots + view echo.

    Raises:
        NotFoundError: 404 when the entity does not exist for the caller's
            tenant (a Trash entry still opens, read-only).
    """
    ctx = get_current_context()

    item = _repository.get(ctx.tenant_id, entity_id)
    # A Trash entry (or one being purged) still opens, read-only;
    # only an absent or purged entity is 404.
    if item is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")

    # Counts — ONE msearch over both read-plane indexes. Counts come
    # from the same tenant-filtered queries their section rows will use (1.6),
    # and tombstones count because the rows render as tombstones.
    counts = context_summary_counts(ctx.tenant_id, entity_id)

    # Ancestry — hierarchy types from the RELTYPE# registry projection,
    # walked over the SoR REL# rows. <=5 hops = bounded point reads.
    hierarchy_types = _hierarchy_types(ctx.tenant_id)

    def _fetch_parent_edges(child_id: str) -> list[dict]:
        return _repository.list_outgoing_relationships(ctx.tenant_id, child_id)

    def _fetch_display(parent_id: str) -> dict | None:
        row = _repository.get(ctx.tenant_id, parent_id)
        if row is None:
            return None
        return {
            "title": row.get("name"),
            "entity_type_id": row.get("entity_type_id"),
            "tombstone": row.get("status") == "deleted",
        }

    ancestry = build_ancestry(
        entity_id,
        hierarchy_types=hierarchy_types,
        fetch_parent_edges=_fetch_parent_edges,
        fetch_display=_fetch_display,
        max_depth=_MAX_ANCESTRY_DEPTH,
    )

    # Actions — server-evaluated, fail-closed booleans.
    #
    # `may_execute` is NOT one of them any more (see the module doc on the removed
    # `runWorkflow`). It survives as the gate on the workflow-id set below, which is what
    # makes a caller without `pipelines:execute` cost zero deletion reads. A Trash entry
    # offers no workflow to run: writes to it fail.
    may_execute = ctx.has_permission(EXECUTE_PERMISSION) and item.get("status") not in (
        "deleted",
        "purging",
    )
    # A Trash entry, a purging entity or a merged one is read-only:
    # every write to it is refused, so none is offered.
    live = item.get("status") not in ("deleted", "purging") and (
        item.get("lifecycle_state") != "merged"
    )
    actions = {
        "update": live and ctx.has_permission("entities:update"),
        "link": live and ctx.has_permission("entities:link"),
        "delete": live and ctx.has_permission("entities:delete"),
        "manageViews": ctx.has_any_permission(
            "entity-views:create",
            "entity-views:update",
            "entity-views:publish",
            "entity-views:delete",
        ),
    }

    # View echo — what THIS response was evaluated against. The body rides along
    # for the action-slot evaluation below; the row already carried it.
    entity_type_id = item.get("entity_type_id")
    view, definition = _view_echo(ctx.tenant_id, entity_type_id)

    # Action slots — the per-slot effective set.
    #
    # The workflow-id set is computed BEFORE the deletion read and is empty for a caller
    # without `pipelines:execute`, so such a caller costs zero reads here and this response
    # names none of the definition's workflows. (The RESOLVE response does — see the module
    # doc; this is a cost and ordering property, not confidentiality.)
    # `evaluate_action_slots` is still called:
    # it returns `[]` for that caller, and an empty list is the honest wire value ("we
    # evaluated; nothing is offered") where an omitted key would be indistinguishable from
    # a deployment that predates this evaluation.
    wanted_workflows = (
        referenced_workflow_ids_for_evaluation(definition) if may_execute else frozenset()
    )
    action_slots, withheld_census = evaluate_action_slots(
        definition,
        may_execute=may_execute,
        deleted_workflows=_deleted_workflows(ctx.tenant_id, wanted_workflows),
    )

    data = {
        "entityId": entity_id,
        "entityType": entity_type_id or None,
        "view": view,
        "counts": {
            "relationships": [
                {
                    "relationshipType": row["relationship_type"],
                    "direction": row["direction"],
                    "count": row["count"],
                }
                for row in counts["relationships"]
            ],
            "assets": {
                "total": counts["assets"]["total"],
                "byType": [
                    {"assetType": row["asset_type"], "count": row["count"]}
                    for row in counts["assets"]["by_type"]
                ],
            },
        },
        "ancestry": [
            {
                "relationshipType": chain["relationship_type"],
                "truncated": chain["truncated"],
                "chain": [
                    {
                        "entityId": element["entity_id"],
                        "title": element["title"],
                        "entityTypeId": element["entity_type_id"],
                        "tombstone": element["tombstone"],
                    }
                    for element in chain["chain"]
                ],
            }
            for chain in ancestry
        ],
        "actions": actions,
        "actionSlots": [slot.to_dict() for slot in action_slots],
    }

    logger.info(
        "Context summary evaluated",
        extra={
            "entity_id": entity_id,
            "relationship_count_rows": len(data["counts"]["relationships"]),
            "asset_type_rows": len(data["counts"]["assets"]["byType"]),
            "ancestry_chains": len(data["ancestry"]),
            "ancestry_max_depth": max((len(c["chain"]) for c in data["ancestry"]), default=0),
            "view_rung": view["rung"],
            "action_slots_offered": len(action_slots),
            # Reason COUNTS, never slot ids or workflow ids: this is the only place an
            # operator can ask "why did this reader see no actions", and "reader X was
            # refused workflow Y" is a durable fact about a person's permissions that the
            # question does not need.
            "action_slots_withheld": withheld_census,
        },
    )

    # Per-principal payload: private caching only, no ETag (see module doc).
    response = json_response(data, convert_case=False)
    response.headers["Cache-Control"] = "private"
    return response
