"""The node manifest ``state`` block (pipeline)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from nodes.domain.models import NodeStateDeclaration


def test_full_declaration_parses():
    decl = NodeStateDeclaration.model_validate(
        {
            "trigger": {"access": "read"},
            "pipeline": [
                {"slot": "hour", "access": "read_write"},
                {"slot": "names", "access": "read", "sensitive": True},
            ],
            "step": {"access": "read_write", "schema_version": 2, "sensitive": True},
            "execution": {"access": "read_write"},
        }
    )
    assert [s.slot for s in decl.pipeline] == ["hour", "names"]
    assert decl.step is not None and decl.step.schema_version == 2
    dumped = decl.model_dump(mode="json", exclude_none=True)
    assert dumped["pipeline"][1] == {
        "slot": "names",
        "access": "read",
        "sensitive": True,
        "optional": False,
    }


def test_a_slot_may_be_optional():
    decl = NodeStateDeclaration.model_validate(
        {"pipeline": [{"slot": "names", "access": "read_write", "optional": True}]}
    )
    assert decl.pipeline[0].optional is True
    assert decl.model_dump(mode="json", exclude_none=True)["pipeline"][0]["optional"] is True


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"pipeline": [{"slot": "a", "access": "read"}, {"slot": "a", "access": "read"}]},
        {"pipeline": [{"slot": "Bad Slot", "access": "read"}]},
        {"trigger": {"access": "read_write"}},
        {"step": {"access": "write"}},
        {"step": {"access": "read", "schemaVersion": 1}},
        {"shared": {}},
    ],
)
def test_refusals(raw):
    with pytest.raises(ValidationError):
        NodeStateDeclaration.model_validate(raw)
