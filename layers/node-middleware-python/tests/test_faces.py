"""Unit tests for :mod:`node_middleware.faces`.

Two kinds of test here, and the second kind is the important one.

**Behaviour** — grid packing and un-mapping, cut detection, track assembly, the
two-tier cluster merge, the celebrity plurality vote, and match routing.

**Invariants that encode a decision somebody could plausibly reverse.** Each of these
exists because reversing it silently produces a wrong answer rather than an error:

* Quality ranking has **no absolute floor**. The fairness measurement on a two-hour broadcast
  (7,327 faces) found the sharpness floor rejected 86.8% of faces and the brightness
  ceiling rejected 98-100% of the lightest-lit people's faces while passing 89% of a
  dark-skinned anchor's. A test asserts a very dark and a very bright face both still
  rank, because "returns nothing for this person" is what the bias looked like.
* A **cut terminates a track**. Without it two people standing in the same part of
  frame across a shot change become one track, then one identity.
* ``MIN_APPEARANCES`` counts **tracks, not frames** — otherwise one continuous shot
  mints an identity.
* ``review_mode: off`` folds the review band into **evidence**, never into acceptance.
  Turning reviews off must not promote matches that needed one.
* A negative constraint collapses **every** outcome to evidence.
* Grid boxes are attributed by **centre**, so a face straddling a boundary is not
  credited to the neighbouring frame (a crop of a different second of video).

"""

from __future__ import annotations

from typing import ClassVar

import pytest
from node_middleware.faces import (
    COHESION_ORDER_OBSERVED,
    COHESION_ORDER_SHARED_NEIGHBOURS,
    COHESION_ORDERS,
    CROP_SECONDARY_FACE_AREA_RATIO,
    GRID_MAX_CELLS,
    IDENTITY_AUTO_ACCEPT,
    IDENTITY_AUTO_ACCEPT_FLOOR,
    IDENTITY_REVIEW_FLOOR,
    MIN_APPEARANCES,
    NAME_VOTE_INSTANT_SCORE,
    NAME_VOTE_MIN_DATAPOINTS,
    NAME_VOTE_MIN_SCORE,
    POSE_MAX_ABS_PITCH,
    POSE_MAX_ABS_YAW,
    REVIEW_MODE_CONFIDENCE,
    REVIEW_MODE_OFF,
    REVIEW_MODE_REQUIRED,
    ROUTE_ACCEPT,
    ROUTE_EVIDENCE,
    ROUTE_REVIEW,
    SANDBOX_MERGE_COHESION,
    SANDBOX_MERGE_SIMILARITY,
    SANDBOX_SEARCH_THRESHOLD,
    SANDBOX_WEAK_CORROBORATION,
    SEARCH_BY_IMAGE_THRESHOLD,
    BoundingBox,
    Detection,
    Track,
    assemble_tracks,
    build_grid_plan,
    celebrity_mint_key,
    celebrity_vote,
    cell_for_canvas_box,
    cluster_best_frames,
    cluster_is_recurring,
    detect_cuts,
    hamming_distance,
    merge_clusters,
    mint_key,
    plan_probe_windows,
    pose_within_gate,
    rank_faces_by_quality,
    route_collection_match,
    should_skip_dense_frames,
    unmap_grid_box,
)


def _box(left=0.1, top=0.1, width=0.2, height=0.2) -> BoundingBox:
    return BoundingBox(left=left, top=top, width=width, height=height)


def _det(frame, *, left=0.1, top=0.1, size=0.2, **kw) -> Detection:
    return Detection(
        frame_index=frame,
        box=BoundingBox(left=left, top=top, width=size, height=size),
        confidence=kw.get("confidence", 99.0),
        yaw=kw.get("yaw", 0.0),
        pitch=kw.get("pitch", 0.0),
        sharpness=kw.get("sharpness", 50.0),
        brightness=kw.get("brightness", 50.0),
    )


# ---------------------------------------------------------------------------
# Carried-over measurements
# ---------------------------------------------------------------------------


class TestConstants:
    def test_the_carried_over_values_are_unchanged(self):
        """These are measurements from a system that ran on real broadcast content,
        not preferences. A drift here changes recall or cost on every asset."""
        assert MIN_APPEARANCES == 3
        assert SEARCH_BY_IMAGE_THRESHOLD == 80.0
        assert SANDBOX_SEARCH_THRESHOLD == 75.0
        assert SANDBOX_MERGE_SIMILARITY == 90.0
        assert SANDBOX_WEAK_CORROBORATION == 2
        assert NAME_VOTE_MIN_DATAPOINTS == 10
        assert NAME_VOTE_MIN_SCORE == 90.0
        assert NAME_VOTE_INSTANT_SCORE == 95.0
        assert POSE_MAX_ABS_YAW == 20.0
        assert POSE_MAX_ABS_PITCH == 20.0

    def test_the_split_threshold_keeps_the_measured_value_for_review(self):
        """85.0 was measured as "is this match worth looking at" and is retained for
        exactly that. It was NEVER measured as "safe to act on unattended"."""
        assert IDENTITY_REVIEW_FLOOR == 85.0

    def test_unattended_acceptance_is_a_new_higher_bar(self):
        assert IDENTITY_AUTO_ACCEPT == 99.0
        assert IDENTITY_AUTO_ACCEPT > IDENTITY_REVIEW_FLOOR
        assert IDENTITY_AUTO_ACCEPT_FLOOR == 95.0

    def test_the_bands_are_ordered_and_non_overlapping(self):
        assert SEARCH_BY_IMAGE_THRESHOLD < IDENTITY_REVIEW_FLOOR < IDENTITY_AUTO_ACCEPT

    def test_rekognition_bounds_are_recorded(self):
        assert GRID_MAX_CELLS == 30
        assert CROP_SECONDARY_FACE_AREA_RATIO == 0.3


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


class TestBoundingBox:
    def test_iou_of_identical_boxes_is_one(self):
        assert _box().intersection_over_union(_box()) == pytest.approx(1.0)

    def test_disjoint_boxes_score_zero_not_negative(self):
        """Zero rather than a negative number so a caller can compare against a
        threshold without a sign check."""
        assert _box(left=0.0).intersection_over_union(_box(left=0.8)) == 0.0

    def test_partial_overlap(self):
        first = BoundingBox(0.0, 0.0, 0.2, 0.2)
        second = BoundingBox(0.1, 0.0, 0.2, 0.2)
        assert first.intersection_over_union(second) == pytest.approx(1 / 3)

    def test_round_trips_through_the_rekognition_shape(self):
        box = _box()
        assert BoundingBox.from_rekognition(box.to_rekognition()) == box

    def test_a_degenerate_box_has_no_area(self):
        assert BoundingBox(0.1, 0.1, 0.0, 0.5).area == 0.0


class TestGridPacking:
    def test_packs_frames_into_the_squarest_shape(self):
        """Squarest rather than widest: cells keep an aspect ratio closer to the source
        frame, so a face occupies more of its cell and Rekognition sees more of it."""
        plan = build_grid_plan(list(range(9)))
        assert (plan.columns, plan.rows) == (3, 3)

    def test_cells_tile_without_overlap(self):
        plan = build_grid_plan(list(range(6)))
        seen = {(cell.x, cell.y) for cell in plan.cells}
        assert len(seen) == 6
        for cell in plan.cells:
            assert cell.x + cell.width <= plan.canvas_width
            assert cell.y + cell.height <= plan.canvas_height

    def test_the_full_grid_bound_fits_a_1080p_canvas(self):
        """The 6x5 grid at 320x216. The bound exists because DetectFaces returns at
        most the 100 largest faces per image."""
        plan = build_grid_plan(list(range(GRID_MAX_CELLS)))
        assert plan.frame_count == GRID_MAX_CELLS
        assert plan.columns * plan.rows <= GRID_MAX_CELLS

    def test_more_frames_than_cells_is_an_error_not_a_truncation(self):
        """Dropping frames would read downstream as "no faces in those seconds" rather
        than as an error."""
        with pytest.raises(ValueError, match="split the window"):
            build_grid_plan(list(range(GRID_MAX_CELLS + 1)))

    def test_an_empty_plan_is_refused(self):
        with pytest.raises(ValueError, match="at least one frame"):
            build_grid_plan([])

    def test_a_non_positive_canvas_is_refused(self):
        with pytest.raises(ValueError, match="positive canvas"):
            build_grid_plan([0], canvas_width=0)

    def test_frame_indices_are_preserved_in_order(self):
        plan = build_grid_plan([7, 11, 13])
        assert [cell.frame_index for cell in plan.cells] == [7, 11, 13]


class TestGridUnmapping:
    def test_a_box_maps_back_onto_its_source_frame(self):
        """Without this every detection carries canvas coordinates, and a crop cut from
        them is of whichever frame occupied that region — a different person."""
        plan = build_grid_plan([0, 1, 2, 3])
        cell = plan.cells[3]
        # A box filling exactly the bottom-right cell.
        canvas_box = BoundingBox(
            left=cell.x / plan.canvas_width,
            top=cell.y / plan.canvas_height,
            width=cell.width / plan.canvas_width,
            height=cell.height / plan.canvas_height,
        )
        mapped = unmap_grid_box(canvas_box, cell, plan)
        assert mapped.left == pytest.approx(0.0)
        assert mapped.top == pytest.approx(0.0)
        assert mapped.width == pytest.approx(1.0)
        assert mapped.height == pytest.approx(1.0)

    def test_a_centred_box_maps_to_the_cell_centre(self):
        plan = build_grid_plan([0, 1, 2, 3])
        cell = plan.cells[1]
        canvas_box = BoundingBox(
            left=(cell.x + cell.width * 0.25) / plan.canvas_width,
            top=(cell.y + cell.height * 0.25) / plan.canvas_height,
            width=(cell.width * 0.5) / plan.canvas_width,
            height=(cell.height * 0.5) / plan.canvas_height,
        )
        mapped = unmap_grid_box(canvas_box, cell, plan)
        assert mapped.left == pytest.approx(0.25)
        assert mapped.width == pytest.approx(0.5)

    def test_a_box_is_attributed_by_its_centre(self):
        """A face straddling a cell boundary would otherwise be credited to the
        neighbouring frame, and the crop would come from the wrong second of video."""
        plan = build_grid_plan([10, 11, 12, 13])
        cell = plan.cells[0]
        # Starts just inside cell 0 but is mostly in cell 1.
        straddling = BoundingBox(
            left=(cell.width - 10) / plan.canvas_width,
            top=0.0,
            width=200 / plan.canvas_width,
            height=0.1,
        )
        assert cell_for_canvas_box(straddling, plan).frame_index == 11

    def test_a_box_outside_every_cell_returns_none(self):
        plan = build_grid_plan([0])
        assert cell_for_canvas_box(BoundingBox(2.0, 2.0, 0.1, 0.1), plan) is None


# ---------------------------------------------------------------------------
# Probe planning
# ---------------------------------------------------------------------------


class TestProbePlanning:
    def test_windows_are_bounded_by_the_grid_size(self):
        """Windows, not frames, are the map-items unit: a two-hour programme at 1 fps
        is 7,200 frames — past the Map ceiling as items, about 24 windows."""
        windows = plan_probe_windows(7200)
        assert all(window.frame_count <= GRID_MAX_CELLS for window in windows)
        assert sum(window.frame_count for window in windows) == 7200
        assert len(windows) == 240

    def test_window_indices_are_contiguous_from_zero(self):
        windows = plan_probe_windows(70, frames_per_window=30)
        assert [window.index for window in windows] == [0, 1, 2]

    def test_skipped_frames_are_packed_out_rather_than_left_as_holes(self):
        """Otherwise skipping leaves half-empty grids and costs the same call count."""
        windows = plan_probe_windows(10, frames_per_window=4, skip_frames=[1, 3, 5])
        assert [window.frame_indices for window in windows] == [
            (0, 2, 4, 6),
            (7, 8, 9),
        ]

    def test_zero_frames_yields_no_windows(self):
        assert plan_probe_windows(0) == []

    def test_a_negative_frame_count_is_refused(self):
        with pytest.raises(ValueError, match="cannot be negative"):
            plan_probe_windows(-1)

    def test_a_zero_window_size_is_refused(self):
        with pytest.raises(ValueError, match=">= 1"):
            plan_probe_windows(10, frames_per_window=0)


class TestDenseSkip:
    def test_with_no_shot_data_nothing_is_skipped(self):
        """Skipping on no information trades recall for cost without knowing the rate."""
        assert should_skip_dense_frames(500, shot_boundaries=[]) is False

    def test_the_first_frames_of_a_shot_are_kept(self):
        """First rather than evenly spaced: a shot's opening frames are where a new
        face enters."""
        boundaries = [0, 100]
        assert should_skip_dense_frames(100, shot_boundaries=boundaries) is False
        assert should_skip_dense_frames(102, shot_boundaries=boundaries) is False
        assert should_skip_dense_frames(103, shot_boundaries=boundaries) is True

    def test_each_shot_gets_its_own_allowance(self):
        boundaries = [0, 10, 20]
        assert should_skip_dense_frames(9, shot_boundaries=boundaries) is True
        assert should_skip_dense_frames(10, shot_boundaries=boundaries) is False
        assert should_skip_dense_frames(20, shot_boundaries=boundaries) is False

    def test_keep_per_shot_zero_disables_skipping(self):
        assert should_skip_dense_frames(500, shot_boundaries=[0], keep_per_shot=0) is False


# ---------------------------------------------------------------------------
# Cut detection
# ---------------------------------------------------------------------------


class TestCutDetection:
    def test_identical_hashes_are_no_cut(self):
        assert detect_cuts([(0, "ff00ff00"), (1, "ff00ff00")]) == []

    def test_a_large_change_is_a_cut(self):
        assert detect_cuts([(0, "0000000000000000"), (1, "ffffffffffffffff")]) == [1]

    def test_a_small_change_is_not_a_cut(self):
        assert detect_cuts([(0, "0000000000000000"), (1, "0000000000000003")]) == []

    def test_a_missing_hash_is_treated_as_a_cut(self):
        """Unknown continuity is not continuity. Assuming continuity would merge two
        shots into one track across the gap."""
        assert detect_cuts([(0, "ff00"), (1, ""), (2, "ff00")]) == [1]

    def test_a_malformed_hash_is_treated_as_a_cut(self):
        assert 1 in detect_cuts([(0, "ff00"), (1, "ff"), (2, "ff00")])

    def test_hamming_distance_counts_differing_bits(self):
        assert hamming_distance("0f", "00") == 4

    def test_mismatched_lengths_raise_rather_than_returning_zero(self):
        """A silent 0 would read as "these frames are identical" — exactly the wrong
        answer, since it suppresses a cut."""
        with pytest.raises(ValueError, match="different lengths"):
            hamming_distance("ff", "ffff")


# ---------------------------------------------------------------------------
# Tracking
# ---------------------------------------------------------------------------


class TestTrackAssembly:
    def test_overlapping_detections_in_consecutive_frames_form_one_track(self):
        tracks = assemble_tracks([_det(0), _det(1), _det(2)])
        assert len(tracks) == 1
        assert tracks[0].frame_count == 3
        assert tracks[0].frame_span == (0, 2)

    def test_disjoint_detections_form_separate_tracks(self):
        tracks = assemble_tracks([_det(0, left=0.0), _det(1, left=0.7)])
        assert len(tracks) == 2

    def test_a_cut_terminates_every_open_track(self):
        """Continuing across a cut is how two people who stand in the same part of
        frame become one track and then one identity."""
        tracks = assemble_tracks([_det(0), _det(1), _det(2)], cuts=[2])
        assert len(tracks) == 2
        assert [track.frame_count for track in tracks] == [2, 1]

    def test_a_short_gap_is_bridged(self):
        """At 1 fps a person turning away for two seconds is the same person."""
        tracks = assemble_tracks([_det(0), _det(2)])
        assert len(tracks) == 1

    def test_a_long_gap_starts_a_new_track(self):
        """Allowing a longer gap starts merging people who happen to stand in the same
        place at different times."""
        tracks = assemble_tracks([_det(0), _det(9)])
        assert len(tracks) == 2

    def test_two_people_in_one_frame_get_two_tracks(self):
        detections = [_det(0, left=0.0), _det(0, left=0.7), _det(1, left=0.0), _det(1, left=0.7)]
        tracks = assemble_tracks(detections)
        assert len(tracks) == 2
        assert all(track.frame_count == 2 for track in tracks)

    def test_one_detection_cannot_claim_two_tracks(self):
        """Each open track takes at most one detection per frame, or a single face
        between two people would absorb both of their tracks."""
        detections = [
            _det(0, left=0.0, size=0.4),
            _det(0, left=0.3, size=0.4),
            _det(1, left=0.15, size=0.4),
        ]
        tracks = assemble_tracks(detections)
        assert sum(track.frame_count for track in tracks) == 3

    def test_track_ids_are_stable_and_ordered(self):
        tracks = assemble_tracks([_det(0, left=0.0), _det(0, left=0.7)])
        assert [track.track_id for track in tracks] == sorted(track.track_id for track in tracks)

    def test_screen_time_counts_sampled_frames_not_the_span(self):
        """A track that skipped frames was not on screen during the gap, and charging
        it for that time would inflate the rollups that decide who a video is about."""
        track = Track(track_id="t", detections=[_det(0), _det(10)])
        assert track.frame_span == (0, 10)
        assert track.screen_time_ms(1.0) == 2000

    def test_an_empty_track_has_a_zero_span(self):
        assert Track(track_id="t").frame_span == (0, 0)


# ---------------------------------------------------------------------------
# Quality ranking — the fairness invariant
# ---------------------------------------------------------------------------


class TestQualityRanking:
    def test_a_very_dark_face_still_ranks(self):
        """The fairness measurement: an absolute brightness ceiling rejected 98-100% of the
        lightest-lit people's faces while passing 89% of a dark-skinned anchor's. The
        failure mode was "this person has no usable frames", which is what this
        asserts against."""
        detections = [_det(0, brightness=5.0), _det(1, brightness=8.0)]
        assert len(rank_faces_by_quality(detections)) == 2

    def test_a_very_bright_face_still_ranks(self):
        detections = [_det(0, brightness=250.0), _det(1, brightness=245.0)]
        assert len(rank_faces_by_quality(detections)) == 2

    def test_a_very_soft_face_still_ranks(self):
        """The sharpness floor rejected 86.8% of faces on the measured broadcast."""
        detections = [_det(0, sharpness=0.5), _det(1, sharpness=0.9)]
        assert len(rank_faces_by_quality(detections)) == 2

    def test_ranking_is_relative_so_the_best_of_a_bad_set_still_wins(self):
        soft = _det(0, sharpness=1.0)
        softer = _det(1, sharpness=0.1)
        assert rank_faces_by_quality([softer, soft])[0] is soft

    def test_sharper_and_larger_faces_rank_ahead(self):
        best = _det(0, sharpness=90.0, size=0.4)
        worst = _det(1, sharpness=10.0, size=0.05)
        assert rank_faces_by_quality([worst, best])[0] is best

    def test_pose_partitions_rather_than_filters(self):
        """A track with only profiles must still produce a best frame. Losing a person
        entirely is worse than showing a reviewer an imperfect crop."""
        profile = _det(0, yaw=70.0, sharpness=99.0)
        frontal = _det(1, yaw=0.0, sharpness=1.0)
        ranked = rank_faces_by_quality([profile, frontal])
        assert ranked[0] is frontal
        assert len(ranked) == 2

    def test_a_profile_only_set_still_returns_everything(self):
        ranked = rank_faces_by_quality([_det(0, yaw=80.0), _det(1, yaw=75.0)])
        assert len(ranked) == 2

    def test_an_empty_set_returns_empty(self):
        assert rank_faces_by_quality([]) == []

    def test_a_single_detection_is_returned(self):
        detection = _det(0)
        assert rank_faces_by_quality([detection]) == [detection]


class TestPoseGate:
    @pytest.mark.parametrize(
        ("yaw", "pitch", "ok"),
        [
            (0.0, 0.0, True),
            (POSE_MAX_ABS_YAW, 0.0, True),
            (-POSE_MAX_ABS_YAW, 0.0, True),
            (POSE_MAX_ABS_YAW + 0.1, 0.0, False),
            (0.0, POSE_MAX_ABS_PITCH + 0.1, False),
            (-45.0, 0.0, False),
        ],
    )
    def test_the_gate_is_symmetric_and_inclusive(self, yaw, pitch, ok):
        assert pose_within_gate(yaw, pitch) is ok


class TestClusterBestFrames:
    def test_frames_are_spread_across_tracks_before_a_second_from_any(self):
        """The top N of a cluster are otherwise all from its longest track — the same
        pose, the same second of video — and a celebrity vote over ten near-identical
        frames is one datapoint wearing ten hats."""
        long_track = Track("t1", [_det(index) for index in range(10)])
        short_track = Track("t2", [_det(100)])
        picked = cluster_best_frames([long_track, short_track], per_cluster=3)
        assert any(detection.frame_index == 100 for detection in picked)

    def test_it_stops_when_the_tracks_run_out(self):
        picked = cluster_best_frames([Track("t1", [_det(0)])], per_cluster=10)
        assert len(picked) == 1

    def test_a_zero_budget_is_refused(self):
        with pytest.raises(ValueError, match=">= 1"):
            cluster_best_frames([], per_cluster=0)


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------


class TestClusterMerging:
    def test_a_strong_match_merges_outright(self):
        merges = merge_clusters(["a", "b"], [("a", "b", SANDBOX_MERGE_SIMILARITY)])
        assert merges.groups == (("a", "b"),)

    def test_a_single_weak_match_does_not_merge(self):
        """A single weak similarity is not trustworthy. Merging on it makes two people
        one identity."""
        merges = merge_clusters(["a", "b"], [("a", "b", SANDBOX_SEARCH_THRESHOLD)])
        assert len(merges.groups) == 2

    def test_corroborated_weak_matches_merge(self):
        """Several weak observations of the SAME pair are trustworthy. A one-tier design
        has to choose between losing these and merging on noise.

        This is also why the input is a sequence of observations rather than a mapping
        keyed by pair: a mapping holds one value per key, so it cannot represent "we saw
        this pair weakly three times" and the corroboration tier would be unreachable
        while looking implemented.
        """
        observations = [
            ("a", "b", SANDBOX_SEARCH_THRESHOLD + index)
            for index in range(SANDBOX_WEAK_CORROBORATION)
        ]
        assert merge_clusters(["a", "b"], observations).groups == (("a", "b"),)

    def test_one_short_of_corroboration_does_not_merge(self):
        observations = [
            ("a", "b", SANDBOX_SEARCH_THRESHOLD) for _ in range(SANDBOX_WEAK_CORROBORATION - 1)
        ]
        assert len(merge_clusters(["a", "b"], observations).groups) == 2

    def test_weak_observations_of_different_pairs_do_not_corroborate_each_other(self):
        """Corroboration is per pair. Counting across pairs would let three unrelated
        weak matches merge three people."""
        observations = [("a", "b", 80.0), ("b", "c", 80.0), ("a", "c", 80.0)]
        assert len(merge_clusters(["a", "b", "c"], observations).groups) == 3

    def test_a_below_threshold_match_is_ignored(self):
        merges = merge_clusters(["a", "b"], [("a", "b", SANDBOX_SEARCH_THRESHOLD - 1)])
        assert len(merges.groups) == 2

    def test_merging_is_transitive(self):
        merges = merge_clusters(["a", "b", "c"], [("a", "b", 95.0), ("b", "c", 95.0)])
        assert merges.groups == (("a", "b", "c"),)

    def test_either_pair_ordering_is_accepted(self):
        """A caller obliged to normalise pair ordering correctly will eventually not."""
        assert merge_clusters(["a", "b"], [("b", "a", 95.0)]).groups == (("a", "b"),)

    def test_mixed_orderings_still_corroborate_as_one_pair(self):
        observations = [("a", "b", 80.0), ("b", "a", 80.0)]
        assert merge_clusters(["a", "b"], observations).groups == (("a", "b"),)

    def test_groups_are_stable_in_first_appearance_order(self):
        """Cluster ids have to be stable within a run — that is what makes them a join
        key across face-cluster → face-name → face-suggest → face-resolve, and what
        makes a retried chunk converge."""
        first = merge_clusters(["a", "b", "c"], [("a", "c", 95.0)])
        second = merge_clusters(["a", "b", "c"], [("c", "a", 95.0)])
        assert first.groups == second.groups == (("a", "c"), ("b",))

    def test_self_pairs_and_unknown_ids_are_ignored(self):
        merges = merge_clusters(["a"], [("a", "a", 99.0), ("a", "zz", 99.0)])
        assert merges.groups == (("a",),)

    def test_cluster_lookup_returns_the_index(self):
        merges = merge_clusters(["a", "b", "c"], [("a", "c", 95.0)])
        assert merges.cluster_for("c") == 0
        assert merges.cluster_for("b") == 1
        assert merges.cluster_for("missing") is None

    def test_no_observations_leaves_every_track_alone(self):
        assert merge_clusters(["a", "b"], []).groups == (("a",), ("b",))

    def test_a_zero_corroboration_requirement_is_refused(self):
        with pytest.raises(ValueError, match=">= 1"):
            merge_clusters(["a"], [], weak_corroboration=0)


class TestCohesionGuard:
    """``cohesion_coverage`` requires the two GROUPS to agree, not just one pair.

    Single linkage merges on one edge and never asks whether the result is coherent, so
    a single strong-but-wrong similarity fuses two identities permanently. Measured on
    2118 real tracks, that produced three groups each holding two actors — the largest
    570 tracks of one lead actor plus 47 of another, and a 142-track group that was 99
    tracks of one actress and 36 of a second. At ``SANDBOX_MERGE_COHESION`` all three
    separate and weighted purity goes from 91.2% to 99.9%.
    """

    def test_the_default_is_single_linkage(self):
        """This layer ships to every node at once while a node's behaviour is pinned by
        its own version, so the default must not change what a deployed node does."""
        merges = merge_clusters(["a", "b", "c"], [("a", "b", 95.0), ("b", "c", 95.0)])
        assert merges.groups == (("a", "b", "c"),)

    def test_an_explicit_zero_is_also_single_linkage(self):
        merges = merge_clusters(
            ["a", "b", "c"], [("a", "b", 95.0), ("b", "c", 95.0)], cohesion_coverage=0.0
        )
        assert merges.groups == (("a", "b", "c"),)

    def test_two_lone_tracks_still_merge_on_their_single_edge(self):
        """The bootstrap case, and the reason the guard is a FRACTION of the smaller
        group rather than a minimum edge count.

        Two singletons can be bridged by at most one pair, so a fixed minimum above one
        makes the first merge impossible — no group ever grows, the retry never
        unblocks, and every track stays alone. Measured during calibration, minimums of
        2, 3 and 5 all returned 2118 clusters of one track at 100% purity, which reads
        as a triumph and is an artefact.
        """
        merges = merge_clusters(["a", "b"], [("a", "b", 95.0)], cohesion_coverage=1.0)
        assert merges.groups == (("a", "b"),)

    def test_a_lone_track_still_joins_a_group_on_a_single_edge(self):
        """The guard's LIMIT, recorded rather than left to be discovered.

        It constrains group-against-group fusion, and a single track has nothing to
        prove: it can supply exactly one bridging track, so at any coverage one edge is
        all that is asked of it. A stray background face with one strong match is
        therefore still absorbed — this version does not address that, and the measured
        contamination it does address was not of this shape.

        At ``cohesion_coverage=0.5`` the requirement only exceeds one edge once the
        smaller group holds three tracks, which is what
        :func:`test_a_small_group_needs_more_than_one_bridge` pins.
        """
        observations = [
            ("a", "b", 99.0),
            ("b", "c", 99.0),
            ("a", "c", 99.0),
            ("x", "a", 99.0),
        ]
        merges = merge_clusters(["a", "b", "c", "x"], observations, cohesion_coverage=0.5)
        assert merges.groups == (("a", "b", "c", "x"),)

    def test_a_small_group_needs_more_than_one_bridge(self):
        """Where the guard starts to bite: ``ceil(3 x 0.5) = 2``.

        x1/x2/x3 are mutually matched, so they are a group of three, and only x1 reaches
        the a/b/c group. Single linkage would fuse all six.
        """
        trio = [("x1", "x2", 99.0), ("x2", "x3", 99.0), ("x1", "x3", 99.0)]
        core = [("a", "b", 99.0), ("b", "c", 99.0), ("a", "c", 99.0)]
        tracks = ["a", "b", "c", "x1", "x2", "x3"]
        apart = merge_clusters(tracks, [*core, *trio, ("x1", "a", 99.0)], cohesion_coverage=0.5)
        assert sorted(len(group) for group in apart.groups) == [3, 3]
        # Two of the three bridging is enough, so cohesion met is cohesion accepted.
        joined = merge_clusters(
            tracks,
            [*core, *trio, ("x1", "a", 99.0), ("x2", "b", 99.0)],
            cohesion_coverage=0.5,
        )
        assert joined.groups == (("a", "b", "c", "x1", "x2", "x3"),)

    def test_two_cohesive_groups_joined_by_one_edge_stay_apart(self):
        """The shape that fused two actors on real content: two dense groups, one bridge."""
        left = ["l1", "l2", "l3", "l4"]
        right = ["r1", "r2", "r3", "r4"]
        observations = [
            *[(a, b, 99.0) for i, a in enumerate(left) for b in left[i + 1 :]],
            *[(a, b, 99.0) for i, a in enumerate(right) for b in right[i + 1 :]],
            ("l1", "r1", 99.0),
        ]
        merges = merge_clusters(left + right, observations, cohesion_coverage=0.5)
        assert sorted(len(group) for group in merges.groups) == [4, 4]

    def test_a_pair_is_retried_once_its_neighbours_have_merged(self):
        """Deferred, not discarded.

        Groups only grow, so a pair that is under-bridged now can be adequately bridged
        later. Discarding on first failure would make the outcome depend on observation
        order, which carries no information about cohesion.

        Here the x-y pair is presented FIRST, when x and y are both singletons, and the
        edges that make each of them part of a pair come after.
        """
        observations = [
            ("x1", "y1", 99.0),
            ("x1", "x2", 99.0),
            ("y1", "y2", 99.0),
            ("x2", "y2", 99.0),
        ]
        merges = merge_clusters(["x1", "x2", "y1", "y2"], observations, cohesion_coverage=0.5)
        assert merges.groups == (("x1", "x2", "y1", "y2"),)

    def test_repeated_observations_of_one_pair_are_one_bridge(self):
        """Three crops of one track matching three of another is still ONE bridging
        track. Counting them as three would let a single track's crops satisfy a guard
        that asks how many TRACKS agree — and ``strong`` really does carry one entry per
        crop-pair observation, so the deduplication is load-bearing rather than tidy.

        The smaller group holds three tracks and only x1 bridges, three times over.
        """
        trio = [("x1", "x2", 99.0), ("x2", "x3", 99.0), ("x1", "x3", 99.0)]
        core = [("a", "b", 99.0), ("b", "c", 99.0), ("a", "c", 99.0)]
        observations = [*core, *trio, *[("x1", "a", 99.0)] * 3]
        merges = merge_clusters(
            ["a", "b", "c", "x1", "x2", "x3"], observations, cohesion_coverage=0.5
        )
        assert sorted(len(group) for group in merges.groups) == [3, 3]

    def test_cluster_ids_stay_stable_under_the_guard(self):
        """Groups are ordered by first appearance of their lowest member, and that is
        what makes a cluster id a usable join key and a retried chunk converge."""
        observations = [("a", "b", 99.0), ("b", "c", 99.0), ("a", "c", 99.0)]
        first = merge_clusters(["a", "b", "c", "z"], observations, cohesion_coverage=0.5)
        second = merge_clusters(
            ["a", "b", "c", "z"], list(reversed(observations)), cohesion_coverage=0.5
        )
        assert first.groups == second.groups == (("a", "b", "c"), ("z",))

    @pytest.mark.parametrize("coverage", [-0.1, 1.1])
    def test_a_coverage_outside_zero_to_one_is_refused(self, coverage):
        with pytest.raises(ValueError, match="cohesion_coverage"):
            merge_clusters(["a"], [], cohesion_coverage=coverage)

    def test_the_calibrated_constant_is_in_range(self):
        assert 0.0 < SANDBOX_MERGE_COHESION <= 1.0


def _clique(tracks, similarity=99.0):
    return [(a, b, similarity) for i, a in enumerate(tracks) for b in tracks[i + 1 :]]


class TestCohesionRefinements:
    """``cohesion_order`` and ``cohesion_both_sides``: the guard made independent of the
    order observations arrive in, and asked of both groups.

    Measured on the captured graph of a 55-minute drama: with arrival order deciding,
    30 random orders fused the lead actor with a second actor 17 times, and two actresses
    17 times. With both refinements on, every order gave the same 743 groups, none
    holding two actors.
    """

    A: ClassVar[list[str]] = ["a1", "a2", "a3"]
    B: ClassVar[list[str]] = ["b1", "b2", "b3"]

    def _two_people_one_wrong_edge(self):
        return [("a1", "b1", 99.0), *_clique(self.A), *_clique(self.B)]

    def test_arrival_order_fuses_two_people_without_the_refinement(self):
        """The defect, pinned so the reason for the option stays visible. Tried first,
        the wrong edge joins two singletons, and every later track joins that pair on
        its own single edge."""
        merges = merge_clusters(
            self.A + self.B, self._two_people_one_wrong_edge(), cohesion_coverage=0.5
        )
        assert merges.groups == (("a1", "a2", "a3", "b1", "b2", "b3"),)

    def test_shared_neighbour_order_keeps_them_apart_in_every_arrival_order(self):
        import itertools

        observations = self._two_people_one_wrong_edge()
        results = {
            merge_clusters(
                self.A + self.B,
                list(order),
                cohesion_coverage=0.5,
                cohesion_order=COHESION_ORDER_SHARED_NEIGHBOURS,
            ).groups
            for order in itertools.permutations(observations)
        }
        assert results == {(("a1", "a2", "a3"), ("b1", "b2", "b3"))}

    def _hub(self):
        """One track ``h`` with crops of two people: it matches all of A and most of B."""
        a = ["a1", "a2", "a3", "a4"]
        b = ["b1", "b2", "b3", "b4"]
        hub = [("h", t, 99.0) for t in a] + [("h", t, 99.0) for t in b[:3]]
        return [*a, "h", *b], [*_clique(a), *_clique(b), *hub]

    def test_one_sided_coverage_lets_a_hub_bridge_two_groups(self):
        """Inside A, the hub gives three of B's four tracks a bridge, which passes
        ceil(4 x 0.5) = 2. From A's side the bridge is one track."""
        tracks, observations = self._hub()
        merges = merge_clusters(
            tracks,
            observations,
            cohesion_coverage=0.5,
            cohesion_order=COHESION_ORDER_SHARED_NEIGHBOURS,
        )
        assert len(merges.groups) == 1

    def test_both_sides_refuses_the_hub_bridge(self):
        tracks, observations = self._hub()
        merges = merge_clusters(
            tracks,
            observations,
            cohesion_coverage=0.5,
            cohesion_order=COHESION_ORDER_SHARED_NEIGHBOURS,
            cohesion_both_sides=True,
        )
        assert sorted(len(group) for group in merges.groups) == [4, 5]
        assert ("a1", "a2", "a3", "a4", "h") in merges.groups

    def test_two_halves_of_one_person_still_merge_with_both_sides(self):
        """Two real halves bridge each other from both sides, so the stricter guard costs
        a genuine merge nothing: here two distinct tracks on each side, which is
        ceil(3 x 0.5) = 2."""
        observations = [*_clique(self.A), *_clique(self.B), ("a1", "b1", 99.0), ("a2", "b2", 99.0)]
        merges = merge_clusters(
            self.A + self.B,
            observations,
            cohesion_coverage=0.5,
            cohesion_order=COHESION_ORDER_SHARED_NEIGHBOURS,
            cohesion_both_sides=True,
        )
        assert merges.groups == (("a1", "a2", "a3", "b1", "b2", "b3"),)

    def test_a_lone_track_still_joins_on_one_edge(self):
        """Neither refinement changes the bootstrap: a singleton supplies one bridge on
        each side, and one is all either side is asked for."""
        merges = merge_clusters(
            ["a", "b"],
            [("a", "b", 95.0)],
            cohesion_coverage=0.5,
            cohesion_order=COHESION_ORDER_SHARED_NEIGHBOURS,
            cohesion_both_sides=True,
        )
        assert merges.groups == (("a", "b"),)

    def test_the_defaults_are_what_callers_had_before(self):
        """The layer ships to every node at once, so a node that does not ask for the
        refinements must get exactly the earlier result, defect included."""
        observations = self._two_people_one_wrong_edge()
        assert (
            merge_clusters(
                self.A + self.B,
                observations,
                cohesion_coverage=0.5,
                cohesion_order=COHESION_ORDER_OBSERVED,
                cohesion_both_sides=False,
            ).groups
            == merge_clusters(self.A + self.B, observations, cohesion_coverage=0.5).groups
        )

    def test_cluster_ids_stay_in_first_appearance_order(self):
        merges = merge_clusters(
            ["z", *self.B, *self.A],
            self._two_people_one_wrong_edge(),
            cohesion_coverage=0.5,
            cohesion_order=COHESION_ORDER_SHARED_NEIGHBOURS,
            cohesion_both_sides=True,
        )
        assert merges.groups == (("z",), ("b1", "b2", "b3"), ("a1", "a2", "a3"))

    @pytest.mark.parametrize(
        "options",
        [
            {"cohesion_order": COHESION_ORDER_SHARED_NEIGHBOURS},
            {"cohesion_both_sides": True},
        ],
    )
    def test_a_refinement_without_the_guard_is_refused(self, options):
        """With coverage 0 the guard is off, so a refinement would silently do nothing."""
        with pytest.raises(ValueError, match="need cohesion_coverage above 0"):
            merge_clusters(["a"], [], **options)

    def test_an_unknown_order_is_refused(self):
        with pytest.raises(ValueError, match="cohesion_order"):
            merge_clusters(["a"], [], cohesion_coverage=0.5, cohesion_order="by_luck")

    def test_the_orders_are_the_declared_set(self):
        assert COHESION_ORDERS == {COHESION_ORDER_OBSERVED, COHESION_ORDER_SHARED_NEIGHBOURS}


class TestRecurrence:
    def test_recurrence_counts_tracks_not_frames(self):
        """200 consecutive frames of one person standing still is ONE appearance;
        counting frames would mint an identity from a single continuous shot."""
        assert cluster_is_recurring(MIN_APPEARANCES) is True
        assert cluster_is_recurring(MIN_APPEARANCES - 1) is False


# ---------------------------------------------------------------------------
# Naming
# ---------------------------------------------------------------------------


class TestCelebrityVote:
    def test_no_matches_decides_nothing(self):
        assert celebrity_vote([]).decided is False

    def test_votes_below_the_score_floor_are_not_counted(self):
        """Counting weak guesses lets ten of them outvote one strong one."""
        weak = [("Someone", NAME_VOTE_MIN_SCORE - 1)] * 20
        assert celebrity_vote(weak).decided is False

    def test_one_instant_score_decides_outright(self):
        """An unambiguous public figure should not need ten frames; demanding them
        would leave a plainly recognisable person unnamed on short content."""
        vote = celebrity_vote([("Jane Doe", NAME_VOTE_INSTANT_SCORE)])
        assert vote.decided is True
        assert vote.instant is True
        assert vote.name == "Jane Doe"

    def test_a_plurality_needs_the_datapoint_minimum(self):
        """This is what stops one lucky frame naming somebody."""
        few = [("Jane Doe", 92.0)] * (NAME_VOTE_MIN_DATAPOINTS - 1)
        assert celebrity_vote(few).decided is False

        enough = [("Jane Doe", 92.0)] * NAME_VOTE_MIN_DATAPOINTS
        vote = celebrity_vote(enough)
        assert vote.name == "Jane Doe"
        assert vote.datapoints == NAME_VOTE_MIN_DATAPOINTS
        assert vote.instant is False

    def test_the_plurality_winner_is_the_most_frequent_not_the_highest_scoring(self):
        matches = [("Jane Doe", 91.0)] * 8 + [("John Roe", 94.0)] * 3
        assert celebrity_vote(matches).name == "Jane Doe"

    def test_a_tie_decides_nothing(self):
        """A tie is precisely the case where a person should look; picking either would
        fabricate confidence."""
        matches = [("Jane Doe", 91.0)] * 5 + [("John Roe", 91.0)] * 5
        assert celebrity_vote(matches).decided is False

    def test_an_instant_score_beats_the_datapoint_rule(self):
        matches = [("Jane Doe", 91.0)] * 3 + [("John Roe", NAME_VOTE_INSTANT_SCORE)]
        vote = celebrity_vote(matches)
        assert vote.name == "John Roe"
        assert vote.instant is True

    def test_two_tuple_callers_get_an_empty_id(self):
        """``face-name`` 1.0.0 is frozen at the two-tuple shape; the field must be
        additive or the frozen version breaks."""
        vote = celebrity_vote([("Jane Doe", 92.0)] * NAME_VOTE_MIN_DATAPOINTS)
        assert vote.decided is True
        assert vote.celebrity_id == ""

    def test_the_winner_carries_the_id_of_its_strongest_match(self):
        """A provider glitch on a weak frame cannot poison the binding a strong
        frame earned — the id rides the highest-scored counted match."""
        matches = [
            ("Jane Doe", 91.0, "1JANE"),
            ("Jane Doe", 95.0, "1JANE"),
            ("Jane Doe", 92.0, "9GLITCH"),
        ]
        vote = celebrity_vote(matches, min_datapoints=3)
        assert vote.name == "Jane Doe"
        assert vote.celebrity_id == "1JANE"

    def test_an_instant_decision_carries_its_own_id(self):
        vote = celebrity_vote([("Jane Doe", NAME_VOTE_INSTANT_SCORE, "1JANE")])
        assert vote.instant is True
        assert vote.celebrity_id == "1JANE"

    def test_mixed_tuple_shapes_vote_together(self):
        """The two shipped callers share one vote function; a mixed sequence must
        not crash and an id-less match contributes an empty id."""
        matches = [("Jane Doe", 92.0), ("Jane Doe", 93.0, "1JANE"), ("Jane Doe", 91.0)]
        vote = celebrity_vote(matches, min_datapoints=3)
        assert vote.name == "Jane Doe"
        assert vote.celebrity_id == "1JANE"

    def test_a_blank_name_is_never_counted(self):
        assert celebrity_vote([("", 99.0)]).decided is False


# ---------------------------------------------------------------------------
# Match routing
# ---------------------------------------------------------------------------


class TestMatchRouting:
    @pytest.mark.parametrize(
        "mode", [REVIEW_MODE_REQUIRED, REVIEW_MODE_CONFIDENCE, REVIEW_MODE_OFF]
    )
    def test_below_the_review_floor_is_always_evidence_only(self, mode):
        assert (
            route_collection_match(IDENTITY_REVIEW_FLOOR - 0.1, review_mode=mode) == ROUTE_EVIDENCE
        )

    def test_required_mode_reviews_even_a_perfect_match(self):
        """A match above the accept band still becomes a review, pre-filled."""
        assert route_collection_match(100.0, review_mode=REVIEW_MODE_REQUIRED) == ROUTE_REVIEW

    def test_confidence_mode_applies_the_bands_as_written(self):
        assert (
            route_collection_match(IDENTITY_REVIEW_FLOOR, review_mode=REVIEW_MODE_CONFIDENCE)
            == ROUTE_REVIEW
        )
        assert (
            route_collection_match(IDENTITY_AUTO_ACCEPT, review_mode=REVIEW_MODE_CONFIDENCE)
            == ROUTE_ACCEPT
        )

    def test_off_mode_folds_the_review_band_into_evidence_never_acceptance(self):
        """Turning reviews off must not promote matches that needed one."""
        assert (
            route_collection_match(IDENTITY_AUTO_ACCEPT - 1, review_mode=REVIEW_MODE_OFF)
            == ROUTE_EVIDENCE
        )
        assert (
            route_collection_match(IDENTITY_AUTO_ACCEPT, review_mode=REVIEW_MODE_OFF)
            == ROUTE_ACCEPT
        )

    @pytest.mark.parametrize(
        "mode", [REVIEW_MODE_REQUIRED, REVIEW_MODE_CONFIDENCE, REVIEW_MODE_OFF]
    )
    def test_a_negative_constraint_collapses_every_outcome_to_evidence(self, mode):
        """A human's "keep these distinct" is never overridden by automation, and it is
        checked centrally so no caller can forget it."""
        assert route_collection_match(100.0, review_mode=mode, suppressed=True) == ROUTE_EVIDENCE

    def test_a_raised_accept_threshold_is_honoured(self):
        assert (
            route_collection_match(99.5, review_mode=REVIEW_MODE_CONFIDENCE, auto_accept=99.9)
            == ROUTE_REVIEW
        )

    def test_an_accept_threshold_below_the_floor_is_refused(self):
        """Pipeline deploy rejects it too; this is the last point before a match is
        acted on."""
        with pytest.raises(ValueError, match="below the"):
            route_collection_match(
                99.0,
                review_mode=REVIEW_MODE_CONFIDENCE,
                auto_accept=IDENTITY_AUTO_ACCEPT_FLOOR - 1,
            )

    def test_an_unknown_review_mode_is_refused(self):
        with pytest.raises(ValueError, match="unknown review_mode"):
            route_collection_match(99.0, review_mode="whenever")


# ---------------------------------------------------------------------------
# Mint idempotency key
# ---------------------------------------------------------------------------


class TestMintKey:
    def test_the_key_is_derived_from_the_candidate_records_own_identity(self):
        assert mint_key("t-1", "asset-1", "run-1", "cluster-3") == "t-1:asset-1:run-1:cluster-3"

    def test_the_key_is_stable_across_retries_of_the_same_run(self):
        """A face-resolve chunk that dies after minting 12 of 20 identities is the
        NORMAL case. Without a stable key the retry mints 12 duplicates."""
        assert mint_key("t", "a", "r", "c") == mint_key("t", "a", "r", "c")

    def test_different_clusters_get_different_keys(self):
        assert mint_key("t", "a", "r", "c1") != mint_key("t", "a", "r", "c2")

    def test_different_runs_get_different_keys(self):
        assert mint_key("t", "a", "r1", "c") != mint_key("t", "a", "r2", "c")

    @pytest.mark.parametrize(
        ("args", "missing"),
        [
            (("", "a", "r", "c"), "tenant_id"),
            (("t", "", "r", "c"), "asset_id"),
            (("t", "a", "", "c"), "run_id"),
            (("t", "a", "r", ""), "cluster_id"),
            (("t", "a", "r", "   "), "cluster_id"),
        ],
    )
    def test_a_missing_component_is_refused_by_name(self, args, missing):
        """A key missing a component collides across whatever it omitted — every
        cluster in a run, say — converging two different people onto one entity."""
        with pytest.raises(ValueError, match=missing):
            mint_key(*args)


class TestCelebrityMintKey:
    """The evidence-backed collision — the one case where converging clusters is right.

    `mint_key` includes the cluster because two unnamed clusters might be two people. Once
    the naming node has decided a cluster IS a named person, above its own thresholds, the
    cluster is the wrong key: it mints one identity per camera angle. Measured on one news
    asset — nine clusters of the same person, each at 100%, became nine identities.
    """

    def test_every_angle_of_one_person_converges(self):
        a = celebrity_mint_key("t-1", name="Marguerite Okoye")
        b = celebrity_mint_key("t-1", name="Marguerite Okoye")
        assert a == b

    def test_it_converges_across_assets_and_runs(self):
        """Nothing but the tenant is in the key, so a person already minted from one asset
        is READ BACK rather than duplicated when they appear in the next one."""
        assert celebrity_mint_key("t-1", name="Lin Haoran") == celebrity_mint_key(
            "t-1", name="Lin Haoran"
        )

    def test_different_people_do_not_converge(self):
        assert celebrity_mint_key("t-1", name="Cornel West") != celebrity_mint_key(
            "t-1", name="Jolene Pike"
        )

    def test_tenants_do_not_converge(self):
        assert celebrity_mint_key("t-1", name="X") != celebrity_mint_key("t-2", name="X")

    def test_the_provider_id_wins_over_the_name(self):
        """A name is a display string; an id is a lookup key. When both are present the id
        decides, so a provider renaming a celebrity does not fork the identity."""
        assert celebrity_mint_key("t", celebrity_id="4RvT8Nq", name="Some Name") == (
            celebrity_mint_key("t", celebrity_id="4RvT8Nq", name="A Different Name")
        )

    def test_the_name_carries_the_key_when_there_is_no_id(self):
        """`face-name` only emits `celebrityId` from 1.1.0 and the template pins 1.0.0, so
        this is the live path rather than a defensive branch."""
        assert celebrity_mint_key("t", name="Gail O'Neill") == "t:celebrity:gail o'neill"

    @pytest.mark.parametrize(
        "variant", ["Marguerite Okoye", "marguerite okoye", "MARGUERITE OKOYE", "  Marguerite   Okoye  "]
    )
    def test_case_and_internal_whitespace_do_not_fork_the_key(self, variant):
        assert celebrity_mint_key("t", name=variant) == celebrity_mint_key(
            "t", name="Marguerite Okoye"
        )

    def test_punctuation_is_kept_so_distinct_names_stay_distinct(self):
        # Apostrophes and periods are part of the canonical names the provider returns.
        assert celebrity_mint_key("t", name="Gail O'Neill") != celebrity_mint_key(
            "t", name="Gail ONeill"
        )

    def test_a_celebrity_key_never_collides_with_a_cluster_key(self):
        assert celebrity_mint_key("t", name="a") != mint_key("t", "a", "r", "c")

    def test_no_tenant_is_refused(self):
        with pytest.raises(ValueError, match="tenant_id"):
            celebrity_mint_key("", name="Marguerite Okoye")

    @pytest.mark.parametrize("kwargs", [{}, {"name": "   "}, {"celebrity_id": "", "name": ""}])
    def test_no_evidence_at_all_is_refused(self, kwargs):
        """The caller must fall back to `mint_key`. A key built from nothing would collect
        every unnamed person in the tenant onto one entity — the exact failure `mint_key`'s
        own guard exists to prevent, arrived at from the other direction."""
        with pytest.raises(ValueError, match="celebrity_id or name"):
            celebrity_mint_key("t", **kwargs)
