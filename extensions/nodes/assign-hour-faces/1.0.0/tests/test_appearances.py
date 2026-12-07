"""The live appearances.people rows and their precedence."""

from __future__ import annotations

import appearances as ap


def test_precedence_human_then_card_then_identify_then_bound():
    d = ap.FaceDecision(face="F1", human="p-h", card_person="p-c", card_name="Card", identify_person="p-i",
                        identify_score=99.5, bound_person="p-b", bound_via="card", persistent=True)  # fmt: skip
    assert d.decide()[0] == "p-h" and d.decide()[2] == "human"
    assert d.conflicts == ["p-b", "p-c", "p-i"]
    d = ap.FaceDecision(
        face="F1", identify_person="p-i", identify_score=98.0, bound_person="p-b", bound_via="voice"
    )
    assert d.decide() == ("p-b", "", "voice_face_match")


def test_unnamed_faces_are_global_under_persistent_and_scoped_otherwise():
    assert ap.FaceDecision(face="F3", global_face_id="fc_7", number=7, persistent=True).decide() == (
        "", "Face 7", "machine_recurrence")  # fmt: skip
    assert ap.FaceDecision(face="F3").decide() == ("", "Face F3", "none")


def test_rows_merge_gaps_up_to_four_seconds_and_skip_short_faces():
    faces = {
        "F1": {"frames": [[0, 10_000], [14_000, 20_000], [40_000, 50_000]], "screen_ms": 30_000},
        "F2": {"frames": [[0, 2000]], "screen_ms": 2000},
    }
    people = {"F1": {"personId": "p-1", "nameSource": "name_card", "confidence": 1.0}}
    rows = ap.desired_rows(faces, people, assignment_id="a" * 16, interval_ms=2000, to_ms=60_000)
    assert [(r["start_ms"], r["end_ms"]) for r in rows] == [(0, 22_000), (40_000, 52_000)]
    assert all(r["personId"] == "p-1" and "label" not in r for r in rows)


def test_the_slice_starts_at_the_first_row_that_differs():
    rows = [
        {
            "start_ms": 0,
            "end_ms": 10_000,
            "hourFaceId": "F1",
            "label": "Face F1",
            "nameSource": "none",
        },
        {
            "start_ms": 20_000,
            "end_ms": 30_000,
            "hourFaceId": "F1",
            "label": "Face F1",
            "nameSource": "none",
        },
    ]
    existing = [dict(rows[0]), {**rows[1], "label": "Face F2"}]
    route, result = ap.diff_slice(rows, existing)
    assert route == "write" and result["from_ms"] == 20_000
    assert ap.diff_slice(rows, [dict(r) for r in rows])[0] == "skip"


def test_an_earlier_overlapping_face_is_not_sent_again():
    # F1 is on screen [0, 200 s] and has finished; F2 joined at 100 s and its label changed.
    f1 = {
        "start_ms": 0,
        "end_ms": 200_000,
        "hourFaceId": "F1",
        "label": "Face F1",
        "nameSource": "none",
    }
    f2 = {
        "start_ms": 100_000,
        "end_ms": 300_000,
        "hourFaceId": "F2",
        "label": "Face F2",
        "nameSource": "none",
    }
    existing = [dict(f1), {**f2, "label": "Face 9"}]
    route, result = ap.diff_slice([f1, f2], existing)
    assert route == "write" and result["from_ms"] == 100_000
    assert [r["hourFaceId"] for r in result["items"]] == ["F2"]


def test_lane_items_round_trip_through_existing_rows():
    row = {"start_ms": 2000, "end_ms": 6000, "hourFaceId": "F1", "label": "Face F1", "nameSource": "none",
           "faceAssignmentId": "a" * 16}  # fmt: skip
    item = ap.lane_item(row)
    assert ap.existing_rows([{"timeRange": item["timeRange"], "payload": item}]) == [row]


def test_the_decision_basis_is_finer_than_the_name_source():
    d = ap.FaceDecision(face="F1", identify_person="p-i", identify_score=99.5)
    assert d.decide()[2] == "collection_match" and d.basis == "identify"
    d = ap.FaceDecision(face="F1", bound_person="p-b", bound_via="confirmed")
    assert d.decide()[2] == "collection_match" and d.basis == "cluster_confirmed"
    d = ap.FaceDecision(face="F1", bound_person="p-b", bound_via="voice")
    d.decide()
    assert d.basis == "cluster_voice"
    d = ap.FaceDecision(face="F1")
    d.decide()
    assert d.basis == "unnamed"


def test_the_hour_decision_names_the_rows_first():
    faces = {"F1": {"frames": [[0, 10_000]], "screen_ms": 10_000}}
    people = {"F1": {"label": "Face 4", "nameSource": "machine_recurrence", "globalFaceId": "fc_4"}}
    rows = ap.desired_rows(
        faces, people, assignment_id="a" * 16, interval_ms=2000, to_ms=60_000,
        decided={"F1": {"nameSource": "human", "personId": "p-h"}},
    )  # fmt: skip
    assert rows[0]["personId"] == "p-h" and rows[0]["nameSource"] == "human"
    assert rows[0]["globalFaceId"] == "fc_4" and rows[0]["confidence"] == 1.0
    assert "label" not in rows[0]


def test_without_a_decision_the_assign_step_names_the_rows():
    assigned = {"personId": "p-i", "nameSource": "collection_match", "confidence": 0.995}
    assert ap.on_screen(assigned, None) == assigned
    assert ap.on_screen(assigned, {"nameSource": "collection_match", "personId": "p-i"}) == assigned
