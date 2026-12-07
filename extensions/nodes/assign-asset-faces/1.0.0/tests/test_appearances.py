"""On-screen precedence (person-faces) and the celebrity rule (U6)."""

from appearances import FaceDecision, rows


def _row(cluster: str, **payload):
    return {"timeRange": {}, "payload": {"clusterId": cluster, "nameSource": "none", **payload}}


def test_a_celebrity_vote_never_names():
    out = rows(
        [_row("cl-0000", label="Famous Person", nameSource="celebrity_vote", celebrityVote={"name": "Famous Person"})],
        {},
        assignment_id="a" * 24,
    )
    payload = out[0]["payload"]
    assert "label" not in payload
    assert payload["nameSource"] == "none"
    assert payload["celebrityVote"]["name"] == "Famous Person"


def test_human_beats_card_beats_identify():
    decision = FaceDecision(face="F1", cluster_id="cl-0000", human="p-h", card_person="p-c", identify_person="p-i", identify_score=99.5)
    person, _label, source = decision.decide()
    assert (person, source) == ("p-h", "human")
    assert decision.conflicts == ["p-c", "p-i"]


def test_identify_at_99_is_collection_match():
    decision = FaceDecision(face="F1", cluster_id="cl-0000", identify_person="p-i", identify_name="Ann", identify_score=99.2)
    assert decision.decide() == ("p-i", "Ann", "collection_match")


def test_a_voice_bound_cluster_is_voice_face_match():
    decision = FaceDecision(face="F1", cluster_id="cl-0000", bound_person="p-v", bound_name="Ann", bound_via="voice")
    assert decision.decide() == ("p-v", "Ann", "voice_face_match")


def test_an_unnamed_global_face_is_machine_recurrence():
    decision = FaceDecision(face="F2", cluster_id="cl-0001", global_face_id="fc_7", number=7, persistent=True)
    assert decision.decide() == ("", "Face 7", "machine_recurrence")


def test_hour_only_labels_by_scope_face():
    decision = FaceDecision(face="F2", cluster_id="cl-0001")
    assert decision.decide() == ("", "Face F2", "none")


def test_rows_carry_the_face_fields():
    decision = FaceDecision(face="F1", cluster_id="cl-0000", global_face_id="fc_3", number=3, persistent=True)
    out = rows([_row("cl-0000")], {"cl-0000": decision}, assignment_id="b" * 24)
    payload = out[0]["payload"]
    assert payload["hourFaceId"] == "F1"
    assert payload["globalFaceId"] == "fc_3"
    assert payload["faceAssignmentId"] == "b" * 24
    assert "personId" not in payload
