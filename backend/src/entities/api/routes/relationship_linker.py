"""Relationship link orchestration — shared by the standalone route + inline-on-create.

This is a plain helper module (no ``@app`` routes) so both
``POST /entities/{id}/relationships`` and the inline ``relationships[]`` on
``POST /entities`` reuse the exact same resolve → enforce → persist → emit path
without route-to-route coupling.

Flow per link (the path/owning entity is the **source**):
1. Resolve the relationship-type contract from the ``RELTYPE#`` projection
   (SYSTEM + tenant, merged) — 404 if unknown/unpublished.
2. Load the target entity (must exist and not be soft-deleted) — 404 otherwise.
3. Enforce endpoints (SCHEMA-023), self-link policy (SCHEMA-023), and cardinality
   (SCHEMA-024) against the live link counts.
4. Persist one copy of the link in each endpoint partition, then emit
   ``RelationshipCreated`` (lights up the GraphSyncWorker's typed-edge MERGE).

"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from aws_lambda_powertools import Logger
from domain.edge_metadata import validate_edge_metadata
from domain.events import RelationshipCreated, RelationshipUpdated
from domain.relationship_identity import (
    is_open_identity,
    position_anchor,
    relationship_id_for,
    time_anchor,
)
from domain.relationship_types import (
    RelationshipType,
    merge_relationship_types,
    relationship_type_from_row,
)
from domain.relationships import (
    apply_pair_edge_values,
    source_is_constrained,
    target_is_constrained,
    validate_cardinality,
    validate_circular,
    validate_endpoint_constraints,
    validate_endpoints,
)
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository
from routes._provenance import activity_context, stamp_for_create

from models import CreateRelationshipRequest
from shared_utilities import get_current_context
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
_repository = EntityRepository()


def get_active_entity(tenant_id: str, entity_id: str) -> dict | None:
    """Return the entity item, or ``None`` if it's missing or soft-deleted."""
    item = _repository.get(tenant_id, entity_id)
    if item is None or item.get("status") == "deleted":
        return None
    return item


def get_entity_row(tenant_id: str, entity_id: str) -> dict | None:
    """Return the entity item in any state (Trash and purging included), or ``None``."""
    return _repository.get(tenant_id, entity_id)


def relationship_type_catalog(tenant_id: str) -> list[RelationshipType]:
    """Return the merged (SYSTEM + tenant) published relationship-type catalog.

    One read per partition, merged by the domain's system-wins rules. Shared with
    the identity-transition re-validation, which needs every contract rather than
    one by id.
    """
    rows = _repository.list_relationship_types(SYSTEM_TENANT_ID)
    if tenant_id != SYSTEM_TENANT_ID:
        rows = rows + _repository.list_relationship_types(tenant_id)
    return merge_relationship_types(
        [relationship_type_from_row(r) for r in rows if r.get("relationship_type_id")]
    )


def resolve_relationship_type(tenant_id: str, rel_type_id: str) -> RelationshipType:
    """Resolve a published relationship-type contract by id (SYSTEM + tenant, merged).

    Raises:
        NotFoundError: 404 when no published relationship type matches ``rel_type_id``.
    """
    for rel_type in relationship_type_catalog(tenant_id):
        if rel_type.id == rel_type_id:
            return rel_type
    raise NotFoundError(f"Relationship type '{rel_type_id}' not found or not published")


def _confidence_from_metadata(metadata: dict) -> float | None:
    """Extract a numeric ``confidence`` from edge metadata, else ``None``."""
    value = metadata.get("confidence") if isinstance(metadata, dict) else None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _time_anchor_from_metadata(metadata: dict) -> tuple[str | None, str | None]:
    """Extract the edge's ``(start_date, end_date)`` from its authored metadata.

    Read with the SAME key ladder the graph read contract uses
    (``graph_contract._START_KEYS`` / ``_END_KEYS``), so a seed that authors either
    casing reaches the graph. Only non-empty strings are carried: the contract
    exposes these values verbatim, and a non-scalar would put an object on the wire
    where the renderer prints text.

    A CURATED pair, not the whole metadata bag — the graph contract deliberately has
    no property bag (one was removed because it leaked ``tenantId`` and every
    raw vertex property), so widening this to a passthrough would reintroduce it.

    Delegates to :func:`domain.relationship_identity.time_anchor`, the same reader
    the link's id is derived from, so the anchor the graph shows and the anchor that
    distinguishes two links can never disagree.
    """
    return time_anchor(metadata)


def _plain(value: Any) -> Any:
    """DynamoDB ``Decimal`` → int/float, recursively, so stored and sent metadata compare."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def refresh_open_link(
    tenant_id: str,
    user_id: str,
    *,
    existing: dict,
    metadata: dict,
) -> tuple[dict, bool]:
    """Rewrite an existing OPEN-identity link's description in place.

    An open link (``positionIdentity: "open"``, pipeline-state spec) is
    keyed on its start, source asset and hour asset, so a later write that moves
    ``endTime`` or ``live`` derives the same id and lands here. The metadata is
    replaced on both rows (no counter moves) and ``RelationshipUpdated`` is emitted
    so the graph, the entity index and the read plane refresh the edge.

    A closed link (no ``positionIdentity``) is never touched: every metadata key it
    could change is description that a replay is not allowed to rewrite, exactly as
    before. A replay with unchanged metadata writes and emits nothing.

    Returns ``(row, updated)``.
    """
    if not is_open_identity(metadata):
        return existing, False
    if _plain(existing.get("metadata") or {}) == _plain(metadata):
        return existing, False
    relationship_id = str(existing.get("relationship_id") or "")
    source_id = str(existing.get("source_id") or "")
    target_id = str(existing.get("target_id") or "")
    updated = _repository.update_relationship_metadata(
        tenant_id, link=existing, metadata=metadata, updated_by=user_id
    )
    if updated is None:
        raise NotFoundError(f"relationship {relationship_id} was deleted while it was updated")
    start_date, end_date = time_anchor(metadata)
    start_time, end_time = position_anchor(metadata)
    live = metadata.get("live")
    publish_event(
        RelationshipUpdated(
            relationship_id=relationship_id,
            tenant_id=tenant_id,
            source_id=source_id,
            source_type=str(existing.get("source_type") or ""),
            target_id=target_id,
            target_type=str(existing.get("target_type") or ""),
            relationship_type=str(existing.get("relationship_type") or ""),
            confidence=_confidence_from_metadata(metadata),
            start_date=start_date,
            end_date=end_date,
            start_time=start_time,
            end_time=end_time,
            live=live if isinstance(live, bool) else None,
            updated_by=user_id,
        )
    )
    logger.info(
        "Open-identity link updated in place",
        extra={"relationship_id": relationship_id, "end_time": end_time},
    )
    return updated, True


def validate_link(
    tenant_id: str,
    *,
    source_id: str,
    source_type: str,
    link: CreateRelationshipRequest,
    extra_source: int = 0,
    extra_target: int = 0,
    source_item: dict | None = None,
    rel_type: RelationshipType | None = None,
) -> tuple[RelationshipType, str]:
    """Resolve + enforce a single link without writing anything.

    ``extra_source`` / ``extra_target`` are in-batch counts already accumulated
    by earlier links in the same call (inline-on-create), added to the persisted
    counts so cardinality holds across a batch of new links from one source.

    ``source_item`` is the source entity's item, supplied by callers that already
    hold it. It is only needed for contracts carrying ``endpoint_constraints``,
    which are checked against field VALUES — so it is fetched lazily and only
    then, keeping the common unconstrained link at its current read count. The
    inline-on-create path passes a projected item because the source does not
    exist yet.

    ``rel_type`` is the contract, for a caller that already resolved it from
    :func:`relationship_type_catalog` — a batch of hundreds of links (the OMC
    import) would otherwise re-read the whole catalog once per link. It must be the
    contract ``link.relationship_type`` names.

    Returns ``(relationship_type, target_type)`` for the subsequent persist.
    """
    if rel_type is None:
        rel_type = resolve_relationship_type(tenant_id, link.relationship_type)
    elif rel_type.id != link.relationship_type:
        raise ValueError(
            f"contract {rel_type.id!r} was supplied for a {link.relationship_type!r} link"
        )

    target = get_active_entity(tenant_id, link.target_entity_id)
    if target is None:
        raise NotFoundError(f"Target entity '{link.target_entity_id}' not found")
    target_type = target.get("entity_type_id") or ""

    validate_endpoints(rel_type, source_type, target_type)
    validate_circular(rel_type, source_id, link.target_entity_id)
    # Validation half of the pair stamp: a writer contradicting a pair-determined edge
    # value is refused here, before an inline-on-create batch writes anything — and the
    # stamped edge is then checked against the fields its contract declares, so a value
    # outside a closed vocabulary never reaches a row.
    validate_edge_metadata(
        rel_type, apply_pair_edge_values(rel_type, source_type, target_type, link.metadata)
    )

    if rel_type.endpoint_constraints:
        source = source_item
        if source is None:
            source = get_active_entity(tenant_id, source_id)
            if source is None:
                # Unreachable from the standalone route (it loads the source to
                # get its type) and from inline-on-create (which projects one),
                # but a contract that cannot be checked must not be treated as
                # satisfied.
                raise NotFoundError(f"Source entity '{source_id}' not found")
        validate_endpoint_constraints(rel_type, source=source, target=target)

    source_existing = extra_source
    if source_is_constrained(rel_type.cardinality):
        source_existing += _repository.count_relationships_of_type(
            tenant_id, source_id, rel_type.id, as_source=True
        )
    target_existing = extra_target
    if target_is_constrained(rel_type.cardinality):
        target_existing += _repository.count_relationships_of_type(
            tenant_id, link.target_entity_id, rel_type.id, as_source=False
        )
    validate_cardinality(rel_type, source_existing=source_existing, target_existing=target_existing)

    return rel_type, target_type


def persist_link(
    tenant_id: str,
    user_id: str,
    *,
    source_id: str,
    source_type: str,
    link: CreateRelationshipRequest,
    rel_type: RelationshipType,
    target_type: str,
) -> tuple[dict, bool]:
    """Write the dual-item SoR + bump counts, then emit ``RelationshipCreated``.

    Idempotent: the id is derived from the link's identity
    (:func:`domain.relationship_identity.relationship_id_for`) and the write is
    conditional, so a link that already exists is returned as-is with
    ``created=False`` — no second row, no counter bump, no second event. That holds
    under concurrency too, because the condition is evaluated by DynamoDB, not by a
    preceding read.

    Returns ``(forward_item, created)``.
    """
    # The pair-determined edge values (``depictionType`` on ``depicts``) are stamped by
    # the platform, never trusted from the writer. They are not identity material, so the
    # derived id is the same whether or not the writer sent them.
    metadata = apply_pair_edge_values(rel_type, source_type, target_type, link.metadata)
    relationship_id = relationship_id_for(
        tenant_id=tenant_id,
        relationship_type=rel_type.id,
        source_id=source_id,
        target_id=link.target_entity_id,
        metadata=metadata,
    )
    _start_date, _end_date = _time_anchor_from_metadata(metadata)
    provenance = stamp_for_create(
        get_current_context(),
        link.produced_by,
        derived_from=[
            {"kind": "entity", "id": source_id},
            {"kind": "entity", "id": link.target_entity_id},
        ],
    )
    forward = _repository.create_relationship(
        tenant_id,
        relationship_id=relationship_id,
        relationship_type=rel_type.id,
        source_id=source_id,
        source_type=source_type,
        target_id=link.target_entity_id,
        target_type=target_type,
        metadata=metadata,
        ctx=activity_context(get_current_context(), link.produced_by, stamp=provenance),
        provenance=provenance,
        if_absent=True,
        event_for=lambda _link: RelationshipCreated(
            relationship_id=relationship_id,
            tenant_id=tenant_id,
            source_id=source_id,
            target_id=link.target_entity_id,
            relationship_type=rel_type.id,
            confidence=_confidence_from_metadata(metadata),
            start_date=_start_date,
            end_date=_end_date,
            created_by=user_id,
            provenance=provenance,
        ),
    )
    if forward is None:
        # Read the target's copy: the target is always an entity, whatever the source.
        existing = _as_source_view(
            _repository.get_relationship(tenant_id, link.target_entity_id, relationship_id)
        )
        if existing is None:  # pragma: no cover - lost the race, then lost the row
            raise NotFoundError(
                f"relationship {relationship_id} already exists but could not be read back"
            )
        logger.info(
            "Idempotent link converged on the existing relationship",
            extra={"relationship_id": relationship_id, "relationship_type": rel_type.id},
        )
        # A concurrent writer of the same open link may have written an older end.
        existing, _updated = refresh_open_link(
            tenant_id, user_id, existing=existing, metadata=metadata
        )
        return existing, False
    return forward, True


def find_existing_link(
    tenant_id: str, *, source_id: str, relationship_type: str, link: CreateRelationshipRequest
) -> dict | None:
    """The persisted link this request would create, if it already exists.

    Checked BEFORE validation on the replay path so that re-sending a link is
    answered with the link rather than re-judged: a ``one_to_one`` link that
    already exists would otherwise fail its own cardinality check (the count
    includes itself) with SCHEMA-024, turning an idempotent retry into an error.
    The conditional write in :func:`persist_link` remains the actual guarantee;
    this read only decides which answer a replay gets.
    """
    relationship_id = relationship_id_for(
        tenant_id=tenant_id,
        relationship_type=relationship_type,
        source_id=source_id,
        target_id=link.target_entity_id,
        metadata=link.metadata,
    )
    return _as_source_view(
        _repository.get_relationship(tenant_id, link.target_entity_id, relationship_id)
    )


def _as_source_view(row: dict | None) -> dict | None:
    """A link copy read from the target partition, labelled as the source sees it.

    Create and replay responses describe the link from its source, as the original
    write does; only the entity's own relationship list reports ``incoming``.
    """
    if row is None or row.get("direction") == "self":
        return row
    return {**row, "direction": "outgoing"}


def link_entity(
    tenant_id: str,
    user_id: str,
    *,
    source_id: str,
    source_type: str,
    link: CreateRelationshipRequest,
    source_item: dict | None = None,
    rel_type: RelationshipType | None = None,
) -> tuple[dict, bool]:
    """Validate + persist a single link (the standalone-route path).

    Returns ``(forward_item, created)``; ``created`` is False when the link
    already existed (see :func:`persist_link`). An existing open-identity link has
    its description refreshed in place (:func:`refresh_open_link`). ``rel_type`` is as on
    :func:`validate_link`.
    """
    if rel_type is None:
        rel_type = resolve_relationship_type(tenant_id, link.relationship_type)
    existing = find_existing_link(
        tenant_id, source_id=source_id, relationship_type=rel_type.id, link=link
    )
    if existing is not None:
        existing, _updated = refresh_open_link(
            tenant_id, user_id, existing=existing, metadata=link.metadata
        )
        return existing, False
    rel_type, target_type = validate_link(
        tenant_id,
        source_id=source_id,
        source_type=source_type,
        link=link,
        source_item=source_item,
        rel_type=rel_type,
    )
    return persist_link(
        tenant_id,
        user_id,
        source_id=source_id,
        source_type=source_type,
        link=link,
        rel_type=rel_type,
        target_type=target_type,
    )
