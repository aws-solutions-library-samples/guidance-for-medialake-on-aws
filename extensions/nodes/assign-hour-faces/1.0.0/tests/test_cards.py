"""Live card + face pairs (person-faces)."""

from __future__ import annotations

import cards
from cooccurrence import Turn

TURNS = [Turn("H1", 0, 30_000), Turn("H2", 30_000, 60_000)]


def _faces(**by_time: dict) -> dict:
    return {str(k[1:]): v for k, v in by_time.items()}


def test_the_frame_time_comes_from_the_filmstrip_key():
    frame = {"frameUri": "s3://d/tenant/t/assets/h/representations/r/ocr/00012000.jpg", "time": 99}
    assert cards.frame_time_ms(frame) == 12_000
    assert cards.frame_time_ms({"time": 3.5}) == 3500


def test_two_card_frames_with_one_dominant_face_pair():
    readings = [{"t_ms": 4000, "name": "Dana Reyes"}, {"t_ms": 8000, "name": "dana  reyes"}]
    frame_faces = {"4000": {"F1": 0.1}, "8000": {"F1": 0.1, "F2": 0.01}}
    (pair,) = cards.pairs(readings, TURNS, frame_faces, 2000)
    assert (pair.speaker, pair.face, pair.frames) == ("H1", "F1", 2)


def test_one_card_frame_is_not_enough_and_the_first_second_is_ignored():
    readings = [{"t_ms": 4000, "name": "Dana Reyes"}, {"t_ms": 30_500, "name": "Dana Reyes"}]
    frame_faces = {"4000": {"F1": 0.1}, "30000": {"F1": 0.1}}
    assert cards.pairs(readings, TURNS, frame_faces, 2000) == []


def test_a_name_on_two_faces_pairs_with_neither():
    readings = [{"t_ms": t, "name": "Dana Reyes"} for t in (2000, 4000, 34_000, 36_000)]
    frame_faces = {
        "2000": {"F1": 0.1},
        "4000": {"F1": 0.1},
        "34000": {"F2": 0.1},
        "36000": {"F2": 0.1},
    }
    assert cards.pairs(readings, TURNS, frame_faces, 2000) == []


def test_readings_keep_only_read_cards_and_merge_without_duplicates():
    frames = [
        {"frameUri": "x/ocr/00002000.jpg", "analysis": {"nameCard": True, "name": "Dana Reyes"}},
        {"frameUri": "x/ocr/00004000.jpg", "analysis": {"nameCard": False, "name": "Nobody"}},
    ]
    new = cards.readings(frames)
    assert new == [{"t_ms": 2000, "name": "Dana Reyes"}]
    assert cards.merge_readings(new, new) == new
