"""live-hour-advance-prepare 1.3.0-1.6.0: classify and prepare.

The finalize backstop (sweep, attempts, forced close) is in ``test_finalize.py``.

The state store is an in-memory fake with the store's conditional semantics
(``put(expected_revision=0)`` only on an absent document, ``update`` re-applied on a
conflict). The Asset Service and the lane are fakes too.
"""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any

import faults as faults_module
import handler as h
import hour
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import (
    DELETE,
    NO_CHANGE,
    StateDocument,
    StateRevisionConflict,
)
from node_middleware import NodeContext, NodeInput, NodePermanentError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")

HOUR = "01a1f308f5d8_95d48df7749c"
SOURCE = "01a1d51f5cab_9b7c045a44bd"
START_NS = "1795078800000000000"
END_NS = "1795082400000000000"


# ---------------------------------------------------------------------------- fakes


class Crash(Exception):
    """Injected between two writes."""


class FakeScope:
    def __init__(self, store: FakeStore, group: str) -> None:
        self._store, self._group = store, group

    def get(self, name: str) -> StateDocument | None:
        row = self._store.rows.get((self._group, name))
        return None if row is None else StateDocument(name=name, value=row[0], revision=row[1])

    def put(self, name: str, value: dict[str, Any], *, expected_revision: int) -> StateDocument:
        if self._store.crash_before_put == name:
            self._store.crash_before_put = None
            raise Crash(name)
        row = self._store.rows.get((self._group, name))
        found = row[1] if row else 0
        if found != expected_revision:
            raise StateRevisionConflict("pipeline", name, expected_revision, found)
        self._store.rows[(self._group, name)] = (json.loads(json.dumps(value)), found + 1)
        self._store.writes.append((self._group, name))
        return StateDocument(name=name, value=value, revision=found + 1)

    def update(self, name: str, fn: Any) -> StateDocument | None:
        current = self.get(name)
        outcome = fn(None if current is None else json.loads(json.dumps(current.value)))
        if outcome is NO_CHANGE:
            return current
        if outcome is DELETE:
            self._store.rows.pop((self._group, name), None)
            return None
        return self.put(name, outcome, expected_revision=current.revision if current else 0)


class FakeStore:
    def __init__(self, run_group: str = HOUR) -> None:
        self.rows: dict[tuple[str, str], tuple[dict[str, Any], int]] = {}
        self.run_group = run_group
        self.writes: list[tuple[str, str]] = []
        self.crash_before_put: str | None = None

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self, group or self.run_group)

    def seed(self, group: str, name: str, value: dict[str, Any]) -> None:
        self.rows[(group, name)] = (value, 1)


class Resp:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


class FakeHttp:
    def __init__(self, asset: dict[str, Any] | None) -> None:
        self.asset = asset
        self.urls: list[str] = []

    def get(self, url: str, **_kw: Any) -> Resp:
        self.urls.append(url)
        if self.asset is None:
            return Resp(404, {"error": {"message": "not found"}})
        return Resp(200, {"data": self.asset})


def _row(start_ms: int, end_ms: int, speaker: str, run: str, text: str = "words") -> dict:
    return {
        "timeRange": {
            "start_time": {"value": start_ms / 1000, "rate": 1},
            "duration": {"value": (end_ms - start_ms) / 1000, "rate": 1},
        },
        "payload": {"label": text, "speaker": speaker},
        "createdByRunId": run,
    }


def _version(from_ms: int, to_ms: int, kind: str = "append", outcome: str = "production"):
    return {"kind": kind, "outcome": outcome, "range": {"fromMs": from_ms, "toMs": to_ms}}


class FakeAssets:
    """``head`` alone is one committed append ``[0, head)``; ``versions`` gives the history."""

    def __init__(
        self,
        head: int | None,
        rows: list[dict[str, Any]] | None = None,
        versions: list[dict[str, Any]] | None = None,
    ) -> None:
        self.head = head
        self.rows = rows or []
        self.versions = versions
        self.reads: list[tuple[int | None, int | None]] = []

    def list_segment_versions(self, asset_id: str, namespace: str, *, appends: bool = False):
        if self.versions is not None:
            return [v for v in self.versions if (v["kind"] == "append") == appends]
        if not appends or self.head is None:
            return []
        return [_version(0, self.head)]

    def list_segments(self, asset_id: str, namespace: str, *, from_ms=None, to_ms=None, **_kw):
        self.reads.append((from_ms, to_ms))
        return [r for r in self.rows if to_ms is None or _row_start(r) < to_ms]


def _row_start(row: dict[str, Any]) -> int:
    return round(row["timeRange"]["start_time"]["value"] * 1000)


def _asset(liveness: str = "open", *, complete: bool = False, derived: bool = True) -> dict:
    timeline = {"start": START_NS, "end": END_NS if complete else None, "liveness": liveness}
    out: dict[str, Any] = {"assetId": HOUR, "mediaTimeline": timeline}
    if derived:
        out["sourceAssetId"] = SOURCE
        out["derivation"] = {"range": {"start": START_NS, "end": END_NS}}
    return out


def _origin(kind: str, event: str = "") -> dict[str, Any]:
    triggered = f"media-lake.assets/{event}" if event else "user-1"
    return {"kind": kind, "triggeredBy": triggered}


def _trigger(origin: dict[str, Any], asset_id: str = HOUR) -> dict[str, Any]:
    return {
        "schema": "trigger-output/3",
        "subject": {"kind": "asset", "assetId": asset_id},
        "subjects": [{"kind": "asset", "assetId": asset_id}],
        "params": {"asset_id": asset_id},
        "origin": origin,
        "assetId": asset_id,
    }


def _ctx(store: FakeStore, assets: FakeAssets, http: FakeHttp, **config: Any) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="live-hour-advance-prepare",
        instance_id="n_classify",
        version="1.4.0",
        config=config,
        logger=logging.getLogger("live-hour-advance-prepare-test"),
        state=store,
    )
    ctx.assets = assets
    ctx.http = http
    return ctx


@pytest.fixture(autouse=True)
def _asset_service(monkeypatch):
    monkeypatch.setenv("ASSET_SERVICE_URL", "https://api.test")


def _run(ctx: NodeContext, data: dict[str, Any] | None = None):
    out = h.handler.__wrapped__(ctx, NodeInput(data=data or {}))
    assert_output_matches_manifest(out.data, MANIFEST, handle=out.routing_key)
    return out


def _classify(
    store: FakeStore, data: dict, *, asset: dict | None = None, head: int | None = 60_000
):
    http = FakeHttp(_asset() if asset is None else asset)
    return _run(_ctx(store, FakeAssets(head), http, mode="classify"), data)


def _index(store: FakeStore) -> dict[str, Any] | None:
    row = store.rows.get((hour.index_group(SOURCE), "open_hours"))
    return None if row is None else row[0]


# ---------------------------------------------------------------------------- discriminator


@pytest.mark.parametrize(
    ("origin", "case"),
    [
        (_origin("schedule"), "sweep"),
        ({"kind": "schedule", "triggeredBy": ""}, "sweep"),
        (_origin("spawned"), "explicit"),
        (_origin("manual"), "explicit"),
        (_origin("run-group"), "explicit"),
        (_origin("rerun"), "explicit"),
        (_origin("service-event", "AssetMetadataUpdated"), "window"),
        (_origin("service-event", "AssetMediaTimelineChanged"), "complete"),
        (_origin("service-event", "AssetCreated"), None),
        (_origin("connector"), None),
        ({}, None),
    ],
)
def test_one_case_per_row_of_the_discriminator_table(origin, case):
    assert hour.start_case(origin) == case


def test_an_unhandled_origin_skips_and_writes_nothing():
    store = FakeStore()
    out = _classify(store, _trigger(_origin("service-event", "AssetCreated")))
    assert out.routing_key == "skip" and out.data["reason"] == "unhandled_origin"
    assert store.writes == []


def test_a_schedule_start_with_no_open_hour_skips():
    out = _classify(FakeStore(), _trigger({"kind": "schedule", "triggeredBy": ""}))
    assert out.routing_key == "skip" and out.data["reason"] == "no_stale_hour"


# ---------------------------------------------------------------------------- classify


def test_an_asset_that_is_not_a_live_hour_skips_without_state():
    store = FakeStore()
    out = _classify(
        store,
        _trigger(_origin("service-event", "AssetMetadataUpdated")),
        asset=_asset(derived=False),
    )
    assert out.data["reason"] == "not_a_live_hour"
    assert store.writes == [] and store.rows == {}


def test_a_gone_asset_skips():
    store = FakeStore()
    http = FakeHttp(None)
    out = _run(_ctx(store, FakeAssets(60_000), http, mode="classify"), _trigger(_origin("manual")))
    assert out.data["reason"] == "asset_gone"


def test_first_window_indexes_the_hour_then_creates_it():
    store = FakeStore()
    out = _classify(store, _trigger(_origin("service-event", "AssetMetadataUpdated")))
    assert out.routing_key == "go"
    assert out.data["case"] == "window" and out.data["target_ms"] == 0
    assert out.data["created"] is True and out.data["hour_revision"] == 1
    assert store.writes == [(hour.index_group(SOURCE), "open_hours"), (HOUR, "hour")]
    doc = store.rows[(HOUR, "hour")][0]
    assert doc["schema"] == "live-hour/1" and doc["indexed"] is True
    assert doc["status"] == "open" and doc["processed_until_ms"] == 0
    assert list(_index(store)["open"]) == [HOUR]


def test_a_crash_between_the_index_and_the_create_retries_into_one_hour():
    store = FakeStore()
    store.crash_before_put = "hour"
    with pytest.raises(Crash):
        _classify(store, _trigger(_origin("service-event", "AssetMetadataUpdated")))
    opened_at = _index(store)["open"][HOUR]["opened_at"]
    out = _classify(store, _trigger(_origin("service-event", "AssetMetadataUpdated")))
    assert out.data["created"] is True
    assert store.rows[(HOUR, "hour")][1] == 1
    # The re-applied index add was a no-op: one entry, its first opened_at.
    assert _index(store)["open"][HOUR]["opened_at"] == opened_at
    assert store.rows[(hour.index_group(SOURCE), "open_hours")][1] == 1


def test_a_lost_create_race_reads_the_stored_hour():
    store = FakeStore()
    winner = hour.new_hour(
        hour_asset_id=HOUR, source_asset_id=SOURCE, end_ms=None, complete_seen=False, now="t"
    )

    class Racing(FakeScope):
        def put(self, name, value, *, expected_revision):
            if name == "hour" and (HOUR, "hour") not in store.rows:
                store.rows[(HOUR, "hour")] = (dict(winner, window_ordinal=7), 1)
            return super().put(name, value, expected_revision=expected_revision)

    store.pipeline = lambda group=None: Racing(store, group or HOUR)  # type: ignore[method-assign]
    out = _classify(store, _trigger(_origin("service-event", "AssetMetadataUpdated")))
    assert out.data["created"] is False
    assert store.rows[(HOUR, "hour")][0]["window_ordinal"] == 7


def test_an_hour_without_its_index_flag_is_repaired():
    store = FakeStore()
    doc = hour.new_hour(
        hour_asset_id=HOUR, source_asset_id=SOURCE, end_ms=None, complete_seen=False, now="t"
    )
    doc["indexed"] = False
    store.seed(HOUR, "hour", doc)
    out = _classify(store, _trigger(_origin("service-event", "AssetMetadataUpdated")))
    assert out.routing_key == "go"
    assert HOUR in _index(store)["open"]
    assert store.rows[(HOUR, "hour")][0]["indexed"] is True


def test_a_window_with_nothing_new_skips():
    store = FakeStore()
    doc = hour.new_hour(
        hour_asset_id=HOUR, source_asset_id=SOURCE, end_ms=None, complete_seen=False, now="t"
    )
    doc["processed_until_ms"] = 60_000
    store.seed(HOUR, "hour", doc)
    out = _classify(store, _trigger(_origin("service-event", "AssetMetadataUpdated")), head=60_000)
    assert out.routing_key == "skip" and out.data["reason"] == "nothing_new"
    assert store.writes == []


def test_a_window_on_a_final_hour_skips():
    store = FakeStore()
    doc = hour.new_hour(
        hour_asset_id=HOUR, source_asset_id=SOURCE, end_ms=3_600_000, complete_seen=True, now="t"
    )
    doc["status"] = "final"
    store.seed(HOUR, "hour", doc)
    out = _classify(store, _trigger(_origin("service-event", "AssetMetadataUpdated")))
    assert out.data["reason"] == "hour_final"


def test_the_completion_marks_the_hour_and_targets_its_end():
    store = FakeStore()
    store.seed(
        HOUR,
        "hour",
        hour.new_hour(
            hour_asset_id=HOUR, source_asset_id=SOURCE, end_ms=None, complete_seen=False, now="t"
        ),
    )
    out = _classify(
        store,
        _trigger(_origin("service-event", "AssetMediaTimelineChanged")),
        asset=_asset("complete", complete=True),
    )
    assert out.routing_key == "go"
    assert out.data["case"] == "complete" and out.data["target_ms"] == 3_600_000
    doc = store.rows[(HOUR, "hour")][0]
    assert doc["complete_seen"] is True and doc["hour_end_ms"] == 3_600_000


def test_an_explicit_start_on_a_complete_hour_is_its_completion():
    store = FakeStore()
    out = _classify(store, _trigger(_origin("spawned")), asset=_asset("complete", complete=True))
    assert out.data["case"] == "complete" and out.data["created"] is True
    assert store.rows[(HOUR, "hour")][0]["complete_seen"] is True


def test_an_explicit_start_on_an_open_hour_is_a_window_commit():
    out = _classify(FakeStore(), _trigger(_origin("manual")))
    assert out.data["case"] == "window" and out.data["target_ms"] == 0


def _classify_routed(store: FakeStore, data: dict, *, asset: dict | None = None):
    http = FakeHttp(_asset() if asset is None else asset)
    ctx = _ctx(store, FakeAssets(60_000), http, mode="classify", windowRoute="window")
    return _run(ctx, data)


def test_window_route_sends_a_window_run_past_the_coverage_wait():
    # 1.7.0: a window has a coverage target of 0, so it takes the window output.
    out = _classify_routed(FakeStore(), _trigger(_origin("service-event", "AssetMetadataUpdated")))
    assert out.routing_key == "window" and out.data["route"] == "window"
    assert out.data["case"] == "window" and out.data["target_ms"] == 0


def test_window_route_leaves_the_completion_on_go():
    store = FakeStore()
    store.seed(
        HOUR,
        "hour",
        hour.new_hour(
            hour_asset_id=HOUR, source_asset_id=SOURCE, end_ms=None, complete_seen=False, now="t"
        ),
    )
    out = _classify_routed(
        store,
        _trigger(_origin("service-event", "AssetMediaTimelineChanged")),
        asset=_asset("complete", complete=True),
    )
    assert out.routing_key == "go" and out.data["target_ms"] == 3_600_000


def test_window_route_must_name_the_window_output():
    ctx = _ctx(
        FakeStore(), FakeAssets(60_000), FakeHttp(_asset()), mode="classify", windowRoute="go"
    )
    with pytest.raises(NodePermanentError):
        h.handler.__wrapped__(
            ctx, NodeInput(data=_trigger(_origin("service-event", "AssetMetadataUpdated")))
        )


# ---------------------------------------------------------------------------- prepare


def _seed_hour(store: FakeStore, **fields: Any) -> dict[str, Any]:
    doc = hour.new_hour(
        hour_asset_id=HOUR, source_asset_id=SOURCE, end_ms=None, complete_seen=False, now="t"
    )
    doc.update(fields)
    store.seed(HOUR, "hour", doc)
    return doc


ROWS = [
    _row(0, 30_000, "spk_0", "run-1"),
    _row(30_000, 60_000, "spk_1", "run-1"),
    _row(60_000, 90_000, "spk_0", "run-2"),
    _row(90_000, 120_000, "spk_1", "run-2"),
]


def _prepare(store: FakeStore, head: int, rows=ROWS, **config: Any):
    assets = FakeAssets(head, rows)
    return _run(_ctx(store, assets, FakeHttp(_asset()), mode="prepare", **config)), assets


def test_prepare_cuts_the_new_range_and_the_tail_from_the_oldest_open_segment():
    store = FakeStore()
    _seed_hour(
        store,
        processed_until_ms=60_000,
        settled_until_ms=30_000,
        segments=[
            {
                "seq": 1,
                "start_ms": 0,
                "end_ms": 30_000,
                "status": "settled",
                "kind": "monologue",
                "subject": "Headlines",
                "participants": [],
            },
            {
                "seq": 2,
                "start_ms": 30_000,
                "end_ms": 60_000,
                "status": "open",
                "kind": "interview",
                "subject": "Rates",
                "participants": [{"speaker_id": "w01_spk_1", "name": "Dana"}],
            },
        ],  # fmt: skip
        speakers={"w01_spk_1": {"name": "Dana Example", "role": "Economist"}},
    )
    out, assets = _prepare(store, 120_000)
    data = out.data
    assert out.routing_key == "go" and data["finalize"] is False
    assert (data["from_ms"], data["to_ms"], data["tail_start_ms"]) == (60_000, 120_000, 30_000)
    assert assets.reads == [(0, 120_000)]
    cues = json.loads(data["transcript"])
    assert [c["id"] for c in cues] == [0, 1, 2]
    assert cues[0] == {
        "id": 0,
        "start_time": "00:00:30.000",
        "end_time": "00:01:00.000",
        "speaker_id": "w01_spk_1",
        "text": "words",
    }
    assert [c["speaker_id"] for c in cues] == ["w01_spk_1", "w02_spk_0", "w02_spk_1"]
    assert all(len(c["start_time"]) == 12 and len(c["end_time"]) == 12 for c in cues)
    assert data["chunk_start_time"] == "00:00:30.000" and data["chunk_end_time"] == "00:02:00.000"
    assert data["new_cue_count"] == 2 and data["cue_count"] == 3
    settled = json.loads(data["settled_segments"])
    assert [s["subject"] for s in settled] == ["Headlines"]
    assert json.loads(data["hour_speakers"]) == [
        {
            "speaker_id": "w01_spk_1",
            "name": "Dana Example",
            "role": "Economist",
            "affiliation": None,
        }
    ]
    assert data["segments"][0] == {"start": 30.0, "end": 60.0, "speaker_id": "w01_spk_1"}


def test_with_every_segment_settled_the_tail_starts_at_the_last_settled_one():
    store = FakeStore()
    _seed_hour(
        store,
        processed_until_ms=60_000,
        segments=[
            {"seq": 1, "start_ms": 0, "end_ms": 30_000, "status": "settled"},
            {"seq": 2, "start_ms": 30_000, "end_ms": 60_000, "status": "settled"},
        ],
    )
    out, _ = _prepare(store, 120_000)
    assert out.data["tail_start_ms"] == 30_000


def test_only_readings_older_than_the_range_are_handed_back():
    store = FakeStore()
    _seed_hour(store, processed_until_ms=60_000)
    store.seed(
        HOUR,
        "readings",
        {
            "entries": {
                "40000:w01_spk_1": {"t_ms": 40_000, "local_speaker": "w01_spk_1",
                                    "analysis": {"nameCard": True, "name": "Dana Example"}},
                "70000:w02_spk_0": {"t_ms": 70_000, "local_speaker": "w02_spk_0",
                                    "analysis": {"nameCard": False}},
            }
        },
    )  # fmt: skip
    out, _ = _prepare(store, 120_000)
    assert out.data["prior_readings"] == [
        {
            "time": 40.0,
            "speaker_id": "w01_spk_1",
            "analysis": {"nameCard": True, "name": "Dana Example"},
        }
    ]


def test_pending_actions_are_handed_back():
    store = FakeStore()
    _seed_hour(
        store,
        outbox={"seq": 3, "pending": [{"id": "a3", "kind": "upsert_interview"}], "failed": []},
    )
    out, _ = _prepare(store, 120_000)
    assert out.data["pending_actions"] == [{"id": "a3", "kind": "upsert_interview"}]


def test_a_stretch_with_no_new_cue_skips():
    store = FakeStore()
    _seed_hour(store, processed_until_ms=120_000)
    out, _ = _prepare(store, 180_000)
    assert out.routing_key == "skip" and out.data["reason"] == "no_new_cues"


def test_completion_at_the_end_finalizes():
    store = FakeStore()
    _seed_hour(store, complete_seen=True, hour_end_ms=120_000, processed_until_ms=60_000)
    out, _ = _prepare(store, 119_500)
    assert out.data["finalize"] is True and out.data["reason"] == "finalize"
    assert out.data["total_duration"] == "00:02:00.000"


def test_completion_whose_coverage_timed_out_still_finalizes():
    store = FakeStore()
    _seed_hour(store, complete_seen=True, hour_end_ms=3_600_000, processed_until_ms=60_000)
    out, _ = _prepare(store, 120_000, coverageReady=False)
    assert out.data["finalize"] is True


def test_a_finalize_with_nothing_new_still_reconciles_the_open_tail():
    store = FakeStore()
    _seed_hour(
        store,
        complete_seen=True,
        hour_end_ms=120_000,
        processed_until_ms=120_000,
        segments=[{"seq": 1, "start_ms": 60_000, "end_ms": 120_000, "status": "open"}],
    )
    out, _ = _prepare(store, 120_000)
    assert out.routing_key == "go" and out.data["finalize"] is True
    assert out.data["new_cue_count"] == 0 and out.data["cue_count"] == 2


def test_a_silent_hour_at_its_end_routes_close_and_keeps_its_index_entry():
    """1.1.0: the reconcile step's close settles it; ack drops the entry and seal runs."""
    store = FakeStore()
    _seed_hour(store, complete_seen=True, hour_end_ms=3_600_000)
    store.seed(
        hour.index_group(SOURCE),
        "open_hours",
        {"schema": "live-hour-index/1", "open": {HOUR: {"source_asset_id": SOURCE}}},
    )
    out, _ = _prepare(store, 3_600_000, rows=[])
    assert out.routing_key == "close" and out.data["reason"] == "silent_hour"
    assert out.data["closed_reason"] == "complete" and out.data["finalize"] is True
    doc = store.rows[(HOUR, "hour")][0]
    assert doc["status"] == "open" and doc["closing"] == "complete"
    assert list(_index(store)["open"]) == [HOUR]


def test_prepare_without_an_hour_document_is_permanent():
    with pytest.raises(NodePermanentError, match="no hour document"):
        _prepare(FakeStore(), 60_000)


def test_window_labels_follow_the_run_order_of_the_whole_hour():
    cues = hour.build_cues(list(reversed(ROWS)))
    assert [c["speaker_id"] for c in cues] == ["w01_spk_0", "w01_spk_1", "w02_spk_0", "w02_spk_1"]


def test_cue_times_are_always_twelve_characters():
    assert hour.fmt_hms(0) == "00:00:00.000"
    assert hour.fmt_hms(3_600_000) == "01:00:00.000"
    assert hour.fmt_hms(59_999) == "00:00:59.999"


def test_the_index_bucket_is_stable_and_in_range():
    assert hour.index_group(SOURCE) == hour.index_group(SOURCE)
    assert hour.index_group(SOURCE).startswith("_index-")
    assert 0 <= hour.index_bucket(SOURCE) < 8


@pytest.mark.parametrize(
    "overrides", [{"mode": "sweep"}, {"mode": "prepare", "settledContext": 11}]
)
def test_bad_settings_are_permanent(overrides):
    store = FakeStore()
    _seed_hour(store)
    with pytest.raises(NodePermanentError):
        _run(_ctx(store, FakeAssets(60_000, ROWS), FakeHttp(_asset()), **overrides))


# ---------------------------------------------------------------- out-of-order windows

#: Three one-minute windows, one producer run each.
WINDOWS = [
    _row(0, 30_000, "spk_0", "run-a"),
    _row(30_000, 60_000, "spk_1", "run-a"),
    _row(60_000, 90_000, "spk_0", "run-b"),
    _row(90_000, 120_000, "spk_1", "run-b"),
    _row(120_000, 150_000, "spk_0", "run-c"),
    _row(150_000, 180_000, "spk_1", "run-c"),
]


def test_the_contiguous_head_stops_at_the_first_gap():
    first, third = _version(0, 60_000), _version(120_000, 180_000)
    late_second = _version(60_000, 120_000, kind="replace")
    assert hour.contiguous_head_ms([first, third], 2000) == 60_000
    assert hour.contiguous_head_ms([third, first, late_second], 2000) == 180_000
    assert hour.max_head_ms([first, third]) == 180_000
    # Rounding at a window boundary is joined; a first window must start near 0.
    assert hour.contiguous_head_ms([first, _version(61_000, 120_000)], 2000) == 120_000
    assert hour.contiguous_head_ms([_version(5_000, 60_000)], 2000) == 0
    # Uncommitted ranges never count.
    pending = _version(60_000, 120_000, kind="edit", outcome="pending")
    assert hour.contiguous_head_ms([first, pending, third], 2000) == 60_000


def _classify_with(store: FakeStore, versions: list[dict[str, Any]]):
    assets = FakeAssets(None, versions=versions)
    return _run(
        _ctx(store, assets, FakeHttp(_asset()), mode="classify"),
        _trigger(_origin("service-event", "AssetMetadataUpdated")),
    )


def _prepare_with(store: FakeStore, rows, versions, **config: Any):
    assets = FakeAssets(None, rows, versions)
    return _run(_ctx(store, assets, FakeHttp(_asset()), mode="prepare", **config)), assets


def test_a_window_committed_before_the_one_behind_it_waits_for_it():
    """Windows commit a, c, then b: c's run skips, b's carries both, labels never shift."""
    store = FakeStore()
    _seed_hour(store, processed_until_ms=60_000)
    a, b, c = (
        _version(0, 60_000),
        _version(60_000, 120_000, kind="replace"),
        _version(120_000, 180_000),
    )

    # c commits while b is still in flight: nothing contiguous past 60 s.
    out = _classify_with(store, [a, c])
    assert out.routing_key == "skip" and out.data["reason"] == "nothing_new"
    assert out.data["head_ms"] == 60_000
    rows_without_b = [r for r in WINDOWS if r["createdByRunId"] != "run-b"]
    out, assets = _prepare_with(store, rows_without_b, [a, c])
    assert out.routing_key == "skip" and out.data["reason"] == "no_new_cues"
    assert assets.reads == [(0, 60_000)]

    # b commits (behind the head: an edit of its range) and its run covers b and c.
    out = _classify_with(store, [a, c, b])
    assert out.routing_key == "go" and out.data["head_ms"] == 180_000
    out, assets = _prepare_with(store, WINDOWS, [a, c, b])
    data = out.data
    assert (data["from_ms"], data["to_ms"]) == (60_000, 180_000)
    assert assets.reads == [(0, 180_000)]
    cues = json.loads(data["transcript"])
    assert [c_["speaker_id"] for c_ in cues] == [
        "w01_spk_0", "w01_spk_1", "w02_spk_0", "w02_spk_1", "w03_spk_0", "w03_spk_1",
    ]  # fmt: skip
    # The labels are the whole-hour export's, b's cues are in the tail and its frames
    # are read.
    assert [c_["speaker_id"] for c_ in cues] == [x["speaker_id"] for x in hour.build_cues(WINDOWS)]
    assert {"start": 60.0, "end": 90.0, "speaker_id": "w02_spk_0"} in data["segments"]


def test_a_finalize_reads_the_whole_lane_past_a_gap_that_never_filled():
    store = FakeStore()
    _seed_hour(store, processed_until_ms=60_000, complete_seen=True, hour_end_ms=180_000)
    rows_without_b = [r for r in WINDOWS if r["createdByRunId"] != "run-b"]
    out, assets = _prepare_with(
        store, rows_without_b, [_version(0, 60_000), _version(120_000, 180_000)]
    )
    assert out.data["finalize"] is True
    assert (out.data["from_ms"], out.data["to_ms"]) == (60_000, 180_000)
    assert assets.reads == [(0, 180_000)]


# ---------------------------------------------------------------------------- failure injection
# 1.2.0 (faults.py).


def test_a_kill_between_the_index_and_the_create_is_recovered_by_the_next_run():
    faults = [{"point": "kill_after_index", "hourAssetId": HOUR}]
    store = FakeStore()
    window = _trigger(_origin("service-event", "AssetMetadataUpdated"))

    def run():
        http = FakeHttp(_asset())
        return _run(
            _ctx(store, FakeAssets(60_000), http, mode="classify", faultInjection=faults), window
        )

    with pytest.raises(faults_module.InjectedFault):
        run()
    assert (HOUR, "hour") not in store.rows
    assert list(_index(store)["open"]) == [HOUR]
    assert store.rows[(HOUR, "faults")][0]["fired"] == {"kill_after_index": 1}

    out = run()
    assert out.routing_key == "go" and out.data["created"] is True
    assert store.rows[(HOUR, "hour")][1] == 1
    assert store.rows[(hour.index_group(SOURCE), "open_hours")][1] == 1


def test_a_kill_fires_times_times_then_lets_the_run_through():
    faults = [{"point": "kill_after_index", "hourAssetId": HOUR, "times": 2}]
    store = FakeStore()
    window = _trigger(_origin("service-event", "AssetMetadataUpdated"))
    ctx = lambda: _ctx(  # noqa: E731
        store, FakeAssets(60_000), FakeHttp(_asset()), mode="classify", faultInjection=faults
    )
    for _ in range(2):
        with pytest.raises(faults_module.InjectedFault):
            _run(ctx(), window)
    assert _run(ctx(), window).data["created"] is True


def test_faults_naming_another_hour_change_nothing():
    store = FakeStore()
    faults = json.dumps([{"point": "kill_after_index", "hourAssetId": "another-hour"}])
    out = _run(
        _ctx(store, FakeAssets(60_000), FakeHttp(_asset()), mode="classify", faultInjection=faults),
        _trigger(_origin("service-event", "AssetMetadataUpdated")),
    )
    assert out.routing_key == "go"
    assert store.writes == [(hour.index_group(SOURCE), "open_hours"), (HOUR, "hour")]


@pytest.mark.parametrize("raw", [None, "", [], {}, "${live_hour_fault_injection}", "{{x}}"])
def test_an_empty_or_unresolved_fault_setting_is_off(raw):
    assert faults_module.parse(raw) == []


def test_the_fault_setting_accepts_one_entry_or_its_json():
    entry = {"point": "fail_finalize", "hourAssetId": HOUR}
    assert faults_module.parse(entry)[0]["point"] == "fail_finalize"
    assert faults_module.parse(json.dumps({"faults": [entry]}))[0]["times"] == 1


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        [{"point": "kill_somewhere", "hourAssetId": HOUR}],
        [{"point": "fail_finalize"}],
        [{"point": "kill_after_index", "hourAssetId": HOUR, "times": 0}],
        [{"point": "kill_after_index", "hourAssetId": HOUR, "times": 11}],
        [{"point": "fail_action", "hourAssetId": HOUR}],
        ["fail_finalize"],
        42,
    ],
)
def test_a_malformed_fault_setting_fails_the_run(raw):
    store = FakeStore()
    ctx = _ctx(store, FakeAssets(60_000), FakeHttp(_asset()), mode="classify", faultInjection=raw)
    with pytest.raises(NodePermanentError):
        h.handler.__wrapped__(ctx, NodeInput(data=_trigger(_origin("manual"))))
    assert store.writes == []


def test_a_kill_by_source_fires_on_an_hour_not_created_yet():
    """sourceAssetId targets the next hour of a live source, whose id is not known yet."""
    faults = [{"point": "kill_after_index", "sourceAssetId": SOURCE}]
    store = FakeStore()
    window = _trigger(_origin("service-event", "AssetMetadataUpdated"))
    ctx = lambda: _ctx(  # noqa: E731
        store, FakeAssets(60_000), FakeHttp(_asset()), mode="classify", faultInjection=faults
    )
    with pytest.raises(faults_module.InjectedFault):
        _run(ctx(), window)
    assert store.rows[(HOUR, "faults")][0]["fired"] == {"kill_after_index": 1}
    assert _run(ctx(), window).data["created"] is True


def test_fail_action_needs_an_hour_not_a_source():
    with pytest.raises(NodePermanentError, match="fail_action needs hourAssetId"):
        faults_module.parse([{"point": "fail_action", "sourceAssetId": SOURCE, "kinds": ["x"]}])


# ---------------------------------------------------------------------------- 1.3.0 stories
# (origin_ns), (open_stories), (the stories route).

NS = 1_000_000_000


def _story(key: str, *, last_s: float, status: str = "open", first_s: float | None = None,
           entities: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    start = int(START_NS) + int((last_s - 60 if first_s is None else first_s) * NS)
    end = int(START_NS) + int(last_s * NS)
    return {
        "key": key,
        "status": status,
        "title": f"Story {key}",
        "summary": "A summary.",
        "last_end_ns": end,
        "key_entities": entities
        or {
            "p-1": {"type": "person", "name": "Jensen Huang", "parts": 3, "last_ns": end},
            "o-1": {"type": "organization", "name": "Nvidia", "parts": 4, "last_ns": end},
            "l-1": {"type": "location", "name": "Washington", "parts": 1, "last_ns": end},
        },
        "parts": [{"start_ns": start, "end_ns": end}],
    }


def _stories_doc(*stories: dict[str, Any], pending: list[Any] | None = None) -> dict[str, Any]:
    return {
        "schema": "live-source-stories/1",
        "source_asset_id": SOURCE,
        "stories": {s["key"]: s for s in stories},
        "outbox": {"seq": 0, "pending": pending or [], "failed": []},
    }


def _source_asset() -> dict[str, Any]:
    return {"assetId": SOURCE, "mediaTimeline": {"start": START_NS, "liveness": "open"}}


def test_a_new_hour_records_its_origin_on_the_sources_timeline():
    store = FakeStore()
    _classify(store, _trigger(_origin("service-event", "AssetMetadataUpdated")))
    assert store.rows[(HOUR, "hour")][0]["origin_ns"] == int(START_NS)


def test_origin_ns_is_the_derivation_start_then_the_timeline_start():
    assert hour.origin_ns({"derivation": {"range": {"start": "5"}},
                           "mediaTimeline": {"start": "9"}}) == 5  # fmt: skip
    assert hour.origin_ns({"mediaTimeline": {"start": "9"}}) == 9
    assert hour.origin_ns({}) is None
    doc = hour.new_hour(hour_asset_id=HOUR, source_asset_id=SOURCE, end_ms=None,
                        complete_seen=False, now="t")  # fmt: skip
    assert "origin_ns" not in doc


def test_an_explicit_start_of_a_source_with_an_open_story_routes_stories():
    store = FakeStore(run_group=SOURCE)
    store.seed(SOURCE, "stories", _stories_doc(_story("S1", last_s=100)))
    out = _run(_ctx(store, FakeAssets(None), FakeHttp(_source_asset()), mode="classify"),
               _trigger(_origin("spawned"), SOURCE))  # fmt: skip
    assert out.routing_key == "stories"
    assert out.data["stories_close"] is True and out.data["hour_asset_id"] is None
    assert out.data["source_asset_id"] == SOURCE
    assert store.writes == []


def test_an_explicit_start_of_a_source_with_pending_story_actions_routes_stories():
    store = FakeStore(run_group=SOURCE)
    store.seed(SOURCE, "stories", _stories_doc(_story("S1", last_s=100, status="final"),
                                               pending=[{"id": "s1"}]))  # fmt: skip
    out = _run(_ctx(store, FakeAssets(None), FakeHttp(_source_asset()), mode="classify"),
               _trigger(_origin("spawned"), SOURCE))  # fmt: skip
    assert out.routing_key == "stories"


@pytest.mark.parametrize("seeded", [None, "final"])
def test_a_source_without_story_work_still_skips_not_a_live_hour(seeded):
    store = FakeStore(run_group=SOURCE)
    if seeded:
        store.seed(SOURCE, "stories", _stories_doc(_story("S1", last_s=100, status="final")))
    out = _run(_ctx(store, FakeAssets(None), FakeHttp(_source_asset()), mode="classify"),
               _trigger(_origin("spawned"), SOURCE))  # fmt: skip
    assert out.routing_key == "skip" and out.data["reason"] == "not_a_live_hour"


def test_a_window_event_on_a_source_never_reads_its_stories():
    store = FakeStore(run_group=SOURCE)
    store.seed(SOURCE, "stories", _stories_doc(_story("S1", last_s=100)))
    out = _run(_ctx(store, FakeAssets(None), FakeHttp(_source_asset()), mode="classify"),
               _trigger(_origin("service-event", "AssetMetadataUpdated"), SOURCE))  # fmt: skip
    assert out.routing_key == "skip" and out.data["reason"] == "not_a_live_hour"


def _story_hour(store: FakeStore, **fields: Any) -> None:
    _seed_hour(
        store,
        origin_ns=int(START_NS),
        processed_until_ms=60_000,
        settled_until_ms=30_000,
        segments=[
            {"seq": 1, "start_ms": 0, "end_ms": 30_000, "status": "settled", "kind": "interview",
             "subject": "Nvidia", "participants": [],
             "story_assignment": {"key": "S1", "mint_key": "live-story:x"}},
            {"seq": 2, "start_ms": 30_000, "end_ms": 60_000, "status": "open",
             "kind": "interview", "subject": "Rates", "participants": []},
        ],
        **fields,
    )  # fmt: skip


def test_prepare_offers_the_open_stories_near_the_tail_newest_first():
    store = FakeStore()
    _story_hour(store)
    store.seed(SOURCE, "stories", _stories_doc(
        _story("S1", last_s=20),                       # 10 s before the tail's start
        _story("S2", last_s=25, status="final"),       # final: never offered
        _story("S3", last_s=-1250),                    # beyond the 20-minute gap
        _story("S4", last_s=28),                       # the newest
    ))  # fmt: skip
    out, _ = _prepare(store, 120_000, liveStories=True)
    offered = json.loads(out.data["open_stories"])
    assert [s["story_key"] for s in offered] == ["S4", "S1"]
    assert offered[1] == {
        "story_key": "S1",
        "title": "Story S1",
        "summary": "A summary.",
        "key_people": ["Jensen Huang"],
        "key_organizations": ["Nvidia"],
        "key_locations": ["Washington"],
        "minutes_before_this_transcript": 0,
    }
    settled = json.loads(out.data["settled_segments"])
    assert settled[0]["story_key"] == "S1"


def test_prepare_offers_at_most_eight_stories():
    store = FakeStore()
    _story_hour(store)
    store.seed(SOURCE, "stories",
               _stories_doc(*[_story(f"S{i}", last_s=i) for i in range(1, 12)]))  # fmt: skip
    out, _ = _prepare(store, 120_000, liveStories=True)
    assert [s["story_key"] for s in json.loads(out.data["open_stories"])] == [
        f"S{i}" for i in range(11, 3, -1)
    ]


@pytest.mark.parametrize("case", ["off", "no_origin", "no_document"])
def test_prepare_offers_no_story_when_it_cannot(case):
    store = FakeStore()
    _story_hour(store)
    if case != "no_document":
        store.seed(SOURCE, "stories", _stories_doc(_story("S1", last_s=20)))
    if case == "no_origin":
        store.rows[(HOUR, "hour")][0].pop("origin_ns")
    out, _ = _prepare(store, 120_000, liveStories=case != "off")
    assert out.data["open_stories"] == "[]"


@pytest.mark.parametrize(
    "overrides",
    [
        {"storyMaxGapSeconds": 299},
        {"storyMaxGapSeconds": 7201},
        {"storyIdleSeconds": 599},
        {"storyIdleSeconds": 14401},
        {"storyIdleSeconds": 900, "storyMaxGapSeconds": 1200},
        {"liveStories": "sometimes"},
    ],
)
def test_bad_story_settings_are_permanent(overrides):
    with pytest.raises(NodePermanentError):
        _classify_story_settings(overrides)


def _classify_story_settings(overrides: dict[str, Any]) -> None:
    store = FakeStore()
    http = FakeHttp(_asset())
    _run(_ctx(store, FakeAssets(60_000), http, mode="classify", **overrides),
         _trigger(_origin("service-event", "AssetMetadataUpdated")))  # fmt: skip


# ---------------------------------------------------------------------------- 1.6.0


def _long_open_hour(store: FakeStore, processed: int) -> None:
    _seed_hour(
        store,
        processed_until_ms=processed,
        settled_until_ms=60_000,
        segments=[
            {
                "seq": 1,
                "start_ms": 0,
                "end_ms": 60_000,
                "status": "settled",
                "kind": "monologue",
                "subject": "Headlines",
                "participants": [],
            },
            {
                "seq": 2,
                "start_ms": 60_000,
                "end_ms": processed,
                "status": "open",
                "kind": "interview",
                "subject": "Rates",
                "participants": [
                    {"speaker_id": "w01_spk_0", "name": "Dana Example"},
                    {"speaker_id": "w01_spk_1", "name": "Ira Host"},
                ],
            },
        ],  # fmt: skip
    )


def _minute_rows(minutes: int) -> list[dict[str, Any]]:
    return [
        _row(m * 60_000, (m + 1) * 60_000, f"spk_{m % 2}", f"run-{m + 1}") for m in range(minutes)
    ]


def test_a_long_open_segment_is_cut_to_the_longest_tail():
    store = FakeStore()
    _long_open_hour(store, processed=30 * 60_000)
    out, _ = _prepare(store, 31 * 60_000, rows=_minute_rows(31), maxTailSeconds=600)
    data = out.data
    assert data["tail_start_ms"] == 60_000 and data["tail_cut_ms"] == 21 * 60_000
    cues = json.loads(data["transcript"])
    assert cues[0]["start_time"] == "00:21:00.000" and len(cues) == 10
    assert data["cue_count"] == 10 and data["new_cue_count"] == 1
    assert data["chunk_start_time"] == "00:21:00.000"
    assert data["segments"][0]["start"] == 1260.0
    settled = json.loads(data["settled_segments"])
    assert [s["subject"] for s in settled] == ["Headlines", "Rates"]
    assert settled[-1]["start_time"] == "00:01:00.000"
    assert settled[-1]["end_time"] == "00:21:00.000"
    assert settled[-1]["kind"] == "interview" and settled[-1]["story_key"] is None
    assert_output_matches_manifest(data, MANIFEST, handle="go")


@pytest.mark.parametrize(
    ("processed", "max_tail"),
    [
        (30 * 60_000, 0),  # off: 1.5.0's tail
        (8 * 60_000, 600),  # the tail is shorter than the bound
        (12 * 60_000, 600),  # the cut would leave under 120 s of the segment before it
    ],
)
def test_a_tail_within_the_bound_is_read_whole(processed, max_tail):
    store = FakeStore()
    _long_open_hour(store, processed=processed)
    minutes = processed // 60_000 + 1
    out, _ = _prepare(store, minutes * 60_000, rows=_minute_rows(minutes), maxTailSeconds=max_tail)
    assert out.data["tail_cut_ms"] is None
    assert json.loads(out.data["transcript"])[0]["start_time"] == "00:01:00.000"
    assert [s["subject"] for s in json.loads(out.data["settled_segments"])] == ["Headlines"]


def test_the_cut_never_passes_the_analysed_range():
    store = FakeStore()
    # A late commit: the head is 25 minutes past the processed point.
    _long_open_hour(store, processed=20 * 60_000)
    out, _ = _prepare(store, 45 * 60_000, rows=_minute_rows(45), maxTailSeconds=600)
    data = out.data
    # head - bound is 35:00, the segment's stored end minus 120 s is 18:00.
    assert data["tail_cut_ms"] == 18 * 60_000
    assert data["new_cue_count"] == 25


def test_a_bad_tail_bound_is_permanent():
    store = FakeStore()
    _long_open_hour(store, processed=30 * 60_000)
    with pytest.raises(NodePermanentError):
        _prepare(store, 31 * 60_000, rows=_minute_rows(31), maxTailSeconds=3601)
