"""name_history — the owner-side rows and the stream relay that announces them."""

from __future__ import annotations

import json

import pytest
from boto3.dynamodb.types import TypeSerializer
from shared_utilities import name_history as nh

_ser = TypeSerializer()


def _stream_record(item: dict, event_name: str = "INSERT") -> dict:
    return {
        "eventName": event_name,
        "dynamodb": {"NewImage": {k: _ser.serialize(v) for k, v in item.items()}},
    }


def _revision(revision: int, name: str, previous: str | None, reason: str) -> dict:
    return nh.name_revision_item(
        pk="TENANT#t1",
        tenant_id="t1",
        kind="prompt",
        resource_id="01M3DPF5QVE85DQ512P6KMSZPW",
        revision=revision,
        name=name,
        previous_name=previous,
        changed_at="2026-10-02T21:30:00.000Z",
        changed_by="user-1",
        reason=reason,
        event_source="media-lake.prompts",
        coordinate="pegasus-news-segments",
    )


def test_sort_keys_sort_numerically_and_prefix_matches() -> None:
    sks = [nh.name_revision_sk("prompt", "p1", n) for n in (1, 2, 10, 100)]
    assert sks == sorted(sks)
    assert all(sk.startswith(nh.name_revision_sk_prefix("prompt", "p1")) for sk in sks)


def test_revision_one_has_no_previous_name() -> None:
    with pytest.raises(ValueError):
        _revision(1, "A", "Z", nh.REASON_CREATED)
    with pytest.raises(ValueError):
        _revision(0, "A", None, nh.REASON_CREATED)


def test_revision_item_and_api_shape() -> None:
    item = _revision(2, "News Story Segmentation", "Pegasus News Segments", nh.REASON_RENAMED)
    assert item["SK"] == "NAMEREV#prompt#01M3DPF5QVE85DQ512P6KMSZPW#000002"
    assert item["record_type"] == nh.RECORD_TYPE_NAME_REVISION
    api = nh.revision_to_api(item)
    assert api == {
        "resource": {"kind": "prompt", "id": "01M3DPF5QVE85DQ512P6KMSZPW"},
        "revision": 2,
        "name": "News Story Segmentation",
        "previousName": "Pegasus News Segments",
        "changedAt": "2026-10-02T21:30:00.000Z",
        "reason": "renamed",
        "changedBy": "user-1",
        "coordinate": "pegasus-news-segments",
    }


def test_transact_put_is_insert_only() -> None:
    item = _revision(1, "A", None, nh.REASON_CREATED)
    put = nh.transact_put("prompts", item, lambda d: {"marshalled": d})
    assert put["Put"]["ConditionExpression"] == "attribute_not_exists(PK)"
    assert put["Put"]["TableName"] == "prompts"


def test_relay_announces_rename_with_deterministic_event_id() -> None:
    sent: list[list[dict]] = []
    item = _revision(2, "B", "A", nh.REASON_RENAMED)
    count = nh.relay_stream_records(
        [_stream_record(item)], put_events=sent.append, event_bus_name="bus"
    )
    assert count == 1
    (entry,) = sent[0]
    assert entry["Source"] == "media-lake.prompts"
    assert entry["DetailType"] == "ResourceRenamed"
    assert entry["EventBusName"] == "bus"
    detail = json.loads(entry["Detail"])
    assert detail["event_id"] == "namerev:prompt:01M3DPF5QVE85DQ512P6KMSZPW:2"
    assert detail["tenant_id"] == "t1"
    assert detail["revision"]["revision"] == 2
    assert detail["revision"]["previousName"] == "A"


def test_relay_announces_tombstone() -> None:
    sent: list[list[dict]] = []
    item = nh.tombstone_item(
        pk="TENANT#t1",
        tenant_id="t1",
        kind="block",
        resource_id="blk_01M3Q0A4V8B2C6D0E4F8G2H6J0",
        last_name="Story (Pegasus)",
        deleted_at="2026-10-02T21:31:00.000Z",
        deleted_by="user-1",
        event_source="media-lake.schema",
        coordinate="editorial.stories.pegasus",
        superseded_by={"kind": "block", "id": "blk_01M3Q0B9W2X6Y0Z4A8B2C6D0E4"},
    )
    nh.relay_stream_records([_stream_record(item)], put_events=sent.append, event_bus_name="bus")
    detail = json.loads(sent[0][0]["Detail"])
    assert sent[0][0]["DetailType"] == "ResourceDeleted"
    assert detail["event_id"] == "tombstone:block:blk_01M3Q0A4V8B2C6D0E4F8G2H6J0"
    assert detail["superseded_by"] == {"kind": "block", "id": "blk_01M3Q0B9W2X6Y0Z4A8B2C6D0E4"}
    assert detail["coordinate"] == "editorial.stories.pegasus"


def test_relay_ignores_other_rows_and_non_inserts() -> None:
    sent: list[list[dict]] = []
    item = _revision(2, "B", "A", nh.REASON_RENAMED)
    other = {"PK": "TENANT#t1", "SK": "PROMPT#x", "name": "B"}
    count = nh.relay_stream_records(
        [_stream_record(other), _stream_record(item, "MODIFY"), _stream_record(item, "REMOVE")],
        put_events=sent.append,
        event_bus_name="bus",
    )
    assert count == 0 and sent == []


def test_relay_batches_by_ten() -> None:
    sent: list[list[dict]] = []
    records = [_stream_record(_revision(n, f"n{n}", f"n{n - 1}", "renamed")) for n in range(2, 25)]
    count = nh.relay_stream_records(records, put_events=sent.append, event_bus_name="bus")
    assert count == 23
    assert [len(b) for b in sent] == [10, 10, 3]


def test_relay_events_validate_against_the_contract() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    from pathlib import Path

    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    events_dir = Path(__file__).resolve().parents[3] / "contracts" / "events"
    resources = []
    for path in events_dir.glob("*.schema.json"):
        contents = json.loads(path.read_text())
        resources.append((contents["$id"], Resource(contents=contents, specification=DRAFT202012)))
    registry = Registry().with_resources(resources)

    sent: list[list[dict]] = []
    rename = _revision(2, "B", "A", nh.REASON_RENAMED)
    tomb = nh.tombstone_item(
        pk="TENANT#t1",
        tenant_id="t1",
        kind="prompt",
        resource_id="01M3DPF5QVE85DQ512P6KMSZPW",
        last_name="B",
        deleted_at="2026-10-02T21:31:00.000Z",
        deleted_by=None,
        event_source="media-lake.prompts",
    )
    nh.relay_stream_records(
        [_stream_record(rename), _stream_record(tomb)], put_events=sent.append, event_bus_name="b"
    )
    for entry in sent[0]:
        schema_file = {
            "ResourceRenamed": "resource-renamed.schema.json",
            "ResourceDeleted": "resource-deleted.schema.json",
        }[entry["DetailType"]]
        schema = json.loads((events_dir / schema_file).read_text())
        validator = jsonschema.Draft202012Validator(schema, registry=registry)
        event = {
            "detail-type": entry["DetailType"],
            "source": entry["Source"],
            "detail": json.loads(entry["Detail"]),
        }
        errors = [e.message for e in validator.iter_errors(event)]
        assert not errors, errors
