"""Pydantic response models for the Assets API.

BaseResponse uses ``extra="ignore"`` so DynamoDB structural keys (PK, SK, GSI*)
never leak into responses, and ``alias_generator=to_camel`` emits camelCase.
"""

from __future__ import annotations

from typing import Any

from domain.source_location import safe_locator
from domain.technical import technical_formats
from pydantic import Field, field_validator, model_serializer, model_validator

from shared_utilities.models import BaseRequest, BaseResponse


def _plain(value):
    """``Decimal`` → ``int``/``float`` throughout a nested stored document."""
    from decimal import Decimal

    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


class MentionTargetRequest(BaseRequest):
    """A resolved @mention target on an inbound comment (user or team id)."""

    kind: str  # "user" | "team"
    id: str


class CreateCommentRequest(BaseRequest):
    """Body for ``POST /assets/<asset_id>/comments`` (root or reply).

    ``subject`` is the platform ref the comment is attached to:
    the whole asset (the default when omitted) or an asset segment of it. A subject
    naming another asset is refused by the route.
    """

    body: str
    parent_comment_id: str | None = None
    mentions: list[MentionTargetRequest] = Field(default_factory=list)
    subject: dict[str, Any] | None = None
    #: Retry key: the same key, subject and author returns the first comment.
    idempotency_key: str | None = Field(default=None, max_length=128)
    #: Display label for the author ("Pipeline: <name>"). Service callers only.
    author_label: str | None = Field(default=None, max_length=120)


class UpdateCommentRequest(BaseRequest):
    """Body for ``PUT /assets/<asset_id>/comments/<comment_id>`` (edit own body).

    ``subject`` names the thread the comment is in (default: the whole asset).
    """

    body: str
    subject: dict[str, Any] | None = None


class LocationResponse(BaseResponse):
    """One physical copy of a component (region/tier). Excludes DynamoDB keys."""

    location_id: str
    component_id: str | None = None
    provider: str = "s3"
    root_id: str | None = None
    key: str | None = None
    uri: str
    #: The provider's version of the object these bytes are (an S3 version id).
    object_version_id: str | None = None
    storage_class: str | None = None
    storage_status: str | None = None
    #: Storage tiering. The Files rail derives its tier pill
    #: from the asset tree, so the three fields the derivation needs travel with each
    #: Location: Intelligent-Tiering's access tier (decides whether an IT object is
    #: offline), the `medialake-tier` tag last written (a colder move waiting for the
    #: lifecycle rule reads as `queued`), and the restored copy's expiry. Found live:
    #: without them a queued move showed no pill at all after a refresh.
    access_tier: str | None = None
    tier_tag: str | None = None
    restore_expiry: str | None = None
    region: str | None = None
    # 'managed' (the Derived bucket, served through /media/*) or 'connector' (a bucket the
    # media distribution does not serve). Surfaced because a client cannot otherwise tell
    # which of its locations are deliverable: the Files panel offers playback per file, and
    # without this it would either hide the control on managed bytes it could serve, or offer
    # it on connector bytes and hand the reader a 403. Its previous absence was already being
    # worked around — see the thumbnailPath derivation in the get_asset route, which exists
    # because callers could not derive managed-ness themselves.
    origin: str | None = None
    # The source a SOURCE Location names (``{sourceRef, ...connector hints}``),
    # shown only when it satisfies the location contract — never for an S3 Location,
    # whose locator is internal bookkeeping (and is then omitted from the payload).
    locator: dict | None = None
    #: The multipart upload that produced (or, while ``storage_status`` is ``receiving``,
    #: is still producing) these bytes. Present only for S3 GetPart first-part intake.
    upload_id: str | None = None

    @model_validator(mode="after")
    def _safe_locator(self) -> LocationResponse:
        self.locator = safe_locator(self.provider, self.uri, self.locator)
        return self

    @model_serializer(mode="wrap")
    def _omit_absent_locator(self, handler):
        data = handler(self)
        if data.get("locator", ...) is None:
            data.pop("locator")
        return data


class ComponentSourceRenditionResponse(BaseResponse):
    """What the provider said about one part of a rendition."""

    external_id: str
    provider_facts: dict | None = None


class SourceRenditionResponse(BaseResponse):
    """A rendition's own block: the provider's description of it."""

    external_id: str
    label: str | None = None
    description: str | None = None
    state: str | None = None
    timerange: dict | None = None
    created_at: str | None = None
    updated_at: str | None = None
    observed_at: str | None = None
    playing: bool | None = None
    playback_ref: str | None = None
    provider_facts: dict | None = None

    @field_validator("provider_facts", "timerange", mode="before")
    @classmethod
    def _plain_numbers(cls, value):
        return _plain(value)


class ComponentResponse(BaseResponse):
    """One essence unit (file / sequence / segments) with its locations."""

    component_id: str
    kind: str | None = None
    #: The component's role in its representation (``video.{id}`` on a rendition).
    role: str | None = None
    #: ``removed`` only on a removed rendition's components.
    status: str | None = None
    source_rendition: ComponentSourceRenditionResponse | None = None
    layout: str | None = None
    sequence: dict | None = None
    content_hash: str | None = None
    # File format (mp4, mxf, vtt, …) — stored at registration; surfaced for the
    # Files deck's format tags.
    format: str | None = None
    locations: list[LocationResponse] = Field(default_factory=list)


class OriginalSourceResponse(BaseResponse):
    """⭑ original marker — creation provenance of the connector-discovered rep."""

    provider: str | None = None
    connector_id: str | None = None
    classified_as: str | None = None


class VersionSummaryResponse(BaseResponse):
    """The current version's label and the number of versions, for a collapsed card."""

    current_label: str | None = None
    version_count: int


class RepresentationResponse(BaseResponse):
    """A usable variant (purposes + structure + technical) with its components."""

    representation_id: str
    purposes: list[str] = Field(default_factory=list)
    structure: str | None = None
    #: ``active`` | ``removed`` (a removed source rendition is still shown).
    status: str | None = None
    technical: dict = Field(default_factory=dict)
    #: ``{key: {type, unit}}`` for the top-level ``technical`` keys with a declared format
    #: (``domain.technical.TECHNICAL_KEY_FORMATS``), so a screen formats a quantity by its
    #: declared unit rather than by its name. A key with no declared format is absent.
    technical_formats: dict = Field(default_factory=dict)
    #: Present on a source rendition only.
    source_rendition: SourceRenditionResponse | None = None
    size_bytes: int | None = None
    #: The current version's id; the other versions come
    #: from ``GET .../representations/{id}/versions``.
    current_version_id: str | None = None
    #: The current version's label and the version count, computed at the
    #: representation's current version set; ``None`` when not known for it (or when
    #: ``asAtEdition`` pins another version).
    version_summary: VersionSummaryResponse | None = None
    #: For a derivative: the source version it was made from (``freshness``).
    freshness: dict | None = None
    derived_from: dict | None = None
    effective_storage_class: str | None = None
    effective_storage_status: str | None = None
    original_source: OriginalSourceResponse | None = None
    #: The ONE provenance stamp recorded when the representation was registered
    #: (contract ``provenance``): for a saved generation the model by its name when
    #: written, the prompt as sent (capped), the parameters, the sources and the
    #: user who saved it. Readable by whoever can read the asset; the asset detail
    #: page renders it without a second call. ``None`` for pre-stamp rows.
    provenance: dict | None = None
    components: list[ComponentResponse] = Field(default_factory=list)

    @field_validator("provenance", "technical", mode="before")
    @classmethod
    def _plain_numbers(cls, value):
        """DynamoDB hands numbers back as ``Decimal``; the contract's are JSON numbers
        (``inlinePrompt.length``, ``hops``, a parameter's ``seed``). Serialized as-is
        they would read back as strings."""
        return _plain(value)

    @model_validator(mode="after")
    def _declare_technical_formats(self):
        """Fill ``technical_formats`` from the map just read: one place, never stored."""
        self.technical_formats = technical_formats(self.technical)
        return self


class RelationshipResponse(BaseResponse):
    """A cross-asset relationship edge (ATTACHES_TO / GROUPED_WITH / DERIVED_FROM / …)."""

    edge_type: str
    target_asset_id: str
    metadata: dict = Field(default_factory=dict)


class AssetTreeResponse(BaseResponse):
    """Nested four-axis tree for the asset detail read.

    Built via ``from_tree(dict)`` over the assembled single-table rows;
    ``extra="ignore"`` strips DynamoDB keys at every nesting level.
    """

    asset_id: str
    title: str | None = None
    asset_type: str | None = None
    status: str | None = None
    # Master-px thumbnail art-direction rect.
    thumbnail_crop: dict | None = None
    effective_storage_class: str | None = None
    effective_storage_status: str | None = None
    #: The file whose tags are the asset's global metadata (technical and embedded values).
    #: Absent when the asset has no source file yet.
    source_representation_id: str | None = None
    compliance_status: str | None = None
    projects: list[str] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None
    # Who added the asset. Stored on the row since registration, never projected:
    # `extra="ignore"` stripped them along with the DynamoDB keys, so the detail
    # page's "Added by" read `—` for every asset and the frontend's `createdBy:
    # string` described a field that never arrived.
    #
    # `created_by` is the empty string for a connector-discovered asset (the S3
    # connector registers with no user), so `connector_id` is carried too: the
    # honest author of an ingested asset is the connector, and a reader shown
    # nothing cannot tell "nobody recorded it" from "a machine did it".
    created_by: str | None = None
    updated_by: str | None = None
    connector_id: str | None = None
    representations: list[RepresentationResponse] = Field(default_factory=list)
    relationships: list[RelationshipResponse] = Field(default_factory=list)

    @classmethod
    def from_tree(cls, tree: dict) -> AssetTreeResponse:
        return cls.model_validate(tree)


class ShareLinkResponse(BaseResponse):
    """Response for share-link sub-resources (stored on the asset core)."""

    link_id: str
    asset_id: str
    #: What the link shares — this asset or a segment of it (canonical ref shape).
    subject: dict[str, Any]
    subject_key: str
    created_at: int | str | None = None
    created_by: str | None = None
    expires_at: int | str | None = None
    allow_download: bool = True
    has_password: bool = False
    view_count: int = 0
    active: bool = True
    #: The pipeline that made the link; ``None`` for a link a person made.
    pipeline_id: str | None = None
