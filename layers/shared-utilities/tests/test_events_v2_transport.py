"""EventsV2 transport and event groups (shared_utilities.events / event_groups).


What the tests pin:

* ``EVENT_BUS_ARN`` (a V2 ARN) selects the ``eventbridgev2`` client; without it the
  classic path is byte-for-byte what it was.
* Every V2 entry carries ``EventGroupId`` and ``DeduplicationId``; the dedup key
  binds source and detail type so a forwarded event with a kept ``event_id`` and a
  new detail type is NOT suppressed (finding E-3).
* ``DEDUPLICATED`` is a success, counted on its own metric; an ``ErrorCode`` is a
  failure on ``PublishFailed``.
* An explicitly different bus or an injected client stays classic.
* A missing V2 client (old botocore) falls back to classic and says so.
* Groups: dataclass override, per-source aggregate, group-of-one fallback, bounds.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import ClassVar
from unittest.mock import MagicMock

import pytest
import shared_utilities.events as events_mod
from shared_utilities.event_groups import (
    MAX_GROUP_ID_LENGTH,
    deduplication_id,
    group_key,
    resolve_event_group,
)
from shared_utilities.events import publish_detail, publish_event, publish_events, publish_realtime
from shared_utilities.request_context import clear_request_context

V2_ARN = (
    "arn:aws:events:us-east-1:123456789012:event-busv2/ml2-dev-events/abcdefghijklmnopqrstuvwxy"
)
CLASSIC = "ml2-dev-events"


@dataclass
class AssetCreated:
    asset_id: str
    tenant_id: str = "t-1"
    source: str = "media-lake.assets"
    detail_type: str = "AssetCreated"


@dataclass
class Telemetry:
    event_group_by: ClassVar[str | None] = None
    tenant_id: str = "t-1"
    source: str = "media-lake.search"
    detail_type: str = "SearchExecuted"


@dataclass
class GroupedByCollection:
    event_group_by: ClassVar[str | None] = "collection_id"
    asset_id: str = "a-1"
    collection_id: str = "c-9"
    tenant_id: str = "t-1"
    source: str = "media-lake.assets"
    detail_type: str = "AddedToCollection"


@dataclass
class WithOptionalField:
    event_omit_when_none: ClassVar[tuple[str, ...]] = ("backfillId",)
    backfillId: str | None = None  # noqa: N815 - a contract field name
    tenant_id: str = "t-1"
    source: str = "media-lake.search"
    detail_type: str = "SavedMatchHit"


@pytest.fixture(autouse=True)
def _clients(monkeypatch):
    clear_request_context()
    v2, classic = MagicMock(), MagicMock()
    v2.put_events.return_value = {
        "FailedEntryCount": 0,
        "Entries": [{"EventId": "e", "SuccessCode": "PUBLISHED"}],
    }
    classic.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{"EventId": "e"}]}
    monkeypatch.setattr(events_mod, "_events_v2_client", v2)
    monkeypatch.setattr(events_mod, "_events_client", classic)
    monkeypatch.setenv("EVENT_BUS_NAME", CLASSIC)
    monkeypatch.setenv("EVENT_BUS_ARN", V2_ARN)
    yield v2, classic
    clear_request_context()


def _entries(client) -> list[dict]:
    return client.put_events.call_args.kwargs["Entries"]


class TestTransportSelection:
    def test_v2_arn_selects_eventsv2(self, _clients):
        v2, classic = _clients
        assert publish_event(AssetCreated(asset_id="a-1"))
        assert v2.put_events.call_args.kwargs["EventBusArn"] == V2_ARN
        classic.put_events.assert_not_called()
        (entry,) = _entries(v2)
        assert "EventBusName" not in entry
        assert set(entry["SystemMetadata"]) == {"EventGroupId", "DeduplicationId"}

    def test_without_arn_classic_is_unchanged(self, _clients, monkeypatch):
        v2, classic = _clients
        monkeypatch.delenv("EVENT_BUS_ARN")
        assert publish_event(AssetCreated(asset_id="a-1"))
        v2.put_events.assert_not_called()
        (entry,) = _entries(classic)
        assert entry["EventBusName"] == CLASSIC and "SystemMetadata" not in entry

    def test_classic_arn_in_env_is_not_v2(self, _clients, monkeypatch):
        v2, classic = _clients
        monkeypatch.setenv("EVENT_BUS_ARN", "arn:aws:events:us-east-1:1:event-bus/x")
        publish_event(AssetCreated(asset_id="a-1"))
        v2.put_events.assert_not_called()
        classic.put_events.assert_called_once()

    def test_naming_the_app_bus_still_uses_v2(self, _clients):
        v2, _ = _clients
        publish_event(AssetCreated(asset_id="a-1"), event_bus_name=CLASSIC)
        v2.put_events.assert_called_once()

    def test_a_different_bus_stays_classic(self, _clients):
        v2, classic = _clients
        other = "arn:aws:events:us-west-2:1:event-bus/primary"
        publish_detail("media-lake.config", "X", {"tenant_id": "t"}, event_bus_name=other)
        v2.put_events.assert_not_called()
        assert _entries(classic)[0]["EventBusName"] == other

    def test_an_injected_client_stays_classic(self, _clients):
        v2, _ = _clients
        injected = MagicMock()
        injected.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{}]}
        publish_detail("media-lake.config", "X", {"tenant_id": "t"}, client=injected)
        v2.put_events.assert_not_called()
        injected.put_events.assert_called_once()

    def test_no_bus_at_all_suppresses(self, _clients, monkeypatch):
        monkeypatch.delenv("EVENT_BUS_ARN")
        monkeypatch.delenv("EVENT_BUS_NAME")
        assert publish_event(AssetCreated(asset_id="a-1")) is None

    def test_missing_v2_client_falls_back_to_classic(self, _clients, monkeypatch, capsys):
        _, classic = _clients
        monkeypatch.setattr(events_mod, "_events_v2_client", None)

        def boom(_name):
            raise RuntimeError("UnknownServiceError: eventbridgev2")

        monkeypatch.setattr(events_mod.boto3, "client", boom)
        assert publish_event(AssetCreated(asset_id="a-1"))
        classic.put_events.assert_called_once()
        assert "PublishTransportFallback" in capsys.readouterr().out


class TestV2Verdicts:
    def test_deduplicated_is_success_with_its_own_metric(self, _clients, capsys):
        v2, _ = _clients
        v2.put_events.return_value = {
            "FailedEntryCount": 0,
            "Entries": [{"EventId": "e", "SuccessCode": "DEDUPLICATED"}],
        }
        assert publish_event(AssetCreated(asset_id="a-1"))
        out = capsys.readouterr().out
        assert "PublishDeduplicated" in out and "PublishFailed" not in out

    def test_error_code_is_a_failure(self, _clients, capsys):
        v2, _ = _clients
        v2.put_events.return_value = {
            "FailedEntryCount": 1,
            "Entries": [{"ErrorCode": "ThrottlingException", "ErrorMessage": "slow"}],
        }
        assert publish_event(AssetCreated(asset_id="a-1")) is None
        assert "PublishFailed" in capsys.readouterr().out

    def test_transport_exception_is_a_failure_not_a_raise(self, _clients):
        v2, _ = _clients
        v2.put_events.side_effect = RuntimeError("endpoint down")
        assert publish_event(AssetCreated(asset_id="a-1")) is None

    def test_batch_is_one_call_per_hundred(self, _clients):
        v2, _ = _clients
        v2.put_events.side_effect = [
            {"FailedEntryCount": 0, "Entries": [{"SuccessCode": "PUBLISHED"}] * 100},
            {"FailedEntryCount": 0, "Entries": [{"SuccessCode": "PUBLISHED"}] * 5},
        ]
        results = publish_events([AssetCreated(asset_id=str(i)) for i in range(105)])
        assert v2.put_events.call_count == 2 and all(results)

    def test_a_batch_is_split_before_its_entries_exceed_the_request_size(self, _clients):
        """Ten 300 KB events in one PutEvents would exceed the 1 MB request limit and
        fail all ten together; the batch is cut by size as well as by count."""
        v2, _ = _clients
        v2.put_events.side_effect = lambda **kw: {
            "FailedEntryCount": 0,
            "Entries": [{"SuccessCode": "PUBLISHED"}] * len(kw["Entries"]),
        }
        big = [AssetCreated(asset_id=f"{i}-" + "x" * (300 * 1024)) for i in range(10)]
        assert all(publish_events(big))
        sizes = [
            sum(len(e["Detail"]) for e in call.kwargs["Entries"])
            for call in v2.put_events.call_args_list
        ]
        assert len(sizes) > 1 and max(sizes) <= events_mod.MAX_REQUEST_BYTES
        assert sum(len(c.kwargs["Entries"]) for c in v2.put_events.call_args_list) == 10

    def test_one_oversized_event_is_sent_on_its_own(self):
        chunks = events_mod._chunks(
            [
                type("I", (), {"source": "s", "detail_type": "t", "detail_json": "x" * n})()
                for n in (10, events_mod.MAX_REQUEST_BYTES + 1, 10)
            ],
            100,
        )
        assert [len(c) for c in chunks] == [1, 1, 1]

    def test_realtime_groups_by_first_channel(self, _clients):
        v2, _ = _clients
        publish_realtime(
            source="media-lake.connectors",
            tenant_id="t-1",
            channels=["connectors:connector:c-1", "connectors:tenant:t-1"],
            message_type="x",
            payload={},
        )
        group = _entries(v2)[0]["SystemMetadata"]["EventGroupId"]
        assert group == "t-1:channel:connectors:connector:c-1"


class TestGroups:
    def test_source_aggregate(self, _clients):
        v2, _ = _clients
        publish_event(AssetCreated(asset_id="a-9"))
        assert _entries(v2)[0]["SystemMetadata"]["EventGroupId"] == "t-1:asset:a-9"

    def test_class_override(self, _clients):
        v2, _ = _clients
        publish_event(GroupedByCollection())
        assert _entries(v2)[0]["SystemMetadata"]["EventGroupId"] == "t-1:collection:c-9"

    def test_a_declared_optional_field_leaves_the_detail_while_none(self, _clients):
        v2, _ = _clients
        publish_event(WithOptionalField())
        publish_event(WithOptionalField(backfillId="bf_1"))
        first, second = (
            json.loads(call.kwargs["Entries"][0]["Detail"]) for call in v2.put_events.call_args_list
        )
        assert "backfillId" not in first
        assert second["backfillId"] == "bf_1"

    def test_ungrouped_class_is_a_group_of_one(self, _clients):
        v2, _ = _clients
        publish_event(Telemetry())
        meta = _entries(v2)[0]["SystemMetadata"]
        detail = json.loads(_entries(v2)[0]["Detail"])
        assert meta["EventGroupId"] == f"t-1:event:{detail['event_id']}"

    def test_publish_detail_group_by(self, _clients):
        v2, _ = _clients
        publish_detail(
            "media-lake.pipelines",
            "TriggerRejected",
            {"tenant_id": "t", "pipeline_id": "p-1", "execution_id": "x"},
            group_by="pipeline_id",
        )
        assert _entries(v2)[0]["SystemMetadata"]["EventGroupId"] == "t:pipeline:p-1"

    def test_unknown_source_never_shares_a_group(self):
        a = resolve_event_group("media-lake.unknown", {"asset_id": "a"}, event_id="e1")
        b = resolve_event_group("media-lake.unknown", {"asset_id": "a"}, event_id="e2")
        assert a != b

    def test_nested_values_are_not_aggregates(self):
        g = resolve_event_group("media-lake.assets", {"asset_id": {"x": 1}}, event_id="e")
        assert g.endswith(":event:e")

    def test_long_or_unsafe_keys_are_hashed_and_bounded(self):
        long_key = group_key("t-1", "asset_id", "a" * 500)
        unsafe = group_key("t-1", "asset_id", "naïve café")
        for key in (long_key, unsafe):
            assert len(key) <= MAX_GROUP_ID_LENGTH
            assert key.startswith("t-1:asset:h:")
            assert key.isascii()


class TestDeduplication:
    def test_detail_type_is_part_of_the_key(self):
        """A forwarded event keeps its event_id; a new detail type must not dedupe."""
        assert deduplication_id("s", "A", "e") != deduplication_id("s", "B", "e")

    def test_forwarded_detail_keeps_event_id_and_gets_a_new_key(self, _clients):
        v2, _ = _clients
        publish_detail("media-lake.assets", "First", {"tenant_id": "t", "event_id": "e-1"})
        first = _entries(v2)[0]["SystemMetadata"]["DeduplicationId"]
        publish_detail("media-lake.assets", "Second", {"tenant_id": "t", "event_id": "e-1"})
        second = _entries(v2)[0]["SystemMetadata"]["DeduplicationId"]
        assert first != second

    def test_key_fits_the_api_limit(self):
        assert len(deduplication_id("s" * 256, "d" * 128, "e" * 64)) <= 128


class TestPreparedEvents:
    """The outbox records an event once and may publish it more than once."""

    def test_a_prepared_event_republishes_with_the_same_identity(self, _clients):
        from shared_utilities.events import prepare_event, publish_prepared

        v2, _classic = _clients
        prepared = prepare_event(AssetCreated(asset_id="a-1"))
        assert publish_prepared([prepared]) == [True]
        (first,) = _entries(v2)
        assert publish_prepared([prepared]) == [True]
        (second,) = _entries(v2)
        assert first["SystemMetadata"] == second["SystemMetadata"]
        assert first["SystemMetadata"]["EventGroupId"] == group_key("t-1", "asset_id", "a-1")
        assert json.loads(first["Detail"])["event_id"] == prepared.event_id

    def test_preparing_needs_no_bus(self, monkeypatch):
        from shared_utilities.events import prepare_event, publish_prepared

        monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
        monkeypatch.delenv("EVENT_BUS_ARN", raising=False)
        prepared = prepare_event(AssetCreated(asset_id="a-1"))
        assert prepared.event_id
        assert publish_prepared([prepared]) == [False]
