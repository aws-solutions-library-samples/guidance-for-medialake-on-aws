"""Time-aligned lane comparison: two producers never share segment ids."""

from __future__ import annotations

from domain.lane_compare import compare_lane_versions


def _row(sid, start, end, **payload):
    return {"segment_id": sid, "start_ms": start * 1000, "end_ms": end * 1000, "payload": payload}


def test_pairs_by_overlap_and_reports_drift_and_field_agreement():
    a = [
        _row("a1", 0, 60, label="x", storyType="report", people=["Lee", "Joe"], summary="s" * 200),
        _row("a2", 60, 120, label="y", storyType="analysis"),
        _row("a3", 300, 310, label="z"),
    ]
    b = [
        _row("b1", 2, 58, label="p", storyType="report", people=["joe", "lee"], summary="t" * 200),
        _row("b2", 61, 125, label="q", storyType="interview"),
        _row("b3", 500, 520, label="r"),
    ]
    report = compare_lane_versions(a, b)
    s = report["summary"]
    assert (s["matched"], s["onlyA"], s["onlyB"]) == (2, 1, 1)
    first = report["matched"][0]
    assert first["a"]["segmentId"] == "a1" and first["b"]["segmentId"] == "b1"
    assert first["startDriftSeconds"] == 2.0 and first["endDriftSeconds"] == 2.0
    # Lists compare as sets, case-insensitively; prose is only "present on both".
    assert first["fields"] == {"people": "agree", "storyType": "agree", "summary": "both"}
    assert report["matched"][1]["fields"]["storyType"] == "differ"
    assert report["fields"]["storyType"] == {
        "agree": 1,
        "differ": 1,
        "both": 0,
        "onlyA": 0,
        "onlyB": 0,
    }
    # Prose present on both sides is NOT agreement.
    assert report["fields"]["summary"]["both"] == 1
    assert report["fields"]["summary"]["agree"] == 0


def test_a_small_overlap_is_not_a_match():
    report = compare_lane_versions([_row("a", 0, 100)], [_row("b", 90, 200)], min_iou=0.3)
    assert report["summary"]["matched"] == 0


def test_each_row_is_used_once_best_pair_first():
    a = [_row("a", 0, 100)]
    b = [_row("b1", 0, 50), _row("b2", 0, 98)]
    report = compare_lane_versions(a, b)
    assert report["matched"][0]["b"]["segmentId"] == "b2"
    assert [r["segmentId"] for r in report["onlyB"]] == ["b1"]


def test_empty_sides():
    assert compare_lane_versions([], [])["summary"]["meanIou"] is None
