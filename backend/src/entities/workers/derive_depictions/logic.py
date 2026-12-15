"""Keep the derived ``depicts`` edges equal to what the production graph says.

Event in, pairs out, one reconcile per pair:

1. **Which pairs could have changed** (:func:`affected_pairs`). A link of one of the five
   trigger contracts, or an edit to a production scene, narrative scene or shoot day,
   names the production scenes it touches; each scene names the (place, narrative
   location) pairs it connects — a place being a location the scene ``uses-location`` or
   a production set it ``uses-object``. A DELETED link is gone from the graph by the time
   the event arrives, so the pairs it used to connect are added from the event's own
   endpoints.
2. **What the pair's derived edge must be** (:func:`reconcile_pair`): every live production
   scene shot in the place, folded by
   :func:`domain.depiction_derivation.derived_depiction`.
3. **Make it so**: create the edge (idempotent — its id is derived from its identity),
   retire the one it replaces, or retire it outright when nothing connects the pair.

Only edges the derivation wrote (``created_by == DERIVED_BY``) are ever deleted. A
hand-made depiction with the same identity converges with the derived one on create and
is then left alone: the pair records it as ``shadowed_by`` rather than as its own.

Every read is bounded by one entity's links; nothing scans the table.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain.activity import ActivityContext
from domain.depiction_derivation import (
    DERIVED_BY,
    SCENE_LINK_BY_PLACE_TYPE,
    TRIGGER_ENTITY_TYPES,
    TRIGGER_RELATIONSHIP_TYPES,
    SceneShooting,
    derived_depiction,
    pairs_of,
)
from domain.edge_metadata import validate_edge_metadata
from domain.events import RelationshipCreated, RelationshipDeleted
from domain.relationship_identity import relationship_id_for, time_anchor
from domain.relationship_types import (
    RelationshipType,
    merge_relationship_types,
    relationship_type_from_row,
)
from domain.relationships import apply_pair_edge_values
from infra.repositories import SYSTEM_TENANT_ID, EntityRepository

from shared_utilities import provenance as provenance_contract
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_repository = EntityRepository()

DEPICTS = "depicts"
_NARRATIVE_LOCATION = "narrative-location"
_PRODUCTION_SET = "production-set"
#: The principal a derived edge's provenance names. A service, not a user: nobody asked.
_SERVICE_PRINCIPAL = "entities-derive-depictions"

_RELATIONSHIP_EVENTS = frozenset({"RelationshipCreated", "RelationshipDeleted"})
_ENTITY_EVENTS = frozenset({"EntityUpdated", "EntityMetadataUpdated", "EntityDeleted"})


# ---------------------------------------------------------------------------
# Reading the production graph
# ---------------------------------------------------------------------------


def _outgoing(tenant_id: str, entity_id: str, relationship_type: str) -> list[dict[str, Any]]:
    return [
        row
        for row in _repository.list_outgoing_relationships(tenant_id, entity_id)
        if row.get("relationship_type") == relationship_type
    ]


def _incoming(tenant_id: str, entity_id: str, relationship_type: str) -> list[dict[str, Any]]:
    return [
        row
        for row in _repository.list_incoming_relationships(tenant_id, entity_id)
        if row.get("relationship_type") == relationship_type
    ]


def _targets(links: list[dict[str, Any]], relationship_type: str) -> list[str]:
    """The target ids of one contract's links among already-read rows."""
    return [
        str(row["target_id"])
        for row in links
        if row.get("relationship_type") == relationship_type and row.get("target_id")
    ]


def _fields(entity: dict[str, Any] | None) -> dict[str, Any]:
    metadata = (entity or {}).get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _field(entity: dict[str, Any] | None, name: str) -> Any:
    """One of the type's own fields, wherever the entity row keeps it.

    A value set directly on the entity is loose ``metadata[name]``; a governed namespace
    write keeps the namespace's payload mirrored under ``metadata[<namespace>]``. Both are
    read, loose first, so the derivation does not depend on how a producer wrote it.
    """
    fields = _fields(entity)
    value = fields.get(name)
    if value not in (None, ""):
        return value
    for payload in fields.values():
        if isinstance(payload, dict) and payload.get(name) not in (None, ""):
            return payload[name]
    return None


def _is_live(entity: dict[str, Any] | None) -> bool:
    return entity is not None and entity.get("status") != "deleted"


def _is_place_link(row: dict[str, Any]) -> bool:
    """Whether a production scene's link puts the scene in a place.

    ``uses-location`` always does — its one target type is ``production-location``.
    ``uses-object`` does only toward a production set; its prop and costume targets are not
    places. The link row says which: every row carries both endpoints' types.
    """
    relationship_type = row.get("relationship_type")
    if relationship_type == "uses-location":
        return True
    return relationship_type == "uses-object" and row.get("target_type") == _PRODUCTION_SET


def _shooting(tenant_id: str, production_scene_id: str) -> SceneShooting:
    """Everything one production scene contributes, from its own links and their ends."""
    scene = _repository.get(tenant_id, production_scene_id)
    # One read of the scene's links, filtered per contract below.
    links = _repository.list_outgoing_relationships(tenant_id, production_scene_id)
    location_ids = frozenset(
        str(row["target_id"]) for row in links if row.get("target_id") and _is_place_link(row)
    )
    narrative_location_ids: set[str] = set()
    int_ext: str | None = None
    for narrative_scene_id in _targets(links, "represents"):
        narrative_scene = _repository.get(tenant_id, narrative_scene_id)
        if not _is_live(narrative_scene):
            continue
        int_ext = int_ext or (str(_field(narrative_scene, "intExt") or "") or None)
        narrative_location_ids |= {
            str(row["target_id"])
            for row in _outgoing(tenant_id, narrative_scene_id, "set-in")
            if row.get("target_id")
        }
    shoot_dates: list[str] = []
    for shoot_day_id in _targets(links, "scheduled-on"):
        shoot_day = _repository.get(tenant_id, shoot_day_id)
        if _is_live(shoot_day):
            date = str(_field(shoot_day, "shootDate") or "")[:10]
            if date:
                shoot_dates.append(date)
    header = _field(scene, "sceneHeader")
    return SceneShooting(
        production_scene_id=production_scene_id,
        location_ids=location_ids,
        narrative_location_ids=frozenset(narrative_location_ids),
        int_ext=int_ext,
        shoot_dates=tuple(sorted(shoot_dates)),
        scene_header=str(header) if header else None,
    )


def _scenes_representing(tenant_id: str, narrative_scene_id: str) -> set[str]:
    return {
        str(row["source_id"])
        for row in _incoming(tenant_id, narrative_scene_id, "represents")
        if row.get("source_id")
    }


def _scenes_scheduled_on(tenant_id: str, shoot_day_id: str) -> set[str]:
    return {
        str(row["source_id"])
        for row in _incoming(tenant_id, shoot_day_id, "scheduled-on")
        if row.get("source_id")
    }


def _place_type(entity: dict[str, Any] | None) -> str:
    return str((entity or {}).get("entity_type_id") or "")


def _is_production_set(tenant_id: str, entity_id: str, detail: dict[str, Any]) -> bool:
    """Whether a ``uses-object`` link's target is a production set.

    ``RelationshipDeleted`` carries both endpoint types (copied from the deleted row);
    ``RelationshipCreated`` does not, so the target is read — it exists, a link to it was
    just made.
    """
    target_type = str(detail.get("target_type") or "")
    if target_type:
        return target_type == _PRODUCTION_SET
    return _place_type(_repository.get(tenant_id, entity_id)) == _PRODUCTION_SET


# ---------------------------------------------------------------------------
# Event → pairs
# ---------------------------------------------------------------------------


def affected_pairs(
    tenant_id: str, detail_type: str, detail: dict[str, Any]
) -> set[tuple[str, str]]:
    """The (place, narrative-location) pairs whose derived edge this event may change."""
    if detail_type in _RELATIONSHIP_EVENTS:
        return _pairs_for_link(tenant_id, detail_type, detail)
    if detail_type in _ENTITY_EVENTS:
        return _pairs_for_entity(tenant_id, detail)
    return set()


def _pairs_for_link(
    tenant_id: str, detail_type: str, detail: dict[str, Any]
) -> set[tuple[str, str]]:
    relationship_type = str(detail.get("relationship_type") or "")
    if relationship_type not in TRIGGER_RELATIONSHIP_TYPES:
        return set()
    source_id = str(detail.get("source_id") or "")
    target_id = str(detail.get("target_id") or "")
    if not source_id or not target_id:
        raise ValueError(f"{detail_type} carries no endpoints: {sorted(detail)}")
    if relationship_type == "uses-object" and not _is_production_set(tenant_id, target_id, detail):
        return set()  # a prop or a costume: not a place, so no depiction to derive

    scenes = (
        _scenes_representing(tenant_id, source_id) if relationship_type == "set-in" else {source_id}
    )
    shootings = [_shooting(tenant_id, scene_id) for scene_id in scenes]
    pairs: set[tuple[str, str]] = set()
    for shooting in shootings:
        pairs |= pairs_of(shooting)

    if detail_type == "RelationshipDeleted":
        # The removed edge is no longer in the graph, so the pairs it connected are not in
        # `pairs` yet. Each must be reconciled or its derived edge outlives the link.
        if relationship_type in ("uses-location", "uses-object"):
            pairs |= {(target_id, nl) for s in shootings for nl in s.narrative_location_ids}
        elif relationship_type == "represents":
            former = {
                str(row["target_id"])
                for row in _outgoing(tenant_id, target_id, "set-in")
                if row.get("target_id")
            }
            pairs |= {(loc, nl) for s in shootings for loc in s.location_ids for nl in former}
        elif relationship_type == "set-in":
            pairs |= {(loc, target_id) for s in shootings for loc in s.location_ids}
    return pairs


def _pairs_for_entity(tenant_id: str, detail: dict[str, Any]) -> set[tuple[str, str]]:
    # `EntityMetadataUpdated` names the entity as `resource_id` (its contract), the
    # lifecycle events as `entity_id`.
    entity_id = str(detail.get("entity_id") or detail.get("resource_id") or "")
    if not entity_id:
        return set()
    entity = _repository.get(tenant_id, entity_id)
    entity_type = str(detail.get("entity_type_id") or (entity or {}).get("entity_type_id") or "")
    if entity_type not in TRIGGER_ENTITY_TYPES:
        return set()
    if entity_type == "production-scene":
        scenes = {entity_id}
    elif entity_type == "narrative-scene":
        scenes = _scenes_representing(tenant_id, entity_id)
    else:
        scenes = _scenes_scheduled_on(tenant_id, entity_id)
    pairs: set[tuple[str, str]] = set()
    for scene_id in scenes:
        # Links are read regardless of the scene's own status: a DELETED production scene
        # still names the pairs whose derived edges must now forget it.
        pairs |= pairs_of(_shooting(tenant_id, scene_id))
    return pairs


# ---------------------------------------------------------------------------
# Pair → edge
# ---------------------------------------------------------------------------


def _depicts_type(tenant_id: str) -> RelationshipType:
    rows = _repository.list_relationship_types(SYSTEM_TENANT_ID)
    if tenant_id != SYSTEM_TENANT_ID:
        rows = rows + _repository.list_relationship_types(tenant_id)
    for rel_type in merge_relationship_types(
        [relationship_type_from_row(r) for r in rows if r.get("relationship_type_id")]
    ):
        if rel_type.id == DEPICTS:
            return rel_type
    raise RuntimeError("the `depicts` relationship type is not published; it is system-seeded")


def reconcile_pair(
    tenant_id: str, place_id: str, narrative_location_id: str, depicts: RelationshipType
) -> str:
    """Make the pair's derived edge what the graph says. Returns what happened.

    ``place_id`` is the depicting end: a production location, or a production set. Its own
    type picks the scene link that puts production scenes in it and the endpoint pair the
    edge is stamped from; any other type (a general ``location``) depicts
    nothing derivable, so its edge is retired.
    """
    place = _repository.get(tenant_id, place_id)
    narrative_location = _repository.get(tenant_id, narrative_location_id)
    record = _repository.get_depiction_pair(tenant_id, place_id, narrative_location_id)
    current_id = str((record or {}).get("relationship_id") or "") or None

    place_type = _place_type(place)
    scene_link = SCENE_LINK_BY_PLACE_TYPE.get(place_type)
    desired: dict[str, Any] | None = None
    if scene_link and _is_live(place) and _is_live(narrative_location):
        shootings = [
            _shooting(tenant_id, scene_id)
            for scene_id in {
                str(row["source_id"])
                for row in _incoming(tenant_id, place_id, scene_link)
                if row.get("source_id")
            }
            if _is_live(_repository.get(tenant_id, scene_id))
        ]
        found = derived_depiction(place_id, narrative_location_id, shootings)
        if found is not None:
            desired = apply_pair_edge_values(depicts, place_type, _NARRATIVE_LOCATION, found)
            # The derived edge meets its contract like any hand-made one. Built from closed
            # vocabularies and ISO dates it always does; a refusal here is a contract that
            # changed under the derivation, and it belongs on the DLQ alarm, not in a row.
            validate_edge_metadata(depicts, desired)

    if desired is None:
        if current_id:
            _retire(tenant_id, place_id, current_id)
        if record is not None:
            _repository.delete_depiction_pair(tenant_id, place_id, narrative_location_id)
        return "retired" if current_id else "absent"

    new_id = relationship_id_for(
        tenant_id=tenant_id,
        relationship_type=DEPICTS,
        source_id=place_id,
        target_id=narrative_location_id,
        metadata=desired,
    )
    if current_id == new_id and (record or {}).get("metadata") == desired:
        return "unchanged"
    if current_id:
        # Retire first even when the id is unchanged: identity excludes the scope and the
        # description, so a re-scoped scene keeps its id and must still be re-written.
        _retire(tenant_id, place_id, current_id)

    created = _create(tenant_id, place_id, place_type, narrative_location_id, new_id, desired)
    if created:
        _repository.put_depiction_pair(
            tenant_id, place_id, narrative_location_id, relationship_id=new_id, metadata=desired
        )
        return "written"
    # The id is held by a hand-made depiction with the same identity: the fact is already
    # recorded, by a person, and the derivation must never remove it.
    _repository.put_depiction_pair(
        tenant_id,
        place_id,
        narrative_location_id,
        relationship_id=None,
        metadata=desired,
        shadowed_by=new_id,
    )
    return "shadowed"


def _create(
    tenant_id: str,
    place_id: str,
    place_type: str,
    narrative_location_id: str,
    relationship_id: str,
    metadata: dict[str, Any],
) -> bool:
    """Write the derived edge; ``False`` when a hand-made edge already holds the id."""
    provenance = provenance_contract.stamp_for_write(
        principal_type="service",
        principal_id=_SERVICE_PRINCIPAL,
        user_id=None,
        run_id=None,
        verified_writer_run=None,
        derived_from=[
            {"kind": "entity", "id": place_id},
            {"kind": "entity", "id": narrative_location_id},
        ],
        written_at=utc_iso(),
    )
    start_date, end_date = time_anchor(metadata)
    forward = _repository.create_relationship(
        tenant_id,
        relationship_id=relationship_id,
        relationship_type=DEPICTS,
        source_id=place_id,
        source_type=place_type,
        target_id=narrative_location_id,
        target_type=_NARRATIVE_LOCATION,
        metadata=metadata,
        # The row's `created_by` is this context's actor, and it is load-bearing: the
        # reconciler retires only edges written by DERIVED_BY.
        ctx=ActivityContext.system(DERIVED_BY),
        provenance=provenance,
        if_absent=True,
        # Emitted in the link's own transaction, so a redelivery that converges on the
        # edge announces nothing a second time.
        event_for=lambda _link: RelationshipCreated(
            relationship_id=relationship_id,
            tenant_id=tenant_id,
            source_id=place_id,
            target_id=narrative_location_id,
            relationship_type=DEPICTS,
            start_date=start_date,
            end_date=end_date,
            created_by=DERIVED_BY,
            provenance=provenance,
        ),
    )
    if forward is None:
        existing = _repository.get_relationship(tenant_id, place_id, relationship_id)
        # True only for our own earlier write (a redelivered event): converge, do not
        # re-announce. Anything else holding the id is a hand-made edge.
        return existing is not None and existing.get("created_by") == DERIVED_BY
    return True


def _retire(tenant_id: str, place_id: str, relationship_id: str) -> None:
    """Delete a derived edge, and ONLY a derived one."""
    existing = _repository.get_relationship(tenant_id, place_id, relationship_id)
    if existing is None:
        return  # already gone (deleted by hand, or a redelivery)
    if existing.get("created_by") != DERIVED_BY:
        logger.warning(
            "Refused to retire a depiction the derivation did not write",
            extra={"relationship_id": relationship_id, "created_by": existing.get("created_by")},
        )
        return
    _repository.delete_relationship(
        tenant_id,
        place_id,
        relationship_id,
        ctx=ActivityContext.system(DERIVED_BY),
        event_for=lambda row: RelationshipDeleted(
            relationship_id=relationship_id,
            tenant_id=tenant_id,
            performed_by=DERIVED_BY,
            source_id=row.get("source_id", ""),
            target_id=row.get("target_id", ""),
            relationship_type=row.get("relationship_type", ""),
            source_type=row.get("source_type", ""),
            target_type=row.get("target_type", ""),
        ),
    )


def process(tenant_id: str, detail_type: str, detail: dict[str, Any]) -> dict[str, int]:
    """Reconcile every pair the event may have changed. Returns outcome counts."""
    pairs = affected_pairs(tenant_id, detail_type, detail)
    outcomes: dict[str, int] = {}
    if not pairs:
        return outcomes
    depicts = _depicts_type(tenant_id)
    for place_id, narrative_location_id in sorted(pairs):
        outcome = reconcile_pair(tenant_id, place_id, narrative_location_id, depicts)
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
    return outcomes
