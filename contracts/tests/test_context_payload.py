"""Conformance tests for the contracts/context-payload document.

Producer = the chat frontend's mention composer + context-payload builder;
consumer = the interface-agent container's context summarizer. Mirrors the
metadata-diff harness: validate the schema is a well-formed draft-2020-12
document, that both shipped fixtures (with + without mentions) conform, that a
mentionedEntities entry missing a required field is rejected, and that the
open-content posture accepts unknown fields.
"""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
PAYLOAD_DIR = CONTRACTS_DIR / "context-payload"
SCHEMA_PATH = PAYLOAD_DIR / "context-payload.schema.json"
FIXTURE_WITH_MENTIONS = PAYLOAD_DIR / "fixtures" / "context-payload.with-mentions.valid.json"
FIXTURE_NO_MENTIONS = PAYLOAD_DIR / "fixtures" / "context-payload.no-mentions.valid.json"


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def test_context_payload_schema_is_valid_draft2020():
    schema = _load(SCHEMA_PATH)
    Draft202012Validator.check_schema(schema)


def test_context_payload_fixture_with_mentions_conforms():
    schema = _load(SCHEMA_PATH)
    fixture = _load(FIXTURE_WITH_MENTIONS)
    Draft202012Validator(schema).validate(fixture)


def test_context_payload_fixture_without_mentions_conforms():
    schema = _load(SCHEMA_PATH)
    fixture = _load(FIXTURE_NO_MENTIONS)
    Draft202012Validator(schema).validate(fixture)


def test_mentioned_entity_requires_all_five_fields():
    schema = _load(SCHEMA_PATH)
    validator = Draft202012Validator(schema)
    bad = {
        "schemaVersion": "1.0.0",
        "currentPage": "/assets",
        "mentionedEntities": [
            {"type": "person", "key": "name", "value": "Ted Calder", "id": "ent-1"}
        ],
    }
    errors = list(validator.iter_errors(bad))
    assert errors, "expected a missing-required error for the absent displayValue"


def test_context_payload_is_open_content():
    schema = _load(SCHEMA_PATH)
    validator = Draft202012Validator(schema)
    fixture = _load(FIXTURE_WITH_MENTIONS)
    fixture["x_future_top_level"] = {"nested": True}
    # Unknown fields must pass — the payload is open-content.
    validator.validate(fixture)
