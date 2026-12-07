"""Entity↔entity relationship routes (typed links).

- ``POST /entities/<entity_id>/relationships``   — create a typed link (entity is the source)
- ``GET  /entities/<entity_id>/relationships``   — one page of the links involving the entity
- ``DELETE /entities/<entity_id>/relationships/<relationship_id>`` — unlink (from the source side)

Endpoint/cardinality/self-link enforcement + persistence + event emission live in
``relationship_linker`` (shared with the inline ``relationships[]`` on ``POST /entities``).
RBAC: create/delete require ``entities:link``; list requires ``entities:read`` (custom authorizer).
"""

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.activity import ActivityContext
from domain.events import RelationshipDeleted
from domain.link_authority import authorize_link
from domain.primary_asset import choose_promoted_asset
from domain.relationships import ASSET_ENDPOINT_KIND
from handler import app, logger, tracer
from infra.repositories import RELATIONSHIP_PAGE_MAX, EntityRepository
from routes._provenance import activity_context
from routes.relationship_linker import get_active_entity, link_entity

from models import CreateRelationshipRequest, RelationshipResponse
from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import NotFoundError
from shared_utilities.pagination import parse_page_size

_repository = EntityRepository()


@app.post("/entities/<entity_id>/relationships")
@tracer.capture_method
def create_relationship(entity_id: str):
    """Create a typed link with the path entity as the source.

    Returns 201 when the link is new and 200 with the existing link when an
    identical one already exists (idempotent replay — see ``persist_link``).
    """
    ctx = get_current_context()
    req = parse_request_body(app, CreateRelationshipRequest)
    forward, created = apply_create_relationship(ctx, entity_id, req)
    return json_response(
        RelationshipResponse.from_item(forward), status_code=201 if created else 200
    )


def apply_create_relationship(
    ctx, entity_id: str, req: CreateRelationshipRequest
) -> tuple[dict, bool]:
    """``POST /entities/{id}/relationships`` minus HTTP: ``(forward, created)``."""
    # Authority on BOTH endpoints comes first: a denial must precede every read and
    # write for the mutation, and must not reveal whether either entity exists.
    authorize_link(ctx.has_permission, (entity_id, req.target_entity_id), addressed=entity_id)
    source = get_active_entity(ctx.tenant_id, entity_id)
    if source is None:
        raise NotFoundError(f"Entity '{entity_id}' not found")
    return link_entity(
        ctx.tenant_id,
        ctx.user_id,
        source_id=entity_id,
        source_type=source.get("entity_type_id") or "",
        link=req,
        source_item=source,
    )


#: ``?direction=`` → the stored row directions it keeps; a self-link is both.
_DIRECTION_FILTERS = {
    "outgoing": frozenset({"outgoing", "self"}),
    "incoming": frozenset({"incoming", "self"}),
}


@app.get("/entities/<entity_id>/relationships")
@tracer.capture_method
def list_relationships(entity_id: str):
    """One page of the relationships involving the entity (outgoing + incoming).

    Query parameters, every one optional and applied in DynamoDB:

    - ``direction=outgoing`` (or ``incoming``): only the links in which the entity is
      the source (or target), self-links included;
    - ``relationshipType``: one type;
    - ``counterpartId``: only the links whose other endpoint is that entity or asset;
    - ``pageSize`` (1-500, default 500) and ``cursor`` (from ``pagination.nextCursor``).

    A page is bounded whatever the entity's degree (see
    ``EntityRepository.page_relationships_with_merged``), so it can be shorter than
    ``pageSize`` and still carry a cursor; a caller reads to the end by following
    ``nextCursor`` until it is ``null``. The default is the largest page so a caller
    that reads one page still sees every link of an ordinary entity.

    Raises:
        BadRequestError: 400 on any other ``direction``, or a malformed ``pageSize``.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    direction = params.get("direction")
    if direction is not None and direction not in _DIRECTION_FILTERS:
        raise BadRequestError(
            f"direction must be one of {sorted(_DIRECTION_FILTERS)}, got {direction!r}"
        )
    page_size = parse_page_size(
        params, "pageSize", default=RELATIONSHIP_PAGE_MAX, maximum=RELATIONSHIP_PAGE_MAX
    )
    # A survivor's links include those of the entities merged into it.
    rows, next_cursor = _repository.page_relationships_with_merged(
        ctx.tenant_id,
        entity_id,
        directions=_DIRECTION_FILTERS[direction] if direction is not None else None,
        relationship_type=(params.get("relationshipType") or "").strip() or None,
        counterpart_id=(params.get("counterpartId") or "").strip() or None,
        page_size=page_size,
        cursor=params.get("cursor") or None,
    )
    items = [RelationshipResponse.from_item(r).model_dump(by_alias=True) for r in rows]
    _add_endpoint_display(ctx.tenant_id, rows, items)
    return paginated_response(
        items, next_cursor=next_cursor, page_size=page_size, convert_case=False
    )


@app.delete("/entities/<entity_id>/relationships/<relationship_id>")
@tracer.capture_method
def delete_relationship(entity_id: str, relationship_id: str):
    """Unlink from either entity endpoint: delete both copies. Returns 204.

    Raises:
        NotFoundError: 404 when the entity is not an endpoint of this relationship.
    """
    apply_delete_relationship(get_current_context(), entity_id, relationship_id)
    return no_content_response()


def apply_delete_relationship(
    ctx, entity_id: str, relationship_id: str, *, allow_merged: bool = False
) -> dict:
    """``DELETE /entities/{id}/relationships/{rid}`` minus HTTP; the deleted row.

    Raises ``NotFoundError`` when the entity is not an endpoint of the relationship.
    """
    # The path entity first (a caller without authority learns nothing, not even
    # whether the link exists), then the other endpoint, proved by the exact
    # ``REL#`` lookup in the path entity's own partition.
    authorize_link(ctx.has_permission, (entity_id,), addressed=entity_id)
    existing = _repository.get_relationship(ctx.tenant_id, entity_id, relationship_id)
    if existing is None:
        raise NotFoundError(f"Relationship '{relationship_id}' not found for entity '{entity_id}'")
    authorize_link(
        ctx.has_permission,
        (
            str(existing[f"{role}_id"])
            for role in ("source", "target")
            if existing.get(f"{role}_type") != ASSET_ENDPOINT_KIND and existing.get(f"{role}_id")
        ),
        addressed=entity_id,
    )
    write_ctx = activity_context(ctx)
    deleted = _repository.delete_relationship(
        ctx.tenant_id,
        entity_id,
        relationship_id,
        ctx=write_ctx,
        allow_merged=allow_merged,
        event_for=lambda row: RelationshipDeleted(
            relationship_id=relationship_id,
            tenant_id=ctx.tenant_id,
            performed_by=ctx.user_id,
            # Edge fields from the deleted forward (SoR) item —
            # the read-plane projector deletes its documents without reading
            # back a row that no longer exists.
            source_id=row.get("source_id", ""),
            target_id=row.get("target_id", ""),
            relationship_type=row.get("relationship_type", ""),
            source_type=row.get("source_type", ""),
            target_type=row.get("target_type", ""),
        ),
    )
    if deleted is None:
        raise NotFoundError(f"Relationship '{relationship_id}' not found for entity '{entity_id}'")

    if deleted.get("source_type") == ASSET_ENDPOINT_KIND:
        # The PATH id, not `deleted["relationship_id"]`. The persisted row does carry
        # that attribute, but the path parameter is authoritative and cannot be absent
        # or renamed — and if the id ever failed to arrive, the exclusion below would
        # silently become a no-op and the stale-read bug would return unnoticed.
        deleted = {
            **deleted,
            "primary_asset_repointed": _repoint_primary_after_unlink(
                ctx.tenant_id, deleted, relationship_id, write_ctx.child(1)
            ),
        }
    return deleted


def _repoint_primary_after_unlink(
    tenant_id: str, deleted: dict, deleted_relationship_id: str, write_ctx: ActivityContext
) -> bool:
    """Keep ``primary_asset_id`` truthful after an asset link is deleted.

    If the unlinked asset was the entity's primary, promote the OLDEST
    remaining asset link (``domain.primary_asset.choose_promoted_asset``), or
    clear the primary when none remain. The repository write is conditional on
    the primary still naming the unlinked asset, so a concurrent explicit
    ``PUT /entities/{id}/primary-asset`` is never silently undone.

    Best-effort like the auto-assign on create: the unlink itself is already
    committed, and a bookkeeping failure here leaves a dangling primary that
    the asset-links projection simply fails to resolve (the card degrades to
    its monogram) — worse than fixed, better than a failed unlink.
    """
    entity_id = str(deleted.get("target_id") or "")
    asset_id = str(deleted.get("source_id") or "")
    if not entity_id or not asset_id:
        return False
    try:
        entity = _repository.get(tenant_id, entity_id)
        if entity is None or entity.get("primary_asset_id") != asset_id:
            return False
        remaining = _repository.list_relationships(tenant_id, entity_id)
        return _repository.repoint_primary_asset(
            tenant_id,
            entity_id,
            expected_asset_id=asset_id,
            # The listing above is issued AFTER the delete commits and is
            # eventually consistent, so the deleted row can still be in it.
            # Excluding it by relationship id is what stops this promoting the
            # asset that was just unlinked — see `choose_promoted_asset`.
            new_asset_id=choose_promoted_asset(
                remaining, exclude_relationship_id=deleted_relationship_id or None
            ),
            ctx=write_ctx,
        )
    except Exception:  # noqa: BLE001 — best-effort bookkeeping, unlink already committed
        logger.warning(
            "primary-asset re-point failed after unlink",
            extra={"entity_id": entity_id, "asset_id": asset_id},
            exc_info=True,
        )
        return False


#: Projection state → the wire status the UI reads ("In trash", gone).
_ENDPOINT_STATUS = {"live": "active", "trashed": "trashed", "gone": "gone"}


def _add_endpoint_display(tenant_id: str, rows: list[dict], items: list[dict]) -> None:
    """Add ``sourceDisplay``/``targetDisplay`` ``{name, status}`` for entity endpoints.

    One consistent BatchGet for every entity endpoint on the page, so a link to an
    entity in Trash says so and a link to a purged one reads as gone.
    Asset endpoints get no display block. A failed read leaves the blocks out: the
    list still answers, without the status.
    """
    from domain.events import projection_state  # noqa: PLC0415

    wanted: set[str] = set()
    for row in rows:
        for side in ("source", "target"):
            if row.get(f"{side}_type") != "asset" and row.get(f"{side}_id"):
                wanted.add(str(row[f"{side}_id"]))
    if not wanted:
        return
    try:
        cores = _repository.batch_get(tenant_id, sorted(wanted))
    except Exception:  # noqa: BLE001 - display enrichment only
        logger.warning("relationship endpoint status unavailable", exc_info=True)
        return
    if not isinstance(cores, dict):
        return
    for row, item in zip(rows, items, strict=True):
        for side in ("source", "target"):
            endpoint = row.get(f"{side}_id")
            if row.get(f"{side}_type") == "asset" or not endpoint:
                continue
            core = cores.get(str(endpoint))
            item[f"{side}Display"] = {
                "name": (core or {}).get("name"),
                "status": _ENDPOINT_STATUS[projection_state(core)],
            }
