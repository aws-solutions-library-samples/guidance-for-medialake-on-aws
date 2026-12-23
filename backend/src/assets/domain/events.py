"""Asset domain events — pure Python, no AWS imports.

The Asset Service EMITS events; it does NOT write Neptune (the Entity Service is
the sole graph projector). Event detail is snake_case; the envelope
(event_id / timestamp / tenant_id / correlation_id / performed_by) is injected
by shared_utilities.events.publish_event.

Segment events (timeline-metadata-model): there is no per-segment lifecycle
family. The commit unit is a NAMESPACE VERSION, so the segment plane emits the
canonical metadata events built by :func:`make_metadata_event` — ``written`` at
commit and ``alias_moved`` on promote/rollback, both ``grain="segment"`` and
identifiers-only. A version's thousands of rows cannot ride an event (and a
segments array would blow EventBridge's 256KB detail cap), so a projector
re-reads the lane at the published version from the source of truth — the same
``AssetMetadataUpdated`` → reindex-worker pattern the asset-whole plane uses.
"""

from __future__ import annotations

from dataclasses import dataclass, field, make_dataclass
from typing import ClassVar

from shared_utilities.event_constants import EventSources, EventTypes

_SOURCE = EventSources.ASSETS

# ---------------------------------------------------------------------------
# Metadata versioning — contract-shaped event factory
# ---------------------------------------------------------------------------

#: detail-type per event kind emitted by the MetaVersion write path.
#: Sourced from the canonical shared registry — the metadata-versioning
#: family standardizes on ``MetadataAliasUpdated`` for alias moves.
_METADATA_EVENT_TYPES = {
    "written": EventTypes.ASSET_METADATA_UPDATED,
    "alias_moved": EventTypes.METADATA_ALIAS_UPDATED,
    # Erasure redaction — its own detail type rather than a
    # "written" event, because a redaction is not a new version and a consumer that
    # reindexes on writes must not treat it as one.
    "redacted": EventTypes.SEGMENTS_REDACTED,
}


#: Sentinel: emit this key as an explicit JSON ``null`` instead of dropping it.
#:
#: ``make_metadata_event`` drops ``None`` so the author ``oneOf`` holds by key presence.
#: A field whose contract REQUIRES the key and allows ``null`` (``from_version`` on the
#: first alias set) passes this instead, and lands as a real ``null``. A bare ``object()``
#: rather than a class so the event-class inventory this module is documented from does
#: not list it as an event.
KEEP_NULL: object = object()


def make_metadata_event(kind: str, detail: dict):
    """Build a contract-conformant metadata-versioning event dataclass.

    ``kind`` is ``"written"`` (→ ``AssetMetadataUpdated``), ``"alias_moved"``
    (→ ``MetadataAliasUpdated``) or ``"redacted"`` (→ ``SegmentsRedacted``).
    ``None``-valued fields are DROPPED — the
    contracts require ``created_by_run_id`` XOR ``created_by`` by key
    *presence*, so a ``null`` key would violate the ``oneOf``. A field that must be
    present AND null passes :data:`KEEP_NULL`.

    The returned instance is a ``@dataclass`` with ``source``/``detail_type``
    attributes, publishable via ``shared_utilities.events.publish_event``.
    """
    detail_type = _METADATA_EVENT_TYPES[kind]
    clean = {k: (None if v is KEEP_NULL else v) for k, v in detail.items() if v is not None}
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
# Registration / representation / component lineage feeders
# ---------------------------------------------------------------------------


@dataclass
class AssetCreated:
    """A new asset (logical content identity) was minted. Carries the provenance origin.

    ``produced_by`` is what makes a NET-NEW asset attributable to the run that
    registered it. Without it a consumer can only ever attribute *representations*
    to a run, so "this pipeline created this asset" — a different fact from "this
    pipeline added a proxy to an existing asset" — had no carrier at all.
    """

    asset_id: str = ""
    tenant_id: str = ""
    asset_type: str = ""
    title: str = ""
    status: str = "active"
    origin: str = ""
    representation_id: str = ""
    #: The first version of that representation.
    version_id: str = ""
    compliance_status: str = "unvalidated"
    created_by: str = ""
    produced_by: dict = field(default_factory=dict)
    # Upload correlation (Upload Service v2, ADDITIVE): the medialake-upload-
    # session object tag carried through registration. Lets the uploads domain
    # map "asset appeared" back to the originating upload session (and from
    # there to the uploader's notification + pending portal/collection
    # metadata) without a per-event asset fetch. Empty for non-upload intake.
    upload_session_id: str = ""
    #: Set by a registration that opted out of pipeline triggers
    #: (``RegisterAssetRequest.suppress_triggers``). Trigger workers ack the
    #: event without starting an execution; every other consumer ignores it.
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "asset",
        "resource_id": "asset_id",
        "resource_label": "title",
        "actor_id": "created_by",
    }


@dataclass
class AssetUpdated:
    """The asset's title changed after creation, or its source facts changed.

    The carrier the graph and read-plane projections refresh from. Its consumers
    existed before it did: the entities graph-sync worker has always routed
    ``AssetUpdated`` to a MERGE handler, but nothing emitted the event, so an
    asset renamed after ingest kept its ingest-time title on the Neptune vertex
    forever. Distinct from :class:`AssetMetadataUpdated`, which announces the
    *metadata plane* (namespaced field writes) — this is the asset-core identity
    a projection displays.

    ``title`` is always the asset's current title (not just when it changed),
    so a consumer can MERGE the display name without a read-back. ``updated_fields``
    names what changed: ``["title"]``, or ``["source_facts"]`` for the facts a copying
    connector reports (``domain.source_facts``), which only reindexes the asset.
    """

    asset_id: str = ""
    tenant_id: str = ""
    title: str = ""
    updated_fields: list = field(default_factory=list)
    updated_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.ASSET_UPDATED, init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "asset",
        "resource_id": "asset_id",
        "resource_label": "title",
        "actor_id": "updated_by",
    }


@dataclass
class AssetSourceRenditionsChanged:
    """A watched source's renditions snapshot changed, or a derived asset's own store
    Source was attached as its rendition.

    Published by the renditions route after a changing write (never on ``changed:
    false``) and by the derived-source attach, which publishes only this event so no
    representation trigger starts a pipeline. The five lists name representation ids
    (at most 32 each); no provider facts ride on it. ``provider`` is the empty string
    for an attach, which the contract admits because ``publish_event`` serialises every
    field.
    Contract: ``contracts/events/asset-source-renditions-changed.schema.json``.
    """

    asset_id: str = ""
    tenant_id: str = ""
    connector_id: str = ""
    source_ref: str = ""
    provider: str = ""
    observed_at: str = ""
    revision: int = 0
    representation_count: int = 0
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    restored: list[str] = field(default_factory=list)
    purged: list[str] = field(default_factory=list)
    playing_external_id: str | None = None
    previous_playing_external_id: str | None = None
    identity_representation_id: str = ""
    retired_representation_id: str | None = None
    #: Set when the attach rides a registration that opted out of pipeline triggers
    #: (``RegisterAssetRequest.suppress_triggers``); trigger workers ack the event
    #: without starting an execution, every other consumer ignores it.
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.ASSET_SOURCE_RENDITIONS_CHANGED, init=False)
    activity: ClassVar[None] = (
        None  # connector-observed renditions snapshot fact, not a user action
    )


@dataclass
class AssetMediaTimelineChanged:
    """A live-source asset's media timeline appeared, stalled, resumed, completed or
    reopened.

    Published only on those transitions, never on a head advance (a connector reports
    about once a minute per source): it is what re-projects the asset into search, whose
    document carries the timeline's open / complete state for the grid's Live badge (a
    stall re-projects nothing). ``state`` is ``open``, ``stalled`` or ``complete``;
    ``previous_state`` is what was announced before, ``None`` on a timeline's first write.
    Contract: ``contracts/events/asset-media-timeline-changed.schema.json``.
    """

    asset_id: str = ""
    tenant_id: str = ""
    connector_id: str = ""
    state: str = ""
    previous_state: str | None = None
    #: The timeline's bounds at this announcement: ns decimal strings, ``end`` ``None``
    #: while open or stalled.
    start: str = ""
    end: str | None = None
    #: The source this asset was derived from (``domain.derivation``), else empty. A
    #: once-per-derived-asset consumer (the pass that runs when a cut is complete)
    #: filters on ``derived: true`` and ``state: complete``.
    source_asset_id: str = ""
    derived: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.ASSET_MEDIA_TIMELINE_CHANGED, init=False)
    activity: ClassVar[None] = None  # connector-observed live-timeline relay for search projection


@dataclass
class RepresentationRegistered:
    """A usable variant (master / proxy / derivative / package) was registered.

    ``components`` carries each essence unit as ``{component_id, kind, format}``
    rather than a bare id list. The ids alone cannot label anything — a consumer
    holding only ``comp-9f2a1c`` has to re-read the asset tree to learn it is the
    video track — and every field here is already in scope at the registration
    call site, so carrying them costs nothing.
    """

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    purposes: list = field(default_factory=list)
    structure: str = ""
    #: The representation's current version.
    version_id: str = ""
    size_bytes: int | None = None
    derived_from: dict | None = None
    produced_by: dict = field(default_factory=dict)
    #: The model invocation that MADE this, when object tags name one.
    #:
    #: Separate from ``produced_by`` rather than replacing it: for a saved
    #: generation ``produced_by`` is the connector run that registered the object,
    #: which is true, and the model that generated it is a different fact. Carrying
    #: both lets the lineage projector name the model without lying about who
    #: registered it.
    generated_by: dict | None = None
    #: The ONE provenance stamp (contract ``provenance``) the owner recorded on the
    #: representation: actor, verified writer run, generation contributions and
    #: what it was derived from.
    provenance: dict | None = None
    components: list = field(default_factory=list)
    origin: str = ""
    #: Set by a registration that opted out of pipeline triggers
    #: (``RegisterAssetRequest.suppress_triggers``). Trigger workers ack the
    #: event without starting an execution; every other consumer ignores it.
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="RepresentationRegistered", init=False)
    activity: ClassVar[dict] = {
        "action": "registered",
        "resource_type": "representation",
        "resource_id": "representation_id",
    }


@dataclass
class ComponentLocationAdded:
    """A physical Location was added to a Component (initial registration or replica)."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    component_id: str = ""
    location_id: str = ""
    #: The Location's storage root and key (what callers address it by)…
    root_id: str = ""
    key: str = ""
    #: … and the provider address derived from the root.
    provider: str = "s3"
    uri: str = ""
    storage_class: str = "STANDARD"
    content_hash: str = ""
    origin: str = ""
    #: Set by a registration that opted out of pipeline triggers
    #: (``RegisterAssetRequest.suppress_triggers``). Trigger workers ack the
    #: event without starting an execution; every other consumer ignores it.
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ComponentLocationAdded", init=False)
    activity: ClassVar[None] = (
        None  # per-object storage-location bookkeeping; RepresentationRegistered is the user-visible fact
    )


@dataclass
class RepresentationRemoved:
    """One representation was deleted for good: its catalog rows are gone and its managed
    files are deleted shortly after by the trash purge worker. Nothing restores it.

    ``rev`` is the asset's revision after the removal. Search rebuilds the asset's
    document from the tree, so the representation drops out of it.
    """

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    purposes: list = field(default_factory=list)
    removed_by: str = ""
    reason: str = ""
    rev: int = 0
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.REPRESENTATION_REMOVED, init=False)
    activity: ClassVar[dict] = {
        "action": "removed",
        "resource_type": "representation",
        "resource_id": "representation_id",
        "actor_id": "removed_by",
    }


@dataclass
class ComponentRemoved:
    """A Component was removed from a Representation."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    component_id: str = ""
    removed_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ComponentRemoved", init=False)
    activity: ClassVar[dict] = {
        "action": "removed",
        "resource_type": "component",
        "resource_id": "component_id",
        "actor_id": "removed_by",
    }


@dataclass
class RepresentationReclassified:
    """A Representation's purposes changed (e.g. source_original promoted to +original)."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    added_purposes: list = field(default_factory=list)
    removed_purposes: list = field(default_factory=list)
    purposes: list = field(default_factory=list)
    technical_changed: bool = False
    #: The representation's current version.
    version_id: str = ""
    produced_by: dict = field(default_factory=dict)
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="RepresentationReclassified", init=False)
    activity: ClassVar[dict] = {
        "action": "reclassified",
        "resource_type": "representation",
        "resource_id": "representation_id",
    }


@dataclass
class RepresentationReaffirmed:
    """A registration that changed nothing: same identity, same bytes.

    Every pipeline re-run re-registers what it produced, and until this event
    existed an unchanged re-registration published ``RepresentationRegistered`` —
    telling every subscriber a representation had APPEARED when nothing had
    changed. A pipeline triggered on ``RepresentationRegistered`` therefore re-ran
    on every upstream re-run of an identical proxy, and a producer/consumer pair
    that re-registered the same purpose could fan out indefinitely.

    Consumers that care about *appearance* (triggers) ignore this. Consumers that
    care about *attribution* (which run touched which representation) keep
    listening: the run did register it, even if the catalog did not move.
    """

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    purposes: list = field(default_factory=list)
    structure: str = ""
    #: The representation's current version.
    version_id: str = ""
    size_bytes: int | None = None
    components: list = field(default_factory=list)
    produced_by: dict = field(default_factory=dict)
    origin: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="RepresentationReaffirmed", init=False)
    activity: ClassVar[None] = (
        None  # no-op re-registration attribution fact; nothing changed for a user
    )


@dataclass
class RepresentationSuperseded:
    """A Representation got a new version (bytes changed, or explicit version snapshot).

    ``purposes``/``structure``/``components`` are repeated here rather than left
    for the consumer to look up. This is the "run -> Proxy v4" event: it is
    precisely the case where a downstream reader needs to LABEL the artifact, and
    an event that says only ``rep-8f3a v4`` forces every consumer to re-read the
    asset tree to render one chip.
    """

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    #: The new current version and the one it replaced.
    version_id: str = ""
    previous_version_id: str = ""
    content_hash: str = ""
    changelog: str = ""
    origin: str = ""
    created_by: str = ""
    # Classification of the rep this version belongs to, carried so a consumer can
    # name the artifact without a second read.
    purposes: list = field(default_factory=list)
    structure: str = ""
    components: list = field(default_factory=list)
    size_bytes: int | None = None
    # Run provenance of the new version: lets the pipelines
    # produced-asset consumer attribute "run -> Proxy v4". Empty for manual paths.
    produced_by: dict = field(default_factory=dict)
    #: Set by a registration that opted out of pipeline triggers
    #: (``RegisterAssetRequest.suppress_triggers``). Trigger workers ack the
    #: event without starting an execution; every other consumer ignores it.
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="RepresentationSuperseded", init=False)
    activity: ClassVar[dict] = {
        "action": "superseded",
        "resource_type": "representation",
        "resource_id": "representation_id",
        "actor_id": "created_by",
    }


@dataclass
class RepresentationVersionPruned:
    """A representation version's history row was removed or lost its bytes.

    ``reason``: ``retention`` (the version fell outside the connector's retention
    limit and its row was deleted), ``s3_removed`` (S3 permanently removed the object
    version; the row stays, ``restorable`` false) or ``source_pruned`` (a derived
    version whose source version was pruned)..
    """

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    #: The catalog version ids removed or marked.
    versions: list = field(default_factory=list)
    reason: str = ""
    object_version_id: str = ""
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="RepresentationVersionPruned", init=False)
    activity: ClassVar[dict] = {
        "action": "pruned",
        "resource_type": "representation",
        "resource_id": "representation_id",
    }


@dataclass
class EffectiveStorageClassChanged:
    """A per-Location storage change recomputed the rep and/or asset rollup."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str | None = None
    asset_effective_storage_class: str = ""
    asset_effective_storage_status: str = ""
    representation_effective_storage_class: str | None = None
    triggering_location_id: str = ""
    #: Set by a registration that opted out of pipeline triggers
    #: (``RegisterAssetRequest.suppress_triggers``). Trigger workers ack the
    #: event without starting an execution; every other consumer ignores it.
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="EffectiveStorageClassChanged", init=False)
    activity: ClassVar[None] = None  # derived storage rollup recompute, projection internal


# ---------------------------------------------------------------------------
# Storage tiering
# ---------------------------------------------------------------------------


@dataclass
class StorageTierRequested:
    """A placement request was accepted: the representation's bytes will move class."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    request_id: str = ""
    connector_id: str = ""
    from_storage_class: str = ""
    target_storage_class: str = ""
    #: ``colder`` (tag + lifecycle rule) or ``warmer`` (restore-then-copy).
    direction: str = ""
    requested_by: str = ""
    bulk_id: str | None = None
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.STORAGE_TIER_REQUESTED, init=False)
    activity: ClassVar[dict] = {
        "action": "tier_change_requested",
        "resource_type": "representation",
        "resource_id": "representation_id",
        "actor_id": "requested_by",
    }


@dataclass
class StorageTierChanged:
    """A placement request completed: every current Location reports the target class."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    request_id: str = ""
    from_storage_class: str = ""
    storage_class: str = ""
    storage_tier: str = ""
    requested_by: str = ""
    bulk_id: str | None = None
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.STORAGE_TIER_CHANGED, init=False)
    activity: ClassVar[dict] = {
        "action": "tier_changed",
        "resource_type": "representation",
        "resource_id": "representation_id",
        "actor_id": "requested_by",
    }


@dataclass
class StorageTierRequestFailed:
    """A placement or retrieval request failed in the connector Worker (S3 error code)."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    request_id: str = ""
    kind: str = ""
    error: str = ""
    requested_by: str = ""
    bulk_id: str | None = None
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.STORAGE_TIER_REQUEST_FAILED, init=False)
    activity: ClassVar[dict] = {
        "action": "tier_change_failed",
        "resource_type": "representation",
        "resource_id": "representation_id",
        "severity": "warning",
        "actor_id": "requested_by",
    }


@dataclass
class StorageTierBulkCompleted:
    """Every item of a bulk placement reached a terminal outcome."""

    #: One group per bulk: the per-item StorageTierChanged events are grouped by their
    #: representation, and this summary follows the bulk's own id.
    event_group_by: ClassVar[str | None] = "bulk_id"

    tenant_id: str = ""
    bulk_id: str = ""
    target_storage_class: str = ""
    total: int = 0
    completed: int = 0
    already_in_class: int = 0
    refused: int = 0
    failed: int = 0
    stalled: int = 0
    requested_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.STORAGE_TIER_BULK_COMPLETED, init=False)
    activity: ClassVar[dict] = {
        "action": "completed",
        "resource_type": "storage_tier_bulk",
        "resource_id": "bulk_id",
        "actor_id": "requested_by",
    }


@dataclass
class ArchiveRetrievalStarted:
    """A retrieval was accepted: offline bytes are being made readable."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    request_id: str = ""
    connector_id: str = ""
    storage_class: str = ""
    retrieval_tier: str = ""
    days: int | None = None
    requested_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.ARCHIVE_RETRIEVAL_STARTED, init=False)
    activity: ClassVar[dict] = {
        "action": "retrieval_started",
        "resource_type": "representation",
        "resource_id": "representation_id",
        "actor_id": "requested_by",
    }


@dataclass
class ArchiveRetrievalCompleted:
    """A retrieval completed: the representation is readable until ``restore_expiry``."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    request_id: str = ""
    storage_class: str = ""
    restore_expiry: str | None = None
    requested_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.ARCHIVE_RETRIEVAL_COMPLETED, init=False)
    activity: ClassVar[dict] = {
        "action": "retrieval_completed",
        "resource_type": "representation",
        "resource_id": "representation_id",
        "actor_id": "requested_by",
    }


@dataclass
class ArchiveRetrievalExpired:
    """A retrieved copy expired: the representation is offline again."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    request_id: str = ""
    storage_class: str = ""
    requested_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.ARCHIVE_RETRIEVAL_EXPIRED, init=False)
    activity: ClassVar[dict] = {
        # No actor: expiry is S3's doing; requested_by is the original requester, not who expired it.
        "action": "retrieval_expired",
        "resource_type": "representation",
        "resource_id": "representation_id",
    }


@dataclass
class AssetFileDeleteMarkerCreated:
    """A Location was marked deleted (S3 delete marker)."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    component_id: str = ""
    location_id: str = ""
    can_restore: bool = True
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetFileDeleteMarkerCreated", init=False)
    activity: ClassVar[None] = (
        None  # storage-plane observation; the user-visible consequence is AssetMovedToTrash
    )


# ---------------------------------------------------------------------------
# Review / dedup
# ---------------------------------------------------------------------------


@dataclass
class DuplicateReviewRequired:
    """A dedup ``link_and_review`` match minted a new Asset + DUPLICATE_OF; needs a human gate."""

    asset_id: str = ""
    tenant_id: str = ""
    duplicate_of: str = ""
    content_hash: str = ""
    candidate_uri: str = ""
    connector_id: str = ""
    dedup_strategy: str = "link_and_review"
    #: Set by a registration that opted out of pipeline triggers
    #: (``RegisterAssetRequest.suppress_triggers``). Trigger workers ack the
    #: event without starting an execution; every other consumer ignores it.
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="DuplicateReviewRequired", init=False)
    activity: ClassVar[dict] = {
        "action": "flagged",
        "resource_type": "asset",
        "resource_id": "asset_id",
    }


@dataclass
class ObjectIngested:
    """The deferred connector-ingest announcement for a PROMOTED duplicate.

    When a ``link_and_review`` match quarantines an object, the connector
    suppresses its ``ObjectIngested`` — nothing entered the catalog, and an
    asset-less event would only fan out guaranteed-failure pipeline executions
    (``NodePermanentError: Missing or unresolved asset_id``). A human promotion
    (``confirm_link`` / ``keep_independent``) is the moment the object DOES enter
    the catalog, so the resolution route releases the announcement here — same
    source (``media-lake.connectors``) + detail shape the connector emits, so
    the existing pipeline EventBridge triggers (``build_connector_ingest_pattern``:
    tenant_id / connector_id / asset_type / asset_sub_type) match unchanged and
    the promoted asset finally gets its default pipeline run (proxies etc.).

    Not emitted for ``within_connector_merge`` (the canonical's content was
    already processed; the merge only adds a Location) or ``discard``.
    """

    asset_id: str = ""
    tenant_id: str = ""
    connector_id: str = ""
    asset_type: str = ""
    asset_sub_type: str = ""
    mime_type: str = ""
    size: int | None = None
    storage_location: dict = field(default_factory=dict)
    #: Promotion provenance — distinguishes this deferred announcement from a
    #: live connector emit (which carries the connector's DEPLOYED_VERSION here).
    ingest_origin: str = "duplicate_review_promotion"
    source: str = field(default=EventSources.CONNECTORS, init=False)
    detail_type: str = field(default=EventTypes.OBJECT_INGESTED, init=False)
    activity: ClassVar[None] = (
        None  # deferred machine-to-machine connector-ingest relay for pipeline triggers
    )


@dataclass
class DuplicateReviewResolved:
    """A human resolved a duplicate-review candidate (audited: actor, reason, before/after).

    The audit domain indexes this event (actor=``resolved_by``, ``reason``, ``resolution``,
    ``previous_status``→``new_status``, ``resulting_asset_id``) for the resolution audit trail.
    """

    tenant_id: str = ""
    candidate_id: str = ""
    resolution: str = ""  # confirm_link|keep_independent|within_connector_merge|discard
    scope: str = ""
    canonical_asset_id: str = ""
    resulting_asset_id: str = ""
    previous_status: str = "pending"
    new_status: str = ""  # resolved|discarded
    reason: str = ""
    resolved_by: str = ""
    connector_id: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="DuplicateReviewResolved", init=False)
    activity: ClassVar[dict] = {
        "action": "resolved",
        "resource_type": "duplicate_review",
        "resource_id": "candidate_id",
        "actor_id": "resolved_by",
    }


@dataclass
class DerivativeReviewRequired:
    """A derivative needs human review before acceptance."""

    asset_id: str = ""
    tenant_id: str = ""
    representation_id: str = ""
    derived_from: dict = field(default_factory=dict)
    reason: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="DerivativeReviewRequired", init=False)
    activity: ClassVar[dict] = {
        "action": "flagged",
        "resource_type": "representation",
        "resource_id": "representation_id",
    }


# ---------------------------------------------------------------------------
# Metadata / schema / relationships / status
# ---------------------------------------------------------------------------


@dataclass
class AssetMetadataUpdated:
    """Asset metadata was edited (in-process validated)."""

    asset_id: str = ""
    tenant_id: str = ""
    updated_fields: list = field(default_factory=list)
    compliance_status: str = "unvalidated"
    updated_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.ASSET_METADATA_UPDATED, init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "asset_metadata",
        "resource_id": "asset_id",
        "actor_id": "updated_by",
    }


@dataclass
class AssetReclassified:
    """An asset's ``asset_type`` (closed mediaType) was corrected after ingest.

    Ingest classification is a best guess from magic bytes and the file extension,
    so it can land on ``other`` for an extensionless or mislabelled object. This
    event records a later correction — typically from a pipeline that rendered the
    asset and judged what it actually is.

    It exists mainly so the read model reprojects: ``asset_type`` is a search
    filter and facet, so a DynamoDB-only update would leave OpenSearch stale.
    """

    asset_id: str = ""
    tenant_id: str = ""
    before: str = ""
    after: str = ""
    reason: str = ""
    confidence: float | None = None
    reclassified_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.ASSET_RECLASSIFIED, init=False)
    activity: ClassVar[dict] = {
        "action": "reclassified",
        "resource_type": "asset",
        "resource_id": "asset_id",
        "actor_id": "reclassified_by",
    }


# (SegmentCreated/Updated/Deleted/Superseded, SegmentBatchApplied and
# SegmentLayerRestored deleted - timeline-metadata-model: the segment plane
# emits the canonical metadata event family (make_metadata_event) with
# grain=segment at commit/repoint; per-row lifecycle events had no purpose
# once rows became immutable and version-keyed.)


@dataclass
class MetadataAliasUpdated:
    """A metadata-versioning alias moved (promote/rollback).

    The MV plan's root event family, carried per-scope: Asset fills
    ``scope="asset"`` / ``grain="whole"``. ``from_version`` is the prior alias
    target (None when the namespace had no production yet — candidate-born).
    """

    asset_id: str = ""
    tenant_id: str = ""
    namespace: str = ""
    alias: str = "production"
    from_version: int | None = None
    to_version: int = 0
    action: str = ""  # promote | rollback
    scope: str = "asset"
    grain: str = "whole"
    performed_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.METADATA_ALIAS_UPDATED, init=False)
    activity: ClassVar[dict] = {
        # Static verb: the event's own ``action`` field (promote|rollback) cannot be referenced.
        "action": "alias_moved",
        "resource_type": "asset_metadata",
        "resource_id": "asset_id",
        "actor_id": "performed_by",
    }


@dataclass
class AssetSchemaApplied:
    """A schema was applied to an asset (pinned schema_id + MAJOR)."""

    asset_id: str = ""
    tenant_id: str = ""
    schema_id: str = ""
    major: int = 1
    namespace: str = ""
    applied_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetSchemaApplied", init=False)
    activity: ClassVar[dict] = {
        "action": "schema_applied",
        "resource_type": "asset",
        "resource_id": "asset_id",
        "actor_id": "applied_by",
    }


@dataclass
class AssetRelationshipAdded:
    """A cross-asset relationship edge was created."""

    source_asset_id: str = ""
    tenant_id: str = ""
    target_asset_id: str = ""
    type: str = ""
    #: The minted edge identity, carried so a consumer can key on the SAME edge the
    #: API returned. Without it a graph projection would have to key on
    #: ``(source, target, type)``, which does not identify one edge for a
    #: ``multi_instance`` type — several DERIVED_FROM edges legitimately run to one
    #: source, and they would collapse into a single vertex-to-vertex line.
    relationship_id: str = ""
    metadata: dict = field(default_factory=dict)
    created_by: str = ""
    #: Registration opted out of pipeline triggers (a derived asset's edge, written by
    #: ``POST /assets``; see ``RegisterAssetRequest.suppress_triggers``).
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetRelationshipAdded", init=False)
    activity: ClassVar[dict] = {
        "action": "added",
        "resource_type": "asset_relationship",
        "resource_id": "relationship_id",
        "actor_id": "created_by",
    }


@dataclass
class AssetRelationshipRemoved:
    """A cross-asset relationship edge was removed."""

    source_asset_id: str = ""
    tenant_id: str = ""
    target_asset_id: str = ""
    type: str = ""
    #: Which edge was removed. The route resolves exactly one and refuses an
    #: ambiguous delete, so this is always the single edge that went away.
    relationship_id: str = ""
    removed_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetRelationshipRemoved", init=False)
    activity: ClassVar[dict] = {
        "action": "removed",
        "resource_type": "asset_relationship",
        "resource_id": "relationship_id",
        "actor_id": "removed_by",
    }


@dataclass
class AssetStatusChanged:
    """An asset's lifecycle status changed."""

    asset_id: str = ""
    tenant_id: str = ""
    before: str = ""
    after: str = ""
    reason: str = ""
    changed_by: str = ""
    #: The asset's command revision after this change; consumers keep the newest.
    rev: int = 0
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetStatusChanged", init=False)
    activity: ClassVar[dict] = {
        "action": "status_changed",
        "resource_type": "asset",
        "resource_id": "asset_id",
        "actor_id": "changed_by",
    }


@dataclass
class AssetThumbnailCropChanged:
    """The asset's thumbnail crop rect was set or cleared.

    A presentation-attribute change that triggers thumbnail-ladder
    regeneration through a pipeline (EventBridge trigger → the thumbnail-ladder
    producer, ``image-proxy``, with a future ``thumbnail_crop`` input) — NOT a
    version event.
    ``thumbnail_crop`` is the master-px rect dict or ``None`` when cleared;
    ``crop_revision`` is the key segment new thumbnails will be addressed
    under (A-6 — 'auto' when cleared).
    """

    asset_id: str = ""
    tenant_id: str = ""
    thumbnail_crop: dict | None = None
    crop_revision: str = "auto"
    performed_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default=EventTypes.ASSET_THUMBNAIL_CROP_CHANGED, init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "asset_thumbnail",
        "resource_id": "asset_id",
        "actor_id": "performed_by",
    }


@dataclass
class AssetEditionCreated:
    """An optional asset edition (pin-set of representation versions) was cut."""

    asset_id: str = ""
    tenant_id: str = ""
    edition_number: int = 0
    label: str = ""
    representation_versions: dict = field(default_factory=dict)
    created_by: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetEditionCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "asset_edition",
        "resource_id": "asset_id",
        "resource_label": "label",
        "actor_id": "created_by",
    }


# ---------------------------------------------------------------------------
# Lifecycle (trash / purge / orphan)
# ---------------------------------------------------------------------------


@dataclass
class AssetMovedToTrash:
    """An asset was soft-deleted to trash."""

    asset_id: str = ""
    tenant_id: str = ""
    previous_status: str = ""
    scheduled_purge_at: str = ""
    deleted_by: str = ""
    #: ``user``, ``source_deleted`` or ``source_delete_marker``.
    cause: str = ""
    rev: int = 0
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetMovedToTrash", init=False)
    activity: ClassVar[dict] = {
        "action": "trashed",
        "resource_type": "asset",
        "resource_id": "asset_id",
        "actor_id": "deleted_by",
    }


@dataclass
class AssetRestoredFromTrash:
    """An asset was restored from trash."""

    asset_id: str = ""
    tenant_id: str = ""
    restored_status: str = ""
    restored_by: str = ""
    rev: int = 0
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetRestoredFromTrash", init=False)
    activity: ClassVar[dict] = {
        "action": "restored",
        "resource_type": "asset",
        "resource_id": "asset_id",
        "actor_id": "restored_by",
    }


@dataclass
class AssetHoldPlaced:
    """A named hold was placed on an asset; a held asset is never purged.

    The hold's reason and reference are deliberately not carried.
    """

    asset_id: str = ""
    tenant_id: str = ""
    hold_id: str = ""
    kind: str = ""
    placed_by: str = ""
    rev: int = 0
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetHoldPlaced", init=False)
    activity: ClassVar[dict] = {
        "action": "hold_placed",
        "resource_type": "asset",
        "resource_id": "asset_id",
        "actor_id": "placed_by",
    }


@dataclass
class AssetHoldReleased:
    """A named hold was released."""

    asset_id: str = ""
    tenant_id: str = ""
    hold_id: str = ""
    kind: str = ""
    released_by: str = ""
    rev: int = 0
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetHoldReleased", init=False)
    activity: ClassVar[dict] = {
        "action": "hold_released",
        "resource_type": "asset",
        "resource_id": "asset_id",
        "actor_id": "released_by",
    }


@dataclass
class AssetPermanentlyDeleted:
    """An asset was permanently purged (manual or automatic).

    ``connector_id``, ``connector_type`` and ``source_asset_id`` are what the purged
    core said, because nothing can read the asset afterwards: a pipeline that created
    something in a connector's store for a derived asset (``source_asset_id`` set)
    cleans it up from them, and filters on ``connector_type`` so one pipeline serves
    every connector of a type. Each is empty when the asset had none.
    """

    asset_id: str = ""
    tenant_id: str = ""
    purge_type: str = "automatic"
    rows_purged: int = 0
    connector_id: str = ""
    connector_type: str = ""
    source_asset_id: str = ""
    #: ``purge_type == "merged"``: the asset this one was merged into (link-as-version).
    merged_into: str = ""
    #: Set by a registration that opted out of pipeline triggers.
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetPermanentlyDeleted", init=False)
    activity: ClassVar[dict] = {
        # No actor field: the purge is TTL-driven ("automatic") or a route whose
        # principal rides the request context ("manual").
        "action": "purged",
        "resource_type": "asset",
        "resource_id": "asset_id",
    }


@dataclass
class AssetOrphaned:
    """An asset was orphaned because its source connector was deleted."""

    asset_id: str = ""
    tenant_id: str = ""
    former_connector_id: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetOrphaned", init=False)
    activity: ClassVar[dict] = {
        "action": "orphaned",
        "resource_type": "asset",
        "resource_id": "asset_id",
    }


@dataclass
class AssetAdopted:
    """A deleted connector's source asset moved to the connector that registered it again.

    The counterpart of :class:`AssetOrphaned` for sources: deleting a live-source
    connector and adding one for the same store brings its assets back under the new
    connector. Re-projects the asset (its search document carries the connector).
    ``suppress_triggers`` is always set by the registration that adopts (a source has no
    object a pipeline could read).
    """

    asset_id: str = ""
    tenant_id: str = ""
    connector_id: str = ""
    former_connector_id: str = ""
    suppress_triggers: bool = False
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AssetAdopted", init=False)
    activity: ClassVar[dict] = {
        "action": "adopted",
        "resource_type": "asset",
        "resource_id": "asset_id",
    }


@dataclass
class EmbeddingSetReady:
    """An EmbeddingSet's single readiness transition landed.

    Emitted by the finalize path AFTER the conditional readiness write
    succeeds — never on the duplicate/no-op path, so one set produces at most
    one readiness announcement. Identifiers and provenance only: vector
    materialization belongs to the indexes domain, and vectors never ride an
    event.

    ``status`` is ``ready`` or ``failed`` — a finalize that cannot account
    for every expected chunk records (and announces) ``failed`` honestly.
    """

    embedding_set_id: str = ""
    tenant_id: str = ""
    asset_id: str = ""
    representation_id: str = ""
    version: int | None = None
    model_id: str = ""
    model_version: str = ""
    status: str = "ready"
    vector_count: int = 0
    manifest_uri: str = ""
    execution_id: str = ""
    map_run_id: str = ""
    failure_reason: str = ""
    #: The ONE provenance stamp (contract ``provenance``) recorded on the set:
    #: the verified finalizing run and the embedding model's contributions.
    provenance: dict | None = None
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="EmbeddingSetReady", init=False)
    activity: ClassVar[None] = None  # index-plane readiness fact for projectors, machine-to-machine


# ---------------------------------------------------------------------------
# Downloads (asset-downloads plan). Identifiers and counts only: URLs are never put
# on an event (they are minted at click time), and file lists can run to thousands.
# ---------------------------------------------------------------------------


@dataclass
class DownloadRestoreStarted:
    """Archived files in a download were sent for restore; the user is told how long."""

    tenant_id: str = ""
    job_id: str = ""
    owner_user_id: str = ""
    name: str = ""
    file_count: int = 0
    restore_count: int = 0
    retrieval_tier: str = ""
    eta_min_minutes: int = 0
    eta_max_minutes: int = 0
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="DownloadRestoreStarted", init=False)
    activity: ClassVar[dict] = {
        "action": "restore_started",
        "resource_type": "download",
        "resource_id": "job_id",
        "resource_label": "name",
        "actor_id": "owner_user_id",
    }


@dataclass
class DownloadReady:
    """A download job's bytes can be fetched (zip built, or restored files readable)."""

    tenant_id: str = ""
    job_id: str = ""
    owner_user_id: str = ""
    name: str = ""
    kind: str = ""
    file_count: int = 0
    total_bytes: int = 0
    volume_count: int = 0
    expires_at: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="DownloadReady", init=False)
    activity: ClassVar[dict] = {
        "action": "completed",
        "resource_type": "download",
        "resource_id": "job_id",
        "resource_label": "name",
        "actor_id": "owner_user_id",
    }


@dataclass
class DownloadFailed:
    """A download job could not be completed."""

    tenant_id: str = ""
    job_id: str = ""
    owner_user_id: str = ""
    name: str = ""
    error_code: str = ""
    error_message: str = ""
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="DownloadFailed", init=False)
    activity: ClassVar[dict] = {
        "action": "failed",
        "resource_type": "download",
        "resource_id": "job_id",
        "resource_label": "name",
        "severity": "warning",
        "actor_id": "owner_user_id",
    }


@dataclass
class TenantDataErased:
    """Erasure ack for the tenant cascade delete.

    Published by the assets tenant-erasure worker once the deleted tenant's rows in the
    assets, duplicate-review and download-jobs tables are gone and the files Media Lake
    itself holds for the tenant (the derived bucket's ``tenant/{t}/`` and the downloads
    bucket's ``tenants/{t}/downloads/``) are deleted. Audit's erasure verification waits
    for ``domain``. The tenant's connector buckets are never touched.
    """

    tenant_id: str = ""
    domain: str = "assets"
    items_deleted: int = 0
    objects_deleted: int = 0
    erasure_contract_version: str = "1"
    #: The tenant is the aggregate: the erasure acks of one tenant stay in order.
    event_group_by: ClassVar[str | None] = "tenant_id"
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="TenantDataErased", init=False)
    activity: ClassVar[dict] = {
        "action": "erased",
        "resource_type": "tenant",
        "resource_id": "tenant_id",
        "severity": "critical",
    }
