"""Focused conformance tests for the source copy tags contract."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

CONTRACT_DIR = Path(__file__).resolve().parent.parent / "source-copy-tags"
SCHEMA = json.loads((CONTRACT_DIR / "source-copy-tags.schema.json").read_text())


def _fixture(name: str) -> dict:
    return json.loads((CONTRACT_DIR / "fixtures" / name).read_text())


def test_schema_is_valid():
    Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize(
    "name", ["source-copy-tags.valid.json", "source-copy-tags.minimal.valid.json"]
)
def test_valid_fixtures_validate(name):
    Draft202012Validator(SCHEMA).validate(_fixture(name))


def test_invalid_fixture_is_refused():
    assert not Draft202012Validator(SCHEMA).is_valid(_fixture("source-copy-tags.invalid.json"))


def test_every_key_fits_s3_and_uses_the_reserved_prefix():
    assert len(SCHEMA["properties"]) <= 10
    for key in SCHEMA["properties"]:
        assert key.startswith("medialake-copy-")
        assert len(key) <= 128


def test_the_contract_names_no_source_system():
    shape = {key: spec.get("pattern") for key, spec in SCHEMA["properties"].items()}
    assert "box" not in json.dumps([list(shape), list(shape.values())]).lower()
