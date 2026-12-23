"""The ``has-participant`` link this node writes carries only keys the type accepts.

The Entity Service refuses a link metadata key that the relationship type does not declare
(``ENT_EDGE_METADATA_INVALID``). This node builds its link payload in code, so no walk of
shipped JSON sees it; the payload is checked here against the shipped relationship types.
"""

from __future__ import annotations

from _link_contract import illegal_keys
from handler import participant_link_action


def test_the_face_matched_participant_link_sends_only_legal_keys():
    action = participant_link_action("face-1", "interview-1", "person-1", "SPEAKER_00")
    payload = action["payload"]
    assert action["type"] == "addRelationship"
    assert payload["relationshipType"] == "has-participant"
    assert payload["metadata"] == {
        "evidenceModality": "face",
        "speakerId": "SPEAKER_00",
        "nameSource": "face_match",
    }
    assert illegal_keys(payload["relationshipType"], payload["metadata"]) == []
