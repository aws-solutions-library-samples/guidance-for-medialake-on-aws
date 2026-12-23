"""``BlockSettingsUpdated`` as the config route builds it validates against its contract file.

Two rules, as for ``BlockVersionPublished``: the serialized detail validates, and every key the
producer sends is declared (the contract is open, so an undeclared key would pass validation but
could not be relied on by any consumer).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.events import BlockSettingsUpdated
from infra.events import record
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
_CONTRACT = "block-settings-updated.schema.json"


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    resources = []
    for path in _EVENTS.glob("*.schema.json"):
        document = json.loads(path.read_text())
        resources.append((document["$id"], Resource.from_contents(document)))
    schema = json.loads((_EVENTS / _CONTRACT).read_text())
    return Draft202012Validator(schema, registry=Registry().with_resources(resources))


def _wire(event) -> dict:
    entry = record(event)
    return {
        "detail-type": event.detail_type,
        "source": event.source,
        "detail": json.loads(entry.event.detail_json),
    }


def _event() -> BlockSettingsUpdated:
    return BlockSettingsUpdated(
        block_id="blk-1",
        tenant_id="t-acme",
        namespace="acme.editorial",
        scope="asset",
        publish_seq=5,
        changed=["indexing", "loose_blob_index", "applies_to"],
        performed_by="user-1",
    )


def test_the_event_validates(validator) -> None:
    validator.validate(_wire(_event()))


def test_every_sent_key_is_declared() -> None:
    schema = json.loads((_EVENTS / _CONTRACT).read_text())
    declared = set(schema["properties"]["detail"]["properties"])
    sent = set(_wire(_event())["detail"])
    assert sent <= declared, sorted(sent - declared)


def test_every_required_key_is_sent() -> None:
    schema = json.loads((_EVENTS / _CONTRACT).read_text())
    assert set(schema["properties"]["detail"]["required"]) <= set(_wire(_event())["detail"])


def test_a_publish_seq_below_one_or_no_change_is_not_a_valid_event(validator) -> None:
    from jsonschema import ValidationError

    wire = _wire(_event())
    wire["detail"]["publish_seq"] = 0
    with pytest.raises(ValidationError):
        validator.validate(wire)
    wire = _wire(_event())
    wire["detail"]["changed"] = []
    with pytest.raises(ValidationError):
        validator.validate(wire)
