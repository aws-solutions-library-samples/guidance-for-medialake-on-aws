"""Request models for the Schema API's write surface.

Request models use extra="forbid" with camelCase aliasing (BaseRequest), so a
mistyped key is a 400 rather than a silently-defaulted value.

**There are no response models here.** The routes serialize their own wire shapes
key by key (``blocks._serialize``, ``block_versions._relationship_wire``, and
``granularity_policy_wire`` below) because the domain records are ``InternalModel``
instances carrying no aliases: ``model_dump(by_alias=True)`` on one is a no-op that
emits snake_case, so a shared ``from_domain`` response base is not the labour saver it
looks like -- it produces the wrong casing unless each field is restated anyway. The retired model
response models that predated that finding were retired with the retired routes.

"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from domain.presentation import (
    DISPLAY_FIELD_NAME_PATTERN,
    MAX_DISPLAY_FIELD_NAMES,
    FieldJob,
    FieldShow,
)
from pydantic import Field, StringConstraints, field_validator

from shared_utilities.models import BaseRequest

__all__ = [
    "RelationshipSpecRequest",
    "EndpointConstraintRequest",
    "EndpointPairRequest",
    "GranularityRequest",
    "GRANULARITY_ROLE_ATTRS",
    "granularity_policy_wire",
    "BlockPresentationRequest",
]

#: Bounds on author-supplied presentation values. Not cosmetic: the publish
#: event already carries the mapping and the field-id map, and EventBridge caps
#: a detail at 256KB — an unbounded ``listColumns`` would make the event
#: emission fail, which ``_announce_publish`` deliberately swallows, so the
#: symptom would be a type catalog that silently never projects.
_PresentationStr = Annotated[str, StringConstraints(min_length=1, max_length=256)]
_PointerStr = Annotated[str, StringConstraints(min_length=1, max_length=128)]
_MAX_LIST_ENTRIES = 32
#: A CURIE naming the external ontology term a type corresponds to —
#: ``omc:NarrativeLocation``, ``ec:Location``. Prefix lower-case, local name a
#: plain identifier: no IRIs, no whitespace, nothing a chip cannot render.
_OntologyRefStr = Annotated[
    str,
    StringConstraints(
        min_length=3, max_length=128, pattern=r"^[a-z][a-z0-9]*:[A-Za-z][A-Za-z0-9]*$"
    ),
]
_MAX_ONTOLOGY_REFS = 8
#: A wire field name in the display list (``fieldDisplay``).
_DisplayFieldNameStr = Annotated[
    str, StringConstraints(min_length=1, max_length=128, pattern=DISPLAY_FIELD_NAME_PATTERN)
]


class FieldDisplayEntryRequest(BaseRequest):
    """One ``{name, show, job}`` entry of a block's ``fieldDisplay`` list.

    ``job`` is one of the closed :class:`FieldJob` set or ``null`` (no job). A value outside the
    set is a 422 from this model.
    """

    name: _DisplayFieldNameStr
    show: FieldShow = FieldShow.CARD
    job: FieldJob | None = None

    @field_validator("show", mode="before")
    @classmethod
    def _null_is_card(cls, value: Any) -> Any:
        return "card" if value is None else value


# ---------------------------------------------------------------------------
# Request Models (extra="forbid", camelCase aliasing via BaseRequest)
# ---------------------------------------------------------------------------


class EndpointConstraintRequest(BaseRequest):
    """Discriminator constraint on one endpoint (``entityTypeId`` + ``fields``).

    ``fields`` maps a schema field name to the closed list of values that
    endpoint admits, e.g. ``{"identityKind": ["human_person"]}``.
    """

    entity_type_id: str | None = Field(default=None)
    fields: dict[str, list[str]] = Field(default_factory=dict)


class EndpointPairRequest(BaseRequest):
    """One legal ``(source, target)`` type pairing, plus the edge values it determines.

    ``edgeValues`` maps an edge field to the value every link of this pairing carries,
    e.g. ``{"depictionType": "depiction"}``. See ``domain.models.EndpointPair``.
    """

    source: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=128)
    edge_values: dict[str, str] = Field(default_factory=dict)


class RelationshipSpecRequest(BaseRequest):
    """Relationship-type contract supplied on create/version (scope=relationship).

    Accepts camelCase wire keys (``sourceTypes``/``targetTypes``/``reverseLabel``/
    ``allowCircular``/``endpointConstraints``) via BaseRequest aliasing.
    """

    source_types: list[str] = Field(default_factory=list)
    target_types: list[str] = Field(default_factory=list)
    cardinality: str = Field(default="many_to_many")
    reverse_label: str = Field(default="")
    allow_circular: bool = Field(default=False)
    endpoint_constraints: dict[str, EndpointConstraintRequest] = Field(default_factory=dict)
    # Hierarchy-contract classification (target-is-parent — see the domain
    # RelationshipSpec docstring). Wire key ``hierarchy`` (no casing change).
    hierarchy: bool = Field(default=False)
    #: Legal type pairings; empty keeps the source × target cross product.
    endpoint_pairs: list[EndpointPairRequest] = Field(default_factory=list, max_length=32)


class GranularityRequest(BaseRequest):
    """Granularity policy supplied on a ``grain=segment`` version.

    Rejected on any other grain in the route — silently dropping it would let an
    author believe their policy took effect. Body rules (the window must be
    satisfiable, the strategy must be implemented, every queryable field must carry a
    role, padding must be bounded by one unit) are enforced by
    ``domain.granularity_policy``; this model only shapes the wire contract, so a
    mistyped key is a 400 rather than a silently-defaulted value.

    There is no ``overlap_ms``. It shrank the stride and so emitted MORE units over the
    same timeline, duplicating content in every overlap region — the opposite of what an
    operator setting "overlap" expects. Units tile, and a straddling phrase is kept
    matchable by ``phrase_padding_ms``, which extends the phrase surface forward without
    adding a document.
    """

    enabled: bool = Field(default=False)
    policy_version: int = Field(default=1)
    target_duration_ms: int = Field(default=0)
    minimum_duration_ms: int = Field(default=0)
    maximum_duration_ms: int = Field(default=0)
    boundary_strategy: str = Field(default="fixed")
    boundary_snap_tolerance_ms: int = Field(default=0)
    inclusion_threshold: float = Field(default=0.0)
    emit_partial_final_unit: bool = Field(default=True)
    phrase_padding_ms: int = Field(default=0)
    text_fields: list[str] = Field(default_factory=list)
    correlation_fields: list[str] = Field(default_factory=list)
    aggregate_fields: dict[str, str] = Field(default_factory=dict)
    member_fields: list[str] = Field(default_factory=list)


#: The role keys on :class:`GranularityRequest`, paired with the policy attribute each
#: one populates. Used to check role names against a major's declared field names: a
#: role naming a field the major does not declare is inert, and inert is the one outcome
#: this module exists to prevent.
GRANULARITY_ROLE_ATTRS: tuple[tuple[str, str], ...] = (
    ("textFields", "text_fields"),
    ("correlationFields", "correlation_fields"),
    ("aggregateFields", "aggregate_fields"),
    ("memberFields", "member_fields"),
)


def granularity_policy_wire(policy: Any) -> dict[str, Any]:
    """The camelCase wire shape for a :class:`~domain.granularity_policy.GranularityPolicy`.

    camelCase explicitly, and in one place. ``GranularityPolicy`` is an ``InternalModel`` —
    pure snake_case with no alias translation — so ``model_dump(by_alias=True)`` on it is a
    no-op that emits ``target_duration_ms``. Three routes serialize this policy (namespace
    config, block-version read, block-version create), and two serializers for one document
    is how a consumer comes to read ``targetDurationMs`` from one lane and
    ``target_duration_ms`` from another.

    Mirrors :class:`GranularityRequest` key for key, which is what makes a read-back
    re-submittable: the shape a caller gets from a ``GET`` is a valid ``POST`` body.
    """
    return {
        "enabled": policy.enabled,
        "policyVersion": policy.policy_version,
        "targetDurationMs": policy.target_duration_ms,
        "minimumDurationMs": policy.minimum_duration_ms,
        "maximumDurationMs": policy.maximum_duration_ms,
        "boundaryStrategy": policy.boundary_strategy,
        "boundarySnapToleranceMs": policy.boundary_snap_tolerance_ms,
        "inclusionThreshold": policy.inclusion_threshold,
        "emitPartialFinalUnit": policy.emit_partial_final_unit,
        "phrasePaddingMs": policy.phrase_padding_ms,
        # Without these the builder receives no fields to concatenate and every
        # unit is searchably inert, which is exactly the defect that made
        # `textFields` exist. The other three roles travel for the same reason:
        # the builder cannot preserve correlation, reduce a numeric, or route a
        # field to `_source` if it is never told which is which.
        "textFields": list(policy.text_fields),
        "correlationFields": list(policy.correlation_fields),
        "aggregateFields": dict(policy.aggregate_fields),
        "memberFields": list(policy.member_fields),
    }


class BlockPresentationRequest(BaseRequest):
    """The COMPLETE presentation payload a block create/PATCH accepts.

    Closed (``extra="forbid"`` via BaseRequest) and covering BOTH halves of the
    canonical model — the block-rendering fields every scope uses AND the
    entity/collection type defaults. The route used to accept an untyped dict
    and construct the narrow record directly, and ``extra="ignore"`` on the
    record meant every type-default field a template or author supplied was
    silently dropped: it stored, published and projected as if never written.
    A closed model turns that silent loss into a 400.

    Scope legality is NOT enforced here (a request model cannot see the block's
    scope) — ``domain.presentation.assert_type_presentation_scope`` does that in
    the route. Bounds ARE enforced here; see the module-level rationale.
    """

    # Block rendering (every scope)
    group: _PresentationStr | None = Field(default=None)
    group_order: int | None = Field(default=None)
    order: int | None = Field(default=None)
    icon: _PresentationStr | None = Field(default=None)
    color: _PresentationStr | None = Field(default=None)
    levels: list[dict[str, Any]] = Field(default_factory=list)
    ontology_refs: list[_OntologyRefStr] = Field(
        default_factory=list, max_length=_MAX_ONTOLOGY_REFS
    )

    # Field display (every scope; display only). Bounded and de-duplicated here so a bad list
    # never reaches the store. Names are checked against the block's fields in the PATCH route.
    field_display: list[FieldDisplayEntryRequest] = Field(
        default_factory=list, max_length=MAX_DISPLAY_FIELD_NAMES
    )
    unnamed_keys: Literal["more", "hidden"] = Field(default="more")

    @field_validator("field_display", mode="before")
    @classmethod
    def _null_is_empty(cls, value: Any) -> Any:
        return [] if value is None else value

    @field_validator("unnamed_keys", mode="before")
    @classmethod
    def _null_is_more(cls, value: Any) -> Any:
        return "more" if value is None else value

    @field_validator("field_display")
    @classmethod
    def _no_repeated_name(
        cls, entries: list[FieldDisplayEntryRequest]
    ) -> list[FieldDisplayEntryRequest]:
        names = [entry.name for entry in entries]
        repeated = sorted({n for n in names if names.count(n) > 1})
        if repeated:
            raise ValueError(
                f"a name may appear once in the list (repeated: {', '.join(repeated)})"
            )
        return entries

    # Entity/collection type defaults
    plural_display_name: _PresentationStr | None = Field(default=None)
    list_columns: list[_PointerStr] = Field(default_factory=list, max_length=_MAX_LIST_ENTRIES)
    facet_order: list[_PointerStr] = Field(default_factory=list, max_length=_MAX_LIST_ENTRIES)
