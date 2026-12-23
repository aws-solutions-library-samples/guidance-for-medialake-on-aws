"""Pydantic response models for the Entities API."""

from __future__ import annotations

from typing import Any, Literal

from domain.graph_models import ScoredEntity
from domain.relationship_identity import open_identity_missing
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from shared_utilities.models import BaseRequest, BaseResponse


def _plain(value: Any) -> Any:
    """DynamoDB ``Decimal`` → JSON number throughout a stored document.

    The provenance stamp's numbers (``hops``, a prompt ``version``, an inline
    prompt's ``length``) otherwise serialize as strings, and a reader that counts
    with them — a plural label — gets ``"3"``.
    """
    from decimal import Decimal

    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _int_or_none(value: Any) -> int | None:
    """``int(value)``, or ``None`` when absent (DynamoDB numbers arrive as Decimal)."""
    return None if value is None else int(value)


class SemanticSearchHit(BaseResponse):
    """A single semantic search result item.

    Wraps :class:`domain.graph_models.ScoredEntity` for serialization with the
    standard :class:`BaseResponse` camelCase alias generator.
    """

    entity_id: str
    name: str
    entity_type: str
    score: float

    @classmethod
    def from_domain(cls, scored: ScoredEntity) -> SemanticSearchHit:
        """Convert a ScoredEntity domain model into an API response item."""
        return cls(
            entity_id=scored.entity_id,
            name=scored.name,
            entity_type=scored.entity_type,
            score=scored.score,
        )


class EdgeTimeRange(BaseResponse):
    """One ``{startTime, endTime}`` entry of an edge's ``parts``, times verbatim."""

    start_time: float | str | None = None
    end_time: float | str | None = None


class PrimaryAssetEdge(BaseResponse):
    """The asset -> entity edge behind an entity's primary asset — see
    :attr:`EntityDetailResponse.primary_asset_edge`."""

    relationship_id: str
    relationship_type: str
    #: Seconds into the asset. Copied VERBATIM from the edge's ``metadata.startTime``
    #: / ``metadata.endTime`` — number or numeric string, whatever the producer wrote;
    #: the client's one edge-time parser (``edgeTimeToSeconds``) owns the coercion, so
    #: the header and the asset section cannot disagree about where the interview is.
    start_time: float | str | None = None
    end_time: float | str | None = None
    #: Where the guest's first turn starts (``metadata.guestStartTime``), verbatim. An
    #: interview's links open here while the range still starts at ``start_time``.
    guest_start_time: float | str | None = None
    #: The sub-ranges inside the edge's range (``metadata.parts``), at most 16 — an
    #: interview broken by an ad, or a story's parts in one hour.
    parts: list[EdgeTimeRange] | None = Field(default=None, max_length=16)


class EntityDetailResponse(BaseResponse):
    """A canonical entity detail payload (read from DynamoDB, the authoritative
    source).

    Serializes with the standard :class:`BaseResponse` camelCase alias
    generator. ``from_item`` maps a DynamoDB item (snake_case storage
    attributes, with camelCase fallbacks) onto the response; unknown
    attributes are dropped. Formatting is intentionally loose for V1.
    """

    entity_id: str
    entity_type_id: str | None = None
    name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    external_ids: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    status: str | None = None
    confidence: float | None = None
    origin: str | None = None
    #: Identity model. Present on every entity
    #: response, not just people: a null identityKind is how a location reads, and
    #: a consumer that has to guess whether a field exists is a consumer that will
    #: guess wrong.
    identity_kind: str | None = None
    lifecycle_state: str | None = None
    verification_state: str | None = None
    merged_into: str | None = None
    #: Set only on a keyed create (``mintKey``) that converged on a MERGED entity: the
    #: merged id the key derives. The response body is then the survivor. Never stored.
    resolved_from: str | None = None
    #: The CORE version this read reflects. Send it back as ``expectedVersion`` on
    #: PATCH to refuse a write over a change you have not seen.
    core_version: int | None = None
    #: Trash: when it was deleted, by whom, and when it purges.
    deleted_at: str | None = None
    deleted_by: str | None = None
    purge_at: str | None = None
    asset_count: int = 0
    relationship_count: int = 0
    #: The linked asset representing this entity visually (entity cards, the
    #: detail header's key-art fallback). Auto-assigned on first asset link,
    #: re-pointed to the oldest remaining link when the primary is unlinked,
    #: and human-overridable via ``PUT /entities/{id}/primary-asset``. See
    #: ``domain/primary_asset.py`` for the lifecycle rules.
    primary_asset_id: str | None = None
    #: Read-time resolved display image: the type's ``thumbnail_field``
    #: binding (explicit key art) when it resolves, else the primary asset's
    #: ``source_display.thumbnail`` from the asset-sourced edge, else
    #: ``None`` (the client renders its monogram). NOT stored on the item —
    #: routes attach it via ``routes/thumbnail_resolution.py``, so it is
    #: always as fresh as the projection, never a stale denormalized copy.
    thumbnail: str | None = None
    #: The primary asset's type (``video`` / ``audio`` / ``image`` / …) WHEN the
    #: thumbnail above came from the primary asset — what lets a card render
    #: TYPED art (a video primary arms the pooled inline player instead of
    #: painting a still). ``None`` when the art is explicit key art (a curated
    #: image, never playable) or when there is no art at all. Attached beside
    #: ``thumbnail`` by the same resolver; the playable URL itself is
    #: deliberately NOT here — the client resolves it lazily per armed card via
    #: ``POST /assets/{id}/resolve``, the one source of truth for playability.
    thumbnail_asset_type: str | None = None
    #: The asset -> entity EDGE behind ``primary_asset_id``, when one exists: its
    #: relationship type and the in/out point the producer wrote on it
    #: (``startTime`` / ``endTime``, seconds — the key the news-persona pipeline
    #: writes onto ``contains-interview``). What lets the detail header CUE the
    #: primary video to the interview rather than to the file's opening shot. The
    #: edge is the authority for WHERE in the asset this entity is; the entity's own
    #: metadata may echo it but is not what a player should seek on. ``None`` when
    #: there is no primary asset, no edge from it (a human-overridden primary need
    #: not be linked), or the edge carries no time. Attached by the detail route,
    #: never stored.
    primary_asset_edge: PrimaryAssetEdge | None = None
    #: The ONE provenance stamp recorded when the entity was created (contract
    #: ``provenance``): actor, verified writer run, every model call whose output
    #: named it — each name as it was when written. ``None`` for a hand-made entity
    #: created before stamping, or one the caller created without a run.
    provenance: dict[str, Any] | None = None
    created_at: str | None = None
    created_by: str | None = None
    updated_at: str | None = None
    updated_by: str | None = None

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> EntityDetailResponse:
        """Map a DynamoDB entity item onto the response model.

        The ``or item.get("camelCase")`` fallbacks are DEFENSIVE ONLY: every
        writer (the repository, the entity indexer) persists snake_case, and no
        known row or index document has ever carried the camelCase spellings —
        they were added with the pattern, not for observed data. They are kept
        because rows outlive deployments and a response mapper is the wrong
        place to discover an ancient spelling the hard way; do not read them as
        evidence of a second live row shape, and do not extend the pattern to
        new fields without a concrete source that produces camelCase.
        """
        return cls(
            entity_id=item.get("entity_id") or item.get("entityId") or "",
            entity_type_id=item.get("entity_type_id") or item.get("entityTypeId"),
            name=item.get("name"),
            aliases=item.get("aliases") or [],
            external_ids=item.get("external_ids") or item.get("externalIds") or {},
            metadata=_plain(item.get("metadata")) or {},
            status=item.get("status"),
            confidence=item.get("confidence"),
            origin=item.get("origin"),
            identity_kind=item.get("identity_kind") or item.get("identityKind"),
            lifecycle_state=item.get("lifecycle_state") or item.get("lifecycleState"),
            verification_state=(item.get("verification_state") or item.get("verificationState")),
            merged_into=item.get("merged_into") or item.get("mergedInto"),
            resolved_from=item.get("resolved_from"),
            core_version=_int_or_none(item.get("core_version")),
            deleted_at=item.get("deleted_at"),
            deleted_by=item.get("deleted_by"),
            purge_at=item.get("purge_at"),
            asset_count=int(item.get("asset_count") or item.get("assetCount") or 0),
            relationship_count=int(
                item.get("relationship_count") or item.get("relationshipCount") or 0
            ),
            primary_asset_id=item.get("primary_asset_id") or item.get("primaryAssetId"),
            provenance=_plain(item.get("provenance")) or None,
            created_at=item.get("created_at") or item.get("createdAt"),
            created_by=item.get("created_by") or item.get("createdBy"),
            updated_at=item.get("updated_at") or item.get("updatedAt"),
            updated_by=item.get("updated_by") or item.get("updatedBy"),
        )


class EntityTypeFieldDisplayResponse(BaseResponse):
    """One entry of a type's display list: a field name and its state."""

    name: str
    show: Literal["card", "more", "hidden"] = "card"


def _value_names_wire(triples: Any) -> dict[str, dict[str, str]]:
    """Flat ``(value, locale, text)`` triples back to ``{value: {locale: text}}``."""
    names: dict[str, dict[str, str]] = {}
    for value, locale, text in triples or ():
        names.setdefault(value, {})[locale] = text
    return names


class EntityTypeFieldFormatResponse(BaseResponse):
    """One field's declared type and unit: what a card formats a value by."""

    type: str
    unit: str | None = None
    #: For an enum field: ``{value: {locale: text}}``, the display name of each value. Empty for
    #: any other field.
    value_names: dict[str, dict[str, str]] = Field(default_factory=dict)


class EntityTypePresentationResponse(BaseResponse):
    """The projected Presentation Block on an entity-type catalog entry.

    A NESTED object rather than four flat fields, so "this type has no
    Presentation Block" is one ``null`` on the wire instead of four absent keys
    — which is what the entity page's "fall back to type-name identity" branch
    keys off.

    Field-role pointers name a field; they are never the value. ``color`` is
    authored and unvalidated (the Schema Service permits any string), so a
    consumer must treat it as data, not as a paintable token.

    ``list_columns`` is the ordered summary-column list the Entities-surface card renders.
    Also pointers, also never values, and the ORDER is the author's
    decision — a consumer that sorts it has thrown away the only thing it says. Empty
    means "this type named no columns", which is a real answer and not the same as having
    no Block: a Block carrying only columns is still a Block, and ``is_empty`` counts it.
    """

    title_field: str | None = None
    subtitle_field: str | None = None
    thumbnail_field: str | None = None
    color: str | None = None
    list_columns: list[str] = Field(default_factory=list)
    #: The geo display role (the type's ``geoPoint``); a pointer, never a value.
    geo_field: str | None = None
    #: The order a detail card draws the type's fields in, each with its state (``card``,
    #: ``more`` or ``hidden``). Display only: it changes no read, search or write. Empty
    #: means every field is a card row. The order is the author's, so a consumer must not
    #: sort it.
    field_display: list[EntityTypeFieldDisplayResponse] = Field(default_factory=list)
    #: Field name to ``{type, unit}``, from the live version's field summary. A card formats a
    #: value by this, never by the field's name. Empty when the row has no summary.
    field_formats: dict[str, EntityTypeFieldFormatResponse] = Field(default_factory=dict)
    #: What a card does with a value the type does not name: ``more`` or ``hidden``.
    unnamed_keys: Literal["more", "hidden"] = "more"


class EntityTypeResponse(BaseResponse):
    """A single entity-type catalog entry for ``GET /entities/types``.

    Serializes with the standard camelCase alias generator. ``id`` is the slug
    used as an entity's ``entityTypeId``; ``pluralDisplayName`` drives the list
    section header; ``origin`` is ``system`` or ``tenant``.

    ``presentation`` is the projected Presentation Block, or ``None`` when the
    source schema declares none. It is an ADDITIVE second read path: the
    Capabilities Contract keeps exposing the same ``presentation.title_field``
    under the name ``displayField``, and the two must never disagree.
    """

    id: str
    display_name: str
    plural_display_name: str
    icon: str
    origin: str
    status: str
    source_schema_id: str | None = None
    presentation: EntityTypePresentationResponse | None = None
    #: External ontology CURIEs (``omc:NarrativeLocation``) — informational.
    ontology_refs: list[str] = []

    @classmethod
    def from_domain(cls, entity_type: Any) -> EntityTypeResponse:
        """Convert an :class:`domain.entity_types.EntityType` into a response."""
        presentation = getattr(entity_type, "presentation", None)
        return cls(
            id=entity_type.id,
            display_name=entity_type.display_name,
            plural_display_name=entity_type.plural_display_name,
            icon=entity_type.icon,
            origin=entity_type.origin,
            status=entity_type.status,
            source_schema_id=entity_type.source_schema_id,
            ontology_refs=list(getattr(entity_type, "ontology_refs", ()) or ()),
            presentation=(
                EntityTypePresentationResponse(
                    title_field=presentation.title_field,
                    subtitle_field=presentation.subtitle_field,
                    thumbnail_field=presentation.thumbnail_field,
                    color=presentation.color,
                    # `list(...)` because the domain holds a tuple (frozen dataclass) and
                    # the wire model holds a list. The ORDER survives that conversion,
                    # which is the only property of this field that matters.
                    list_columns=list(getattr(presentation, "list_columns", ()) or ()),
                    geo_field=getattr(presentation, "geo_field", None),
                    field_display=[
                        EntityTypeFieldDisplayResponse(name=name, show=show)
                        for name, show in getattr(presentation, "field_display", ()) or ()
                    ],
                    field_formats={
                        name: EntityTypeFieldFormatResponse(
                            type=field_type, unit=unit, value_names=_value_names_wire(triples)
                        )
                        for name, field_type, unit, triples in getattr(
                            presentation, "field_formats", ()
                        )
                        or ()
                    },
                    unnamed_keys=getattr(presentation, "unnamed_keys", "more"),
                )
                if presentation is not None
                else None
            ),
        )


class EntityFacetCountResponse(BaseResponse):
    """Default-visible count for one entity type."""

    entity_type_id: str
    count: int = Field(ge=0)


class EntityFieldValueCount(BaseResponse):
    """How many matching entities hold one value of a metadata field."""

    value: str | float | bool
    count: int = Field(ge=0)


class EntityFieldFacet(BaseResponse):
    """One queryable metadata field of an entity type, with its value counts.

    ``values`` is empty for a field that is sortable but not filterable.
    """

    name: str
    type: str
    filterable: bool
    sortable: bool
    values: list[EntityFieldValueCount] = Field(default_factory=list)


class EntityFacetsResponse(BaseResponse):
    """Tenant entity counts from the asynchronous search projection.

    With ``?type=``, ``fields`` lists that type's filterable and sortable metadata fields
    with value counts under the request's ``field.<name>`` filters, and ``matching`` is
    how many entities of the type match them all.
    """

    total: int = Field(ge=0)
    by_type: list[EntityFacetCountResponse] = Field(default_factory=list)
    entity_type: str | None = None
    fields: list[EntityFieldFacet] | None = None
    matching: int | None = None


class RelationshipTypeResponse(BaseResponse):
    """A single relationship-type catalog entry for ``GET /entities/relationship-types``.

    Serializes with the standard camelCase alias generator. ``id`` is the slug
    used as the ``relationshipType`` at link time (and the typed graph edge
    label); ``sourceTypes`` / ``targetTypes`` / ``cardinality`` / ``allowCircular``
    are the contract the link UI uses to constrain the picker and that the
    Entity Service enforces at link time.

    ``endpointConstraints`` is what lets the picker be correct rather than merely
    type-correct: for ``portrays`` the type-level contract says ``person →
    person``, and only the constraint says the target must be a character. A UI
    that filtered on types alone would offer every person in the tenant and then
    422 on submit.
    """

    id: str
    display_name: str
    reverse_label: str
    source_types: list[str]
    target_types: list[str]
    cardinality: str
    allow_circular: bool
    endpoint_constraints: dict[str, Any] = {}
    hierarchy: bool = False
    origin: str
    status: str
    source_schema_id: str | None = None
    #: Legal ``(source, target)`` pairings, each ``{source, target, edgeValues}``.
    #: A picker narrows its candidate types by the PAIR, not by the two lists
    #: independently — otherwise ``depicts`` from a location would offer characters.
    #:
    #: The pair's own keys are spelled for the wire HERE because the list route skips the
    #: recursive snake→camel converter (``convert_case=False``) — deliberately, so the
    #: authored field names inside ``edgeValues`` arrive exactly as declared.
    endpoint_pairs: list[dict[str, Any]] = []
    ontology_refs: list[str] = []
    #: The contract's EDGE fields, each ``{name, displayName, type, allowedValues,
    #: required, editable, systemDefined}``, spelled for the wire here for the same reason
    #: as ``endpointPairs``. ``null`` — not ``[]`` — when the projection carries no summary,
    #: so a client tells "declares no edge fields" from "not known".
    edge_fields: list[dict[str, Any]] | None = None

    @classmethod
    def from_domain(cls, relationship_type: Any) -> RelationshipTypeResponse:
        """Convert a :class:`domain.relationship_types.RelationshipType` into a response."""
        summaries = getattr(relationship_type, "edge_fields", None)
        return cls(
            id=relationship_type.id,
            display_name=relationship_type.display_name,
            reverse_label=relationship_type.reverse_label,
            source_types=relationship_type.source_types,
            target_types=relationship_type.target_types,
            cardinality=relationship_type.cardinality,
            allow_circular=relationship_type.allow_circular,
            endpoint_constraints=dict(relationship_type.endpoint_constraints or {}),
            hierarchy=relationship_type.hierarchy,
            origin=relationship_type.origin,
            status=relationship_type.status,
            source_schema_id=relationship_type.source_schema_id,
            endpoint_pairs=[
                {
                    "source": pair.get("source"),
                    "target": pair.get("target"),
                    "edgeValues": dict(pair.get("edge_values") or {}),
                }
                for pair in (relationship_type.endpoint_pairs or [])
            ],
            ontology_refs=list(relationship_type.ontology_refs or ()),
            edge_fields=(
                None
                if summaries is None
                else [
                    {
                        "name": summary.name,
                        "displayName": summary.display_name or summary.name,
                        "type": summary.type,
                        "allowedValues": (
                            list(summary.allowed_values) if summary.allowed_values else None
                        ),
                        "required": summary.required,
                        "editable": summary.editable,
                        "systemDefined": summary.system_defined,
                    }
                    for summary in summaries
                ]
            ),
        )


class ProducedByRequest(BaseRequest):
    """Run provenance ONLY — never identity (the actor derives from the context).

    ``run_id`` is the writing node run (verified server-side against the Pipelines
    service); ``contributions`` are the provenance contract's generation
    contributions for the created record. A write with no run cannot claim a model.
    """

    run_id: str | None = None
    contributions: list[dict[str, Any]] | None = None


class CreateRelationshipRequest(BaseRequest):
    """Body for ``POST /entities/{id}/relationships`` and each inline ``relationships[]``
    item on ``POST /entities`` (camelCase on the wire).

    The path/owning entity is the **source**; ``targetEntityId`` is the target.
    ``metadata`` is the typed edge metadata (validated against the relationship
    type's edge schema is a planned follow-up).
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    relationship_type: str = Field(min_length=1, max_length=100)
    target_entity_id: str = Field(min_length=1, max_length=200)
    metadata: dict[str, Any] = Field(default_factory=dict)
    #: Provenance of the link (contract ``provenance`` is built server-side).
    produced_by: ProducedByRequest | None = None

    @model_validator(mode="after")
    def _open_identity_complete(self) -> CreateRelationshipRequest:
        """Refuse an open-identity link (``positionIdentity: "open"``) missing a key.

        Its id is derived from ``startTime``, ``sourceAssetId`` and ``hourAssetId``
        (``domain.relationship_identity``), so a missing one would key unrelated
        live links together; the parse failure is a 400.
        """
        missing = open_identity_missing(self.metadata)
        if missing:
            raise ValueError("metadata with positionIdentity 'open' needs " + ", ".join(missing))
        return self


class RelationshipResponse(BaseResponse):
    """A typed entity↔entity relationship (read from the DynamoDB SoR item)."""

    relationship_id: str
    relationship_type: str
    source_id: str
    target_id: str
    source_type: str | None = None
    target_type: str | None = None
    direction: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    #: The ONE provenance stamp recorded on the link (contract ``provenance``).
    provenance: dict[str, Any] | None = None
    created_at: str | None = None
    created_by: str | None = None

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> RelationshipResponse:
        """Map a DynamoDB relationship item (forward or reverse) onto the response."""
        return cls(
            relationship_id=item.get("relationship_id") or "",
            relationship_type=item.get("relationship_type") or "",
            source_id=item.get("source_id") or "",
            target_id=item.get("target_id") or "",
            source_type=item.get("source_type"),
            target_type=item.get("target_type"),
            direction=item.get("direction"),
            metadata=_plain(item.get("metadata")) or {},
            provenance=_plain(item.get("provenance")) or None,
            created_at=item.get("created_at"),
            created_by=item.get("created_by"),
        )


class SetPrimaryAssetRequest(BaseRequest):
    """Body for ``PUT /entities/{id}/primary-asset`` (camelCase on the wire).

    ``assetId`` must be an asset currently LINKED to the entity — the route
    rejects anything else, because a primary that points outside the entity's
    own asset links is a display pointer nothing can resolve or clean up.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    asset_id: str = Field(min_length=1, max_length=200)
    #: The ``coreVersion`` the client last read; the batch API requires it.
    expected_version: int | None = Field(default=None, ge=1)


class CreateEntityRequest(BaseRequest):
    """Request body for ``POST /entities`` (camelCase on the wire).

    Loose for V1: only ``entityTypeId`` + ``name`` are required; aliases /
    externalIds / metadata are optional. Schema-driven metadata validation
    against the Schema Service is a later slice. An optional ``relationships[]``
    block creates the entity **and** its typed links in one call — the new
    entity is the source of each link, and each link runs the same endpoint /
    cardinality / circular enforcement as the standalone relationship route.

    ``extra="forbid"``: an unknown property is a 400, never a silent drop. It was
    ``ignore``, which meant a caller could send ``verificationState`` and get a
    201 describing an entity that had no such value — the failure mode a strict
    model exists to prevent.

    Identity fields split by whether the caller can honestly know them:

    - ``identityKind`` is a DESCRIPTION the caller legitimately has at creation.
      A user creating a ``human_person`` in the UI and ``face-resolve`` minting an
      ``unknown_recurring_identity`` use this same route.
    - ``lifecycleState`` / ``verificationState`` / ``mergedInto`` are ASSERTIONS
      ABOUT PROCESS. Accepting ``verificationState: human_confirmed`` on a create
      — from any principal — would reproduce exactly the audit hole the
      transition routes exist to close, and would do it on the one route every
      caller already has. They are declared here only so the rejection can name
      them instead of surfacing as a generic unknown-property error.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    entity_type_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=500)
    aliases: list[str] = Field(default_factory=list)
    external_ids: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    relationships: list[CreateRelationshipRequest] = Field(default_factory=list)

    #: Caller-settable. Validated against the closed vocabulary by the route.
    identity_kind: str | None = None

    #: Declared to be refused. See the class docstring.
    lifecycle_state: str | None = None
    verification_state: str | None = None
    merged_into: str | None = None

    #: Idempotency key for an unattended mint, derived from the evidence that
    #: produced it: ``{tenant}:{asset}:{run}:{cluster}``.
    #: The route derives the entity id from it so a retried ``face-resolve`` chunk
    #: converges on the same entity instead of minting a duplicate — there is no
    #: GSI to look one up by, so the id itself has to carry the key.
    mint_key: str | None = Field(default=None, max_length=512)

    #: Provenance of the creation (contract ``provenance`` is built server-side).
    produced_by: ProducedByRequest | None = None

    @model_validator(mode="after")
    def _reject_process_assertions(self) -> CreateEntityRequest:
        offenders = [
            name
            for name, value in (
                ("lifecycleState", self.lifecycle_state),
                ("verificationState", self.verification_state),
                ("mergedInto", self.merged_into),
            )
            if value is not None
        ]
        if offenders:
            raise ValueError(
                f"{', '.join(offenders)} cannot be set on create — they are derived "
                "by the service (lifecycleState from whether the entity is named, "
                "verificationState always 'unverified') and change only through "
                "POST /entities/{id}/promote, /verify or /merge"
            )
        return self


class UpdateEntityRequest(BaseRequest):
    """Request body for ``PATCH /entities/{id}`` (camelCase on the wire).

    Partial update: every field is optional and only the fields actually
    present in the request body are applied (use ``model_dump(exclude_unset=True)``
    to get the provided subset). ``status`` is intentionally **not** editable
    here — soft-delete owns the lifecycle (``DELETE /entities/{id}``).

    ``extra="forbid"``, and every identity field is refused: they are
    ``systemDefined`` on the seeded schema, so the only writers are
    ``POST /entities/{id}/promote``, ``/verify`` and ``/merge``. They are declared
    rather than left to the unknown-property path so the error names the route to
    use instead.

    ``metadata`` is refused the same way. It used
    to be accepted here as a free-form dict and written straight to the row —
    no compiled-schema validation, no editability floor, no grant check, no
    version. That was a second door around the validate → editability → grants → gate order the governed route
    enforces, and a location edit (address + coordinates) through it could
    store a geoPoint that the map could not plot. The ONE metadata writer is
    ``PATCH /entities/{id}/metadata``. ``POST /entities`` still accepts loose
    metadata at mint time — pipeline nodes (``collect-entities``,
    ``create-entity``, ``face-resolve``) depend on it — which is a separate
    debt, not this route's.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    entity_type_id: str | None = Field(default=None, min_length=1, max_length=100)
    name: str | None = Field(default=None, min_length=1, max_length=500)
    aliases: list[str] | None = None
    external_ids: dict[str, str] | None = None

    #: The ``coreVersion`` the client last read. When sent, the update applies only
    #: if the entity is still at that version (``409 VERSION_CONFLICT`` otherwise);
    #: when omitted the field-wise patch applies to the current version.
    expected_version: int | None = Field(default=None, ge=1)

    #: Declared to be refused, naming the governed route.
    metadata: dict[str, Any] | None = None

    #: All four declared to be refused, each naming its route.
    identity_kind: str | None = None
    lifecycle_state: str | None = None
    verification_state: str | None = None
    merged_into: str | None = None

    @model_validator(mode="after")
    def _reject_metadata(self) -> UpdateEntityRequest:
        if self.metadata is not None:
            raise ValueError(
                "metadata is not editable through PATCH /entities/{id}; use the "
                "governed PATCH /entities/{id}/metadata (schema-validated, versioned)"
            )
        return self

    @model_validator(mode="after")
    def _reject_identity_fields(self) -> UpdateEntityRequest:
        routes = {
            "identityKind": "POST /entities/{id}/promote",
            "lifecycleState": "POST /entities/{id}/merge (or archive)",
            "verificationState": "POST /entities/{id}/verify",
            "mergedInto": "POST /entities/{id}/merge",
        }
        offenders = [
            name
            for name, value in (
                ("identityKind", self.identity_kind),
                ("lifecycleState", self.lifecycle_state),
                ("verificationState", self.verification_state),
                ("mergedInto", self.merged_into),
            )
            if value is not None
        ]
        if offenders:
            detail = "; ".join(f"{name} → {routes[name]}" for name in offenders)
            raise ValueError(f"identity fields are not editable through PATCH: {detail}")
        return self


class IdentityAuthorization(BaseModel):
    """The evidence authorizing an identity transition — exactly one of two forms.

    A ``reviewId`` means a person decided; a ``policyRef`` plus ``runId`` means a
    configured policy did. Neither is optional and both together is a
    contradiction, because the whole value of the field is telling those two cases
    apart afterwards. ``by_human`` is what the domain reads to enforce that
    ``human_confirmed`` is unreachable without a person.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    review_id: str | None = Field(default=None, min_length=1, max_length=200)
    policy_ref: str | None = Field(default=None, min_length=1, max_length=200)
    run_id: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _exactly_one_form(self) -> IdentityAuthorization:
        if self.review_id and self.policy_ref:
            raise ValueError(
                "provide either reviewId (a human decision) or policyRef+runId "
                "(an unattended one), never both"
            )
        if self.review_id:
            return self
        if self.policy_ref:
            if not self.run_id:
                raise ValueError(
                    "policyRef requires runId — an unattended action "
                    "must be traceable to the run that took it"
                )
            return self
        raise ValueError(
            "an identity transition requires authorizing evidence: reviewId for a "
            "human decision, or policyRef+runId for an unattended one"
        )

    @property
    def by_human(self) -> bool:
        return bool(self.review_id)


class PromoteEntityRequest(BaseRequest):
    """Body for ``POST /entities/{id}/promote`` — set or change ``identityKind``."""

    identity_kind: str = Field(min_length=1, max_length=64)
    #: Optional co-transition: naming a draft is what makes it ``active``, and a
    #: promotion is where that normally happens, so the caller may move both in
    #: one audited step rather than two.
    lifecycle_state: str | None = None
    authorization: IdentityAuthorization


class VerifyEntityRequest(BaseRequest):
    """Body for ``POST /entities/{id}/verify`` — set ``verificationState``."""

    verification_state: str = Field(min_length=1, max_length=64)
    authorization: IdentityAuthorization


class ArchiveEntityRequest(BaseRequest):
    """Body for ``POST /entities/{id}/archive`` — retire an identity from browse.

    The row keeps everything (an archived entity is still resolvable and findable
    under the explicit lifecycle filter); only ``lifecycleState`` moves. ``reason``
    is recorded on the audit entry.
    """

    reason: str | None = Field(default=None, max_length=500)
    authorization: IdentityAuthorization


class MergeEntityRequest(BaseRequest):
    """Body for ``POST /entities/{id}/merge`` — the path entity is the LOSER.

    The loser keeps its row, gains ``lifecycleState: merged`` and ``mergedInto``,
    and is excluded from default browse and search. It is not deleted, so every id
    ever handed out still resolves — ``GET /entities/{id}?resolve=true`` follows
    the chain to the survivor.
    """

    merged_into: str = Field(min_length=1, max_length=200)
    authorization: IdentityAuthorization


# ---------------------------------------------------------------------------
# Face surface
# ---------------------------------------------------------------------------


class FaceProvenance(BaseModel):
    """Why a face is enrolled (person-faces): a card + face pair, a reviewer's
    decision, or a bound voice. Recorded on the face row; ``globalFaceId`` names the
    registry cluster whose crop was enrolled."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    source: Literal["card", "review", "voice"]
    scope_asset_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,128}$")
    global_face_id: str | None = Field(default=None, pattern=r"^fc_\d{1,9}$")
    run_id: str | None = Field(default=None, min_length=1, max_length=200)


class AttachFaceRequest(BaseRequest):
    """Body for ``POST /entities/{id}/faces`` — store one face vector.

    The route, not the caller, performs ``IndexFaces``: the Entity Service holds the
    only ``IndexFaces`` grant on a tenant collection in the deployment, which is
    what makes "a vector exists only because an identity was named" an IAM property
    rather than a convention. So the body describes the **crop and its provenance**,
    and the service produces the vector.

    ``authorization`` is the same shape the transition routes take, and it is
    required for the same reason: a stored biometric vector must record who or what
    decided to store it. A review outcome and an unattended ``face-resolve`` chunk
    call this identical route — one path, two callers — so the provenance record and
    the sweeper's reconciliation behave the same whichever party named the person.

    ``cropKey`` is a key in the **derived** bucket, not the execution prefix. A
    vector whose source image expired with the run cannot be audited or re-derived,
    and the execution prefix is on a 90-day clock while the vector is not.

    ``faceIndex`` names the CUSTOM index a newly minted
    identity should be enrolled into. Service principals only — ``face-resolve``
    passes its ``faceIndex`` node setting here for the identities it minted in this
    chunk — and only honoured when the identity has no recorded home yet: an
    identity's vectors live in exactly one index, and no request can move them.
    """

    crop_key: str = Field(min_length=1, max_length=1024)
    source_asset_id: str = Field(min_length=1, max_length=200)
    source_representation_id: str = Field(default="", max_length=200)
    frame_time_ms: int = Field(default=0, ge=0)
    bounding_box: dict[str, Any] = Field(default_factory=dict)
    authorization: IdentityAuthorization
    face_index: str | None = Field(default=None, max_length=64)
    #: person-faces optional; a card, review or voice enrollment says which.
    provenance: FaceProvenance | None = None


#: Lowest similarity ``POST /entities/faces/resolve`` may treat as "this is them". The
#: same floor ``face-suggest`` and pipeline deploy enforce on an auto-accept threshold
#: (IDENTITY_AUTO_ACCEPT_FLOOR): the route converges an unattended mint onto an
#: existing identity, which is an acceptance, so it may not accept on less.
RESOLVE_FACE_ACCEPT_FLOOR = 95.0

#: Most co-resolved identities ``faces/resolve`` accepts (one per other cluster of a run).
RESOLVE_FACE_MAX_CO_RESOLVED = 200

#: Default acceptance similarity — IDENTITY_AUTO_ACCEPT, what face-suggest defaults to.
RESOLVE_FACE_ACCEPT_DEFAULT = 99.0


class ResolveFaceRequest(AttachFaceRequest):
    """Body for ``POST /entities/faces/resolve`` — "this unknown face: is it anyone yet?
    If not, mint and enroll them" as ONE serialized step.

    The crop, provenance, authorization and ``faceIndex`` are exactly an attachment's
    (it IS one, on the miss path). Two additions:

    * ``mint`` — the entity to create when the face matches nobody. The same shape as
      ``POST /entities``, and ``mintKey`` is REQUIRED: a retried chunk must converge
      on the identity its first attempt minted.
    * ``acceptSimilarity`` — the similarity at or above which an existing identity IS
      this face. The caller's auto-accept threshold, floored at
      :data:`RESOLVE_FACE_ACCEPT_FLOOR`.
    """

    mint: CreateEntityRequest
    accept_similarity: float = Field(
        default=RESOLVE_FACE_ACCEPT_DEFAULT, ge=RESOLVE_FACE_ACCEPT_FLOOR, le=100.0
    )
    #: Person-faces D-4: the identities the OTHER clusters of this run resolved to. A
    #: candidate is constrained only when a live match exclusion pairs it with one of
    #: these, so a keep-distinct decision against someone not in this run no longer
    #: hides the right person and mints a duplicate.
    co_resolved_entity_ids: list[str] = Field(
        default_factory=list, max_length=RESOLVE_FACE_MAX_CO_RESOLVED
    )

    @model_validator(mode="after")
    def _valid_co_resolved_ids(self) -> ResolveFaceRequest:
        for entity_id in self.co_resolved_entity_ids:
            if not entity_id or len(entity_id) > 200 or "#" in entity_id:
                raise ValueError(
                    "coResolvedEntityIds entries must be entity ids of 1-200 characters without '#'"
                )
        return self


class ResolveFaceResponse(BaseResponse):
    """The outcome of ``POST /entities/faces/resolve``.

    ``action`` is ``reused`` (the face already belongs to ``entityId``; nothing was
    written) or ``minted`` (``entityId`` was created — or converged on, for a retry —
    and, when ``faceAttached``, enrolled with ``faceId``). An unusable crop is refused
    (422 ``FACE_CROP_UNUSABLE``) before anything is minted; a minted identity whose
    enrollment still failed carries ``faceAttached`` false, the reason in
    ``attachError`` and its error code in ``attachErrorCode`` — ``FACE_CROP_UNUSABLE``
    means another crop may succeed, anything else means none will.
    """

    entity_id: str
    action: str
    similarity: float | None = None
    matched_face_id: str = ""
    collection_id: str = ""
    face_id: str = ""
    face_attached: bool = False
    attach_error: str = ""
    attach_error_code: str = ""


def _wire_provenance(record: dict[str, Any]) -> dict[str, Any]:
    """Map a stored provenance dict's KEYS onto the wire's camelCase.

    The alias generator camelCases response FIELD names, not dict CONTENTS — so
    ``authorized_by`` became ``authorizedBy`` on the wire while the keys inside
    stayed ``review_id``/``policy_ref``, and the frontend (which reads
    ``authorizedBy.reviewId``) rendered every row as "no recorded authorisation".
    Found by the evidence seam test; the face surface had shipped the identical
    latent bug, each side tested only against itself.

    Known keys are mapped; unknown keys pass through unchanged, because dropping
    a key a future writer records would turn this mapper into a silent filter.
    """
    mapping = {
        "review_id": "reviewId",
        "policy_ref": "policyRef",
        "run_id": "runId",
        "source_service": "sourceService",
    }
    return {mapping.get(key, key): value for key, value in record.items()}


class FaceResponse(BaseResponse):
    """One stored face on an identity."""

    face_id: str
    collection_id: str
    face_model_version: str
    status: str
    indexed_at: str
    source_asset_id: str
    source_representation_id: str = ""
    frame_time_ms: int = 0
    bounding_box: dict[str, Any] = Field(default_factory=dict)
    crop_key: str = ""
    attached_by: dict[str, Any] = Field(default_factory=dict)
    authorized_by: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> FaceResponse:
        return cls(
            face_id=str(item.get("rekognition_face_id") or ""),
            collection_id=str(item.get("collection_id") or ""),
            face_model_version=str(item.get("face_model_version") or ""),
            status=str(item.get("status") or ""),
            indexed_at=str(item.get("indexed_at") or ""),
            source_asset_id=str(item.get("source_asset_id") or ""),
            source_representation_id=str(item.get("source_representation_id") or ""),
            frame_time_ms=int(item.get("frame_time_ms") or 0),
            bounding_box=dict(item.get("bounding_box") or {}),
            crop_key=str(item.get("crop_key") or ""),
            attached_by=_wire_provenance(dict(item.get("attached_by") or {})),
            authorized_by=_wire_provenance(dict(item.get("authorized_by") or {})),
        )


class FaceListResponse(BaseResponse):
    """``GET /entities/{id}/faces`` — the identity's stored vectors.

    ``homeIndexSlug`` / ``homeIndexDisplayName`` name the index the identity is
    enrolled in. Empty when nothing has been attached yet.
    """

    entity_id: str
    face_count: int
    home_index_slug: str = ""
    home_index_display_name: str = ""
    items: list[FaceResponse] = Field(default_factory=list)


class AttachEvidenceRequest(BaseRequest):
    """Body for ``POST /entities/{id}/evidence``.

    One governed record per piece of identifying evidence. The ``pointer`` is
    validated against the modality's closed shape by the domain module — this
    model deliberately does not re-declare the per-modality fields, because two
    spellings of one contract is how they drift.

    ``authorization`` is the same shape the transition routes and face attachment
    take, for the same reason: a stored identity binding must record who or what
    decided to store it.
    """

    modality: str = Field(min_length=1, max_length=32)
    pointer: dict[str, Any]
    source_asset_id: str = Field(default="", max_length=200)
    authorization: IdentityAuthorization


class EvidenceResponse(BaseResponse):
    """One evidence binding on an identity.

    Carries the same provenance pair the face rows carry (``attached_by`` /
    ``authorized_by``), because the evidence panel is a governance surface
    before it is a convenience one: what matters about a binding is not the
    pointer but who bound it and under which authority.
    """

    modality: str
    evidence_key: str
    pointer: dict[str, Any] = Field(default_factory=dict)
    status: str
    attached_at: str
    source_asset_id: str = ""
    attached_by: dict[str, Any] = Field(default_factory=dict)
    authorized_by: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> EvidenceResponse:
        return cls(
            modality=str(item.get("modality") or ""),
            evidence_key=str(item.get("evidence_key") or ""),
            pointer=dict(item.get("pointer") or {}),
            status=str(item.get("status") or ""),
            attached_at=str(item.get("attached_at") or ""),
            source_asset_id=str(item.get("source_asset_id") or ""),
            attached_by=_wire_provenance(dict(item.get("attached_by") or {})),
            authorized_by=_wire_provenance(dict(item.get("authorized_by") or {})),
        )


class EvidenceListResponse(BaseResponse):
    """``GET /entities/{id}/evidence`` — the identity's evidence view.

    Carries the face-profile summary alongside the generic bindings because the
    caller's question is "what backs this identity", and faces answering from a
    different route would make every caller stitch the two — the face DETAIL
    stays on ``GET /entities/{id}/faces``, which owns the capacity contract.
    """

    entity_id: str
    items: list[EvidenceResponse] = Field(default_factory=list)
    face_count: int = 0
    face_collection_id: str = ""


class EvidenceHolderResponse(BaseResponse):
    """``GET /entities/by-evidence`` — whose evidence is this pointer."""

    entity_id: str
    modality: str
    evidence_key: str


class IdentifyRequest(BaseRequest):
    """Body for ``POST /entities/identify`` (person-evidence-bindings, face half).

    ``probeKey`` is a key in the **derived** bucket, the same convention the face
    attach route uses for crops — the probe must already live somewhere this
    service may read, because accepting arbitrary bytes would make the route an
    open proxy to Rekognition.

    ``minSimilarity`` floors what Rekognition returns at all; candidates are
    ranked and it is the CALLER's policy what to do with an 81% match — this
    route identifies, it never names.
    """

    modality: str = Field(min_length=1, max_length=32)
    probe_key: str = Field(default="", max_length=1024)
    max_candidates: int = Field(default=5, ge=1, le=20)
    min_similarity: float = Field(default=80.0, ge=0.0, le=100.0)
    #: Refuse a probe with no face or with a comparable second face (422
    #: ``FACE_CROP_UNUSABLE``) instead of searching its LARGEST face. Opt-in because
    #: "who is the main person in this photo" is a fair question for a person to ask;
    #: an unattended pipeline acting on the answer is not — the largest face in an
    #: ambiguous crop may be the bystander, and an accepted match would resolve the
    #: cluster to the wrong identity.
    single_face_probe: bool = False


class IdentifyCandidate(BaseResponse):
    """One identity a probe may be — ranked, never asserted.

    ``collectionId`` records WHICH of the tenant's indexes produced the match;
    every index in a tenant shares one face model version,
    so similarities are comparable across them and the ranking is one list.
    """

    entity_id: str
    name: str = ""
    similarity: float
    face_id: str = ""
    lifecycle_state: str = ""
    collection_id: str = ""
    face_model_version: str = ""


class IdentifyResponse(BaseResponse):
    """``POST /entities/identify`` — ranked candidates for one probe.

    ``collection_exists`` keeps "nobody is enrolled yet" apart from "no match":
    an empty tenant and a stranger both yield zero candidates, and a caller
    tuning thresholds needs to know which one they are looking at. With multiple
    indexes it means "at least one searchable index is active"; ``searchedCollections``
    lists which were actually searched.
    """

    modality: str
    candidates: list[IdentifyCandidate] = Field(default_factory=list)
    collection_exists: bool = False
    searched_collections: list[str] = Field(default_factory=list)


class FaceCollectionResponse(BaseResponse):
    """``GET /entities/face-collection`` — the caller's tenant collection.

    ``exists`` is false, with an id still present, when no face has been attached
    yet: the collection is created lazily on first attachment, and a caller
    (``face-suggest``) needs to tell "nothing has been enrolled" apart from "the
    lookup failed". Returning 404 would conflate them — and ``SearchFacesByImage``
    against a collection that has never existed is not an error condition, it is an
    empty tenant.
    """

    collection_id: str
    exists: bool
    enrollment_enabled: bool
    status: str = ""
    face_model_version: str = ""
    face_count: int = 0
    created_at: str = ""
    # How many indexes (default + custom, any status) the tenant has. A tenant-visible
    # count so an identity's home index is only called out when there is more than one
    # place it could be (tenant-face-indexes Req 7.6); the indexes themselves stay behind
    # the platform route.
    index_count: int = 0


class FaceIndexItem(BaseResponse):
    """One face index of a tenant.

    ``associatedEntityTypes`` is DERIVED from the routing rows, never stored on the
    index row — a type appears on at most one index by construction, and this is how
    the wire shows it. ``identityCount`` is the number of identities whose home index
    this is; capped at a display ceiling because it is a paginated filter query, not a
    counter.
    """

    collection_id: str
    index_slug: str
    display_name: str
    is_default: bool
    searchable: bool
    associated_entity_types: list[str] = Field(default_factory=list)
    status: str
    face_model_version: str = ""
    face_count: int = 0
    identity_count: int = 0
    identity_count_capped: bool = False
    created_at: str = ""
    created_by: dict[str, str] = Field(default_factory=dict)


class FaceIndexListResponse(BaseResponse):
    tenant_id: str
    items: list[FaceIndexItem]
    enrollment_enabled: bool
    max_custom_indexes: int
    custom_index_count: int


class CreateFaceIndexRequest(BaseRequest):
    """``POST …/face-indexes`` — a custom index for a tenant.

    ``indexSlug`` is sanitized server-side (lowercase, ``[a-z0-9_.-]``, ≤ 32) and the
    sanitized form is what is stored — the response says which. ``default`` is
    reserved. ``associatedEntityTypes`` may not name ``person`` or any other
    kind-bearing type (tenant-face-indexes: people reach a custom index only via an
    explicit ``face-resolve`` target, because ``identityKind`` is mutable and routing
    on a mutable field collides with sticky placement).
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    index_slug: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=120)
    associated_entity_types: list[str] = Field(default_factory=list, max_length=50)
    searchable: bool = True


class UpdateFaceIndexRequest(BaseRequest):
    """``PATCH …/face-indexes/{slug}``. ``isDefault`` is not here on purpose."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    associated_entity_types: list[str] | None = Field(default=None, max_length=50)
    searchable: bool | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> UpdateFaceIndexRequest:
        if (
            self.display_name is None
            and self.associated_entity_types is None
            and self.searchable is None
        ):
            raise ValueError(
                "at least one of displayName, associatedEntityTypes, searchable is required"
            )
        return self


class FaceIndexErasureResponse(BaseResponse):
    """``POST/GET …/face-indexes/{slug}/erasure`` — the erasure job's state."""

    erasure_job_id: str
    collection_id: str
    status: str
    step_counts: dict[str, int] = Field(default_factory=dict)
    started_at: str = ""
    updated_at: str = ""
    completed_at: str = ""


class CreateMatchExclusionRequest(BaseRequest):
    """``POST /entities/match-exclusions`` — record a keep-distinct decision.

    Written by a **review outcome**, never by a pipeline node: a node cannot write a row,
    and this is durable state the Entity Service owns. The Review Service calls
    this route when a reviewer decides two identities are different people.

    ``scope`` and ``expiresAt`` are deliberately **optional with a policy default**
    rather than required. A caller made to supply them will eventually supply
    "tenant/never", and a permanent tenant-wide suppression keeps blocking *correct*
    matches after an appearance legitimately changes. The default — tenant scope,
    +180 days — is the policy, so omitting them is the normal case.
    """

    entity_a: str = Field(min_length=1, max_length=200)
    entity_b: str = Field(min_length=1, max_length=200)
    scope: str | None = Field(default=None, max_length=40)
    expires_at: str | None = Field(default=None, max_length=40)
    authorization: IdentityAuthorization

    @model_validator(mode="after")
    def _distinct_endpoints(self) -> CreateMatchExclusionRequest:
        if self.entity_a.strip() == self.entity_b.strip():
            raise ValueError(
                "a keep-distinct constraint between an identity and itself would "
                "suppress every future match to it"
            )
        return self


class MatchExclusionResponse(BaseResponse):
    """One live keep-distinct decision."""

    entity_id: str
    other_entity_id: str
    scope: str
    expires_at: str
    review_id: str = ""
    decided_by: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> MatchExclusionResponse:
        return cls(
            entity_id=str(item.get("entity_id") or ""),
            other_entity_id=str(item.get("other_entity_id") or ""),
            scope=str(item.get("scope") or ""),
            expires_at=str(item.get("expires_at") or ""),
            review_id=str(item.get("review_id") or ""),
            decided_by=dict(item.get("decided_by") or {}),
            created_at=str(item.get("created_at") or ""),
        )


class MatchExclusionListResponse(BaseResponse):
    """``GET /entities/match-exclusions?entityIds=a,b,c`` — live constraints only.

    Expired rows are filtered at read time rather than reaped (see
    ``IdentityRepository.list_match_exclusions``): a lapsed suppression must stop
    applying immediately, and waiting for a sweeper would keep suppressing a correct
    match for however long the schedule takes.
    """

    items: list[MatchExclusionResponse] = Field(default_factory=list)


class IdentityRollupResponse(BaseResponse):
    """One folded aggregate for an identity, in one dimension.

    ``dimension_type`` is ``asset`` or ``tenant``: the same identity has a per-asset
    row for every asset it appears in and one tenant-wide total. There is deliberately
    no global dimension — a cross-tenant total is not a thing any tenant may read.

    ``contributions_hash`` is surfaced because it is the honest answer to "is this
    number current": it fingerprints the ledger rows the aggregate was folded from, so
    a client comparing two reads can tell a re-fold from a no-op.
    """

    entity_id: str
    dimension_type: str
    dimension_id: str
    appearance_count: int = 0
    total_screen_time_ms: int = 0
    asset_count: int = 0
    first_seen_at: str = ""
    last_seen_at: str = ""
    contributions_hash: str = ""
    updated_at: str = ""

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> IdentityRollupResponse:
        return cls(
            entity_id=str(item.get("entity_id") or ""),
            dimension_type=str(item.get("dimension_type") or ""),
            dimension_id=str(item.get("dimension_id") or ""),
            appearance_count=int(item.get("appearance_count") or 0),
            total_screen_time_ms=int(item.get("total_screen_time_ms") or 0),
            asset_count=int(item.get("asset_count") or 0),
            first_seen_at=str(item.get("first_seen_at") or ""),
            last_seen_at=str(item.get("last_seen_at") or ""),
            contributions_hash=str(item.get("contributions_hash") or ""),
            updated_at=str(item.get("updated_at") or ""),
        )


class IdentityRollupListResponse(BaseResponse):
    """``GET /entities/{id}/rollups`` — where this identity appears, and for how long.

    ``tenant`` carries the deployment-wide total; ``assets`` carries one row per asset,
    ranked by screen time. Both come from the same ledger fold, so they cannot
    disagree — which is why they are returned together rather than as two calls a
    client would have to reconcile.
    """

    entity_id: str
    tenant: IdentityRollupResponse | None = None
    assets: list[IdentityRollupResponse] = Field(default_factory=list)


class AssetPersonResponse(BaseResponse):
    """One identity appearing in an asset, from the reverse view.

    The aggregated counterpart to the ``appearances.people`` lane: the lane says
    *when*, this says *who and how much*. ``name`` and the identity states are resolved
    from the entity row so a caller renders a person rather than an id — an appearance
    row whose entity has since been deleted comes back with an empty name rather than
    being dropped, because a missing person in a total is worse than a nameless one.
    """

    entity_id: str
    name: str = ""
    identity_kind: str = ""
    verification_state: str = ""
    lifecycle_state: str = ""
    appearance_count: int = 0
    screen_time_ms: int = 0
    first_seen_at: str = ""
    last_seen_at: str = ""

    @classmethod
    def from_item(
        cls, item: dict[str, Any], entity: dict[str, Any] | None = None
    ) -> AssetPersonResponse:
        row = entity or {}
        return cls(
            entity_id=str(item.get("entity_id") or ""),
            name=str(row.get("name") or ""),
            identity_kind=str(row.get("identity_kind") or ""),
            verification_state=str(row.get("verification_state") or ""),
            lifecycle_state=str(row.get("lifecycle_state") or ""),
            appearance_count=int(item.get("appearance_count") or 0),
            screen_time_ms=int(item.get("screen_time_ms") or 0),
            first_seen_at=str(item.get("first_seen_at") or ""),
            last_seen_at=str(item.get("last_seen_at") or ""),
        )


class AssetPeopleListResponse(BaseResponse):
    """``GET /entities/assets/{assetId}/rollups`` — who is in this asset, ranked."""

    asset_id: str
    items: list[AssetPersonResponse] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# The tenant voice registry
# ---------------------------------------------------------------------------

_HOUR_SPEAKER_ID = r"^H\d{1,5}$"
_ASSET_ID = r"^[A-Za-z0-9_-]{1,128}$"
_ASSIGNMENT_ID = r"^[a-z0-9]{16,32}$"
_CLUSTER_ID = r"^vs_\d{1,9}$"
_ENTITY_ID = r"^[A-Za-z0-9_-]{1,128}$"

#: Hour speakers one resolve call may ask to resolve (each carries a 256-float centroid).
MAX_VOICE_RESOLVE = 50


class VoiceIdentity(BaseModel):
    """What the hour knows about one hour speaker. Name EVIDENCE only.

    ``nameSource`` is ``own_turn`` (the speaker's own name card) or ``confirmed`` (a
    person confirmed it). A spoken (``transcript``) name is refused by the schema: it
    never names a cluster.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    name: str | None = Field(default=None, max_length=256)
    name_source: Literal["own_turn", "confirmed"] | None = None
    person_id: str | None = Field(default=None, pattern=_ENTITY_ID)


class VoiceResolveSpeaker(BaseModel):
    """One hour speaker of the current assignment (every one is sent, most unresolved)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    hour_speaker_id: str = Field(pattern=_HOUR_SPEAKER_ID)
    windows: list[int] = Field(min_length=1, max_length=200)
    resolve: bool
    centroid: list[float] | None = None
    sentences: int | None = Field(default=None, ge=1, le=10_000)
    speech_seconds: float | None = Field(default=None, ge=0, le=7_200)
    identity: VoiceIdentity | None = None

    @model_validator(mode="after")
    def _resolve_fields(self) -> VoiceResolveSpeaker:
        if any(w < 1 for w in self.windows):
            raise ValueError("windows are window ordinals, 1 or more")
        if self.resolve:
            if self.centroid is None or self.sentences is None or self.speech_seconds is None:
                raise ValueError("a speaker to resolve carries centroid, sentences, speechSeconds")
        elif self.centroid is not None:
            raise ValueError("a speaker not being resolved carries no centroid")
        return self


class VoiceHourMerge(BaseModel):
    """An in-hour merge the hour made by voice: ``from`` was folded into ``into``."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    from_: str = Field(alias="from", pattern=_HOUR_SPEAKER_ID)
    into: str = Field(pattern=_HOUR_SPEAKER_ID)


class VoiceResolveRequest(BaseRequest):
    """Body for ``POST /entities/voices/resolve`` (decision record)."""

    hour_asset_id: str = Field(pattern=_ASSET_ID)
    source_asset_id: str = Field(pattern=_ASSET_ID)
    assignment_id: str = Field(pattern=_ASSIGNMENT_ID)
    authorization: IdentityAuthorization
    speakers: list[VoiceResolveSpeaker] = Field(min_length=1, max_length=200)
    merges: list[VoiceHourMerge] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _consistent(self) -> VoiceResolveRequest:
        ids = [s.hour_speaker_id for s in self.speakers]
        if len(ids) != len(set(ids)):
            raise ValueError("speakers[].hourSpeakerId must be unique")
        if sum(1 for s in self.speakers if s.resolve) > MAX_VOICE_RESOLVE:
            raise ValueError(f"at most {MAX_VOICE_RESOLVE} speakers may be resolved per call")
        known = set(ids)
        for merge in self.merges:
            if merge.from_ not in known or merge.into not in known:
                raise ValueError("merges name hour speakers that are not in speakers")
        return self


class VoiceBinding(BaseModel):
    """An hour speaker the hour tags to a person by name evidence."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    hour_speaker_id: str = Field(pattern=_HOUR_SPEAKER_ID)
    person_id: str = Field(pattern=_ENTITY_ID)
    via: Literal["card", "confirmed"]


class VoiceTagConflict(BaseModel):
    """An hour speaker whose cluster person and sentence voice tag name different people."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    hour_speaker_id: str = Field(pattern=_HOUR_SPEAKER_ID)
    cluster_person_id: str = Field(pattern=_ENTITY_ID)
    tag_person_id: str = Field(pattern=_ENTITY_ID)


class VoiceBindRequest(BaseRequest):
    """Body for ``POST /entities/voices/bind`` (decision record)."""

    hour_asset_id: str = Field(pattern=_ASSET_ID)
    assignment_id: str = Field(pattern=_ASSIGNMENT_ID)
    authorization: IdentityAuthorization
    bindings: list[VoiceBinding] = Field(default_factory=list, max_length=50)
    conflicts: list[VoiceTagConflict] = Field(default_factory=list, max_length=50)


class VoiceMergeRequest(BaseRequest):
    """Body for ``POST /entities/voices/{id}/merge``: fold this cluster into ``into``."""

    into: str = Field(pattern=_CLUSTER_ID)


class VoiceSplitMember(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    hour_asset_id: str = Field(pattern=_ASSET_ID)
    assignment_id: str = Field(pattern=_ASSIGNMENT_ID)
    hour_speaker_id: str = Field(pattern=_HOUR_SPEAKER_ID)


class VoiceSplitRequest(BaseRequest):
    """Body for ``POST /entities/voices/{id}/split``: move these members to a new cluster."""

    members: list[VoiceSplitMember] = Field(min_length=1, max_length=50)


class VoicePersonRequest(BaseRequest):
    """Body for ``POST /entities/voices/{id}/person``: bind a person, or ``null`` to unbind."""

    person_id: str | None = Field(default=None, pattern=_ENTITY_ID)


class VoiceProposalDecision(BaseRequest):
    """Body for ``POST /entities/voices/proposals/{id}/decide``.

    person-faces the same per-kind rule as the identity review queue. ``merge`` and
    ``keep_distinct`` between two ``vs_`` clusters; ``bind_to`` (``targetEntityId``) on a
    name or bind conflict; ``choose`` (``chosenEntityId``, one of the two persons) or a
    person ``keep_distinct`` on a voice-tag conflict.
    """

    decision: Literal["merge", "keep_distinct", "dismiss", "bind_to", "choose"]
    target_entity_id: str | None = Field(default=None, min_length=1, max_length=200)
    chosen_entity_id: str | None = Field(default=None, min_length=1, max_length=200)


class VoiceResolveResult(BaseResponse):
    """One resolved hour speaker: ``matched``, ``minted``, ``kept`` or ``deferred``."""

    hour_speaker_id: str
    status: str
    global_speaker_id: str | None = None
    number: int | None = None
    score: float | None = None
    person_id: str | None = None
    person_name: str | None = None
    reason: str | None = None
    proposal_ids: list[str] = Field(default_factory=list)


class VoiceResolveResponse(BaseResponse):
    """``POST /entities/voices/resolve``: per hour speaker, plus merges applied or refused."""

    speakers: list[VoiceResolveResult] = Field(default_factory=list)
    merged: list[dict[str, Any]] = Field(default_factory=list)
    refused: list[dict[str, Any]] = Field(default_factory=list)


class VoiceBindResponse(BaseResponse):
    """``POST /entities/voices/bind``: what each binding did."""

    bound: list[dict[str, Any]] = Field(default_factory=list)
    split: list[dict[str, Any]] = Field(default_factory=list)
    skipped: list[dict[str, Any]] = Field(default_factory=list)
    proposal_ids: list[str] = Field(default_factory=list)


class VoiceLabelSpeaker(BaseResponse):
    """One hour speaker of the asset as the registry knows it now."""

    status: str
    global_speaker_id: str | None = None
    number: int | None = None
    person_id: str | None = None
    person_name: str | None = None
    #: How the cluster was bound: ``card`` (a name card, in a pipeline) or ``confirmed`` (a
    #: reviewer). The live decision point (person-faces) reads it to tell name
    #: evidence apart.
    bound_via: str | None = None


class VoiceLabelPerson(BaseResponse):
    """One person a turn row names: ``active``, ``deleted`` or ``erased``."""

    status: str
    name: str | None = None
    resolved_id: str | None = None


class VoiceLabelsResponse(BaseResponse):
    """``GET /entities/voices/labels``: speakers keyed ``"{assignmentId}/{H}"``, persons."""

    voice_matching: bool
    speakers: dict[str, VoiceLabelSpeaker] = Field(default_factory=dict)
    persons: dict[str, VoiceLabelPerson] = Field(default_factory=dict)


class VoiceClusterResponse(BaseResponse):
    """One cluster after a merge, split or person change."""

    global_speaker_id: str
    number: int
    status: str
    person_id: str | None = None
    merged_into: str | None = None


class PersonVoiceAppearance(BaseResponse):
    """One hour speaker of a person's cluster: where and when the voice was heard.

    The registry's membership row says which hour speaker of which hour and source asset
    the voice is; its turns (count, first and last time) are rows of that hour's
    ``audio.speaker-turns`` lane, keyed ``speakerAssignmentId`` + ``speaker``, which the
    Asset Service serves under the caller's own asset permissions.
    """

    hour_asset_id: str
    source_asset_id: str | None = None
    assignment_id: str
    hour_speaker_id: str
    heard_at: str | None = None
    #: Clean sentences and speech time of the stored sample, when one is still stored
    #: (contributions are capped at 50 per cluster; the membership row stays).
    sentences: int | None = None
    speech_ms: int | None = None
    sample_stored: bool = False


class PersonVoiceCluster(BaseResponse):
    """One global speaker (voice cluster) bound to the person."""

    global_speaker_id: str
    number: int
    status: str
    #: ``card`` (a name card bound it in a pipeline) or ``confirmed`` (a reviewer).
    bound_via: str | None = None
    bound_at: str | None = None
    first_heard_at: str | None = None
    last_heard_at: str | None = None
    #: Stored voice samples (contribution centroids, at most 50).
    sample_count: int = 0
    sentences: int = 0
    speech_ms: int = 0
    #: Every hour speaker of the cluster; ``appearances`` holds the newest
    #: :data:`MAX_PERSON_VOICE_APPEARANCES` of them.
    appearance_count: int = 0
    appearances: list[PersonVoiceAppearance] = Field(default_factory=list)
    appearances_truncated: bool = False


#: Appearances one cluster lists in ``GET /entities/{id}/voices``, newest first.
MAX_PERSON_VOICE_APPEARANCES = 200


class VoiceProposalResponse(BaseResponse):
    proposal_id: str
    kind: str
    a: str
    b: str | None = None
    score: float | None = None
    status: str
    created_at: str
    evidence: dict[str, Any] | None = None


class VoiceProposalListResponse(BaseResponse):
    items: list[VoiceProposalResponse] = Field(default_factory=list)


# ---------------------------------------------------------------- the face-cluster registry
#
# Person-faces. Global face ids ``fc_{n}`` for faces seen across hours
# and VoD assets; resolve, bind, retire and proposals are the unattended pipeline path,
# the rest are reviewer routes.

_FACE_ID = r"^F\d{1,5}$"
_FACE_CLUSTER_ID = r"^fc_\d{1,9}$"

#: Faces one resolve call may ask to resolve (the rest are listed for co-occurrence only).
MAX_FACE_RESOLVE = 30
#: Persons one faces labels read may name.
MAX_FACE_LABEL_PERSONS = 50


class FaceCropQuality(BaseModel):
    """What the node measured on the crop's source detection (person-faces step 2)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    height_px: float | None = Field(default=None, ge=0)
    yaw: float | None = Field(default=None, ge=-180, le=180)
    sharpness: float | None = Field(default=None, ge=0, le=100)


class FaceClusterCrop(BaseModel):
    """One published crop of an hour or asset face, in the Derived bucket."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    key: str = Field(min_length=1, max_length=1024)
    frame_time_ms: int = Field(default=0, ge=0)
    box: dict[str, Any] = Field(default_factory=dict)
    quality: FaceCropQuality | None = None


class FaceClusterIdentity(BaseModel):
    """What the caller knows of the face's identity (a card or a reviewer)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    name: str | None = Field(default=None, max_length=256)
    name_source: Literal["card", "confirmed"] | None = None
    person_id: str | None = Field(default=None, pattern=_ENTITY_ID)


class FaceClusterFace(BaseModel):
    """One hour or asset face of the assignment."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    face_id: str = Field(pattern=_FACE_ID)
    frames: list[int] = Field(min_length=1, max_length=2000)
    resolve: bool = False
    crops: list[FaceClusterCrop] = Field(default_factory=list, max_length=3)
    screen_ms: int | None = Field(default=None, ge=0, le=7_200_000)
    identity: FaceClusterIdentity | None = None

    @model_validator(mode="after")
    def _crops_when_resolving(self) -> FaceClusterFace:
        if any(f < 0 for f in self.frames):
            raise ValueError("frames are frame indexes >= 0")
        if self.resolve:
            if not self.crops:
                raise ValueError("a resolving face carries 1-3 crops")
            if self.screen_ms is None:
                raise ValueError("a resolving face carries screenMs")
        return self


class FaceClusterResolveRequest(BaseRequest):
    """Body for ``POST /entities/faces/clusters/resolve`` (person-faces)."""

    scope_asset_id: str = Field(pattern=_ASSET_ID)
    source_asset_id: str = Field(pattern=_ASSET_ID)
    assignment_id: str = Field(pattern=_ASSIGNMENT_ID)
    authorization: IdentityAuthorization
    faces: list[FaceClusterFace] = Field(min_length=1, max_length=200)
    cooccurring: list[tuple[str, str]] = Field(default_factory=list, max_length=2000)

    @model_validator(mode="after")
    def _consistent(self) -> FaceClusterResolveRequest:
        ids = [f.face_id for f in self.faces]
        if len(ids) != len(set(ids)):
            raise ValueError("faces[].faceId must be unique")
        if sum(1 for f in self.faces if f.resolve) > MAX_FACE_RESOLVE:
            raise ValueError(f"at most {MAX_FACE_RESOLVE} faces may be resolved per call")
        known = set(ids)
        for a, b in self.cooccurring:
            if a not in known or b not in known or a == b:
                raise ValueError("cooccurring pairs name two different faces of this request")
        return self


class FaceClusterResult(BaseResponse):
    face_id: str
    status: Literal["matched", "minted", "kept", "deferred"]
    global_face_id: str | None = None
    number: int | None = None
    score: float | None = None
    person_id: str | None = None
    person_name: str | None = None
    bound_via: str | None = None
    proposal_ids: list[str] = Field(default_factory=list)
    reason: str | None = None


class FaceClusterResolveResponse(BaseResponse):
    faces: list[FaceClusterResult] = Field(default_factory=list)
    merged: list[dict[str, Any]] = Field(default_factory=list)
    refused: list[dict[str, Any]] = Field(default_factory=list)


class FaceClusterBinding(BaseModel):
    """A face the caller found evidence for (a card pair, a reviewer or a bound voice)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    face_id: str = Field(pattern=_FACE_ID)
    person_id: str = Field(pattern=_ENTITY_ID)
    via: Literal["card", "confirmed", "voice"]
    evidence: dict[str, Any] = Field(default_factory=dict)


class FaceClusterBindRequest(BaseRequest):
    """Body for ``POST /entities/faces/clusters/bind`` (person-faces)."""

    scope_asset_id: str = Field(pattern=_ASSET_ID)
    assignment_id: str = Field(pattern=_ASSIGNMENT_ID)
    authorization: IdentityAuthorization
    bindings: list[FaceClusterBinding] = Field(min_length=1, max_length=50)


class FaceClusterBindResponse(BaseResponse):
    bound: list[dict[str, Any]] = Field(default_factory=list)
    split: list[dict[str, Any]] = Field(default_factory=list)
    skipped: list[dict[str, Any]] = Field(default_factory=list)
    enrolled: list[dict[str, Any]] = Field(default_factory=list)
    proposal_ids: list[str] = Field(default_factory=list)


class FaceClusterRetireRequest(BaseRequest):
    """Body for ``POST /entities/faces/clusters/retire`` (person-faces)."""

    scope_asset_id: str = Field(pattern=_ASSET_ID)
    keep_assignment_id: str = Field(pattern=_ASSIGNMENT_ID)
    authorization: IdentityAuthorization


class FaceClusterRetireResponse(BaseResponse):
    retired_contributions: int = 0
    deleted_clusters: int = 0


class FaceMatchProposalRequest(BaseRequest):
    """Body for ``POST /entities/faces/proposals``: an identify score in 85–99."""

    scope_asset_id: str = Field(pattern=_ASSET_ID)
    assignment_id: str = Field(pattern=_ASSIGNMENT_ID)
    authorization: IdentityAuthorization
    face_id: str = Field(pattern=_FACE_ID)
    candidate_person_id: str = Field(pattern=_ENTITY_ID)
    similarity: float = Field(ge=0, le=100)
    crops: list[FaceClusterCrop] = Field(default_factory=list, max_length=3)
    corroborated: bool = False


class FaceLabelFace(BaseResponse):
    status: str
    global_face_id: str | None = None
    number: int | None = None
    person_id: str | None = None
    person_name: str | None = None
    bound_via: str | None = None


class FaceLabelsResponse(BaseResponse):
    face_matching: bool
    faces: dict[str, FaceLabelFace] = Field(default_factory=dict)
    persons: dict[str, VoiceLabelPerson] = Field(default_factory=dict)


class FaceClusterMergeRequest(BaseRequest):
    """Body for ``POST /entities/faces/clusters/{id}/merge``: fold with ``into``."""

    into: str = Field(pattern=_FACE_CLUSTER_ID)


class FaceClusterMember(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    scope_asset_id: str = Field(pattern=_ASSET_ID)
    assignment_id: str = Field(pattern=_ASSIGNMENT_ID)
    face_id: str = Field(pattern=_FACE_ID)


class FaceClusterSplitRequest(BaseRequest):
    """Body for ``POST /entities/faces/clusters/{id}/split``."""

    members: list[FaceClusterMember] = Field(min_length=1, max_length=50)


class FaceClusterPersonRequest(BaseRequest):
    """Body for ``POST /entities/faces/clusters/{id}/person``: bind, or ``null`` to unbind."""

    person_id: str | None = Field(default=None, pattern=_ENTITY_ID)


class FaceClusterResponse(BaseResponse):
    global_face_id: str
    number: int
    status: str
    person_id: str | None = None
    bound_via: str | None = None
    merged_into: str | None = None


class FaceProposalResponse(BaseResponse):
    proposal_id: str
    kind: str
    a: str
    b: str | None = None
    score: float | None = None
    status: str
    created_at: str
    evidence: dict[str, Any] | None = None


class FaceProposalListResponse(BaseResponse):
    items: list[FaceProposalResponse] = Field(default_factory=list)


# ---------------------------------------------------------------- conflicts and decisions
#
# Person-faces the assign nodes raise ``evidence.conflict`` items and read
# the reviewers' decisions for their own assignment ids only.

_SUBJECT_ID = r"^[SFH]\d{1,5}$"


class IdentityConflictRequest(BaseRequest):
    """Body for ``POST /entities/identity/conflicts``: two or more persons for one subject.

    ``kind`` ``evidence.conflict`` (the default) raises a review item for the subject;
    ``name.variant`` (exactly two persons) proposes that a spoken-name person and the
    person a face names are one person (person-faces), through the name-variant queue.
    """

    kind: Literal["evidence.conflict", "name.variant"] = "evidence.conflict"
    scope_asset_id: str = Field(pattern=_ASSET_ID)
    assignment_id: str = Field(pattern=_ASSIGNMENT_ID)
    authorization: IdentityAuthorization
    subject: str = Field(pattern=_SUBJECT_ID)
    person_ids: list[str] = Field(min_length=2, max_length=4)
    basis: dict[str, str] = Field(default_factory=dict)
    score: float | None = Field(default=None, ge=0, le=100)
    evidence: list[dict[str, Any]] = Field(default_factory=list, max_length=24)

    @model_validator(mode="after")
    def _persons(self) -> IdentityConflictRequest:
        import re  # noqa: PLC0415

        if any(not re.match(_ENTITY_ID, p) for p in self.person_ids):
            raise ValueError("personIds holds entity ids")
        if len(set(self.person_ids)) < 2:
            raise ValueError("a conflict names at least two different persons")
        if self.kind == "name.variant" and len(set(self.person_ids)) != 2:
            raise ValueError("a name.variant proposal names exactly two persons")
        return self


class HumanDecisionResponse(BaseResponse):
    scope_asset_id: str
    assignment_id: str
    subject: str
    person_id: str
    decided_at: str | None = None
    review_id: str | None = None


class HumanDecisionListResponse(BaseResponse):
    items: list[HumanDecisionResponse] = Field(default_factory=list)


#: The bases a decision point reports for an agreement (``domain.auto_merge.BASES``).
EvidenceAgreementBasis = Literal[
    "voice_card",
    "voice_confirmed",
    "voice_tag",
    "face_identify",
    "face_card",
    "face_confirmed",
    "face_voice",
]


class EvidenceAgreement(BaseModel):
    """One hour speaker whose card names one person and whose biometric evidence another."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    card_person_id: str = Field(pattern=_ENTITY_ID)
    biometric_person_id: str = Field(pattern=_ENTITY_ID)
    basis: EvidenceAgreementBasis
    subject: str = Field(pattern=_SUBJECT_ID)


class EvidenceAgreementsRequest(BaseRequest):
    """Body for ``POST /entities/identity/evidence-agreements`` (person-faces).

    ``cardedPersonIds`` lists every person a name card named in the hour, so a pair that
    was both carded in one hour is never merged (condition 4).
    """

    scope_asset_id: str = Field(pattern=_ASSET_ID)
    authorization: IdentityAuthorization
    agreements: list[EvidenceAgreement] = Field(min_length=1, max_length=20)
    carded_person_ids: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _ids(self) -> EvidenceAgreementsRequest:
        import re  # noqa: PLC0415

        if any(not re.match(_ENTITY_ID, p) for p in self.carded_person_ids):
            raise ValueError("cardedPersonIds holds entity ids")
        return self


class EvidenceAgreementResult(BaseResponse):
    card_person_id: str
    biometric_person_id: str
    #: ``auto_merged``, ``recorded``, ``not_variant``, ``closed``, ``person_gone``,
    #: ``refused`` (the merge itself refused) or ``same_person``.
    outcome: str
    proposal_id: str | None = None
    survivor_id: str | None = None
    reasons: list[str] = Field(default_factory=list)
    hours: int = 0


class EvidenceAgreementsResponse(BaseResponse):
    results: list[EvidenceAgreementResult] = Field(default_factory=list)


class PersonFaceCluster(BaseResponse):
    """A global face bound to a person (``GET /entities/{id}/faces/appearances``)."""

    global_face_id: str
    number: int = 0
    status: str = ""
    bound_via: str | None = None
    bound_at: str | None = None


class PersonFaceAppearance(BaseResponse):
    """One place the person's face was seen: a live hour or a VoD asset."""

    scope_asset_id: str
    source_asset_id: str | None = None
    seen_at: str | None = None
    #: ``registry`` (a bound global face's member) or ``enrolled`` (a stored face's source).
    via: str
    global_face_id: str | None = None
    number: int | None = None


class PersonFaceAppearancesResponse(BaseResponse):
    entity_id: str
    #: The tenant's effective face mode (``off``, ``hour_only``, ``persistent``).
    mode: str
    clusters: list[PersonFaceCluster] = Field(default_factory=list)
    #: Each stored face's source: ``card``, ``review``, ``unattended`` or ``voice``.
    face_sources: dict[str, str] = Field(default_factory=dict)
    items: list[PersonFaceAppearance] = Field(default_factory=list)
    next_cursor: str | None = None


# ---------------------------------------------------------------------------
# Person resolution
# ---------------------------------------------------------------------------

#: Observations per ``POST /entities/resolve``: inside one lease section's budget.
RESOLVE_MAX_OBSERVATIONS = 25


class ResolveEvidenceRequest(BaseRequest):
    """An exclusive evidence pointer the caller holds for an observation (rule 2)."""

    modality: str = Field(min_length=1, max_length=40)
    pointer: dict[str, Any]


class ResolveObservationRequest(BaseRequest):
    """One sighting of a person in the request's asset."""

    handle: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=500)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    affiliation: str = Field(default="", max_length=300)
    role: str = Field(default="", max_length=300)
    web_sources: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    external_ids: dict[str, str] = Field(default_factory=dict)
    evidence: list[ResolveEvidenceRequest] = Field(default_factory=list, max_length=5)
    start_time: str = Field(default="", max_length=40)
    end_time: str = Field(default="", max_length=40)
    #: Metadata for a person this observation creates (the create's ``metadata``).
    metadata: dict[str, Any] = Field(default_factory=dict)


class ResolvePeopleRequest(BaseRequest):
    """Body for ``POST /entities/resolve``."""

    entity_type_id: str = Field(min_length=1, max_length=100)
    asset_id: str = Field(min_length=1, max_length=200)
    run: ProducedByRequest | None = None
    observations: list[ResolveObservationRequest] = Field(
        min_length=1, max_length=RESOLVE_MAX_OBSERVATIONS
    )

    @model_validator(mode="after")
    def _unique_handles(self) -> ResolvePeopleRequest:
        handles = [o.handle for o in self.observations]
        if len(set(handles)) != len(handles):
            raise ValueError("every observation needs its own handle")
        return self
