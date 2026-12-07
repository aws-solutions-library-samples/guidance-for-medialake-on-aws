"""Tests for the shot-detection algorithm.

The constants here are MEASUREMENTS carried over from a system that ran on real
broadcast material, so the tests that pin them are pinning evidence rather than
preference — a changed number is a re-calibration, and it should have to change a test
that says so.

The behavioural tests concentrate on the four things that produce a WRONG LANE rather
than an error, because those are the expensive failures:

1. **The gap guarantee.** A lane with a hole is not a partition of the asset, and every
   consumer (dense-skip, containment) assumes it is.
2. **Peak absorption.** Without it a real cut yields a cluster of one-frame shots,
   because the frames either side of a cut are both transitional.
3. **Anomaly healing.** Without the neighbour-continuity test, every sync pop in a
   broadcast becomes two cuts and a one-frame shot.
4. **The geometry refusal.** `crop` and `squeeze` embed fine and de-calibrate every
   threshold in the module with no observable symptom. This is the only place that can
   stop it.

"""

from __future__ import annotations

import math
from itertools import pairwise

import pytest
from medialake_node_core import shots


def _unit(*components: float) -> list[float]:
    """A vector, normalised, so distances are easy to reason about by hand."""
    magnitude = math.sqrt(sum(c * c for c in components))
    return [c / magnitude for c in components]


A = _unit(1.0, 0.0, 0.0)
B = _unit(0.0, 1.0, 0.0)
C = _unit(0.0, 0.0, 1.0)
A_NUDGED = _unit(1.0, 0.02, 0.0)


class TestTheCalibratedConstants:
    """Measurements, not preferences."""

    def test_the_geometry_is_letterbox(self) -> None:
        assert shots.EMBED_GEOMETRY == "letterbox"

    def test_the_coarse_grid_is_four_fps(self) -> None:
        """The whole cost argument rests on this: 4 fps makes a two-hour programme
        ~29k embeddings rather than ~216k."""
        assert shots.COARSE_FPS == 4

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            # 0.20 is the REFERENCE's shot_boundary_threshold. It read 0.10 here until it
            # was checked against the implementation this module transcribes — and 0.10
            # put the detector at 1918 shots against the reference's 805 on a 55-minute
            # asset, at 40% precision, while finding no more real cuts.
            ("COSDIST_THRESHOLD", 0.20),
            ("SYNC_POP_THRESHOLD", 0.10),
            ("SYNC_POP_ENTROPY_MAX", 1.0),
            ("FADE_SPLIT_THRESHOLD", 0.45),
            ("DRIFT_SPLIT_THRESHOLD", 0.40),
            ("DRIFT_STRIDE_SECONDS", 1.0),
            ("DRIFT_SPLIT_MIN_DURATION_SECONDS", 60.0),
            ("DRIFT_SPLIT_MIN_SIDE_SECONDS", 2.0),
            ("MIN_SHOT_DURATION", 0.25),
            ("MAX_ADJACENT_MERGE_DURATION", 30.0),
            ("MIN_RECURRENCE_COUNT", 3),
        ],
    )
    def test_the_measured_value(self, name: str, expected: float) -> None:
        assert getattr(shots, name) == expected

    def test_the_batch_cap_fits_the_synchronous_time_budget(self) -> None:
        """NOT the route's item cap. Media embedding stays synchronous, so a call
        must finish inside API Gateway's ~29 s timeout and the calling node's Lambda
        timeout — and the route's 256 takes ~75 s of measured inference, which every
        caller abandons long before it returns.

        The failure that produced this number looked like a node timeout and named no
        batch size, so the cap is asserted here against the budget it was measured for:
        at ~0.28 s/frame, 48 frames is ~13.4 s against a ~27 s usable budget.
        """
        assert shots.MAX_EMBED_BATCH == 48
        seconds_per_frame = 0.28
        usable_budget_seconds = 27
        assert shots.MAX_EMBED_BATCH * seconds_per_frame < usable_budget_seconds / 1.8, (
            "the batch must keep roughly 2x headroom over the synchronous budget so a "
            "cold start and the model download cannot push it over"
        )

    def test_the_batch_cap_is_a_whole_number_of_inference_sub_batches(self) -> None:
        """The container runs `EMBED_SUBBATCH` frames per `session.run`; a ragged tail is
        correct but wastes a partly-filled tensor on every call."""
        assert shots.MAX_EMBED_BATCH % shots.EMBED_SUBBATCH == 0

    def test_the_shot_type_vocabulary_is_closed_and_ordered(self) -> None:
        """Mirrors the schema seeder's SHOT_TYPES; a parity test in the schema suite
        holds the two equal. The lane compiles `allowedValues` into a hard enum, so a
        fourth value here would be unwritable."""
        assert shots.SHOT_TYPES == ("content", "black", "static")


class TestCosineDistance:
    def test_identical_vectors_are_zero(self) -> None:
        assert shots.cosine_distance(A, A) == pytest.approx(0.0)

    def test_orthogonal_vectors_are_one(self) -> None:
        assert shots.cosine_distance(A, B) == pytest.approx(1.0)

    def test_opposite_vectors_are_two(self) -> None:
        assert shots.cosine_distance([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(2.0)

    def test_it_never_returns_a_negative_distance(self) -> None:
        """Floating-point error can push a similarity a hair above 1.0 for identical
        vectors, and a negative distance passes every `< threshold` test in the module
        — the right answer for the wrong reason."""
        awkward = [0.1] * 384
        assert shots.cosine_distance(awkward, awkward) >= 0.0

    def test_a_length_mismatch_is_refused(self) -> None:
        with pytest.raises(ValueError, match="equal lengths"):
            shots.cosine_distance([1.0, 0.0], [1.0, 0.0, 0.0])

    def test_a_zero_vector_is_refused_rather_than_defaulted(self) -> None:
        """A zero vector has no direction, so any distance reported is invented —
        and 0.0 would merge every frame it touches into one shot while 1.0 would cut
        at every one."""
        with pytest.raises(ValueError, match="no direction"):
            shots.cosine_distance([0.0, 0.0], A[:2])

    def test_an_empty_vector_is_refused(self) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            shots.cosine_distance([], [])


class TestMeanVector:
    def test_it_averages_element_wise(self) -> None:
        assert shots.mean_vector([[0.0, 2.0], [2.0, 0.0]]) == [1.0, 1.0]

    def test_it_does_not_normalise(self) -> None:
        """cosine_distance normalises at comparison time; normalising here would be a
        second place the magnitude is decided, and a caller storing the centroid in a
        vector index wants the value that index's metric expects."""
        assert shots.mean_vector([[3.0, 4.0]]) == [3.0, 4.0]

    def test_ragged_vectors_are_refused(self) -> None:
        """A ragged mean silently produces a vector of the SHORTEST width and
        compares wrongly against every full-width vector thereafter."""
        with pytest.raises(ValueError, match="ragged"):
            shots.mean_vector([[1.0, 2.0], [1.0]])

    def test_an_empty_set_is_refused(self) -> None:
        with pytest.raises(ValueError, match="at least one"):
            shots.mean_vector([])


class TestConsecutiveDistances:
    def test_it_returns_one_fewer_than_the_frames(self) -> None:
        """Index i is the distance ACROSS the boundary between frame i and i+1 — the
        indexing convention every function below assumes."""
        assert len(shots.consecutive_distances([A, B, C])) == 2

    def test_a_single_frame_yields_nothing(self) -> None:
        assert shots.consecutive_distances([A]) == []
        assert shots.consecutive_distances([]) == []

    def test_the_values_are_the_pairwise_distances(self) -> None:
        distances = shots.consecutive_distances([A, A, B])
        assert distances[0] == pytest.approx(0.0)
        assert distances[1] == pytest.approx(1.0)


class TestPeakAbsorption:
    def test_a_run_of_over_threshold_pairs_yields_one_boundary(self) -> None:
        """The point of the pass: a real cut raises the distance for two or three
        consecutive pairs, so taking every one produces a cluster of one-frame shots
        at every cut."""
        assert shots.absorb_peaks([0.0, 0.3, 0.9, 0.4, 0.0]) == [2]

    def test_separate_runs_yield_separate_boundaries(self) -> None:
        assert shots.absorb_peaks([0.9, 0.0, 0.0, 0.8]) == [0, 3]

    def test_nothing_over_threshold_yields_no_boundary(self) -> None:
        assert shots.absorb_peaks([0.0, 0.05, 0.09]) == []

    def test_a_run_at_the_end_is_closed(self) -> None:
        """An unterminated run is the easy off-by-one: a cut in the last pair would
        otherwise be dropped."""
        assert shots.absorb_peaks([0.0, 0.5, 0.9]) == [2]

    def test_a_tie_takes_the_earliest_peak(self) -> None:
        """Deterministic, so the same input cannot produce different shots on a
        rerun — which would surface as a lane that changed when nothing did."""
        assert shots.absorb_peaks([0.5, 0.5, 0.5]) == [0]

    def test_the_threshold_is_exclusive(self) -> None:
        """At exactly the threshold there is no boundary. Matters because a
        constant-distance sequence at 0.10 is a stable shot, not a cut per frame."""
        assert shots.absorb_peaks([0.10, 0.10]) == []


class TestZoomRegions:
    def test_it_widens_by_one_frame_either_side(self) -> None:
        """The true cut is somewhere INSIDE the coarse interval, so a region that
        stopped at the pair would exclude the frames the refined search must read."""
        assert shots.zoom_regions([0.0, 0.9, 0.0]) == [(0, 3)]

    def test_adjacent_regions_merge(self) -> None:
        """A burst is re-extracted once rather than N times with overlaps that would
        embed the same frames repeatedly."""
        assert shots.zoom_regions([0.9, 0.9, 0.0, 0.0]) == [(0, 3)]

    def test_distant_regions_stay_separate(self) -> None:
        regions = shots.zoom_regions([0.9, 0.0, 0.0, 0.0, 0.0, 0.9])
        assert len(regions) == 2

    def test_no_candidates_means_no_re_extraction(self) -> None:
        """Which is the cost saving: a static programme embeds the coarse grid only."""
        assert shots.zoom_regions([0.0, 0.01]) == []

    def test_a_region_never_starts_below_zero(self) -> None:
        assert shots.zoom_regions([0.9])[0][0] == 0


class TestShotsFromBoundaries:
    def test_the_gap_guarantee_holds_by_construction(self) -> None:
        """Shot[n+1].start_frame - shot[n].end_frame == 1."""
        built = shots.shots_from_boundaries([2, 5], 10)
        shots.assert_no_gaps(built)
        for previous, current in pairwise(built):
            assert current.start_frame - previous.end_frame == 1

    def test_it_covers_every_frame(self) -> None:
        built = shots.shots_from_boundaries([3], 8)
        assert built[0].start_frame == 0
        assert built[-1].end_frame == 7
        assert sum(s.frame_count for s in built) == 8

    def test_no_boundaries_yields_one_shot(self) -> None:
        built = shots.shots_from_boundaries([], 5)
        assert len(built) == 1
        assert (built[0].start_frame, built[0].end_frame) == (0, 4)

    def test_a_frame_offset_shifts_every_shot(self) -> None:
        built = shots.shots_from_boundaries([1], 4, frame_offset=100)
        assert (built[0].start_frame, built[-1].end_frame) == (100, 103)

    def test_duplicate_boundaries_do_not_create_empty_shots(self) -> None:
        built = shots.shots_from_boundaries([2, 2], 6)
        assert len(built) == 2
        shots.assert_no_gaps(built)

    def test_a_boundary_at_the_last_frame_is_refused(self) -> None:
        """It would produce a zero-length final shot, which every consumer reads as
        a gap."""
        with pytest.raises(ValueError, match="outside the sequence"):
            shots.shots_from_boundaries([4], 5)

    def test_a_negative_boundary_is_refused(self) -> None:
        with pytest.raises(ValueError, match="outside the sequence"):
            shots.shots_from_boundaries([-1], 5)

    def test_a_zero_frame_sequence_is_refused(self) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            shots.shots_from_boundaries([], 0)

    def test_indices_are_sequential_from_zero(self) -> None:
        built = shots.shots_from_boundaries([1, 3], 6)
        assert [s.index for s in built] == [0, 1, 2]


class TestAssertNoGaps:
    def test_a_gap_is_reported_with_both_shots(self) -> None:
        bad = [shots.Shot(0, 0, 4), shots.Shot(1, 10, 14)]
        with pytest.raises(ValueError, match="delta 6"):
            shots.assert_no_gaps(bad)

    def test_an_overlap_is_reported(self) -> None:
        bad = [shots.Shot(0, 0, 4), shots.Shot(1, 3, 8)]
        with pytest.raises(ValueError, match="expected 1"):
            shots.assert_no_gaps(bad)

    def test_an_inverted_shot_is_reported(self) -> None:
        with pytest.raises(ValueError, match="inverted"):
            shots.assert_no_gaps([shots.Shot(0, 9, 4)])

    def test_it_raises_rather_than_repairing(self) -> None:
        """A gap means one of the passes has a bug; quietly closing it would hide
        that while writing a lane whose boundaries nobody derived."""
        bad = [shots.Shot(0, 0, 1), shots.Shot(1, 5, 6)]
        with pytest.raises(ValueError):
            shots.assert_no_gaps(bad)
        assert bad[1].start_frame == 5, "must not mutate"

    def test_a_single_shot_is_always_valid(self) -> None:
        shots.assert_no_gaps([shots.Shot(0, 0, 100)])

    def test_the_error_explains_why_a_gap_matters(self) -> None:
        bad = [shots.Shot(0, 0, 1), shots.Shot(1, 5, 6)]
        with pytest.raises(ValueError, match="partition of the asset"):
            shots.assert_no_gaps(bad)


class TestShotGeometry:
    def test_the_frame_count_is_inclusive(self) -> None:
        assert shots.Shot(0, 10, 19).frame_count == 10

    def test_duration_uses_the_frame_count(self) -> None:
        assert shots.Shot(0, 0, 9).duration_seconds(10.0) == pytest.approx(1.0)

    def test_a_zero_rate_is_refused(self) -> None:
        """It would make every shot infinitely long and pass every minimum-duration
        test."""
        with pytest.raises(ValueError, match="fps must be positive"):
            shots.Shot(0, 0, 9).duration_seconds(0)


class TestAnomalyHealing:
    def test_a_single_odd_frame_between_similar_neighbours_is_healed(self) -> None:
        """The sync-pop shape: stable, one wild frame, stable. Two large crossings
        with small distances beyond them on both sides."""
        distances = [0.01, 0.9, 0.9, 0.01]
        drops, anomalies = shots.heal_anomalies(distances)
        assert drops == [1, 2]
        assert [a.frame for a in anomalies] == [2]

    def test_a_genuine_cut_is_not_healed(self) -> None:
        """One large crossing with stable material either side is a CUT, and healing
        it would erase a real boundary."""
        drops, anomalies = shots.heal_anomalies([0.01, 0.9, 0.01, 0.01])
        assert drops == []
        assert anomalies == []

    def test_it_will_not_heal_at_a_sequence_edge(self) -> None:
        """Conservative on purpose: healing removes two boundaries, and at the very
        start of an asset a real opening slate would be silently absorbed."""
        drops, _ = shots.heal_anomalies([0.9, 0.9, 0.01])
        assert drops == []

    def test_a_monochrome_frame_is_a_sync_pop(self) -> None:
        _drops, anomalies = shots.heal_anomalies(
            [0.01, 0.9, 0.9, 0.01], luma_entropy=[5.0, 5.0, 0.2, 5.0, 5.0]
        )
        assert [a.kind for a in anomalies] == ["sync_pop"]

    def test_a_bright_busy_frame_is_a_flash_frame(self) -> None:
        """Entropy, not brightness — a brightness test would call a white flash a
        sync pop."""
        _drops, anomalies = shots.heal_anomalies(
            [0.01, 0.9, 0.9, 0.01], luma_entropy=[5.0, 5.0, 6.0, 5.0, 5.0]
        )
        assert [a.kind for a in anomalies] == ["flash_frame"]

    def test_without_entropy_everything_is_a_flash_frame(self) -> None:
        """The honest default: `sync_pop` asserts the frame is monochrome-solid, and
        a caller with no entropy has not measured that."""
        _drops, anomalies = shots.heal_anomalies([0.01, 0.9, 0.9, 0.01])
        assert [a.kind for a in anomalies] == ["flash_frame"]

    def test_it_does_not_mutate_the_input(self) -> None:
        distances = [0.01, 0.9, 0.9, 0.01]
        original = list(distances)
        shots.heal_anomalies(distances)
        assert distances == original

    def test_the_drops_are_the_boundaries_to_remove(self) -> None:
        """Returned rather than applied, so the decision and its evidence stay
        separable — a node records the anomaly even though the boundary is gone."""
        distances = [0.01, 0.9, 0.9, 0.01]
        drops, _ = shots.heal_anomalies(distances)
        boundaries = shots.absorb_peaks(distances)
        assert [b for b in boundaries if b not in drops] == []


class TestClassification:
    def test_a_dark_flat_shot_is_black(self) -> None:
        assert shots.classify_shot(mean_luma=2.0, max_luma=6.0) == "black"

    def test_black_is_tested_before_static(self) -> None:
        """A black run is also perfectly static, and calling it static would lose the
        one fact a consumer can act on unconditionally: there is nothing to look at,
        so dense-skip can skip it outright."""
        assert shots.classify_shot(mean_luma=1.0, max_luma=2.0, internal_distance=0.0) == "black"

    def test_a_night_exterior_with_a_highlight_is_not_black(self) -> None:
        """Mean alone would classify it as black. The peak is what distinguishes a
        dark shot from an empty one."""
        assert shots.classify_shot(mean_luma=8.0, max_luma=200.0) == "content"

    def test_a_still_frame_is_static(self) -> None:
        """SMPTE bars, slates, freeze frames, title cards."""
        assert (
            shots.classify_shot(mean_luma=120.0, max_luma=255.0, internal_distance=0.0) == "static"
        )

    def test_a_moving_shot_is_content(self) -> None:
        assert (
            shots.classify_shot(mean_luma=120.0, max_luma=255.0, internal_distance=0.4) == "content"
        )

    def test_unmeasured_falls_to_content(self) -> None:
        """The safe direction: `content` gets the most attention downstream, so an
        unmeasured shot is examined rather than skipped. Falling to `black` would
        silently drop material."""
        assert shots.classify_shot() == "content"

    def test_every_result_is_in_the_lane_vocabulary(self) -> None:
        for kwargs in (
            {},
            {"mean_luma": 1.0, "max_luma": 1.0},
            {"mean_luma": 120.0, "max_luma": 255.0, "internal_distance": 0.0},
        ):
            assert shots.classify_shot(**kwargs) in shots.SHOT_TYPES


class TestReconcile:
    FPS = 10.0

    def test_a_short_shot_is_merged_away(self) -> None:
        built = [shots.Shot(0, 0, 19), shots.Shot(1, 20, 20), shots.Shot(2, 21, 40)]
        result = shots.reconcile_shots(built, fps=self.FPS)
        assert len(result) == 2
        shots.assert_no_gaps(result)

    def test_the_result_still_covers_every_frame(self) -> None:
        built = [shots.Shot(0, 0, 19), shots.Shot(1, 20, 20), shots.Shot(2, 21, 40)]
        result = shots.reconcile_shots(built, fps=self.FPS)
        assert result[0].start_frame == 0
        assert result[-1].end_frame == 40

    def test_long_enough_shots_are_left_alone(self) -> None:
        built = [shots.Shot(0, 0, 19), shots.Shot(1, 20, 39)]
        assert len(shots.reconcile_shots(built, fps=self.FPS)) == 2

    def test_the_runaway_guard_keeps_a_short_shot_rather_than_merging(self) -> None:
        """A chain of short shots across a commercial break would otherwise merge
        transitively into one arbitrarily long shot spanning unrelated content. A
        slightly-too-short shot is a much smaller lie than a 20-minute one."""
        built = [shots.Shot(0, 0, 400), shots.Shot(1, 401, 401), shots.Shot(2, 402, 802)]
        result = shots.reconcile_shots(built, fps=self.FPS, max_merge_duration=5.0)
        assert len(result) == 3

    def test_the_merge_prefers_the_more_similar_neighbour(self) -> None:
        # Short shot spans frame 20. Crossing before it (index 19) is large, after it
        # (index 20) is small — so it belongs with what follows.
        distances = [0.0] * 40
        distances[19] = 0.9
        distances[20] = 0.01
        built = [shots.Shot(0, 0, 19), shots.Shot(1, 20, 20), shots.Shot(2, 21, 40)]
        result = shots.reconcile_shots(built, fps=self.FPS, distances=distances)
        assert result[0].end_frame == 19
        assert result[1].start_frame == 20

    def test_without_distances_it_merges_backwards_deterministically(self) -> None:
        """An arrival-order tie-break would make the same asset produce different
        lanes on a rerun."""
        built = [shots.Shot(0, 0, 19), shots.Shot(1, 20, 20), shots.Shot(2, 21, 40)]
        first = shots.reconcile_shots(built, fps=self.FPS)
        second = shots.reconcile_shots(built, fps=self.FPS)
        assert [(s.start_frame, s.end_frame) for s in first] == [
            (s.start_frame, s.end_frame) for s in second
        ]

    def test_anomaly_flags_survive_a_merge(self) -> None:
        """A sync pop merged into its neighbour is still a fact about that stretch of
        timeline; dropping it would lose the one observation healing exists to
        record."""
        built = [
            shots.Shot(0, 0, 19),
            shots.Shot(1, 20, 20, sync_pop=True),
            shots.Shot(2, 21, 40),
        ]
        result = shots.reconcile_shots(built, fps=self.FPS)
        assert any(s.sync_pop for s in result)

    def test_a_merged_black_flash_does_not_make_its_host_black(self) -> None:
        built = [
            shots.Shot(0, 0, 19, shot_type="content"),
            shots.Shot(1, 20, 20, shot_type="black"),
            shots.Shot(2, 21, 40, shot_type="content"),
        ]
        result = shots.reconcile_shots(built, fps=self.FPS)
        assert all(s.shot_type == "content" for s in result)

    def test_it_does_not_mutate_the_input(self) -> None:
        built = [shots.Shot(0, 0, 19), shots.Shot(1, 20, 20), shots.Shot(2, 21, 40)]
        shots.reconcile_shots(built, fps=self.FPS)
        assert len(built) == 3
        assert built[1].end_frame == 20

    def test_indices_are_renumbered(self) -> None:
        built = [shots.Shot(0, 0, 19), shots.Shot(1, 20, 20), shots.Shot(2, 21, 40)]
        result = shots.reconcile_shots(built, fps=self.FPS)
        assert [s.index for s in result] == list(range(len(result)))

    def test_a_single_short_shot_survives_alone(self) -> None:
        """There is nothing to merge into, and an empty lane is worse than a short
        one."""
        result = shots.reconcile_shots([shots.Shot(0, 0, 1)], fps=self.FPS)
        assert len(result) == 1

    def test_an_empty_list_is_empty(self) -> None:
        assert shots.reconcile_shots([], fps=self.FPS) == []

    def test_a_zero_rate_is_refused(self) -> None:
        with pytest.raises(ValueError, match="fps must be positive"):
            shots.reconcile_shots([shots.Shot(0, 0, 9)], fps=0)


def _unit(degrees: float) -> list[float]:
    return [math.cos(math.radians(degrees)), math.sin(math.radians(degrees))]


def _dissolve(count: int, *, at: int, span: int = 4) -> list[list[float]]:
    """One gradual transition inside an otherwise static sequence.

    Static at direction A, rotates 90 degrees over ``span`` frames starting at ``at``,
    static at B afterwards. With ``span`` equal to one second's worth of frames this is
    the dissolve the pass exists for: each adjacent step is 22.5 degrees (cosine distance
    ~0.076, under :data:`COSDIST_THRESHOLD`) so peak absorption cannot see it, while the
    frame one second later is 90 degrees away (distance 1.0).
    """
    out = []
    for i in range(count):
        if i <= at:
            out.append(_unit(0.0))
        elif i < at + span:
            out.append(_unit(90.0 * (i - at) / span))
        else:
            out.append(_unit(90.0))
    return out


def _flicker(count: int, *, degrees: float = 30.0) -> list[list[float]]:
    """Motion that RETURNS: alternating between two nearby directions.

    The case the old implementation could not express. Summing adjacent distances over a
    one-second window gives 4 x (1 - cos 30) = 0.54, over the drift threshold — while the
    frame a second later is in the SAME direction, distance 0. Handheld camera shake and
    a pan that comes back both look like this.
    """
    return [_unit(0.0 if i % 2 == 0 else degrees) for i in range(count)]


class TestDriftAndFadeSplits:
    """The drift pass is a RESCUE for false merges, not a splitter.

    It used to sum adjacent distances over non-overlapping one-second windows and emit a
    boundary at every window end above the threshold, with no duration gate. On a
    55-minute asset that fired 1,053 times — 809 of them where no peak had proposed a
    boundary — and the visible signature was runs of consecutive one-second shots where
    the reference reports one shot. The tests below pin the three properties that stop
    that: the duration gate, one split per segment, and drift measured ACROSS a stride
    rather than accumulated along it.
    """

    def test_gradual_drift_in_a_long_shot_is_found(self) -> None:
        """The dissolve case, and the reason the pass exists: no step is large, so a
        frame-to-frame detector cannot see it by construction."""
        emb = _dissolve(400, at=200)  # 100 s at 4 fps, well past the 60 s gate
        assert shots.absorb_peaks(shots.consecutive_distances(emb)) == []
        splits = shots.find_drift_splits(emb, fps=4.0)
        assert splits != []
        # Placed at the sharpest step inside the transition, not at a window edge.
        assert min(abs(s - 200) for s in splits) <= 4

    def test_a_short_shot_is_never_a_candidate(self) -> None:
        """The gate that turns this from a splitter into a rescue. The same transition in
        a 30-second shot is a camera move, and splitting it is what over-segments."""
        emb = _dissolve(120, at=60)  # 30 s at 4 fps
        assert shots.find_drift_splits(emb, fps=4.0) == []

    def test_motion_that_returns_is_not_drift(self) -> None:
        """What the old implementation could not express, stated as arithmetic.

        Summing adjacent steps measures MOTION: shake or a pan that comes back
        accumulates a large total across frames whose first and last are identical. One
        distance ACROSS the stride is ~0 for exactly that case.
        """
        emb = _flicker(400)
        distances = shots.consecutive_distances(emb)
        # The old quantity crosses the threshold on every single window...
        assert sum(distances[0:4]) > shots.DRIFT_SPLIT_THRESHOLD
        # ...and no adjacent step is a cut, so this was 100 invented boundaries.
        assert shots.absorb_peaks(distances) == []
        # The reference quantity does not cross at all.
        assert shots.find_drift_splits(emb, fps=4.0) == []

    def test_a_stable_shot_has_no_drift_split(self) -> None:
        assert shots.find_drift_splits([[1.0, 0.0]] * 400, fps=4.0) == []

    def test_one_split_per_transition_not_one_per_window(self) -> None:
        """A single gradual transition yields a single cut. The old pass turned a
        continuous region into a chain, one boundary per second."""
        emb = _dissolve(400, at=200)
        splits = shots.find_drift_splits(emb, fps=4.0)
        assert len(splits) == len(set(splits))
        assert splits == sorted(splits)
        assert len(splits) == 1

    def test_it_only_splits_inside_the_segments_it_is_given(self) -> None:
        """Without the established boundaries it would measure drift ACROSS real cuts and
        propose every one of them again."""
        emb = _dissolve(200, at=100) + _dissolve(200, at=100)
        splits = shots.find_drift_splits(emb, fps=4.0, boundaries=[199])
        # Each half is 50 s, under the gate, so a correctly-scoped pass finds nothing.
        assert splits == []
        # Unscoped, the same sequence is one 100 s segment and it does split.
        assert shots.find_drift_splits(emb, fps=4.0) != []

    def test_a_split_leaves_both_sides_longer_than_the_side_guard(self) -> None:
        emb = _dissolve(400, at=200)
        for index in shots.find_drift_splits(emb, fps=4.0):
            assert (index + 1) / 4.0 >= shots.DRIFT_SPLIT_MIN_SIDE_SECONDS
            assert (len(emb) - 1 - index) / 4.0 >= shots.DRIFT_SPLIT_MIN_SIDE_SECONDS

    def test_a_zero_rate_is_refused(self) -> None:
        with pytest.raises(ValueError, match="fps must be positive"):
            shots.find_drift_splits([[1.0, 0.0], [0.0, 1.0]], fps=0)

    def test_a_caller_passing_distances_keeps_the_old_behaviour(self) -> None:
        """shot-detect 1.0.0 passes distances, and this layer ships to every node at
        once, so that call must still answer as it did: windowed sums, a split at the end
        of every window over the threshold. Raising here made 1.0.0 fail on every
        invocation after a layer rebuild.

        At 4 fps the window is 4 distances: 4 x 0.09 = 0.36 stays under 0.40, and a
        window holding one 0.2 step reaches 0.47 and splits at its last index."""
        assert shots.find_drift_splits([0.09] * 40, fps=4.0) == []
        distances = [0.09] * 8 + [0.2, 0.09, 0.09, 0.09] + [0.09] * 4
        assert shots.find_drift_splits(distances, fps=4.0) == [11]

    def test_the_old_signature_matches_the_pre_port_function(self) -> None:
        """Byte-for-byte against the implementation it preserves, over sequences long
        enough to have a ragged last window."""
        import random

        def pre_port(distances, *, fps, stride_seconds=1.0, threshold=0.40):
            window = max(1, round(stride_seconds * fps))
            out, start = [], 0
            while start < len(distances):
                stop = min(start + window, len(distances))
                if sum(distances[start:stop]) > threshold:
                    out.append(stop - 1)
                start = stop
            return out

        rng = random.Random(4)
        for length in (1, 3, 17, 101):
            distances = [rng.uniform(0.0, 0.3) for _ in range(length)]
            for fps in (1.0, 4.0, 6.0):
                assert shots.find_drift_splits(distances, fps=fps) == pre_port(
                    distances, fps=fps
                ), (length, fps)

    def test_a_hard_fade_is_a_split(self) -> None:
        assert shots.find_fade_splits([0.0, 0.5, 0.0]) == [1]

    def test_every_over_fade_pair_is_its_own_split(self) -> None:
        """NOT absorbed into a run: the frames through a fade are all mutually
        distant, so peak absorption would collapse a two-second fade to one boundary
        in its middle."""
        assert shots.find_fade_splits([0.5, 0.6, 0.7]) == [0, 1, 2]

    def test_an_ordinary_cut_is_not_a_fade(self) -> None:
        assert shots.find_fade_splits([0.2]) == []


class TestRecurrenceGrouping:
    def _shot(self, index: int, centroid: list[float]) -> shots.Shot:
        return shots.Shot(index, index * 10, index * 10 + 9, centroid=centroid)

    def test_three_similar_shots_form_a_group(self) -> None:
        built = [self._shot(i, A if i % 2 == 0 else B) for i in range(6)]
        groups = shots.group_recurrences(built)
        assert len({groups[i] for i in (0, 2, 4)}) == 1

    def test_two_similar_shots_form_no_group(self) -> None:
        """Two is a coincidence; three is the anchor desk."""
        built = [self._shot(0, A), self._shot(1, B), self._shot(2, A)]
        assert shots.group_recurrences(built) == {}

    def test_an_ungrouped_shot_is_absent_not_none(self) -> None:
        """So a caller writing the lane omits the field rather than writing an empty
        value into a filterable column."""
        built = [self._shot(i, A) for i in range(3)] + [self._shot(3, B)]
        groups = shots.group_recurrences(built)
        assert 3 not in groups

    def test_a_shot_with_no_centroid_is_skipped(self) -> None:
        built = [self._shot(i, A) for i in range(3)] + [shots.Shot(3, 30, 39)]
        groups = shots.group_recurrences(built)
        assert 3 not in groups
        assert len(groups) == 3

    def test_nudged_vectors_group_together(self) -> None:
        """The framing returns; it is never pixel-identical."""
        built = [self._shot(0, A), self._shot(1, A_NUDGED), self._shot(2, A)]
        assert len(shots.group_recurrences(built)) == 3

    def test_group_ids_are_stable_and_readable(self) -> None:
        built = [self._shot(i, A) for i in range(3)]
        assert set(shots.group_recurrences(built).values()) == {"rg001"}

    def test_it_does_not_mutate_the_shots(self) -> None:
        built = [self._shot(i, A) for i in range(3)]
        shots.group_recurrences(built)
        assert all(s.recurrence_group is None for s in built)

    def test_single_link_grouping_does_not_chain_two_groups_together(self) -> None:
        """Full agglomerative clustering would let two groups merge through
        marginally-similar intermediates — on a programme with a gradual lighting
        change that folds the anchor desk and the studio wide into one group."""
        built = [self._shot(i, A) for i in range(3)] + [self._shot(i, B) for i in range(3, 6)]
        groups = shots.group_recurrences(built)
        assert len(set(groups.values())) == 2


class TestPlanning:
    def test_batches_respect_the_cap(self) -> None:
        """Expressed in terms of the constant rather than literals: the cap is a measured
        time budget (see `test_the_batch_cap_fits_the_synchronous_time_budget`) and will
        move again when the inference function's throughput does."""
        cap = shots.MAX_EMBED_BATCH
        total = cap * 2 + cap // 2
        batches = shots.plan_embed_batches([f"f{i}" for i in range(total)])
        assert [len(b) for b in batches] == [cap, cap, cap // 2]

    def test_batches_are_contiguous_and_in_order(self) -> None:
        """The consecutive-pair convention only holds if frames arrive in sequence."""
        frames = [f"f{i}" for i in range(300)]
        assert [f for batch in shots.plan_embed_batches(frames) for f in batch] == frames

    def test_an_empty_frame_list_yields_no_batches(self) -> None:
        assert shots.plan_embed_batches([]) == []

    def test_a_zero_cap_is_refused(self) -> None:
        """It would loop forever producing empty batches rather than failing."""
        with pytest.raises(ValueError, match="max_batch must be positive"):
            shots.plan_embed_batches(["f0"], max_batch=0)

    def test_the_coarse_stride_samples_about_four_per_second(self) -> None:
        assert shots.coarse_frame_stride(24.0) == 6
        assert shots.coarse_frame_stride(30.0) == 8
        assert shots.coarse_frame_stride(29.97) == 7

    def test_a_source_slower_than_the_coarse_grid_is_sampled_at_its_own_rate(self) -> None:
        """A fractional stride would either duplicate frames or skip backwards."""
        assert shots.coarse_frame_stride(1.0) == 1

    def test_a_zero_source_rate_is_refused(self) -> None:
        with pytest.raises(ValueError, match="source_fps must be positive"):
            shots.coarse_frame_stride(0)


class TestTheGeometryRefusal:
    """The only place that can stop a silent de-calibration."""

    def test_the_calibrated_geometry_is_returned(self) -> None:
        assert shots.embed_request_options() == {"geometry": "letterbox"}

    @pytest.mark.parametrize("geometry", ["crop", "squeeze", "stretch", ""])
    def test_any_other_geometry_is_refused(self, geometry: str) -> None:
        """The Models Service ACCEPTS crop and squeeze — it warns and proceeds,
        because a caller may be embedding for something other than shot comparison.
        So the refusal has to live here."""
        with pytest.raises(ValueError, match="requires geometry"):
            shots.embed_request_options(geometry=geometry)

    def test_the_refusal_explains_that_there_is_no_symptom(self) -> None:
        """Which is the whole reason it is refused rather than warned about."""
        with pytest.raises(ValueError, match="no observable symptom"):
            shots.embed_request_options(geometry="crop")


class TestEndToEndOnASyntheticSequence:
    def test_a_three_shot_sequence_detects_two_boundaries(self) -> None:
        embeddings = [A] * 5 + [B] * 5 + [C] * 5
        distances = shots.consecutive_distances(embeddings)
        boundaries = shots.absorb_peaks(distances)
        built = shots.shots_from_boundaries(boundaries, len(embeddings))
        assert len(built) == 3
        shots.assert_no_gaps(built)
        assert [(s.start_frame, s.end_frame) for s in built] == [(0, 4), (5, 9), (10, 14)]

    def test_a_static_sequence_is_one_shot(self) -> None:
        embeddings = [A] * 20
        built = shots.shots_from_boundaries(
            shots.absorb_peaks(shots.consecutive_distances(embeddings)), len(embeddings)
        )
        assert len(built) == 1

    def test_centroids_are_computable_per_shot_and_group(self) -> None:
        embeddings = [A] * 4 + [B] * 4 + [A] * 4 + [B] * 4 + [A] * 4
        distances = shots.consecutive_distances(embeddings)
        built = shots.shots_from_boundaries(shots.absorb_peaks(distances), len(embeddings))
        for shot in built:
            shot.centroid = shots.mean_vector(embeddings[shot.start_frame : shot.end_frame + 1])
        groups = shots.group_recurrences(built)
        # Three A-shots recur; the two B-shots do not reach MIN_RECURRENCE_COUNT.
        assert len(groups) == 3

    def test_a_sync_pop_does_not_become_a_one_frame_shot(self) -> None:
        """The failure the healing pass exists to prevent, end to end.

        Worth being precise about what each pass contributes, because they overlap and
        it is easy to credit the wrong one. Peak absorption ALREADY prevents the
        one-frame shot: the two large crossings either side of the odd frame form a
        single run, and a run collapses to one boundary. What absorption cannot do is
        notice the boundary should not exist at all — it leaves ONE spurious cut, placed
        at the anomaly, splitting a continuous shot in two. Healing is what removes it.
        """
        embeddings = [A] * 5 + [C] + [A] * 5
        distances = shots.consecutive_distances(embeddings)
        boundaries = shots.absorb_peaks(distances)
        # Absorption's contribution: one boundary, not two — so no one-frame shot.
        assert boundaries == [4]
        unhealed = shots.shots_from_boundaries(boundaries, len(embeddings))
        assert len(unhealed) == 2, "absorption alone still splits a continuous shot"

        # Healing's contribution: the spurious boundary goes, and the anomaly is
        # recorded rather than discarded.
        drops, anomalies = shots.heal_anomalies(distances)
        healed = [b for b in boundaries if b not in drops]
        built = shots.shots_from_boundaries(healed, len(embeddings))
        assert len(built) == 1
        assert [a.frame for a in anomalies] == [5]


class TestTheShotTypeVocabularyMatchesTheLane:
    """The one duplicated fact in this module, pinned.

    A Lambda cannot import ``backend/src/schema``, so the lane's closed vocabulary is
    spelled twice: once in the type seeder that publishes the schema, once here for the
    nodes that write rows against it. The alternative — an open string on the node side —
    is worse, because the lane compiles ``allowedValues`` into a hard ``enum`` and a
    value the seeder does not know is *unwritable*: the row is rejected rather than
    stored slightly wrong.

    So the duplication is forced, and this test is what makes it safe. It reads the
    seeder by PATH rather than importing the package, because the seeder module pulls in
    the schema domain layer and this suite has none of it.
    """

    @staticmethod
    def _seeder_shot_types() -> tuple[str, ...]:
        import json
        from pathlib import Path

        # The schema catalog is data: the ``shotType`` field's values are the lane's copy.
        manifest = (
            Path(__file__).resolve().parents[3]
            / "backend"
            / "src"
            / "schema"
            / "domain"
            / "catalog"
            / "fields.json"
        )
        for field in json.loads(manifest.read_text(encoding="utf-8"))["fields"]:
            if field["name"] == "shotType":
                return tuple(field["allowed_values"])
        raise AssertionError(
            "shotType not found in the schema catalog. If it moved, this parity "
            "test must follow it — the node side and the lane side cannot be allowed to "
            "drift, because a value the seeder does not know is unwritable."
        )

    def test_the_two_copies_are_identical(self) -> None:
        assert shots.SHOT_TYPES == self._seeder_shot_types()

    def test_the_order_matches_too(self) -> None:
        """Order is not semantically load-bearing, but an equal-as-sets assertion
        would let the two drift into different orders and hide a real edit behind a
        passing test."""
        assert list(shots.SHOT_TYPES) == list(self._seeder_shot_types())

    def test_every_named_constant_is_in_the_tuple(self) -> None:
        for value in (shots.SHOT_TYPE_CONTENT, shots.SHOT_TYPE_BLACK, shots.SHOT_TYPE_STATIC):
            assert value in shots.SHOT_TYPES
