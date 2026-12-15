"""Domain event detail builders for the Schema Service.

Builds snake_case event detail payloads for the block lifecycle family
(BlockVersionPublished, BlockVersionDeprecated, BlockVersionArchived,
BlockDeprecated, BlockArchived, BlockPresentationUpdated) and the mount-removal
signal (PathRemovalRequested). The legacy
Schema* and NamespaceConfigUpdated events were deleted with the legacy
schema model.

Source: media-lake.schema

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar

from shared_utilities.event_constants import EventSources, EventTypes

# Source + detail-type strings come from the canonical shared registry
# (no hardcoded literals). The module-level aliases below preserve the
# import surface used across the Schema Service and its tests.
EVENT_SOURCE = EventSources.SCHEMA

# Detail type constants (PascalCase) — aliased from the shared registry.
BLOCK_VERSION_PUBLISHED = EventTypes.BLOCK_VERSION_PUBLISHED
BLOCK_DEPRECATED = EventTypes.BLOCK_DEPRECATED
BLOCK_ARCHIVED = EventTypes.BLOCK_ARCHIVED
BLOCK_VERSION_DEPRECATED = EventTypes.BLOCK_VERSION_DEPRECATED
BLOCK_VERSION_ARCHIVED = EventTypes.BLOCK_VERSION_ARCHIVED
BLOCK_PRESENTATION_UPDATED = EventTypes.BLOCK_PRESENTATION_UPDATED
PATH_REMOVAL_REQUESTED = EventTypes.PATH_REMOVAL_REQUESTED


@dataclass
class BlockVersionPublished:
    """A block major became active, carrying the physical mapping it requires.

    **The `mapping` travels in the event, and that is the design rather than convenience.**
    Three ownerships have to be respected at once and no single-owner arrangement respects
    all three: the *declaration → physical mapping* derivation belongs to Schema (it owns
    `mapping_generator` and the field records), the *projection index* belongs to Search, and
    the `ROLLOUT#` rows belong to Schema because its own rollout API reads them. Sending the
    generated sub-mapping means Search never has to resolve a Schema record and Schema never
    has to reach into a Search index.

    The alternative — send identifiers and let the consumer read the block back over HTTP —
    was rejected because it makes a synchronous cross-domain call on the write path and, worse,
    lets the mapping applied to the index disagree with the mapping the publish decided on if
    the block changes in between. What is applied is then not what was published.

    ``namespace`` is the mount-independent block namespace, so the target path is
    ``metadata.{namespace}``. ``plane`` selects the projection: asset-plane blocks land in the
    asset projection, segment-plane in the segment projection — a block is one XOR the other,
    which is why one plane string is sufficient and a list would signal a conflated caller.

    **The ontology half — ``scope``, ``display_name``, ``presentation``, ``relationship``,
    ``key_policy`` — is here for the same reason the mapping is, and its absence was a live
    outage.** The Entity Service keeps its own ``ENTITYTYPE#`` / ``RELTYPE#`` catalog, projected
    from a publish, and that catalog is what link-time endpoint and cardinality enforcement
    reads. The retired model's ``SchemaVersionPublished`` carried these deliberately so a consumer could build
    a self-contained projection without reading Schema back; this event shipped with only the
    search half, so a publish told the type catalog nothing it could use. Every imported
    entity and relationship type was therefore invisible to the Entity Service — an authored
    ``mentions`` edge failed with ``404 Relationship type 'mentions' not found or not
    published`` while the Schema Registry listed the block as active — and no log line
    anywhere said so, because the consumer's rule never matched the event in the first place.

    ``relationship`` is snake_case, like every other detail key here and unlike the HTTP wire
    shape (``_relationship_wire``'s camelCase). It is populated only for
    ``scope=relationship``; ``key_policy`` only for the keyed scopes. An empty dict means "not
    that kind of block", not "that kind of block with an empty contract" — publish-time
    validation upstream is what guarantees a relationship block HAS a topology, so a consumer
    seeing ``scope=relationship`` with no contract is looking at a bug, not a default.
    """

    block_id: str = ""
    tenant_id: str = ""
    namespace: str = ""
    major: int = 0
    plane: str = "asset"
    #: The generated ``metadata.{namespace}`` sub-mapping, ready to `put_mapping`.
    mapping: dict[str, Any] = field(default_factory=dict)
    #: Field names that were declared searchable/filterable/sortable, for the log line that
    #: says *what* became queryable. Not used to build the mapping — that is `mapping`'s job,
    #: and deriving the same fact twice is how the two come to disagree.
    queryable_fields: list[str] = field(default_factory=list)
    #: Wire name -> minted field id, for the fields in this major.
    #:
    #: Needed because a **binding is keyed by the schema field id**, not by the path: the
    #: profile enables `fld-…` and the binding says which physical field each operation
    #: targets. Without this the consumer would have to invent an id from the path, and
    #: `field_binding`'s governing rule is that a dotted, derived id is never a minted id — a
    #: profile bound to one is disconnected from Schema even while search appears to work,
    #: because the profile and its binding agree with each other.
    #:
    #: Only the ids travel. The *operations* each field can serve are derived by the consumer
    #: from the mapping, which is the ground truth for what the index can actually do — a
    #: capability the declaration claims but the mapping cannot serve is not a binding.
    field_ids: dict[str, str] = field(default_factory=dict)
    #: --- The ontology half (see the docstring). Consumed by the Entity Service's
    #: ENTITYTYPE#/RELTYPE# catalog, which link-time enforcement reads. ---
    #:
    #: Which record family this block serves. The Entity Service routes on it: ``entity`` and
    #: ``relationship`` become catalog rows, ``asset``/``collection`` are not type-catalog
    #: entries. Without it every publish looked like an asset block and no row was written.
    scope: str = ""
    display_name: str = ""
    #: The presentation block, so a projected row can be LABELLED. The retired model learned this the
    #: expensive way (seeder bump v7): without it ``plural_display_name`` fell back to the
    #: singular and ``icon`` was never written, so every entity list header and type badge
    #: rendered a default while the schema declared otherwise.
    presentation: dict[str, Any] = field(default_factory=dict)
    #: The typed-edge contract, snake_case, for ``scope=relationship`` only. Carries the
    #: endpoints, cardinality, reverse label, circularity and hierarchy flags that the Entity
    #: Service enforces when an edge is authored (SCHEMA-023/024).
    relationship: dict[str, Any] = field(default_factory=dict)
    #: Identity-resolution field ladder, for the keyed scopes (entity/collection).
    key_policy: list[str] = field(default_factory=list)
    #: The major's field summary (``domain.field_summary``), for ``scope=entity`` and
    #: ``scope=relationship`` only: names, declared types, closed vocabularies and who may
    #: write each field. The type-catalog row stores it, so the view validator, the link path
    #: and the link dialog never read the block back. ``None`` for every other scope, and for
    #: a summary past its byte budget: both read as "unknown", never as "no fields".
    fields: list[dict[str, Any]] | None = None
    #: The compiled artifact's hash, for the monotonic pointer upsert consumers do on publish.
    content_hash: str = ""
    #: Emission timestamp (ISO), the ordering fact for the type-catalog upsert.
    #: EventBridge→SQS is at-least-once and UNORDERED, and the catalog write is a
    #: full-row replace — so with :class:`BlockPresentationUpdated` also feeding
    #: the same row, a redelivered stale publish arriving after a newer
    #: presentation PATCH would silently revert it. The consumer conditions its
    #: put on this value instead (same pattern as the version-pointer upsert).
    updated_at: str = ""
    source: str = field(default=EVENT_SOURCE, init=False)
    detail_type: str = field(default=BLOCK_VERSION_PUBLISHED, init=False)


# ---------------------------------------------------------------------------
# Block lifecycle events (lifecycle.json)
# ---------------------------------------------------------------------------
#
# The frozen contract declares an event per transition ("a transition that
# emits nothing cannot be observed"), and for a long time these four were
# declared but never built — the deprecate/archive routes wrote the status and
# told nobody. The observable cost was in a different service: the Templates
# lineage consumer had no removal signal for imported schemas (a block's
# archive emitted nothing), so a tenant-archived imported block stayed badged
# "imported" forever. `BlockArchived` is the signal that closes that hole;
# the other three exist because the contract says every transition emits.


@dataclass
class BlockDeprecated:
    """A block LINEAGE was deprecated — no new majors may be drafted.

    Existing majors keep their own lifecycle, so this is a governance signal,
    not a removal: nothing stops resolving when it fires.
    """

    block_id: str = ""
    tenant_id: str = ""
    namespace: str = ""
    performed_by: str = ""
    source: str = field(default=EVENT_SOURCE, init=False)
    detail_type: str = field(default=BLOCK_DEPRECATED, init=False)


@dataclass
class BlockArchived:
    """A block LINEAGE reached its terminal state — every major is archived.

    This is the block's removal signal. Terminal and irreversible (the block
    lifecycle has no restore edge), which is why the Templates lineage table
    maps it to ``live=False`` with no counterpart restore event.
    """

    block_id: str = ""
    tenant_id: str = ""
    namespace: str = ""
    performed_by: str = ""
    source: str = field(default=EVENT_SOURCE, init=False)
    detail_type: str = field(default=BLOCK_ARCHIVED, init=False)


@dataclass
class BlockVersionDeprecated:
    """One MAJOR was deprecated — still resolvable, no longer pinnable."""

    block_id: str = ""
    tenant_id: str = ""
    namespace: str = ""
    major: int = 0
    performed_by: str = ""
    source: str = field(default=EVENT_SOURCE, init=False)
    detail_type: str = field(default=BLOCK_VERSION_DEPRECATED, init=False)


@dataclass
class BlockVersionArchived:
    """One MAJOR was archived — no longer resolvable, retained forever.

    Deliberately NOT a removal signal for the block: after an update mints
    major 2, archiving major 1 is routine housekeeping and the block is as
    alive as ever. Consumers that need "the block is gone" listen for
    :class:`BlockArchived`.
    """

    block_id: str = ""
    tenant_id: str = ""
    namespace: str = ""
    major: int = 0
    performed_by: str = ""
    source: str = field(default=EVENT_SOURCE, init=False)
    detail_type: str = field(default=BLOCK_VERSION_ARCHIVED, init=False)


@dataclass
class BlockPresentationUpdated:
    """A block's MUTABLE presentation changed via ``PATCH /schemas/blocks/{id}``.

    Exists because a presentation edit is otherwise INVISIBLE downstream: the
    Entity Service's type catalog and read-plane display bindings refresh on
    ``BlockVersionPublished`` only, so an author changing ``titleField`` on a
    published entity type would update the Schema Service record and nothing
    else — every entity card and header would keep the old binding until the
    next major was published, for no reason an author could see.

    NOT ``BlockVersionPublished`` re-used, deliberately: that event also drives
    mapping rollout and pointer projection, none of which a label edit touches.

    ``previous_presentation`` rides the event so the read-plane consumer can
    diff the three display roles (title/subtitle/thumbnail) EVENT-INTERNALLY
    and skip the per-entity re-display sweep for an icon/colour-only edit. A
    consumer that diffed against its own stored row instead would race the
    catalog projection worker (two queues, one event) and read the already-
    updated row — no diff, no sweep, silently stale displays.

    ``updated_at`` is the monotonic ordering fact: EventBridge→SQS is
    at-least-once and unordered, so the catalog consumer's upsert is
    conditional on it — a redelivered older event can never overwrite a newer
    projection. ``status`` rides along so a consumer never resurrects the
    catalog row of a deprecated/archived block from a late PATCH event.
    """

    block_id: str = ""
    tenant_id: str = ""
    namespace: str = ""
    scope: str = ""
    display_name: str = ""
    status: str = ""
    presentation: dict[str, Any] = field(default_factory=dict)
    previous_presentation: dict[str, Any] = field(default_factory=dict)
    updated_at: str = ""
    performed_by: str = ""
    source: str = field(default=EVENT_SOURCE, init=False)
    detail_type: str = field(default=BLOCK_PRESENTATION_UPDATED, init=False)


@dataclass
class PathRemovalRequested:
    """A mount was removed from a schema profile (``DELETE .../mounts/{mountId}``).

    Carries the :func:`domain.path_removal.plan_path_removal` verdict for the removed
    mount's path: ``removed`` when no co-occurring profile still mounts it, so the search
    plane stops projecting it and withdraws the offer, or ``retained_shared`` when another
    profile keeps it live. Stored values are retained either way, and the
    mapping entry is never reclaimed.

    ``reindex_required`` is :func:`domain.path_removal.reindex_required` — always false
    today, carried so a consumer reads the decision rather than assuming it.

    ``profile_revision`` is the profile's revision AFTER the delete. With ``profile_id``
    and ``mount_id`` it names one removal exactly, so the at-least-once consumer can write
    its record idempotently even if a caller later re-creates a mount under the same id.

    Grouped by ``profile_id``: two removals from one profile must be applied in order,
    and removals from different profiles are independent.
    """

    event_group_by: ClassVar[str | None] = "profile_id"

    tenant_id: str = ""
    profile_id: str = ""
    mount_id: str = ""
    block_id: str = ""
    major: int = 0
    profile_revision: int = 0
    removed_paths: list[dict[str, Any]] = field(default_factory=list)
    reindex_required: bool = False
    performed_by: str = ""
    source: str = field(default=EVENT_SOURCE, init=False)
    detail_type: str = field(default=PATH_REMOVAL_REQUESTED, init=False)
