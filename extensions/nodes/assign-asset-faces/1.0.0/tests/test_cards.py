"""Card + face pairs (person-faces)."""

from cards import card_times, pairs
from cooccurrence import Turn


def test_card_times_are_turn_start_plus_offsets_inside_the_turn():
    turns = [Turn("spk_0", 0, 10_000)]
    assert card_times(turns, "spk_0", (3.0, 7.0, 12.0)) == [3_000, 7_000]


def test_an_own_turn_card_pairs_with_the_dominant_face_on_two_card_times():
    turns = [Turn("spk_0", 0, 15_000)]
    frames = [(t * 1000, {"F1": 0.2}) for t in range(0, 15)]
    found = pairs(
        [{"speaker_id": "spk_0", "name_on_screen": "Jane Doe", "name_on_screen_origin": "own_turn"}],
        turns,
        frames,
    )
    assert [(p.speaker, p.name, p.face, p.frames) for p in found] == [("spk_0", "Jane Doe", "F1", 3)]


def test_a_cross_turn_card_never_pairs():
    turns = [Turn("spk_0", 0, 15_000)]
    frames = [(t * 1000, {"F1": 0.2}) for t in range(0, 15)]
    found = pairs(
        [{"speaker_id": "spk_0", "name_on_screen": "Jane Doe", "name_on_screen_origin": "cross_turn"}],
        turns,
        frames,
    )
    assert found == []


def test_one_card_time_is_not_a_pair():
    turns = [Turn("spk_0", 0, 5_000)]
    frames = [(t * 1000, {"F1": 0.2}) for t in range(0, 5)]
    found = pairs(
        [{"speaker_id": "spk_0", "name_on_screen": "Jane Doe", "name_on_screen_origin": "own_turn"}],
        turns,
        frames,
    )
    assert found == []
