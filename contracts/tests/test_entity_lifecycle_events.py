"""Conformance for the entity lifecycle events and their registered consumers."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

CONTRACTS = Path(__file__).resolve().parent.parent
REPO = CONTRACTS.parent
LIFECYCLE = {
    "entity-trashed": "EntityTrashed",
    "entity-restored": "EntityRestored",
    "entity-purging": "EntityPurging",
    "entity-purged": "EntityPurged",
    "entity-merged": "EntityMerged",
}
#: The ids each lifecycle event must carry; the consumers key on these and nothing else.
REQUIRED = {
    "entity-trashed": {"tenant_id", "entity_id"},
    "entity-restored": {"tenant_id", "entity_id"},
    "entity-purging": {"tenant_id", "entity_id"},
    "entity-purged": {"tenant_id", "entity_id"},
    "entity-merged": {"tenant_id", "canonical_entity_id", "merged_entity_id"},
}


def _fixture(name: str, kind: str = "valid") -> dict:
    path = CONTRACTS / "events" / "fixtures" / f"{name}.{kind}.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", LIFECYCLE)
def test_the_schema_names_the_event_and_its_source(name, validators):
    fixture = _fixture(name)
    assert fixture["detail-type"] == LIFECYCLE[name]
    assert fixture["source"] == "media-lake.entities"
    assert not list(validators[name].iter_errors(fixture))


@pytest.mark.parametrize("name", LIFECYCLE)
def test_the_invalid_fixture_is_rejected(name, validators):
    assert list(validators[name].iter_errors(_fixture(name, "invalid")))


@pytest.mark.parametrize("name", LIFECYCLE)
def test_the_required_ids_are_exactly_what_consumers_key_on(name):
    schema = json.loads((CONTRACTS / "events" / f"{name}.schema.json").read_text("utf-8"))
    assert set(schema["properties"]["detail"]["required"]) == REQUIRED[name]


@pytest.mark.parametrize("name", LIFECYCLE)
def test_each_required_field_is_individually_required(name, validators):
    for field in REQUIRED[name]:
        broken = copy.deepcopy(_fixture(name))
        del broken["detail"][field]
        assert not validators[name].is_valid(broken), f"{name} accepted a missing {field}"


@pytest.mark.parametrize("name", LIFECYCLE)
def test_an_empty_entity_id_is_rejected(name, validators):
    broken = copy.deepcopy(_fixture(name))
    key = "entity_id" if "entity_id" in broken["detail"] else "merged_entity_id"
    broken["detail"][key] = ""
    assert not validators[name].is_valid(broken)


@pytest.mark.parametrize("name", LIFECYCLE)
def test_unknown_fields_are_ignored_not_rejected(name, validators):
    extended = copy.deepcopy(_fixture(name))
    extended["detail"]["x_added_next_release"] = {"anything": 1}
    assert validators[name].is_valid(extended)


@pytest.mark.parametrize("name", LIFECYCLE)
def test_events_carry_ids_and_dates_never_names(name):
    detail = _fixture(name)["detail"]
    assert not {"name", "aliases", "metadata", "external_ids"} & set(detail)


def test_the_purge_reason_is_an_enumeration(validators):
    base = _fixture("entity-purging")
    for reason in ("trash_expired", "permanent_delete", "empty_trash", "erasure"):
        assert validators["entity-purging"].is_valid(
            {**base, "detail": {**base["detail"], "reason": reason}}
        )
    for bad in ("because", "", None, 3):
        assert not validators["entity-purging"].is_valid(
            {**base, "detail": {**base["detail"], "reason": bad}}
        )


def test_the_purge_reasons_match_the_ones_the_service_writes():
    source = (REPO / "backend/src/entities/infra/identity_repository.py").read_text("utf-8")
    written = set(re.findall(r'PURGE_REASON_\w+\s*[:=][^"\n]*"(\w+)"', source))
    schema = json.loads((CONTRACTS / "events/entity-purging.schema.json").read_text("utf-8"))
    declared = set(schema["properties"]["detail"]["properties"]["reason"]["enum"])
    assert declared == written


def test_merged_confidence_is_a_probability(validators):
    base = _fixture("entity-merged")
    for score, ok in ((0, True), (1, True), (0.5, True), (1.01, False), (-0.1, False)):
        event = {**base, "detail": {**base["detail"], "confidence_score": score}}
        assert validators["entity-merged"].is_valid(event) is ok


def test_trashed_carries_the_purge_date(validators):
    event = _fixture("entity-trashed")
    assert event["detail"]["purge_at"]
    broken = copy.deepcopy(event)
    broken["detail"]["purge_at"] = 20261217  # a date is a timestamp string, not a number
    assert not validators["entity-trashed"].is_valid(broken)


# --- the consumers ---------------------------------------------------------------


def _consumers() -> dict[str, dict]:
    manifest = json.loads((CONTRACTS / "consumers.json").read_text("utf-8"))
    return {c["id"]: c for c in manifest["consumers"]}


LIFECYCLE_CONSUMERS = {
    "entities-search-indexer": "backend/src/entities/workers/index_entities",
    "entities-embedding-worker": "backend/src/entities/workers/update_entity_embedding",
    "entities-graph-sync": "backend/src/entities/workers/graph_sync",
    "entities-read-plane": "backend/src/entities/workers/project_read_plane",
    "entities-activity-purge": "backend/src/entities/workers/activity_relay/purge.py",
    "assets-entity-link-indexers": "backend/src/assets/workers/index_assets",
}


@pytest.mark.parametrize(("consumer", "path"), LIFECYCLE_CONSUMERS.items())
def test_each_lifecycle_consumer_is_registered_with_a_real_path_and_suite(consumer, path):
    entry = _consumers()[consumer]
    assert entry["path"] == path and (REPO / path).exists()
    command = entry["conformance"]["command"]
    suite = re.search(r"pytest\s+(\S+\.py)", command)
    assert suite, command
    assert (REPO / entry["conformance"]["cwd"] / suite.group(1)).is_file(), suite.group(1)


@pytest.mark.parametrize(("consumer", "path"), LIFECYCLE_CONSUMERS.items())
def test_each_lifecycle_consumer_only_claims_events_that_have_schemas(consumer, path):
    for event in _consumers()[consumer]["consumes"]["events"]:
        assert (CONTRACTS / "events" / f"{event}.schema.json").is_file(), event


def test_every_lifecycle_event_has_at_least_one_registered_consumer():
    consumed = {
        event for entry in _consumers().values() for event in entry["consumes"].get("events", [])
    }
    assert set(LIFECYCLE) <= consumed
