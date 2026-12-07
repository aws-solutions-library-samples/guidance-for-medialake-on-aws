"""``visible_when``: one value (``equals``) or several (``in``), and how it is stored."""

from __future__ import annotations

import pytest

from shared_utilities.parameters import Parameter, VisibleWhen


def test_equals_and_in_round_trip() -> None:
    one = VisibleWhen.model_validate({"field": "mode", "equals": "page"})
    many = VisibleWhen.model_validate({"field": "mode", "in": ["cursor", "page"]})
    assert one.model_dump(mode="json") == {"field": "mode", "equals": "page"}
    # Stored as `in`, never the Python name, and with no null half.
    assert many.model_dump(mode="json", exclude_none=True) == {
        "field": "mode",
        "in": ["cursor", "page"],
    }


@pytest.mark.parametrize(
    "raw",
    [{"field": "mode"}, {"field": "mode", "equals": "a", "in": ["b"]}, {"field": "mode", "in": []}],
)
def test_exactly_one_non_empty_condition(raw) -> None:
    with pytest.raises(ValueError):
        VisibleWhen.model_validate(raw)


def test_false_is_a_value_not_absence() -> None:
    assert VisibleWhen.model_validate({"field": "on", "equals": False}).equals is False


def test_a_parameter_dumps_its_rule_by_its_manifest_name() -> None:
    p = Parameter.model_validate(
        {"name": "x", "type": "text", "label": "X", "visible_when": {"field": "mode", "in": ["a"]}}
    )
    assert p.model_dump(mode="json", exclude_none=True)["visible_when"] == {
        "field": "mode",
        "in": ["a"],
    }
