"""Conformance for contracts/entity-activity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

DIR = Path(__file__).resolve().parent.parent / "entity-activity"
NAMES = ("activity", "core-versions", "core-version-diff")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", NAMES)
def test_schema_is_valid_draft2020(name):
    Draft202012Validator.check_schema(_load(DIR / f"{name}.schema.json"))


@pytest.mark.parametrize("name", NAMES)
def test_fixture_conforms(name):
    schema = _load(DIR / f"{name}.schema.json")
    Draft202012Validator(schema).validate(_load(DIR / "fixtures" / f"{name}.valid.json"))


def test_activity_id_must_pair_operation_and_entity():
    validator = Draft202012Validator(_load(DIR / "activity.schema.json"))
    bad = {**_load(DIR / "fixtures" / "activity.valid.json"), "activityId": "op-5d1c"}
    assert list(validator.iter_errors(bad))


def test_unknown_kind_is_rejected():
    validator = Draft202012Validator(_load(DIR / "activity.schema.json"))
    bad = {**_load(DIR / "fixtures" / "activity.valid.json"), "kind": "entity.renamed"}
    assert list(validator.iter_errors(bad))
