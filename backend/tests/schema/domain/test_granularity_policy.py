"""GranularityPolicy validation tests (domain, no AWS).

Pins the segment granularity-policy contract. Every rule here is
a real failure mode:

* ``phrase_padding_ms >= target`` copies at least one whole neighbour into the
  phrase surface, which stops being "keep a straddling phrase matchable" and
  becomes duplicating the corpus one field over.
* ``min > target`` or ``target > max`` is a policy that cannot emit its own
  target duration.
* An unimplemented boundary strategy is REJECTED rather than degraded to
  ``fixed``; a policy claiming scene alignment that quietly emits fixed windows
  is an empty promise.
"""

from __future__ import annotations

import pytest
from domain.granularity_policy import (
    IMPLEMENTED_BOUNDARY_STRATEGIES,
    GranularityPolicy,
    GranularityPolicyInvalid,
    assert_levels_field_is_correlated,
    granularity_policy_for_grain,
    validate_field_roles,
    validate_granularity_policy,
)


def _policy(**over):
    base = {
        "enabled": True,
        "policy_version": 1,
        "target_duration_ms": 20000,
        "phrase_padding_ms": 5000,
        "minimum_duration_ms": 5000,
        "maximum_duration_ms": 45000,
        "boundary_strategy": "source_aligned",
        "boundary_snap_tolerance_ms": 1500,
        "inclusion_threshold": 0.2,
        "emit_partial_final_unit": True,
    }
    base.update(over)
    return base


# ---------------------------------------------------------------------------
# Accepted
# ---------------------------------------------------------------------------


def test_valid_policy_round_trips():
    policy = validate_granularity_policy(_policy())
    assert isinstance(policy, GranularityPolicy)
    assert policy.stride_ms == 20000
    # Units TILE, so the stride IS the target. The old policy computed
    # `target - overlap`, which emitted extra units over the same timeline; padding
    # replaced overlap so the document count is set by the grain alone.
    assert policy.stride_ms == policy.target_duration_ms


def test_zero_padding_is_valid():
    """Overlap is optional; contiguous windows are a legitimate policy."""
    policy = validate_granularity_policy(_policy(phrase_padding_ms=0))
    assert policy.stride_ms == 20000


def test_disabled_policy_skips_duration_rules():
    """A disabled namespace need not supply a satisfiable window."""
    policy = validate_granularity_policy(
        {"enabled": False, "target_duration_ms": 0, "phrase_padding_ms": 0}
    )
    assert policy.enabled is False


# ---------------------------------------------------------------------------
# The infinite-loop guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("padding", [20000, 20001, 30000])
def test_padding_at_or_above_target_is_rejected(padding):
    """Padding a whole unit copies a full neighbour rather than a straddling phrase."""
    with pytest.raises(GranularityPolicyInvalid) as err:
        validate_granularity_policy(_policy(phrase_padding_ms=padding))
    assert "phrase_padding_ms" in str(err.value)


def test_negative_padding_is_rejected():
    with pytest.raises(GranularityPolicyInvalid):
        validate_granularity_policy(_policy(phrase_padding_ms=-1))


def test_enabled_policy_needs_positive_target():
    with pytest.raises(GranularityPolicyInvalid):
        validate_granularity_policy(_policy(target_duration_ms=0))


# ---------------------------------------------------------------------------
# Satisfiability
# ---------------------------------------------------------------------------


def test_minimum_above_target_is_rejected():
    with pytest.raises(GranularityPolicyInvalid) as err:
        validate_granularity_policy(_policy(minimum_duration_ms=25000))
    assert "minimum" in str(err.value).lower()


def test_maximum_below_target_is_rejected():
    with pytest.raises(GranularityPolicyInvalid) as err:
        validate_granularity_policy(_policy(maximum_duration_ms=10000))
    assert "maximum" in str(err.value).lower()


def test_minimum_equal_to_target_equal_to_maximum_is_valid():
    """The degenerate-but-satisfiable case must not be rejected."""
    policy = validate_granularity_policy(
        _policy(minimum_duration_ms=20000, maximum_duration_ms=20000)
    )
    assert policy.target_duration_ms == 20000


# ---------------------------------------------------------------------------
# Ratios and tolerances
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("threshold", [-0.01, 1.01, 2])
def test_inclusion_threshold_outside_zero_to_one_is_rejected(threshold):
    with pytest.raises(GranularityPolicyInvalid):
        validate_granularity_policy(_policy(inclusion_threshold=threshold))


@pytest.mark.parametrize("threshold", [0, 0.5, 1])
def test_inclusion_threshold_bounds_are_inclusive(threshold):
    assert validate_granularity_policy(_policy(inclusion_threshold=threshold))


def test_negative_snap_tolerance_is_rejected():
    with pytest.raises(GranularityPolicyInvalid):
        validate_granularity_policy(_policy(boundary_snap_tolerance_ms=-1))


# ---------------------------------------------------------------------------
# Boundary strategy — rejected, never degraded
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("strategy", sorted(IMPLEMENTED_BOUNDARY_STRATEGIES))
def test_implemented_strategies_are_accepted(strategy):
    assert validate_granularity_policy(_policy(boundary_strategy=strategy))


@pytest.mark.parametrize(
    "strategy",
    [
        "sentence_then_fixed",
        "scene_then_fixed",
        "chapter_then_fixed",
        "track_aligned",
        "semantic_then_fixed",
        "nonsense",
    ],
)
def test_unimplemented_strategy_is_rejected_not_degraded(strategy):
    """A policy claiming alignment it cannot deliver must fail loudly."""
    with pytest.raises(GranularityPolicyInvalid) as err:
        validate_granularity_policy(_policy(boundary_strategy=strategy))
    message = str(err.value)
    assert strategy in message
    # The error must name what IS available, so the author can fix it.
    assert "fixed" in message


# ---------------------------------------------------------------------------
# Grain gate — granularity is meaningless outside grain=segment
# ---------------------------------------------------------------------------


def test_granularity_is_accepted_on_segment_grain():
    policy = granularity_policy_for_grain(_policy(), grain="segment")
    assert policy is not None
    assert policy.enabled is True


@pytest.mark.parametrize("grain", ["whole", "representation", "observation"])
def test_granularity_on_a_non_segment_grain_is_rejected(grain):
    """Mirrors the relationship-spec scope gate: a block on the wrong grain is a
    422, not silently ignored — ignoring it would let an author believe their
    granularity policy took effect."""
    with pytest.raises(GranularityPolicyInvalid) as err:
        granularity_policy_for_grain(_policy(), grain=grain)
    assert "segment" in str(err.value)


@pytest.mark.parametrize("grain", ["whole", "segment"])
def test_absent_granularity_block_returns_none_on_any_grain(grain):
    """None means 'not supplied' and must never become a disabled-policy record;
    the persisted item omits it entirely (model_dump(exclude_none=True))."""
    assert granularity_policy_for_grain(None, grain=grain) is None


def test_segment_grain_without_granularity_is_not_forced_to_have_a_policy():
    """Namespaces that only store observations stay valid with no block at all."""
    assert granularity_policy_for_grain(None, grain="segment") is None


def test_grain_gate_still_validates_the_policy_body():
    """The gate must not become a way to smuggle an unsatisfiable policy through."""
    with pytest.raises(GranularityPolicyInvalid):
        granularity_policy_for_grain(_policy(phrase_padding_ms=99999), grain="segment")


# ---------------------------------------------------------------------------
# Seeded catalog — every segment lane ships a usable policy
# ---------------------------------------------------------------------------


def _seeded_segment_lanes():
    """The catalog's segment-plane blocks — the one seeded catalog (spec
    the legacy type seeder these tests read is gone)."""
    from domain.catalog import SYSTEM_BLOCKS

    return [b for b in SYSTEM_BLOCKS if str(b.plane) == "segment"]


def _lane_fields(block):
    from domain.catalog import field_by_id

    return [field_by_id(field_id) for field_id in block.field_ids]


def test_seeded_segment_schemas_carry_a_valid_granularity_policy():
    """A seeded lane with an unsatisfiable policy would fail at unit-build time on
    real content, long after deploy. Validate the catalog itself.

    Every seeded segment lane now DECLARES a policy, ``video.shots`` included, so a
    lane's retrieval grain is never left to inference. But declaring one is not the
    same as coalescing: ``enabled=False`` says "this lane's source grain IS its
    retrieval grain, and that was considered", which is a different statement from an
    absent policy ("nobody decided"). A disabled policy therefore has no stride to
    advance, and asserting one of it would be asserting that it coalesces.

    So the stride check is scoped to the ENABLED lanes. What must not happen is a lane
    that claims to coalesce and cannot produce a unit.
    """
    segments = _seeded_segment_lanes()
    assert segments, "expected seeded segment lanes"
    assert all(b.granularity_policy is not None for b in segments), (
        "every seeded segment lane must state its retrieval grain rather than leave "
        f"it absent: {[b.namespace for b in segments if b.granularity_policy is None]}"
    )

    coalescing = [b for b in segments if b.granularity_policy.enabled]
    assert coalescing, "expected at least one seeded lane to coalesce"
    for block in segments:
        # Re-validating the model through the authoring path proves the seeded
        # numbers satisfy the same rules an author's would — for the disabled lane
        # too, since a disabled policy still has to be a legal one.
        validated = validate_granularity_policy(block.granularity_policy.model_dump())
        if validated.enabled:
            assert validated.stride_ms > 0, f"{block.namespace} stride must advance"
        else:
            assert validated.stride_ms == 0, (
                f"{block.namespace} declares enabled=False, so it must not advertise a "
                "stride — a non-zero one would read as coalescing"
            )


def test_the_one_to_one_seeded_lane_nominates_no_text_surface():
    """``video.shots`` is eligible for search but not indexed, and this is why.

    Not "it has no text field" — ``_SEGMENT_DEFAULTS`` injects searchable ``label``
    and ``notes`` into every seeded segment schema, this lane included, so a gate
    keyed on the ``searchable`` flag would admit every lane that exists and could
    never withhold one. The honest discriminator is whether the lane NOMINATES a
    field as a retrieval text surface, and this one does not.

    Naming a field in ``text_fields`` is all it takes to make the lane searchable —
    no code change, no mapping change (SPEC 7.4).
    """
    shots = next(b for b in _seeded_segment_lanes() if b.namespace == "video.shots")
    policy = shots.granularity_policy
    assert policy is not None
    assert policy.enabled is False
    assert policy.text_fields == []
    assert policy.aggregates_text is False
    # The injected searchable pair IS present, which is the point.
    assert {"label", "notes"} <= {f.name for f in _lane_fields(shots)}


def test_no_non_segment_seeded_schema_carries_granularity():
    """A granularity policy on another grain would be rejected by the grain gate on
    author, so the seeded catalog must not contain one either."""
    from domain.catalog import SYSTEM_BLOCKS

    leaked = [
        b.namespace for b in SYSTEM_BLOCKS if str(b.plane) != "segment" and b.granularity_policy
    ]
    assert leaked == []


# ---------------------------------------------------------------------------
# text_fields — what makes a chunk SEARCHABLE rather than just structural
#
# Regression for a verified defect: chunks were written with no text at all, so a
# keyword query matched 12 observations and 0 chunks. Every layer reported success
# — the commit returned chunkCount, the indexer wrote the documents, the
# document_kind aggregation counted them — while the entire purpose of granularity
# (keeping a phrase matchable across a window boundary) did nothing.
# ---------------------------------------------------------------------------


def test_text_fields_round_trip():
    policy = validate_granularity_policy(_policy(text_fields=["label", "notes"]))
    assert policy.text_fields == ["label", "notes"]


def test_text_fields_default_to_empty():
    """An empty list is honest: the chunk is structural only. It must not silently
    become ["label"], because a namespace whose text lives elsewhere would then
    aggregate the wrong field and look like it worked."""
    assert validate_granularity_policy(_policy()).text_fields == []


def test_text_fields_must_name_declared_searchable_fields():
    """Aggregating a field the namespace does not declare searchable produces a
    chunk whose text no query can reach — the same silent failure one level up."""
    with pytest.raises(GranularityPolicyInvalid) as err:
        granularity_policy_for_grain(
            _policy(text_fields=["label", "speaker"]),
            grain="segment",
            searchable_fields={"label", "notes"},
        )
    message = str(err.value)
    assert "speaker" in message
    assert "label" in message  # names what IS available


def test_text_fields_are_accepted_when_all_are_searchable():
    policy = granularity_policy_for_grain(
        _policy(text_fields=["label", "notes"]),
        grain="segment",
        searchable_fields={"label", "notes", "extra"},
    )
    assert policy.text_fields == ["label", "notes"]


def test_validation_is_skipped_when_the_searchable_set_is_unknown():
    """The set is optional: a caller that cannot resolve the schema (a degraded
    read) must not have its policy rejected on a guess."""
    policy = granularity_policy_for_grain(
        _policy(text_fields=["anything"]), grain="segment", searchable_fields=None
    )
    assert policy.text_fields == ["anything"]


def test_an_enabled_policy_with_no_text_fields_is_allowed_but_visible():
    """Legitimate for a namespace of point markers, so not an error — but the
    builder records it, because 'chunks exist and match nothing' must be a
    deliberate configuration rather than an accident."""
    policy = validate_granularity_policy(_policy(text_fields=[]))
    assert policy.enabled is True
    assert policy.aggregates_text is False


def test_a_policy_with_text_fields_reports_that_it_aggregates():
    assert validate_granularity_policy(_policy(text_fields=["label"])).aggregates_text is True


# ---------------------------------------------------------------------------
# Field roles — the mechanism that makes coalescing safe
# ---------------------------------------------------------------------------


class TestRolesAreDisjoint:
    """A field carries exactly one role.

    Two roles are contradictory rather than additive — a field cannot both be
    concatenated across members and be constant within the unit — and left unchecked
    whichever role the builder consults first silently wins.
    """

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            ("text_fields", "correlation_fields"),
            ("text_fields", "member_fields"),
            ("correlation_fields", "member_fields"),
        ],
    )
    def test_a_field_in_two_list_roles_is_rejected(self, first, second):
        with pytest.raises(GranularityPolicyInvalid) as err:
            validate_granularity_policy(_policy(**{first: ["dup"], second: ["dup"]}))
        assert "dup" in str(err.value)

    def test_a_field_that_is_both_aggregated_and_text_is_rejected(self):
        with pytest.raises(GranularityPolicyInvalid):
            validate_granularity_policy(
                _policy(text_fields=["confidence"], aggregate_fields={"confidence": "mean"})
            )

    def test_distinct_fields_across_all_four_roles_are_accepted(self):
        policy = validate_granularity_policy(
            _policy(
                text_fields=["label"],
                correlation_fields=["speaker"],
                aggregate_fields={"confidence": "mean"},
                member_fields=["timerange"],
            )
        )
        assert policy.role_of("label") == "text"
        assert policy.role_of("speaker") == "correlation"
        assert policy.role_of("confidence") == "aggregate"
        assert policy.role_of("timerange") == "member"
        assert policy.role_of("unknown") is None


class TestAggregateFunctions:
    def test_an_unimplemented_function_is_rejected(self):
        """Rejected rather than defaulted: a policy that asked for a median and
        silently got a mean produces a plausible number that is not the one authored."""
        with pytest.raises(GranularityPolicyInvalid) as err:
            validate_granularity_policy(_policy(aggregate_fields={"confidence": "median"}))
        assert "median" in str(err.value)

    @pytest.mark.parametrize("function", ["min", "max", "mean", "sum"])
    def test_implemented_functions_are_accepted(self, function):
        policy = validate_granularity_policy(_policy(aggregate_fields={"confidence": function}))
        assert policy.aggregate_fields["confidence"] == function


class TestRoleCompleteness:
    """Every queryable field needs a role.

    An unassigned field is not a harmless omission: when a unit coalesces several
    members, it flattens to the multi-valued union of their values and every filter on it
    silently over-matches. That is the failure this gate exists to make impossible, and
    it is the same shape as a flattened repeated object.
    """

    def _roled(self):
        return validate_granularity_policy(
            _policy(
                text_fields=["label"],
                correlation_fields=["speaker"],
                aggregate_fields={"confidence": "mean"},
            )
        )

    def test_an_unassigned_queryable_field_is_rejected(self):
        with pytest.raises(GranularityPolicyInvalid) as err:
            validate_field_roles(
                self._roled(), indexed_fields={"label", "speaker", "confidence", "sentiment"}
            )
        assert "sentiment" in str(err.value)

    def test_a_fully_roled_policy_is_accepted(self):
        validate_field_roles(self._roled(), indexed_fields={"label", "speaker", "confidence"})

    def test_a_disabled_policy_needs_no_roles(self):
        """Nothing coalesces, so no field can be flattened across members and every value
        stays exactly what the producer emitted. Demanding roles here would make turning
        coalescing off an authoring chore."""
        validate_field_roles(
            validate_granularity_policy({"enabled": False}), indexed_fields={"anything"}
        )

    def test_a_numeric_only_reduction_on_a_non_numeric_field_is_rejected(self):
        with pytest.raises(GranularityPolicyInvalid) as err:
            validate_field_roles(
                self._roled(),
                indexed_fields={"label", "speaker", "confidence"},
                field_types={"confidence": "string"},
            )
        assert "mean" in str(err.value)

    def test_min_and_max_are_allowed_on_a_non_numeric_field(self):
        """`min`/`max` are meaningful on a date or a string; only `mean`/`sum` are not."""
        policy = validate_granularity_policy(
            _policy(text_fields=["label"], aggregate_fields={"recordedAt": "min"})
        )
        validate_field_roles(
            policy, indexed_fields={"label", "recordedAt"}, field_types={"recordedAt": "date"}
        )

    def test_types_are_skipped_when_the_caller_cannot_resolve_them(self):
        """A caller that cannot resolve the schema must not have the policy rejected on a
        guess — the same rule `searchable_fields` follows."""
        validate_field_roles(self._roled(), indexed_fields={"label", "speaker", "confidence"})


class TestLevelsMustBeCorrelated:
    """A hierarchical lane's level field must be correlated.

    ``levels`` declares that a lane holds several granularities of the same thing — a
    song and, inside it, a chorus. An uncorrelated level field lets one unit span two
    levels, coalescing the chorus into its song and destroying the finer row, which is
    the row someone searching for a chorus asked for.
    """

    def test_a_correlated_level_field_is_accepted(self):
        policy = validate_granularity_policy(
            _policy(text_fields=["label"], correlation_fields=["sectionType"])
        )
        assert_levels_field_is_correlated({"field": "sectionType"}, policy)

    def test_an_uncorrelated_level_field_is_rejected(self):
        policy = validate_granularity_policy(
            _policy(text_fields=["label"], correlation_fields=["speaker"])
        )
        with pytest.raises(GranularityPolicyInvalid) as err:
            assert_levels_field_is_correlated({"field": "sectionType"}, policy)
        assert "sectionType" in str(err.value)

    def test_a_disabled_policy_is_not_checked(self):
        """Nothing coalesces, so no unit can span two levels."""
        assert_levels_field_is_correlated(
            {"field": "sectionType"}, validate_granularity_policy({"enabled": False})
        )

    def test_an_absent_levels_block_or_policy_is_not_checked(self):
        assert_levels_field_is_correlated(None, None)
        assert_levels_field_is_correlated({"field": "sectionType"}, None)


class TestSeededLanesCarryRoles:
    def test_every_seeded_coalescing_lane_roles_all_of_its_queryable_fields(self):
        """The gate is only worth having if the shipped catalog passes it. A seeded lane
        with an unroled queryable field would over-match on the first real corpus."""
        lanes = [b for b in _seeded_segment_lanes() if b.granularity_policy is not None]
        assert lanes, "expected seeded coalescing lanes"
        for block in lanes:
            queryable = {
                f.name
                for f in _lane_fields(block)
                if getattr(f, "searchable", False)
                or getattr(f, "filterable", False)
                or getattr(f, "facetable", False)
                or getattr(f, "sortable", False)
            }
            validate_field_roles(block.granularity_policy, indexed_fields=queryable)

    def test_no_seeded_lane_correlates_on_its_searchable_text(self):
        """`speaker` correlates and `label` does not, and swapping them would be
        catastrophic in opposite directions: correlating on transcript text would emit one
        unit per distinct line, and putting `speaker` in text would make every line match
        a speaker query."""
        for block in _seeded_segment_lanes():
            policy = block.granularity_policy
            if policy is None:
                continue
            overlap = set(policy.text_fields) & set(policy.correlation_fields)
            assert not overlap, f"{block.namespace} both concatenates and correlates {overlap}"
