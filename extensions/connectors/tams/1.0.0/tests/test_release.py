"""``release`` and ``republish``: an unwatched source's ``TamsSourceIdle {complete}``, and
"Process again from" (live-source)."""

from __future__ import annotations

import pytest
from handler import answer
from shared_utilities.tams import rendition_fixtures as rf
from state import load_state

from tests._live import Publisher, muxed, ns, registered, watch
from tests._store import PK

W = rf.W
RELEASE = {"action": "release", "sourceRef": W}


@pytest.fixture
def released(table, make_worker, clock):
    clock.now = rf.NOW
    store, _ = muxed()
    publisher = Publisher()
    registered(table, W, head=ns(10), segments_updated="2026-11-10T17:59:50Z")
    return make_worker(store, publisher=publisher), publisher, store


def test_an_unwatched_source_publishes_complete_at_its_last_head(released, table):
    worker, publisher, store = released

    result = answer(worker, RELEASE)

    assert result == {
        "ok": True,
        "result": {"sourceRef": W, "assetId": "asset-1", "end": str(ns(10))},
    }
    (idle,) = publisher.events
    assert idle["detail_type"] == "TamsSourceIdle"
    assert (idle["idle_kind"], idle["head"], idle["observed_by"]) == (
        "complete",
        str(ns(10)),
        "release",
    )
    assert load_state(table, PK, W).end == ns(10)
    # Releasing needs nothing from the store.
    assert store.calls == ()
    # Already complete: nothing again.
    assert answer(worker, RELEASE)["result"]["skipped"] == "complete"
    assert len(publisher.events) == 1


def test_a_source_watched_again_is_not_released(released, table):
    worker, publisher, _store = released
    watch(table, W)
    assert answer(worker, RELEASE)["result"] == {"sourceRef": W, "skipped": "watched"}
    assert publisher.events == []


def test_a_refused_release_leaves_the_row_open(released, table):
    worker, publisher, _store = released
    publisher.fail = True

    result = answer(worker, RELEASE)

    assert result["error"]["code"] == "EVENT_PUBLISH_FAILED"
    assert load_state(table, PK, W).end is None


def test_republish_publishes_the_stored_head_with_reprocess_from(released, table):
    worker, publisher, _store = released
    watch(table, W)
    since = str(ns(2))

    result = answer(
        worker, {"action": "republish", "sourceRef": W, "since": since, "requestId": "req-9"}
    )

    assert result["ok"], result
    (event,) = publisher.events
    assert event["detail_type"] == "TamsFlowSegmentsAdded"
    assert event["observed_by"] == "republish" and event["head_moved"] is True
    assert (event["head"], event["reprocess_from"]) == (str(ns(10)), since)
    assert event["flow_id"] == rf.LIVE_ROOT
    again = answer(
        worker, {"action": "republish", "sourceRef": W, "since": since, "requestId": "req-9"}
    )
    assert again["ok"]
    # The same request publishes the same key.
    assert publisher.events[1]["deduplication_id"] == event["deduplication_id"]


@pytest.mark.parametrize("since", [None, "x", "-1", str(ns(11))])
def test_republish_refuses_an_unusable_since(released, table, since):
    worker, publisher, _store = released
    result = answer(worker, {"action": "republish", "sourceRef": W, "since": since})
    assert result["error"]["code"] == "VALIDATION_ERROR"
    assert publisher.events == []


def test_republish_needs_a_published_head(table, make_worker, clock):
    store, _ = muxed()
    registered(table, W)
    worker = make_worker(store, publisher=Publisher())

    result = answer(worker, {"action": "republish", "sourceRef": W, "since": "0"})

    assert (result["error"]["status"], result["error"]["code"]) == (409, "SOURCE_NOT_OBSERVED")
