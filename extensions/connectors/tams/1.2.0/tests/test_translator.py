"""The translator: each delivery is one TAMS event per watched source, published at once
(live-source)."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from handler import translate_batch
from shared_utilities.tams import rendition_fixtures as rf
from state import WebhookRow, load_state

from tests._hooks import Context, make_hooked, put_row, sqs_event
from tests._live import Publisher, muxed, ns, registered, split, timerange, watch
from tests._store import PK

W = rf.W
#: The watched source's scope Sources, which the store webhook's filter already holds.
SCOPE = (W, rf.SRC_LIVE_VIDEO, rf.SRC_LIVE_AUDIO)
#: A second watched source whose scope shares the live root's member Source.
OTHER = "0bbbbbbb-0000-4000-8000-000000000001"


@pytest.fixture
def hooked(make_worker, table, clock):
    clock.now = rf.NOW
    store, _ = muxed()
    publisher = Publisher()
    hooked = make_hooked(make_worker, table, store, publisher=publisher)
    put_row(hooked.table, WebhookRow(webhook_id="wh-1", state="active", source_ids=SCOPE))
    hooked.publisher = publisher
    watch(table, W)
    registered(
        table,
        W,
        flow_ids=(rf.LIVE_ROOT, rf.STOPPED_ROOT, rf.LIVE_VIDEO, rf.LIVE_AUDIO),
        scope=SCOPE,
    )
    return hooked


def note(event_type: str, *, delivery: str = "dlv-1", **hint) -> dict:
    return {
        "v": 1,
        "kind": "tams.notification",
        "deliveryId": delivery,
        "endpointId": "whk_1",
        "tenantId": "t-1",
        "connectorId": "c-1",
        "receivedAt": "2026-11-10T18:00:00.500Z",
        "hint": {
            "eventType": event_type,
            "eventTimestamp": hint.pop("eventTimestamp", "2026-11-10T17:59:59.900Z"),
            "flowId": hint.pop("flowId", None),
            "sourceId": hint.pop("sourceId", None),
            "timerange": hint.pop("timerange", None),
            **hint,
        },
    }


def added(index: int, *, flow=rf.LIVE_ROOT, delivery: str = "dlv-1") -> dict:
    return note("flows/segments_added", delivery=delivery, flowId=flow, timerange=timerange(index))


def run(hooked, *bodies, start: int = 1):
    return translate_batch(hooked.worker, sqs_event(*bodies, start=start), Context())


def test_a_segments_added_delivery_is_one_event_with_the_envelope(hooked):
    answer = run(hooked, added(10))

    assert answer == {"batchItemFailures": []}
    (event,) = hooked.publisher.events
    assert event["detail_type"] == "TamsFlowSegmentsAdded"
    assert {k: event[k] for k in ("tenant_id", "connector_id", "connector_type", "provider")} == {
        "tenant_id": "t-1",
        "connector_id": "c-1",
        "connector_type": "tams",
        "provider": "tams",
    }
    assert event["asset_id"] == "asset-1" and event["source_ref"] == W
    assert event["store"] == "tams.example.test" and event["mode"] == "webhook"
    assert event["observed_by"] == "delivery" and event["delivery_id"] == "dlv-1"
    assert event["tams_event_type"] == "flows/segments_added"
    assert event["received_at"] == "2026-11-10T18:00:00.500Z"
    assert event["event_group_id"] == f"c-1:{W}"
    assert event["head"] == str(ns(11)) and event["head_moved"] is True
    assert event["segment_timerange"] == timerange(10)
    assert event["report_interval"] == 60
    assert event["provider_payload"] == {
        "provider": "tams",
        "schema": "tams.hint/1",
        "data": {
            "eventType": "flows/segments_added",
            "eventTimestamp": "2026-11-10T17:59:59.900Z",
            "flowId": rf.LIVE_ROOT,
            "sourceId": None,
            "timerange": timerange(10),
        },
    }
    state = load_state(hooked.table, PK, W)
    assert state.head == ns(11) and state.observed_at == "2026-11-10T18:00:00Z"
    assert state.segments_updated == "2026-11-10T17:59:59.900Z"
    # No store read and no assets call.
    assert hooked.store.calls == ()
    assert hooked.emitted.values("TamsEventsPublished", Kind="TamsFlowSegmentsAdded") == [1]


def test_every_store_event_type_maps_to_its_tams_event(hooked):
    bodies = [
        added(10, delivery="d1"),
        note("flows/segments_deleted", delivery="d2", flowId=rf.LIVE_ROOT, timerange=timerange(0)),
        note("flows/created", delivery="d3", flowId=rf.LIVE_VIDEO, sourceId=rf.SRC_LIVE_VIDEO),
        note("flows/updated", delivery="d4", flowId=rf.LIVE_ROOT, sourceId=W),
        note("flows/deleted", delivery="d5", flowId=rf.STOPPED_ROOT),
        note("sources/created", delivery="d6", sourceId=rf.SRC_LIVE_AUDIO),
        note("sources/updated", delivery="d7", sourceId=W),
        note("sources/deleted", delivery="d8", sourceId=rf.SRC_LIVE_VIDEO),
    ]
    run(hooked, *bodies)

    assert hooked.publisher.types() == [
        "TamsFlowSegmentsAdded",
        "TamsFlowSegmentsDeleted",
        "TamsFlowCreated",
        "TamsFlowUpdated",
        "TamsFlowDeleted",
        "TamsSourceCreated",
        "TamsSourceUpdated",
        "TamsSourceDeleted",
    ]
    by_type = {e["detail_type"]: e for e in hooked.publisher.events}
    assert by_type["TamsFlowCreated"]["flow_source_id"] == rf.SRC_LIVE_VIDEO
    assert by_type["TamsFlowDeleted"]["flow_source_id"] is None
    assert by_type["TamsSourceCreated"]["member"] is True
    assert by_type["TamsSourceUpdated"]["member"] is False
    # Every key is the delivery's, per asset and type.
    assert len({e["deduplication_id"] for e in hooked.publisher.events}) == 8
    # Every catalogue event asks for a rendition refresh.
    assert load_state(hooked.table, PK, W).renditions_requested_at == "2026-11-10T18:00:00Z"


def test_a_flow_shared_by_two_watched_sources_fans_out(hooked):
    watch(hooked.table, OTHER)
    registered(hooked.table, OTHER, asset_id="asset-2", flow_ids=(rf.LIVE_ROOT,))

    run(hooked, added(10))

    events = hooked.publisher.events
    assert sorted(e["asset_id"] for e in events) == ["asset-1", "asset-2"]
    assert {e["event_group_id"] for e in events} == {f"c-1:{W}", f"c-1:{OTHER}"}
    assert len({e["deduplication_id"] for e in events}) == 2
    assert hooked.emitted.values("TamsEventsFannedOut") == [1]


def test_a_hint_matching_no_watched_source_is_counted_and_acknowledged(hooked):
    answer = run(hooked, added(10, flow="77777777-7777-4777-8777-777777777777"))

    assert answer == {"batchItemFailures": []}
    assert hooked.publisher.events == []
    assert hooked.emitted.values("TamsEventsUnmatched") == [1]


def test_a_member_sources_change_maps_by_its_source_id(hooked):
    run(hooked, note("sources/updated", sourceId=rf.SRC_LIVE_AUDIO))

    (event,) = hooked.publisher.events
    assert event["source_ref"] == W and event["changed_source_id"] == rf.SRC_LIVE_AUDIO
    assert event["member"] is True


def test_the_head_moves_only_for_a_playing_flow_and_is_cumulative(hooked):
    run(hooked, added(10, delivery="d1"), added(12, delivery="d2"), added(11, delivery="d3"))
    # A non-playing root's segment matches but moves nothing.
    run(hooked, added(20, flow=rf.STOPPED_ROOT, delivery="d4"), start=10)

    heads = [(e["head"], e["head_moved"]) for e in hooked.publisher.events]
    assert heads == [
        (str(ns(11)), True),
        (str(ns(13)), True),
        (str(ns(13)), False),
        (str(ns(13)), False),
    ]
    assert load_state(hooked.table, PK, W).head == ns(13)


def test_a_split_sources_audio_segment_ending_with_the_video_moves_nothing(
    make_worker, table, clock
):
    clock.now = rf.NOW
    store, source = split()
    publisher = Publisher()
    hooked = make_hooked(make_worker, table, store, publisher=publisher)
    put_row(table, WebhookRow(webhook_id="wh-1", state="active", source_ids=(source,)))
    watch(table, source)
    registered(
        table,
        source,
        playing=(rf.SPLIT_V, rf.SPLIT_EN),
        flow_ids=(rf.SPLIT_C, rf.SPLIT_V, rf.SPLIT_EN, rf.SPLIT_FR),
    )
    hooked.publisher = publisher

    run(hooked, added(10, flow=rf.SPLIT_V, delivery="v"), added(10, flow=rf.SPLIT_EN, delivery="a"))
    run(hooked, added(10, flow=rf.SPLIT_FR, delivery="fr"), start=5)

    assert [e["head_moved"] for e in publisher.events] == [True, False, False]


def test_segments_deleted_moves_available_from_with_the_removed_span(hooked):
    run(
        hooked,
        added(10, delivery="a"),
        note("flows/segments_deleted", delivery="d1", flowId=rf.LIVE_ROOT, timerange=timerange(2)),
        note("flows/segments_deleted", delivery="d2", flowId=rf.LIVE_ROOT, timerange=timerange(1)),
    )

    first, second = hooked.publisher.of("TamsFlowSegmentsDeleted")
    assert first["available_from"] == str(ns(3)) and first["available_from_moved"] is True
    assert first["removed"] == {"start": str(ns(3)), "end": str(ns(3))}
    assert second["available_from"] == str(ns(3)) and second["available_from_moved"] is False
    assert "removed" not in second
    run(
        hooked,
        note("flows/segments_deleted", delivery="d3", flowId=rf.LIVE_ROOT, timerange=timerange(5)),
        start=9,
    )
    third = hooked.publisher.of("TamsFlowSegmentsDeleted")[-1]
    assert third["removed"] == {"start": str(ns(3)), "end": str(ns(6))}


def test_write_since_is_stamped_once_with_the_setting_on_and_removed_with_it_off(
    make_worker, table, clock
):
    clock.now = rf.NOW
    store, _ = muxed()
    config = json.dumps(
        {
            "integrationId": "int-1",
            "ingestMode": "webhook",
            "writeIntegrationId": "int-write",
            "createDerivedAssetSources": True,
        }
    )
    publisher = Publisher()
    hooked = make_hooked(make_worker, table, store, config=config, publisher=publisher)
    put_row(table, WebhookRow(webhook_id="wh-1", state="active", source_ids=(W,)))
    watch(table, W)
    registered(table, W)

    translate_batch(hooked.worker, sqs_event(added(10, delivery="a"), added(11, delivery="b")))
    assert load_state(table, PK, W).write_since == ns(11)

    hooked.worker.connector_config = config.replace(
        '"createDerivedAssetSources": true', '"createDerivedAssetSources": false'
    )
    translate_batch(hooked.worker, sqs_event(added(12, delivery="c"), start=5))
    assert load_state(table, PK, W).write_since is None


def test_a_refused_entry_fails_the_rest_of_the_batch_and_its_redelivery_says_the_same(hooked):
    hooked.publisher.fail = True
    answer = run(hooked, added(10, delivery="d1"), added(11, delivery="d2"))

    assert answer == {"batchItemFailures": [{"itemIdentifier": "m-1"}, {"itemIdentifier": "m-2"}]}
    refused = hooked.publisher.refused[0]
    state = load_state(hooked.table, PK, W)
    assert state.error == {
        "code": "EVENT_PUBLISH_FAILED",
        "message": "An event could not be published",
        "origin": "publish",
    }

    hooked.publisher.fail = False
    answer = run(hooked, added(10, delivery="d1"), added(11, delivery="d2"))

    assert answer == {"batchItemFailures": []}
    redelivered = hooked.publisher.events[0]
    assert redelivered["deduplication_id"] == refused["deduplication_id"]
    # The delivery that raised the head says so again on its redelivery.
    assert (redelivered["head"], redelivered["head_moved"]) == (str(ns(11)), True)
    assert load_state(hooked.table, PK, W).error is None


def test_a_successful_batch_leaves_a_read_or_check_error_in_place(hooked):
    registered(
        hooked.table,
        W,
        error={"code": "STORE_UNAVAILABLE", "message": "x", "origin": "store_read"},
    )
    run(hooked, added(10))
    assert load_state(hooked.table, PK, W).error["code"] == "STORE_UNAVAILABLE"


def test_a_polling_worker_acknowledges_the_batch(make_worker, table, clock):
    clock.now = rf.NOW
    store, _ = muxed()
    publisher = Publisher()
    hooked = make_hooked(make_worker, table, store, publisher=publisher)
    watch(table, W)
    registered(table, W)

    answer = translate_batch(hooked.worker, sqs_event(added(10)))

    assert answer == {"batchItemFailures": []} and publisher.events == []


def test_a_queued_sweep_and_a_hint_with_extra_fields_are_acknowledged(hooked):
    body = added(10)
    body["hint"]["url"] = "https://example.test/presigned"
    answer = run(hooked, {"v": 1, "kind": "sweep", "sourceRef": W}, body)

    assert answer == {"batchItemFailures": []}
    assert hooked.publisher.events == []


def test_a_short_time_budget_returns_the_rest_unreached(hooked):
    answer = translate_batch(
        hooked.worker,
        sqs_event(added(10, delivery="a"), added(11, delivery="b")),
        Context([60_000, 1_000]),
    )
    assert answer == {"batchItemFailures": [{"itemIdentifier": "m-2"}]}
    assert len(hooked.publisher.events) == 1


def test_a_check_queued_with_deliveries_runs_after_them(hooked, monkeypatch):
    checks = []
    monkeypatch.setattr(hooked.worker.hooks, "check", lambda **kw: checks.append(kw))
    run(hooked, added(10), {"v": 1, "kind": "check"})
    assert len(checks) == 1 and hooked.publisher.types() == ["TamsFlowSegmentsAdded"]


def test_a_source_whose_scope_names_a_new_member_syncs_the_filters(hooked, monkeypatch):
    synced = []
    monkeypatch.setattr(hooked.worker.hooks, "sync", lambda **kw: synced.append(kw))
    run(hooked, added(10))
    assert synced == []
    # A snapshot reported a member Source the store webhook's filter lacks.
    registered(hooked.table, W, scope=(*SCOPE, rf.SRC_STOPPED_VIDEO))
    run(hooked, added(11, delivery="d2"), start=5)
    assert len(synced) == 1


def test_last_delivery_at_is_written_at_most_once_a_minute(hooked, clock):
    run(hooked, added(10, delivery="a"))
    first = hooked.row().last_delivery_at
    clock.now = rf.NOW + timedelta(seconds=30)
    run(hooked, added(11, delivery="b"), start=4)
    assert hooked.row().last_delivery_at == first
