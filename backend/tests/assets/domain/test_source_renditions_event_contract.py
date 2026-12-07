"""``AssetSourceRenditionsChanged`` as ``publish_event`` sends it conforms to its contract.

The contract fixtures are hand-written, so they cannot catch a dataclass default the schema
refuses (an attach publishes ``provider: ""``). These tests capture the entry the real
publisher builds and validate its ``Detail``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from domain.events import AssetSourceRenditionsChanged
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from shared_utilities import events as events_mod
from shared_utilities.request_context import clear_request_context

EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
TENANT = "tenant-9f2c1a44-7b1e-4d8a-9c3f-1a2b3c4d5e6f"
REP = "rep-rend-5e4d3c2b1a0f9e8d7c6b"


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    resources = []
    for path in EVENTS.glob("*.schema.json"):
        contents = json.loads(path.read_text())
        resources.append((contents["$id"], Resource(contents=contents, specification=DRAFT202012)))
    schema = json.loads((EVENTS / "asset-source-renditions-changed.schema.json").read_text())
    return Draft202012Validator(schema, registry=Registry().with_resources(resources))


@pytest.fixture
def client(monkeypatch):
    clear_request_context()
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    fake = MagicMock()
    fake.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{"EventId": "e"}]}
    monkeypatch.setattr(events_mod, "_events_client", fake)
    yield fake
    clear_request_context()


def _published(client: MagicMock, event: AssetSourceRenditionsChanged) -> dict:
    assert events_mod.publish_event(event) is not None
    entry = client.put_events.call_args.kwargs["Entries"][0]
    return {
        "source": entry["Source"],
        "detail-type": entry["DetailType"],
        "detail": json.loads(entry["Detail"]),
    }


def _event(**overrides) -> AssetSourceRenditionsChanged:
    fields = {
        "asset_id": "01a170d2c02f_774549794d1d",
        "tenant_id": TENANT,
        "connector_id": "f1c931fc-ba7d-43be-8202-22343df5ff26",
        "source_ref": "77777777-7777-5777-8777-777777777777",
        "observed_at": "2026-11-10T19:00:04Z",
        "revision": 1,
        "representation_count": 1,
        "added": [REP],
        "playing_external_id": "88888888-8888-5888-8888-888888888888",
        "identity_representation_id": REP,
    }
    return AssetSourceRenditionsChanged(**{**fields, **overrides})


def test_a_snapshot_event_conforms(client, validator):
    event = _published(client, _event(provider="tams", revision=4, updated=[REP]))
    assert event["detail"]["provider"] == "tams"
    validator.validate(event)


def test_an_attach_event_with_the_default_provider_conforms(client, validator):
    event = _published(client, _event())
    assert event["detail"]["provider"] == ""
    validator.validate(event)


def test_an_unregistered_provider_is_refused(client, validator):
    event = _published(client, _event(provider="Not A Provider"))
    assert list(validator.iter_errors(event))
