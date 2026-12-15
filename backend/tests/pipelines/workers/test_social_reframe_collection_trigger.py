"""The ``social-reframe-collection-pipeline`` trigger matches the CollectionItemAdded contract.

The template filters on ``detail.collection_id`` and takes its subject from the event's ``ref``
(and the flat ``asset_id``). Both names are stable fields of
``contracts/events/collection-item-added.schema.json`` (collections redesign, T4.2); this pins
the template to the schema and to the trigger worker's reading of the golden fixture.
"""

from __future__ import annotations

import json
from pathlib import Path

from pipelines.workers.trigger.handler import _refs_from_domain_event

_ROOT = Path(__file__).resolve().parents[4]
_TEMPLATE = (
    _ROOT
    / "extensions/templates/resources/pipelines/social-reframe-collection-pipeline/1.0.0/body.json"
)
_SCHEMA = _ROOT / "contracts/events/collection-item-added.schema.json"
_FIXTURE = _ROOT / "contracts/events/fixtures/collection-item-added.valid.json"


def _trigger() -> dict:
    body = json.loads(_TEMPLATE.read_text(encoding="utf-8"))
    (node,) = [n for n in body["nodes"] if n["category"] == "trigger"]
    return node["configuration"]


def test_the_trigger_names_the_event_and_source_of_the_schema() -> None:
    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))["properties"]
    config = _trigger()
    assert config["service"] == schema["source"]["const"]
    assert config["event_types"] == [schema["detail-type"]["const"]]


def test_the_filter_key_is_a_required_field_of_the_event() -> None:
    detail = json.loads(_SCHEMA.read_text(encoding="utf-8"))["properties"]["detail"]
    assert set(_trigger()["detail_filter"]) == {"collection_id"}
    assert "collection_id" in detail["required"]
    # The subject fields the trigger worker reads are in the schema too.
    assert {"ref", "asset_id"} <= set(detail["properties"])


def test_the_fixture_event_starts_a_run_on_the_asset() -> None:
    detail = json.loads(_FIXTURE.read_text(encoding="utf-8"))["detail"]
    assert detail["asset_id"] == detail["ref"]["assetId"]
    assert _refs_from_domain_event(detail) == [{"kind": "asset", "assetId": detail["asset_id"]}]
    assert _trigger()["detail_filter"]["collection_id"] == ["${collection_id}"]
