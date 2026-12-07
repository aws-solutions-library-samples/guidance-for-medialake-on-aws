from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from pydantic import Field, PrivateAttr, StringConstraints, field_validator

from shared_utilities.models import BaseRequest

if TYPE_CHECKING:  # the request models load without the rest of the assets domain
    from domain.storage_roots import ResolvedLocation

#: An object key, kept byte for byte: S3 keys may carry leading or trailing spaces, so
#: the request model's whitespace stripping must not touch them. S3 caps keys at 1024
#: bytes; the validator below checks the encoded length.
ObjectKey = Annotated[str, StringConstraints(strip_whitespace=False, min_length=1, max_length=1024)]


class LocationNotResolved(RuntimeError):
    """A Location was used before the route resolved it against its storage root."""


class StorageRefIn(BaseRequest):
    """Where an object is: a storage root and a key.

    Wire: ``{rootId, key, objectVersionId?, storageClass?}``. ``objectVersionId`` is the
    provider's version of the object (an S3 version id); ``versionId`` elsewhere means a
    catalog version. ``rootId`` is a connector id or
    a reserved managed root (``managed:derived``, ``managed:media-assets``,
    ``managed:pipeline-data``); ``key`` is the full provider key (for S3, relative to the
    bucket, not to the root's prefix). A caller never names a bucket or a URI: the route
    resolves the root for the tenant (:meth:`bind`) and derives them.
    """

    root_id: str = Field(min_length=1, max_length=256)
    key: ObjectKey
    object_version_id: str | None = Field(default=None, max_length=1024)
    # Real storage class observed at intake (wire: storageClass). Absence/STANDARD is
    # the safe default.
    storage_class: str = "STANDARD"

    _resolved: ResolvedLocation | None = PrivateAttr(default=None)

    @field_validator("key")
    @classmethod
    def _key_fits_s3(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 1024:
            raise ValueError("key must be at most 1024 bytes")
        return value

    def bind(self, resolved: ResolvedLocation) -> None:
        if (resolved.root_id, resolved.key) != (self.root_id, self.key):
            raise ValueError("resolved location does not match the request")
        self._resolved = resolved

    @property
    def resolved(self) -> ResolvedLocation:
        if self._resolved is None:
            raise LocationNotResolved(f"location {self.root_id}:{self.key!r} was not resolved")
        return self._resolved

    @property
    def provider(self) -> str:
        return self.resolved.provider

    @property
    def uri(self) -> str:
        return self.resolved.uri

    @property
    def origin(self) -> str:
        return self.resolved.origin


class LocationIn(StorageRefIn):
    """One Location of a component (``POST /assets/{id}/representations``, components)."""


def location_fields(loc: StorageRefIn) -> dict:
    """The stored identity of a resolved Location: its root and key, plus what the
    server derived from the root (provider, canonical uri, delivery origin)."""
    resolved = loc.resolved
    fields = {
        "root_id": resolved.root_id,
        "key": resolved.key,
        "object_version_id": resolved.object_version_id,
        "provider": resolved.provider,
        "uri": resolved.uri,
        "origin": resolved.origin,
    }
    # A source location (``provider: source``) also stores its contract locator.
    locator = getattr(loc, "locator", None)
    if locator:
        fields["locator"] = locator
    return fields


class ComponentIn(BaseRequest):
    kind: str
    layout: str = "single"
    content_hash: str | None = None
    # Dedup hash algorithm that produced content_hash. Per-connector (S3 = CRC64NVME);
    # the asset service does not assume one — (algorithm, value) is the dedup key.
    checksum_algorithm: str = "CRC64NVME"
    format: str | None = None
    # Functional role of the component within its representation, as
    # ``<slot>[.<discriminator>]`` — see domain.roles. The slot must be legal for the
    # representation's structure, and the role DERIVES the component id, so writing the
    # same role twice targets the same component rather than appending a duplicate.
    # Optional only for a single_file representation carrying exactly one component,
    # where "primary" is the sole legal slot and is therefore derived, not guessed.
    role: str | None = None
    # This component's own essence size. The representation's total is the SUM of these,
    # so a component added later keeps the total true; a representation whose components
    # do not all report a size reports None rather than an undercount.
    size_bytes: int | None = None
    # `channel_layout` is DELIBERATELY ABSENT.
    #
    # A channel layout is a property of one audio TRACK, and a component can carry
    # several. Accepting it here forced a component-level answer to a per-track
    # question, so the value was either one track's layout presented as the
    # component's, or a rollup that describes no track at all — and a caller
    # reading `"5.1"` off a component has no way to tell which.
    #
    # Its one home is the track, resolved by the Tier 2 discriminator
    # `(representation_id, component_id, track_type, stream_order)`,
    # where the question "what is THIS track's layout" has exactly one answer.
    #
    # `format` and `content_hash` stay: delivery needs the former and dedup needs
    # the latter, and both are genuinely component-level facts.
    sequence: dict | None = None
    locations: list[LocationIn] = Field(default_factory=list)


class ProducedByIn(BaseRequest):
    kind: str = "node_run"
    pipeline_run_id: str | None = None
    node_run_id: str | None = None
    node_instance_id: str | None = None
    node_version: str | None = None
    #: Provenance-contract generation contributions for a model-produced
    #: representation (the SDK's resolved list). Stamped, never an identity.
    contributions: list[dict] | None = None

    #: Wire names for the event payload. ``produced_by`` is the one nested object
    #: whose keys the contract pins as camelCase
    #: (``contracts/events/common.defs.schema.json#/$defs/producedBy``), because
    #: it is shared verbatim across domains rather than being an API response
    #: body. A plain ``model_dump()`` emits snake_case, which every camelCase
    #: consumer then silently misses — that mismatch is why the Entity Service's
    #: ``PRODUCED_BY``/``GENERATED`` edge projection never fired.
    _EVENT_KEYS = {
        "contributions": "contributions",
        "pipeline_run_id": "pipelineRunId",
        "node_run_id": "nodeRunId",
        "node_instance_id": "nodeInstanceId",
        "node_version": "nodeVersion",
    }

    def to_event_dict(self) -> dict:
        """Contract-shaped ``produced_by`` payload (camelCase nested keys).

        ``kind`` stays as-is (it is a single word) and ``None`` values are dropped,
        so an absent id is absent rather than present-and-null — the schema's
        ``if kind == node_run then require nodeRunId`` rule keys off presence.
        """
        dumped = self.model_dump(exclude_none=True)
        return {self._EVENT_KEYS.get(key, key): value for key, value in dumped.items()}


class DerivedFromIn(BaseRequest):
    """The representation (and its version) these bytes were made from.

    Wire: ``{representationId, versionId?, assetId?}``. One spelling, validated here
    and stored snake_case. ``versionId`` is the catalog version of the
    source the render was made from; it picks the derivative's slot.
    """

    representation_id: str = Field(..., min_length=1, max_length=128)
    version_id: str | None = Field(default=None, max_length=64)
    asset_id: str | None = Field(default=None, max_length=128)

    def stored(self) -> dict:
        return {k: v for k, v in self.model_dump().items() if v is not None}


class RegisterRepresentationRequest(BaseRequest):
    purposes: list[str]
    # Optional client-supplied id. When omitted the service generates one
    # (`rep-{8hex}`). Producers that must know the id before writing the object
    # (identity-addressed derived keys) supply it; also gives register idempotency.
    representation_id: str | None = None
    structure: str = "single_file"
    technical: dict = Field(default_factory=dict)
    # Total essence size in bytes for this representation (intake-supplied).
    size_bytes: int | None = None
    derived_from: DerivedFromIn | None = None
    produced_by: ProducedByIn | None = None
    components: list[ComponentIn] = Field(default_factory=list)
