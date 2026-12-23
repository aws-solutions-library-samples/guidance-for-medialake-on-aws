"""Entity-type domain model — pure Python, no AWS imports.

An ``EntityType`` is the catalog record the Entity Service exposes via
``GET /entities/types`` so the UI can render one list section per type and
populate the create dialog.

The Schema Service is the **single source of truth** for entity types: every
entity type is a ``scope=entity`` schema (one schema == one entity type).
Publishing such a schema emits ``SchemaVersionPublished``, which the
``project_entity_types`` worker projects into the entities table. The Entity
Service never reads the Schema Service directly — it only consumes the event
projection. There are two origins, distinguished only by which tenant
partition the projection row lives in:

- **system**: types owned by the platform, seeded + published by the Schema
  Service under the reserved ``SYSTEM`` tenant and projected into the
  ``TENANT#SYSTEM`` partition. Currently just ``person``. Every tenant sees
  them; they are not tenant-editable.
- **tenant**: types authored in the Schema Service (``scope=entity``) by a
  tenant and projected into that tenant's partition.

This model is the Entity Service's thin read projection of the *catalog* — id,
label, and the bits the UI needs to draw a section, plus the **field-role /
color half of the Presentation Block** (:class:`EntityTypePresentation`).

The presentation half is deliberately partial. ``list_columns`` arrived with the
Entities-surface card story, which is the consumer it was waiting
for. ``facet_order`` stays in the Schema Service: it has NO runtime consumer anywhere
today (the search-plane reader it was written for was never built), so projecting it
here would be a copy with no reader — it rides the schema record so authored intent
survives until a consumer exists.

"""

from __future__ import annotations

from dataclasses import dataclass

# Origins
ORIGIN_SYSTEM = "system"
ORIGIN_TENANT = "tenant"

# Statuses
STATUS_ACTIVE = "active"
STATUS_DEPRECATED = "deprecated"

# Fallback icon for tenant-authored types until the Schema Service emits a
# presentation block (icon/color/…). The frontend treats this as a hint and
# falls back to a generic header for unknown types.
DEFAULT_ENTITY_TYPE_ICON = "heroicons:cube"


@dataclass(frozen=True)
class EntityTypePresentation:
    """The projected half of a type's Schema Service Presentation Block.

    Field-role **pointers**, not values: each names a field on the type's
    resolved field set, and the entity page resolves the value against the
    entity at render time. ``color`` is the type's identity hue as authored.

    Five are projected. ``list_columns`` arrived with the Entities-surface card story:
    the surface renders a card per entity and the summary columns it
    shows are the TYPE's decision, so the catalog carries them rather than every card
    reading the Schema Service. ``facet_order`` is still NOT projected — it has no
    runtime consumer anywhere today, so a projection would be a copy with no reader.

    ``icon`` and ``plural_display_name`` are already flattened onto :class:`EntityType`
    because the catalog needed them before this block existed.

    Note that ``title_field`` is the SAME source field the Capabilities
    Contract exposes as ``displayField`` (``_build_entity_type_entry`` reads
    ``presentation.title_field`` and renames it). Two names, one field — they
    must never start disagreeing, which is why this is an additive second read
    path rather than a change to that contract.
    """

    title_field: str | None = None
    subtitle_field: str | None = None
    thumbnail_field: str | None = None
    color: str | None = None
    #: The ordered summary columns a card shows. A tuple rather than a list
    #: because this dataclass is frozen and a mutable default on a shared instance is how
    #: one type's columns end up on another's.
    list_columns: tuple[str, ...] = ()
    #: The geo display role — the type's ``geoPoint`` field. A related entity's map
    #: reads the point the read plane copied from it; carried here so a builder can
    #: tell which counterpart types can be plotted at all.
    geo_field: str | None = None
    #: ``(name, show)`` pairs in the order a detail card draws them; ``show`` is ``card``,
    #: ``more`` or ``hidden``. Display only; a field not listed is ``card``. The ORDER is the
    #: author's decision. Tuple for the same frozen-dataclass reason as ``list_columns``.
    field_display: tuple[tuple[str, str], ...] = ()
    #: What a card does with a value the block does not name: ``more`` or ``hidden``.
    unnamed_keys: str = "more"
    #: ``(name, type, unit)`` for each field of the type's live version, in declared order:
    #: what a card needs to format a value by its type and unit instead of by its name. Empty
    #: when the row carries no field summary (a type published before the summary existed).
    #: The fourth member is the field's enum value names as ``(value, locale, text)`` triples.
    field_formats: tuple[tuple[str, str, str | None, tuple[tuple[str, str, str], ...]], ...] = ()

    def is_empty(self) -> bool:
        """True when the block carries nothing — i.e. the type has no Block.

        The read path collapses an empty block to ``None`` so the wire says
        ``presentation: null`` exactly once instead of five absent keys. The
        renderer's "no Block → fall back to type-name identity" branch keys off
        that null.

        ``list_columns`` counts. A type whose Block names ONLY columns still has a Block,
        and a surface told ``presentation: null`` would render the generic identity for a
        type that had in fact been configured.
        """
        return not any(
            (
                self.title_field,
                self.subtitle_field,
                self.thumbnail_field,
                self.color,
                self.list_columns,
                self.geo_field,
                self.field_display,
                self.field_formats,
                self.unnamed_keys != "more",
            )
        )


@dataclass(frozen=True)
class EntityType:
    """A single entity-type catalog entry.

    Attributes:
        id: Stable slug used as the entity's ``entity_type_id`` (e.g. ``person``).
        display_name: Singular label (e.g. ``Person``).
        plural_display_name: Plural label used as the list section header
            (e.g. ``People``).
        icon: Icon hint for the section/card (iconify name).
        origin: ``system`` or ``tenant``.
        status: ``active`` or ``deprecated``.
        source_schema_id: For tenant types, the Schema Service schema id this
            projection was built from; ``None`` for system types.
        presentation: The projected Presentation Block, or ``None`` when the
            source schema declares none.
    """

    id: str
    display_name: str
    plural_display_name: str
    icon: str = DEFAULT_ENTITY_TYPE_ICON
    origin: str = ORIGIN_TENANT
    status: str = STATUS_ACTIVE
    source_schema_id: str | None = None
    presentation: EntityTypePresentation | None = None
    #: External ontology terms this type corresponds to (``omc:NarrativeLocation``).
    #: An interop annotation shown as a chip; nothing enforces it.
    ontology_refs: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Catalog merge
# ---------------------------------------------------------------------------


def merge_entity_types(types: list[EntityType]) -> list[EntityType]:
    """Merge projected entity types into the catalog the UI consumes.

    ``types`` is the combined set of projection rows from the reserved
    ``SYSTEM`` partition (origin=system) and the caller's tenant partition
    (origin=tenant). Rules:

    - **System wins.** A system type can't be shadowed by a tenant type sharing
      its slug (e.g. a tenant authoring ``person`` does not replace the
      platform's ``person``).
    - **Deprecated tenant types are dropped** from the catalog. A deprecated
      tenant row never removes an active system type of the same slug.
    - The result is sorted **system-first**, then alphabetically by display
      name, for a stable section order.
    """
    system: dict[str, EntityType] = {
        t.id: t for t in types if t.origin == ORIGIN_SYSTEM and t.status != STATUS_DEPRECATED
    }

    tenant: dict[str, EntityType] = {}
    for t in types:
        if t.origin == ORIGIN_SYSTEM:
            continue
        if t.id in system:
            # System owns this slug; ignore the tenant row.
            continue
        if t.status == STATUS_DEPRECATED:
            tenant.pop(t.id, None)
            continue
        tenant[t.id] = t

    merged = list(system.values()) + list(tenant.values())

    def _sort_key(t: EntityType) -> tuple[int, str]:
        return (0 if t.origin == ORIGIN_SYSTEM else 1, t.display_name.lower())

    return sorted(merged, key=_sort_key)
