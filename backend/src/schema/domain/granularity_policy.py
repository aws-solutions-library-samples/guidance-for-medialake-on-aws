"""Granularity policy — at what grain a segment namespace emits its documents.

A lane's source facts are frequently finer than the useful retrieval unit: word-level
transcription, per-appearance detections, per-sample features. Emitting one document per
source fact floods the index; emitting a coarse window *in addition* to the source facts
floods it worse, and then needs a second mechanism to undo the duplication.

**One document per unit, at the grain the namespace declares.** Coalescing is how
segments are written, not a layer on top of them. That is the difference from the
``ChunkPolicy`` this module replaces, which emitted windows ALONGSIDE the rows they were
built from ("chunks never replace observations") and so roughly doubled the index.

Settings ride the **immutable** ``SchemaVersion`` rather than the mutable
``NamespaceRecord``. Granularity decides *which documents exist*, so on a mutable record
it could change without a version bump and leave one namespace version holding documents
built under two different policies — with nothing in the data to reveal it. On the
version record a policy change is a version change, which is already the platform's
signal to reprocess. Every unit records :attr:`GranularityPolicy.policy_version`.

Two properties are load-bearing and easy to lose:

* **Units TILE.** The stride is :attr:`target_duration_ms`, full stop. The old
  ``overlap_ms`` shrank the stride (``stride = target - overlap``), producing more
  windows over the same timeline and duplicating content in every overlap region — the
  opposite of what an operator setting "overlap" expects.
* **Correlated fields are CONSTANT within a unit.** Without that, a unit spanning three
  speakers carries ``speaker: [s0, s1, s2]``, so ``speaker=s0 AND "revenue"`` matches a
  unit where s1 said it. Silent over-matching, and the same cross-element correlation
  failure a flattened repeated object produces.

"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import Field

from shared_utilities.models import InternalModel

from .errors import SchemaValidationError

#: Boundary strategies with a real implementation AND a producer.
#:
#: An unimplemented strategy is rejected at validation rather than degraded to
#: ``fixed``: a policy that claims scene alignment while quietly emitting fixed
#: windows is an empty promise, which is the failure mode this platform has
#: already paid for once with governed lanes nothing wrote.
#:
#: ``source_aligned`` is the former ``observation_aligned`` under the name the vocabulary
#: now uses — it snaps a unit edge to a SOURCE FACT edge. Scene, chapter and track
#: strategies arrive with their producers.
IMPLEMENTED_BOUNDARY_STRATEGIES: frozenset[str] = frozenset({"fixed", "source_aligned"})

#: How an :attr:`GranularityPolicy.aggregate_fields` value is reduced across a unit's
#: members. ``sum`` is included for counting facts, not for scores — summing a relevance
#: signal is the distortion moment-merge exists to avoid.
AGGREGATE_FUNCTIONS: frozenset[str] = frozenset({"min", "max", "mean", "sum"})

#: Aggregate functions that require a numeric field. ``min``/``max`` are meaningful on a
#: date or a string; ``mean``/``sum`` are not, and a mean over a keyword is the kind of
#: nonsense that produces a plausible number nobody can interpret.
NUMERIC_ONLY_AGGREGATES: frozenset[str] = frozenset({"mean", "sum"})

#: Wire types :data:`NUMERIC_ONLY_AGGREGATES` accept.
_NUMERIC_TYPES: frozenset[str] = frozenset({"number", "integer", "float", "long"})


class GranularityPolicyInvalid(SchemaValidationError):
    """A policy that cannot emit correct units (SCHEMA-031).

    Raised at authoring time, never at emit time — an unsatisfiable or lossy policy must
    not reach the writer, because by then the only symptom is differently-shaped results.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="SCHEMA-031", field="granularity")


class GranularityPolicy(InternalModel):
    """How one segment namespace turns source facts into retrieval units."""

    #: When false, the namespace emits 1:1 — the source grain IS the retrieval grain.
    #: Legitimate and common: a point marker at an instant, or a structural cut like a
    #: shot, has nothing finer to coalesce.
    #:
    #: A policy is still DECLARED in that case rather than omitted, because
    #: "this lane's source grain is its retrieval grain" and "nobody considered this
    #: lane's grain" are different facts and only one of them is a decision.
    enabled: bool = False

    #: Bumped by the author when the policy changes semantically. Recorded on every unit
    #: so a document can always be traced to the policy that built it.
    policy_version: int = 1

    # ---- Unit sizing -----------------------------------------------------------
    #: The unit length a full unit aims for, and — because units tile — the stride.
    target_duration_ms: int = 0
    minimum_duration_ms: int = 0
    maximum_duration_ms: int = 0

    #: Whether a trailing remainder shorter than ``minimum_duration_ms`` is still
    #: emitted. False DROPS CONTENT, so it defaults to True.
    emit_partial_final_unit: bool = True

    # ---- Boundaries ------------------------------------------------------------
    boundary_strategy: str = "fixed"
    #: How far a unit edge may move to land on a source-fact boundary.
    boundary_snap_tolerance_ms: int = 0
    #: Minimum fraction of a source fact that must fall inside a unit for the fact to
    #: contribute to it. ``0`` includes any non-zero overlap.
    inclusion_threshold: float = 0.0

    # ---- Field roles ----------------------------------------------
    #: Fields whose text is CONCATENATED across a unit's members, in time order.
    #:
    #: This is what makes a unit searchable rather than merely structural. Schema-declared
    #: rather than hardcoded to ``label``: a namespace declares its own fields, ``notes``
    #: is searchable too, and ``speaker`` carries a provider label (``speaker_0``) that
    #: must never be folded into searchable text.
    text_fields: list[str] = Field(default_factory=list)

    #: Fields that must be CONSTANT within a unit. A change in any of them forces a unit
    #: boundary, whatever the clock says.
    #:
    #: This is the correctness mechanism, not a tuning knob. It is also what makes
    #: boundaries semantic: with ``["speaker"]`` a unit is one speaker's continuous turn,
    #: so a boundary lands where a phrase genuinely ends.
    correlation_fields: list[str] = Field(default_factory=list)

    #: ``{field: function}`` — how a numeric-ish field is reduced across members.
    #: A multi-valued numeric makes range filters meaningless (a range matches if ANY
    #: value falls inside it), so reduction is mandatory rather than optional.
    aggregate_fields: dict[str, str] = Field(default_factory=dict)

    #: Fields that ride ``_source`` per member and are NOT indexed at unit level.
    #: The drill-down payload: per-member ids, exact intervals, raw provider output.
    member_fields: list[str] = Field(default_factory=list)

    # ---- Phrase padding -------------------------------------------
    #: How much of the FOLLOWING unit's text is appended to this unit's phrase surface.
    #:
    #: Padding never enters a scored field, so it inflates no term frequency and
    #: double-counts no IDF. And it is forward-only, which is what makes attribution
    #: unique: a phrase spanning 29–31 s matches the unit containing 29 s (own text plus
    #: padding) and NOT its neighbour, whose text begins at 30 s and lacks the phrase's
    #: opening. So the unit containing a phrase's start is the unit that matches it.
    #:
    #: Backward or two-sided padding makes both neighbours match, producing two rows that
    #: merge will not combine — tiled bounds are ADJACENT, and adjacency is deliberately
    #: not overlap.
    phrase_padding_ms: int = 0

    @property
    def aggregates_text(self) -> bool:
        """Whether units from this policy carry concatenated searchable text.

        False means units are structural only for text purposes. Legitimate — a lane of
        point markers has nothing to concatenate — but it should be a visible fact rather
        than a surprise, which is why callers report it instead of inferring it.
        """
        return bool(self.text_fields)

    @property
    def stride_ms(self) -> int:
        """How far each unit advances.

        Equal to :attr:`target_duration_ms` because units tile. Kept as a named property
        so the tiling guarantee has one place to be read and asserted, rather than being
        an implicit consequence of arithmetic spread across the builder.
        """
        return self.target_duration_ms

    def role_of(self, field_name: str) -> str | None:
        """Which role a field carries, or None when it has none."""
        if field_name in self.text_fields:
            return "text"
        if field_name in self.correlation_fields:
            return "correlation"
        if field_name in self.aggregate_fields:
            return "aggregate"
        if field_name in self.member_fields:
            return "member"
        return None


def validate_granularity_policy(raw: dict[str, Any] | None) -> GranularityPolicy:
    """Validate an authored ``granularity`` block, or return the disabled default.

    Args:
        raw: The authored block, or None/empty for the default.

    Returns:
        A policy guaranteed to be satisfiable and buildable.

    Raises:
        GranularityPolicyInvalid: On any rule below. Each is a real failure mode.
    """
    policy = GranularityPolicy.model_validate(raw or {})

    _validate_roles_are_disjoint(policy)
    _validate_aggregate_functions(policy)

    # A disabled lane emits 1:1, so it need not describe a satisfiable window — there is
    # nothing to satisfy. Validating its durations would force authors to supply
    # meaningless numbers in order to turn coalescing off.
    if not policy.enabled:
        return policy

    if policy.target_duration_ms <= 0:
        raise GranularityPolicyInvalid(
            "granularity.target_duration_ms must be > 0 when coalescing is enabled "
            f"(got {policy.target_duration_ms})"
        )

    if policy.minimum_duration_ms < 0:
        raise GranularityPolicyInvalid(
            f"granularity.minimum_duration_ms must be >= 0 (got {policy.minimum_duration_ms})"
        )

    if policy.minimum_duration_ms > policy.target_duration_ms:
        raise GranularityPolicyInvalid(
            f"granularity.minimum_duration_ms ({policy.minimum_duration_ms}) exceeds "
            f"target_duration_ms ({policy.target_duration_ms}); the policy cannot emit "
            "its own target"
        )

    if 0 < policy.maximum_duration_ms < policy.target_duration_ms:
        raise GranularityPolicyInvalid(
            f"granularity.maximum_duration_ms ({policy.maximum_duration_ms}) is below "
            f"target_duration_ms ({policy.target_duration_ms}); the policy cannot emit "
            "its own target"
        )

    if not 0 <= policy.inclusion_threshold <= 1:
        raise GranularityPolicyInvalid(
            "granularity.inclusion_threshold is a ratio and must be within [0, 1] "
            f"(got {policy.inclusion_threshold})"
        )

    if policy.boundary_snap_tolerance_ms < 0:
        raise GranularityPolicyInvalid(
            "granularity.boundary_snap_tolerance_ms must be >= 0 "
            f"(got {policy.boundary_snap_tolerance_ms})"
        )

    if policy.boundary_strategy not in IMPLEMENTED_BOUNDARY_STRATEGIES:
        available = ", ".join(sorted(IMPLEMENTED_BOUNDARY_STRATEGIES))
        raise GranularityPolicyInvalid(
            f"granularity.boundary_strategy '{policy.boundary_strategy}' is not "
            f"implemented. Available: {available}. A strategy is rejected rather "
            "than degraded to fixed, so a namespace never claims an alignment it "
            "does not deliver"
        )

    _validate_phrase_padding(policy)
    return policy


def _validate_roles_are_disjoint(policy: GranularityPolicy) -> None:
    """A field carries exactly one role.

    Two roles on one field are contradictory rather than additive: a field cannot both be
    concatenated across members and be constant within the unit, and a field that is both
    aggregated and a member is being asked to be indexed and not indexed at once. Left
    unchecked, whichever role the builder happens to consult first silently wins.
    """
    seen: dict[str, str] = {}
    for role, names in (
        ("text", policy.text_fields),
        ("correlation", policy.correlation_fields),
        ("aggregate", list(policy.aggregate_fields)),
        ("member", policy.member_fields),
    ):
        for name in names:
            if name in seen:
                raise GranularityPolicyInvalid(
                    f"granularity field {name!r} is declared as both {seen[name]!r} and "
                    f"{role!r}. A field carries exactly one role; two are contradictory, "
                    "and the builder would silently honour only one of them"
                )
            seen[name] = role


def _validate_aggregate_functions(policy: GranularityPolicy) -> None:
    """Every declared reduction is one this platform can perform."""
    for name, function in sorted(policy.aggregate_fields.items()):
        if function not in AGGREGATE_FUNCTIONS:
            available = ", ".join(sorted(AGGREGATE_FUNCTIONS))
            raise GranularityPolicyInvalid(
                f"granularity.aggregate_fields[{name!r}] names function {function!r}, "
                f"which is not implemented. Available: {available}"
            )


def _validate_phrase_padding(policy: GranularityPolicy) -> None:
    """Padding is bounded by one unit.

    Negative is meaningless. Padding a whole unit or more copies at least one full
    neighbour into this unit's phrase surface, which stops being "keep a straddling
    phrase matchable" and becomes duplicating the corpus one field over.
    """
    if policy.phrase_padding_ms < 0:
        raise GranularityPolicyInvalid(
            f"granularity.phrase_padding_ms must be >= 0 (got {policy.phrase_padding_ms})"
        )
    if policy.phrase_padding_ms >= policy.target_duration_ms:
        raise GranularityPolicyInvalid(
            f"granularity.phrase_padding_ms ({policy.phrase_padding_ms}) must be less "
            f"than target_duration_ms ({policy.target_duration_ms}); padding a whole "
            "unit copies a full neighbour into the phrase surface rather than keeping a "
            "straddling phrase matchable"
        )


def validate_field_roles(
    policy: GranularityPolicy,
    *,
    indexed_fields: set[str],
    field_types: dict[str, str] | None = None,
) -> None:
    """Gate role COMPLETENESS and role/type agreement.

    Separate from :func:`validate_granularity_policy` because it needs the schema's field
    set, which the policy itself does not carry.

    Two rules:

    1. **Every indexed-eligible field has a role.** An unassigned field is not a
       harmless omission: when a unit coalesces several members, an unassigned field
       flattens to the multi-valued union of their values, and a filter on it then
       over-matches silently. Assigning a role is how an author says what should happen;
       leaving it blank is how it happens by accident.
    2. **A numeric-only reduction needs a numeric field.** ``mean`` over a keyword
       produces a number with no meaning.

    Args:
        policy: The validated policy.
        indexed_fields: Names of fields the schema declares with ANY query capability
            (searchable, filterable, facetable, sortable). Fields with none are stored
            only and need no role.
        field_types: ``{field: wire type}`` when the caller can resolve them. Optional:
            a caller that cannot must not have the policy rejected on a guess.

    Raises:
        GranularityPolicyInvalid: On either rule.
    """
    if not policy.enabled:
        # Nothing coalesces, so no field can be flattened across members and every value
        # stays exactly what the producer emitted. Roles are inert here, and demanding
        # them would make turning coalescing off an authoring chore.
        return

    unassigned = sorted(name for name in indexed_fields if policy.role_of(name) is None)
    if unassigned:
        raise GranularityPolicyInvalid(
            f"granularity declares no role for queryable field(s) {unassigned}. Every "
            "queryable field needs one of text_fields / correlation_fields / "
            "aggregate_fields / member_fields: when a unit coalesces several source "
            "facts, an unassigned field flattens to the union of their values and every "
            "filter on it silently over-matches"
        )

    if not field_types:
        return

    for name, function in sorted(policy.aggregate_fields.items()):
        if function not in NUMERIC_ONLY_AGGREGATES:
            continue
        wire_type = field_types.get(name)
        if wire_type is not None and wire_type not in _NUMERIC_TYPES:
            raise GranularityPolicyInvalid(
                f"granularity.aggregate_fields[{name!r}] applies {function!r} to a "
                f"{wire_type!r} field. {function!r} needs a numeric field; on anything "
                "else it produces a number with no meaning"
            )


def assert_levels_field_is_correlated(
    levels: dict[str, Any] | None,
    policy: GranularityPolicy | None,
) -> None:
    """A hierarchical lane's level field must be a correlation field.

    ``levels`` declares that a lane holds several granularities of the same thing — a
    song and, inside it, a chorus. If the level field is not correlated, a unit may span
    two levels, which merges the chorus into its song's unit and destroys the finer row.
    That is the row a user searching for a chorus asked for, so losing it is not a
    cosmetic regression.

    Skipped when either side is absent: a caller that cannot resolve the bound schema's
    policy must not reject a namespace on a guess.
    """
    if not levels or policy is None or not policy.enabled:
        return
    field_name = levels.get("field")
    if not field_name:
        return
    if field_name not in policy.correlation_fields:
        raise GranularityPolicyInvalid(
            f"levels.field {field_name!r} must be declared in "
            "granularity.correlation_fields. A level field that is not correlated lets "
            "one unit span two levels, which coalesces a child level into its parent and "
            "loses the finer row entirely"
        )


def granularity_policy_for_grain(
    raw: dict[str, Any] | None,
    *,
    grain: str,
    searchable_fields: set[str] | None = None,
) -> GranularityPolicy | None:
    """Validate an authored ``granularity`` block against the schema's grain.

    Granularity only means something for ``grain=segment``: nothing else has a timeline
    to divide. A block supplied on another grain is **rejected**, not ignored — mirroring
    the relationship-spec scope gate — because silently dropping it would let an author
    believe their policy took effect.

    Args:
        raw: The authored block, or None when not supplied.
        grain: The schema's grain.
        searchable_fields: The namespace's declared searchable field names, used to
            validate ``text_fields``. Optional: a caller that cannot resolve the schema
            must not have its policy rejected on a guess.

    Returns:
        None when no block was supplied, so the persisted version omits the field
        entirely rather than recording a disabled policy nobody authored.

    Raises:
        GranularityPolicyInvalid: On a non-segment grain, or any rule in
            :func:`validate_granularity_policy`.
    """
    if raw is None:
        return None
    if grain != "segment":
        raise GranularityPolicyInvalid(
            f"granularity is only valid for grain=segment schemas (got grain={grain!r}); "
            "no other grain has a timeline to divide"
        )
    policy = validate_granularity_policy(raw)

    if searchable_fields is not None and policy.text_fields:
        unknown = [name for name in policy.text_fields if name not in searchable_fields]
        if unknown:
            available = ", ".join(sorted(searchable_fields)) or "(none)"
            raise GranularityPolicyInvalid(
                f"granularity.text_fields names {unknown} which the namespace does not "
                f"declare as searchable. Available: {available}. Concatenating a "
                "non-searchable field produces unit text no query can reach — the same "
                "silent failure as a unit with no text at all"
            )
    return policy


def segment_event_block(
    *,
    fields: Sequence[Any],
    policy: GranularityPolicy | None,
    is_output_contract: bool = False,
) -> dict[str, Any]:
    """The ``segment`` block carried on ``SchemaVersionPublished`` (camelCase wire).

    The Asset Service projects this into a namespace-eligibility row and uses it to
    decide whether a lane's segments belong in the search index. It is carried on the
    event for the same reason ``relationship`` and ``presentation`` are: a projection
    worker must not have to read the Schema Service back to interpret what it was just
    told, and a synchronous cross-domain read on an indexing path is exactly what the
    event exists to remove.

    ``queryableFields`` is "bindable for at least one operation", which is the union of
    the capability statements and the legacy flags they derive from. A field with no
    capability at all is stored-only and cannot participate in any clause, so it must not
    make an otherwise-empty lane look queryable.

    ``textFields`` comes from the POLICY, never from the fields' ``searchable`` flag.
    ``_SEGMENT_DEFAULTS`` in the type seeder injects ``label`` and ``notes`` as
    ``searchable=True`` into every seeded segment schema — ``video.shots`` included — so a
    searchable-derived gate is true of every lane that exists and can never withhold one.
    The policy's text role is an explicit per-lane statement that a field's text is a
    RETRIEVAL surface, and it stays meaningful with coalescing disabled because a 1:1 unit
    still assembles its phrase surface from it.

    Args:
        fields: The version's compiled field records (anything exposing the capability
            and legacy flag attributes; dicts are accepted for seeder call sites).
        policy: The version's granularity policy, or None for a lane that never
            authored one.
        is_output_contract: Whether the schema is a producer output contract.

    Returns:
        A wire dict with ``isOutputContract``, ``queryableFields`` and ``textFields``.
        Field name lists are sorted so two projections of one publish are byte-identical.
    """
    queryable = sorted({name for f in fields if (name := _field_name(f)) and _is_queryable(f)})
    return {
        "isOutputContract": bool(is_output_contract),
        "queryableFields": queryable,
        "textFields": sorted(set(policy.text_fields)) if policy is not None else [],
    }


def _field_name(field_obj: Any) -> str:
    if isinstance(field_obj, dict):
        return str(field_obj.get("name") or "")
    return str(getattr(field_obj, "name", "") or "")


def _attr(field_obj: Any, snake: str, camel: str, default: Any) -> Any:
    """Read a flag from either a model or a wire dict, tolerating both cases."""
    if isinstance(field_obj, dict):
        if snake in field_obj:
            return field_obj[snake]
        return field_obj.get(camel, default)
    return getattr(field_obj, snake, default)


def _is_queryable(field_obj: Any) -> bool:
    """Whether a field can participate in at least one query operation.

    The capability statements are authoritative where present; the legacy
    ``searchable``/``filterable``/``sortable`` spine is read as well because it is what
    the seeded schemas set directly and what the capability defaults derive from. Either
    one is enough — this gate asks "could any clause ever target this field", and a
    single yes answers it.
    """
    if str(_attr(field_obj, "keyword_eligible", "keywordEligible", "none")) != "none":
        return True
    for snake, camel in (
        ("facet_eligible", "facetEligible"),
        ("inline_filter_eligible", "inlineFilterEligible"),
        ("value_suggest_eligible", "valueSuggestEligible"),
        ("searchable", "searchable"),
        ("filterable", "filterable"),
        ("sortable", "sortable"),
    ):
        if bool(_attr(field_obj, snake, camel, False)):
            return True
    return False
