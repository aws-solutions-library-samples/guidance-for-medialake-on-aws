"""Asset domain models — pure Python, no AWS imports.

Four-axis model (greenfield): Asset (identity) -> Representation (form/purpose)
-> Component (essence unit) -> Location (physical copy). The Asset IS the
logical content identity — there is no inventory entity and no ``inventory_id``.
Cross-asset links are typed ``Relationship`` edges; intra-asset variants are
``Representation`` rows. See asset-service-technical-specs.md.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from shared_utilities.enums import AssetStatus
from shared_utilities.models import BaseRequest, BaseResponse, InternalModel

__all__ = [
    "AssetCore",
    "AssetStatus",
    "AttachesToMetadata",
    "AttachmentRole",
    "ChecksumInfo",
    "ComplianceStatus",
    "CreateEditionRequest",
    "CreateRelationshipRequest",
    "CreateShareLinkRequest",
    "LocationChange",
    "MediaType",
    "PatchLocationRequest",
    "RelationshipType",
    "StorageClass",
    "StorageStatus",
    "UpdateAssetRequest",
    "UpdateBaseMetadataRequest",
    "ValidationError",
]


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class MediaType(StrEnum):
    """Closed media-type enum — the primary representation's essence kind.

    ``asset_type`` carries this value. The open ``format`` axis (mp4, dpx, …)
    lives on the Representation/Component, not here.
    """

    VIDEO = "video"
    AUDIO = "audio"
    IMAGE = "image"
    TIMED_TEXT = "timed_text"
    DOCUMENT = "document"
    PROJECT = "project"
    MODEL = "model"
    DATA = "data"
    ARCHIVE = "archive"
    OTHER = "other"


class StorageStatus(StrEnum):
    """Physical per-Location storage lifecycle states."""

    AVAILABLE = "available"
    #: Registered from the first part of an in-progress multipart upload (S3 GetPart).
    #: The object does not exist yet, so the Location is not fetchable; the
    #: completion registration of the same storage_uri moves it to ``available``.
    RECEIVING = "receiving"
    DELETE_MARKER = "delete_marker"
    DELETED = "deleted"
    RESTORE_INITIATED = "restore_initiated"
    RESTORE_COMPLETED = "restore_completed"
    RESTORE_EXPIRED = "restore_expired"
    #: The bytes are still where this Location points, but a later version moved the
    #: component elsewhere (an explicitly linked version at a new key). Kept so events
    #: for the old object still resolve to the asset; never served as current, and
    #: left out of the storage rollups.
    SUPERSEDED = "superseded"


class StorageClass(StrEnum):
    """S3 storage classes (values match the AWS S3 API — intentionally UPPERCASE)."""

    STANDARD = "STANDARD"
    INTELLIGENT_TIERING = "INTELLIGENT_TIERING"
    STANDARD_IA = "STANDARD_IA"
    ONEZONE_IA = "ONEZONE_IA"
    GLACIER_IR = "GLACIER_IR"
    GLACIER = "GLACIER"
    DEEP_ARCHIVE = "DEEP_ARCHIVE"


class ComplianceStatus(StrEnum):
    """Whether an asset's metadata satisfies its applied schemas."""

    COMPLIANT = "compliant"
    NON_COMPLIANT = "non_compliant"
    UNVALIDATED = "unvalidated"


class RelationshipType(StrEnum):
    """Typed cross-asset relationship edges (the old overloaded Reference is gone).

    ``ATTACHES_TO`` is the attachment family (a caption/subtitle/sidecar attaches
    to the program it belongs to); the specific role lives in the edge metadata
    (see :class:`AttachesToMetadata`). ``DERIVED_FROM`` carries CROSS-asset lineage
    only — intra-asset lineage stays a local field on the Representation.
    ``MEMBER_OF`` models package/collection membership when the container is itself
    an Asset (it replaces the old ``PART_OF_PACKAGE``; a package that is NOT an
    asset is a Representation with ``structure=multi_track_package``). The old
    ``USES`` edge is retired: it was too ambiguous for graph traversal, UI grouping
    and search propagation to mean anything.
    """

    ATTACHES_TO = "ATTACHES_TO"
    DERIVED_FROM = "DERIVED_FROM"
    DUPLICATE_OF = "DUPLICATE_OF"
    MEMBER_OF = "MEMBER_OF"
    REFERENCES = "REFERENCES"
    DEPENDS_ON = "DEPENDS_ON"
    GROUPED_WITH = "GROUPED_WITH"


class LocationChange(StrEnum):
    """The ``change`` discriminator on PATCH /assets/{id}/locations/{locId}."""

    STORAGE_CLASS = "storage-class"
    STORAGE_STATUS = "storage-status"
    MARK_DELETED = "mark-deleted"
    #: One S3 object version was permanently removed (a versioned delete, or S3
    #: Lifecycle expiring a noncurrent version) while the object itself remains.
    #: Requires ``objectVersionId``.
    VERSION_REMOVED = "version-removed"


class AttachmentRole(StrEnum):
    """The specific role an ``ATTACHES_TO`` edge plays on its target.

    ``ATTACHES_TO`` says "this asset belongs on that asset's detail page"; the role
    says *as what*. Kept a closed vocabulary so the UI can section attachments
    (timed_text vs documents vs technical) and search can decide what contributes
    evidence, rather than reasoning about free-form strings.
    """

    CAPTIONS = "captions"
    SUBTITLES = "subtitles"
    DESCRIPTIONS = "descriptions"
    CHAPTERS = "chapters"
    TIMED_METADATA = "timed_metadata"
    TRANSCRIPT = "transcript"
    METADATA_SIDECAR = "metadata_sidecar"
    EDITORIAL_SIDECAR = "editorial_sidecar"
    QC_REPORT = "qc_report"
    RIGHTS_DOCUMENT = "rights_document"
    MANIFEST = "manifest"
    OTHER = "other"


# Glacier-family storage classes ranked worst-to-best for the effective rollup
# (worst-case across the tree). Lower index == colder == "worse".
STORAGE_CLASS_COLDNESS: dict[str, int] = {
    StorageClass.DEEP_ARCHIVE: 0,
    StorageClass.GLACIER: 1,
    StorageClass.GLACIER_IR: 2,
    StorageClass.ONEZONE_IA: 3,
    StorageClass.STANDARD_IA: 4,
    StorageClass.INTELLIGENT_TIERING: 5,
    StorageClass.STANDARD: 6,
}


# ---------------------------------------------------------------------------
# Domain entities
# ---------------------------------------------------------------------------


class ValidationError(InternalModel):
    """A single in-process schema validation failure."""

    field: str
    rule: str
    message: str


class AssetCore(InternalModel):
    """The asset identity record (DynamoDB ``META#CORE``).

    The four-axis tree (representations / components / locations / versions /
    editions / relationships) is co-located under ``PK = ASSET#{assetId}`` and
    assembled separately (see infra.tree). This model is just the core row.
    """

    asset_id: str
    tenant_id: str
    title: str
    # Description and tags are ``descriptive.base`` metadata (``metadata`` below),
    # not core fields: see ``domain.base_metadata``.
    asset_type: str
    status: AssetStatus = AssetStatus.ACTIVE
    previous_status: AssetStatus | None = None

    # Storage rollup (per-Asset worst-case across the tree)
    effective_storage_class: str | None = None
    effective_storage_status: str | None = None

    # The file whose tags are the asset's global metadata (technical and embedded values):
    # set at registration, and moved with the identity rendition of a live-source asset.
    source_representation_id: str | None = None

    # Provenance / source
    connector_id: str | None = None
    origin: dict | None = None

    # Schema + compliance
    schemas: list[dict] = Field(default_factory=list)
    compliance_status: ComplianceStatus = ComplianceStatus.UNVALIDATED
    validation_errors: list[dict] = Field(default_factory=list)

    # Organisation
    projects: list[str] = Field(default_factory=list)
    source_tags: dict[str, str] = Field(default_factory=dict)
    sensitivity: str | None = None
    # Advisory grouping hint (package prefix / sequence key / producer-declared). NEVER
    # auto-merges — a later validation/merge step (pipeline or human) decides membership.
    group_key: str | None = None

    # Verification / connector reconciliation
    last_verified_at: str | None = None

    # Trash / lifecycle
    is_deleted: bool = False
    deleted_at: str | None = None
    deleted_by: str | None = None
    delete_reason: str | None = None
    scheduled_purge_at: int | None = None
    purge_at: int | None = None  # DynamoDB TTL attribute (epoch seconds)
    legal_hold: bool = False

    # Orphan tracking (connector deletion)
    connector_deleted_id: str | None = None
    connector_deleted_at: str | None = None

    # Timestamps
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    updated_by: str = ""

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> AssetCore:
        """Hydrate from a DynamoDB ``META#CORE`` item (snake_case, keys stripped)."""
        return cls.model_validate(item)


class Relationship(InternalModel):
    """A typed cross-asset edge (``REL#{type}#{targetAssetId}``)."""

    source_asset_id: str
    target_asset_id: str
    edge_type: str
    metadata: dict = Field(default_factory=dict)


class AttachesToSync(BaseRequest):
    """How an attachment aligns to its target's timeline (timecode/edition).

    Optional: an untimed sidecar (a rights memo, an XMP file) attaches to an asset
    without aligning to any timeline. When present, ``target_representation_id``
    MUST belong to the edge's ``target_asset_id`` — enforced at the route so a
    caption cannot silently point at a representation on a different asset.
    """

    target_representation_id: str | None = None
    target_representation_version: int | None = None
    target_edition: int | None = None
    timeline_id: str | None = None
    offset_ms: int | None = None
    frame_rate: dict | None = None
    drop_frame: bool | None = None
    start_timecode: str | None = None


class AttachesToPresentation(BaseRequest):
    """Where/whether the attachment shows on the target's detail page."""

    visible_on_target: bool = True
    section: Literal["timed_text", "documents", "technical", "editorial", "quality", "other"] = (
        "other"
    )
    sort_order: int | None = None


class AttachesToSearch(BaseRequest):
    """Whether the attachment's content makes the TARGET findable."""

    contributes_evidence: bool = True
    default_result_target: Literal["target_asset", "source_asset", "none"] = "target_asset"
    segment_results_enabled: bool | None = None


class AttachesToMetadata(BaseRequest):
    """Typed metadata for an ``ATTACHES_TO`` edge.

    Physical storage is still the edge's free ``metadata`` map; this model
    validates that map by ``edge_type`` so critical attachment behaviour
    (role, timeline sync, presentation section, search contribution) is not
    left in an unconstrained bag. The wire is camelCase (``attachmentRole``,
    ``defaultResultTarget``) — this is a request-boundary payload — while
    ``model_dump()`` still yields the snake_case names the edge row stores.
    """

    attachment_role: AttachmentRole
    language: str | None = None
    label: str | None = None
    synchronization: AttachesToSync | None = None
    presentation: AttachesToPresentation = Field(default_factory=AttachesToPresentation)
    search: AttachesToSearch = Field(default_factory=AttachesToSearch)
    state: Literal["active", "superseded", "disabled"] = "active"


class SegmentStatus(StrEnum):
    """Segment boundary-reconciliation state machine.

    Intra-layer only: layers are complementary overlays — one timeline of
    ACTIVE (proposed/approved) segments per layer; overlapped actives are
    superseded in place. Distinct from the metadata-payload alias axis.
    """

    PROPOSED = "proposed"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


class RationalTime(InternalModel):
    """OpenTimelineIO RationalTime: ``value`` ticks at ``rate`` per second.

    Never compare raw ``value``s across rates — a 25fps shot layer and a
    1000-rate transcript layer coexist on one asset. Compare seconds.
    """

    value: float
    rate: float = 1.0

    def to_seconds(self) -> float:
        return float(self.value) / float(self.rate)


class TimeRange(InternalModel):
    """OpenTimelineIO TimeRange: always ``start_time`` + ``duration``.

    Member names follow OTIO exactly, which is also what the Schema Service's
    ``timerange`` field type compiles to — a segment's stored range therefore
    validates against its kind schema. An earlier ``start`` spelling did not,
    so every compiled segment schema was unsatisfiable.

    ``end_seconds`` is OTIO's ``end_time_exclusive``: ranges are half-open
    ``[start, end)``, which is why a contiguous tiling does not self-overlap.
    """

    start_time: RationalTime
    duration: RationalTime

    def start_seconds(self) -> float:
        return self.start_time.to_seconds()

    def end_seconds(self) -> float:
        """OTIO ``end_time_exclusive`` in seconds."""
        return self.start_time.to_seconds() + self.duration.to_seconds()


class RationalTimeRequest(BaseRequest):
    """Request-side ``RationalTime``. Identical shape, camelCase aliases."""

    value: float
    rate: float = 1.0


class TimeRangeRequest(BaseRequest):
    """Request-side ``TimeRange`` — the REST wire spelling of the range above.

    A request body is deep camelCase, because that is what responses emit:
    ``json_response`` case-converts the whole payload, so a client reads
    ``range.startTime`` and must be able to send ``timeRange.startTime`` back.
    ``BaseRequest`` supplies that alias; ``TimeRange`` is an ``InternalModel``
    and supplies none, so nesting the storage model directly in a request would
    demand a mixed ``timeRange.start_time`` body that no client can be written
    against naturally. Every other model nested in a request here
    (``ChecksumInfo``) is a ``BaseRequest`` for the same
    reason; the range was the one exception, and it went unnoticed only while
    its member was the single word ``start``, where both spellings coincide.

    ``model_dump()`` yields field names, so callers still get the snake-cased
    OTIO shape the domain and DynamoDB expect.
    """

    start_time: RationalTimeRequest
    duration: RationalTimeRequest


class Segment(InternalModel):
    """One generic time-bound record (``SEGMENT#{layer}#{segId}``).

    ``kind`` is a free string (the catalog is Schema-owned); ``layer`` is the
    dotted section namespace (``structure.shots``, ``audio.transcript``,
    ``annotations.edits``, …). ``start_ms``/``end_ms`` are derived indexing
    values only — the OTIO ``time_range`` is authoritative.

    The field is named ``time_range`` after OTIO's *type*, not after an OTIO
    role. OTIO names a range field by what it means in context — ``source_range``
    on a Clip, ``marked_range`` on a Marker, ``available_range`` on a
    MediaReference — and a generic time-bound record has no such role. Adopting
    ``marked_range`` would assert every segment is a Marker, which is false for a
    transcript cue (closer to a subtitle Clip). Deliberate, not an oversight.
    """

    segment_id: str
    asset_id: str
    kind: str
    layer: str
    time_range: TimeRange
    start_ms: int = 0
    end_ms: int = 0
    label: str | None = None
    description: str | None = None
    status: SegmentStatus = SegmentStatus.APPROVED

    # Provenance (same vocabulary as MetaVersion)
    created_by: str = ""
    created_by_run_id: str | None = None
    model_id: str | None = None
    confidence: float | None = None

    created_at: str = ""
    updated_at: str = ""
    updated_by: str = ""


class MetaVersion(InternalModel):
    """Immutable copy-on-write version of one asset-scope metadata namespace.

    DynamoDB ``META#NS#{ns}#VERSION#{n}`` — write-once (conditional put), never
    updated in place. ``origin`` distinguishes lazy-migrated flat values
    (``migration``) from real writes (``write``). The pipeline-provenance fields
    (``created_by_run_id`` / ``model_id`` / ``confidence``) exist for forward
    compatibility and are populated by the pipeline write path.
    """

    namespace: str
    version: int
    value: Any = None
    origin: str = "write"  # write | migration
    created_by: str = ""
    created_at: str = ""
    created_by_run_id: str | None = None
    model_id: str | None = None
    confidence: float | None = None


class MetaAlias(InternalModel):
    """Per-(asset, namespace) alias map (``META#NS#{ns}#ALIAS``).

    ``production``/``candidate``/``draft`` point at version numbers; ``latest``
    is the append counter (next version = ``latest + 1``). Reads resolve via
    aliases; the ``META#CORE.metadata`` mirror stays equal to the
    production-aliased value (dual-home invariant).
    """

    namespace: str
    production: int | None = None
    candidate: int | None = None
    draft: int | None = None
    latest: int = 0
    updated_at: str = ""


# ---------------------------------------------------------------------------
# Request models (API boundary — camelCase wire via BaseRequest alias generator)
# ---------------------------------------------------------------------------


class SegmentItemRequest(BaseRequest):
    """One segment of a version write.

    ``id`` is optional — absent, the server derives a content-addressed
    deterministic id. ``timeRange`` is the OTIO TimeRange; it is
    normalised into the payload under the injected ``timerange`` schema field
    before validation, so one validation call covers time and content.
    """

    id: str | None = None
    time_range: dict[str, Any]
    payload: dict[str, Any] = Field(default_factory=dict)


class ProducedByRequest(BaseRequest):
    """Run provenance ONLY — never identity.

    The actor's type and id derive from the authenticated context; a body that
    could assert its own actor would be a spoofing primitive. ``run_id`` is
    verified server-side before it can influence anything.

    ``generated_by`` is prompt/model ATTRIBUTION of the produced rows — which
    prompt (and version) asked, which model answered, and when the writer
    resolved it across hops, how far upstream. It is the same closed block the
    asset whole-namespace plane records (normalised by
    ``shared_utilities.generation_attribution``). Attribution only: it never
    influences the gate, and it cannot name an actor.
    """

    run_id: str | None = None
    #: Which METHOD produced the version, as a person reads it ("Pegasus persona",
    #: "Transcript + Claude"). Presentation only — never identity, grouping or
    #: authorization; several producers may write one lane and the stamp's
    #: writerRun/contributions are what tell them apart.
    label: str | None = Field(default=None, max_length=120)
    #: The provenance contract's generation contributions for this version — the
    #: Models service's snapshots of every call whose output is in the rows, as the
    #: SDK resolved them along the run (``resolve_contributions``).
    contributions: list[dict[str, Any]] | None = None
    #: Legacy single-block attribution from the 2.x writer nodes; used only when
    #: ``contributions`` is absent, as an identities-only contribution.
    generated_by: dict[str, Any] | None = None


class EditSegmentRequest(BaseRequest):
    """POST /assets/{id}/segments/edit — change one row of a lane in place.

    The server reads only the chunk holding ``startMs`` (relative ms, as the row was
    read) and refuses the edit only if THAT ROW changed since the editor read it:
    ``baseDigest`` is the row's ``digest`` from the read. ``changes`` is a schema-field
    delta; the compiled segment schema decides which fields may change, and ``None``
    removes an optional field.
    """

    namespace: str = Field(..., min_length=1, max_length=128)
    segment_id: str = Field(..., min_length=1, max_length=256)
    start_ms: int = Field(..., ge=0)
    base_digest: str = Field(..., min_length=1, max_length=128)
    changes: dict[str, Any] = Field(..., min_length=1)
    destination: Literal["auto", "candidate"] = "auto"


class EditSegmentResponse(BaseResponse):
    """The immutable version created by one successful segment edit."""

    asset_id: str
    namespace: str
    version: int
    alias: Literal["production", "candidate"]
    segment_count: int
    committed: bool = True
    gate_reason: str


class SegmentReplaceRange(BaseRequest):
    """The slice of a lane one write replaces — ``[startSeconds, endSeconds)``.

    A lane version is a complete snapshot, so a producer that analyses an asset one
    time slice at a time (a live window) cannot publish a slice as a version of its
    own: the next slice would replace it. With a replace range the SERVER builds the
    new version — the published rows whose start lies outside the range, plus this
    write's items — and commits it only if production is still the version it read,
    so concurrent slices of one lane cannot lose each other's rows. The producer
    never reads before it writes.
    """

    start_seconds: float = Field(..., ge=0)
    end_seconds: float = Field(..., gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> SegmentReplaceRange:
        if self.end_seconds <= self.start_seconds:
            raise ValueError("replaceRange.endSeconds must be after startSeconds")
        return self


class WriteSegmentsRequest(BaseRequest):
    """POST /assets/{id}/segments — write 1..N segments of one namespace.

    The namespace is in the BODY, never the path (platform rule). ``version``
    absent on the first call of an assembly (the server allocates);
    passed back to continue one. ``commit`` publishes in the same call —
    ``False`` stages rows for a later ``/segments/commit``.

    ``replace_range`` makes the write a SLICE write (see :class:`SegmentReplaceRange`):
    one call, committed, publishing directly, with no ``version`` or ``base`` of its
    own — the server owns the base. It is the one write that may carry no items: a
    slice that now holds nothing still replaces what an earlier run put there.
    """

    namespace: str = Field(..., min_length=1, max_length=128)
    items: list[SegmentItemRequest] = Field(default_factory=list)
    produced_by: ProducedByRequest | None = None
    version: int | None = None
    commit: bool = True
    confidence: float | None = None
    write_mode_override: str | None = None
    declared_write_targets: list[str] | None = None
    destination: Literal["auto", "candidate"] = "auto"
    replace_range: SegmentReplaceRange | None = None

    @model_validator(mode="after")
    def _slice_rules(self) -> WriteSegmentsRequest:
        if self.replace_range is None:
            if not self.items:
                raise ValueError("items must contain at least one segment")
            return self
        if self.version is not None or not self.commit:
            raise ValueError("a replaceRange write is one committed call (no version, commit=true)")
        return self


class CommitSegmentsRequest(BaseRequest):
    """POST /assets/{id}/segments/commit — publish an assembled version."""

    namespace: str = Field(..., min_length=1, max_length=128)
    version: int
    produced_by: ProducedByRequest | None = None
    confidence: float | None = None
    write_mode_override: str | None = None
    declared_write_targets: list[str] | None = None
    destination: Literal["auto", "candidate"] = "auto"


class RedactSegmentsRequest(BaseRequest):
    """POST /assets/{id}/segments/redact — clear a named field, every version.

    The narrowest possible shape for the one operation that mutates a committed
    version. It names a field and a value to match, and that is all it can do: no
    row is deleted, no time range moves, and the predicate is equality on a single
    field rather than an expression, so there is no way to spell "clear everything".

    ``erasureId`` is required and recorded on every row and version meta it touches.
    Redaction is only ever performed in service of an erasure obligation, so a call
    that cannot name the obligation it discharges is a call that should not be made.
    """

    namespace: str = Field(..., min_length=1, max_length=128)
    field: str = Field(..., min_length=1, max_length=64)
    value: str = Field(..., min_length=1, max_length=256)
    erasure_id: str = Field(..., min_length=1, max_length=200)


class PromoteSegmentsRequest(BaseRequest):
    """POST /assets/{id}/segments/promote — apply one or several pending versions.

    Each pending version is a patch over the rows it was built on; applying it is a
    per-chunk compare-and-swap, so a promote on a live lane never drops the windows
    written since the version was staged. ``version`` or ``versions`` — one form.
    """

    namespace: str = Field(..., min_length=1, max_length=128)
    version: int | None = Field(default=None, gt=0)
    versions: list[int] | None = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def _one_form(self) -> PromoteSegmentsRequest:
        if (self.version is None) == (self.versions is None):
            raise ValueError("give version or versions, not both")
        return self

    def all_versions(self) -> list[int]:
        return [self.version] if self.version is not None else list(self.versions or [])


class RejectSegmentsRequest(BaseRequest):
    """POST /assets/{id}/segments/reject — drop a pending version."""

    namespace: str = Field(..., min_length=1, max_length=128)
    version: int = Field(..., gt=0)


class RevertSegmentsRequest(BaseRequest):
    """POST /assets/{id}/segments/revert — a new version undoing what ``version`` changed,
    in its range only."""

    namespace: str = Field(..., min_length=1, max_length=128)
    version: int = Field(..., gt=0)


class RestoreSegmentsRequest(BaseRequest):
    """POST /assets/{id}/segments/restore — a new version setting the rows that start in
    ``[fromMs, toMs)`` to their content at ``toVersion``; rows outside it untouched. It
    replaces the unranged rollback, which on a live lane erased every window since."""

    namespace: str = Field(..., min_length=1, max_length=128)
    #: Both or neither: absent, the whole lane is restored — which a range-only lane
    #: (a live or long source) refuses with ``400 RANGE_REQUIRED``.
    from_ms: int | None = Field(default=None, ge=0)
    to_ms: int | None = Field(default=None, gt=0)
    to_version: int = Field(..., ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> RestoreSegmentsRequest:
        if (self.from_ms is None) != (self.to_ms is None):
            raise ValueError("fromMs and toMs go together")
        if self.to_ms is not None and self.from_ms is not None and self.to_ms <= self.from_ms:
            raise ValueError("toMs must be after fromMs")
        return self


class ReviewHoldRequest(BaseRequest):
    """POST /assets/{id}/segments/review-hold — hold a lane for a review."""

    namespace: str = Field(..., min_length=1, max_length=128)
    review_id: str = Field(..., min_length=1, max_length=128)


class ChecksumInfo(BaseRequest):
    """Content checksum — CRC64NVME is the only dedup algorithm."""

    algorithm: str = "CRC64NVME"
    value: str | None = None


class UpdateAssetRequest(BaseRequest):
    """Request body for PATCH /assets/{assetId}: rename (or a connector verify stamp)."""

    title: str | None = Field(default=None, min_length=1, max_length=255)
    #: The revision the caller read; required for a rename.
    expected_rev: int | None = Field(default=None, ge=0)
    # Connector reconciliation: the verify write at a known, unchanged storage_uri.
    last_verified_at: str | None = None


class ReclassifyAssetRequest(BaseRequest):
    """Request body for PATCH /assets/{assetId}/classification.

    Only the closed ``mediaType`` axis is settable here. The open ``format`` axis
    deliberately is not: it lives on the Representation/Component (see
    :class:`MediaType`), and PATCH /assets/{id}/representations/{repId} already
    owns it.

    ``reason`` and ``confidence`` are carried into the emitted event so an
    automated reclassification is auditable — particularly when the verdict came
    from a model rather than from file structure.
    """

    media_type: MediaType
    reason: str | None = Field(default=None, max_length=512)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    # Guard: apply the change only when the asset's CURRENT mediaType is one of
    # these. Evaluated server-side on purpose — a caller-side check would race
    # against concurrent writes and would rely on a possibly stale read. The
    # common use is ["other"]: let a triage pipeline rescue unclassified assets
    # without ever retyping ones the connector already identified confidently.
    only_if: list[MediaType] | None = None

    @field_validator("only_if")
    @classmethod
    def _reject_empty_only_if(cls, v: list[MediaType] | None) -> list[MediaType] | None:
        # An empty list would match no current mediaType, so every reclassify
        # would be silently skipped. That is never what a caller means — omit
        # the field (None) to run unguarded instead.
        if v is not None and len(v) == 0:
            raise ValueError("onlyIf must not be empty; omit it to apply unconditionally")
        return v


class UpdateBaseMetadataRequest(BaseRequest):
    """Request body for PATCH /assets/{assetId}/base (``descriptive.base``).

    ``tags`` replaces the whole set; ``addTags``/``removeTags`` change it relative to
    the version named by ``expectedVersion`` (the ``base.version`` the caller read).
    """

    description: str | None = None
    tags: list[str] | None = None
    add_tags: list[str] | None = None
    remove_tags: list[str] | None = None
    expected_version: int = Field(ge=0)


class PatchLocationRequest(BaseRequest):
    """Request body for PATCH /assets/{assetId}/locations/{locId}.

    The ``change`` discriminator selects which per-Location field is updated.
    """

    change: LocationChange
    storage_class: str | None = None
    #: Intelligent-Tiering access tier (``FREQUENT_ACCESS`` … ``DEEP_ARCHIVE_ACCESS``) on a
    #: ``storage-class`` change; it decides whether an INTELLIGENT_TIERING object is offline.
    access_tier: str | None = None
    #: The ``medialake-tier`` tag the Worker last wrote (the class a lifecycle rule will
    #: move the object to), so the UI can show "queued for GLACIER" before it lands.
    tier_tag: str | None = None
    status: StorageStatus | None = None
    #: The provider object version the change concerns (wire ``objectVersionId``): the
    #: delete marker on a status change, the removed version on ``version-removed``.
    object_version_id: str | None = None
    can_restore: bool | None = None
    #: When a ``restore_completed`` copy stops being readable (ISO 8601), from S3's
    #: ``x-amz-restore`` header. Readers treat the Location as offline past it.
    restore_expiry: str | None = None
    # S3 event sequencer — a monotonic per-key ordering token used to drop out-of-order
    # or duplicate storage events (ordering safety). Optional.
    sequencer: str | None = None

    @model_validator(mode="after")
    def _validate_change(self) -> PatchLocationRequest:
        if self.change == LocationChange.STORAGE_CLASS and not self.storage_class:
            raise ValueError("storage_class is required when change is 'storage-class'")
        if self.change == LocationChange.STORAGE_STATUS and self.status is None:
            raise ValueError("status is required when change is 'storage-status'")
        if self.change == LocationChange.VERSION_REMOVED and not self.object_version_id:
            raise ValueError("objectVersionId is required when change is 'version-removed'")
        return self


class CreateRelationshipRequest(BaseRequest):
    """Request body for POST /assets/{assetId}/relationships.

    When ``type == ATTACHES_TO`` the ``metadata`` map is shape-validated against
    :class:`AttachesToMetadata` (it MUST at least name an ``attachmentRole``).
    Other edge types keep an unconstrained metadata map — they carry no behaviour
    that a typo could silently break.
    """

    target_asset_id: str = Field(..., min_length=1)
    type: RelationshipType
    metadata: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_attachment_metadata(self) -> CreateRelationshipRequest:
        if self.type == RelationshipType.ATTACHES_TO:
            # Validate the map's shape. camelCase in (wire), so use the request
            # alias generator via AttachesToMetadata's own parsing. A missing or
            # malformed attachmentRole raises a ValidationError -> 422 at the route.
            try:
                AttachesToMetadata.model_validate(self.metadata)
            except Exception as exc:  # pydantic ValidationError or TypeError
                raise ValueError(
                    "ATTACHES_TO metadata is invalid: it must include a valid "
                    f"'attachmentRole' (one of {[r.value for r in AttachmentRole]}). {exc}"
                ) from exc
        return self


class CreateEditionRequest(BaseRequest):
    """Request body for POST /assets/{assetId}/editions (pin-set)."""

    label: str | None = None
    #: ``{representationId: versionId}``.
    representation_versions: dict[str, str] = Field(default_factory=dict)


class CreateShareLinkRequest(BaseRequest):
    """Request body for POST /assets/{assetId}/share-links.

    ``subject`` is what the link shares: this asset (the default when
    absent) or an ``asset_segment`` of it, in the canonical ref shape. Parsed by the
    route so a malformed ref is a 400 naming the problem.
    """

    expires_in_hours: int | None = Field(default=None, ge=1)
    allow_download: bool = True
    password: str | None = None
    subject: dict[str, Any] | None = None
    #: Retry key: the same key on the same asset returns the first link (200).
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    #: The pipeline that made the link. Service callers only; a user sending it is 400.
    pipeline_id: str | None = Field(default=None, min_length=1, max_length=128)
