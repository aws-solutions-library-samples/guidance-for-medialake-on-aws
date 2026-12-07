"""Transactional-outbox helpers in shared_utilities.events."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from unittest.mock import MagicMock

import pytest
from shared_utilities import events


@dataclass
class _Thing:
    entity_id: str
    source: str = field(default="media-lake.entities")
    detail_type: str = field(default="EntityUpdated")


def test_entry_carries_the_fixed_event_id_and_tenant():
    entry = events.outbox_entry(_Thing("e1"), event_id="op-1", tenant_id="t1")
    assert (entry["source"], entry["detail_type"]) == ("media-lake.entities", "EntityUpdated")
    detail = json.loads(entry["detail"])
    assert (
        detail["event_id"] == "op-1" and detail["tenant_id"] == "t1" and detail["entity_id"] == "e1"
    )
    assert "source" not in detail and "timestamp" in detail


def test_put_splits_by_count_and_reports_each_entry(monkeypatch):
    client = MagicMock()
    client.put_events.side_effect = lambda **kw: {
        "Entries": [
            {"EventId": "x"} if i % 2 == 0 else {"ErrorCode": "Bad"}
            for i, _ in enumerate(kw["Entries"])
        ]
    }
    entries = [
        events.outbox_entry(_Thing(f"e{i}"), event_id=f"op-{i}", tenant_id="t") for i in range(12)
    ]
    results = events.put_outbox_entries(entries, event_bus_name="bus", client=client)
    assert client.put_events.call_count == 2
    assert [len(c.kwargs["Entries"]) for c in client.put_events.call_args_list] == [10, 2]
    assert results == [i % 2 == 0 for i in range(10)] + [True, False]


def test_put_splits_by_aggregate_size():
    client = MagicMock()
    client.put_events.side_effect = lambda **kw: {
        "Entries": [{"EventId": "x"} for _ in kw["Entries"]]
    }
    big = {
        "source": "s",
        "detail_type": "d",
        "detail": json.dumps({"event_id": "op-big", "pad": "x" * 400_000}),
    }
    assert events.put_outbox_entries([big, big, big], event_bus_name="bus", client=client) == [
        True,
        True,
        True,
    ]
    # The summed size (budget events.MAX_REQUEST_BYTES) closes the first request
    # before the third entry.
    assert [len(c.kwargs["Entries"]) for c in client.put_events.call_args_list] == [2, 1]


def test_on_eventsv2_the_entry_event_id_is_the_deduplication_key(monkeypatch):
    """The relay may send an entry twice; V2 must see the same DeduplicationId."""
    monkeypatch.setenv("EVENT_BUS_ARN", "arn:aws:events:us-east-1:111111111111:event-busv2/b")
    monkeypatch.setenv("EVENT_BUS_NAME", "m2-dev-events")
    v2 = MagicMock()
    v2.put_events.return_value = {"Entries": [{"EventId": "a"}, {"SuccessCode": "DEDUPLICATED"}]}
    monkeypatch.setattr(events, "_get_v2_client", lambda: v2)
    entry = events.outbox_entry(_Thing("e1"), event_id="op-1", tenant_id="t1")
    assert events.put_outbox_entries([entry, entry]) == [True, True]
    (call,) = v2.put_events.call_args_list
    sent = call.kwargs["Entries"]
    keys = {e["SystemMetadata"]["DeduplicationId"] for e in sent}
    assert len(keys) == 1
    assert keys == {events.deduplication_id("media-lake.entities", "EntityUpdated", "op-1")}


def test_a_transport_failure_marks_the_batch_failed():
    client = MagicMock()
    client.put_events.side_effect = RuntimeError("boom")
    entry = {"source": "s", "detail_type": "d", "detail": json.dumps({"event_id": "op-1"})}
    assert events.put_outbox_entries([entry], event_bus_name="bus", client=client) == [False]


def test_no_bus_is_an_error(monkeypatch):
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
    with pytest.raises(RuntimeError):
        events.put_outbox_entries([], client=MagicMock())


@pytest.mark.parametrize(
    "detail",
    ["not json", json.dumps(["a list"]), json.dumps({"no": "event id"}), None],
)
def test_an_unreadable_entry_fails_and_is_never_sent_under_a_made_up_id(detail):
    """A random id would defeat the DeduplicationId; the entry stays pending instead."""
    client = MagicMock()
    client.put_events.side_effect = lambda **kw: {
        "Entries": [{"EventId": "x"} for _ in kw["Entries"]]
    }
    good = events.outbox_entry(_Thing("e1"), event_id="op-1", tenant_id="t1")
    bad = {"source": "s", "detail_type": "d", "detail": detail}
    results = events.put_outbox_entries([bad, good], event_bus_name="bus", client=client)
    assert results == [False, True]
    (call,) = client.put_events.call_args_list
    assert [json.loads(e["Detail"])["event_id"] for e in call.kwargs["Entries"]] == ["op-1"]
