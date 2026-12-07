"""name_history_relay — the Lambda body: partial-batch reporting around the relay."""

from __future__ import annotations

import pytest
from boto3.dynamodb.types import TypeSerializer
from shared_utilities import name_history as nh
from shared_utilities import name_history_relay as relay

_ser = TypeSerializer()


def _record(seq: str, item: dict) -> dict:
    return {
        "eventName": "INSERT",
        "dynamodb": {
            "SequenceNumber": seq,
            "NewImage": {k: _ser.serialize(v) for k, v in item.items()},
        },
    }


def _rev(rid: str) -> dict:
    return nh.name_revision_item(
        pk="TENANT#t",
        tenant_id="t",
        kind="pipeline",
        resource_id=rid,
        revision=1,
        name="n",
        previous_name=None,
        changed_at="2026-10-02T00:00:00Z",
        changed_by=None,
        reason="created",
        event_source="media-lake.pipelines",
    )


def test_reports_only_the_failed_record(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[dict]] = []

    def fake_put(entries: list[dict]) -> None:
        if any("bad" in e["Detail"] for e in entries):
            raise RuntimeError("bus down")
        calls.append(entries)

    monkeypatch.setattr(
        relay,
        "relay_stream_records",
        lambda recs: nh.relay_stream_records(recs, put_events=fake_put, event_bus_name="b"),
    )
    event = {
        "Records": [
            _record("1", _rev("good")),
            _record("2", _rev("bad")),
            _record("3", _rev("good2")),
        ]
    }
    out = relay.handler(event, None)
    assert out == {"batchItemFailures": [{"itemIdentifier": "2"}]}
    assert len(calls) == 2


def test_empty_batch_is_a_clean_success() -> None:
    assert relay.handler({"Records": []}, None) == {"batchItemFailures": []}
