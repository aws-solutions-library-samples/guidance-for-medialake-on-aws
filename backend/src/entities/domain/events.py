"""Entities domain events — pure Python, no AWS imports.

These dataclasses are published to EventBridge via
``shared_utilities.events.publish_event``. The ``source`` and
``detail_type`` fields are routing metadata (they go into the
EventBridge ``Entry``, not into ``Detail``).

"""

from dataclasses import dataclass, field, make_dataclass
from typing import ClassVar

from shared_utilities.event_constants import EventSources, EventTypes
from shared_utilities.time_utils import utc_iso

_SOURCE = EventSources.ENTITIES

# ---------------------------------------------------------------------------
# Metadata versioning — contract-shaped event factory
# ---------------------------------------------------------------------------

#: detail-type per event kind emitted by the MetaVersion write path.
#: Sourced from the canonical shared registry — the metadata-versioning
#: family standardizes on ``MetadataAliasUpdated`` for alias moves.
_METADATA_EVENT_TYPES = {
    "written": EventTypes.ENTITY_METADATA_UPDATED,
    "alias_moved": EventTypes.METADATA_ALIAS_UPDATED,
}


def make_metadata_event(kind: str, detail: dict):
    """Build a contract-conformant metadata-versioning event dataclass.

    ``kind`` is ``"written"`` (→ ``EntityMetadataUpdated``) or
    ``"alias_moved"`` (→ ``MetadataAliasUpdated``). ``None``-valued fields
    are DROPPED — the contracts require ``created_by_run_id`` XOR
    ``created_by`` by key *presence*, so a ``null`` key would violate the
    ``oneOf``.

    The returned instance is a ``@dataclass`` with ``source``/``detail_type``
    attributes, publishable via ``shared_utilities.events.publish_event``.
    """
    detail_type = _METADATA_EVENT_TYPES[kind]
    clean = {k: v for k, v in detail.items() if v is not None}
    cls = make_dataclass(
        detail_type,
        [
            *clean.keys(),
            ("source", str, field(default=_SOURCE)),
            ("detail_type", str, field(default=detail_type)),
        ],
    )
    return cls(**clean)


# ---------------------------------------------------------------------------
# Entity-view lifecycle events
# ---------------------------------------------------------------------------

#: detail-type per lifecycle verb, from the canonical shared registry.
_VIEW_LIFECYCLE_EVENT_TYPES = {
    "published": EventTypes.ENTITY_VIEW_PUBLISHED,
    "archived": EventTypes.ENTITY_VIEW_ARCHIVED,
    "rolled_back": EventTypes.ENTITY_VIEW_ROLLED_BACK,
}

#: Reserved SYSTEM partition id — duplicated from ``domain.view_definitions``
#: to keep this module import-light (both are pure-domain constants).
_SYSTEM_PARTITION_TENANT_ID = "SYSTEM"


def make_view_lifecycle_event(
    kind: str,
    *,
    tenant_id: str,
    entity_type_id: str,
    scope: str,
    version: int,
    performed_by: str,
    superseded_version: int | None = None,
    superseded_author: str | None = None,
    acting_user: str | None = None,
):
    """Build an ``EntityViewPublished/Archived/RolledBack`` event dataclass.

    Detail carries **identifiers only** — never definition
    bodies. ``tenant_id`` is the *partition* id (``SYSTEM`` for shipped-seed
    publishes). Supersede fields ride only when a prior ACTIVE was replaced;
    ``superseded_author`` is OMITTED ENTIRELY (no null key) when absent or
    when the partition is SYSTEM — hydration publishes never page anyone.

    ``acting_user`` is the human this write was performed FOR, and it exists
    because ``publish_event`` overwrites ``performed_by`` with the transport
    principal: a Templates import publishes as ``service:templates-service``,
    so the field cannot answer "who did this?" for the flow the
    re-adopt actually uses. Without it the superseded-author bridge cannot
    recognise a self-supersede and notifies the very person who pressed
    Re-adopt that their own view was replaced. Dropped when absent or when it
    duplicates ``performed_by`` — a key that only ever restates another one is
    noise on the bus.

    Follows the ``make_metadata_event`` precedent: ``None``-valued fields are
    dropped so key *presence* on the bus means the fact holds.
    """
    detail_type = _VIEW_LIFECYCLE_EVENT_TYPES[kind]
    detail: dict = {
        "tenant_id": tenant_id,
        "entity_type_id": entity_type_id,
        "scope": scope,
        "version": version,
        "performed_by": performed_by,
    }
    if superseded_version is not None:
        detail["superseded_version"] = superseded_version
    if superseded_author is not None and tenant_id != _SYSTEM_PARTITION_TENANT_ID:
        detail["superseded_author"] = superseded_author
    if acting_user and acting_user != performed_by:
        detail["acting_user"] = acting_user
    cls = make_dataclass(
        detail_type,
        [
            *detail.keys(),
            ("source", str, field(default=_SOURCE)),
            ("detail_type", str, field(default=detail_type)),
        ],
    )
    return cls(**detail)


@dataclass
class EntityMerged:
    """Published when identity resolution merges two entities.

    The auto-merge path of the Identity Resolution Service emits this
    event when the combined structural-match score meets or exceeds
    :data:`workers.identity_resolution.resolver.HIGH_CONFIDENCE_THRESHOLD`
    (0.85). The GraphSyncWorker subscribes to this event and atomically
    rewires all edges from the merged vertex to the canonical vertex.

    Attributes:
        canonical_entity_id: ID of the surviving (canonical) entity.
        merged_entity_id: ID of the entity being absorbed (will be
            removed from the graph).
        confidence_score: Combined structural-match score (0.0 – 1.0)
            that triggered the merge.
        tenant_id: Tenant identifier for multi-tenant isolation.
        performed_by: Identifier of the actor that initiated the merge
            (the identity-resolution service for auto-merges).
    """

    canonical_entity_id: str = ""
    merged_entity_id: str = ""
    confidence_score: float = 0.0
    tenant_id: str = ""
    performed_by: str = "identity-resolution-service"
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="EntityMerged", init=False)
    activity: ClassVar[dict] = {
        "action": "merged",
        "resource_type": "entity",
        "resource_id": "canonical_entity_id",
        # actor_type applies to worker auto-merges (performed_by is the
        # identity-resolution service); API merges resolve the user from the
        # request context, which wins over the field.
        "actor_id": "performed_by",
        "actor_type": "service",
    }


@dataclass
class EntityCreated:
    """Published when a canonical entity is created (manual or workflow).

    Consumed by the GraphSyncWorker (projects the ``Entity`` vertex), the
    IdentityResolutionWorker (3-pass dedup), and the EmbeddingWorker (Bedrock
    Titan embedding). The detail field names match what those consumers read:
    ``entity_type`` (not ``entity_type_id``) and ``external_ids`` as a list.

    Attributes:
        entity_id: The new entity's id.
        tenant_id: Tenant identifier for multi-tenant isolation.
        name: Display name (also used by the embedding worker).
        entity_type: The entity type (e.g. ``person``) — projected as a vertex
            property and used for filtering.
        aliases: Alternative names. Carried because ``identity_resolution``'s
            recall pass matches on ``name^2``, ``aliases`` and
            ``external_id_values`` — it has always read ``detail["aliases"]`` and
            this event has never sent it, so alias recall was silently dead.
        external_ids: External id strings (``"source:value"``) for the vertex.
        created_by: Actor that created the entity.
    """

    entity_id: str = ""
    tenant_id: str = ""
    name: str = ""
    entity_type: str = ""
    aliases: list[str] = field(default_factory=list)
    external_ids: list[str] = field(default_factory=list)
    created_by: str = ""
    #: The ONE provenance stamp (contract ``provenance``) recorded on the entity.
    provenance: dict | None = None
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="EntityCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "entity",
        "resource_id": "entity_id",
        "resource_label": "name",
        "actor_id": "created_by",
    }


@dataclass
class EntityUpdated:
    """Published when a canonical entity's editable attributes change.

    Consumed by the GraphSyncWorker (re-MERGE the ``Entity`` vertex with the new
    properties), the ``index_entities`` worker (re-index the OpenSearch doc from
    the authoritative DynamoDB item), and the EmbeddingWorker (re-embed when the
    text changed). The detail field names mirror :class:`EntityCreated` so the
    consumers handle both uniformly.

    Attributes:
        entity_id: The updated entity's id.
        tenant_id: Tenant identifier for multi-tenant isolation.
        name: Current display name (post-update).
        entity_type: The entity type (e.g. ``person``).
        aliases: Alternative names (post-update), mirroring
            :class:`EntityCreated` so the consumers handle both uniformly.
        external_ids: External id strings (``"source:value"``).
        updated_by: Actor that performed the update.
    """

    entity_id: str = ""
    tenant_id: str = ""
    name: str = ""
    entity_type: str = ""
    aliases: list[str] = field(default_factory=list)
    external_ids: list[str] = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="EntityUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "entity",
        "resource_id": "entity_id",
        "resource_label": "name",
        "actor_id": "updated_by",
    }


@dataclass
class EntityDeleted:
    """Published when a canonical entity is (soft-)deleted.

    Consumed by the ``index_entities`` worker (remove the OpenSearch doc so the
    entity stops appearing in search) and the GraphSyncWorker (remove the
    ``Entity`` vertex). The DynamoDB item is retained with ``status=deleted``
    (recoverable) — this event only drives the derived projections.

    Attributes:
        entity_id: The deleted entity's id.
        tenant_id: Tenant identifier for multi-tenant isolation.
        performed_by: Actor that performed the delete.
    """

    entity_id: str = ""
    tenant_id: str = ""
    performed_by: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="EntityDeleted", init=False)
    # Projection-removal trigger (committed with every Trash and republished by
    # the purge — see EntityTrashed's projection rule); the user-visible rows
    # are EntityTrashed and EntityPurging.
    activity: ClassVar[None] = None


@dataclass
class EntityTrashed:
    """An entity moved to Trash. Carried for audit, named in the
    same style as ``EntityRestored`` and ``EntityPurged``.

    **Projection rule (owner decision).** ``EntityDeleted`` stays the
    projection-removal trigger: the consumers (search, embedding, graph, read plane)
    subscribe to it, and it is committed with every Trash and published again by the
    purge. ``EntityTrashed`` and ``EntityRestored`` are audit records and may also be
    consumed; every consumer reconciles from the authoritative ``CORE`` row (see
    :func:`projection_state`) rather than from the event name, so the order in which
    these events arrive cannot leave a projection in the wrong state."""

    entity_id: str = ""
    tenant_id: str = ""
    performed_by: str = ""
    purge_at: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="EntityTrashed", init=False)
    activity: ClassVar[dict] = {
        "action": "trashed",
        "resource_type": "entity",
        "resource_id": "entity_id",
        "actor_id": "performed_by",
    }


@dataclass
class EntityPurging:
    """A purge job claimed an entity: ``CORE`` is now ``purging``.

    Published when the purge job starts, so consumers can stop work on it at once.
    Ids and the enumerated reason only, never names: the reason is one of
    ``trash_expired``, ``permanent_delete``, ``empty_trash`` or ``erasure``.
    """

    entity_id: str = ""
    tenant_id: str = ""
    performed_by: str = ""
    reason: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="EntityPurging", init=False)
    # The irreversible commitment point carries the actor and reason, so it is
    # the purge's activity row; EntityPurged is the completion tick.
    activity: ClassVar[dict] = {
        "action": "purged",
        "resource_type": "entity",
        "resource_id": "entity_id",
        "actor_id": "performed_by",
    }


@dataclass
class EntityPurged:
    """An entity's purge removed its partition.

    Consumed by the Activity relay's purge handler, which deletes the entity's
    Activity documents. Ids only: by now nothing else about the entity exists.
    """

    entity_id: str = ""
    tenant_id: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="EntityPurged", init=False)
    # Purge-completion tick for projection/Activity-document cleanup; the
    # user-visible purge row is EntityPurging (actor and reason live there).
    activity: ClassVar[None] = None


@dataclass
class EntityRestored:
    """An entity came back from Trash. Carried for audit; projections
    rebuild from the ``EntityUpdated`` committed with the restore."""

    entity_id: str = ""
    tenant_id: str = ""
    performed_by: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="EntityRestored", init=False)
    activity: ClassVar[dict] = {
        "action": "restored",
        "resource_type": "entity",
        "resource_id": "entity_id",
        "actor_id": "performed_by",
    }


@dataclass
class FaceIndexErasureRequested:
    """A platform administrator asked for a custom face index to be erased.

    Published by ``POST …/face-indexes/{slug}/erasure`` and
    consumed by the identity erasure worker's index job. An EVENT rather than a
    direct invoke so the API role holds no ``lambda:InvokeFunction`` and the job gets
    EventBridge's retry + DLQ for free. The API has already marked the row
    ``erasing`` and cleared its type routes; the worker does everything destructive.

    Attributes:
        tenant_id: The tenant whose index it is.
        collection_id: The Rekognition collection id (also the job id).
        requested_by: ``{principal, principal_type}`` of the administrator.
    """

    tenant_id: str = ""
    collection_id: str = ""
    requested_by: dict[str, str] = field(default_factory=dict)
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="FaceIndexErasureRequested", init=False)
    # requested_by is a dict, not a string field, so it cannot be actor_id;
    # the emitting API route's request context supplies the actor.
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "face_index",
        "resource_id": "collection_id",
    }


@dataclass
class TenantDataErased:
    """Erasure-completion ack for the tenant deletion cascade — the ENTITIES half.

    Published by the identity erasure worker after ``TenantDeletionRequested`` has
    erased every face index the tenant owned: vectors,
    ``FACE#`` rows, the Rekognition collections, their teardown
    registrations and their registry rows. ``domain`` lets the audit domain's
    verification (``EXPECTED_ERASURE_DOMAINS``) confirm this subscriber completed.

    Entity ROWS are not erased here — the tenants domain's cascade owns the tenant
    partition; this ack is about the biometric material only, which lives in an
    account-level Rekognition resource the partition delete cannot reach.
    """

    tenant_id: str = ""
    domain: str = "entities"
    indexes_erased: int = 0
    vectors_deleted: int = 0
    identities_cleared: int = 0
    erasure_contract_version: str = "1"
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }


@dataclass
class RelationshipCreated:
    """Published when a typed entity↔entity relationship is created.

    Consumed by the GraphSyncWorker (``_handle_relationship_created``), which
    MERGEs a typed edge ``source_id -[relationship_type]-> target_id``. The
    detail field names match what that handler reads exactly:
    ``relationship_id`` / ``source_id`` / ``target_id`` /
    ``relationship_type`` (the typed edge label, e.g. ``memberOf``) /
    ``confidence`` (optional) / ``start_date`` + ``end_date`` (optional) /
    ``created_by``.

    ``start_date`` / ``end_date`` are the edge's TIME ANCHOR, carried here for the
    same reason ``confidence`` is: the graph read contract
    (``domain/graph_contract.py``) exposes them per edge, and the renderer paints a
    time-anchored edge differently (DESIGN's dashed violet stroke) and gives it a
    range column in the Graph Modal's list rendering. They were absent, so the read
    side looked for properties the write side never wrote and every real edge
    reported ``startDate: null`` — the feature could not light up on any data.

    Attributes:
        relationship_id: The new relationship's id (edge id).
        tenant_id: Tenant identifier for multi-tenant isolation.
        source_id: Source entity id (edge tail).
        target_id: Target entity id (edge head).
        relationship_type: The relationship-type id = typed edge label.
        confidence: Optional confidence score for the link.
        created_by: Actor that created the relationship.
    """

    relationship_id: str = ""
    tenant_id: str = ""
    source_id: str = ""
    target_id: str = ""
    relationship_type: str = ""
    confidence: float | None = None
    start_date: str | None = None
    end_date: str | None = None
    created_by: str = ""
    #: The ONE provenance stamp (contract ``provenance``) recorded on the link.
    provenance: dict | None = None
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="RelationshipCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "relationship",
        "resource_id": "relationship_id",
        "actor_id": "created_by",
    }


@dataclass
class AssetRelationshipCreated:
    """Published when a typed asset→entity link is created.

    Consumed by the GraphSyncWorker's ALREADY-BUILT
    ``_handle_asset_relationship_created``, which MERGEs
    ``Asset -[relationship_type]-> Entity``. Field names match what that
    handler reads exactly: ``asset_id`` / ``entity_id`` (NOT source/target) /
    ``relationship_type`` / ``relationship_id`` / ``confidence`` (optional).

    Attributes:
        relationship_id: The new relationship's id (edge id).
        tenant_id: Tenant identifier for multi-tenant isolation.
        asset_id: The asset endpoint (edge tail).
        entity_id: The entity endpoint (edge head).
        relationship_type: Typed edge label (e.g. ``partOfEpisode``).
        confidence: Optional numeric confidence from edge metadata.
        created_by: Actor that created the link.
    """

    relationship_id: str = ""
    tenant_id: str = ""
    asset_id: str = ""
    entity_id: str = ""
    relationship_type: str = ""
    confidence: float | None = None
    created_by: str = ""
    #: The ONE provenance stamp (contract ``provenance``) recorded on the link.
    provenance: dict | None = None
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="AssetRelationshipCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "asset_link",
        "resource_id": "relationship_id",
        "actor_id": "created_by",
    }


@dataclass
class RelationshipUpdated:
    """Published when an existing open-identity link's description changes in place.

    Only a link whose metadata carries ``positionIdentity: "open"`` is ever updated
    in place: its id is keyed on ``startTime``,
    ``sourceAssetId`` and ``hourAssetId``, so a later write that moves ``endTime``
    or ``live`` addresses the same row. No counter moves. A replay with unchanged
    metadata writes nothing and emits nothing.

    Consumed by the GraphSyncWorker (re-MERGEs the edge by id with the new
    properties), the entity indexer (re-indexes the entity endpoints) and the
    read-plane projector (re-projects the link document). ``source_type`` is
    ``asset`` for an asset-sourced link, which the graph worker needs to match the
    right vertex label path.

    Attributes:
        relationship_id: The link's id (edge id); unchanged by the update.
        tenant_id: Tenant identifier for multi-tenant isolation.
        source_id: Source endpoint id (entity or asset).
        source_type: Source endpoint type (entity type slug, or ``asset``).
        target_id: Target entity id.
        target_type: Target entity type slug.
        relationship_type: The typed edge label.
        confidence: Optional numeric confidence from the new metadata.
        start_date / end_date: Calendar anchor from the new metadata, if any.
        start_time / end_time: Media-position anchor as written (``end_time`` is
            null while the link is open).
        live: The ``live`` flag from the new metadata, when present.
        updated_by: Actor that wrote the update.
    """

    relationship_id: str = ""
    tenant_id: str = ""
    source_id: str = ""
    source_type: str = ""
    target_id: str = ""
    target_type: str = ""
    relationship_type: str = ""
    confidence: float | None = None
    start_date: str | None = None
    end_date: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    live: bool | None = None
    updated_by: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="RelationshipUpdated", init=False)
    # Machine-written open live-link position moves (end_time / live flag)
    # during ingest — high-frequency pipeline fact, not a discrete user act.
    activity: ClassVar[None] = None


@dataclass
class RelationshipDeleted:
    """Published when a typed entity↔entity relationship is deleted.

    Consumed by the GraphSyncWorker (``_handle_relationship_deleted``), which
    DELETEs the edge by ``relationship_id`` + ``tenant_id``, and by the
    read-plane projection worker (``project_read_plane``), which removes the
    relationship / asset-link document.

    The edge fields are populated from the deleted forward
    (SoR) item at the emit site so projection consumers never have to read
    back a row that no longer exists. Additive with ``""`` defaults —
    graph_sync reads only ``relationship_id`` and is unaffected.

    Attributes:
        relationship_id: The deleted relationship's id (edge id).
        tenant_id: Tenant identifier for multi-tenant isolation.
        performed_by: Actor that performed the delete.
        source_id: Source endpoint id of the deleted edge (entity or asset).
        target_id: Target endpoint id of the deleted edge.
        relationship_type: The typed edge label (e.g. ``memberOf``).
        source_type: Source endpoint type (entity type slug, or ``asset``).
        target_type: Target endpoint type (entity type slug).
    """

    relationship_id: str = ""
    tenant_id: str = ""
    performed_by: str = ""
    source_id: str = ""
    target_id: str = ""
    relationship_type: str = ""
    source_type: str = ""
    target_type: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="RelationshipDeleted", init=False)
    # actor_type applies to worker emits (performed_by is "purge-worker" or the
    # depiction deriver); API deletes resolve the user from the request context.
    activity: ClassVar[dict] = {
        "action": "deleted",
        "resource_type": "relationship",
        "resource_id": "relationship_id",
        "actor_id": "performed_by",
        "actor_type": "service",
    }


@dataclass
class VoiceprintPurgeRequested:
    """A tenant's voiceprint switch left ``persistent``: delete what was stored.

    Internal to the entities domain (published by ``PUT /entities/settings/voiceprints``,
    consumed by the identity erasure worker), the same shape of handoff as
    ``FaceIndexErasureRequested``: an event rather than a direct invoke, so the API
    role holds no ``lambda:InvokeFunction`` and the job gets retry and a DLQ.
    """

    tenant_id: str = ""
    requested_by: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="VoiceprintPurgeRequested", init=False)
    # Tenant-wide purge of stored voiceprints; no per-resource id or label.
    activity: ClassVar[dict] = {
        "action": "purged",
        "resource_type": "voiceprint",
        "actor_id": "requested_by",
    }


@dataclass
class FacePurgeRequested:
    """A tenant's face switch left ``persistent``: delete what was stored (person-faces).

    Internal to the entities domain, the same handoff as :class:`VoiceprintPurgeRequested`:
    published by ``PUT /entities/settings/faces`` BEFORE the new value is stored, consumed
    by the identity erasure worker, which deletes the tenant's enrolled faces (vectors
    first, then rows and crops) and writes ``FACEPURGE#{requested_at}`` when done.
    """

    tenant_id: str = ""
    requested_by: str = ""
    requested_at: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="FacePurgeRequested", init=False)
    # Tenant-wide purge of enrolled faces; no per-resource id or label.
    activity: ClassVar[dict] = {
        "action": "purged",
        "resource_type": "face",
        "actor_id": "requested_by",
    }


@dataclass
class IdentityProposalOpened:
    """An identity proposal row was written: the Reviews service opens an item for it.

    Person-faces. Published by ``infra/proposal_outbox.publish_open`` after the
    proposal's conditional put. ``proposal_kind`` is one of the closed kinds
    (``voice.same_voice`` … ``evidence.conflict``); ``subjects`` (at most 4) and
    ``evidence`` (at most 24) are what the reviewer sees; ``context`` is the proposal's
    own evidence record (hour, assignment id, hour speaker, …). ``team_id`` is the
    tenant's ``identityReviewTeamId`` when set. The Reviews worker creates at most one
    item per ``(tenant, proposal_kind, proposal_id)``.
    """

    tenant_id: str = ""
    proposal_kind: str = ""
    proposal_id: str = ""
    subjects: list = field(default_factory=list)
    score: float | None = None
    evidence: list = field(default_factory=list)
    context: dict = field(default_factory=dict)
    created_at: str = ""
    team_id: str | None = None
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="IdentityProposalOpened", init=False)
    # System-generated review-coordination fact consumed by the Reviews worker
    # to open an item; not a user act.
    activity: ClassVar[None] = None


@dataclass
class IdentityProposalClosed:
    """An identity proposal was decided, expired, purged or its subject erased.

    The Reviews worker cancels the item if it is still open (``decided_elsewhere``,
    ``purged`` or ``subject_erased``); a no-op when the item is already decided.
    """

    tenant_id: str = ""
    proposal_kind: str = ""
    proposal_id: str = ""
    outcome: str = ""
    decided_by: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="IdentityProposalClosed", init=False)
    # Review-coordination relay that cancels the still-open Reviews item; the
    # reviewer's decision itself is recorded by the Reviews service.
    activity: ClassVar[None] = None


@dataclass
class IdentityProposalApplyFailed:
    """A reviewer's decision could not be applied (person-faces).

    ``reason`` is ``proposal_gone`` when the proposal row was deleted (the item is closed
    ``cancelled``), otherwise the refusal code of the safeguard (the item re-opens with
    ``apply_error``).
    """

    tenant_id: str = ""
    review_id: str = ""
    proposal_kind: str = ""
    proposal_id: str = ""
    reason: str = ""
    message: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="IdentityProposalApplyFailed", init=False)
    # A reviewer's decision silently not taking effect is exactly what an admin
    # needs surfaced; the event carries no actor field.
    activity: ClassVar[dict] = {
        "action": "failed",
        "resource_type": "identity_proposal",
        "resource_id": "proposal_id",
        "severity": "warning",
    }


@dataclass
class IdentityNameScanRequested:
    """A tenant admin asked for a one-off name-variant scan (person-faces).

    Consumed by the identity resolution worker through its resolution queue; the scan only
    proposes (it never merges).
    """

    tenant_id: str = ""
    entity_type_id: str = "person"
    requested_by: str = ""
    requested_at: str = ""
    source: str = field(default="media-lake.entities", init=False)
    detail_type: str = field(default="IdentityNameScanRequested", init=False)
    # One-off admin-triggered scan; the scan has no id or human label of its own.
    activity: ClassVar[dict] = {
        "action": "triggered",
        "resource_type": "identity_scan",
        "actor_id": "requested_by",
    }


def entity_updated(tenant_id: str, state: dict, updated_by: str) -> EntityUpdated:
    """``EntityUpdated`` for an entity's new ``CORE`` state (one spelling, every route)."""
    return EntityUpdated(
        entity_id=str(state.get("entity_id") or ""),
        tenant_id=tenant_id,
        name=state.get("name", ""),
        entity_type=state.get("entity_type_id", ""),
        aliases=list(state.get("aliases") or []),
        external_ids=[f"{key}:{value}" for key, value in (state.get("external_ids") or {}).items()],
        updated_by=updated_by,
    )


def patch_written_events(tenant_id: str, entity_id: str, created_by: str):
    """``events_for`` for a user metadata patch: one ``EntityMetadataUpdated`` per
    namespace that reached production; a candidate-held namespace emits nothing,
    because search projects production only."""

    def build(outcome: dict) -> list:
        if outcome.get("state") != "production":
            return []
        versioned = bool(outcome.get("versioned", True))
        return [
            make_metadata_event(
                "written",
                {
                    "tenant_id": tenant_id,
                    "scope": "entity",
                    "grain": "whole",
                    "resource_id": entity_id,
                    "namespace": outcome["namespace"],
                    "meta_version": outcome.get("version"),
                    "alias": "production" if versioned else None,
                    "compliance_status": outcome.get("compliance_status"),
                    "created_by": created_by,
                    "versioned": versioned,
                    "at": utc_iso(),
                },
            )
        ]

    return build


# ---------------------------------------------------------------------------
# Lifecycle -> projection rules
# ---------------------------------------------------------------------------

#: What a projection should hold for an entity, derived from its ``CORE`` row.
PROJECTION_LIVE = "live"  # full documents, embedding, graph vertex
PROJECTION_TRASHED = "trashed"  # minimal search document only
PROJECTION_GONE = "gone"  # nothing: purging, purged, or never existed

_STATUS_DELETED = "deleted"
_STATUS_PURGING = "purging"


def projection_state(core: dict | None) -> str:
    """What every projection of an entity should hold, from its authoritative row.

    One rule for every consumer, so they cannot disagree:

    - ``CORE`` absent (purged, or never written): :data:`PROJECTION_GONE`.
    - ``status == "purging"``: :data:`PROJECTION_GONE`. A purge is irreversible and
      the projections are being removed; a late event must not rebuild them.
    - ``status == "deleted"`` (Trash): :data:`PROJECTION_TRASHED`. Search keeps a
      minimal document so Trash can be listed and searched; the embedding vector,
      graph vertex and full document are not kept.
    - otherwise: :data:`PROJECTION_LIVE`.

    Consumers act on this, never on the event name, so a late or reordered event
    (an ``EntityUpdated`` arriving after the purge claimed the entity) converges on
    the current state instead of recreating a removed projection.
    """
    if not core:
        return PROJECTION_GONE
    status = core.get("status")
    if status == _STATUS_PURGING:
        return PROJECTION_GONE
    if status == _STATUS_DELETED:
        return PROJECTION_TRASHED
    return PROJECTION_LIVE
