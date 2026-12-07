"""``shared_utilities.node_conditions`` conforms to ``contracts/node-conditions``.

Every case of ``fixtures/cases.json`` runs here and in the frontend's
``nodeConditions.test.ts``; a case that passes in one runtime and fails in the other is a
drift between the two evaluators.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import jsonschema
import pytest
from shared_utilities.node_conditions import (
    ConditionError,
    Derived,
    FieldIn,
    NotOf,
    derive,
    evaluate,
    fires,
    parse_condition,
    parse_derived,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CONTRACT = _REPO_ROOT / "contracts" / "node-conditions"
_SCHEMA = json.loads((_CONTRACT / "condition.schema.json").read_text())
_FIXTURES = json.loads((_CONTRACT / "fixtures" / "cases.json").read_text())


def _ids(cases: list[dict]) -> list[str]:
    return [c["name"] for c in cases]


@pytest.mark.parametrize("case", _FIXTURES["cases"], ids=_ids(_FIXTURES["cases"]))
def test_evaluate(case: dict) -> None:
    assert evaluate(case["condition"], case["values"], case["defaults"]) is case["expected"]


@pytest.mark.parametrize("case", _FIXTURES["cases"], ids=_ids(_FIXTURES["cases"]))
def test_every_valid_condition_matches_the_schema(case: dict) -> None:
    jsonschema.validate(case["condition"], _SCHEMA)


@pytest.mark.parametrize("case", _FIXTURES["invalid"], ids=_ids(_FIXTURES["invalid"]))
def test_parse_refuses(case: dict) -> None:
    with pytest.raises(ConditionError):
        parse_condition(case["condition"])


@pytest.mark.parametrize(
    "case", _FIXTURES["derived"]["cases"], ids=_ids(_FIXTURES["derived"]["cases"])
)
def test_derive(case: dict) -> None:
    spec = _FIXTURES["derived"]["spec"]
    value, _reason = derive(spec, case["values"], _FIXTURES["derived"]["defaults"])
    assert value == case["expected_value"]


@pytest.mark.parametrize("case", _FIXTURES["fires"], ids=_ids(_FIXTURES["fires"]))
def test_fires(case: dict) -> None:
    assert fires(case["port"], case["values"], case["defaults"]) is case["expected"]


def test_limits_match_the_contract() -> None:
    from shared_utilities import node_conditions

    assert _FIXTURES["limits"] == {
        "maxDepth": node_conditions.MAX_CONDITION_DEPTH,
        "maxLeaves": node_conditions.MAX_CONDITION_LEAVES,
    }


def test_decimal_defaults_from_dynamodb_compare_as_numbers() -> None:
    assert evaluate({"field": "n", "equals": 1}, {}, {"n": Decimal("1.0")})
    assert not evaluate({"field": "flag", "equals": 1}, {"flag": True}, {})


def test_dump_writes_in_and_not_without_by_alias() -> None:
    """The seeder dumps without ``by_alias``: the stored row must still say ``in`` and ``not``."""
    parsed = parse_condition({"not": {"field": "modality", "in": ["video", "audio"]}})
    assert isinstance(parsed, NotOf)
    assert isinstance(parsed.not_, FieldIn)
    dumped = parsed.model_dump()
    assert dumped == {"not": {"field": "modality", "in": ["video", "audio"]}}
    jsonschema.validate(dumped, _SCHEMA)


def test_parse_derived_accepts_both_casings_and_refuses_a_missing_reason() -> None:
    spec = _FIXTURES["derived"]["spec"]
    camel = {**spec, "shownUnder": spec["shown_under"]}
    del camel["shown_under"]
    assert isinstance(parse_derived(camel), Derived)
    assert parse_derived(camel).shown_under == "modality"
    with pytest.raises(ConditionError):
        parse_derived({"rules": [], "otherwise": {"value": "x"}})
