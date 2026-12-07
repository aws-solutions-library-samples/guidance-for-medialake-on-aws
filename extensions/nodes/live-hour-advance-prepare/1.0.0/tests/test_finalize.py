"""live-hour-advance-prepare 1.3.0: the finalize backstop.

The sweep reads only the eight index buckets, then the stale entries' ``hour`` and asset;
attempts are counted on completions and explicit starts on complete or stalled hours; a
third failed finalize and a long-stalled hour route ``close``. The fake store records each
document's ``updated_at`` so the staleness rules can be exercised.
"""

from __future__ import annotations

import io
import json
import logging
import pathlib
import time
from contextlib import redirect_stdout
from datetime import UTC, datetime
from typing import Any

import faults as faults_module
import handler as h
import hour
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import DELETE, NO_CHANGE, StateDocument, StateRevisionConflict
from node_middleware import NodeContext, NodeInput, NodePermanentError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")

HOUR = "01a1f308f5d8_95d48df7749c"
SOURCE = "01a1d51f5cab_9b7c045a44bd"
START_NS = "1795078800000000000"
END_NS = "1795082400000000000"


def _iso(seconds_ago: float, now: float | None = None) -> str:
    return datetime.fromtimestamp(
        (time.time() if now is None else now) - seconds_ago, UTC
    ).isoformat()


class Scope:
    def __init__(self, store: Store, group: str) -> None:
        self._store, self._group = store, group

    def get(self, name: str) -> StateDocument | None:
        row = self._store.rows.get((self._group, name))
        if row is None:
            return None
        return StateDocument(name=name, value=row[0], revision=row[1], updated_at=row[2])

    def put(self, name: str, value: dict[str, Any], *, expected_revision: int) -> StateDocument:
        row = self._store.rows.get((self._group, name))
        found = row[1] if row else 0
        if found != expected_revision:
            raise StateRevisionConflict("pipeline", name, expected_revision, found)
        now = _iso(0)
        self._store.rows[(self._group, name)] = (json.loads(json.dumps(value)), found + 1, now)
        self._store.writes.append((self._group, name))
        return StateDocument(name=name, value=value, revision=found + 1, updated_at=now)

    def update(self, name: str, fn: Any) -> StateDocument | None:
        current = self.get(name)
        outcome = fn(None if current is None else json.loads(json.dumps(current.value)))
        if outcome is NO_CHANGE:
            return current
        if outcome is DELETE:
            self._store.rows.pop((self._group, name), None)
            return None
        return self.put(name, outcome, expected_revision=current.revision if current else 0)


class Store:
    def __init__(self, run_group: str = "") -> None:
        self.rows: dict[tuple[str, str], tuple[dict[str, Any], int, str]] = {}
        self.run_group = run_group
        self.writes: list[tuple[str, str]] = []
        self.reads: list[str] = []

    def pipeline(self, group: str | None = None) -> Scope:
        target = group or self.run_group
        self.reads.append(target)
        return Scope(self, target)

    def seed(self, group: str, name: str, value: dict[str, Any], *, age: float = 0) -> None:
        self.rows[(group, name)] = (value, 1, _iso(age))


class Resp:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


class Http:
    def __init__(self, assets: dict[str, dict[str, Any] | None]) -> None:
        self.assets = assets
        self.urls: list[str] = []

    def get(self, url: str, **_kw: Any) -> Resp:
        self.urls.append(url)
        asset_id = url.split("/v1/assets/")[1].split("?")[0]
        asset = self.assets.get(asset_id)
        if asset is None:
            return Resp(404, {"error": {"message": "not found"}})
        return Resp(200, {"data": asset})


class Assets:
    def list_segment_versions(self, *_a: Any, appends: bool = False, **_kw: Any):
        return (
            [{"kind": "append", "outcome": "production", "range": {"fromMs": 0, "toMs": 60_000}}]
            if appends
            else []
        )

    def list_segments(self, *_a: Any, **_kw: Any):
        return []


def _asset(asset_id: str = HOUR, liveness: str = "complete") -> dict[str, Any]:
    timeline = {
        "start": START_NS,
        "end": END_NS if liveness == "complete" else None,
        "liveness": liveness,
    }
    return {"assetId": asset_id, "sourceAssetId": SOURCE, "mediaTimeline": timeline}


def _hour(**fields: Any) -> dict[str, Any]:
    doc = hour.new_hour(
        hour_asset_id=HOUR, source_asset_id=SOURCE, end_ms=None, complete_seen=False, now="t"
    )
    doc.update(fields)
    return doc


def _index(store: Store, entries: dict[str, float]) -> None:
    store.seed(
        hour.index_group(SOURCE),
        "open_hours",
        {
            "schema": "live-hour-index/1",
            "open": {
                hid: {"source_asset_id": SOURCE, "opened_at": _iso(age)}
                for hid, age in entries.items()
            },
        },
    )


def _ctx(store: Store, http: Http, **config: Any) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="live-hour-advance-prepare",
        instance_id="n_classify",
        version="1.4.0",
        config={"mode": "classify", **config},
        logger=logging.getLogger("live-hour-advance-prepare-finalize-test"),
        state=store,
    )
    ctx.assets = Assets()
    ctx.http = http
    return ctx


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSET_SERVICE_URL", "https://api.test")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml2")
    monkeypatch.setenv("ENVIRONMENT", "dev")


def _run(ctx: NodeContext, data: dict[str, Any]) -> tuple[Any, list[dict[str, Any]]]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        out = h.handler.__wrapped__(ctx, NodeInput(data=data))
    assert_output_matches_manifest(out.data, MANIFEST, handle=out.routing_key)
    emf = [json.loads(line) for line in buffer.getvalue().splitlines() if line.startswith("{")]
    return out, emf


SWEEP = {"origin": {"kind": "schedule", "triggeredBy": ""}}


def _explicit(kind: str = "spawned") -> dict[str, Any]:
    return {
        "origin": {"kind": kind, "triggeredBy": "user-1"},
        "subject": {"kind": "asset", "assetId": HOUR},
        "assetId": HOUR,
    }


COMPLETE = {
    "origin": {
        "kind": "service-event",
        "triggeredBy": "media-lake.assets/AssetMediaTimelineChanged",
    },
    "subject": {"kind": "asset", "assetId": HOUR},
    "assetId": HOUR,
}


# ---------------------------------------------------------------------------- sweep


def test_a_sweep_reads_only_the_index_buckets_when_no_entry_is_old_enough():
    store = Store()
    _index(store, {HOUR: 60})
    store.seed(HOUR, "hour", _hour(), age=3000)
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), SWEEP)
    assert out.routing_key == "skip" and out.data["reason"] == "no_stale_hour"
    assert sorted(set(store.reads)) == [f"_index-{b}" for b in range(8)]


def test_a_complete_hour_quiet_past_the_hold_budget_is_redriven():
    store = Store()
    _index(store, {HOUR: 6000})
    store.seed(HOUR, "hour", _hour(complete_seen=True), age=2200)
    out, emf = _run(_ctx(store, Http({HOUR: _asset()})), SWEEP)
    assert out.routing_key == "sweep"
    assert out.data["stale"] == [{"assetId": HOUR, "group": HOUR}] and out.data["stale_count"] == 1
    metric = next(d for d in emf if "LiveHourFinalizeRedriven" in d)
    assert metric["LiveHourFinalizeRedriven"] == 1 and metric["Deployment"] == "ml2-dev"
    assert metric["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["Deployment"]]


def test_a_complete_hour_written_recently_is_left_to_its_running_finalize():
    store = Store()
    _index(store, {HOUR: 6000})
    store.seed(HOUR, "hour", _hour(), age=600)
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), SWEEP)
    assert out.routing_key == "skip"


def test_a_stalled_hour_is_redriven_only_past_the_stall_threshold():
    store = Store()
    _index(store, {HOUR: 9000})
    store.seed(HOUR, "hour", _hour(), age=3000)
    http = Http({HOUR: _asset(liveness="stalled")})
    out, _ = _run(_ctx(store, http), SWEEP)
    assert out.routing_key == "skip"
    store.seed(HOUR, "hour", _hour(), age=7300)
    out, _ = _run(_ctx(store, http), SWEEP)
    assert out.routing_key == "sweep" and out.data["stale"] == [{"assetId": HOUR, "group": HOUR}]


@pytest.mark.parametrize("case", ["final", "gone", "deleted"])
def test_the_sweep_removes_a_stale_entry_and_writes_nothing_else(case):
    store = Store()
    _index(store, {HOUR: 6000})
    if case == "final":
        store.seed(HOUR, "hour", _hour(status="final"), age=9000)
    elif case == "deleted":
        store.seed(HOUR, "hour", _hour(), age=9000)
    http = Http({} if case == "deleted" else {HOUR: _asset()})
    out, _ = _run(_ctx(store, http), SWEEP)
    assert out.routing_key == "skip" and out.data["removed_count"] == 1
    assert store.writes == [(hour.index_group(SOURCE), "open_hours")]
    assert store.rows[(hour.index_group(SOURCE), "open_hours")][0]["open"] == {}


def test_an_hour_at_six_attempts_is_abandoned_not_redriven(caplog):
    store = Store()
    _index(store, {HOUR: 6000})
    store.seed(HOUR, "hour", _hour(finalize_attempts=6), age=9000)
    with caplog.at_level(logging.ERROR):
        out, emf = _run(_ctx(store, Http({HOUR: _asset()})), SWEEP)
    assert out.routing_key == "skip"
    assert out.data["abandoned"][0]["assetId"] == HOUR
    assert (
        next(d for d in emf if "LiveHourFinalizeAbandoned" in d)["LiveHourFinalizeAbandoned"] == 1
    )
    assert any("LiveHourFinalizeAbandoned" in r.getMessage() for r in caplog.records)


def test_the_sweep_truncates_to_the_oldest_five_hundred(monkeypatch):
    monkeypatch.setattr(hour, "MAX_REDRIVE", 2)
    store = Store()
    ids = [f"hour{i}" for i in range(3)]
    _index(store, {ids[0]: 9000, ids[1]: 8000, ids[2]: 7000})
    for hid in ids:
        store.seed(hid, "hour", _hour(hour_asset_id=hid), age=9000)
    out, _ = _run(_ctx(store, Http({hid: _asset(hid) for hid in ids})), SWEEP)
    assert out.data["stale"] == [
        {"assetId": ids[0], "group": ids[0]},
        {"assetId": ids[1], "group": ids[1]},
    ]


# ---------------------------------------------------------------------------- attempts


def test_a_completion_counts_one_attempt_and_goes():
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour())
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), COMPLETE)
    assert out.routing_key == "go" and out.data["finalize_attempts"] == 1
    assert store.rows[(HOUR, "hour")][0]["finalize_attempts"] == 1


def test_a_window_commit_never_counts():
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour())
    window = {
        **COMPLETE,
        "origin": {"kind": "service-event", "triggeredBy": "x/AssetMetadataUpdated"},
    }
    out, _ = _run(_ctx(store, Http({HOUR: _asset(liveness="open")})), window)
    assert out.routing_key == "go"
    assert store.rows[(HOUR, "hour")][0]["finalize_attempts"] == 0


def test_the_fourth_finalize_start_closes_with_finalize_failed():
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour(finalize_attempts=3), age=9000)
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), _explicit())
    assert out.routing_key == "close" and out.data["closed_reason"] == "finalize_failed"
    doc = store.rows[(HOUR, "hour")][0]
    assert doc["finalize_attempts"] == 4 and doc["closing"] == "finalize_failed"


def test_a_stalled_hour_younger_than_the_threshold_skips_without_counting():
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour(), age=3000)
    out, _ = _run(_ctx(store, Http({HOUR: _asset(liveness="stalled")})), _explicit())
    assert out.routing_key == "skip" and out.data["reason"] == "stalled_recent"
    assert store.writes == []


def test_a_stalled_hour_older_than_the_threshold_closes_as_stalled():
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour(), age=7300)
    out, _ = _run(_ctx(store, Http({HOUR: _asset(liveness="stalled")})), _explicit())
    assert out.routing_key == "close" and out.data["closed_reason"] == "stalled"
    doc = store.rows[(HOUR, "hour")][0]
    assert doc["finalize_attempts"] == 1 and doc["closing"] == "stalled"


def test_a_go_clears_an_earlier_close_request():
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour(closing="stalled", finalize_attempts=1))
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), COMPLETE)
    assert out.routing_key == "go"
    assert store.rows[(HOUR, "hour")][0]["closing"] is None


def test_a_late_window_on_a_final_hour_counts_the_metric():
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour(status="final"))
    window = {
        **COMPLETE,
        "origin": {"kind": "service-event", "triggeredBy": "x/AssetMetadataUpdated"},
    }
    out, emf = _run(_ctx(store, Http({HOUR: _asset(liveness="open")})), window)
    assert out.routing_key == "skip" and out.data["reason"] == "hour_final"
    assert any(d.get("LiveHourLateWindow") == 1 for d in emf)


def test_the_sweep_verdict_table():
    asset = _asset()
    assert (
        hour.sweep_verdict(hour=None, asset=asset, hour_age_seconds=1e9, stall_close_seconds=7200)
        == "remove"
    )
    assert (
        hour.sweep_verdict(hour=_hour(), asset=None, hour_age_seconds=1e9, stall_close_seconds=7200)
        == "remove"
    )
    assert (
        hour.sweep_verdict(
            hour=_hour(), asset=asset, hour_age_seconds=100, stall_close_seconds=7200
        )
        == "keep"
    )
    assert (
        hour.sweep_verdict(
            hour=_hour(), asset=asset, hour_age_seconds=2101, stall_close_seconds=7200
        )
        == "select"
    )
    assert (
        hour.sweep_verdict(
            hour=_hour(finalize_attempts=6),
            asset=asset,
            hour_age_seconds=2101,
            stall_close_seconds=7200,
        )
        == "abandoned"
    )
    open_asset = _asset(liveness="open")
    assert (
        hour.sweep_verdict(
            hour=_hour(), asset=open_asset, hour_age_seconds=1e9, stall_close_seconds=7200
        )
        == "keep"
    )


# ---------------------------------------------------------------------------- failure injection
# 1.2.0: the dropped completion and the finalize forced to
# fail, each driven through the starts that would follow it on a test deployment.


def _faults(point: str, hour_asset_id: str = HOUR) -> list[dict[str, Any]]:
    return [{"point": point, "hourAssetId": hour_asset_id}]


def test_a_dropped_completion_is_finalized_by_the_sweeps_redrive():
    faults = _faults("drop_hour_complete")
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour(processed_until_ms=60_000), age=3000)
    _index(store, {HOUR: 6000})
    http = Http({HOUR: _asset()})

    out, _ = _run(_ctx(store, http, faultInjection=faults), COMPLETE)
    assert out.routing_key == "skip" and out.data["reason"] == "fault_drop_hour_complete"
    assert store.writes == []
    assert store.rows[(HOUR, "hour")][0]["complete_seen"] is False

    out, emf = _run(_ctx(store, http, faultInjection=faults), SWEEP)
    assert out.routing_key == "sweep" and out.data["stale"] == [{"assetId": HOUR, "group": HOUR}]
    assert emf[0]["LiveHourFinalizeRedriven"] == 1

    # requeue-self's start is spawned, not the completion event: it is not dropped.
    out, _ = _run(_ctx(store, http, faultInjection=faults), _explicit())
    assert out.routing_key == "go" and out.data["case"] == "complete"
    doc = store.rows[(HOUR, "hour")][0]
    assert doc["complete_seen"] is True and doc["finalize_attempts"] == 1


def test_a_completion_of_another_hour_is_not_dropped():
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour())
    out, _ = _run(
        _ctx(store, Http({HOUR: _asset()}), faultInjection=_faults("drop_hour_complete", "other")),
        COMPLETE,
    )
    assert out.routing_key == "go" and out.data["finalize_attempts"] == 1


def test_a_finalize_forced_to_fail_is_force_closed_on_the_fourth_start():
    faults = _faults("fail_finalize")
    store = Store(HOUR)
    store.seed(HOUR, "hour", _hour(processed_until_ms=60_000))
    http = Http({HOUR: _asset()})
    starts = [COMPLETE, _explicit(), _explicit()]
    for attempt, start in enumerate(starts, start=1):
        out, _ = _run(_ctx(store, http, faultInjection=faults), start)
        assert out.routing_key == "go" and out.data["finalize_attempts"] == attempt
        prepare = _ctx(store, http, mode="prepare", coverageReady=False, faultInjection=faults)
        with pytest.raises(faults_module.InjectedFault) as raised:
            h.handler.__wrapped__(prepare, NodeInput(data={}))
        assert isinstance(raised.value, NodePermanentError)
    out, _ = _run(_ctx(store, http, faultInjection=faults), _explicit())
    assert out.routing_key == "close" and out.data["closed_reason"] == "finalize_failed"
    assert store.rows[(HOUR, "hour")][0]["closing"] == "finalize_failed"


# ---------------------------------------------------------------------------- 1.3.0 story sweep
# after the open-hours buckets, the open-story-sources buckets.

STORY_SOURCE = "01a1d51f5cab_story_source"


def _story_sources(store: Store, entries: dict[str, dict[str, Any]]) -> str:
    group = hour.index_group(STORY_SOURCE)
    store.seed(group, "open_story_sources", {"schema": "live-story-sources/1", "sources": entries})
    return group


def _stories(store: Store, source: str = STORY_SOURCE) -> None:
    store.seed(source, "stories", {"schema": "live-source-stories/1", "source_asset_id": source,
                                   "stories": {}, "outbox": {"pending": []}})  # fmt: skip


def _entry(
    *,
    open_: int = 1,
    pending: int = 0,
    idle: float = 4000,
    updated: float = 0,
    now: float | None = None,
):
    return {"open": open_, "pending": pending, "last_activity_at": _iso(idle, now),
            "updated_at": _iso(updated, now)}  # fmt: skip


def test_a_source_with_an_idle_open_story_and_no_open_hour_is_redriven():
    store = Store()
    _story_sources(store, {STORY_SOURCE: _entry(idle=1900)})
    _stories(store)
    out, emf = _run(_ctx(store, Http({})), SWEEP)
    assert out.routing_key == "sweep" and out.data["stale"] == [
        {"assetId": STORY_SOURCE, "group": STORY_SOURCE}
    ]
    metric = next(d for d in emf if "LiveHourFinalizeRedriven" in d)
    assert metric["LiveHourFinalizeRedriven"] == 0  # hours only
    assert next(d for d in emf if "LiveStorySourcesRedriven" in d)["LiveStorySourcesRedriven"] == 1


def test_a_story_source_idle_for_less_than_the_timeout_is_left():
    store = Store()
    _story_sources(store, {STORY_SOURCE: _entry(idle=1700)})
    _stories(store)
    out, _ = _run(_ctx(store, Http({})), SWEEP)
    assert out.routing_key == "skip"
    out, _ = _run(_ctx(store, Http({}), storyIdleSeconds=1200, storyMaxGapSeconds=600), SWEEP)
    assert out.data["stale"] == [{"assetId": STORY_SOURCE, "group": STORY_SOURCE}]


def test_a_source_an_open_hour_names_is_left_to_its_hours():
    store = Store()
    _story_sources(store, {SOURCE: _entry(idle=9000)})
    _stories(store, SOURCE)
    _index(store, {HOUR: 60})  # an open hour of SOURCE, too young to be re-driven itself
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), SWEEP)
    assert out.routing_key == "skip"


def test_pending_story_actions_are_redriven_once_the_entry_is_fifteen_minutes_old():
    store = Store()
    _story_sources(store, {STORY_SOURCE: _entry(open_=0, pending=2, updated=600)})
    _stories(store)
    out, _ = _run(_ctx(store, Http({})), SWEEP)
    assert out.routing_key == "skip"
    _story_sources(store, {STORY_SOURCE: _entry(open_=0, pending=2, updated=901)})
    out, _ = _run(_ctx(store, Http({})), SWEEP)
    assert out.data["stale"] == [{"assetId": STORY_SOURCE, "group": STORY_SOURCE}]


def test_an_entry_whose_stories_document_is_gone_is_removed():
    store = Store()
    group = _story_sources(store, {STORY_SOURCE: _entry(idle=9000)})
    out, _ = _run(_ctx(store, Http({})), SWEEP)
    assert out.routing_key == "skip" and out.data["removed_count"] == 1
    assert store.rows[(group, "open_story_sources")][0]["sources"] == {}


def test_the_selection_ignores_live_stories():
    store = Store()
    _story_sources(store, {STORY_SOURCE: _entry(idle=9000)})
    _stories(store)
    out, _ = _run(_ctx(store, Http({}), liveStories=False), SWEEP)
    assert out.data["stale"] == [{"assetId": STORY_SOURCE, "group": STORY_SOURCE}]


def test_an_abandoned_hour_does_not_keep_its_source_from_the_story_sweep():
    # Review B1: an abandoned hour is never re-driven again, so its source's stories go
    # to the stories-only run (whose idle close no longer waits on that hour once stale).
    store = Store()
    _story_sources(store, {SOURCE: _entry(idle=9000)})
    _stories(store, SOURCE)
    _index(store, {HOUR: 6000})
    store.seed(HOUR, "hour", _hour(finalize_attempts=6), age=9000)
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), SWEEP)
    assert out.data["abandoned"][0]["assetId"] == HOUR
    assert out.data["stale"] == [{"assetId": SOURCE, "group": SOURCE}]


def test_hours_come_first_under_the_shared_cap(monkeypatch):
    monkeypatch.setattr(hour, "MAX_REDRIVE", 1)
    store = Store()
    _index(store, {HOUR: 6000})
    store.seed(HOUR, "hour", _hour(complete_seen=True), age=2200)
    _story_sources(store, {STORY_SOURCE: _entry(idle=9000)})
    _stories(store)
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), SWEEP)
    assert out.data["stale"] == [{"assetId": HOUR, "group": HOUR}]


def test_the_story_source_rule_table():
    # Every entry is dated from the same ``now`` the rule is asked about, so the
    # exactly-at-the-threshold rows test the boundary rather than clock drift. Whole
    # seconds: the ISO round trip keeps microseconds, so a fractional ``now`` could put an
    # exactly-at-the-threshold row a fraction of a microsecond short of it.
    now = float(int(time.time()))
    assert hour.story_source_due(_entry(idle=1800, now=now), now, 1800)
    assert not hour.story_source_due(_entry(idle=1000, now=now), now, 1800)
    assert not hour.story_source_due(_entry(open_=0, idle=9000, now=now), now, 1800)
    assert hour.story_source_due(_entry(open_=0, pending=1, updated=900, now=now), now, 1800)
    assert not hour.story_source_due(_entry(open_=0, pending=1, updated=100, now=now), now, 1800)
    assert not hour.story_source_due(None, now, 1800)


# ---------------------------------------------------------------------------- 1.4.0


def _post_close_index(store: Store, age: float, route: str = "finalized") -> None:
    store.seed(
        hour.index_group(SOURCE),
        "open_hours",
        {
            "schema": "live-hour-index/1",
            "open": {},
            "post_close": {HOUR: {"route": route, "source_asset_id": SOURCE, "at": _iso(age)}},
        },
    )


def test_the_sweep_lists_closed_hours_for_their_post_close_run():
    store = Store()
    _post_close_index(store, 900)
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), SWEEP)
    assert out.routing_key == "sweep"
    assert out.data["stale"] == [
        {"assetId": HOUR, "post_close": True, "source_asset_id": SOURCE, "group": HOUR}
    ]


def test_a_post_close_entry_older_than_six_hours_is_dropped():
    store = Store()
    _post_close_index(store, 7 * 3600)
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), SWEEP)
    assert out.routing_key == "skip"
    index = store.rows[(hour.index_group(SOURCE), "open_hours")][0]
    assert index["post_close"] == {}


def test_a_spawned_post_close_run_routes_post_close():
    store = Store()
    data = {**_explicit(), "params": {"post_close": True, "source_asset_id": SOURCE}}
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), data)
    assert out.routing_key == "post_close"
    assert (out.data["hour_asset_id"], out.data["source_asset_id"]) == (HOUR, SOURCE)


def test_open_stories_look_back_across_the_hour_boundary():
    stories = {
        "schema": hour.STORIES_SCHEMA,
        "stories": {
            "S1": {
                "key": "S1", "status": "open", "title": "Rates", "summary": "",
                "key_entities": {}, "last_end_ns": 1_000 * hour.NS_PER_S,
                "parts": [{"start_ns": 900 * hour.NS_PER_S, "end_ns": 1_000 * hour.NS_PER_S}],
            }
        },
    }  # fmt: skip
    hour_start = 1_600 * hour.NS_PER_S
    tail = hour_start + 1_000 * hour.NS_PER_S
    assert hour.open_stories(stories, tail, 1200) == []
    offered = hour.open_stories(stories, tail, 1200, hour_start_ns=hour_start)
    assert [s["story_key"] for s in offered] == ["S1"]
    late = hour_start + 1_300 * hour.NS_PER_S
    assert hour.open_stories(stories, late, 1200, hour_start_ns=hour_start) == []


# ---------------------------------------------------------------------------- 1.5.0

APPLY_SWEEP = {"origin": {"kind": "schedule", "triggeredBy": ""}, "params": {"sweep": "apply"}}


def _open_hour(store: Store, pending: list[dict[str, Any]], status: str = "open") -> None:
    _index(store, {HOUR: 60})
    store.seed(HOUR, "hour", {"schema": "live-hour/1", "hour_asset_id": HOUR,
                              "source_asset_id": SOURCE, "status": status,
                              "outbox": {"seq": 1, "pending": pending, "failed": []}})  # fmt: skip


def test_the_apply_sweep_lists_an_open_hour_with_pending_actions_in_its_own_group():
    store = Store()
    _open_hour(store, [{"id": "a1"}])
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), APPLY_SWEEP)
    assert out.routing_key == "sweep"
    assert out.data["stale"] == [
        {"assetId": HOUR, "apply": True, "source_asset_id": SOURCE, "group": f"{HOUR}#apply"}
    ]


def test_the_apply_sweep_lists_an_hour_whose_source_has_pending_story_actions():
    store = Store()
    _open_hour(store, [])
    store.seed(SOURCE, "stories", {"schema": hour.STORIES_SCHEMA, "stories": {},
                                   "outbox": {"pending": [{"id": "s1"}]}})  # fmt: skip
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), APPLY_SWEEP)
    assert [item["assetId"] for item in out.data["stale"]] == [HOUR]


def test_the_apply_sweep_skips_idle_and_finalizing_hours():
    store = Store()
    _open_hour(store, [])
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), APPLY_SWEEP)
    assert out.routing_key == "skip" and out.data["reason"] == "no_actions_to_apply"
    store = Store()
    _open_hour(store, [{"id": "a1"}], status="finalizing")
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), APPLY_SWEEP)
    assert out.routing_key == "skip"


def test_a_spawned_apply_run_routes_apply():
    store = Store()
    data = {**_explicit(), "params": {"apply": True, "source_asset_id": SOURCE}}
    out, _ = _run(_ctx(store, Http({HOUR: _asset()})), data)
    assert out.routing_key == "apply"
    assert (out.data["hour_asset_id"], out.data["source_asset_id"]) == (HOUR, SOURCE)
