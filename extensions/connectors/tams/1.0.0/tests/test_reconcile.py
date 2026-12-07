"""``reconcile``: the tick's work on one source — the poller (poll mode), the missed-segment
sweep (webhook mode), ``TamsSourceIdle``, ``TamsRenditionsRefreshDue`` and the status
fields connector health reads (live-source)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from handler import answer, translate_batch
from shared_utilities.http_exceptions import HttpUnauthorizedError
from shared_utilities.tams import TamsFlow
from shared_utilities.tams import rendition_fixtures as rf
from state import WebhookRow, load_state

from tests._hooks import Context, make_hooked, put_row, sqs_event
from tests._live import Publisher, muxed, ns, registered, segment, split, timerange, watch
from tests._store import PK

W = rf.W
RECONCILE = {"action": "reconcile", "sourceRef": W, "origin": "tick"}
SCOPE = (W, rf.SRC_LIVE_VIDEO, rf.SRC_LIVE_AUDIO)


@pytest.fixture
def publisher() -> Publisher:
    return Publisher()


@pytest.fixture
def polled(table, make_worker, clock, publisher):
    """A poll-mode worker over the muxed store, its source registered."""
    clock.now = rf.NOW
    store, _ = muxed(10)
    watch(table, W)
    registered(table, W)
    worker = make_worker(store, publisher=publisher)
    return worker, store


def _calls(store) -> int:
    return len(store.calls)


# ---------------------------------------------------------------- poll mode


def test_a_poll_reads_three_requests_for_a_muxed_source_and_publishes_the_head(
    polled, publisher, table
):
    worker, store = polled
    result = answer(worker, RECONCILE)

    assert result["ok"], result
    assert _calls(store) == 3
    (added,) = publisher.of("TamsFlowSegmentsAdded")
    assert added["head"] == str(ns(10)) and added["head_moved"] is True
    assert added["observed_by"] == "poll" and added["mode"] == "poll"
    assert added["flow_id"] == rf.LIVE_ROOT
    assert added["provider_payload"]["schema"] == "tams.poll/1"
    assert added["report_interval"] == 60  # pollIntervalMinutes 1
    (deleted,) = publisher.of("TamsFlowSegmentsDeleted")
    assert deleted["available_from"] == str(ns(0))
    state = load_state(table, PK, W)
    assert state.head == ns(10) and state.available_from == ns(0)
    assert state.observed_at == "2026-11-10T18:00:00Z"
    assert state.report_interval == 60
    assert state.succeeded_at == "2026-11-10T18:00:00Z" and state.failure_count == 0


def test_a_poll_reads_five_requests_for_a_split_source_and_never_the_collector(
    table, make_worker, clock, publisher
):
    clock.now = rf.NOW
    store, source = split(video=10, audio=9)
    watch(table, source)
    registered(table, source, playing=(rf.SPLIT_V, rf.SPLIT_EN))
    worker = make_worker(store, publisher=publisher)

    answer(worker, {"action": "reconcile", "sourceRef": source})

    assert _calls(store) == 5
    assert all(c.resource_id != rf.SPLIT_C for c in store.calls[1:])
    (added,) = publisher.of("TamsFlowSegmentsAdded")
    # The head is the latest end across the playing flows.
    assert added["head"] == str(ns(10))


def test_a_poll_publishes_at_most_one_media_event_of_each_kind_and_nothing_when_current(
    polled, publisher, clock
):
    worker, store = polled
    answer(worker, RECONCILE)
    for index in range(10, 14):
        store.put_segment(segment(rf.LIVE_ROOT, index))
    clock.now = rf.NOW + timedelta(minutes=1)
    answer(worker, RECONCILE)
    clock.now = rf.NOW + timedelta(minutes=2)
    answer(worker, RECONCILE)

    heads = [e["head"] for e in publisher.of("TamsFlowSegmentsAdded")]
    assert heads == [str(ns(10)), str(ns(14))]
    assert len(publisher.of("TamsFlowSegmentsDeleted")) == 1


def test_two_flows_created_in_one_poll_give_two_events_with_their_own_keys(
    polled, publisher, clock
):
    worker, store = polled
    answer(worker, RECONCILE)  # the first poll only records the roots
    assert publisher.of("TamsFlowCreated") == []
    for flow_id in ("0f000000-0000-4000-8000-0000000000a1", "0f000000-0000-4000-8000-0000000000a2"):
        store._flows[flow_id] = TamsFlow(id=flow_id, source_id=W, format=rf.MULTI)
    clock.now = rf.NOW + timedelta(minutes=1)

    answer(worker, RECONCILE)

    created = publisher.of("TamsFlowCreated")
    assert [e["flow_id"] for e in created] == [
        "0f000000-0000-4000-8000-0000000000a1",
        "0f000000-0000-4000-8000-0000000000a2",
    ]
    assert len({e["deduplication_id"] for e in created}) == 2
    assert all(e["tams_event_type"] == "flows/created" for e in created)


def test_a_root_that_stops_is_a_flow_updated_and_one_that_goes_is_a_flow_deleted(
    polled, publisher, clock
):
    worker, store = polled
    answer(worker, RECONCILE)
    clock.now = rf.NOW + timedelta(hours=2)  # the live root is no longer growing
    store._flows.pop(rf.STOPPED_ROOT)

    answer(worker, RECONCILE)

    assert [e["flow_id"] for e in publisher.of("TamsFlowUpdated")] == [rf.LIVE_ROOT]
    assert [e["flow_id"] for e in publisher.of("TamsFlowDeleted")] == [rf.STOPPED_ROOT]


def test_a_refused_poll_event_is_published_again_next_tick(polled, publisher, table, clock):
    worker, store = polled
    publisher.fail = {"TamsFlowSegmentsAdded"}
    answer(worker, RECONCILE)
    state = load_state(table, PK, W)
    assert state.head is None
    assert state.error["code"] == "EVENT_PUBLISH_FAILED" and state.error["origin"] == "publish"

    publisher.fail = False
    clock.now = rf.NOW + timedelta(minutes=1)
    answer(worker, RECONCILE)

    assert [e["head"] for e in publisher.of("TamsFlowSegmentsAdded")] == [str(ns(10))]
    assert load_state(table, PK, W).error is None


def test_a_store_that_refuses_the_credential_records_it_and_a_clean_poll_clears_it(
    polled, publisher, table, clock, monkeypatch
):
    worker, store = polled
    real = store.list_flows

    def refuse(**_kwargs):
        raise HttpUnauthorizedError("no", service_name="tams")

    monkeypatch.setattr(store, "list_flows", refuse)
    answer(worker, RECONCILE)
    state = load_state(table, PK, W)
    assert state.error["code"] == "STORE_AUTH_FAILED" and state.error["origin"] == "store_read"
    assert state.failure_count == 1
    assert state.observed_at == "2026-11-10T18:00:00Z"

    monkeypatch.setattr(store, "list_flows", real)
    clock.now = rf.NOW + timedelta(minutes=1)
    answer(worker, RECONCILE)
    state = load_state(table, PK, W)
    assert state.error is None and state.failure_count == 0
    assert state.succeeded_at == "2026-11-10T18:01:00Z"


# -------------------------------------------------------------- webhook mode


@pytest.fixture
def swept(make_worker, table, clock, publisher):
    """A webhook-mode worker; deliveries have brought the head to ``ns(10)``."""
    clock.now = rf.NOW
    store, _ = muxed(10)
    hooked = make_hooked(make_worker, table, store, publisher=publisher)
    put_row(table, WebhookRow(webhook_id="wh-1", state="active", source_ids=SCOPE))
    watch(table, W)
    registered(table, W, scope=SCOPE, head=ns(10), available_from=ns(0))
    return hooked


def _added(index: int, delivery: str) -> dict:
    return {
        "v": 1,
        "kind": "tams.notification",
        "deliveryId": delivery,
        "endpointId": "whk_1",
        "tenantId": "t-1",
        "connectorId": "c-1",
        "receivedAt": "2026-11-10T18:00:00Z",
        "hint": {
            "eventType": "flows/segments_added",
            "eventTimestamp": "2026-11-10T18:00:00Z",
            "flowId": rf.LIVE_ROOT,
            "sourceId": None,
            "timerange": timerange(index),
        },
    }


def test_the_sweep_publishes_nothing_while_the_deliveries_are_current(swept, publisher):
    store = swept.store
    answer(swept.worker, RECONCILE)

    assert publisher.of("TamsFlowSegmentsAdded") == []
    assert publisher.of("TamsFlowSegmentsDeleted") == []
    assert _calls(store) == 3


def test_the_sweep_recovers_lost_trailing_hints_before_complete(swept, publisher, table, clock):
    store = swept.store
    # The store's last segments and a retention run arrived, but no hint did.
    for index in range(10, 13):
        store.put_segment(segment(rf.LIVE_ROOT, index))
    store._segments[rf.LIVE_ROOT] = [
        s for s in store._segments[rf.LIVE_ROOT] if s.object_id[-5:] >= "00002"
    ]
    store.touch_flow(rf.LIVE_ROOT, rf.NOW - timedelta(hours=2))
    clock.now = rf.NOW

    answer(swept.worker, RECONCILE)

    (added,) = publisher.of("TamsFlowSegmentsAdded")
    assert (added["observed_by"], added["head"], added["head_moved"]) == (
        "sweep",
        str(ns(13)),
        True,
    )
    (deleted,) = publisher.of("TamsFlowSegmentsDeleted")
    assert deleted["removed"] == {"start": str(ns(0)), "end": str(ns(2))}
    # The sweep ran before the idle decision, so complete carries the true head.
    (idle,) = publisher.of("TamsSourceIdle")
    assert (idle["idle_kind"], idle["head"]) == ("complete", str(ns(13)))
    assert publisher.types().index("TamsFlowSegmentsAdded") < publisher.types().index(
        "TamsSourceIdle"
    )
    assert load_state(table, PK, W).end == ns(13)
    # No catalogue event from the sweep, though the store's flow list never matched.
    assert not {"TamsFlowCreated", "TamsFlowUpdated", "TamsFlowDeleted"} & set(publisher.types())


def test_a_delivery_after_the_sweep_for_the_same_segment_moves_nothing(swept, publisher):
    swept.store.put_segment(segment(rf.LIVE_ROOT, 10))
    answer(swept.worker, RECONCILE)
    translate_batch(swept.worker, sqs_event(_added(10, "late")), Context())

    sweep, late = publisher.of("TamsFlowSegmentsAdded")
    assert sweep["head_moved"] is True
    assert (late["head"], late["head_moved"]) == (str(ns(11)), False)


def test_a_degraded_webhook_still_moves_the_head_every_tick_at_its_interval(
    swept, publisher, table, clock
):
    put_row(
        table,
        WebhookRow(
            webhook_id="wh-1",
            state="degraded",
            source_ids=SCOPE,
            last_error={"code": "STORE_UNAVAILABLE", "message": "the store answered 503"},
        ),
    )
    store = swept.store
    for tick in range(3):
        store.put_segment(segment(rf.LIVE_ROOT, 10 + tick))
        store.touch_flow(rf.LIVE_ROOT, clock.now)
        answer(swept.worker, RECONCILE)
        clock.now += timedelta(minutes=5)

    heads = [(e["head"], e["report_interval"]) for e in publisher.of("TamsFlowSegmentsAdded")]
    assert heads == [(str(ns(11)), 300), (str(ns(12)), 300), (str(ns(13)), 300)]
    state = load_state(table, PK, W)
    # The failing check is on every watched source, with its own origin.
    assert state.error == {
        "code": "STORE_UNAVAILABLE",
        "message": "the store answered 503",
        "origin": "webhook_check",
    }
    assert state.report_interval == 300


def test_a_clean_check_clears_only_its_own_error(swept, table):
    registered(
        table,
        W,
        scope=SCOPE,
        head=ns(10),
        available_from=ns(0),
        error={"code": "EVENT_PUBLISH_FAILED", "message": "x", "origin": "publish"},
    )
    answer(swept.worker, RECONCILE)  # nothing to publish; the check is clean
    assert load_state(table, PK, W).error["origin"] == "publish"
    assert swept.worker.publisher.events == []
    registered(
        table,
        W,
        scope=SCOPE,
        head=ns(10),
        available_from=ns(0),
        error={"code": "STORE_UNAVAILABLE", "message": "x", "origin": "webhook_check"},
    )
    answer(swept.worker, RECONCILE)
    assert load_state(table, PK, W).error is None


def test_a_quiet_webhook_source_is_stamped_every_tick(swept, table, clock):
    for minutes in (0, 5, 10):
        clock.now = rf.NOW + timedelta(minutes=minutes)
        answer(swept.worker, RECONCILE)
        assert load_state(table, PK, W).observed_at == clock.now.isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------- idle


def test_idle_is_quiet_every_tick_in_the_window_then_complete_once(swept, publisher, table, clock):
    registered(table, W, scope=SCOPE, head=ns(10), segments_updated="2026-11-10T17:59:00Z")
    kinds = []
    for minutes in (0, 5, 10, 61, 66):
        clock.now = rf.NOW + timedelta(minutes=minutes)
        answer(swept.worker, RECONCILE)
        kinds = [e["idle_kind"] for e in publisher.of("TamsSourceIdle")]
    # 60 s since the last segment is inside the 120 s quiet window; then quiet per tick,
    # one complete after completeAfterSeconds (3600), and nothing after it.
    assert kinds == ["quiet", "quiet", "complete"]
    idle = publisher.of("TamsSourceIdle")[-1]
    assert idle["head"] == str(ns(10)) and idle["report_interval"] == 60
    assert load_state(table, PK, W).end == ns(10)


def test_new_media_after_complete_reopens(swept, publisher, table, clock):
    registered(table, W, scope=SCOPE, head=ns(10), end=ns(10))
    translate_batch(swept.worker, sqs_event(_added(10, "new")), Context())
    assert load_state(table, PK, W).end is None


# -------------------------------------------------------------- refresh due


def test_refresh_due_after_the_interval_and_not_before(polled, publisher, table, clock):
    worker, _store = polled
    registered(table, W, renditions_requested_at="2026-11-10T17:55:00Z")
    answer(worker, RECONCILE)
    assert publisher.of("TamsRenditionsRefreshDue") == []  # 5 of 10 minutes (poll mode)

    clock.now = rf.NOW + timedelta(minutes=5)
    answer(worker, RECONCILE)
    (due,) = publisher.of("TamsRenditionsRefreshDue")
    assert due["observed_by"] == "tick" and due["tams_event_type"] is None
    assert load_state(table, PK, W).renditions_requested_at == "2026-11-10T18:05:00Z"


def test_the_webhook_mode_refresh_waits_an_hour_by_default(swept, publisher, table, clock):
    registered(table, W, scope=SCOPE, head=ns(10), renditions_requested_at="2026-11-10T17:30:00Z")
    answer(swept.worker, RECONCILE)
    assert publisher.of("TamsRenditionsRefreshDue") == []
    clock.now = rf.NOW + timedelta(minutes=30)
    answer(swept.worker, RECONCILE)
    assert len(publisher.of("TamsRenditionsRefreshDue")) == 1


def test_a_source_watched_on_2_3_0_is_registered_on_the_first_tick_after_the_upgrade(
    table, platform, make_worker, clock, publisher
):
    """A row from an earlier worker has the asset and the head, but no store or playing flows: the tick
    registers it again (same asset, by its source location) instead of skipping it."""
    clock.now = rf.NOW
    store, source = muxed()
    watch(table, source)
    table.put_item(
        Item={
            "PK": PK,
            "SK": f"SOURCESTATE#{source}",
            "source_ref": source,
            "asset_id": "asset-1",
            "flow_id": rf.LIVE_ROOT,
            "head": str(ns(10)),
            "clock": "epoch_tai",
        }
    )
    worker = make_worker(store, publisher=publisher)

    result = answer(worker, {"action": "reconcile", "sourceRef": source, "origin": "tick"})

    assert result["ok"], result
    assert result["result"]["reregistered"] is True
    assert result["result"]["assetId"] == "asset-1"
    state = load_state(table, PK, source)
    assert state.asset_id == "asset-1" and state.store == "tams.example.test"
    assert state.playing_flow_ids == (rf.LIVE_ROOT,)
    assert [e["detail_type"] for e in publisher.events] == ["TamsSourceWatched"]

    # The next tick is the 1.0.0 poll, with no second registration.
    again = answer(worker, {"action": "reconcile", "sourceRef": source, "origin": "tick"})
    assert "skipped" not in again["result"] and "reregistered" not in again["result"]
    assert len(platform.registrations) == 1


def test_an_unregistered_source_is_stamped_and_skipped(table, make_worker, clock, publisher):
    clock.now = rf.NOW
    store, _ = muxed()
    watch(table, W)
    worker = make_worker(store, publisher=publisher)

    result = answer(worker, RECONCILE)

    assert result["result"]["skipped"] == "not registered"
    assert publisher.events == [] and store.calls == ()
    assert load_state(table, PK, W).observed_at == "2026-11-10T18:00:00Z"


def test_no_cutstore_row_is_ever_written(polled, table):
    worker, _store = polled
    answer(worker, RECONCILE)
    keys = [item["SK"] for item in table.scan()["Items"]]
    assert not [k for k in keys if k.startswith(("CUTSTORE#", "CUTDELETE#"))]


def test_a_failing_sweep_read_is_recorded_and_a_clean_sweep_clears_it(
    swept, table, clock, monkeypatch
):
    store = swept.store
    real = store.get_latest_segment

    def unavailable(_flow_id):
        from shared_utilities.http_exceptions import HttpTimeoutError

        raise HttpTimeoutError("slow", service_name="tams")

    monkeypatch.setattr(store, "get_latest_segment", unavailable)
    answer(swept.worker, RECONCILE)
    state = load_state(table, PK, W)
    assert (state.error["code"], state.error["origin"]) == ("STORE_UNAVAILABLE", "store_read")
    assert state.failure_count == 1

    monkeypatch.setattr(store, "get_latest_segment", real)
    clock.now = rf.NOW + timedelta(minutes=5)
    answer(swept.worker, RECONCILE)
    state = load_state(table, PK, W)
    assert state.error is None and state.succeeded_at == "2026-11-10T18:05:00Z"
