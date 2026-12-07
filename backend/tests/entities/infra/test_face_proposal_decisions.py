"""The entities and Reviews per-kind rules agree on face proposals (person-faces)."""

from __future__ import annotations

import pytest
from infra.identity_proposal_apply import allowed_decisions


@pytest.mark.parametrize(
    ("kind", "row", "expected"),
    [
        ("face.same_face", {"a": "fc_1", "b": "fc_2"}, ["merge", "keep_distinct", "dismiss"]),
        ("face.same_face", {"a": "fc_1", "b": ""}, ["dismiss"]),
        ("face.bind_conflict", {"a": "fc_1", "b": "fc_2"}, ["bind_to", "keep_distinct", "dismiss"]),
        ("face.name_conflict", {"a": "fc_1"}, ["bind_to", "dismiss"]),
        ("face.match", {"a": "fc_1", "b": "person-1"}, ["confirm", "bind_to", "reject", "dismiss"]),
        ("face.voice_bind", {"a": "fc_1", "b": "person-1"}, ["confirm", "reject", "dismiss"]),
    ],
)
def test_face_kinds(kind, row, expected):
    assert allowed_decisions(kind, row) == expected
