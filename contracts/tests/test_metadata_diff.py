"""Conformance tests for the contracts/metadata-diff document.

Producers = Asset + Entity write paths; consumer = the metadata panel. Mirrors
the events harness: validate the schema is a well-formed draft-2020-12 document
and that the shipped fixture conforms.
"""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
DIFF_DIR = CONTRACTS_DIR / "metadata-diff"
SCHEMA_PATH = DIFF_DIR / "metadata-diff.schema.json"
FIXTURE_PATH = DIFF_DIR / "fixtures" / "metadata-diff.valid.json"


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def test_metadata_diff_schema_is_valid_draft2020():
    schema = _load(SCHEMA_PATH)
    Draft202012Validator.check_schema(schema)


def test_metadata_diff_fixture_conforms():
    schema = _load(SCHEMA_PATH)
    fixture = _load(FIXTURE_PATH)
    Draft202012Validator(schema).validate(fixture)


def test_metadata_diff_rejects_unknown_change_kind():
    schema = _load(SCHEMA_PATH)
    validator = Draft202012Validator(schema)
    bad = {
        "namespace": "dc",
        "fromVersion": 1,
        "toVersion": 2,
        "changes": [{"field": "title", "change": "renamed"}],
    }
    errors = list(validator.iter_errors(bad))
    assert errors, "expected an enum violation for change='renamed'"


def test_metadata_diff_requires_core_fields():
    schema = _load(SCHEMA_PATH)
    validator = Draft202012Validator(schema)
    errors = list(validator.iter_errors({"namespace": "dc"}))
    assert errors, "expected missing-required errors"
