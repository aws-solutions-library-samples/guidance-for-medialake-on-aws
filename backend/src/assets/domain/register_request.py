from __future__ import annotations

from typing import Literal

from domain.base_metadata import normalize_base_fields
from domain.representation_request import (
    LocationNotResolved,
    ObjectKey,
    ProducedByIn,
)
from domain.source_location import (
    SourceLocationInvalid,
    is_source_provider,
    normalize_source_locator,
    parse_source_uri,
)
from pydantic import Field, PrivateAttr, field_validator, model_validator

from shared_utilities.models import BaseRequest


class StorageLocationIn(BaseRequest):
    """``POST /assets`` ``storageLocation``, in one of two forms.

    * An object: ``{rootId, key, objectVersionId?, storageClass?}`` (redesign;
      ``objectVersionId`` is the provider's version of the object). The
      route resolves the root for the tenant (:meth:`bind`) and derives the provider,
      bucket and URI; a caller never names them.
    * A source (``provider: source``, the source asset location contract):
      ``{provider, uri, locator, storageStatus?}``. It names a source in a connector's
      store, not bytes in a bucket, so it has no storage root. The request validator
      binds it to its connector (the root id) and its ``sourceRef`` (the key).

    Either way the rest of registration reads one interface: ``root_id``, ``key``,
    ``provider``, ``uri``, ``origin``, ``locator``.
    """

    root_id: str | None = Field(default=None, min_length=1, max_length=256)
    key: ObjectKey | None = None
    object_version_id: str | None = Field(default=None, max_length=1024)
    # Real storage class observed at intake (wire: storageClass). Absence/STANDARD is
    # the safe default.
    storage_class: str = "STANDARD"
    #: Source form only (wire: ``provider``, ``uri``, ``locator``).
    source_provider: str | None = Field(default=None, alias="provider")
    source_uri: str | None = Field(default=None, alias="uri")
    locator: dict = Field(default_factory=dict)
    # The location contract's ``storageStatus`` (source asset location: ``available``).
    # Accepted so a writer can send the contract shape verbatim; a registered
    # location is always ``available``.
    storage_status: Literal["available"] | None = None

    _resolved: object | None = PrivateAttr(default=None)

    @field_validator("key")
    @classmethod
    def _key_fits_s3(cls, value: str | None) -> str | None:
        if value is not None and len(value.encode("utf-8")) > 1024:
            raise ValueError("key must be at most 1024 bytes")
        return value

    @model_validator(mode="after")
    def _one_form(self) -> StorageLocationIn:
        if self.source_provider is None:
            if self.source_uri is not None or self.locator or self.storage_status:
                raise ValueError("uri, locator and storageStatus belong to a source location")
            if not self.root_id or not self.key:
                raise ValueError("a storageLocation names its rootId and key")
            return self
        if not is_source_provider(self.source_provider):
            raise ValueError(
                "provider is accepted only as 'source'; name an object by rootId and key"
            )
        # Private attributes are not set up yet while the model is first validated.
        bound = getattr(self, "_resolved", None) is not None
        if not bound and (
            self.root_id is not None or self.key is not None or self.object_version_id is not None
        ):
            raise ValueError("a source location has no rootId, key or objectVersionId")
        if not self.source_uri:
            raise ValueError("a source location names its uri")
        return self

    @property
    def is_source(self) -> bool:
        return is_source_provider(self.source_provider)

    def bind(self, resolved) -> None:
        """Record what the route resolved an object location to (object form only)."""
        if self.is_source:
            raise ValueError("a source location is bound by bind_source")
        if (resolved.root_id, resolved.key) != (self.root_id, self.key):
            raise ValueError("resolved location does not match the request")
        self._resolved = resolved

    def bind_source(self, connector_id: str) -> None:
        """Bind a source location to its connector (the root) and ``sourceRef`` (the key)."""
        from domain.storage_roots import ResolvedLocation

        _, source_ref = parse_source_uri(str(self.source_uri))
        # Bound before the fields are set: assignment re-runs the form check, which
        # accepts a root id and key on a source location only once it is bound.
        self._resolved = ResolvedLocation(
            root_id=connector_id,
            key=source_ref,
            object_version_id=None,
            provider=str(self.source_provider),
            bucket="",
            uri=str(self.source_uri),
            origin="connector",
        )
        self.root_id = connector_id
        self.key = source_ref

    @property
    def resolved(self):
        if getattr(self, "_resolved", None) is None:
            raise LocationNotResolved(f"location {self.root_id}:{self.key!r} was not resolved")
        return self._resolved

    @property
    def provider(self) -> str:
        return str(self.source_provider) if self.is_source else self.resolved.provider

    @property
    def uri(self) -> str:
        return str(self.source_uri) if self.is_source else self.resolved.uri

    @property
    def origin(self) -> str:
        return self.resolved.origin


class DerivedRangeIn(BaseRequest):
    """``[start, end)`` on the source's timeline, nanoseconds as decimal strings."""

    start: str
    end: str


class OriginRenditionIn(BaseRequest):
    """The source asset's rendition a derived asset was cut from (its external id)."""

    external_id: str = Field(min_length=1, max_length=256)


class DerivedFromIn(BaseRequest):
    """Register a DERIVED asset: a range of ``assetId``'s timeline that is an asset itself.

    Wire: ``derivedFrom {assetId, ruleId, method, range {start, end}, label?, entryId?,
    originRendition? {externalId}}``.
    Takes the place of ``storageLocation`` (or comes with a source one: the cut's own
    source); validated by :mod:`domain.derivation`.
    """

    asset_id: str
    rule_id: str
    method: str
    range: DerivedRangeIn
    label: str | None = None
    entry_id: str | None = None
    #: Recorded on the ``DERIVED_FROM`` edge as ``origin_rendition`` (decision 14).
    origin_rendition: OriginRenditionIn | None = None


class ClassificationIn(BaseRequest):
    """Three-axis classification for a registered asset.

    ``media_type`` is the closed ``MediaType`` vocabulary
    (``assets/domain/models.py``): video|audio|image|timed_text|document|
    project|model|data|archive|other. Typed ``str`` rather than the enum so an
    unknown value degrades at the decision rule rather than 422 the whole
    registration; it is lower-cased and stripped, nothing else.
    """

    media_type: str
    format: str | None = None  # open catalog (mp4, dpx, m3u8, …); may be unknown
    grouping: str = "standalone"  # standalone|package_root|package_member|sequence_member|...
    group_key: str | None = None
    structure: str | None = None  # connector may pre-derive the structure

    @field_validator("media_type")
    @classmethod
    def _normalize_media_type(cls, value: str) -> str:
        return value.strip().lower()


class ChecksumIn(BaseRequest):
    algorithm: str = "CRC64NVME"
    value: str


class NativeChecksumIn(BaseRequest):
    """A checksum S3 holds for the object other than CRC64NVME (wire: nativeChecksums[]).

    Not a dedup identity: compared only with the same algorithm and checksum type
    stored for the version it replaces (registration ``same_bytes_signal``).
    """

    algorithm: str = Field(..., min_length=1, max_length=32)
    #: ``FULL_OBJECT`` or ``COMPOSITE`` (S3 ``ChecksumType``).
    type: str = Field(default="FULL_OBJECT", pattern="^(FULL_OBJECT|COMPOSITE)$")
    value: str = Field(..., min_length=1, max_length=256)


class VersionOfIn(BaseRequest):
    """The representation this object is the next version of (wire: ``versionOf``).

    Carried by the ``medialake.version-of`` S3 annotation the connector read, or set by
    the route from a writer's declared intent. ``carrier`` says which.
    """

    asset_id: str = Field(..., min_length=1)
    representation_id: str | None = None
    carrier: str = Field(default="annotation", pattern="^(annotation|declaration|api)$")


class DedupConfigIn(BaseRequest):
    """Two-scope dedup configuration. Wire: dedupConfig {sameConnector, crossConnector}.

    same_connector accepts any of merge|link_auto_accept|link_and_review|independent_copy|prevent.
    cross_connector accepts the non-merge subset (a `merge` here is downgraded to link_and_review
    server-side). Absent/unknown values resolve to link_and_review.
    """

    same_connector: str | None = None
    cross_connector: str | None = None


class VersionRetentionIn(BaseRequest):
    """The intake adapter's version retention (wire: ``versionRetention``).

    ``max_versions`` counts source versions, the current one included; 0 means keep
    every version. Absent: the deploy-wide default (``ASSET_VERSIONS_DEFAULT_MAX``).
    """

    max_versions: int = Field(..., ge=0, le=1000)
    source: str = ""


class HistoryVersionIn(BaseRequest):
    """One older S3 object version imported with a first registration (sync history).

    Wire: ``history: [{objectVersionId, size, lastModified, eTag}]``, oldest first. Recorded
    as history rows behind the version being registered, never current, and never
    starting a pipeline.
    """

    object_version_id: str = Field(..., min_length=1)
    size: int | None = Field(default=None, ge=0)
    last_modified: str | None = None
    e_tag: str | None = None


class RegisterAssetRequest(BaseRequest):
    """POST /assets — the one registration entrypoint for every intake adapter.

    Wire body is camelCase (storageLocation, connectorId, mediaType, groupKey,
    objectTags, dedupStrategy); BaseRequest maps it onto these snake_case fields.
    """

    source: str = "connector"  # connector|upload|portal|import|manual|pipeline
    # Exactly one of these names what is registered: an object (or a live source) at a
    # location, or a range of another asset's timeline (``domain.derivation``).
    storage_location: StorageLocationIn | None = None
    derived_from: DerivedFromIn | None = None
    # Required with a storage location; a derived asset takes its source's type when
    # omitted.
    classification: ClassificationIn | None = None
    checksum: ChecksumIn | None = None
    connector_id: str | None = None
    title: str | None = None
    #: Label tags, stored as the asset's first ``descriptive.base`` value.
    tags: list[str] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def _tags_fit_base(cls, v: list[str]) -> list[str]:
        # Same rules as any later edit; a ValueError here is a 422 field error.
        return normalize_base_fields({"tags": v})["tags"]

    collections: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    object_tags: dict = Field(default_factory=dict)  # medialake-asset-id / -derived-from / ...
    #: Explicit link to the representation this object is the next version of.
    version_of: VersionOfIn | None = None
    dedup_strategy: str | None = (
        None  # legacy single-scope fallback: prevent|merge|link_auto_accept|link_and_review|independent_copy
    )
    # Two-scope config. When present it takes precedence over dedup_strategy; the
    # server selects sameConnector vs crossConnector by the detected dedup scope.
    dedup_config: DedupConfigIn | None = None
    # Optional object descriptor fields supplied by intake adapters (accepted, not required).
    size: int | None = None
    e_tag: str | None = None
    #: S3 event ordering token for the object key (wire: ``sequencer``). Comparable only
    #: between events for the same key; used to drop an event older than the one
    #: already applied.
    sequencer: str | None = None
    #: When storage says this object version was written (wire: ``objectModifiedAt``,
    #: ISO 8601 UTC; S3 ``LastModified``). Orders the version among the
    #: representation's others; absent, the registration time does.
    object_modified_at: str | None = None
    version_retention: VersionRetentionIn | None = None
    #: Non-CRC64NVME checksums S3 holds for the object (wire: ``nativeChecksums``).
    native_checksums: list[NativeChecksumIn] = Field(default_factory=list, max_length=16)
    #: The intake adapter could not compute a CRC64NVME and cannot hold the event for
    #: one (wire: ``checksumUnavailable``): an unreadable version, no CRT, or the last
    #: retry. An undecidable hashless version is then decided without the hash instead
    #: of answering ``hash_pending`` (a held event is never lost).
    checksum_unavailable: bool = False
    #: Older S3 versions of this object (sync history import), oldest first. Applied
    #: only when this registration mints the asset; ignored otherwise.
    history: list[HistoryVersionIn] = Field(default_factory=list, max_length=1000)
    content_type: str | None = None
    # Run provenance for pipeline-produced re-ingests: when the
    # NEW_VERSION decision supersedes a representation, this attributes the new
    # version to its producing execution (created_by_run_id + produced[] linkage).
    produced_by: ProducedByIn | None = None
    # Register WITHOUT starting pipelines (wire: ``suppressTriggers``). Every
    # asset-domain event this registration publishes carries
    # ``suppress_triggers: true`` and the pipelines trigger worker acknowledges
    # them without starting an execution. For records that must not be processed
    # yet or ever: catalogue-only sample data, bulk back-fills and migrations,
    # restores. Per registration, not per asset: later events (a pipeline adding
    # a proxy, a re-ingest) trigger normally. Requires ``assets:suppress_triggers``,
    # separate from ``assets:create`` because a tenant may rely on a pipeline (a
    # scan, a policy check) running on every registration.
    suppress_triggers: bool = False

    @model_validator(mode="after")
    def _one_identity(self) -> RegisterAssetRequest:
        """A registration names an object/source location OR a derivation.

        Both together only in one shape: a derivation plus a ``provider: source``
        location, meaning "this cut also has its own source" (a live-source connector
        that copied the cut into its store). Any other location names bytes, which a
        derived asset gains through a representation, never here.
        """
        if self.storage_location is None and self.derived_from is None:
            raise ValueError("exactly one of storageLocation and derivedFrom is required")
        if (
            self.storage_location is not None
            and self.derived_from is not None
            and not self.storage_location.is_source
        ):
            raise ValueError(
                "derivedFrom takes a storageLocation only when it is a source location"
            )
        if self.derived_from is None:
            if self.classification is None:
                raise ValueError("classification is required with a storageLocation")
            return self
        if self.checksum is not None or self.object_tags or self.size is not None:
            raise ValueError("a derived asset has no object: omit checksum, objectTags and size")
        return self

    @model_validator(mode="after")
    def _source_location_contract(self) -> RegisterAssetRequest:
        """A source Location (``provider: source``) must satisfy its contract.

        It names a source, not an object, so there are no bytes to checksum and no
        object tags to read; and it belongs to the connector that watches the source,
        so ``connectorId`` is required. The stored locator is the normalised contract
        locator only (see :mod:`domain.source_location`).
        """
        loc = self.storage_location
        if loc is None or not loc.is_source:
            return self
        try:
            loc.locator = normalize_source_locator(loc.provider, loc.uri, loc.locator)
        except SourceLocationInvalid as exc:
            raise ValueError(f"storageLocation: {exc}") from exc
        if not self.connector_id:
            raise ValueError("a source location is registered by its connector: connectorId")
        if self.checksum is not None or self.object_tags:
            raise ValueError("a source location has no object: omit checksum and objectTags")
        loc.bind_source(self.connector_id)
        return self

    # Multipart-upload intake (S3 GetPart). An adapter that read the FIRST PART of
    # an upload that has not completed registers with ``upload_status=in_progress``
    # (wire: ``uploadStatus``) and its ``upload_id`` (wire: ``uploadId``). The asset
    # is minted with a ``receiving`` Location and never starts pipelines — the
    # object does not exist yet, so no pipeline could read it. The completion
    # registration of the same storage_uri finalizes that Location instead of
    # versioning it. ``upload_id`` alone (no status) is informational: the
    # completion event of a GA S3 notification carries it.
    upload_id: str | None = Field(default=None, max_length=1024)
    upload_status: Literal["in_progress"] | None = None
