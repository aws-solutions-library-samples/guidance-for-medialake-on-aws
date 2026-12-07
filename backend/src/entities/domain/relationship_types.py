"""Relationship-type domain model — pure Python, no AWS imports.

A ``RelationshipType`` is the catalog record the Entity Service exposes via
``GET /entities/relationship-types`` so the UI can populate the "Link" picker,
and the contract the Entity Service **enforces** at link time (endpoint
compatibility + cardinality).

The Schema Service is the **single source of truth** for relationship types:
every relationship type is a ``scope=relationship`` schema. Publishing one emits
``SchemaVersionPublished`` carrying the ``relationship`` contract block, which
the ``project_schema_types`` worker projects into the entities table (SK
``RELTYPE#{schema_id}``). The Entity Service never reads the Schema Service
directly — it only consumes the event projection. As with entity types there
are two origins, distinguished by which tenant partition the row lives in:

- **system**: platform-owned types seeded + published by the Schema Service
  under the reserved ``SYSTEM`` tenant; every tenant sees them.
- **tenant**: types authored in the Schema Service by a tenant.

"""

from __future__ import annotations

from dataclasses import dataclass, field

# Origins
ORIGIN_SYSTEM = "system"
ORIGIN_TENANT = "tenant"

# Statuses
STATUS_ACTIVE = "active"
STATUS_DEPRECATED = "deprecated"

# Cardinality values (snake_case, kept aligned with the Schema Service
# ``schema/domain/relationship.py`` CARDINALITIES set).
CARDINALITY_MANY_TO_MANY = "many_to_many"


@dataclass(frozen=True)
class RelationshipType:
    """A single relationship-type catalog entry + enforcement contract.

    Attributes:
        id: Stable slug used as the ``relationshipType`` at link time and as
            the typed graph edge label (e.g. ``memberOf``).
        display_name: Human label (e.g. ``Member Of``).
        reverse_label: Inverse traversal label (e.g. ``hasMember``).
        source_types: Allowed source entity-type ids (empty = unconstrained).
        target_types: Allowed target entity-type ids (empty = unconstrained).
        cardinality: ``one_to_one`` | ``one_to_many`` | ``many_to_one`` |
            ``many_to_many``.
        allow_circular: Whether a self-link (source == target) is permitted.
        endpoint_constraints: Optional per-endpoint discriminator constraints.
        hierarchy: Hierarchy-contract classification. Edges of this
            type form parent/child chains — semantic convention: the TARGET
            endpoint is the parent (``part-of`` points up). The context-summary
            ancestry walker keys on this flag.
        origin: ``system`` or ``tenant``.
        status: ``active`` or ``deprecated``.
        source_schema_id: The Schema Service schema id this projection was built
            from.
    """

    id: str
    display_name: str
    reverse_label: str = ""
    source_types: list[str] = field(default_factory=list)
    target_types: list[str] = field(default_factory=list)
    cardinality: str = CARDINALITY_MANY_TO_MANY
    allow_circular: bool = False
    #: Kind-aware endpoint constraints, keyed ``source`` /
    #: ``target``, each ``{"entity_type_id": str|None, "fields": {name: [values]}}``.
    #: Empty = no field constraint on either endpoint, which is the common case.
    endpoint_constraints: dict[str, dict] = field(default_factory=dict)
    hierarchy: bool = False
    origin: str = ORIGIN_TENANT
    status: str = STATUS_ACTIVE
    source_schema_id: str | None = None


# ---------------------------------------------------------------------------
# Projection-row mapping
# ---------------------------------------------------------------------------


def relationship_type_from_row(item: dict) -> RelationshipType:
    """Map a DynamoDB ``RELTYPE#`` projection row onto the domain model.

    Pure (no AWS): the caller supplies the raw item dict. ``relationship_type_id``
    is the stable slug / edge label; ``origin`` defaults to ``tenant``.
    """
    display_name = item.get("display_name") or item.get("relationship_type_id") or ""
    return RelationshipType(
        id=item.get("relationship_type_id") or "",
        display_name=display_name,
        reverse_label=item.get("reverse_label") or "",
        source_types=list(item.get("source_types") or []),
        target_types=list(item.get("target_types") or []),
        cardinality=item.get("cardinality") or CARDINALITY_MANY_TO_MANY,
        allow_circular=bool(item.get("allow_circular", False)),
        endpoint_constraints=dict(item.get("endpoint_constraints") or {}),
        hierarchy=bool(item.get("hierarchy", False)),
        origin=item.get("origin") or ORIGIN_TENANT,
        status=item.get("status") or STATUS_ACTIVE,
        source_schema_id=item.get("source_schema_id"),
    )


# ---------------------------------------------------------------------------
# Catalog merge
# ---------------------------------------------------------------------------


def merge_relationship_types(types: list[RelationshipType]) -> list[RelationshipType]:
    """Merge projected relationship types into the catalog the UI consumes.

    Same rules as the entity-type catalog: **system wins** over a tenant type
    sharing its slug, **deprecated tenant types are dropped**, and the result is
    sorted **system-first** then alphabetically by display name.
    """
    system: dict[str, RelationshipType] = {
        t.id: t for t in types if t.origin == ORIGIN_SYSTEM and t.status != STATUS_DEPRECATED
    }

    tenant: dict[str, RelationshipType] = {}
    for t in types:
        if t.origin == ORIGIN_SYSTEM:
            continue
        if t.id in system:
            continue
        if t.status == STATUS_DEPRECATED:
            tenant.pop(t.id, None)
            continue
        tenant[t.id] = t

    merged = list(system.values()) + list(tenant.values())

    def _sort_key(t: RelationshipType) -> tuple[int, str]:
        return (0 if t.origin == ORIGIN_SYSTEM else 1, t.display_name.lower())

    return sorted(merged, key=_sort_key)
