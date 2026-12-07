"""Joining a new track to an hour face, and crop choice."""

from __future__ import annotations

import hour_cluster as hc


def test_a_strong_hit_joins():
    assert hc.join_face([("T1", 93.0)], {"T1": "F1"}, set()) == ("F1", 93.0)


def test_two_weak_hits_on_one_face_join_but_two_on_different_faces_do_not():
    assert hc.join_face([("T1", 80.0), ("T2", 78.0)], {"T1": "F1", "T2": "F1"}, set())[0] == "F1"
    assert hc.join_face([("T1", 80.0), ("T2", 78.0)], {"T1": "F1", "T2": "F2"}, set())[0] == ""


def test_never_joins_a_face_seen_in_the_same_frame():
    assert hc.join_face([("T1", 99.0)], {"T1": "F1"}, {"F1"})[0] == ""


def test_crops_follow_the_registry_geometry_and_take_the_tallest_first():
    dets = [
        {"t_ms": 0, "height_px": 60, "yaw": 0, "sharpness": 90},
        {"t_ms": 2000, "height_px": 150, "yaw": 10, "sharpness": 60},
        {"t_ms": 4000, "height_px": 120, "yaw": 50, "sharpness": 60},
        {"t_ms": 6000, "height_px": 110, "yaw": 0, "sharpness": 20},
        {"t_ms": 8000, "height_px": 100, "yaw": 0, "sharpness": 70},
    ]
    assert [d["t_ms"] for d in hc.pick_crops(dets, 3, 80.0)] == [2000, 6000, 8000]
    # 1.0.2 defaults: 120 px and two crops.
    assert [d["t_ms"] for d in hc.pick_crops(dets)] == [2000]


def test_a_grid_cell_sharpness_never_rejects_a_crop():
    # Real broadcast faces measure about 2 on a 30-frame grid (live validation, a test deployment).
    dets = [{"t_ms": t, "height_px": 100, "yaw": 0, "sharpness": 2.5} for t in (0, 2000, 4000)]
    assert len(hc.pick_crops(dets, 3, 80.0)) == 3
