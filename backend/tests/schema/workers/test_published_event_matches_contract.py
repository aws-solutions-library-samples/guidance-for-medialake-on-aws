"""``BlockVersionPublished`` as the producers build it validates against its contract file.

Two producers announce a published major: the publish route and the catalog seeder. Both
build the event from stored records, so this test seeds the catalog into a fake repository and
announces every seeded block both ways, then checks the serialized detail against
``contracts/events/block-version-published.schema.json``. Two rules are checked:

* the detail validates (types, required fields, enum values);
* every key the producer sends is declared. The contract is open, so an undeclared key would
  validate, but a field that is sent and not declared is a field no consumer can rely on.
"""

from __future__ import annotations

import ast
import dataclasses
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from api.routes import block_versions
from domain.catalog import SYSTEM_BLOCKS
from domain.events import BlockVersionPublished
from domain.records import BlockConfig
from infra.constants import SYSTEM_TENANT_ID
from infra.events import record
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from workers.seed_catalog.handler import seed

from .test_seed_catalog import _FakeDynamo, _FakeTable

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
_CONTRACT = "block-version-published.schema.json"


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    resources = []
    for path in _EVENTS.glob("*.schema.json"):
        document = json.loads(path.read_text())
        resources.append((document["$id"], Resource.from_contents(document)))
    registry = Registry().with_resources(resources)
    schema = json.loads((_EVENTS / _CONTRACT).read_text())
    return Draft202012Validator(schema, registry=registry)


@pytest.fixture
def repository():
    from infra.record_repository import RecordRepository

    return RecordRepository(table_name="fake", dynamodb_resource=_FakeDynamo(_FakeTable()))


def _wire(event) -> dict:
    """The event as it is enveloped for the bus: routing keys at the top, the rest as detail."""
    entry = record(event)
    return {
        "detail-type": event.detail_type,
        "source": event.source,
        "detail": json.loads(entry.event.detail_json),
    }


def _declared_detail_keys() -> set[str]:
    schema = json.loads((_EVENTS / _CONTRACT).read_text())
    return set(schema["properties"]["detail"]["properties"])


def _seeded_events(repository) -> list:
    with (
        patch("workers.seed_catalog.handler.record_event", side_effect=record) as emit,
        patch("workers.seed_catalog.handler.publish_recorded", return_value=0),
    ):
        summary = seed(repository)
    assert summary["blocks"]["announce_failures"] == 0
    return [call.args[0] for call in emit.call_args_list]


def _route_events(repository) -> list:
    """The event the publish route builds for every seeded major."""
    events = []
    for catalog_block in SYSTEM_BLOCKS:
        block = repository.get_block(SYSTEM_TENANT_ID, catalog_block.block_id)
        version = repository.get_block_version(
            SYSTEM_TENANT_ID, catalog_block.block_id, catalog_block.major
        )
        mapping = block_versions._mapping_or_refuse(block, version.fields, version.field_snapshot)
        events.append(
            block_versions._published_event(
                SYSTEM_TENANT_ID, block, version, mapping, block.publish_seq
            )
        )
    return events


class TestTheProducersMatchTheContract:
    def test_every_seeded_announcement_validates(self, repository, validator):
        events = _seeded_events(repository)
        assert events, "the seeder announced nothing"
        for event in events:
            validator.validate(_wire(event))

    def test_every_publish_route_event_validates(self, repository, validator):
        _seeded_events(repository)
        events = _route_events(repository)
        assert events
        for event in events:
            validator.validate(_wire(event))

    def test_every_sent_key_is_declared(self, repository):
        declared = _declared_detail_keys()
        _seeded_events(repository)
        for event in [*_seeded_events(repository), *_route_events(repository)]:
            sent = set(_wire(event)["detail"])
            assert sent <= declared, f"sent but not declared: {sorted(sent - declared)}"

    def test_every_required_key_is_sent_and_the_removed_keys_are_not(self, repository):
        schema = json.loads((_EVENTS / _CONTRACT).read_text())
        required = set(schema["properties"]["detail"]["required"])
        _seeded_events(repository)
        for event in _route_events(repository):
            sent = set(_wire(event)["detail"])
            assert required <= sent
            assert {"is_breaking", "supersedes_major", "field_ids", "key_policy"}.isdisjoint(sent)


def _keywords_of_the_event_call(source: Path) -> set[str]:
    """The keyword names one module passes to its ``BlockVersionPublished(...)`` call."""
    calls = [
        node
        for node in ast.walk(ast.parse(source.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "BlockVersionPublished"
    ]
    assert len(calls) == 1, f"{source.name} builds BlockVersionPublished {len(calls)} times"
    (call,) = calls
    assert all(kw.arg for kw in call.keywords), f"{source.name} passes **kwargs to the event"
    return {kw.arg for kw in call.keywords}


class TestTheTwoProducersCannotDrift:
    """The route and the seeder each build ``BlockVersionPublished`` by hand. A field added
    to one and forgotten in the other is invisible to the contract test above, because every
    event field has a default: the seeder once sent no field summary for any shipped type,
    and nothing failed until a fresh deploy showed empty field formats."""

    _SCHEMA = Path(__file__).resolve().parents[3] / "src" / "schema"

    def test_both_set_the_same_event_fields_by_name(self):
        route = _keywords_of_the_event_call(self._SCHEMA / "api" / "routes" / "block_versions.py")
        seeder = _keywords_of_the_event_call(
            self._SCHEMA / "workers" / "seed_catalog" / "handler.py"
        )
        assert route == seeder, (
            f"set only by the route: {sorted(route - seeder)}; "
            f"set only by the seeder: {sorted(seeder - route)}"
        )

    def test_every_settable_event_field_is_set(self):
        """A new event field is set by both, not left to its default by both."""
        settable = {f.name for f in dataclasses.fields(BlockVersionPublished) if f.init}
        route = _keywords_of_the_event_call(self._SCHEMA / "api" / "routes" / "block_versions.py")
        assert route == settable, f"never set: {sorted(settable - route)}"

    def test_a_seeded_major_is_announced_as_the_route_would_announce_it(self, repository):
        """Value by value, for every seeded major, against the route's builder fed the same
        stored records and block settings."""
        seeded = {event.namespace: event for event in _seeded_events(repository)}
        for catalog_block in SYSTEM_BLOCKS:
            block = repository.get_block(SYSTEM_TENANT_ID, catalog_block.block_id)
            version = repository.get_block_version(
                SYSTEM_TENANT_ID, catalog_block.block_id, catalog_block.major
            )
            mapping = block_versions._mapping_or_refuse(
                block,
                version.fields,
                version.field_snapshot,
                BlockConfig(loose_blob_index=catalog_block.loose_blob_index),
                open_=catalog_block.open,
            )
            route = block_versions._published_event(
                SYSTEM_TENANT_ID,
                block,
                version,
                mapping,
                block.publish_seq,
                applies_to=list(catalog_block.applies_to),
                loose_blob_index=catalog_block.loose_blob_index,
            )
            assert dataclasses.asdict(seeded[catalog_block.namespace]) == dataclasses.asdict(
                route
            ), catalog_block.namespace
