"""The tenant voice registry's pure rules: thresholds, safeguards, merges."""

from __future__ import annotations

import math

import pytest
from domain import voice_registry as vr


def _vec(*head: float) -> list[float]:
    return [*head, *([0.0] * (vr.DIM - len(head)))]


class TestCentroids:
    def test_a_valid_centroid_is_renormalised(self):
        out = vr.validate_centroid(_vec(0.9))
        assert out[0] == pytest.approx(1.0)

    @pytest.mark.parametrize(
        "value",
        [
            [1.0] * 10,
            _vec(float("nan")),
            _vec(5.0),
            _vec(0.1),
            [*_vec(1.0)[:-1], "x"],
            [*_vec(1.0)[:-1], True],
        ],
    )
    def test_a_bad_centroid_is_refused(self, value):
        with pytest.raises(vr.CentroidError):
            vr.validate_centroid(value)

    def test_the_cluster_centroid_is_count_weighted_and_skips_missing_ones(self):
        out = vr.weighted_centroid(
            [
                {"centroid": _vec(1.0, 0.0), "sentences": 3},
                {"centroid": _vec(0.0, 1.0), "sentences": 1},
                {"centroid": None, "sentences": 9},
            ]
        )
        assert out[0] / out[1] == pytest.approx(3.0)
        assert math.sqrt(sum(x * x for x in out)) == pytest.approx(1.0)
        assert vr.weighted_centroid([{"centroid": None, "sentences": 2}]) is None

    def test_the_cap_keeps_the_newest_fifty(self):
        rows = [{"heard_at": f"2026-11-{i % 28 + 1:02d}T{i:04d}", "SK": str(i)} for i in range(60)]
        kept, dropped = vr.cap_contributions(rows)
        assert len(kept) == 50 and len(dropped) == 10
        assert min(r["heard_at"] for r in kept) >= max(r["heard_at"] for r in dropped)


class TestMatching:
    def test_a_clear_leader_matches(self):
        assert vr.decide([("vs_1", 0.86), ("vs_2", 0.7)]) == vr.Decision("match", "vs_1", 0.86, 0.7)

    def test_no_lead_mints_and_proposes(self):
        assert vr.decide([("vs_1", 0.86), ("vs_2", 0.84)]).action == "mint_propose"

    def test_the_band_mints_and_proposes(self):
        assert vr.decide([("vs_1", 0.75)]).action == "mint_propose"

    def test_below_the_band_mints(self):
        assert vr.decide([("vs_1", 0.5)]).action == "mint"
        assert vr.decide([]).action == "mint"

    def test_excluded_candidates_are_removed_before_ranking(self):
        decision = vr.decide([("vs_1", 0.95), ("vs_2", 0.82)], {"vs_1"})
        assert decision.action == "match" and decision.cluster == "vs_2"

    def test_two_speakers_of_one_window_never_take_one_cluster(self):
        entries = [{"key": "A/H1", "sentences": 9}, {"key": "A/H2", "sentences": 4}]
        scored = {"A/H1": [("vs_1", 0.95)], "A/H2": [("vs_1", 0.93), ("vs_2", 0.81)]}
        pairs = vr.co_occurring(
            [{"key": "A/H1", "windows": [1, 2]}, {"key": "A/H2", "windows": [2]}]
        )
        out = vr.assign_one_to_one(entries, scored, {}, pairs)
        assert out["A/H1"].cluster == "vs_1"
        assert out["A/H2"].cluster == "vs_2" and out["A/H2"].action == "match"

    def test_speakers_of_different_windows_may_share_a_cluster(self):
        entries = [{"key": "A/H1", "sentences": 9}, {"key": "A/H2", "sentences": 4}]
        scored = {"A/H1": [("vs_1", 0.95)], "A/H2": [("vs_1", 0.93)]}
        pairs = vr.co_occurring([{"key": "A/H1", "windows": [1]}, {"key": "A/H2", "windows": [3]}])
        out = vr.assign_one_to_one(entries, scored, {}, pairs)
        assert out["A/H2"].cluster == "vs_1"

    def test_a_cluster_held_by_an_earlier_speaker_of_the_window_is_blocked(self):
        out = vr.assign_one_to_one(
            [{"key": "B/H1", "sentences": 3}], {"B/H1": [("vs_1", 0.95)]}, {"B/H1": {"vs_1"}}, set()
        )
        assert out["B/H1"].action == "mint"

    def test_enough_speech(self):
        assert vr.enough_speech(3, 6.0) and not vr.enough_speech(2, 60.0)
        assert not vr.enough_speech(9, 5.9)


class TestSafeguards:
    def test_people_differ(self):
        assert vr.identity_conflict({"person_id": "p-1"}, {"person_id": "p-2"}) == "people_differ"
        assert vr.identity_conflict({"person_id": "p-1"}, {"person_id": "p-1"}) == ""

    def test_names_differ_by_fold(self):
        assert vr.identity_conflict({"evidence_names": ["Ann"]}, {"evidence_names": ["Bob"]})
        assert not vr.identity_conflict({"evidence_names": ["ANN "]}, {"evidence_names": ["ann"]})
        assert not vr.identity_conflict({"evidence_names": ["Ann"]}, {})

    def _row(self, cluster, sentences=5, **extra):
        return {"cluster_id": cluster, "sentences": sentences, **extra}

    def test_a_clear_close_neighbour_merges(self):
        verdict = vr.merge_candidates(self._row("vs_2"), [(self._row("vs_1"), 0.9)], set())
        assert verdict == vr.MergeVerdict("merge", "vs_1", 0.9)

    def test_a_cannot_linked_neighbour_gives_nothing(self):
        verdict = vr.merge_candidates(self._row("vs_2"), [(self._row("vs_1"), 0.95)], {"vs_1"})
        assert verdict.action == "none"

    def test_an_identity_conflict_gives_a_name_conflict_proposal(self):
        verdict = vr.merge_candidates(
            self._row("vs_2", person_id="p-1"), [(self._row("vs_1", person_id="p-2"), 0.95)], set()
        )
        assert verdict.action == "propose" and verdict.kind == "name_conflict"

    def test_the_band_and_too_little_speech_propose(self):
        band = vr.merge_candidates(self._row("vs_2"), [(self._row("vs_1"), 0.8)], set())
        thin = vr.merge_candidates(self._row("vs_2", 1), [(self._row("vs_1", 1), 0.95)], set())
        assert band.kind == "same_voice" and thin.kind == "same_voice"

    def test_the_older_cluster_survives(self):
        old = {"cluster_id": "vs_9", "first_heard_at": "2026-11-01", "number": 9}
        new = {"cluster_id": "vs_2", "first_heard_at": "2026-11-02", "number": 2}
        assert vr.survivor(new, old) == (old, new)

    def test_tombstones_are_followed_and_cycles_answer_unknown(self):
        rows = {
            "vs_1": {"status": "merged", "merged_into": "vs_2"},
            "vs_2": {"status": "merged", "merged_into": "vs_3"},
            "vs_3": {"status": "active"},
            "vs_8": {"status": "merged", "merged_into": "vs_9"},
            "vs_9": {"status": "merged", "merged_into": "vs_8"},
        }
        assert vr.follow("vs_1", rows) == ("vs_3", {"status": "active"})
        assert vr.follow("vs_8", rows)[1] is None
        assert vr.follow("vs_404", rows)[1] is None

    @pytest.mark.parametrize(
        ("hour", "lane"),
        [
            ("confirmed", "human"),
            ("own_turn", "name_card"),
            ("voice_match", "voice_match"),
            ("transcript", "transcript_inference"),
            ("other", None),
        ],
    )
    def test_name_sources_map_onto_the_lane_vocabulary(self, hour, lane):
        assert vr.name_source_for(hour) == lane
