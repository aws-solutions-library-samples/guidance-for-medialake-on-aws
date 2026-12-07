"""``publish_ordered_events``: the one path that writes the ordering and deduplication keys.

every TAMS event names ``event_group_id`` and
``deduplication_id``; the helper validates them, writes them into ``detail`` and publishes
through the shared transport, so the rejected-entry check applies. On EventsV2 the two keys
are the entry's ``SystemMetadata``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import pytest
import shared_utilities.events as events_mod
from shared_utilities.event_constants import EventTypes
from shared_utilities.events import (
    OrderedEnvelope,
    OrderedEvent,
    OrderedEventError,
    publish_ordered_events,
)
from shared_utilities.request_context import clear_request_context

GROUP = "f1c931fc-ba7d-43be-8202-22343df5ff26:33333333-3333-4333-8333-333333333333"
DEDUP = "9c1e5b3a7d2f4e6a8b0c1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f6a7b8c9d0e1f2a"


@dataclass
class _SegmentsAdded(OrderedEnvelope):
    asset_id: str = ""
    tenant_id: str = ""
    head: str = ""
    source: str = field(default="media-lake.connectors", init=False)
    detail_type: str = field(default=EventTypes.TAMS_FLOW_SEGMENTS_ADDED, init=False)


@dataclass
class _Plain:
    source: str = "media-lake.connectors"
    detail_type: str = "Plain"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    clear_request_context()
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    original = events_mod._events_client
    events_mod._events_client = None
    yield
    events_mod._events_client = original
    clear_request_context()


def _client(failed: int = 0) -> MagicMock:
    client = MagicMock()
    client.put_events.return_value = {
        "FailedEntryCount": failed,
        "Entries": [{"ErrorCode": "InternalFailure"}] if failed else [{"EventId": "e"}],
    }
    return client


def test_keys_are_written_into_detail():
    client = _client()
    with patch.object(events_mod, "_get_client", return_value=client):
        ids = publish_ordered_events(
            [OrderedEvent(_SegmentsAdded(asset_id="a1", tenant_id="t1", head="10"), GROUP, DEDUP)]
        )
    assert len(ids) == 1 and ids[0]
    entry = client.put_events.call_args.kwargs["Entries"][0]
    assert entry["DetailType"] == "TamsFlowSegmentsAdded"
    assert entry["EventBusName"] == "test-bus"
    detail = json.loads(entry["Detail"])
    assert detail["event_group_id"] == GROUP
    assert detail["deduplication_id"] == DEDUP
    assert detail["asset_id"] == "a1" and detail["head"] == "10"
    assert "source" not in detail and "detail_type" not in detail


def test_keys_on_the_event_itself_are_replaced_by_the_entry():
    client = _client()
    event = _SegmentsAdded(asset_id="a1", event_group_id="stale", deduplication_id="stale")
    with patch.object(events_mod, "_get_client", return_value=client):
        publish_ordered_events([OrderedEvent(event, GROUP, DEDUP)])
    detail = json.loads(client.put_events.call_args.kwargs["Entries"][0]["Detail"])
    assert (detail["event_group_id"], detail["deduplication_id"]) == (GROUP, DEDUP)
    # The caller's object is not mutated.
    assert event.event_group_id == "stale"


@pytest.mark.parametrize(
    ("group", "dedup"),
    (
        ("", DEDUP),
        ("has space", DEDUP),
        ("x" * 129, DEDUP),
        ("a/b", DEDUP),
        (GROUP, ""),
        (GROUP, "d" * 129),
        (None, DEDUP),
    ),
)
def test_bad_keys_refuse_the_whole_batch_before_publishing(group, dedup):
    client = _client()
    good = OrderedEvent(_SegmentsAdded(asset_id="a1"), GROUP, DEDUP)
    with (
        patch.object(events_mod, "_get_client", return_value=client),
        pytest.raises(OrderedEventError),
    ):
        publish_ordered_events([good, OrderedEvent(_SegmentsAdded(asset_id="a2"), group, dedup)])
    client.put_events.assert_not_called()


def test_an_event_that_is_not_an_ordered_envelope_is_refused():
    client = _client()
    with (
        patch.object(events_mod, "_get_client", return_value=client),
        pytest.raises(OrderedEventError),
    ):
        publish_ordered_events([OrderedEvent(_Plain(), GROUP, DEDUP)])  # type: ignore[arg-type]
    with (
        patch.object(events_mod, "_get_client", return_value=client),
        pytest.raises(OrderedEventError),
    ):
        publish_ordered_events([_SegmentsAdded()])  # type: ignore[list-item]
    client.put_events.assert_not_called()


OTHER = "f1c931fc-ba7d-43be-8202-22343df5ff26:44444444-4444-4444-8444-444444444444"


def test_a_rejected_entry_is_reported_as_none_in_its_place():
    client = MagicMock()
    client.put_events.return_value = {
        "FailedEntryCount": 1,
        "Entries": [{"EventId": "e"}, {"ErrorCode": "InternalFailure"}],
    }
    with patch.object(events_mod, "_get_client", return_value=client):
        ids = publish_ordered_events(
            [
                OrderedEvent(_SegmentsAdded(asset_id="a1"), GROUP, DEDUP),
                OrderedEvent(_SegmentsAdded(asset_id="a2"), OTHER, DEDUP[:-1] + "b"),
            ]
        )
    assert ids[0] is not None and ids[1] is None


def _heads(call) -> list[str]:
    return [json.loads(e["Detail"])["head"] for e in call.kwargs["Entries"]]


def test_a_call_carries_one_entry_per_group_in_the_group_order(monkeypatch):
    """PutEvents judges entries one by one, so two entries of one group in a call could
    be split by a rejection. Each call takes the oldest unsent entry of each group."""
    v2, _ = _v2(monkeypatch, None)
    v2.put_events.side_effect = lambda **kw: {
        "Entries": [{"SuccessCode": "PUBLISHED"} for _ in kw["Entries"]]
    }
    ids = publish_ordered_events(
        [
            OrderedEvent(_SegmentsAdded(head="a1"), GROUP, "d-a1"),
            OrderedEvent(_SegmentsAdded(head="a2"), GROUP, "d-a2"),
            OrderedEvent(_SegmentsAdded(head="b1"), OTHER, "d-b1"),
            OrderedEvent(_SegmentsAdded(head="a3"), GROUP, "d-a3"),
        ]
    )
    assert all(ids)
    assert [_heads(c) for c in v2.put_events.call_args_list] == [["a1", "b1"], ["a2"], ["a3"]]


def test_a_rejected_entry_stops_its_group_so_a_later_one_cannot_overtake_it(monkeypatch):
    """A2 is rejected: A3 is not sent, both answer None and the caller's retry sends them
    again in order. The other group is not held back."""
    v2, _ = _v2(monkeypatch, None)

    def put_events(**kw):
        return {
            "Entries": [
                {"ErrorCode": "InternalFailure", "ErrorMessage": "x"}
                if json.loads(e["Detail"])["head"] == "a2"
                else {"SuccessCode": "PUBLISHED"}
                for e in kw["Entries"]
            ]
        }

    v2.put_events.side_effect = put_events
    ids = publish_ordered_events(
        [
            OrderedEvent(_SegmentsAdded(head="a1"), GROUP, "d-a1"),
            OrderedEvent(_SegmentsAdded(head="a2"), GROUP, "d-a2"),
            OrderedEvent(_SegmentsAdded(head="a3"), GROUP, "d-a3"),
            OrderedEvent(_SegmentsAdded(head="b1"), OTHER, "d-b1"),
            OrderedEvent(_SegmentsAdded(head="b2"), OTHER, "d-b2"),
        ]
    )
    assert [i is not None for i in ids] == [True, False, False, True, True]
    sent = [_heads(c) for c in v2.put_events.call_args_list]
    assert sent == [["a1", "b1"], ["a2", "b2"]]
    assert "a3" not in {h for call in sent for h in call}


def test_an_entry_that_cannot_be_enveloped_stops_its_group(monkeypatch):
    v2, _ = _v2(monkeypatch, None)
    v2.put_events.side_effect = lambda **kw: {
        "Entries": [{"SuccessCode": "PUBLISHED"} for _ in kw["Entries"]]
    }
    real = events_mod._outgoing_from_event

    def envelope(event, **kw):
        if event.head == "a1":
            raise TypeError("not serialisable")
        return real(event, **kw)

    monkeypatch.setattr(events_mod, "_outgoing_from_event", envelope)
    ids = publish_ordered_events(
        [
            OrderedEvent(_SegmentsAdded(head="a1"), GROUP, "d-a1"),
            OrderedEvent(_SegmentsAdded(head="a2"), GROUP, "d-a2"),
            OrderedEvent(_SegmentsAdded(head="b1"), OTHER, "d-b1"),
        ]
    )
    assert [i is not None for i in ids] == [False, False, True]
    assert [_heads(c) for c in v2.put_events.call_args_list] == [["b1"]]


V2_ARN = (
    "arn:aws:events:us-east-1:123456789012:event-busv2/ml2-dev-events/abcdefghijklmnopqrstuvwxy"
)


def _v2(monkeypatch, verdicts):
    monkeypatch.setenv("EVENT_BUS_ARN", V2_ARN)
    v2, classic = MagicMock(), MagicMock()
    v2.put_events.return_value = {"Entries": verdicts}
    monkeypatch.setattr(events_mod, "_events_v2_client", v2)
    monkeypatch.setattr(events_mod, "_events_client", classic)
    return v2, classic


def test_on_eventsv2_the_keys_are_the_entry_system_metadata(monkeypatch):
    v2, classic = _v2(monkeypatch, [{"SuccessCode": "PUBLISHED"}, {"SuccessCode": "PUBLISHED"}])
    other = OTHER
    ids = publish_ordered_events(
        [
            OrderedEvent(_SegmentsAdded(asset_id="a1"), GROUP, DEDUP),
            OrderedEvent(_SegmentsAdded(asset_id="a2"), other, DEDUP[:-1] + "b"),
        ],
        event_bus_name="test-bus",
    )
    assert all(ids)
    classic.put_events.assert_not_called()
    assert v2.put_events.call_count == 1
    kwargs = v2.put_events.call_args.kwargs
    assert kwargs["EventBusArn"] == V2_ARN
    first, second = kwargs["Entries"]
    # The entry's own keys, never the connector's default aggregate group or the
    # per-event-id dedup hash: per-source order, and a replay deduplicates.
    assert first["SystemMetadata"] == {"EventGroupId": GROUP, "DeduplicationId": DEDUP}
    assert second["SystemMetadata"] == {
        "EventGroupId": other,
        "DeduplicationId": DEDUP[:-1] + "b",
    }
    detail = json.loads(first["Detail"])
    assert (detail["event_group_id"], detail["deduplication_id"]) == (GROUP, DEDUP)


def test_on_eventsv2_a_deduplicated_entry_is_published(monkeypatch):
    _v2(monkeypatch, [{"SuccessCode": "DEDUPLICATED"}])
    ids = publish_ordered_events([OrderedEvent(_SegmentsAdded(asset_id="a1"), GROUP, DEDUP)])
    assert ids[0] is not None


def test_on_eventsv2_a_rejected_entry_is_none(monkeypatch):
    _v2(monkeypatch, [{"ErrorCode": "ValidationException", "ErrorMessage": "bad"}])
    assert publish_ordered_events([OrderedEvent(_SegmentsAdded(), GROUP, DEDUP)]) == [None]


def test_no_bus_publishes_nothing(monkeypatch):
    monkeypatch.delenv("EVENT_BUS_NAME")
    assert publish_ordered_events([OrderedEvent(_SegmentsAdded(), GROUP, DEDUP)]) == [None]


def test_the_tams_event_types_are_constants():
    names = [
        EventTypes.TAMS_FLOW_SEGMENTS_ADDED,
        EventTypes.TAMS_FLOW_SEGMENTS_DELETED,
        EventTypes.TAMS_FLOW_CREATED,
        EventTypes.TAMS_FLOW_UPDATED,
        EventTypes.TAMS_FLOW_DELETED,
        EventTypes.TAMS_SOURCE_CREATED,
        EventTypes.TAMS_SOURCE_UPDATED,
        EventTypes.TAMS_SOURCE_DELETED,
        EventTypes.TAMS_SOURCE_WATCHED,
        EventTypes.TAMS_SOURCE_IDLE,
        EventTypes.TAMS_RENDITIONS_REFRESH_DUE,
    ]
    assert len(set(names)) == 11
    assert all(name.startswith("Tams") for name in names)
    assert EventTypes.TAMS_DERIVED_SOURCE_CREATED == "TamsDerivedSourceCreated"
    assert EventTypes.ASSET_SOURCE_RENDITIONS_CHANGED == "AssetSourceRenditionsChanged"
