"""The face-cluster registry's safeguards (person-faces) and merges."""

from __future__ import annotations

from domain import face_registry as fr


def _cluster(cid: str, **extra):
    return {"cluster_id": cid, "vector_count": 6, **extra}


class TestIdentityConflict:
    def test_two_bound_persons_differ(self):
        assert fr.identity_conflict({"person_id": "p1"}, {"person_id": "p2"}) == "people_differ"

    def test_card_names_that_fold_differently_differ(self):
        assert (
            fr.identity_conflict({"evidence_names": ["Ann Lee"]}, {"evidence_names": ["Bo Kim"]})
            == "names_differ"
        )

    def test_names_that_fold_equal_agree(self):
        assert (
            fr.identity_conflict({"evidence_names": ["Ann  Lee"]}, {"evidence_names": ["ann lee"]})
            == ""
        )


class TestMergePass:
    def test_a_clear_neighbour_at_97_with_six_vectors_merges(self):
        verdict = fr.merge_candidates(
            _cluster("fc_1"), [(_cluster("fc_2"), [98.0, 97.5, 97.0])], set()
        )
        assert (verdict.action, verdict.other) == ("merge", "fc_2")

    def test_a_cannot_linked_neighbour_is_only_proposed(self):
        verdict = fr.merge_candidates(
            _cluster("fc_1"), [(_cluster("fc_2"), [98.0, 97.5, 97.0])], {"fc_2"}
        )
        assert verdict.action == "propose"

    def test_a_name_conflict_is_proposed_not_merged(self):
        verdict = fr.merge_candidates(
            _cluster("fc_1", person_id="p1"),
            [(_cluster("fc_2", person_id="p2"), [99.0, 99.0])],
            set(),
        )
        assert (verdict.action, verdict.kind) == ("propose", "name_conflict")

    def test_the_band_proposes(self):
        verdict = fr.merge_candidates(_cluster("fc_1"), [(_cluster("fc_2"), [93.0, 92.0])], set())
        assert (verdict.action, verdict.kind) == ("propose", "same_face")

    def test_too_few_vectors_proposes(self):
        verdict = fr.merge_candidates(
            _cluster("fc_1", vector_count=2),
            [(_cluster("fc_2", vector_count=2), [99.0, 99.0])],
            set(),
        )
        assert verdict.action == "propose"


class TestTombstones:
    def test_follow_reaches_the_survivor(self):
        rows = {
            "fc_1": {"status": "merged", "merged_into": "fc_2"},
            "fc_2": {"status": "active"},
        }
        assert fr.follow("fc_1", rows)[0] == "fc_2"

    def test_a_cycle_is_unknown(self):
        rows = {
            "fc_1": {"status": "merged", "merged_into": "fc_2"},
            "fc_2": {"status": "merged", "merged_into": "fc_1"},
        }
        assert fr.follow("fc_1", rows)[1] is None

    def test_the_older_cluster_survives(self):
        keep, lost = fr.survivor(
            {"cluster_id": "fc_9", "first_seen_at": "2026-01-01", "number": 9},
            {"cluster_id": "fc_2", "first_seen_at": "2026-02-01", "number": 2},
        )
        assert (keep["cluster_id"], lost["cluster_id"]) == ("fc_9", "fc_2")


class TestVoiceBind:
    def test_a_second_scope_binds(self):
        evidence, ready = fr.record_voice_scope({}, "p1", "hour-a")
        assert not ready
        evidence, ready = fr.record_voice_scope(evidence, "p1", "hour-a")
        assert not ready
        _evidence, ready = fr.record_voice_scope(evidence, "p1", "hour-b")
        assert ready
