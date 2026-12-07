"""Unit builder tests — the coalescing contract (domain, no AWS).

Pins. Every rule here is a real failure mode, and two of
them are the reason the whole design changed:

* **Correlation.** A unit spanning two speakers carries both, so ``speaker=s0`` matches
  text s1 said. Silent over-matching — the query returns a confident wrong answer.
* **Tiling.** The old policy computed ``stride = target - overlap``, so raising
  "overlap" silently emitted MORE documents over the same timeline. Units tile; a
  straddling phrase is kept matchable by forward padding instead.
"""

from __future__ import annotations

import pytest
from domain.segment_units import GranularityPolicyUnusable, build_units


def _fact(segment_id: str, *, start_s: float, dur_s: float, **payload) -> dict:
    return {
        "segment_id": segment_id,
        "payload": {
            "timerange": {
                "start_time": {"value": start_s, "rate": 1},
                "duration": {"value": dur_s, "rate": 1},
            },
            **payload,
        },
    }


def _policy(**over) -> dict:
    base = {
        "enabled": True,
        "policy_version": 1,
        "target_duration_ms": 30_000,
        "boundary_strategy": "source_aligned",
        "text_fields": ["label"],
        "correlation_fields": ["speaker"],
        "aggregate_fields": {"confidence": "mean"},
        "member_fields": ["timerange"],
        "phrase_padding_ms": 5_000,
    }
    base.update(over)
    return base


class TestCorrelationIsNeverViolated:
    """The single most important property in the phase.

    Without it, coalescing is not a performance trade — it is a correctness bug that
    manufactures results.
    """

    def test_a_unit_never_spans_two_values_of_a_correlated_field(self):
        facts = [
            _fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker=f"sp{i % 3}")
            for i in range(9)
        ]
        units = build_units(facts, _policy())

        # Nine facts, three speakers interleaved every second: every unit holds exactly
        # one speaker even though the clock would happily fit all nine in one unit.
        assert len(units) == 9
        for unit in units:
            assert len({m["segment_id"] for m in unit["members"]}) == len(unit["members"])

    def test_a_correlation_break_beats_the_duration_allowance(self):
        """No duration budget can justify merging two identities: the resulting unit is
        wrong rather than merely large."""
        facts = [
            _fact("a", start_s=0, dur_s=1, label="one", speaker="sp0"),
            _fact("b", start_s=1, dur_s=1, label="two", speaker="sp1"),
        ]
        units = build_units(facts, _policy(target_duration_ms=3_600_000))
        assert len(units) == 2
        assert [u["payload"]["speaker"] for u in units] == ["sp0", "sp1"]

    def test_the_correlated_value_is_single_valued_on_the_unit(self):
        """Single-valued BY CONSTRUCTION — grouping guarantees every member agrees, so
        writing one value is a statement of fact, not a choice of representative."""
        facts = [_fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(4)]
        unit = build_units(facts, _policy())[0]
        assert unit["payload"]["speaker"] == "sp0"

    def test_two_identities_at_the_same_instant_stay_separate(self):
        """The `appearances.people` case: person A and person B both present 0-5s are two
        facts with identical bounds. Coalescing them would corrupt erasure and the rollup
        ledger, which both key on `personId`."""
        facts = [
            _fact("a", start_s=0, dur_s=5, label="Alice", personId="ent-a"),
            _fact("b", start_s=0, dur_s=5, label="Bob", personId="ent-b"),
        ]
        units = build_units(facts, _policy(correlation_fields=["personId"]))
        assert len(units) == 2
        assert {u["payload"]["personId"] for u in units} == {"ent-a", "ent-b"}

    def test_facts_that_both_omit_the_field_still_correlate(self):
        """Two facts that both decline to state a speaker are not thereby different
        speakers — treating absent as distinct would emit one unit per fact."""
        facts = [_fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}") for i in range(3)]
        assert len(build_units(facts, _policy())) == 1


class TestUnitsTile:
    def test_units_never_overlap(self):
        facts = [
            _fact(f"s{i}", start_s=i * 10, dur_s=10, label=f"w{i}", speaker="sp0") for i in range(9)
        ]
        spans = sorted((u["start_ms"], u["end_ms"]) for u in build_units(facts, _policy()))
        assert all(spans[i][1] <= spans[i + 1][0] for i in range(len(spans) - 1)), spans

    def test_padding_does_not_change_the_unit_count(self):
        """The regression guard on the old behaviour: `overlap_ms` shrank the stride, so
        raising it emitted more documents. Padding must not."""
        facts = [
            _fact(f"s{i}", start_s=i * 10, dur_s=10, label=f"w{i}", speaker="sp0") for i in range(9)
        ]
        without = build_units(facts, _policy(phrase_padding_ms=0))
        heavy = build_units(facts, _policy(phrase_padding_ms=29_000))
        assert len(without) == len(heavy)

    def test_the_duration_bound_is_honoured(self):
        facts = [
            _fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(60)
        ]
        for unit in build_units(facts, _policy(target_duration_ms=10_000)):
            assert unit["end_ms"] - unit["start_ms"] <= 10_000

    def test_the_stride_is_the_target_even_when_a_maximum_is_set(self):
        """The module's own header says "Units TILE. The stride is `target_duration_ms`, full
        stop." The code read `ceiling = maximum if maximum > 0 else target`, which made the
        MAXIMUM the stride whenever it was set and left the target decorative — the shipped
        transcript policy declares target 20s and maximum 45s, so units grew to 45s and the
        target they were authored around never applied.
        """
        facts = [
            _fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(60)
        ]
        units = build_units(facts, _policy(target_duration_ms=10_000, maximum_duration_ms=20_000))
        assert all(u["end_ms"] - u["start_ms"] <= 10_000 for u in units), (
            "a maximum must not widen the stride past the target"
        )


class TestForwardPhrasePadding:
    def _units(self, **over):
        facts = [
            _fact("a", start_s=0, dur_s=10, label="alpha bravo", speaker="sp0"),
            _fact("b", start_s=30, dur_s=10, label="charlie delta", speaker="sp0"),
        ]
        return build_units(facts, _policy(target_duration_ms=20_000, **over))

    def test_padding_extends_the_phrase_surface_forward(self):
        first = self._units()[0]
        assert first["phrase_text"].startswith("alpha bravo")
        assert len(first["phrase_text"]) > len("alpha bravo")

    def test_padding_never_reaches_a_scored_field(self):
        """Term scoring reads `label`; phrases read `phrase_text`. If padding reached
        `label` it would inflate the unit's term frequencies with words that are not in
        it — a relevance bug with no visible cause."""
        first = self._units()[0]
        assert first["payload"]["label"] == "alpha bravo"
        assert "charlie" not in first["payload"]["label"]

    def test_the_last_unit_has_nothing_to_borrow(self):
        last = self._units()[-1]
        assert last["phrase_text"] == "charlie delta"

    def test_zero_padding_leaves_the_surface_equal_to_the_own_text(self):
        first = self._units(phrase_padding_ms=0)[0]
        assert first["phrase_text"] == "alpha bravo"


class TestTextAndAggregates:
    def test_text_fields_are_concatenated_in_time_order(self):
        facts = [
            _fact("b", start_s=10, dur_s=5, label="second", speaker="sp0"),
            _fact("a", start_s=0, dur_s=5, label="first", speaker="sp0"),
        ]
        assert build_units(facts, _policy())[0]["payload"]["label"] == "first second"

    def test_each_text_field_stays_separately_weightable(self):
        """Joined per FIELD, not into one blob, so a profile can still score `label`
        above `notes` on a coalesced unit exactly as it would on a single fact."""
        facts = [
            _fact("a", start_s=0, dur_s=5, label="spoken", notes="reviewed", speaker="sp0"),
            _fact("b", start_s=5, dur_s=5, label="words", notes="again", speaker="sp0"),
        ]
        payload = build_units(facts, _policy(text_fields=["label", "notes"]))[0]["payload"]
        assert payload["label"] == "spoken words"
        assert payload["notes"] == "reviewed again"

    @pytest.mark.parametrize(
        ("function", "expected"),
        [("mean", 0.5), ("min", 0.25), ("max", 0.75), ("sum", 1.0)],
    )
    def test_a_numeric_is_reduced_not_left_multi_valued(self, function, expected):
        """Multi-valued would make a range filter match if ANY member fell inside it."""
        facts = [
            _fact("a", start_s=0, dur_s=5, label="x", speaker="sp0", confidence=0.25),
            _fact("b", start_s=5, dur_s=5, label="y", speaker="sp0", confidence=0.75),
        ]
        unit = build_units(facts, _policy(aggregate_fields={"confidence": function}))[0]
        assert unit["payload"]["confidence"] == pytest.approx(expected)

    def test_a_field_with_no_numeric_members_is_omitted_not_zeroed(self):
        """Absent and zero are different facts, and a fabricated zero confidence reads as
        a confident negative."""
        facts = [_fact("a", start_s=0, dur_s=5, label="x", speaker="sp0")]
        assert "confidence" not in build_units(facts, _policy())[0]["payload"]


class TestMembersAreTheDrillDownPath:
    def test_every_source_fact_is_reachable_from_its_unit(self):
        """No fact may be silently dropped: content vanishing from search with no signal
        is the worst outcome available here."""
        facts = [_fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(7)]
        units = build_units(facts, _policy())
        covered = {sid for u in units for sid in u["source_segment_ids"]}
        assert covered == {f"s{i}" for i in range(7)}

    def test_members_carry_their_own_exact_intervals(self):
        facts = [
            _fact("a", start_s=0, dur_s=7, label="x", speaker="sp0"),
            _fact("b", start_s=7, dur_s=7, label="y", speaker="sp0"),
        ]
        members = build_units(facts, _policy())[0]["members"]
        assert [(m["start_ms"], m["end_ms"]) for m in members] == [(0, 7000), (7000, 14000)]

    def test_a_fact_with_no_interval_passes_through_rather_than_disappearing(self):
        facts = [
            _fact("timed", start_s=0, dur_s=5, label="x", speaker="sp0"),
            {"segment_id": "untimed", "payload": {"label": "y", "speaker": "sp0"}},
        ]
        units = build_units(facts, _policy())
        assert "untimed" in {sid for u in units for sid in u["source_segment_ids"]}


class TestIdentity:
    def test_a_unit_id_is_stable_across_rebuilds(self):
        """Content-addressed, so a reindex overwrites the same document instead of
        duplicating it."""
        facts = [_fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(4)]
        first = [u["segment_id"] for u in build_units(facts, _policy())]
        second = [u["segment_id"] for u in build_units(list(reversed(facts)), _policy())]
        assert first == second

    def test_changing_membership_changes_the_identity(self):
        """A unit whose membership changed is a different unit; reusing the id would let
        it mutate silently under the old identity."""
        base = [_fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(3)]
        grown = base + [_fact("s3", start_s=3, dur_s=1, label="w3", speaker="sp0")]
        assert (
            build_units(base, _policy())[0]["segment_id"]
            != (build_units(grown, _policy())[0]["segment_id"])
        )

    def test_a_single_member_unit_reuses_its_members_id(self):
        """At source grain the unit IS the fact, so minting a second id would break the
        path from a search hit back to the row an author wrote."""
        facts = [_fact("only", start_s=0, dur_s=5, label="x", speaker="sp0")]
        assert build_units(facts, _policy())[0]["segment_id"] == "only"


class TestOneToOneEmission:
    def test_a_disabled_policy_emits_one_unit_per_fact(self):
        """`video.shots` is the shipped case: a shot IS the retrieval unit. A declared
        outcome, not a fallback."""
        facts = [_fact(f"s{i}", start_s=i * 5, dur_s=5, label=f"w{i}") for i in range(6)]
        units = build_units(facts, {"enabled": False})
        assert len(units) == len(facts)
        assert all(u["granularity"]["boundary_strategy_applied"] == "one_to_one" for u in units)

    def test_an_absent_policy_emits_one_unit_per_fact(self):
        facts = [_fact(f"s{i}", start_s=i * 5, dur_s=5, label=f"w{i}") for i in range(3)]
        assert len(build_units(facts, None)) == 3

    def test_one_to_one_keeps_every_authored_field(self):
        """Nothing was coalesced, so nothing could have been flattened — a lane that
        emits 1:1 needs no roles and must not lose fields for lacking them."""
        facts = [_fact("a", start_s=0, dur_s=5, shotType="content", recurrenceGroup="g1")]
        payload = build_units(facts, {"enabled": False})[0]["payload"]
        assert payload["shotType"] == "content"
        assert payload["recurrenceGroup"] == "g1"

    def test_no_rows_yields_no_units(self):
        assert build_units([], _policy()) == []

    def test_a_row_without_an_id_is_not_emitted(self):
        """An id-less row cannot be addressed or overwritten, so emitting it would create
        a document no reindex can ever correct."""
        assert build_units([{"payload": {"label": "x"}}], _policy()) == []


class TestUnusablePolicyFailsLoudly:
    """Authoring validation rejects these, so reaching the builder means a policy
    crossed the service boundary without passing that gate. Defaulting would silently
    change which documents exist."""

    @pytest.mark.parametrize(
        "over",
        [
            {"target_duration_ms": 0},
            {"target_duration_ms": -1},
            {"boundary_strategy": "observation_aligned"},
            {"boundary_strategy": "scene_aligned"},
            {"aggregate_fields": {"confidence": "median"}},
            {"target_duration_ms": "20s"},
        ],
    )
    def test_it_raises_rather_than_guessing(self, over):
        facts = [_fact("a", start_s=0, dur_s=5, label="x", speaker="sp0")]
        with pytest.raises(GranularityPolicyUnusable):
            build_units(facts, _policy(**over))


class TestProvenance:
    def test_every_unit_records_the_policy_version_that_built_it(self):
        facts = [_fact("a", start_s=0, dur_s=5, label="x", speaker="sp0")]
        unit = build_units(facts, _policy(policy_version=9))[0]
        assert unit["granularity"]["policy_version"] == 9

    def test_the_applied_strategy_is_recorded_not_the_requested_one(self):
        facts = [_fact("a", start_s=0, dur_s=5, label="x", speaker="sp0")]
        unit = build_units(facts, _policy(boundary_strategy="source_aligned"))[0]
        assert unit["granularity"]["boundary_strategy_applied"] == "source_aligned"

    def test_member_count_matches_the_members_block(self):
        facts = [_fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(5)]
        unit = build_units(facts, _policy())[0]
        assert unit["granularity"]["member_count"] == len(unit["members"])


class TestVolumeReduction:
    def test_coalescing_reduces_the_document_count(self):
        """The point of the phase. Twenty one-second facts by one speaker inside a 30s
        target is ONE unit — previously it was twenty rows plus the windows over them."""
        facts = [
            _fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(20)
        ]
        assert len(build_units(facts, _policy())) == 1

    def test_the_transcript_shaped_case_lands_near_a_fifth(self):
        """~5 facts per unit is the ratio the seeded transcript policy targets."""
        facts = [
            _fact(f"s{i}", start_s=i * 4, dur_s=4, label=f"w{i}", speaker="sp0") for i in range(50)
        ]
        units = build_units(facts, _policy(target_duration_ms=20_000))
        assert 8 <= len(units) <= 12, f"expected ~10 units from 50 facts, got {len(units)}"


class TestASettingThisBuilderIgnoresIsRefusedNotAccepted:
    """Found by review. Three settings were projected by the resolver and read by nothing.

    A projected-but-unread setting is the mirror image of the bug the resolver's docstring
    warns about. A key the RESOLVER forgets silently takes the builder's default; a key the
    BUILDER forgets takes the default too — except the config now reports the author's value
    back to them. `emitPartialFinalUnit: false` read as configured, displayed as configured,
    and emitted the partial unit anyway, which changes which documents exist.

    Refusing rather than implementing WAS the answer for all three, and for two of them it was
    the wrong one — the refusal took the entire lane down to source grain, because the shipped
    transcript policy sets both. `minimum_duration_ms` is now implemented as a floor on GROUPING
    (a short trailing unit merges into its predecessor; nothing is ever dropped) and
    `boundary_snap_tolerance_ms` is accepted under `source_aligned`, where every boundary is
    already a source-fact edge and the setting cannot change anything. See their own test classes.

    What remains refused is `emit_partial_final_unit: false`, which genuinely changes which
    documents exist: it would drop the tail of every lane whose last unit is short.
    """

    FACTS = [_fact("s1", start_s=0, dur_s=1, label="one", speaker="sp0")]

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            pytest.param("emit_partial_final_unit", False, id="partial-final-suppressed"),
        ],
    )
    def test_a_value_the_builder_cannot_honour_raises(self, key, value):
        with pytest.raises(GranularityPolicyUnusable, match=key):
            build_units(self.FACTS, _policy(**{key: value}))

    def test_a_snap_tolerance_is_still_refused_under_fixed(self):
        """Under `fixed` a boundary is a clock tick that can fall mid-row, so a tolerance window
        would genuinely change which unit a row joins."""
        with pytest.raises(GranularityPolicyUnusable, match="boundary_snap_tolerance_ms"):
            build_units(
                self.FACTS,
                _policy(boundary_strategy="fixed", boundary_snap_tolerance_ms=40),
            )

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            pytest.param("emit_partial_final_unit", True, id="partial-final-enabled"),
            pytest.param("minimum_duration_ms", 0, id="no-minimum"),
            pytest.param("boundary_snap_tolerance_ms", 0, id="no-snap-tolerance"),
        ],
    )
    def test_the_value_that_describes_the_builder_is_accepted(self, key, value):
        """Only a value that DISAGREES with the builder is refused. An author who states the
        behaviour the builder already has is not wrong."""
        assert len(build_units(self.FACTS, _policy(**{key: value}))) == 1

    def test_an_absent_setting_is_never_refused(self):
        """Absence means the author expressed nothing, so the builder's behaviour is the only
        behaviour — every policy authored before this guard must keep resolving."""
        assert len(build_units(self.FACTS, _policy())) == 1

    def test_the_message_names_the_setting_and_what_the_builder_does_instead(self):
        """An operator reading this needs to know which key to remove, and that removing it
        does not change behaviour — because the behaviour was already the default."""
        with pytest.raises(GranularityPolicyUnusable) as exc:
            build_units(self.FACTS, _policy(emit_partial_final_unit=False))
        assert "emit_partial_final_unit" in str(exc.value)
        assert "trailing accumulator is always emitted" in str(exc.value)


# ---------------------------------------------------------------------------
# The shipped policy must actually drive the builder
# ---------------------------------------------------------------------------

#: Every ENABLED granularity policy the platform ships, verbatim from the catalog.
#:
#: Pinned as data because each of these was refused or misapplied by the builder at some point, and
#: the whole class of failure is "the policy the platform ships is not the policy the builder
#: implements". A drift test beats scattered assertions. The schema-side
#: ``TestEveryShippedPolicyIsUsable`` re-checks the same values against the catalog itself, which is
#: what keeps this mirror honest — the backend suites run one process per domain, so this test cannot
#: import the catalog directly.
_SHIPPED_POLICIES: dict[str, dict] = {
    "audio.transcript": {
        "enabled": True,
        "policy_version": 1,
        "target_duration_ms": 20_000,
        "minimum_duration_ms": 5_000,
        "maximum_duration_ms": 45_000,
        "boundary_strategy": "source_aligned",
        "boundary_snap_tolerance_ms": 1_500,
        "inclusion_threshold": 0.2,
        "emit_partial_final_unit": True,
        "phrase_padding_ms": 5_000,
        "text_fields": ["label", "notes"],
        "correlation_fields": ["speaker", "language", "translated"],
        "aggregate_fields": {"confidence": "mean"},
        "member_fields": ["timerange"],
    },
    "audio.speaker-turns": {
        "enabled": True,
        "policy_version": 1,
        "target_duration_ms": 30_000,
        "minimum_duration_ms": 5_000,
        "maximum_duration_ms": 60_000,
        "boundary_strategy": "source_aligned",
        "boundary_snap_tolerance_ms": 2_000,
        "emit_partial_final_unit": True,
        "phrase_padding_ms": 5_000,
        "text_fields": ["label", "notes"],
        "correlation_fields": ["speaker"],
        "member_fields": ["timerange"],
    },
    "appearances.people": {
        "enabled": True,
        "policy_version": 1,
        "target_duration_ms": 30_000,
        "minimum_duration_ms": 0,
        "boundary_strategy": "source_aligned",
        "boundary_snap_tolerance_ms": 2_000,
        "emit_partial_final_unit": True,
        "text_fields": ["label", "notes"],
        "correlation_fields": ["personId"],
        "member_fields": ["timerange"],
    },
}

_SHIPPED_TRANSCRIPT_POLICY = _SHIPPED_POLICIES["audio.transcript"]


class TestTheShippedTranscriptPolicyCoalesces:
    """The policy the platform seeds must drive the builder, and it did not.

    `minimum_duration_ms: 5000` and `boundary_snap_tolerance_ms: 1500` were both refused, so
    `GranularityPolicyUnusable` was raised, the indexer fell back to `build_units(rows, None)`, and
    every transcript lane indexed at SOURCE grain. Verified on the deployment: 20 rows written, 20
    documents indexed — coalescing had never once run in this system.
    """

    def _facts(self, count: int, dur_s: int = 3):
        return [
            _fact(f"s{i:02d}", start_s=i * dur_s, dur_s=dur_s, label=f"w{i:02d}", speaker="host")
            for i in range(count)
        ]

    def test_it_is_accepted_at_all(self):
        units = build_units(self._facts(20), dict(_SHIPPED_TRANSCRIPT_POLICY))
        assert units, "the shipped policy must not raise"

    def test_it_coalesces_rather_than_emitting_source_grain(self):
        facts = self._facts(20)
        units = build_units(facts, dict(_SHIPPED_TRANSCRIPT_POLICY))
        assert len(units) < len(facts), (
            f"{len(facts)} rows produced {len(units)} units — that is source grain, which is what "
            "the refused policy silently degraded to"
        )

    def test_every_source_fact_lands_in_exactly_one_unit(self):
        """Coalescing must not lose or duplicate a fact — that is what makes
        `source_segment_ids` exact and the drill-down from a hit back to a row reliable."""
        facts = self._facts(20)
        units = build_units(facts, dict(_SHIPPED_TRANSCRIPT_POLICY))
        placed = [sid for u in units for sid in u["source_segment_ids"]]
        assert sorted(placed) == sorted(f["segment_id"] for f in facts)
        assert len(placed) == len(set(placed))

    def test_units_respect_the_target_as_the_stride(self):
        units = build_units(self._facts(20), dict(_SHIPPED_TRANSCRIPT_POLICY))
        assert all(u["end_ms"] - u["start_ms"] <= 20_000 for u in units)


class TestAShortTrailingUnitMergesRatherThanStandingAlone:
    """`minimum_duration_ms` as a floor on GROUPING, never on existence.

    The builder refused the setting because the implementation it had in mind was "drop a short
    unit", which would indeed make content unfindable. Merging the tail loses nothing: every source
    fact stays in exactly one unit.
    """

    def test_a_short_tail_is_folded_into_its_predecessor(self):
        # 0-20s in one unit, then a lone 1s fact that would otherwise stand alone.
        facts = [
            _fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(20)
        ]
        facts.append(_fact("tail", start_s=20, dur_s=1, label="tail", speaker="sp0"))
        units = build_units(
            facts,
            _policy(
                target_duration_ms=20_000,
                minimum_duration_ms=5_000,
                maximum_duration_ms=45_000,
            ),
        )
        assert "tail" in units[-1]["source_segment_ids"]
        assert units[-1]["end_ms"] - units[-1]["start_ms"] > 5_000

    def test_nothing_is_ever_dropped(self):
        facts = [
            _fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(21)
        ]
        units = build_units(
            facts,
            _policy(
                target_duration_ms=20_000,
                minimum_duration_ms=5_000,
                maximum_duration_ms=45_000,
            ),
        )
        placed = {sid for u in units for sid in u["source_segment_ids"]}
        assert placed == {f["segment_id"] for f in facts}

    def test_it_never_merges_across_a_correlation_break(self):
        """An interior unit can only be short because a correlation break closed it, and merging
        across that break is the over-matching the break exists to prevent: a unit holding two
        speakers answers a filter on one with text said by the other."""
        facts = [
            _fact("a", start_s=0, dur_s=10, label="alpha", speaker="sp0"),
            _fact("b", start_s=10, dur_s=1, label="bravo", speaker="sp1"),
        ]
        units = build_units(
            facts,
            _policy(
                target_duration_ms=20_000,
                minimum_duration_ms=5_000,
                maximum_duration_ms=45_000,
            ),
        )
        assert len(units) == 2
        speakers = [u["payload"].get("speaker") for u in units]
        assert speakers == ["sp0", "sp1"]

    def test_a_floor_never_breaches_the_ceiling(self):
        """When merging the tail would exceed the maximum, the short tail stands alone. A floor
        must not be able to break a cap."""
        facts = [
            _fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(20)
        ]
        facts.append(_fact("tail", start_s=20, dur_s=1, label="tail", speaker="sp0"))
        units = build_units(
            facts,
            _policy(
                target_duration_ms=20_000, minimum_duration_ms=5_000, maximum_duration_ms=20_000
            ),
        )
        assert units[-1]["source_segment_ids"] == ["tail"]

    def test_a_single_unit_lane_is_left_alone(self):
        """Nothing to merge into. A lone short unit is the whole lane and must still be emitted."""
        facts = [_fact("only", start_s=0, dur_s=1, label="only", speaker="sp0")]
        units = build_units(
            facts,
            _policy(
                target_duration_ms=20_000,
                minimum_duration_ms=5_000,
                maximum_duration_ms=45_000,
            ),
        )
        assert len(units) == 1


class TestSnapToleranceIsVacuousUnderSourceAlignment:
    """Refusing it took the whole lane down to source grain, and it cannot change anything.

    Under `source_aligned` the builder groups WHOLE ROWS and never splits one, so every boundary is
    already a source-fact edge — there is nothing for a tolerance window to move.
    """

    FACTS = [_fact("s1", start_s=0, dur_s=1, label="one", speaker="sp0")]

    def test_it_is_accepted_under_source_aligned(self):
        units = build_units(
            self.FACTS,
            _policy(boundary_strategy="source_aligned", boundary_snap_tolerance_ms=1_500),
        )
        assert len(units) == 1

    def test_it_changes_nothing_under_source_aligned(self):
        facts = [
            _fact(f"s{i}", start_s=i, dur_s=1, label=f"w{i}", speaker="sp0") for i in range(30)
        ]
        without = build_units(
            facts, _policy(boundary_strategy="source_aligned", target_duration_ms=10_000)
        )
        with_snap = build_units(
            facts,
            _policy(
                boundary_strategy="source_aligned",
                target_duration_ms=10_000,
                boundary_snap_tolerance_ms=1_500,
            ),
        )
        assert [u["source_segment_ids"] for u in without] == [
            u["source_segment_ids"] for u in with_snap
        ]


class TestTheOverlapClosesEveryBoundaryCrack:
    """The property that makes forward padding worth having, stated as coverage rather than as a
    string comparison.

    Give each source fact ONE unique token. A phrase of two ADJACENT tokens can only be satisfied by
    a document holding both rows' text. Without padding, exactly the pairs that straddle a unit
    boundary match nothing — the first token ends one unit and the second starts the next. That crack
    is invisible unless every pair is checked, which is why this asserts over all of them.
    """

    def _tokens(self, count: int, dur_s: int = 3):
        return [
            _fact(f"s{i:02d}", start_s=i * dur_s, dur_s=dur_s, label=f"tok{i:02d}", speaker="host")
            for i in range(count)
        ]

    def _surfaces(self, units):
        return [u.get("phrase_text") or "" for u in units]

    def test_every_adjacent_pair_appears_in_some_units_phrase_surface(self):
        count = 20
        units = build_units(self._tokens(count), dict(_SHIPPED_TRANSCRIPT_POLICY))
        surfaces = self._surfaces(units)
        assert len(units) > 1, "a single unit cannot demonstrate boundary coverage"
        missing = [
            f"tok{i:02d} tok{i + 1:02d}"
            for i in range(count - 1)
            if not any(f"tok{i:02d} tok{i + 1:02d}" in s for s in surfaces)
        ]
        assert not missing, f"these adjacent pairs fall in a boundary crack: {missing}"

    def test_without_padding_the_boundary_pairs_are_lost(self):
        """The control. If this ever passes, the test above has stopped proving anything."""
        count = 20
        policy = {**_SHIPPED_TRANSCRIPT_POLICY, "phrase_padding_ms": 0}
        units = build_units(self._tokens(count), policy)
        surfaces = self._surfaces(units)
        missing = [
            f"tok{i:02d} tok{i + 1:02d}"
            for i in range(count - 1)
            if not any(f"tok{i:02d} tok{i + 1:02d}" in s for s in surfaces)
        ]
        assert missing, "with no padding some adjacent pair must straddle a boundary"
        assert len(missing) == len(units) - 1, (
            "exactly one pair per interior boundary should be lost"
        )

    def test_padding_is_forward_only_so_attribution_stays_unique(self):
        """Two-sided padding makes BOTH neighbours match, producing two rows moment-merge will not
        combine — tiled bounds are adjacent, and adjacency is deliberately not overlap."""
        units = build_units(self._tokens(20), dict(_SHIPPED_TRANSCRIPT_POLICY))
        first_token_of_second = units[1]["source_segment_ids"][0]
        index = int(first_token_of_second[1:])
        token = f"tok{index:02d}"
        # The token opening unit 2 appears in unit 1 as padding and in unit 2 as own text, and in
        # no unit before unit 1.
        holders = [i for i, s in enumerate(self._surfaces(units)) if token in s]
        assert holders == [0, 1], f"{token} should sit in units 0 and 1 only, found {holders}"

    def test_padding_never_reaches_a_scored_field(self):
        """It lands on `phrase_text` alone, so it inflates no term frequency and double-counts no
        IDF — the reason the spine reads `phrase_text` and never `label`."""
        units = build_units(self._tokens(20), dict(_SHIPPED_TRANSCRIPT_POLICY))
        for unit in units:
            own = unit["payload"].get("label") or ""
            member_count = len(unit["source_segment_ids"])
            assert len(own.split()) == member_count, (
                "label must hold exactly its own members' tokens, with no padding"
            )


class TestAFloorNeedsACeilingToGrowInto:
    """`minimum_duration_ms` is honoured by MERGING a short tail into its predecessor, which takes
    that unit past the target. So it needs a declared maximum above the target to grow into.

    With only a target — which then doubles as the cap — every candidate merge breaches it and the
    floor could never once apply. Refused rather than accepted-and-inert, which is this module's
    standing rule: a setting that reports itself as configured while doing nothing is worse than one
    that is rejected. Found by writing the merge test and watching it fail on its own arithmetic.
    """

    FACTS = [_fact("s1", start_s=0, dur_s=1, label="one", speaker="sp0")]

    def test_a_minimum_without_a_maximum_is_refused(self):
        with pytest.raises(GranularityPolicyUnusable, match="minimum_duration_ms"):
            build_units(self.FACTS, _policy(target_duration_ms=20_000, minimum_duration_ms=5_000))

    def test_the_refusal_names_the_way_out(self):
        """ "Unusable" without a remedy leaves an author guessing which of the two to change."""
        with pytest.raises(GranularityPolicyUnusable) as exc:
            build_units(self.FACTS, _policy(target_duration_ms=20_000, minimum_duration_ms=5_000))
        message = str(exc.value)
        assert "maximum_duration_ms" in message
        assert "drop the minimum" in message

    def test_a_minimum_with_a_maximum_is_accepted(self):
        units = build_units(
            self.FACTS,
            _policy(
                target_duration_ms=20_000, minimum_duration_ms=5_000, maximum_duration_ms=45_000
            ),
        )
        assert len(units) == 1

    def test_a_zero_minimum_needs_no_maximum(self):
        """Absence and zero both mean "no floor", so neither can require anything else."""
        assert len(build_units(self.FACTS, _policy(minimum_duration_ms=0))) == 1
        assert len(build_units(self.FACTS, _policy())) == 1


@pytest.mark.parametrize("namespace", sorted(_SHIPPED_POLICIES))
class TestEveryShippedPolicyDrivesTheBuilder:
    """The real gate, over every enabled policy the platform ships — not just transcript.

    Two of the three set `minimum_duration_ms` and all three set `boundary_snap_tolerance_ms`, so
    before this fix every one of them was refused and every lane indexed at source grain.
    """

    def _facts(self, namespace: str, count: int = 24, dur_s: int = 3):
        """Facts that satisfy the lane's own correlation fields, so nothing closes a unit early."""
        correlated = _SHIPPED_POLICIES[namespace].get("correlation_fields") or []
        constant = dict.fromkeys(correlated, "c0")
        return [
            _fact(
                f"s{i:02d}",
                start_s=i * dur_s,
                dur_s=dur_s,
                label=f"tok{i:02d}",
                **constant,
            )
            for i in range(count)
        ]

    def test_it_is_accepted(self, namespace):
        units = build_units(self._facts(namespace), dict(_SHIPPED_POLICIES[namespace]))
        assert units

    def test_it_coalesces(self, namespace):
        facts = self._facts(namespace)
        units = build_units(facts, dict(_SHIPPED_POLICIES[namespace]))
        assert len(units) < len(facts), f"{namespace} emitted source grain"

    def test_no_fact_is_lost_or_duplicated(self, namespace):
        facts = self._facts(namespace)
        units = build_units(facts, dict(_SHIPPED_POLICIES[namespace]))
        placed = [sid for u in units for sid in u["source_segment_ids"]]
        assert sorted(placed) == sorted(f["segment_id"] for f in facts)
        assert len(placed) == len(set(placed))

    def test_the_stride_is_the_declared_target(self, namespace):
        policy = _SHIPPED_POLICIES[namespace]
        units = build_units(self._facts(namespace), dict(policy))
        assert all(
            u["end_ms"] - u["start_ms"] <= policy["target_duration_ms"]
            or len(u["source_segment_ids"]) == 1
            for u in units
        ), "a unit exceeded the target without being a single unsplittable fact"

    def test_a_padded_lane_closes_its_boundary_cracks(self, namespace):
        """Only meaningful for the lanes that declare padding; `appearances.people` does not, and
        that is a legitimate authoring choice — an appearance is not prose spanning a boundary."""
        policy = _SHIPPED_POLICIES[namespace]
        if not policy.get("phrase_padding_ms"):
            pytest.skip(f"{namespace} declares no phrase padding")
        count = 24
        units = build_units(self._facts(namespace, count), dict(policy))
        surfaces = [u.get("phrase_text") or "" for u in units]
        missing = [
            f"tok{i:02d} tok{i + 1:02d}"
            for i in range(count - 1)
            if not any(f"tok{i:02d} tok{i + 1:02d}" in s for s in surfaces)
        ]
        assert not missing, f"{namespace} loses these adjacent pairs at a boundary: {missing}"
