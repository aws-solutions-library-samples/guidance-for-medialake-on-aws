"""reconcile-live-partition 1.5.0's handler: commit order, conflicts, no-ops, acknowledgement.

The close, the lane and the live links are in ``test_live.py``.

The state store is an in-memory fake with the store's conditional semantics.
"""

from __future__ import annotations

import hashlib
import json
import logging
import pathlib
from datetime import UTC, datetime, timedelta
from typing import Any

import handler as h
import pytest
import reconcile as r
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import (
    DELETE,
    NO_CHANGE,
    StateDocument,
    StateRevisionConflict,
    StateTooLarge,
)
from node_middleware import NodeContext, NodeInput, NodePermanentError, NodeTransientError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")

HOUR = "hour-1"
SOURCE = "source-1"
INDEX_GROUP = f"_index-{hashlib.sha256(SOURCE.encode()).digest()[0] % 8}"


class FakeScope:
    def __init__(self, store: FakeStore, group: str) -> None:
        self._store, self._group = store, group

    def get(self, name: str) -> StateDocument | None:
        row = self._store.rows.get((self._group, name))
        if row is None:
            return None
        return StateDocument(name=name, value=json.loads(json.dumps(row[0])), revision=row[1])

    def put(self, name: str, value: dict[str, Any], *, expected_revision: int) -> StateDocument:
        hook = self._store.before_put.pop(name, None)
        if hook is not None:
            hook(self._store)
        row = self._store.rows.get((self._group, name))
        found = row[1] if row else 0
        if found != expected_revision:
            raise StateRevisionConflict("pipeline", name, expected_revision, found)
        self._store.rows[(self._group, name)] = (json.loads(json.dumps(value)), found + 1)
        self._store.writes.append((self._group, name))
        return StateDocument(name=name, value=value, revision=found + 1)

    def update(self, name: str, fn: Any) -> StateDocument | None:
        for _ in range(5):
            current = self.get(name)
            outcome = fn(None if current is None else current.value)
            if outcome is NO_CHANGE:
                return current
            if outcome is DELETE:
                self._store.rows.pop((self._group, name), None)
                return None
            try:
                return self.put(name, outcome, expected_revision=current.revision if current else 0)
            except StateRevisionConflict:
                continue
        raise AssertionError("update kept conflicting")


class FakeStore:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[dict[str, Any], int]] = {}
        self.writes: list[tuple[str, str]] = []
        self.before_put: dict[str, Any] = {}

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self, group or HOUR)

    def hour(self) -> dict[str, Any]:
        return self.rows[(HOUR, "hour")][0]


def _hour(**fields: Any) -> dict[str, Any]:
    base = {
        "schema": "live-hour/1",
        "hour_asset_id": HOUR,
        "source_asset_id": SOURCE,
        "indexed": True,
        "status": "open",
        "hour_end_ms": None,
        "segments": [],
        "next_seq": 1,
        "settled_until_ms": 0,
        "processed_until_ms": 0,
        "window_ordinal": 0,
        "outbox": {"seq": 0, "pending": [], "failed": []},
        "speakers": {},
    }
    base.update(fields)
    return base


def _store(**fields: Any) -> FakeStore:
    store = FakeStore()
    store.rows[(HOUR, "hour")] = (_hour(**fields), 3)
    return store


ITEMS = [
    {
        "start_time": "00:00:00.000",
        "end_time": "00:02:00.000",
        "kind": "interview",
        "subject": "Rates",
        "boundary_reason": "A turn to rates",
        "participants": [{"speaker_id": "w01_spk_0"}, {"speaker_id": "w01_spk_1"}],
        "open": True,
    }
]
FRAMES = [{"time": 30.0, "speaker_id": "w01_spk_0", "analysis": {"nameCard": True, "name": "Dana"}}]


class FakeHttp:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.deletes: list[tuple[str, dict[str, str]]] = []

    def delete(self, url: str, params: dict[str, str] | None = None, **_: Any) -> Any:
        self.deletes.append((url, dict(params or {})))
        return type("Resp", (), {"status_code": self.status})()


@pytest.fixture(autouse=True)
def _base(monkeypatch):
    monkeypatch.setattr(h, "get_base_url", lambda: "https://api.example/v1")
    # The fusion step's IdentityClient resolves the base URL in its own module.
    monkeypatch.setattr(h.ic, "get_base_url", lambda: "https://api.example/v1")


def _ctx(store: FakeStore, http: FakeHttp | None = None, **config: Any) -> NodeContext:
    return NodeContext(
        http=http,
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="reconcile-live-partition",
        instance_id="n_decide",
        version="1.7.0",
        config=config,
        logger=logging.getLogger("reconcile-live-partition-test"),
        state=store,
    )


def _run(ctx: NodeContext, data: dict[str, Any] | None = None):
    out = h.handler.__wrapped__(ctx, NodeInput(data=data if data is not None else {"items": ITEMS}))
    assert_output_matches_manifest(out.data, MANIFEST, handle=out.routing_key)
    return out


def test_shadow_writes_the_readings_first_then_the_hour():
    store = _store()
    out = _run(_ctx(store, mode="shadow", headMs=120_000, finalize=False, frames=FRAMES,
                    partitionAttempts=2))  # fmt: skip
    assert out.routing_key == "shadow"
    assert store.writes == [(HOUR, "readings"), (HOUR, "hour")]
    assert out.data["hour_revision"] == 4 and out.data["readings_written"] == 1
    assert out.data["partition_attempts"] == 2 and out.data["action_count"] == 0
    hour = store.hour()
    assert hour["processed_until_ms"] == 120_000
    assert [s["seq"] for s in hour["segments"]] == [1]


def test_decide_routes_live_with_its_actions():
    store = _store(
        segments=[
            {"seq": 1, "start_ms": 0, "end_ms": 120_000, "kind": "interview", "status": "open",
             "held": 2, "ended_flag": False, "participants": ITEMS[0]["participants"],
             "entity": {"minted": False, "mint_key": None, "status": None}},
            {"seq": 2, "start_ms": 120_000, "end_ms": 150_000, "kind": "monologue",
             "status": "open", "held": 1, "ended_flag": False, "participants": [],
             "entity": {"minted": False, "mint_key": None, "status": None}},
        ],
        next_seq=3,
    )  # fmt: skip
    items = [
        {**ITEMS[0], "open": False},
        {"start_time": "00:02:00.000", "end_time": "00:03:00.000", "kind": "monologue",
         "subject": "Weather", "boundary_reason": "Weather", "participants": [], "open": True},
    ]  # fmt: skip
    out = _run(_ctx(store, mode="decide", headMs=180_000, finalize=False), {"items": items})
    assert out.routing_key == "live"
    assert [a["kind"] for a in out.data["actions"]] == [
        "upsert_interview", "set_participants", "summarize_interview"
    ]  # fmt: skip
    assert store.hour()["outbox"]["pending"][0]["id"] == "a1"


def test_a_revision_conflict_re_applies_the_partition_to_the_fresh_state():
    store = _store()

    def concurrent(s: FakeStore) -> None:
        value, revision = s.rows[(HOUR, "hour")]
        s.rows[(HOUR, "hour")] = ({**value, "window_ordinal": 9}, revision + 1)

    store.before_put["hour"] = concurrent
    out = _run(_ctx(store, mode="shadow", headMs=120_000, finalize=False))
    assert out.routing_key == "shadow" and out.data["conflicts"] == 1
    assert store.hour()["window_ordinal"] == 10


def test_a_conflict_with_a_run_that_reached_further_is_a_no_op():
    store = _store()

    def further(s: FakeStore) -> None:
        value, revision = s.rows[(HOUR, "hour")]
        s.rows[(HOUR, "hour")] = ({**value, "processed_until_ms": 180_000}, revision + 1)

    store.before_put["hour"] = further
    out = _run(_ctx(store, mode="shadow", headMs=120_000, finalize=False))
    assert out.routing_key == "skip" and out.data["reason"] == "covered"
    assert store.hour()["processed_until_ms"] == 180_000


def test_a_redriven_run_whose_head_is_already_processed_is_a_no_op():
    store = _store(processed_until_ms=120_000)
    out = _run(_ctx(store, mode="shadow", headMs=120_000, finalize=False))
    assert out.routing_key == "skip"
    assert store.writes == []


def test_a_finalizing_hour_is_not_reconciled_again_but_re_emits_its_pending_actions():
    """1.2.0: a finalize whose ack never ran is finished by the next run, not skipped."""
    pending = [{"id": "a1", "kind": "upsert_interview", "attempts": 0}]
    store = _store(status="finalizing", outbox={"seq": 1, "pending": pending, "failed": []})
    out = _run(_ctx(store, mode="shadow", headMs=3_600_000, finalize=True))
    assert out.routing_key == "shadow" and out.data["reason"] == "finalizing_again"
    assert out.data["pending_actions"] == pending and store.writes == []


def test_the_partition_may_come_from_the_setting():
    store = _store()
    out = _run(_ctx(store, mode="shadow", headMs=120_000, partition=json.dumps(ITEMS)), {})
    assert out.data["segments_open"] == 1


def test_no_partition_is_permanent():
    with pytest.raises(NodePermanentError, match="no partition segments"):
        _run(_ctx(_store(), mode="shadow", headMs=120_000), {})


@pytest.mark.parametrize(
    "overrides",
    [
        {"mode": "close"},
        {"headMs": "{{nodes.prepare.output.head_ms}}"},
        {"provisional": "x"},
        {"mode": "close_only", "closedReason": "x"},
    ],  # fmt: skip
)
def test_bad_settings_are_permanent(overrides):
    config = {"mode": "shadow", "headMs": 120_000, **overrides}
    with pytest.raises(NodePermanentError):
        _run(_ctx(_store(), **config))


# ---------------------------------------------------------------------------- ack


def test_ack_commits_a_finalizing_hour_final_and_leaves_the_index():
    store = _store(status="finalizing")
    store.rows[(INDEX_GROUP, "open_hours")] = (
        {"schema": "live-hour-index/1", "open": {HOUR: {"source_asset_id": SOURCE}, "x": {}}},
        2,
    )
    out = _run(_ctx(store, mode="ack"))
    assert out.routing_key == "finalized" and out.data["finalized"] is True
    assert store.hour()["status"] == "final"
    assert list(store.rows[(INDEX_GROUP, "open_hours")][0]["open"]) == ["x"]


def test_ack_on_an_open_hour_removes_applied_actions_and_is_done():
    store = _store(outbox={"seq": 2, "pending": [{"id": "a1"}, {"id": "a2"}], "failed": []})
    out = _run(_ctx(store, mode="ack", applied=[{"id": "a1"}], failed=[]))
    assert out.routing_key == "done"
    assert [a["id"] for a in store.hour()["outbox"]["pending"]] == ["a2"]


def test_an_ack_without_the_apply_steps_output_leaves_the_claims_pending():
    """1.8.0's apply branch ends on failure: ack then reads ``applied``/``failed`` as
    ``null`` (``{{nodes.materialize.output.applied ?? null}}``) and counts no attempt."""
    pending = [{"id": "a1", "kind": "upsert_interview", "attempts": 1}, {"id": "a2"}]
    store = _store(outbox={"seq": 2, "pending": pending, "failed": []})
    out = _run(_ctx(store, mode="ack", applied=None, failed=None))
    assert out.routing_key == "done"
    assert store.hour()["outbox"]["pending"] == pending
    assert store.hour()["outbox"]["failed"] == []
    assert out.data.get("dead_lettered", []) == []


def test_ack_dead_letters_and_emits_the_metric(capsys):
    store = _store(outbox={"seq": 1, "pending": [{"id": "a1", "kind": "upsert_interview",
                                                  "attempts": 2}], "failed": []})  # fmt: skip
    out = _run(_ctx(store, mode="ack", failed=[{"id": "a1", "status": 400, "code": "BAD"}]))
    assert out.data["dead_lettered"] == [
        {"id": "a1", "kind": "upsert_interview", "attempts": 3, "last_error": "400 BAD"}
    ]
    emitted = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    assert any(doc.get("LiveHourActionDeadLettered") == 1 for doc in emitted)


def test_ack_on_a_final_hour_changes_nothing():
    store = _store(status="final")
    out = _run(_ctx(store, mode="ack"))
    assert out.routing_key == "done" and store.writes == []


def test_the_registry_and_the_manifest_name_the_same_routes():
    outputs = {o["name"] for o in MANIFEST["connections"]["outputs"] if "error" not in o["kinds"]}
    # 1.7.0: `apply` (ack deferFinal) and `output` (mode pending passes its input on).
    assert outputs == {"shadow", "live", "skip", "stories", "finalized", "closed", "done",
                       "apply", "output"}  # fmt: skip
    assert r.INTERVIEW == "interview"


# ---------------------------------------------------------------------------- 1.1.0 voice


def test_a_finalize_outputs_the_selected_voiceprints_for_the_store_step():
    store = _store()
    items = [{**ITEMS[0], "participants": [
        {"speaker_id": "H1", "name": "Dana", "name_on_screen_origin": "own_turn"}]}]  # fmt: skip
    candidates = {"H1": [{"key": "-", "sentence_id": "s0", "start_ms": 0, "end_ms": 4000,
                          "retained_sec": 3.0, "vector": [0.1] * 256}]}  # fmt: skip
    out = _run(
        _ctx(store, mode="shadow", headMs=120_000, speakers="voiceprint",
             voicePersistence="persistent", speakerMap={"w01_spk_0": "H1"},
             voiceCandidates=candidates, people={"dana": {"entity_id": "p-1"}},
             finalize=True),
        {"items": items},
    )  # fmt: skip
    assert out.routing_key == "shadow"
    assert out.data["asset_id"] == HOUR and len(out.data["vectors"]) == 1
    assert [a["kind"] for a in out.data["pending_actions"]] == ["attach_voice_evidence"]
    assert store.hour()["voice"]["stored"] == {"H1": [f"{HOUR}#seg:0-4000#opt:speaker"]}


def test_ack_reads_the_apply_steps_output_and_deletes_never_bound_voiceprints():
    store = _store(
        status="finalizing",
        voice={"tags": {}, "stored": {"H1": ["k1"], "H2": ["k2"]}, "attached": {},
               "discard": [], "proposals": [], "conflicts": 0},
        outbox={"seq": 2, "pending": [
            {"id": "a1", "kind": "attach_voice_evidence", "speaker": "H1", "entity_id": "p-1",
             "keys": ["k1"]},
            {"id": "a2", "kind": "attach_voice_evidence", "speaker": "H2", "entity_id": "p-2",
             "keys": ["k2"]}], "failed": []},
    )  # fmt: skip
    http = FakeHttp()
    out = h.handler.__wrapped__(
        _ctx(store, http, mode="ack"),
        NodeInput(data={"mode": "actions", "applied": ["a1"], "failed": []}),
    )
    assert_output_matches_manifest(out.data, MANIFEST, handle=out.routing_key)
    assert out.routing_key == "finalized" and out.data["discarded"] == 1
    assert http.deletes == [(
        "https://api.example/v1/indexes/vector-routes/audio-speaker-segment/vectors",
        {"assetId": HOUR, "keys": "k2"},
    )]  # fmt: skip
    voice = store.hour()["voice"]
    assert voice["attached"] == {"H1": "p-1"} and voice["discard"] == []


def test_a_failed_delete_retries_and_keeps_the_keys_queued():
    store = _store(voice={"tags": {}, "stored": {}, "attached": {}, "discard": ["k9"],
                          "proposals": [], "conflicts": 0})  # fmt: skip
    with pytest.raises(NodeTransientError):
        _run(_ctx(store, FakeHttp(503), mode="ack"))
    assert store.hour()["voice"]["discard"] == ["k9"]


# ---------------------------------------------------------------------------- failure injection
# 1.3.0 (faults.py): a run killed at either point is recovered
# by the next run with nothing lost and nothing applied twice.


def _settling_store() -> FakeStore:
    return _store(
        segments=[
            {"seq": 1, "start_ms": 0, "end_ms": 120_000, "kind": "interview", "status": "open",
             "held": 2, "ended_flag": False, "participants": ITEMS[0]["participants"],
             "entity": {"minted": False, "mint_key": None, "status": None}},
            {"seq": 2, "start_ms": 120_000, "end_ms": 150_000, "kind": "monologue",
             "status": "open", "held": 1, "ended_flag": False, "participants": [],
             "entity": {"minted": False, "mint_key": None, "status": None}},
        ],
        next_seq=3,
    )  # fmt: skip


SETTLING_ITEMS = [
    {**ITEMS[0], "open": False},
    {"start_time": "00:02:00.000", "end_time": "00:03:00.000", "kind": "monologue",
     "subject": "Weather", "boundary_reason": "Weather", "participants": [], "open": True},
]  # fmt: skip


def _kill(point: str, times: int = 1) -> list[dict[str, Any]]:
    return [{"point": point, "hourAssetId": HOUR, "times": times}]


def test_a_kill_between_the_readings_and_the_hour_is_recovered_by_the_next_run():
    store = _store()
    config = {"mode": "shadow", "headMs": 120_000, "finalize": False, "frames": FRAMES,
              "faultInjection": _kill("kill_after_readings")}  # fmt: skip
    with pytest.raises(h.f.InjectedFault):
        _run(_ctx(store, **config))
    assert store.rows[(HOUR, "hour")][1] == 3
    assert store.hour()["processed_until_ms"] == 0
    readings_revision = store.rows[(HOUR, "readings")][1]
    assert store.rows[(HOUR, "faults")][0]["fired"] == {"kill_after_readings": 1}

    out = _run(_ctx(store, **config))
    assert out.routing_key == "shadow" and out.data["hour_revision"] == 4
    assert store.hour()["processed_until_ms"] == 120_000
    # The repeated readings write was a no-op.
    assert store.rows[(HOUR, "readings")][1] == readings_revision


def test_a_kill_between_decide_and_ack_leaves_the_actions_for_the_next_run_once():
    store = _settling_store()
    config = {"mode": "decide", "headMs": 180_000, "finalize": False,
              "faultInjection": _kill("kill_after_decide")}  # fmt: skip
    with pytest.raises(h.f.InjectedFault):
        _run(_ctx(store, **config), {"items": SETTLING_ITEMS})
    pending = store.hour()["outbox"]["pending"]
    assert [a["kind"] for a in pending] == [
        "upsert_interview", "set_participants", "summarize_interview"
    ]  # fmt: skip

    # The same event again (a duplicate) is covered and writes nothing.
    writes = len(store.writes)
    out = _run(_ctx(store, **config), {"items": SETTLING_ITEMS})
    assert out.routing_key == "skip" and out.data["reason"] == "covered"
    assert len(store.writes) == writes

    # The next window's run carries the pending actions with their ids, and mints nothing new.
    later = [*SETTLING_ITEMS[:1], {**SETTLING_ITEMS[1], "end_time": "00:04:00.000"}]
    out = _run(_ctx(store, **{**config, "headMs": 240_000}), {"items": later})
    assert out.routing_key == "live"
    assert [a["id"] for a in out.data["pending_actions"]] == [a["id"] for a in pending]
    assert not [a for a in out.data["actions"] if a["kind"] == "upsert_interview"]

    ack = _run(
        _ctx(store, mode="ack"),
        {"mode": "actions", "applied": [a["id"] for a in pending], "failed": []},
    )
    assert ack.data["pending_count"] == 0 and ack.data["failed_count"] == 0
    kinds = [a["kind"] for a in out.data["pending_actions"]]
    assert kinds.count("upsert_interview") == 1


def test_an_action_failing_every_run_is_dead_lettered_after_three_and_the_hour_finalizes():
    pending = [
        {"id": "a1", "kind": "upsert_interview", "attempts": 0},
        {"id": "a2", "kind": "upsert_mention", "attempts": 0, "dependsOn": ["a1"]},
        {"id": "a3", "kind": "upsert_mention", "attempts": 0},
    ]
    store = _store(outbox={"seq": 3, "pending": pending, "failed": []})
    injected = {"id": "a3", "kind": "upsert_mention", "status": 400, "code": "FAULT_INJECTED"}
    for attempt in (1, 2):
        out = _run(
            _ctx(store, mode="ack"), {"mode": "actions", "applied": [], "failed": [injected]}
        )
        assert out.data["dead_lettered"] == []
        assert store.hour()["outbox"]["pending"][2]["attempts"] == attempt
    out = _run(_ctx(store, mode="ack"), {"mode": "actions", "applied": [], "failed": [injected]})
    assert [d["id"] for d in out.data["dead_lettered"]] == ["a3"]
    assert out.data["dead_lettered"][0]["last_error"] == "400 FAULT_INJECTED"
    assert [a["id"] for a in store.hour()["outbox"]["pending"]] == ["a1", "a2"]

    store.rows[(HOUR, "hour")] = ({**store.hour(), "status": "finalizing"}, 9)
    out = _run(_ctx(store, mode="ack"), {"mode": "actions", "applied": ["a1", "a2"], "failed": []})
    assert out.routing_key == "finalized" and store.hour()["status"] == "final"
    assert [a["id"] for a in store.hour()["outbox"]["failed"]] == ["a3"]


def test_a_kill_naming_another_hour_changes_nothing():
    store = _store()
    faults = [{"point": "kill_after_readings", "hourAssetId": "another-hour"}]
    out = _run(_ctx(store, mode="shadow", headMs=120_000, finalize=False, frames=FRAMES,
                    faultInjection=faults))  # fmt: skip
    assert out.routing_key == "shadow"
    assert store.writes == [(HOUR, "readings"), (HOUR, "hour")]


def test_a_malformed_fault_setting_fails_every_mode():
    for mode in ("shadow", "decide", "ack"):
        with pytest.raises(NodePermanentError):
            h.handler.__wrapped__(
                _ctx(_store(), mode=mode, faultInjection=[{"point": "nope", "hourAssetId": HOUR}]),
                NodeInput(data={"items": ITEMS}),
            )


# ---------------------------------------------------------------------------- 1.5.0 stories
# (commit order), (the stories-only run).

ORIGIN = 1_795_456_800_000_000_000
STORY_CLAIM = {
    "decision": "new", "story_key": "N1", "title": "Rates decision", "evidence": [],
    "evidence_note": "", "key_people": [{"name": "Dana"}], "key_organizations": [],
    "key_locations": [],
}  # fmt: skip
STORY_ITEMS = [
    {
        **ITEMS[0],
        "open": False,
        "participants": [{"speaker_id": "w01_spk_0", "side": "host"},
                         {"speaker_id": "w01_spk_1", "side": "guest", "name": "Dana"}],
        "story": STORY_CLAIM,
    }
]  # fmt: skip
LOOKUP = {"person": {"dana": {"entity_id": "p-dana"}}}


def _story_store(**fields: Any) -> FakeStore:
    return _store(origin_ns=ORIGIN, hour_end_ms=120_000, **fields)


def _decide_stories(store: FakeStore, **config: Any):
    settings = {"mode": "decide", "headMs": 120_000, "finalize": True, "liveStories": True,
                "lookup": LOOKUP, **config}  # fmt: skip
    return _run(_ctx(store, **settings), {"items": STORY_ITEMS})


def _stories(store: FakeStore, group: str = SOURCE) -> dict[str, Any]:
    return store.rows[(group, "stories")][0]


def _stories_doc(*, status: str = "open", activity: str = "2020-01-01T00:00:00Z",
                 pending: list[dict[str, Any]] | None = None) -> dict[str, Any]:  # fmt: skip
    # The handler closes on the real clock, so the last activity is long ago.
    return {
        "schema": "live-source-stories/1",
        "source_asset_id": SOURCE,
        "next_n": 2,
        "hosts": {},
        "hours": {HOUR: {"origin_ns": ORIGIN, "end_ms": 3_600_000, "settled_until_ms": 3_600_000,
                         "status": "final", "final_at": "2026-11-23T19:00:00Z"}},
        "parts_index": {},
        "stories": {
            "S1": {
                "key": "S1", "mint_key": f"live-story:{SOURCE}:{HOUR}:1",
                "source_asset_id": SOURCE, "status": status,
                "closed_reason": None if status == "open" else "idle",
                "final_at": None if status == "open" else "2026-11-23T19:00:00Z",
                "title": "Rates decision", "summary": "", "summary_status": "pending",
                "summary_reason": None, "summary_part_count": 0,
                "first_start_ns": ORIGIN, "last_end_ns": ORIGIN + 120 * 10**9,
                "last_activity_at": activity, "key_entities": {}, "topics": {},
                "linked_key_entities": [],
                "parts": [{"hour_asset_id": HOUR, "seq": 1, "kind": "interview",
                           "entity_mint_key": f"live-interview:{HOUR}:1", "name": "Rates",
                           "start_ms": 0, "end_ms": 120_000, "start_ns": ORIGIN,
                           "end_ns": ORIGIN + 120 * 10**9, "guests": [], "summary": "",
                           "excerpt": "", "assigned_by": "new_story", "evidence": []}],
            }
        },
        "tombstones": {},
        "outbox": {"seq": len(pending or []), "pending": pending or [], "failed": []},
    }  # fmt: skip


def test_decide_commits_the_stories_document_before_the_hour():
    store = _story_store()
    out = _decide_stories(store)
    assert out.routing_key == "live"
    assert store.writes == [(SOURCE, "stories"), (INDEX_GROUP, "open_story_sources"),
                            (HOUR, "hour")]  # fmt: skip
    ids = [a["id"] for a in out.data["pending_actions"]]
    first_story = next(i for i, x in enumerate(ids) if x.startswith("s"))
    assert all(x.startswith("a") for x in ids[:first_story])
    assert all(x.startswith("s") for x in ids[first_story:])
    assert store.hour()["segments"][0]["story_assignment"]["key"] == "S1"
    assert out.data["story_lane_from_seconds"] == 0.0
    assert out.data["story_lane_to_seconds"] == 120.0
    assert [r["kind"] for r in out.data["story_lane_items"]] == ["story", "part"]
    entry = store.rows[(INDEX_GROUP, "open_story_sources")][0]["sources"][SOURCE]
    assert entry["open"] == 1 and entry["pending"] > 0


def test_live_stories_off_writes_no_stories_and_no_story_lane():
    store = _story_store()
    out = _decide_stories(store, liveStories=False)
    assert store.writes == [(HOUR, "hour")]
    assert out.data["story_lane_items"] == [] and out.data["story_lane_from_seconds"] is None
    assert all(a["id"].startswith("a") for a in out.data["pending_actions"])


def _recent() -> str:
    """A time a moment ago on the real clock (the handler stamps with it)."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_live_stories_off_still_records_the_hour_in_an_existing_stories_document():
    # Review B1: liveStories turned off while the hour was open; its finalize must still
    # move the hour to final, or no idle close would ever run for the source again.
    store = _story_store()
    doc = _stories_doc()
    doc["hours"][HOUR].update({"status": "open", "final_at": None, "updated_at": _recent()})
    store.rows[(SOURCE, "stories")] = (doc, 1)
    out = _decide_stories(store, liveStories=False)
    assert out.routing_key == "live"
    assert _stories(store)["hours"][HOUR]["status"] == "final"
    assert store.writes.index((SOURCE, "stories")) < store.writes.index((HOUR, "hour"))
    assert "story_assignment" not in store.hour()["segments"][0]


def test_shadow_writes_no_stories():
    store = _story_store()
    _run(_ctx(store, mode="shadow", headMs=120_000, finalize=True, liveStories=True),
         {"items": STORY_ITEMS})  # fmt: skip
    assert (SOURCE, "stories") not in store.rows


def test_a_stories_conflict_re_reads_the_stories_only():
    store = _story_store()

    def other_hour(s: FakeStore) -> None:
        s.rows[(SOURCE, "stories")] = (
            {"schema": "live-source-stories/1", "source_asset_id": SOURCE,
             "hours": {"hour-0": {"origin_ns": ORIGIN - 3_600 * 10**9, "end_ms": 3_600_000,
                                  "settled_until_ms": 3_600_000, "status": "final",
                                  # Recent: the handler prunes on the real clock, 48 h after final.
                                  "final_at": (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}}},
            1,
        )  # fmt: skip

    store.before_put["stories"] = other_hour
    out = _decide_stories(store)
    assert out.data["conflicts"] == 1
    stories = _stories(store)
    assert set(stories["hours"]) == {"hour-0", HOUR} and list(stories["stories"]) == ["S1"]
    assert store.rows[(SOURCE, "stories")][1] == 2


def test_an_hour_conflict_re_reads_both_and_reuses_the_committed_parts():
    store = _story_store()

    def concurrent(s: FakeStore) -> None:
        value, revision = s.rows[(HOUR, "hour")]
        s.rows[(HOUR, "hour")] = (value, revision + 1)

    store.before_put["hour"] = concurrent
    out = _decide_stories(store)
    assert out.data["conflicts"] == 1
    # The stories document was written once: the second pass found the part in parts_index.
    assert store.rows[(SOURCE, "stories")][1] == 1
    stories = [a for a in out.data["pending_actions"] if a["id"].startswith("s")]
    mints = [a for a in stories if a["kind"] == "upsert_entity"
             and a["entity"]["entityTypeId"] == "story"]  # fmt: skip
    assert len(mints) == 1
    assert store.hour()["segments"][0]["story_assignment"]["key"] == "S1"
    assert store.hour()["story_lane"]


def test_state_too_large_closes_the_largest_story_and_retries_once():
    store = _story_store()

    def too_large(_s: FakeStore) -> None:
        raise StateTooLarge("stories is too large")

    store.before_put["stories"] = too_large
    out = _decide_stories(store)
    assert out.data["stories_closed"] == ["S1"]
    assert _stories(store)["stories"]["S1"]["closed_reason"] == "part_limit"


def test_state_too_large_twice_is_permanent(monkeypatch, capsys):
    store = _story_store()
    put = FakeScope.put

    def refuse(self, name, value, *, expected_revision):
        if name == "stories":
            raise StateTooLarge("still too large")
        return put(self, name, value, expected_revision=expected_revision)

    monkeypatch.setattr(FakeScope, "put", refuse)
    with pytest.raises(NodePermanentError, match="still too large"):
        _decide_stories(store)
    emitted = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    assert any(doc.get("LiveStoryStateTooLarge") == 1 for doc in emitted)
    assert store.hour()["processed_until_ms"] == 0  # the hour was never committed


def test_an_unreadable_stories_document_is_permanent():
    store = _story_store()
    store.rows[(SOURCE, "stories")] = ({"schema": "live-source-stories/9"}, 1)
    with pytest.raises(NodePermanentError, match="live-source-stories/9"):
        _decide_stories(store)


def test_an_unparsable_transcript_counts_and_computes_no_guest_start(capsys):
    store = _story_store()
    _decide_stories(store, transcript="not json")
    emitted = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    assert any(doc.get("LiveGuestStartUnavailable") == 1 for doc in emitted)
    assert "guest_start_ms" not in store.hour()["segments"][0]


def test_the_transcript_gives_the_interview_its_guest_start():
    store = _story_store()
    cues = [{"start_time": "00:00:00.000", "end_time": "00:00:05.000", "speaker_id": "w01_spk_0",
             "text": "Welcome"},
            {"start_time": "00:00:12.000", "end_time": "00:00:20.000", "speaker_id": "w01_spk_1",
             "text": "Thanks"}]  # fmt: skip
    out = _decide_stories(store, transcript=json.dumps(cues))
    upsert = next(a for a in out.data["actions"] if a["kind"] == "upsert_interview")
    assert upsert["entity"]["metadata"]["guestStartTime"] == "00:00:12.000"


@pytest.mark.parametrize(
    "overrides",
    [
        {"storyMaxGapSeconds": 100},
        {"storyMaxGapSeconds": 8000},
        {"storyIdleSeconds": 500},
        {"storyIdleSeconds": 900},  # below the 1,200 s default gap
        {"liveStories": "maybe"},
        {"storiesClose": "maybe"},
    ],
)
def test_bad_story_settings_are_permanent(overrides):
    with pytest.raises(NodePermanentError):
        _run(_ctx(_story_store(), mode="ack", **overrides))


def test_the_stories_only_decide_reads_no_hour_and_routes_stories():
    store = FakeStore()  # the run's group is the source: it has no hour document
    store.rows[(HOUR, "stories")] = (_stories_doc(), 1)
    out = _run(_ctx(store, mode="decide", storiesClose=True, storyIdleSeconds=1800), {})
    assert out.routing_key == "stories" and out.data["route"] == "stories"
    assert out.data["stories_closed"] == ["S1"]
    kinds = [a["kind"] for a in out.data["pending_actions"]]
    assert kinds.index("update_entity_metadata") < kinds.index("summarize_story")
    assert out.data["lane_from_seconds"] is None and out.data["story_lane_from_seconds"] is None
    assert (HOUR, "hour") not in store.rows
    assert store.rows[(HOUR, "stories")][0]["stories"]["S1"]["status"] == "final"


def test_the_stories_only_decide_without_a_document_has_nothing_to_do():
    out = _run(_ctx(FakeStore(), mode="decide", storiesClose=True), {})
    assert out.routing_key == "stories" and out.data["pending_actions"] == []


def test_the_stories_only_decide_waits_while_an_hour_is_open():
    store = FakeStore()
    doc = _stories_doc()
    doc["hours"][HOUR].update({"status": "open", "updated_at": _recent()})
    store.rows[(HOUR, "stories")] = (doc, 1)
    out = _run(_ctx(store, mode="decide", storiesClose=True), {})
    assert out.data["stories_closed"] == []
    assert store.rows[(HOUR, "stories")][1] == 1


def test_the_stories_only_decide_closes_past_a_stale_open_hour():
    # Review B1: an abandoned hour (last written 2020) no longer blocks the close.
    store = FakeStore()
    doc = _stories_doc()
    doc["hours"][HOUR].update({"status": "open", "updated_at": "2020-01-01T00:00:00Z"})
    store.rows[(HOUR, "stories")] = (doc, 1)
    out = _run(_ctx(store, mode="decide", storiesClose=True, storyIdleSeconds=1800), {})
    assert out.data["stories_closed"] == ["S1"]


def test_the_stories_only_ack_acknowledges_the_stories_and_routes_done():
    pending = [{"id": "s1", "kind": "update_entity_metadata", "storyKey": "S1",
                "storyEntity": True, "attempts": 0},
               {"id": "s2", "kind": "summarize_story", "storyKey": "S1", "storyEntity": True,
                "attempts": 0}]  # fmt: skip
    store = FakeStore()
    store.rows[(HOUR, "stories")] = (_stories_doc(status="final", pending=pending), 1)
    store.rows[(INDEX_GROUP, "open_story_sources")] = (
        {"schema": "live-story-sources/1", "sources": {SOURCE: {"open": 0, "pending": 2}}},
        1,
    )
    out = _run(_ctx(store, mode="ack", storiesClose=True),
               {"mode": "actions", "applied": ["s1"], "failed": []})  # fmt: skip
    assert out.routing_key == "done" and out.data["pending_count"] == 1
    entry = store.rows[(INDEX_GROUP, "open_story_sources")][0]["sources"][SOURCE]
    assert entry["pending"] == 1  # kept while anything is pending
    out = _run(_ctx(store, mode="ack", storiesClose=True),
               {"mode": "actions", "applied": ["s2"], "failed": []})  # fmt: skip
    stories = store.rows[(HOUR, "stories")][0]
    assert "S1" in stories["tombstones"] and stories["stories"] == {}
    assert store.rows[(INDEX_GROUP, "open_story_sources")][0]["sources"] == {}
    assert (HOUR, "hour") not in store.rows


def test_the_stories_only_ack_closes_a_merged_story():
    pending = [{"id": "s1", "kind": "update_entity_metadata", "storyKey": "S1",
                "storyEntity": True, "attempts": 0}]  # fmt: skip
    store = FakeStore()
    store.rows[(HOUR, "stories")] = (_stories_doc(pending=pending), 1)
    out = _run(_ctx(store, mode="ack", storiesClose=True),
               {"mode": "actions", "applied": [],
                "failed": [{"id": "s1", "status": 409, "code": "ENTITY_MERGED"}]})  # fmt: skip
    assert out.data["stories_closed"] == ["S1"]
    assert store.rows[(HOUR, "stories")][0]["tombstones"]["S1"]


def test_an_ack_without_an_hour_and_without_stories_close_still_fails():
    with pytest.raises(NodePermanentError, match="no hour document"):
        _run(_ctx(FakeStore(), mode="ack"), {"mode": "actions", "applied": [], "failed": []})


def test_an_hour_ack_also_acknowledges_the_story_ids_in_the_source_group():
    store = _story_store(outbox={"seq": 1, "pending": [{"id": "a1", "kind": "set_participants"}],
                                 "failed": []})  # fmt: skip
    store.rows[(SOURCE, "stories")] = (
        _stories_doc(pending=[{"id": "s1", "kind": "set_links", "storyKey": "S1"}]),
        1,
    )
    out = _run(_ctx(store, mode="ack"),
               {"mode": "actions", "applied": ["a1", "s1", "p-1-2"], "failed": []})  # fmt: skip
    assert out.routing_key == "done"
    assert store.hour()["outbox"]["pending"] == []
    assert _stories(store)["outbox"]["pending"] == []


# ---------------------------------------------------------------------------- 1.7.0


def test_pending_claims_the_outbox_and_passes_its_input_through():
    store = _store(outbox={"seq": 2, "pending": [{"id": "a1"}, {"id": "a2"}], "failed": []})
    prepared = {"segments": [{"start": 0.0, "end": 5.0}], "head_ms": 60_000}
    out = h.handler.__wrapped__(_ctx(store, mode="pending"), NodeInput(data=prepared))
    assert out.routing_key is None
    assert out.data["segments"] == prepared["segments"] and out.data["head_ms"] == 60_000
    assert [a["id"] for a in out.data["pending_actions"]] == ["a1", "a2"]
    claimed = store.hour()["outbox"]["claimed"]
    assert claimed["ids"] == ["a1", "a2"] and claimed["execution_id"] == "e-1"


def test_pending_on_a_final_hour_claims_nothing():
    store = _store(status="final", outbox={"seq": 1, "pending": [{"id": "a1"}], "failed": []})
    out = h.handler.__wrapped__(_ctx(store, mode="pending"), NodeInput(data={}))
    assert out.data["pending_actions"] == []
    assert "claimed" not in store.hour()["outbox"]


def test_decide_leaves_out_what_this_execution_claimed():
    store = _store(outbox={"seq": 1, "pending": [{"id": "a1", "kind": "upsert_interview"}],
                           "failed": [], "claimed": {"ids": ["a1"], "execution_id": "e-1"}})  # fmt: skip
    out = _run(_ctx(store, mode="decide", headMs=120_000, finalize=False))
    assert "a1" not in [a["id"] for a in out.data["pending_actions"]]


def test_shadow_emits_no_lane_rows():
    store = _store()
    out = _run(_ctx(store, mode="shadow", headMs=120_000, finalize=True))
    assert out.data["lane_items"] == [] and out.data["lane_from_seconds"] is None
    assert out.data["story_lane_items"] == [] and out.data["story_lane_to_seconds"] is None


def test_ack_with_defer_final_routes_apply_while_actions_remain():
    store = _store(status="finalizing", outbox={"seq": 2, "pending": [{"id": "a1"}, {"id": "a2"}],
                                                "failed": []})  # fmt: skip
    out = _run(_ctx(store, mode="ack", applied=[{"id": "a1"}], failed=[], deferFinal=True))
    assert out.routing_key == "apply" and out.data["reason"] == "deferred_final"
    assert [a["id"] for a in out.data["pending_actions"]] == ["a2"]
    assert store.hour()["status"] == "finalizing"
    # The story trio's ack (no deferFinal) commits final.
    out = _run(_ctx(store, mode="ack", applied=[{"id": "a2"}], failed=[]))
    assert out.routing_key == "finalized" and store.hour()["status"] == "final"


def test_a_committed_close_moves_the_index_entry_to_post_close():
    store = _store(status="finalizing", closed_via="finalize")
    store.rows[(INDEX_GROUP, "open_hours")] = (
        {"schema": "live-hour-index/1", "open": {HOUR: {"source_asset_id": SOURCE}}},
        2,
    )
    _run(_ctx(store, mode="ack"))
    index = store.rows[(INDEX_GROUP, "open_hours")][0]
    assert index["open"] == {}
    assert index["post_close"][HOUR]["route"] == "finalized"


def test_a_stalled_close_is_dropped_not_handed_off():
    store = _store(status="finalizing", closed_reason="stalled", closed_via="close_only")
    store.rows[(INDEX_GROUP, "open_hours")] = (
        {"schema": "live-hour-index/1", "open": {HOUR: {}}},
        2,
    )
    out = _run(_ctx(store, mode="ack"))
    assert out.routing_key == "done"
    assert store.rows[(INDEX_GROUP, "open_hours")][0]["post_close"] == {}


@pytest.mark.parametrize(("route", "expected"), [("finalized", "finalized"), ("closed", "done")])
def test_post_close_removes_the_entry_and_routes_validation(route, expected):
    store = _store(status="final")
    store.rows[(INDEX_GROUP, "open_hours")] = (
        {"schema": "live-hour-index/1", "open": {}, "post_close": {HOUR: {"route": route}}},
        2,
    )
    out = _run(_ctx(store, mode="post_close"))
    assert out.routing_key == expected
    assert store.rows[(INDEX_GROUP, "open_hours")][0]["post_close"] == {}


def test_post_close_without_an_entry_is_done():
    out = _run(_ctx(_store(status="final"), mode="post_close"))
    assert out.routing_key == "done" and out.data["reason"] == "no_entry"


# ---------------------------------------------------------------------------- 1.7.2


class _ApplyRunStore(FakeStore):
    """A run grouped apart from the hour (the apply run's ``{hour}#apply`` group)."""

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self, group or f"{HOUR}#apply")


def _apply_store(**fields: Any) -> _ApplyRunStore:
    store = _ApplyRunStore()
    store.rows[(HOUR, "hour")] = (_hour(**fields), 3)
    return store


def test_pending_without_claim_passes_its_input_through_and_reads_no_state():
    store = _store(outbox={"seq": 2, "pending": [{"id": "a1"}], "failed": []})
    prepared = {"segments": [{"start": 0.0, "end": 5.0}], "head_ms": 60_000}
    out = h.handler.__wrapped__(_ctx(store, mode="pending", claim=False), NodeInput(data=prepared))
    assert out.routing_key is None
    assert out.data["segments"] == prepared["segments"] and out.data["pending_actions"] == []
    assert "claimed" not in store.hour()["outbox"] and store.writes == []


def test_pending_and_ack_address_the_hour_group_from_an_apply_run():
    store = _apply_store(outbox={"seq": 2, "pending": [{"id": "a1"}, {"id": "a2"}], "failed": []})
    out = h.handler.__wrapped__(_ctx(store, mode="pending", hourAssetId=HOUR), NodeInput(data={}))
    assert [a["id"] for a in out.data["pending_actions"]] == ["a1", "a2"]
    assert store.hour()["outbox"]["claimed"]["ids"] == ["a1", "a2"]
    acked = _run(_ctx(store, mode="ack", hourAssetId=HOUR, applied=[{"id": "a1"}], failed=[]))
    assert acked.routing_key == "done"
    assert [a["id"] for a in store.hour()["outbox"]["pending"]] == ["a2"]
    assert (f"{HOUR}#apply", "hour") not in store.rows
