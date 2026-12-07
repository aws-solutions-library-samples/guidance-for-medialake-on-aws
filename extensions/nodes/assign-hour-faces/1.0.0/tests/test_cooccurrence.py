"""The co-occurrence rule (person-faces) on synthetic frames."""

from cooccurrence import Turn, dominant_face, evidence


def _frames(spec: list[tuple[int, dict[str, float]]]) -> list[tuple[int, dict[str, float]]]:
    return sorted(spec)


def _every_second(
    start_s: int, end_s: int, faces: dict[str, float]
) -> list[tuple[int, dict[str, float]]]:
    return [(t * 1000, dict(faces)) for t in range(start_s, end_s)]


class TestDominance:
    def test_only_face_is_dominant(self):
        assert dominant_face({"F1": 0.01}) == "F1"

    def test_largest_face_at_one_and_a_half_times_is_dominant(self):
        # Exactly 1.5x in binary floating point: 0.15 / 0.10 is stored as just under 1.5.
        assert dominant_face({"F1": 0.375, "F2": 0.25}) == "F1"

    def test_two_comparable_faces_have_no_dominant(self):
        assert dominant_face({"F1": 0.12, "F2": 0.10}) == ""


class TestEvidence:
    def test_a_face_dominating_most_of_a_speakers_turns_is_evidence(self):
        turns = [
            Turn("spk_0", 0, 10_000),
            Turn("spk_1", 10_000, 20_000),
            Turn("spk_0", 20_000, 30_000),
        ]
        frames = _frames(
            _every_second(0, 10, {"F1": 0.2})
            + _every_second(10, 20, {"F2": 0.2})
            + _every_second(20, 30, {"F1": 0.2})
        )
        found = evidence(turns, frames)
        assert found["spk_0"].face == "F1"
        assert found["spk_0"].dominant_turns == 2

    def test_one_turn_is_not_enough(self):
        turns = [Turn("spk_0", 0, 10_000), Turn("spk_1", 10_000, 20_000)]
        frames = _frames(_every_second(0, 10, {"F1": 0.2}) + _every_second(10, 20, {"F2": 0.2}))
        assert evidence(turns, frames)["spk_0"].face == ""

    def test_a_reaction_shot_in_other_turns_disqualifies(self):
        """F1 appears in more than 5 % of the other speaker's frames: not evidence."""
        turns = [
            Turn("spk_0", 0, 10_000),
            Turn("spk_1", 10_000, 20_000),
            Turn("spk_0", 20_000, 30_000),
        ]
        frames = _frames(
            _every_second(0, 10, {"F1": 0.2})
            + _every_second(10, 20, {"F2": 0.2, "F1": 0.05})
            + _every_second(20, 30, {"F1": 0.2})
        )
        found = evidence(turns, frames)["spk_0"]
        assert found.face == ""
        assert found.reason == "no_face_qualifies"

    def test_two_qualifying_faces_give_none(self):
        turns = [
            Turn("spk_0", 0, 10_000),
            Turn("spk_0", 10_000, 20_000),
            Turn("spk_0", 20_000, 30_000),
            Turn("spk_0", 30_000, 40_000),
        ]
        frames = _frames(_every_second(0, 20, {"F1": 0.2}) + _every_second(20, 40, {"F2": 0.2}))
        found = evidence(turns, frames)["spk_0"]
        assert found.face == ""

    def test_frames_at_turn_edges_are_ignored(self):
        """The first and last second of a turn are a cutaway risk and are not counted."""
        turns = [Turn("spk_0", 0, 3_000), Turn("spk_0", 10_000, 13_000)]
        frames = _frames(
            [(0, {"F9": 0.2}), (1_000, {"F1": 0.2}), (2_000, {"F1": 0.2}), (3_000, {"F9": 0.2})]
            + [
                (10_000, {"F9": 0.2}),
                (11_000, {"F1": 0.2}),
                (12_000, {"F1": 0.2}),
                (13_000, {"F9": 0.2}),
            ]
        )
        assert evidence(turns, frames)["spk_0"].face == "F1"
