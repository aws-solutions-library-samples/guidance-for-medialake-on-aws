"""IoU tracking within the hour, continued run to run."""

from __future__ import annotations

import tracks

BOX = {"Left": 0.4, "Top": 0.2, "Width": 0.2, "Height": 0.3}
OTHER = {"Left": 0.05, "Top": 0.2, "Width": 0.15, "Height": 0.25}


def _det(t: int, box: dict) -> dict:
    return {"t_ms": t, "box": dict(box)}


def test_consecutive_overlapping_boxes_are_one_track_and_two_people_are_two():
    dets = [_det(0, BOX), _det(0, OTHER), _det(2000, BOX), _det(2000, OTHER)]
    out = tracks.track_detections(dets, {}, 1, 2000)
    assert out.track_of[0] == out.track_of[2]
    assert out.track_of[1] == out.track_of[3]
    assert out.track_of[0] != out.track_of[1]
    assert out.new_tracks == ["T1", "T2"]


def test_a_track_continues_from_the_previous_runs_open_tracks():
    out = tracks.track_detections([_det(4000, BOX)], {"T7": {"t_ms": 2000, "box": BOX}}, 8, 2000)
    assert out.track_of == ["T7"]
    assert out.extended == ["T7"] and out.new_tracks == []


def test_a_track_too_far_behind_is_closed():
    out = tracks.track_detections([_det(20_000, BOX)], {"T7": {"t_ms": 2000, "box": BOX}}, 8, 2000)
    assert out.track_of == ["T8"]
    assert "T7" not in out.open_tracks


def test_a_shot_cut_in_the_same_place_starts_a_new_track():
    # 1.0.3: a fixed news inset puts the next guest where the last one sat (a test deployment).
    same, near, cut = "0" * 16, "000000000000ffff", "ffffffffff000000"
    dets = [
        {**_det(0, BOX), "region_hash": same},
        {**_det(2000, BOX), "region_hash": near},  # 16 bits: the same person moving
        {**_det(4000, BOX), "region_hash": cut},  # far from the last: a cut
    ]
    out = tracks.track_detections(dets, {}, 1, 2000)
    assert out.track_of == ["T1", "T1", "T2"]
    assert out.open_tracks["T2"]["hash"] == cut


def test_an_unhashed_region_is_a_cut_and_a_carried_track_without_a_hash_continues():
    out = tracks.track_detections([{**_det(4000, BOX), "region_hash": ""}], {"T7": {"t_ms": 2000, "box": BOX, "hash": "0" * 16}}, 8, 2000)
    assert out.track_of == ["T8"]
    out = tracks.track_detections([{**_det(4000, BOX), "region_hash": "0" * 16}], {"T7": {"t_ms": 2000, "box": BOX}}, 8, 2000)
    assert out.track_of == ["T7"]
