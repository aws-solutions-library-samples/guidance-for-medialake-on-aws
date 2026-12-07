"""The face-cluster registry's matching thresholds (person-faces)."""

from __future__ import annotations

from domain import face_registry as fr


class TestDecide:
    def test_two_crops_at_95_with_a_lead_match(self):
        decision = fr.decide({"fc_1": [97.0, 96.0, 70.0], "fc_2": [80.0]}, crops=3)
        assert decision.action == "match"
        assert decision.cluster == "fc_1"

    def test_one_crop_at_95_is_mint_and_propose(self):
        decision = fr.decide({"fc_1": [98.0]}, crops=3)
        assert decision.action == "mint_propose"
        assert decision.cluster == "fc_1"

    def test_no_lead_is_mint_and_propose(self):
        decision = fr.decide({"fc_1": [97.0, 96.5, 96.0], "fc_2": [96.0, 95.5, 95.0]}, crops=3)
        assert decision.action == "mint_propose"

    def test_the_90_to_95_band_proposes(self):
        assert fr.decide({"fc_1": [92.0, 91.0, 90.5]}, crops=3).action == "mint_propose"

    def test_below_90_mints(self):
        assert fr.decide({"fc_1": [88.0, 85.0]}, crops=3).action == "mint"

    def test_no_candidates_mints(self):
        assert fr.decide({}, crops=3).action == "mint"

    def test_an_excluded_cluster_is_never_taken(self):
        decision = fr.decide({"fc_1": [99.0, 99.0, 99.0]}, crops=3, excluded={"fc_1"})
        assert decision.action == "mint"


class TestOneToOne:
    def test_two_faces_of_one_frame_never_take_one_cluster(self):
        entries = [{"key": "a/F1", "screen_ms": 9000}, {"key": "a/F2", "screen_ms": 5000}]
        scored = {"a/F1": {"fc_1": [99.0, 99.0, 99.0]}, "a/F2": {"fc_1": [98.0, 98.0, 98.0]}}
        decisions = fr.assign_one_to_one(
            entries, scored, {"a/F1": 3, "a/F2": 3}, {}, {fr.pair_key("a/F1", "a/F2")}
        )
        assert decisions["a/F1"].action == "match"
        assert decisions["a/F2"].action != "match"


class TestEvidence:
    def test_three_usable_crops_and_four_seconds(self):
        crops = [{"quality": {"height_px": 120, "yaw": 5, "sharpness": 60}}] * 3
        assert fr.enough_evidence(crops, 4000)
        assert not fr.enough_evidence(crops, 3999)

    def test_a_small_or_turned_crop_is_not_usable(self):
        assert not fr.usable_crop({"quality": {"height_px": 60}})
        assert not fr.usable_crop({"quality": {"yaw": 50}})
        assert not fr.usable_crop({"quality": {"sharpness": 20}})
        assert fr.usable_crop({})


class TestCap:
    def test_the_newest_contributions_keep_twelve_vectors(self):
        rows = [
            {"SK": f"c{i}", "seen_at": f"2026-01-{i + 1:02d}", "face_ids": ["a", "b", "c"]}
            for i in range(6)
        ]
        kept, dropped = fr.cap_vectors(rows)
        assert sum(len(r["face_ids"]) for r in kept) == 12
        assert {r["SK"] for r in dropped} == {"c0", "c1"}
