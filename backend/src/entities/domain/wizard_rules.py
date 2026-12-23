"""Wizard recommendation rules: schema signals → an archetype and a section plan. Pure.

Identical inputs must always produce the same explainable draft. So this
module is a table of rules over FACTS, with no I/O, no clock and no randomness — the
same shape as :func:`domain.view_update_availability.readopt_decision`, whose docstring says
"order is the specification" and means it.

## What a signal is, and why every section carries one

A recommendation an author cannot interrogate is a guess with a confident font. So a
planned section names **the schema signal that produced it** — "your type declares a
``geoPoint`` field" — and a section the archetype ships but this type cannot bind is
kept and marked **hidden with the reason it is hidden**, rather than deleted. Deleting
it would erase the one fact the author most needs: the archetype expected something
their type does not have, and adding it later is how the section turns on.

## The signals are exactly the facts the registry holds — no more

This is the part where a wizard is tempted to become a heuristic. The registry answers
five questions and this module asks only those five:

* **geo** — a field whose DECLARED type is ``geoPoint``. Not a lat/long pair, not a
  string called "location": ``domain.view_semantics.GEO_FIELD_TYPES`` is the single
  source of truth, and the compiler lowers ``geoPoint`` to a JSON ``object``, so only
  the declared token can answer this.
* **temporal** — a field declared ``date`` / ``datetime`` / ``timerange``. ``timecode``
  is deliberately NOT temporal here: it is a legal declared type that the ``timeline``
  component's contract refuses (``ENTITYVIEW-022``), so proposing a timeline off one
  would produce a draft the publish gate blocks.
* **interval** — two or more temporal fields, or one ``timerange``. This is the only
  honest way to tell "a thing that happens over time" from "a thing with a date on
  it": a single ``birthDate`` makes a person, not an event, and nothing in the registry
  says which is which. Field NAMES are never inspected — a rule that matched
  ``startDate`` would silently exclude every tenant that named theirs ``begins``.
* **hierarchy** — a relationship type carrying ``hierarchy: True`` whose endpoints
  touch this type. ``part-of`` is the platform's only one; a tenant may import more.
* **relationship reach** — how many live relationship types touch this type at all,
  and whether any of them can carry participants (a non-hierarchy contract).

**There is no sequence signal, because the registry has no sequence fact.** No
prev/next, ordinal or sequential classification exists anywhere in the product today —
the ``sequence-strip`` component exists and the shipped hierarchy archetype points one
at ``part-of``. So a ``sequence-strip`` section is planned only where a hierarchy
contract exists, and its explanation says which relationship it is ordering by. The
convention that would make it a first-class signal is not built yet.

**And there is no per-type asset-linkage fact.** ``ASSETPRED#v1`` is tenant-wide over
the asset family and answers "which asset fields are filterable", not "does this type
have assets". Every shipped archetype offers an asset section unconditionally and that
is the honest behaviour: assets attach at runtime, so a type with none today has some
tomorrow, and an asset section binds nothing type-specific. Its signal says so.

## Absent facts SKIP, exactly as they do in the validator

An unresolved field set does not mean "this type has no fields" — it means nobody
knows. A rule that cannot see its fact proposes nothing and, where the archetype
already ships a section needing that fact, marks it hidden with an ``unknown`` reason
rather than an accusation. Mirrors ``ResolutionInputs``' posture verbatim.

"""

from __future__ import annotations

from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from typing import Any

from domain.placeholders import (
    ENTITY_TYPE_PLACEHOLDER,
    placeholder_names,
    substitute_placeholders,
)
from domain.view_semantics import (
    COMPONENT_CONTRACTS,
    GEO_FIELD_TYPES,
    TIMELINE_FIELD_TYPES,
    FieldSet,
    RelationshipContract,
    far_side_types,
)

__all__ = [
    "ARCHETYPES",
    "ARCHETYPE_CUSTOM",
    "ARCHETYPE_EVENT",
    "ARCHETYPE_HIERARCHY",
    "ARCHETYPE_MEDIA",
    "ARCHETYPE_TEMPLATES",
    "CANNOT_BIND_REASON_REFERENCE_NOT_CARRIED",
    "CANNOT_BIND_REASON_TITLE_NOT_DECLARED",
    "EXCLUDED_REASON_GRAPH_NOT_WANTED",
    "HIDDEN_REASON_FIELDS_NOT_AVAILABLE",
    "HIDDEN_REASON_NO_GEO_FIELD",
    "HIDDEN_REASON_NO_INTERVAL",
    "HIDDEN_REASON_NO_HIERARCHY",
    "HIDDEN_REASON_NO_RELATIONSHIP",
    "HIDDEN_REASON_NO_TEMPORAL_FIELD",
    "HIDDEN_REASON_UNKNOWN_FIELDS",
    "HIDDEN_REASON_UNKNOWN_RELATIONSHIPS",
    "SIGNAL_ASSET_PLANE",
    "SIGNAL_BASELINE",
    "SIGNAL_CHROME",
    "SIGNAL_GEO_FIELD",
    "SIGNAL_HIERARCHY_CONTRACT",
    "SIGNAL_INTERVAL_FIELDS",
    "SIGNAL_PARTICIPANT_RELATIONSHIPS",
    "SIGNAL_RELATIONSHIP_REACH",
    "SIGNAL_TEMPORAL_FIELD",
    "STARTING_POINTS",
    "STARTING_POINT_AI",
    "STARTING_POINT_BLANK",
    "STARTING_POINT_TEMPLATE",
    "ArchetypeRecommendation",
    "PlannedSection",
    "TypeSignals",
    "WizardAnswers",
    "WizardPlan",
    "answers_from_wire",
    "apply_answers",
    "compose_definition",
    "base_for_answers",
    "detect_signals",
    "plan_view",
    "recommend_archetype",
]


# ---------------------------------------------------------------------------
# The closed vocabularies
# ---------------------------------------------------------------------------

#: A type in a parent/child contract. The strongest structural statement the
#: registry makes about a type, which is why it opens the ladder.
ARCHETYPE_HIERARCHY = "hierarchy"
#: A thing that happens over an interval and involves other entities.
ARCHETYPE_EVENT = "event"
#: A thing assets and relationships hang off — the commonest shape.
ARCHETYPE_MEDIA = "media"
#: The explicit else. Not a failure: a type with no signals gets a real page
#: (details + related) and the explanation says exactly why it is the floor.
ARCHETYPE_CUSTOM = "custom"

#: Ladder order, most specific first. :func:`recommend_archetype` implements this
#: sequence as a flat ladder of guards rather than a loop over this tuple (each rung
#: tests a different fact, so a loop would need a table of predicates that is harder to
#: read than the ladder) — and a test asserts the rejections come back in exactly this
#: order, so the two cannot drift.
ARCHETYPES = (ARCHETYPE_HIERARCHY, ARCHETYPE_EVENT, ARCHETYPE_MEDIA, ARCHETYPE_CUSTOM)

#: Archetype → the shipped Templates resource whose body is its base. Named here so
#: the recommendation is addressable (the wizard fetches the body by entry id) and so
#: a renamed seed breaks a test rather than a deployment.
ARCHETYPE_TEMPLATES = {
    ARCHETYPE_HIERARCHY: "entity-view-archetype-hierarchy",
    ARCHETYPE_EVENT: "entity-view-archetype-event",
    ARCHETYPE_MEDIA: "entity-view-archetype-media",
    ARCHETYPE_CUSTOM: "entity-view-archetype-custom",
}

#: The type declares a ``geoPoint`` field.
SIGNAL_GEO_FIELD = "geo-field"
#: The type declares a ``date`` / ``datetime`` / ``timerange`` field.
SIGNAL_TEMPORAL_FIELD = "temporal-field"
#: Two or more temporal fields, or one ``timerange`` — an interval, not a stamp.
SIGNAL_INTERVAL_FIELDS = "interval-fields"
#: A ``hierarchy: True`` relationship contract touches this type.
SIGNAL_HIERARCHY_CONTRACT = "hierarchy-contract"
#: A non-hierarchy relationship contract touches this type.
SIGNAL_PARTICIPANT_RELATIONSHIPS = "participant-relationships"
#: How many live relationship contracts touch this type at all.
SIGNAL_RELATIONSHIP_REACH = "relationship-reach"
#: The asset plane is readable for this tenant. NOT "this type has assets" — no such
#: fact exists, and the signal's own name is the honest version.
SIGNAL_ASSET_PLANE = "asset-plane"
#: No signal: every type gets its own metadata. The floor, named rather than implied.
SIGNAL_BASELINE = "baseline"
#: Page furniture rather than content — the graph launcher. A section that is never
#: hidden still must not claim a signal the type does not exhibit.
SIGNAL_CHROME = "chrome"

#: Why a section the archetype ships is hidden. One reason per section, for the same
#: reason ``ReAdoptDecision`` carries one: a section hidden for three reasons is
#: hidden, and the author can only act on the first thing missing.
HIDDEN_REASON_NO_GEO_FIELD = "noGeoField"
HIDDEN_REASON_NO_TEMPORAL_FIELD = "noTemporalField"
#: The type declares a date but not an INTERVAL (two of them, or a range). Its own
#: reason because the wizard renders it: telling an author with a ``birthDate`` that their
#: type "has no date field" sends them to add one that is already there.
HIDDEN_REASON_NO_INTERVAL = "noIntervalFields"
HIDDEN_REASON_NO_HIERARCHY = "noHierarchyContract"
HIDDEN_REASON_NO_RELATIONSHIP = "relationshipNotAvailable"
#: A field-bound section names fields this type does not have, and its component has no
#: required TYPE the wizard could re-point it by. ``field-group`` is the case: choosing
#: which of a type's fields an author cares about is a guess, so the section is kept and
#: hidden rather than filled with an arbitrary selection.
HIDDEN_REASON_FIELDS_NOT_AVAILABLE = "fieldsNotAvailable"
HIDDEN_REASON_UNKNOWN_FIELDS = "fieldSetUnknown"
HIDDEN_REASON_UNKNOWN_RELATIONSHIPS = "relationshipCatalogUnknown"

#: Why a VISIBLE section lost a reference (a refinement of `cannot_bind`).
#: Not ``fieldsNotAvailable``: a dropped edge column or saved filter is not a missing
#: FIELD on the entity type, and reporting it as one sent the author to the wrong schema.
CANNOT_BIND_REASON_REFERENCE_NOT_CARRIED = "referenceNotCarried"
#: The header's title binding names a field this type does not declare. Publish-only rule
#: 026 refuses it later, so the wizard says it now rather than shipping a header that
#: cannot publish.
CANNOT_BIND_REASON_TITLE_NOT_DECLARED = "titleFieldNotDeclared"


# ---------------------------------------------------------------------------
# The facts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TypeSignals:
    """Everything the rules are allowed to know about one entity type.

    Built by :func:`detect_signals` from the same facts the semantic validator
    consumes, so the wizard and the publish gate cannot disagree about what a type
    has. ``None`` means UNKNOWN throughout, and unknown skips.
    """

    entity_type_id: str
    #: Declared-type tokens by field name, or ``None`` when the field set is unresolved.
    #:
    #: An EMPTY dict beside a non-empty :attr:`field_names` is a third state and it is not
    #: "declares nothing": the artifact resolved but carries no capabilities block, so the
    #: declared TOKENS are unknown while the names are not. Treating it as empty accused a
    #: type of having no geo field when nobody had looked — see :meth:`types_known`.
    field_types: dict[str, str] | None = None
    #: Field names, when known. Carried separately because a resolved artifact can answer
    #: "does this field exist?" while its capabilities block answers "what type is it?".
    field_names: frozenset[str] = frozenset()
    #: Live relationship contracts touching this type, keyed by id, or ``None`` when
    #: the catalog is unknown / non-authoritative (a platform-scope authoring pass).
    relationships: dict[str, RelationshipContract] | None = None
    #: Whether the asset plane's predicate set is readable. ``None`` = unknown.
    asset_plane_known: bool | None = None
    #: The filterable asset fields themselves, when known — what a section's
    #: ``savedFilters`` may legally reference (``ENTITYVIEW-023``). ``None`` = unknown,
    #: which skips the check rather than stripping a filter nobody judged.
    asset_predicate_fields: frozenset[str] | None = None
    #: Entity types whose catalog row declares a geo display role — the types a
    #: relationship-sourced map can plot (``ResolutionInputs.geo_types``). ``None`` =
    #: unknown, which never proposes a relationship map.
    geo_types: frozenset[str] | None = None

    # -- derived, and each one is a named signal --------------------------------

    @property
    def types_known(self) -> bool:
        """Whether the DECLARED type tokens are readable at all.

        ``None`` types, or empty types beside known names, are both unknown: the first
        because nothing resolved, the second because what resolved cannot answer the
        question. Unknown SKIPS — it never accuses a type of lacking a field.
        """
        if self.field_types is None:
            return False
        return bool(self.field_types) or not self.field_names

    @property
    def geo_fields(self) -> tuple[str, ...]:
        return self._fields_of_types(GEO_FIELD_TYPES)

    @property
    def temporal_fields(self) -> tuple[str, ...]:
        return self._fields_of_types(TIMELINE_FIELD_TYPES)

    @property
    def has_interval(self) -> bool:
        """Two temporal fields, or one ``timerange``.

        The distinction the archetype ladder turns on, and the only one the registry
        supports: a single date is an attribute of a thing, a pair or a range is the
        thing's extent. Field names are never consulted.
        """
        if not self.types_known:
            return False
        temporal = self.temporal_fields
        if len(temporal) >= 2:
            return True
        return any(self.field_types.get(name) == "timerange" for name in temporal)

    @property
    def hierarchy_relationships(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                contract.id
                for contract in (self.relationships or {}).values()
                if contract.hierarchy and not contract.deprecated
            )
        )

    @property
    def participant_relationships(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                contract.id
                for contract in (self.relationships or {}).values()
                if not contract.hierarchy and not contract.deprecated
            )
        )

    @property
    def live_relationships(self) -> tuple[str, ...]:
        """Every non-deprecated contract touching this type, hierarchy ones included.

        Distinct from :attr:`participant_relationships`, which the archetype LADDER uses:
        a hierarchy contract does not make a type an event, but a ``relationship-list``
        may legitimately bind one (a "parts of this" list), so bindability asks the wider
        question and the ladder asks the narrower one.
        """
        return tuple(
            sorted(
                contract.id
                for contract in (self.relationships or {}).values()
                if not contract.deprecated
            )
        )

    @property
    def relationship_reach(self) -> int:
        return len([c for c in (self.relationships or {}).values() if not c.deprecated])

    @property
    def geo_relationships(self) -> tuple[str, ...]:
        """Live relationships whose FAR side can carry a point, sorted by id.

        The facts a map needs when the type has no point of its own: a story place has no
        coordinate, but its ``depicts`` edges face real locations, each of which does. The
        far side is judged exactly as ENTITYVIEW-047 judges it (``far_side_types``), so the
        wizard never proposes a binding the validator would refuse. Empty when either fact
        is unknown — unknown proposes nothing.
        """
        if self.geo_types is None or self.relationships is None:
            return ()
        return tuple(
            sorted(
                contract.id
                for contract in self.relationships.values()
                if not contract.deprecated
                and far_side_types(contract, self.entity_type_id) & self.geo_types
            )
        )

    def _fields_of_types(self, tokens: tuple[str, ...]) -> tuple[str, ...]:
        """Fields of the given declared types, in the type's own DECLARATION order.

        Not alphabetical. Sorting produced ``("endDate", "startDate")`` — an interval
        rendered end-first — and there is no fact that says which of two dates is the
        start, so the author's own declaration order is the only non-arbitrary answer.
        Deterministic either way: the same field set always yields the same tuple.
        """
        if not self.types_known:
            return ()
        wanted = set(tokens)
        return tuple(name for name, token in (self.field_types or {}).items() if token in wanted)

    def detected(self) -> tuple[str, ...]:
        """Every signal that holds, in vocabulary order. The explanation's evidence."""
        found: list[str] = [SIGNAL_BASELINE]
        if self.hierarchy_relationships:
            found.append(SIGNAL_HIERARCHY_CONTRACT)
        if self.temporal_fields:
            found.append(SIGNAL_TEMPORAL_FIELD)
        if self.has_interval:
            found.append(SIGNAL_INTERVAL_FIELDS)
        if self.geo_fields:
            found.append(SIGNAL_GEO_FIELD)
        if self.participant_relationships:
            found.append(SIGNAL_PARTICIPANT_RELATIONSHIPS)
        if self.relationship_reach:
            found.append(SIGNAL_RELATIONSHIP_REACH)
        if self.asset_plane_known:
            found.append(SIGNAL_ASSET_PLANE)
        return tuple(found)


def detect_signals(
    entity_type_id: str,
    *,
    field_sets: dict[str, FieldSet] | None = None,
    relationship_types: dict[str, RelationshipContract] | None = None,
    relationship_catalog_authoritative: bool = True,
    asset_predicate_fields: frozenset[str] | None = None,
    geo_types: frozenset[str] | None = None,
) -> TypeSignals:
    """Build the facts from the same inputs the semantic validator takes.

    Deliberately the same argument names as :class:`~domain.view_semantics.ResolutionInputs`
    so one resolver feeds both, and so a fact that skips a validator rule also skips
    the wizard rule that would have proposed the binding it refuses.

    A non-authoritative relationship catalog is treated as UNKNOWN rather than empty:
    a platform-scope authoring pass is written against the SYSTEM partition and later
    resolved against N tenant catalogs, so absence there proves nothing — the same
    reasoning ``relationship_catalog_authoritative`` already carries.
    """
    field_set = (field_sets or {}).get(entity_type_id) if field_sets is not None else None
    relationships: dict[str, RelationshipContract] | None = None
    if relationship_types is not None and relationship_catalog_authoritative:
        relationships = {
            contract.id: contract
            for contract in relationship_types.values()
            if _touches(contract, entity_type_id)
        }
    return TypeSignals(
        entity_type_id=entity_type_id,
        field_types=dict(field_set.types) if field_set is not None else None,
        field_names=field_set.names if field_set is not None else frozenset(),
        relationships=relationships,
        asset_plane_known=None if asset_predicate_fields is None else True,
        asset_predicate_fields=asset_predicate_fields,
        geo_types=geo_types,
    )


def _event_rejection(signals: TypeSignals) -> str:
    """Which half of the event test failed, said precisely.

    Three distinguishable states, and the wizard renders the answer: no date at all, a date
    but no interval, or an interval with nobody to participate.
    """
    if not signals.has_interval:
        return (
            HIDDEN_REASON_NO_INTERVAL
            if signals.temporal_fields
            else HIDDEN_REASON_NO_TEMPORAL_FIELD
        )
    return HIDDEN_REASON_NO_RELATIONSHIP


def _touches(contract: RelationshipContract, entity_type_id: str) -> bool:
    """Whether a relationship contract has this type at either endpoint.

    An UNCONSTRAINED endpoint set (empty) touches everything: the contract declares no
    restriction, so excluding it would hide a relationship the author may legitimately
    bind. That is the skip-not-accuse posture applied to a set rather than to a ``None``.
    """
    if not contract.source_types and not contract.target_types:
        return True
    return entity_type_id in contract.source_types or entity_type_id in contract.target_types


# ---------------------------------------------------------------------------
# The recommendation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ArchetypeRecommendation:
    """Which archetype, on the strength of which signals, and why not the others."""

    archetype: str
    base_template: str
    #: The signals that decided it — not every signal the type has.
    deciding_signals: tuple[str, ...]
    #: The rungs that were tested and did not hold, in order. The "precedence note".
    rejected: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "archetype": self.archetype,
            "base_template": self.base_template,
            "deciding_signals": list(self.deciding_signals),
            "rejected": [
                {"archetype": archetype, "reason": reason} for archetype, reason in self.rejected
            ],
        }


def recommend_archetype(signals: TypeSignals) -> ArchetypeRecommendation:
    """Pick one archetype. **Order is the specification.**

    1. **hierarchy** — a parent/child contract is the strongest thing the registry says
       about a type, and it changes the page's whole spine (children, ancestry) rather
       than adding a section. A series that also has assets is still a series.
    2. **event** — an INTERVAL (two temporal fields or a ``timerange``) *and* something
       to participate: a thing that happens, with participants. A single date is not an
       event, which is why the interval test and not the temporal one sits here.
    3. **media** — anything with relationship reach or a readable asset plane. The
       commonest shape, and the one the four shipped seeds mostly are.
    4. **custom** — the explicit else. A type with no signals still gets details and a
       related list; what it does not get is a guess.

    Every rung that fails records WHY, so the review step can show an author the
    alternative bases and the reason each was not chosen.
    """
    rejected: list[tuple[str, str]] = []

    if signals.hierarchy_relationships:
        return ArchetypeRecommendation(
            archetype=ARCHETYPE_HIERARCHY,
            base_template=ARCHETYPE_TEMPLATES[ARCHETYPE_HIERARCHY],
            deciding_signals=(SIGNAL_HIERARCHY_CONTRACT,),
        )
    rejected.append((ARCHETYPE_HIERARCHY, HIDDEN_REASON_NO_HIERARCHY))

    if signals.has_interval and signals.participant_relationships:
        return ArchetypeRecommendation(
            archetype=ARCHETYPE_EVENT,
            base_template=ARCHETYPE_TEMPLATES[ARCHETYPE_EVENT],
            deciding_signals=(SIGNAL_INTERVAL_FIELDS, SIGNAL_PARTICIPANT_RELATIONSHIPS),
            rejected=tuple(rejected),
        )
    rejected.append((ARCHETYPE_EVENT, _event_rejection(signals)))

    if signals.relationship_reach or signals.asset_plane_known:
        deciding = []
        if signals.relationship_reach:
            deciding.append(SIGNAL_RELATIONSHIP_REACH)
        if signals.asset_plane_known:
            deciding.append(SIGNAL_ASSET_PLANE)
        return ArchetypeRecommendation(
            archetype=ARCHETYPE_MEDIA,
            base_template=ARCHETYPE_TEMPLATES[ARCHETYPE_MEDIA],
            deciding_signals=tuple(deciding),
            rejected=tuple(rejected),
        )
    rejected.append((ARCHETYPE_MEDIA, HIDDEN_REASON_NO_RELATIONSHIP))

    return ArchetypeRecommendation(
        archetype=ARCHETYPE_CUSTOM,
        base_template=ARCHETYPE_TEMPLATES[ARCHETYPE_CUSTOM],
        deciding_signals=(SIGNAL_BASELINE,),
        rejected=tuple(rejected),
    )


# ---------------------------------------------------------------------------
# The section plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PlannedSection:
    """One section of the plan, with the reason it is there and the reason it is not on.

    ``hidden_reason`` is set exactly when ``hidden`` is true, and it is a KEY rather
    than prose: the surface renders the sentence, and a client that branches on the
    rule can offer the fix ("add a geoPoint field to this type").

    ``dropped_binding`` names what had to come OFF the section for the definition to be
    publishable. Hiding alone is not enough and the wizard test matrix is what proved it: the
    semantic validator judges bindings in EVERY section, visible or not (``_is_visible``
    gates only the budget, the content requirement and the graph-launcher rule), so a
    hidden section still pointing at a relationship type this tenant does not have is a
    blocking ``ENTITYVIEW-019``. The reference is therefore removed and reported, rather
    than left in place to refuse the author's publish.
    """

    section_id: str
    component: str
    signal: str
    hidden: bool = False
    hidden_reason: str | None = None
    #: The reference removed so the section could ship inert — a relationship type id,
    #: or the field list, depending on what the component binds.
    dropped_binding: str | None = None
    #: The reference this plan bound INSTEAD of the archetype's, when the archetype named
    #: fields this type does not have but the type has its own of the right kind. A
    #: recommendation engine that can re-point should: hiding a timeline because the
    #: archetype said ``startDate`` and the type says ``airDate`` would be refusing to do
    #: the one thing the author came for.
    rebound_binding: str | None = None
    #: ``True`` when the AUTHOR's answers, not the rules, took this section out of the
    #: draft. Kept distinct from ``hidden``: a hidden section ships INERT and turns
    #: itself on when the type grows the field it wants, whereas an excluded one is
    #: never written at all. Conflating them would tell an author their choice was a
    #: schema limitation, or a schema limitation was their choice.
    excluded_by_answer: bool = False
    #: Why the answers excluded it — a KEY, same contract as ``hidden_reason``.
    excluded_reason: str | None = None
    #: Whether this component counts as CONTENT for the publish gate's "at least one
    #: visible content section" rule (``ENTITYVIEW-025``). Carried onto the plan because
    #: the review step has to be able to warn that a draft it is about to create can never
    #: publish, and the client must not re-derive the component table to find out.
    is_content: bool = True
    #: The section body as it will appear in the definition, verbatim from the
    #: archetype (substituted) minus any dropped reference. The plan is a VIEW of the
    #: base template, not a second authoring language.
    body: dict[str, Any] = dataclass_field(default_factory=dict)

    @property
    def included_by_default(self) -> bool:
        """Whether the review step's include toggle starts ON.

        A rule-hidden section starts OFF because the mock's ``Sequence strip OFF`` row
        is exactly this case, and an author who turns it on gets an inert section they
        then have to bind. An answer-excluded one starts OFF because they said so.
        """
        return not self.hidden and not self.excluded_by_answer

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "section_id": self.section_id,
            "component": self.component,
            "signal": self.signal,
            "hidden": self.hidden,
            "excluded_by_answer": self.excluded_by_answer,
            "included_by_default": self.included_by_default,
            "is_content": self.is_content,
        }
        if self.hidden_reason:
            data["hidden_reason"] = self.hidden_reason
        if self.excluded_reason:
            data["excluded_reason"] = self.excluded_reason
        if self.dropped_binding:
            data["dropped_binding"] = self.dropped_binding
        if self.rebound_binding:
            data["rebound_binding"] = self.rebound_binding
        return data


@dataclass(frozen=True)
class WizardPlan:
    """The whole recommendation: the wizard's record of what was decided and why."""

    entity_type_id: str
    recommendation: ArchetypeRecommendation
    sections: tuple[PlannedSection, ...]
    #: Section id → the relationship type it binds, for the review step's summary.
    relationship_profiles: dict[str, str] = dataclass_field(default_factory=dict)
    #: The graph default the archetype ships, verbatim. Not re-decided here: the
    #: publish gate has its own depth/launch-point rules and a second opinion would
    #: be a second place they can diverge.
    graph_default: dict[str, Any] = dataclass_field(default_factory=dict)
    #: Every signal the type exhibits — not just the deciding ones. The review step
    #: renders these as the schema-signal chips, which is why they ride on the
    #: plan rather than being recomputed by the surface.
    detected_signals: tuple[str, ...] = ()
    #: Placeholders the archetype declares that this domain could not fill. Non-empty
    #: means the plan is NOT instantiable — the wizard must collect them.
    unresolved_placeholders: frozenset[str] = frozenset()
    #: The body a draft would be created from, or ``None`` when unresolved
    #: placeholders remain.
    definition: dict[str, Any] | None = None
    #: The archetype's header block, verbatim (substituted). Carried because the review
    #: step renders a header row (mockup) and the header is a TOP-LEVEL block of the
    #: definition, not a section — reading it out of ``definition`` would leave the
    #: surface with nothing to render for the one row it always shows, on exactly the
    #: plans (unresolved placeholders) where ``definition`` is ``None``.
    header_default: dict[str, Any] = dataclass_field(default_factory=dict)
    #: The header's title binding when this type does not declare that field — a can't-bind
    #: fact the section walk cannot find, because the header is not a section.
    header_unbindable: str | None = None
    #: Answer ids the plan could not act on — section ids in the author's ordering that
    #: this base does not contain (they changed base after ordering). Reported rather
    #: than silently dropped: an ordering that quietly stops applying is how an author
    #: concludes the wizard ignores them.
    stale_priorities: tuple[str, ...] = ()
    #: Plain-language notes about what the AUTHOR's answers changed, appended to the
    #: explanation. Empty on a plan no answers were applied to.
    answer_notes: tuple[str, ...] = ()

    @property
    def visible_sections(self) -> tuple[PlannedSection, ...]:
        return tuple(section for section in self.sections if not section.hidden)

    @property
    def included_sections(self) -> tuple[PlannedSection, ...]:
        """The sections a draft created from this plan would actually carry as visible.

        The CTA's count. ``visible_sections`` answers "what the RULES could bind";
        this answers "what the author is about to get", and the two differ the moment
        an answer excludes something. The mockup's ``8 sections`` counts plan ROWS
        including a hidden one — the spine's visible-section count wins (confessed
        mock artifact).
        """
        return tuple(section for section in self.sections if section.included_by_default)

    def cannot_bind(self) -> tuple[dict[str, Any], ...]:
        """The honest can't-bind list: every section the type cannot support, and why.

        Assembled from the same fields the sections carry rather than re-derived, so
        the note the surface shows and the ``visible: false`` in the document can never
        disagree. Includes sections that shipped with a reference REMOVED
        (``dropped_binding``) even though they are visible — losing a column is a
        can't-bind fact the author needs, and it is the one the mockup's "one thing
        couldn't bind" note is about.
        """
        rows: list[dict[str, Any]] = []
        for section in self.sections:
            if section.hidden:
                rows.append(
                    {
                        "section_id": section.section_id,
                        "component": section.component,
                        "reason": section.hidden_reason,
                        "outcome": "hidden",
                        "dropped_binding": section.dropped_binding,
                    }
                )
            elif section.dropped_binding:
                rows.append(
                    {
                        "section_id": section.section_id,
                        "component": section.component,
                        # NOT `fieldsNotAvailable`: what came off is an edge column or a
                        # saved filter, and calling that a missing FIELD on the entity type
                        # sent the author to the wrong schema to fix it.
                        "reason": CANNOT_BIND_REASON_REFERENCE_NOT_CARRIED,
                        "outcome": "reference-removed",
                        "dropped_binding": section.dropped_binding,
                    }
                )
        if self.header_unbindable:
            rows.append(
                {
                    "section_id": "header",
                    "component": "header",
                    "reason": CANNOT_BIND_REASON_TITLE_NOT_DECLARED,
                    "outcome": "publish-blocked",
                    "dropped_binding": self.header_unbindable,
                }
            )
        return tuple(rows)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_type_id": self.entity_type_id,
            **self.recommendation.to_dict(),
            "detected_signals": list(self.detected_signals),
            "sections": [section.to_dict() for section in self.sections],
            "relationship_profiles": dict(self.relationship_profiles),
            "graph_default": dict(self.graph_default),
            "header_default": dict(self.header_default),
            "header_unbindable": self.header_unbindable,
            "unresolved_placeholders": sorted(self.unresolved_placeholders),
            "stale_priorities": list(self.stale_priorities),
            "cannot_bind": [dict(row) for row in self.cannot_bind()],
            "explanation": self.explanation(),
        }

    def explanation(self) -> str:
        """One plain-language paragraph, assembled from the decisions themselves.

        Not a template string with the archetype dropped into it: the sentences are
        built from the recommendation's deciding signals and the hidden sections'
        reasons, so an explanation cannot drift from the plan it describes. The
        determinism line is part of it, because "identical inputs produce identical
        output" is a promise the author is entitled to see.
        """
        parts = [
            f"Recommended the {self.recommendation.archetype} archetype for "
            f"{self.entity_type_id} because "
            + _signals_in_words(self.recommendation.deciding_signals)
            + "."
        ]
        hidden = [section for section in self.sections if section.hidden]
        if hidden:
            parts.append(
                f"{len(hidden)} of {len(self.sections)} sections start hidden because this "
                "type does not have what they bind: "
                + ", ".join(f"{s.section_id} ({s.hidden_reason})" for s in hidden)
                + ". Each turns on by itself once the type declares it."
            )
        else:
            parts.append("Every section in this archetype binds against this type.")
        if self.unresolved_placeholders:
            parts.append(
                "This archetype needs values only you can supply: "
                + ", ".join(sorted(self.unresolved_placeholders))
                + "."
            )
        parts.extend(self.answer_notes)
        if self.stale_priorities:
            parts.append(
                "Your earlier ordering named sections this base does not have ("
                + ", ".join(self.stale_priorities)
                + "), so it did not apply to them."
            )
        parts.append(
            "These rules are deterministic: the same type registry and the same answers "
            "always produce this same plan."
            if self.answer_notes
            else "These rules are deterministic: the same type registry always produces "
            "this same plan."
        )
        return " ".join(parts)


#: Signal → the clause the explanation uses for it. Prose lives in ONE place so the
#: explanation cannot describe a signal the rules do not have.
_SIGNAL_WORDS = {
    SIGNAL_HIERARCHY_CONTRACT: "it takes part in a parent/child relationship contract",
    SIGNAL_INTERVAL_FIELDS: "it declares a time interval (two date fields or a range)",
    SIGNAL_TEMPORAL_FIELD: "it declares a date field",
    SIGNAL_GEO_FIELD: "it declares a geographic point",
    SIGNAL_PARTICIPANT_RELATIONSHIPS: "other entities can be related to it",
    SIGNAL_RELATIONSHIP_REACH: "relationship types reach it",
    SIGNAL_ASSET_PLANE: "assets can be attached to it",
    SIGNAL_BASELINE: "no other signal applied, so this is the floor rather than a guess",
    SIGNAL_CHROME: "it is page furniture rather than content",
}


def _signals_in_words(signals: tuple[str, ...]) -> str:
    clauses = [_SIGNAL_WORDS[signal] for signal in signals if signal in _SIGNAL_WORDS]
    if not clauses:
        return "no signal applied"
    if len(clauses) == 1:
        return clauses[0]
    return ", ".join(clauses[:-1]) + " and " + clauses[-1]


def plan_view(archetype_body: Any, signals: TypeSignals) -> WizardPlan:
    """Plan a view for one type from one archetype body.

    The archetype's own section order is preserved — it is a designed composition, and
    re-ordering it here would make the wizard's output differ from the template an
    author can also import directly. What this adds is per-section justification and
    the hidden marking for what this type cannot bind.

    ``archetype_body`` is passed in rather than read: this module is pure, and the
    bodies live in the Templates catalog behind a gateway (the wizard route fetches them).
    """
    body = substitute_placeholders(
        archetype_body if isinstance(archetype_body, dict) else {},
        {ENTITY_TYPE_PLACEHOLDER: signals.entity_type_id},
    )
    unresolved = frozenset(placeholder_names(body))

    sections: list[PlannedSection] = []
    profiles: dict[str, str] = {}
    raw_sections = body.get("sections")
    for index, raw in enumerate(raw_sections if isinstance(raw_sections, list) else []):
        if not isinstance(raw, dict):
            continue
        # `#index` rather than `section-{index}`: `#` is not legal in an authored section
        # id, so a synthetic key cannot collide with a real one (the convention
        # `domain.view_diff` already uses for id-less sections).
        section_id = str(raw.get("id") or f"#{index}")
        component = str(raw.get("component") or "")
        # A map on a type with no point of its own is re-pointed at a relationship that
        # faces located things BEFORE it is judged, rather than hidden for want of a geo
        # field: that is the only map such a type can have (a story place maps its
        # shooting locations). Recorded as the rebound binding, so the review step says so.
        raw, relationship_rebound = _rebind_map_to_relationship(raw, component, signals)
        signal, hidden_reason = _justify(component, raw, signals)
        planned_body = dict(raw)
        dropped: str | None = None
        rebound: str | None = relationship_rebound
        if hidden_reason is None:
            # The archetype may name fields THIS type does not have while having its own
            # of the required kind — an episode with `airDate` under an archetype written
            # for `startDate`/`endDate`. Re-pointing is the whole job; refusing would hide
            # a section the type can perfectly well support.
            planned_body, fields_rebound = _rebind_fields(planned_body, component, signals)
            rebound = rebound or fields_rebound
            planned_body, pruned = _prune_references(planned_body, component, signals)
            if pruned:
                dropped = ", ".join(pruned)
        else:
            # Hidden, not deleted: the archetype expected something this type does not
            # have, and that is the fact the author most needs. `visible: false` is the
            # contract's own way to say it.
            planned_body["visible"] = False
            # And the unbindable reference comes OFF, because hiding does not silence it:
            # the validator judges bindings in every section regardless of visibility, so
            # a hidden section pointed at a missing relationship type is still a blocking
            # ENTITYVIEW-019. Proved by the wizard test matrix, which failed until this ran.
            planned_body, dropped = _strip_unbindable(planned_body, component)
        component_contract = COMPONENT_CONTRACTS.get(component)
        sections.append(
            PlannedSection(
                section_id=section_id,
                component=component,
                signal=signal,
                hidden=hidden_reason is not None,
                hidden_reason=hidden_reason,
                dropped_binding=dropped,
                rebound_binding=rebound,
                # An UNKNOWN component counts as content: the publish gate's rule 025 is
                # about a page with nothing to read, and assuming a component we cannot
                # identify is chrome would warn about a page that is fine.
                is_content=component_contract.is_content if component_contract else True,
                body=planned_body,
            )
        )
        relationship_type = _relationship_type_of(planned_body)
        if relationship_type:
            # Keyed by section id, and a duplicate id is a definition the structural gate
            # refuses anyway — but the FIRST wins here rather than the last, matching the
            # renderer's own first-wins dedupe.
            profiles.setdefault(section_id, relationship_type)

    definition: dict[str, Any] | None = None
    if not unresolved and signals.entity_type_id:
        # An EMPTY type id substitutes to `""`, which is structurally invalid — claiming
        # such a plan is instantiable would hand the wizard a draft the create route
        # refuses.
        definition = dict(body)
        definition["sections"] = [section.body for section in sections]

    header = dict(body.get("header")) if isinstance(body.get("header"), dict) else {}
    return WizardPlan(
        entity_type_id=signals.entity_type_id,
        recommendation=recommend_archetype(signals),
        sections=tuple(sections),
        relationship_profiles=profiles,
        graph_default=dict(body.get("graph")) if isinstance(body.get("graph"), dict) else {},
        header_default=header,
        header_unbindable=_unbindable_title(header, signals),
        detected_signals=signals.detected(),
        unresolved_placeholders=unresolved,
        definition=definition,
    )


def _unbindable_title(header: dict[str, Any], signals: TypeSignals) -> str | None:
    """The header's title binding, when this type does not declare that field.

    The archetype's ``header.titleBinding`` is carried VERBATIM — it is the one binding
    ``plan_view`` never re-points, because a title is a judgement about what identifies an
    entity and no rule can make it. But an unbound title is not a silent matter: publish
    rule 026 (``title-resolves``) refuses it, so a wizard that said nothing would create a
    draft that cannot publish for a reason the author never saw.

    ``None`` when the field set is unknown — silence, not a pass, the same contract every
    other rule here follows.
    """
    binding = header.get("titleBinding")
    if not isinstance(binding, str) or not binding:
        return None
    if not signals.field_names:
        return None
    return None if binding in signals.field_names else binding


#: How many temporal fields a re-pointed timeline binds. Two, because that is the
#: interval shape every shipped timeline uses (a start and an end) and because a
#: timeline of eight dates is a table.
MAX_REBOUND_TEMPORAL_FIELDS = 2


def _rebind_map_to_relationship(
    section: dict[str, Any], component: str, signals: TypeSignals
) -> tuple[dict[str, Any], str | None]:
    """Re-point a fields-bound map at a geo-capable relationship, when the type needs it.

    Only when every condition holds, because each one is a fact rather than a guess:
    the section is a ``map`` with no relationship source yet, the type's declared field
    types are KNOWN and include no ``geoPoint`` (so its own-fields map could never plot),
    and at least one live relationship faces a type with a geo display role. The first
    such relationship by id is chosen — deterministic, and the author can change it.

    The section keeps its id, label, placement and style. Its own-fields binding comes
    off (it names fields this type does not have — ``ENTITYVIEW-021``), and the profile
    carries the relationship's date edge fields when the contract declares them, so the
    pins get a period without the wizard inventing a category.
    """
    if component != "map" or isinstance(section.get("relationshipProfile"), dict):
        return section, None
    if not signals.types_known or signals.geo_fields:
        return section, None
    candidates = signals.geo_relationships
    if not candidates:
        return section, None
    relationship_type = candidates[0]
    contract = (signals.relationships or {}).get(relationship_type)
    known_edge_fields = contract.edge_fields if contract is not None else None
    profile: dict[str, Any] = {"relationshipType": relationship_type}
    if known_edge_fields:
        dates = [name for name in ("startDate", "endDate") if name in known_edge_fields]
        if dates:
            profile["edgeFields"] = dates
    rebound = dict(section)
    rebound["relationshipProfile"] = profile
    bindings = dict(rebound.get("bindings") or {})
    bindings.pop("fields", None)
    if bindings:
        rebound["bindings"] = bindings
    else:
        rebound.pop("bindings", None)
    return rebound, relationship_type


def _rebind_fields(
    section: dict[str, Any], component: str, signals: TypeSignals
) -> tuple[dict[str, Any], str | None]:
    """Re-point a field-bound section at THIS type's fields of the required kind.

    Only for the two components whose contract names a required field TYPE — ``map``
    (geoPoint) and ``timeline`` (date/datetime/timerange). Everything else keeps the
    archetype's binding: re-pointing a ``field-group`` would be choosing which of a
    type's fields an author cares about, which is a guess rather than a rule.

    Returns the section unchanged when the archetype's own fields already exist on this
    type — an author who imported the matching schema gets the composition verbatim.
    """
    if signals.field_types is None:
        return section, None
    if component == "map":
        wanted = signals.geo_fields
    elif component == "timeline":
        wanted = signals.temporal_fields[:MAX_REBOUND_TEMPORAL_FIELDS]
    else:
        return section, None
    if not wanted:
        return section, None

    bindings = dict(section.get("bindings") or {})
    named = [str(item) for item in (bindings.get("fields") or []) if isinstance(item, str)]
    # EXISTENCE is not enough: a type can carry `startDate` as a *string* and its real
    # date under another name. Keeping the archetype's binding there proposes exactly the
    # binding the validator refuses (`ENTITYVIEW-022`), which is the inverse of this
    # module's contract. So the named fields must exist AND be of the required kind.
    if named and all(name in set(wanted) for name in named):
        return section, None

    rebound = dict(section)
    bindings["fields"] = list(wanted)
    rebound["bindings"] = bindings
    return rebound, ", ".join(wanted)


def _prune_references(
    section: dict[str, Any], component: str, signals: TypeSignals
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Drop the sub-references a bindable section names but this tenant cannot resolve.

    Two of them, and both are blocking findings the wizard would otherwise walk the
    author into:

    * ``relationshipProfile.edgeFields`` must be properties the EDGE actually carries
      (``ENTITYVIEW-028``). A shipped archetype binds the edge column its own relationship
      type declares (the event archetype's ``role`` on ``hasParticipant``), but a tenant's
      imported catalog may declare the type with other columns — and an unpruned reference
      turns that archetype's participants section into a refusal.
    * ``savedFilters`` must reference FILTERABLE asset fields (``ENTITYVIEW-023``). The
      archetypes carry none, but the template-clone entry point starts from the
      shipped seeds, and ``location-entity-view`` carries exactly this defect (found by
      the drift plane on a live account).

    Unknown SKIPS in both cases: ``edge_fields=None`` means nobody resolved them, and an
    absent predicate set means the same — pruning on a guess would delete an author's
    correct configuration.
    """
    pruned = dict(section)
    removed: list[str] = []

    profile = pruned.get("relationshipProfile")
    if isinstance(profile, dict) and isinstance(profile.get("edgeFields"), list):
        contract = (signals.relationships or {}).get(str(profile.get("relationshipType") or ""))
        known = contract.edge_fields if contract is not None else None
        if known is not None:
            kept = [f for f in profile["edgeFields"] if isinstance(f, str) and f in known]
            dropped = [f for f in profile["edgeFields"] if isinstance(f, str) and f not in known]
            if dropped:
                new_profile = dict(profile)
                if kept:
                    new_profile["edgeFields"] = kept
                else:
                    new_profile.pop("edgeFields", None)
                pruned["relationshipProfile"] = new_profile
                removed.extend(f"edgeFields.{name}" for name in dropped)

    # The same reference in its other spelling: a table column that reads the link
    # (``tableColumns``, source ``edge``). A column keeps the names the edge carries; one
    # left with none is dropped whole, because the contract refuses a column with no field.
    profile = pruned.get("relationshipProfile")
    if isinstance(profile, dict) and isinstance(profile.get("tableColumns"), list):
        contract = (signals.relationships or {}).get(str(profile.get("relationshipType") or ""))
        known = contract.edge_fields if contract is not None else None
        if known is not None:
            kept_columns: list[Any] = []
            dropped_names: list[str] = []
            for column in profile["tableColumns"]:
                if not isinstance(column, dict) or column.get("source") != "edge":
                    kept_columns.append(column)
                    continue
                names = [f for f in column.get("fields") or [] if isinstance(f, str)]
                dropped_names.extend(f for f in names if f not in known)
                carried = [f for f in names if f in known]
                if carried:
                    kept_columns.append({**column, "fields": carried})
            if dropped_names:
                new_profile = dict(profile)
                if kept_columns:
                    new_profile["tableColumns"] = kept_columns
                else:
                    new_profile.pop("tableColumns", None)
                pruned["relationshipProfile"] = new_profile
                removed.extend(f"tableColumns.{name}" for name in dropped_names)

    contract = COMPONENT_CONTRACTS.get(component)
    filters = pruned.get("savedFilters")
    if (
        contract is not None
        and contract.consumes_saved_filters
        and isinstance(filters, list)
        and signals.asset_predicate_fields is not None
    ):
        kept_filters = [f for f in filters if _filter_field(f) in signals.asset_predicate_fields]
        dropped_filters = [
            f for f in filters if _filter_field(f) not in signals.asset_predicate_fields
        ]
        if dropped_filters:
            if kept_filters:
                pruned["savedFilters"] = kept_filters
            else:
                pruned.pop("savedFilters", None)
            removed.extend(f"savedFilters.{_filter_field(f)}" for f in dropped_filters)

    return pruned, tuple(removed)


def _filter_field(saved_filter: Any) -> str:
    if isinstance(saved_filter, dict) and isinstance(saved_filter.get("field"), str):
        return saved_filter["field"]
    return ""


def _strip_unbindable(section: dict[str, Any], component: str) -> tuple[dict[str, Any], str | None]:
    """Remove the one reference a hidden section cannot bind, and name it.

    What comes off is decided by the component's own contract, not by guessing: a
    relationship-consuming component loses its ``relationshipProfile``, a field-consuming
    one loses its ``fields`` list. Everything else about the section survives — id,
    label, placement, style — so the editor still shows it as the placeholder it is.

    Probed rather than assumed: a section stripped this way is structurally valid AND
    gate-clean for every component in the shipped archetypes.
    """
    contract = COMPONENT_CONTRACTS.get(component)
    stripped = dict(section)
    named: list[str] = []
    # A component may read BOTH channels — `map` and `timeline` plot the page entity's
    # own fields and a relationship's counterparts — so each channel is stripped on its
    # own terms rather than the first match winning. Stopping after the profile left a
    # hidden map still binding `coordinates` on a type that has none (ENTITYVIEW-021).
    if contract is not None and contract.consumes_relationship_profile:
        profile = stripped.pop("relationshipProfile", None)
        if isinstance(profile, dict) and isinstance(profile.get("relationshipType"), str):
            named.append(profile["relationshipType"])
    if contract is not None and contract.field_bindings:
        bindings = dict(stripped.get("bindings") or {})
        for key in contract.field_bindings:
            value = bindings.pop(key, None)
            if isinstance(value, list):
                named.extend(str(item) for item in value)
        if bindings:
            stripped["bindings"] = bindings
        else:
            stripped.pop("bindings", None)
    return stripped, ", ".join(item for item in named if item) or None


def _justify(
    component: str, section: dict[str, Any], signals: TypeSignals
) -> tuple[str, str | None]:
    """The signal that justifies a section, and the reason it cannot bind (or ``None``).

    Keyed off the COMPONENT CONTRACT rather than off the section id: an author may
    name a section anything, and the contract is what decides which facts the renderer
    will demand. Unknown components are left alone — a body carrying one is a body this
    build does not understand, and hiding its sections would be a guess.
    """
    contract = COMPONENT_CONTRACTS.get(component)
    has_profile = isinstance(section.get("relationshipProfile"), dict)

    # A relationship-sourced map or timeline is justified by its RELATIONSHIP, exactly
    # like a relationship list: a narrative location has no geo field of its own, and its
    # map of shooting locations is the reason its page exists. Judging it by the page
    # type's geo fields would hide the one map that type can have.
    if component in ("map", "timeline") and has_profile:
        return (
            SIGNAL_GEO_FIELD if component == "map" else SIGNAL_TEMPORAL_FIELD,
            _relationship_reason(section, signals),
        )

    if component == "map":
        if not signals.types_known:
            return SIGNAL_GEO_FIELD, HIDDEN_REASON_UNKNOWN_FIELDS
        return SIGNAL_GEO_FIELD, None if signals.geo_fields else HIDDEN_REASON_NO_GEO_FIELD

    if component == "timeline":
        if not signals.types_known:
            return SIGNAL_TEMPORAL_FIELD, HIDDEN_REASON_UNKNOWN_FIELDS
        return (
            SIGNAL_TEMPORAL_FIELD,
            None if signals.temporal_fields else HIDDEN_REASON_NO_TEMPORAL_FIELD,
        )

    if component == "hierarchy-cards":
        return (
            SIGNAL_HIERARCHY_CONTRACT,
            _relationship_reason(section, signals, hierarchy_only=True),
        )

    if component == "sequence-strip":
        # No sequence fact exists in the registry (the entity-type authority owns the convention), so
        # a sequence strip is justified by the hierarchy contract it orders by — and
        # says so, rather than implying the platform knows what "next" means.
        return (
            SIGNAL_HIERARCHY_CONTRACT,
            _relationship_reason(section, signals, hierarchy_only=True),
        )

    if contract is not None and contract.consumes_relationship_profile:
        return SIGNAL_PARTICIPANT_RELATIONSHIPS, _relationship_reason(section, signals)

    if contract is not None and contract.field_bindings:
        # A field-bound component with no required TYPE — `field-group`. It cannot be
        # re-pointed (which of a type's fields an author wants is a judgement, not a
        # rule), so a named field this type does not have hides the section. Found by
        # planning from a cloned shipped seed, whose bio group binds `description`.
        return SIGNAL_BASELINE, _named_fields_reason(section, contract.field_bindings, signals)

    if contract is not None and contract.is_asset:
        # Unconditional, and the signal name is the honest one: no per-type asset fact
        # exists, assets attach at runtime, and an asset section binds nothing
        # type-specific. A type with none today has some tomorrow.
        return SIGNAL_ASSET_PLANE, None

    if component == "graph-launcher":
        # NEVER hidden, and that is a rule rather than an omission. The launcher is
        # chrome, and `graph.launchPoints.launcherSection` is a document-level claim the
        # publish gate checks against the presence of a VISIBLE launcher
        # (``ENTITYVIEW-015``) — so hiding it would make the archetype's own graph block
        # inconsistent and refuse the publish. Whether the graph has anything to show is
        # a runtime question the server already answers fail-closed
        # (``summary.actions.graphLaunch``).
        #
        # Its signal is CHROME rather than relationship reach: returning reach put a green
        # "many relationship types" chip on the launcher of a type with NO relationships,
        # naming a signal absent from the plan's own `detected_signals`. Never-hidden and
        # never-claimed are separate properties, and only the first one is a rule.
        return SIGNAL_CHROME, None

    # metadata-table, field-group, help-block and anything this build does not know:
    # every type has its own metadata, so these are the baseline.
    return SIGNAL_BASELINE, None


def _named_fields_reason(
    section: dict[str, Any], field_keys: tuple[str, ...], signals: TypeSignals
) -> str | None:
    """Whether every field a section names exists on this type. Unknown SKIPS."""
    if signals.field_types is None and not signals.field_names:
        return HIDDEN_REASON_UNKNOWN_FIELDS
    known = signals.field_names or frozenset(signals.field_types or {})
    if not known:
        return HIDDEN_REASON_UNKNOWN_FIELDS
    bindings = section.get("bindings")
    if not isinstance(bindings, dict):
        return None
    for key in field_keys:
        named = bindings.get(key)
        if not isinstance(named, list):
            continue
        for item in named:
            if isinstance(item, str) and item not in known:
                return HIDDEN_REASON_FIELDS_NOT_AVAILABLE
    return None


def _relationship_reason(
    section: dict[str, Any], signals: TypeSignals, *, hierarchy_only: bool = False
) -> str | None:
    """Whether the relationship a section binds is available to this type.

    Checks the NAMED type when the section names one — a hierarchy-cards section
    pointed at ``part-of`` needs ``part-of``, not "any hierarchy contract". Falls back to
    the family when it names none.
    """
    if signals.relationships is None:
        return HIDDEN_REASON_UNKNOWN_RELATIONSHIPS
    available = signals.hierarchy_relationships if hierarchy_only else signals.live_relationships
    named = _relationship_type_of(section)
    if named:
        return None if named in available else HIDDEN_REASON_NO_RELATIONSHIP
    return None if available else HIDDEN_REASON_NO_RELATIONSHIP


def _relationship_type_of(section: dict[str, Any]) -> str:
    profile = section.get("relationshipProfile")
    if not isinstance(profile, dict):
        return ""
    value = profile.get("relationshipType")
    return value if isinstance(value, str) else ""


# ---------------------------------------------------------------------------
# The author's answers
# ---------------------------------------------------------------------------
#
# Everything above this line derives from the SCHEMA alone: given a registry, the
# plan is fixed. What follows is the second input the wizard takes — the author's
# answers — and it is kept in this module rather than in the route for one reason:
# composition decisions belong in one place. A route that re-ordered or dropped
# sections itself would be a second author of the draft, and the determinism claim
# the review step makes ("the same schema and the same answers always produce
# exactly this draft") would have two implementations to keep in step.
#
# The three answers that CHANGE the plan, and the exact rule each one applies:
#
#   1. `starting_point` / `kind` → WHICH BASE.  `blank` starts from the custom
#      archetype; `template` takes the recommendation unless `kind` names a
#      different archetype, in which case the author wins. `ai` has no plan of its
#      own and is refused here rather than silently downgraded — unless the caller
#      is the generation route asking for its FALLBACK (`ai_falls_back=True`), which
#      is the one caller entitled to a deterministic answer for it.
#   2. `priorities` → DOCUMENT ORDER.  Named sections float to the front in the
#      order given; everything else keeps the archetype's order behind them.
#   3. `graph` / `scanning` → WHAT IS INCLUDED / WHERE THE FIELD DUMP SITS.
#
# ## Why an ANSWER may reorder when the RULES may not
#
# `plan_view` deliberately preserves the archetype's section order, because a rule
# that silently re-composed a designed template would make the wizard's output
# differ from the same template imported directly. An explicit author answer is a
# different actor: they asked, they see the result in the review step before the
# draft is created, and the divergence is theirs. So the reorder lives HERE, and
# `plan_view` still never reorders.
#
# ## What the order actually means
#
# The definition's `sections` array is DOCUMENT order — `layout.contentSectionOrder`
# in the renderer, which is also what the lazy-load gate counts against. Zone and
# span placement come from the archetype and are untouched, so a re-ordered section
# stays in its column; what changes is where it sits in the content flow. The
# review step says "document order" for that reason and does not promise a
# top-to-bottom visual sequence it cannot control.

#: The wizard's three starting paths. All three are live; ``ai`` is
#: offered by the surface only where a model alias is configured. It is still refused
#: by the DETERMINISTIC planners, so a client that sends it to `wizard/plan` or
#: `wizard/draft` gets a refusal rather than a rules draft labelled as an AI one —
#: see ``base_for_answers``' ``ai_falls_back``.
STARTING_POINT_BLANK = "blank"
STARTING_POINT_TEMPLATE = "template"
STARTING_POINT_AI = "ai"
STARTING_POINTS = (STARTING_POINT_BLANK, STARTING_POINT_TEMPLATE, STARTING_POINT_AI)

#: Reason keys for an answer-driven exclusion (same key contract as the hidden reasons).
EXCLUDED_REASON_GRAPH_NOT_WANTED = "graphExplorationNotWanted"

#: Components whose whole job is to render the remaining fields. The scanning answer
#: ranks these last; it never removes them.
_FIELD_DUMP_COMPONENTS = frozenset({"metadata-table", "field-group"})

#: The component the ``graph`` answer governs. The graph LAUNCHER is the only
#: affordance an author can decline without touching the graph block itself: rule 015
#: refuses a definition whose graph is enabled with no reachable launch point, so
#: excluding the section and leaving ``graph.enabled`` true would produce a draft that
#: cannot publish. Excluding it therefore disables the block too — see ``apply_answers``.
_GRAPH_COMPONENT = "graph-launcher"


@dataclass(frozen=True)
class WizardAnswers:
    """What the author told the wizard, normalized.

    A frozen record rather than a loose dict so the rules below cannot be handed a
    shape they then have to re-validate, and so ``answers_from_wire`` is the ONE
    place a client payload becomes rule input.
    """

    starting_point: str = STARTING_POINT_TEMPLATE
    #: The archetype the author says this is. ``None`` = "you decide" (the rules win).
    kind: str | None = None
    #: Section ids, most important first. Ids this base does not have are reported as
    #: stale rather than refused (see the module note above).
    priorities: tuple[str, ...] = ()
    #: Does the author want graph exploration on this page?
    graph: bool = True
    #: Is this page for quick scanning? True ranks the field dump last.
    #:
    #: Defaults to FALSE, and that is the whole point of the default: an untouched run
    #: must leave the archetype's own composition alone. It defaulted to True and silently
    #: re-ordered every plan nobody had answered, then told the author "you said this page
    #: is for quick scanning" — which is exactly the claim ``apply_answers`` is allowed to
    #: make ONLY because an explicit author answer is a different actor from a rule. A
    #: default is not an author.
    scanning: bool = False

    def to_dict(self) -> dict[str, Any]:
        """The stored shape — this is what the WIZARD row's ``answers`` attribute holds."""
        return {
            "startingPoint": self.starting_point,
            "kind": self.kind,
            "priorities": list(self.priorities),
            "graph": self.graph,
            "scanning": self.scanning,
        }


def answers_from_wire(raw: Any) -> WizardAnswers:
    """Normalize a client (or stored) answers payload into ``WizardAnswers``.

    Tolerant on shape and strict on VOCABULARY. Tolerant, because this also reads
    rows saved by an older surface, and a resume that crashes on an answer key the
    author no longer has is worse than one that falls back to the default. Strict on
    the two enum answers, because an unrecognized ``startingPoint`` or ``kind`` would
    otherwise silently become "template"/"the rules decide" and the plan would not be
    the one the author asked for.
    """
    data = raw if isinstance(raw, dict) else {}

    starting_point = data.get("startingPoint", data.get("starting_point"))
    starting_point = (
        str(starting_point) if isinstance(starting_point, str) else STARTING_POINT_TEMPLATE
    )
    if starting_point not in STARTING_POINTS:
        raise ValueError(f"startingPoint must be one of {STARTING_POINTS}, got {starting_point!r}")

    kind = data.get("kind")
    if kind is not None and not isinstance(kind, str):
        kind = None
    if isinstance(kind, str):
        kind = kind.strip() or None
    if kind is not None and kind not in ARCHETYPES:
        raise ValueError(f"kind must be one of {ARCHETYPES} or absent, got {kind!r}")

    raw_priorities = data.get("priorities")
    priorities: list[str] = []
    for entry in raw_priorities if isinstance(raw_priorities, list) else []:
        if isinstance(entry, str) and entry and entry not in priorities:
            # De-duplicated on the way in: a repeated id in an ORDERING is not an
            # ordering, and "first mention wins" is the only reading of it that is
            # stable under a client that appends rather than replaces.
            priorities.append(entry)

    return WizardAnswers(
        starting_point=starting_point,
        kind=kind,
        priorities=tuple(priorities),
        graph=_as_bool(data.get("graph"), default=True),
        scanning=_as_bool(data.get("scanning"), default=False),
    )


def _as_bool(value: Any, *, default: bool) -> bool:
    """A stored/wire boolean, with absent meaning the default.

    Strings are read because a query-string or form-encoded client sends ``"false"``,
    and treating that as truthy is the classic way a "graph off" answer turns the
    graph on.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
    return default


def base_for_answers(
    answers: WizardAnswers,
    recommendation: ArchetypeRecommendation,
    *,
    ai_falls_back: bool = False,
) -> tuple[str, bool]:
    """The archetype to plan from, and whether it OVERRIDES the recommendation.

    Returns ``(archetype, is_override)``. The boolean is not cosmetic: the review
    step's recommendation card has to say "you chose X, the rules recommended Y", and
    a surface that could only see the chosen base would present the author's own
    override as the engine's recommendation — which is the one thing the wizard's
    explainability is for.

    ``blank`` maps to the custom archetype rather than to a literally empty document:
    the wizard's promise is that the author never lands on an empty canvas, and the custom
    archetype IS the platform's answer to "start from nothing but still be valid".

    ## ``ai_falls_back`` — the story-6.1 seam, and why it is a PARAMETER

    An AI starting point still has no deterministic plan of its OWN, so the default stays
    a refusal: `POST wizard/plan` and `POST wizard/draft` are the deterministic paths, and
    silently planning the recommended archetype for a client that asked for AI would hand
    back a rules draft labelled as a generated one.

    But the generation fallback IS the deterministic archetype draft, so the generation route needs
    exactly the archetype the rules would have chosen — or the one the AUTHOR chose, when they
    answered the archetype question. ``ai_falls_back=True`` gives it that:

    * no ``kind`` answered → the rules' recommendation, ``is_override`` FALSE, because nothing
      was overridden: the author asked for AI and the rules supplied the base;
    * ``kind`` answered → that archetype, ``is_override`` set when it differs from the
      recommendation, exactly as the ``template`` path reports it.

    The second clause is not symmetry for its own sake. Step 2 asks "what kind of thing is
    this?" on every path, and answering it forces ``startingPoint: template`` — but an author
    can then return to step 1 and choose AI, keeping the ``kind``. Ignoring it there made the
    archetype question govern NOTHING on the AI path: the review step previewed the author's
    archetype as the fallback while the server would have fallen back to a different one.

    A parameter rather than a second function, deliberately: two functions answering "which
    archetype" is two owners for one rule, and the one this codebase has fought hardest is
    exactly that (the "two composers" mistake). The refusal remains the default so no existing
    caller changes behaviour.
    """
    if answers.starting_point == STARTING_POINT_AI:
        if ai_falls_back:
            if answers.kind is not None:
                # The author's own archetype answer: the base the AI adapts from and the draft
                # the run falls back to. An override when it differs from the recommendation,
                # so the review card can still say "you chose media; the rules read this as an
                # event".
                return answers.kind, answers.kind != recommendation.archetype
            # No archetype answered — the rules' own recommendation. Never an override.
            return recommendation.archetype, False
        raise ValueError(
            "the AI starting point has no deterministic plan to return; "
            "POST /entity-views/wizard/generate is the route that composes it"
        )
    if answers.starting_point == STARTING_POINT_BLANK:
        return ARCHETYPE_CUSTOM, recommendation.archetype != ARCHETYPE_CUSTOM
    if answers.kind is not None:
        return answers.kind, answers.kind != recommendation.archetype
    return recommendation.archetype, False


def apply_answers(plan: WizardPlan, answers: WizardAnswers) -> WizardPlan:
    """Apply the author's answers to a planned view. Pure and deterministic.

    Does NOT re-decide the base — the caller already fetched the body
    ``base_for_answers`` selected, and a function that could disagree with which body
    was fetched would be planning against a document it does not have.

    Order of operations is fixed, and the fix matters: exclusions are marked BEFORE
    ordering, so an excluded section still sorts where the author put it (they can
    turn it back on in the review step without their ordering having silently moved),
    and the definition is rebuilt LAST from the final section order so the document
    and the review list can never disagree.
    """
    sections = tuple(_excluded_for_answers(section, answers) for section in plan.sections)
    ordered, stale, demoted = _ordered_for_answers(sections, answers)

    kept = _kept_sections(ordered)
    definition = None
    if plan.definition is not None:
        definition = compose_definition(plan.definition, ordered)

    return WizardPlan(
        entity_type_id=plan.entity_type_id,
        recommendation=plan.recommendation,
        sections=ordered,
        relationship_profiles=dict(plan.relationship_profiles),
        # The graph BLOCK follows the SAME rule the composer applies to the document — same
        # function, same kept set — so the review step's "Graph modal" card and the draft
        # cannot disagree, including on a plan that has no instantiable definition yet.
        graph_default=_graph_for(plan.graph_default, kept),
        detected_signals=plan.detected_signals,
        unresolved_placeholders=plan.unresolved_placeholders,
        definition=definition,
        header_default=dict(plan.header_default),
        header_unbindable=plan.header_unbindable,
        stale_priorities=stale,
        answer_notes=_answer_notes(answers, ordered, stale, demoted),
    )


def compose_definition(
    body: dict[str, Any], sections: tuple[PlannedSection, ...], *, excluded: Any = ()
) -> dict[str, Any]:
    """The ONE place a definition is assembled from a plan's sections.

    ## Why this is a single function and not two

    The wizard first shipped two composers: ``apply_answers`` built the document for the review
    step (and correctly disabled the graph block when the ``graph`` answer removed the
    launcher), and the create route built it again from the author's include toggles (and
    did not). The toggle therefore produced a definition rule 015 refuses — graph enabled,
    no reachable launcher — on every event and media run. The archetypes had gone out of their way
    to make the launcher un-hideable *for that exact reason*; a second removal path
    reintroduced what the first one was designed to prevent.

    So: one composer, and the graph invariant lives inside it. Anything that removes
    sections goes through here.

    ``sections`` is the plan's final, ordered section list. ``excluded`` is the additional
    set of section ids the AUTHOR turned off (the create path's include toggles); sections
    already marked ``excluded_by_answer`` are dropped without being named again.
    """
    kept = _kept_sections(sections, excluded=excluded)

    definition = dict(body)
    definition["sections"] = [section.body for section in kept]
    if isinstance(definition.get("graph"), dict):
        definition["graph"] = _graph_for(definition["graph"], kept)
    # EVERY document-level reference to a removed section, not just the graph one. An action
    # slot whose `sectionId` no longer resolves is a blocking ENTITYVIEW-016, and the shipped
    # archetypes carry `actions: []` today — but the bodies come from a live catalog that can
    # re-release, and "the composer handles the reference we happened to hit" is how the graph
    # hole got here in the first place.
    kept_ids = {section.section_id for section in kept}
    actions = definition.get("actions")
    if isinstance(actions, list):
        definition["actions"] = [
            action
            for action in actions
            if not (
                isinstance(action, dict)
                and isinstance(action.get("sectionId"), str)
                and action["sectionId"] not in kept_ids
            )
        ]
    return definition


def _kept_sections(
    sections: tuple[PlannedSection, ...], *, excluded: Any = ()
) -> tuple[PlannedSection, ...]:
    """The sections a draft would actually carry: everything not excluded."""
    dropped = set(excluded) | {
        section.section_id for section in sections if section.excluded_by_answer
    }
    return tuple(section for section in sections if section.section_id not in dropped)


def _graph_for(graph: Any, kept: tuple[PlannedSection, ...]) -> dict[str, Any]:
    """The graph block, disabled when no VISIBLE launcher survives (rule 015).

    ``graph.launchPoints.launcherSection`` is a document-level claim the publish gate
    checks against the presence of a VISIBLE ``graph-launcher`` section — a hidden launcher
    does not satisfy it either, because ``_is_visible`` gates that rule. So the test is on
    visible-and-kept rather than merely kept.

    A non-dict graph block yields ``{}``: the archetype declares no graph, so there is
    nothing to disable and nothing to claim.
    """
    if not isinstance(graph, dict):
        return {}
    has_launcher = any(
        section.component == _GRAPH_COMPONENT and not section.hidden for section in kept
    )
    if has_launcher or not graph.get("enabled"):
        return dict(graph)
    return {**graph, "enabled": False}


def _excluded_for_answers(section: PlannedSection, answers: WizardAnswers) -> PlannedSection:
    """Mark a section the answers take out of the draft.

    Only the graph launcher is excludable by an answer today, and only when the author
    said they do not want graph exploration. A rule-hidden section is left alone: it is
    already out of the visible page, and adding a second reason would make the surface
    report the author's preference as the cause of a schema limitation.
    """
    if answers.graph or section.hidden or section.component != _GRAPH_COMPONENT:
        return section
    return replace(
        section,
        excluded_by_answer=True,
        excluded_reason=EXCLUDED_REASON_GRAPH_NOT_WANTED,
    )


def _ordered_for_answers(
    sections: tuple[PlannedSection, ...], answers: WizardAnswers
) -> tuple[tuple[PlannedSection, ...], tuple[str, ...], tuple[str, ...]]:
    """Document order after the author's priorities, plus the ids that did not apply.

    Three bands, in this order: the author's named sections in the order they named
    them; the field dump when ``scanning`` pushed it back; everything else in the
    archetype's order. A section named in ``priorities`` is NOT pulled out of the
    scanning band — an explicit "this matters first" outranks a general preference for
    scanning, because one is about this section and the other is about the page.
    """
    by_id = {section.section_id: section for section in sections}
    stale = tuple(section_id for section_id in answers.priorities if section_id not in by_id)

    named = [by_id[section_id] for section_id in answers.priorities if section_id in by_id]
    claimed = {section.section_id for section in named}

    rest: list[PlannedSection] = []
    demoted: list[PlannedSection] = []
    for section in sections:
        if section.section_id in claimed:
            continue
        if answers.scanning and section.component in _FIELD_DUMP_COMPONENTS:
            demoted.append(section)
        else:
            rest.append(section)

    # The third value is what the scanning answer actually MOVED. Returned rather than
    # re-derived by the note builder, which tested only that a field-dump section existed
    # and so announced a demotion that had not happened (the author had pinned it first).
    return (
        tuple(named + rest + demoted),
        stale,
        tuple(section.section_id for section in demoted),
    )


def _answer_notes(
    answers: WizardAnswers,
    sections: tuple[PlannedSection, ...],
    stale: tuple[str, ...],
    demoted: tuple[str, ...],
) -> tuple[str, ...]:
    """The sentences the explanation adds for what the ANSWERS changed.

    One sentence per answer that actually did something. An answer that changed
    nothing gets no sentence: a list of no-ops reads as a list of effects, and the
    explanation's whole value is that everything in it is a real decision.
    """
    notes: list[str] = []
    applied = [section_id for section_id in answers.priorities if section_id not in stale]
    if applied:
        # "You set the order" when the answer names EVERY section, "these lead" when it names
        # some. Moving the last row necessarily names everything (the ordering is expressed
        # from the front, so a change at the end fixes every position before it), and telling
        # an author they had put all six sections "first" describes a preference they never
        # stated.
        notes.append(
            "You set the section order yourself, so the page follows it."
            if len(applied) == len(sections)
            else "You put " + ", ".join(applied) + " first, so they lead the page's content order."
        )
    if demoted:
        # Only when something actually moved. Testing "scanning is on and a field-dump
        # section exists" announced a demotion that had not happened — an author who pinned
        # `details` first was told it "sits last" while it sat fifth of six.
        notes.append(
            "You said this page is for quick scanning, so "
            + ", ".join(demoted)
            + " sits last instead of competing with the sections that identify the entity."
        )
    excluded = [section for section in sections if section.excluded_by_answer]
    if excluded:
        notes.append(
            "You turned graph exploration off, so "
            + ", ".join(section.section_id for section in excluded)
            + " is left out and the graph block ships disabled."
        )
    return tuple(notes)
