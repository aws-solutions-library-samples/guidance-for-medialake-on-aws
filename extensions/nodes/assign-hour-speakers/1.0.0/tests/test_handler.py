"""assign-hour-speakers' handler: the switch read, the assign steps, routes and outputs."""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any

import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import DELETE, NO_CHANGE, StateDocument
from node_middleware import NodeContext, NodeInput, NodePermanentError, NodeTransientError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")
HOUR = "hour-1"
BASE = "https://api.example/v1"


class Resp:
    def __init__(self, status: int, body: Any = None, text: str = "") -> None:
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = text

    def json(self) -> Any:
        return self._body


class FakeHttp:
    def __init__(self, switch: str = "persistent") -> None:
        self.switch = switch
        self.hits: list[dict[str, Any]] = []
        self.holders: dict[str, str] = {}
        self.calls: list[tuple[str, str]] = []
        self.resolve_bodies: list[dict[str, Any]] = []
        self.resolve_answers: list[Resp] = []

    def get(self, url: str, params: dict[str, str] | None = None, **_: Any) -> Resp:
        self.calls.append(("GET", url))
        if url.endswith("/v1/entities/settings/voiceprints"):
            if self.switch == "fail":
                return Resp(503)
            return Resp(200, {"data": {"voiceprints": self.switch, "effective": self.switch}})
        if url.endswith("/v1/entities/by-evidence"):
            holder = self.holders.get((params or {}).get("vector_key", ""))
            return Resp(200, {"data": {"entityId": holder}}) if holder else Resp(404)
        if "/v1/entities/" in url:
            return Resp(200, {"data": {"entityId": url.rsplit("/", 1)[-1], "name": "Dana Reyes"}})
        raise AssertionError(url)

    def post(self, url: str, json: dict[str, Any] | None = None, **_: Any) -> Resp:  # noqa: A002
        self.calls.append(("POST", url))
        if url == f"{BASE}/entities/voices/resolve":
            self.resolve_bodies.append(json)
            if self.resolve_answers:
                return self.resolve_answers.pop(0)
            return Resp(200, {"data": {"speakers": [], "merged": [], "refused": []}})
        assert url == f"{BASE}/indexes/vector-routes/audio-speaker-segment/query"
        return Resp(200, {"data": {"hits": self.hits}})


class FakeScope:
    def __init__(self, rows: dict[str, Any], key: str) -> None:
        self.rows, self.key = rows, key

    def get(self, name: str) -> StateDocument | None:
        row = self.rows.get((self.key, name))
        return None if row is None else StateDocument(name=name, value=row[0], revision=row[1])

    def put(self, name: str, value: dict[str, Any], *, expected_revision: int) -> StateDocument:
        found = self.rows.get((self.key, name), (None, 0))[1]
        assert found == expected_revision
        self.rows[(self.key, name)] = (json.loads(json.dumps(value)), found + 1)
        return StateDocument(name=name, value=value, revision=found + 1)

    def update(self, name: str, fn: Any) -> StateDocument | None:
        current = self.get(name)
        outcome = fn(None if current is None else current.value)
        if outcome is NO_CHANGE:
            return current
        if outcome is DELETE:
            self.rows.pop((self.key, name), None)
            return None
        return self.put(name, outcome, expected_revision=current.revision if current else 0)


class FakeState:
    def __init__(self, hour: dict[str, Any] | None = None) -> None:
        self.rows: dict[Any, Any] = {}
        self.rows[("pipeline", "hour")] = (hour or {"speakers": {}, "voice": {}}, 1)

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self.rows, "pipeline")

    def step(self, group: str | None = None) -> FakeScope:
        return FakeScope(self.rows, "step")


@pytest.fixture(autouse=True)
def _base(monkeypatch):
    monkeypatch.setattr(h, "get_base_url", lambda: BASE)


def _ctx(http: FakeHttp, state: FakeState, **config: Any) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="assign-hour-speakers",
        instance_id="n_speakers",
        version="1.3.0",
        config={"hourAssetId": HOUR, **config},
        logger=logging.getLogger("assign-hour-speakers-test"),
        state=state,
        http=http,
    )


def _run(ctx: NodeContext):
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, MANIFEST, handle=out.routing_key)
    return out


CUES = [
    {"id": 0, "start_time": "00:00:00.000", "end_time": "00:00:05.000", "speaker_id": "w01_spk_0",
     "text": "Good evening."},
    {"id": 1, "start_time": "00:01:00.000", "end_time": "00:01:04.000", "speaker_id": "w02_spk_0",
     "text": "Thanks for having me."},
]  # fmt: skip


def _vec(*head: float) -> list[float]:
    return [*head, *([0.0] * (256 - len(head)))]


# ---------------------------------------------------------------------------- plan


def test_plan_routes_voice_with_the_new_stretch_as_utterances():
    out = _run(_ctx(FakeHttp("persistent"), FakeState(), step="plan",
                    transcript=json.dumps(CUES), fromMs=60_000, toMs=120_000))  # fmt: skip
    assert out.routing_key == "voice" and out.data["mode"] == "voiceprint"
    assert out.data["range_seconds"] == {"start": 60.0, "end": 120.0}
    assert out.data["sentences"] == [{"id": "u60000_w02_spk_0", "start": 0.0, "end": 4.0}]
    assert out.data["voice_persistence"] == "persistent"


def test_plan_under_off_routes_direct_in_model_hint_mode():
    out = _run(_ctx(FakeHttp("off"), FakeState(), step="plan", transcript=json.dumps(CUES),
                    fromMs=60_000, toMs=120_000))  # fmt: skip
    assert out.routing_key == "direct" and out.data["mode"] == "model_hint"
    assert out.data["sentences"] == []


def test_a_failed_switch_read_retries_rather_than_reading_off():
    with pytest.raises(NodeTransientError):
        _run(_ctx(FakeHttp("fail"), FakeState(), step="plan", transcript="[]"))


# ---------------------------------------------------------------------------- assign


def test_assign_in_voiceprint_mode_relabels_the_tail_and_keeps_state(monkeypatch):
    items = [
        {"id": "u0_w01_spk_0", "embedding": _vec(1.0), "retained_sec": 4.5, "quality": "high"},
        {"id": "u60000_w02_spk_0", "embedding": _vec(1.0), "retained_sec": 3.5, "quality": "high"},
    ]
    monkeypatch.setattr(h, "read_artifact", lambda _client, _ref: iter(items))
    utterances = [
        {"id": "u0_w01_spk_0", "speaker_id": "w01_spk_0", "start_ms": 0, "end_ms": 5000},
        {"id": "u60000_w02_spk_0", "speaker_id": "w02_spk_0", "start_ms": 60_000, "end_ms": 64_000},
    ]
    state = FakeState()
    ctx = _ctx(FakeHttp(), state, step="assign", mode="voiceprint", voicePersistence="hour_only",
               utterances=utterances, embeddings={"uri": "s3://b/k"}, transcript=json.dumps(CUES),
               segments=[{"start": 60.0, "end": 64.0, "speaker_id": "w02_spk_0"}],
               priorReadings=[], hourSpeakers="[]")  # fmt: skip
    ctx.s3 = type("S3", (), {"client": object()})()
    out = _run(ctx)
    assert out.routing_key is None and out.data["route"] == "done"
    assert out.data["speaker_map"] == {"w01_spk_0": "H1", "w02_spk_0": "H1"}
    assert {c["speaker_id"] for c in json.loads(out.data["transcript"])} == {"H1"}
    assert out.data["segments"][0]["speaker_id"] == "H1"
    assert out.data["voice_candidates"] == {} and out.data["probes"] == []
    assert state.rows[("step", "speakers")][0]["locals"] == {"w01_spk_0": "H1", "w02_spk_0": "H1"}


def test_assign_persistent_hands_on_candidates_and_routes_match(monkeypatch):
    items = [
        {"id": f"u{i}_w01_spk_0", "embedding": _vec(1.0), "retained_sec": 3.0, "quality": "high"}
        for i in (0, 5000, 10_000)
    ]
    utterances = [
        {"id": f"u{i}_w01_spk_0", "speaker_id": "w01_spk_0", "start_ms": i, "end_ms": i + 4000}
        for i in (0, 5000, 10_000)
    ]
    monkeypatch.setattr(h, "read_artifact", lambda _client, _ref: iter(items))
    ctx = _ctx(FakeHttp(), FakeState(), step="assign", mode="voiceprint",
               voicePersistence="persistent", utterances=utterances, embeddings={"uri": "s3://b/k"},
               transcript=json.dumps(CUES[:1]), segments=[], priorReadings=[], hourSpeakers="[]")  # fmt: skip
    ctx.s3 = type("S3", (), {"client": object()})()
    out = _run(ctx)
    assert out.routing_key is None and out.data["route"] == "match"
    assert [c["key"] for c in out.data["voice_candidates"]["H1"]] == [
        "hour-1#seg:0-4000#opt:speaker",
        "hour-1#seg:10000-14000#opt:speaker",
        "hour-1#seg:5000-9000#opt:speaker",
    ]
    assert len(out.data["probes"]) == 3


def test_a_voiceprint_for_no_planned_utterance_is_refused(monkeypatch):
    monkeypatch.setattr(h, "read_artifact", lambda _c, _r: iter([{"id": "x", "embedding": [1.0]}]))
    ctx = _ctx(FakeHttp(), FakeState(), step="assign", mode="voiceprint", voicePersistence="hour_only",
               utterances=[], embeddings={"uri": "s3://b/k"}, transcript="[]")  # fmt: skip
    ctx.s3 = type("S3", (), {"client": object()})()
    with pytest.raises(NodePermanentError, match="names no planned utterance"):
        _run(ctx)


def test_model_hint_relabels_known_locals_and_deletes_old_centroids():
    hour = {"speakers": {"w01_spk_0": {"name": "Dana", "locals": ["w01_spk_0", "w02_spk_0"]}},
            "voice": {}}  # fmt: skip
    state = FakeState(hour)
    state.rows[("step", "speakers")] = ({"schema": "hour-speakers/1"}, 4)
    out = _run(_ctx(FakeHttp("off"), state, step="assign", mode="model_hint",
                    voicePersistence="off", transcript=json.dumps(CUES)))  # fmt: skip
    assert out.routing_key is None and out.data["route"] == "done"
    assert {c["speaker_id"] for c in json.loads(out.data["transcript"])} == {"w01_spk_0"}
    slot = json.loads(out.data["hour_speakers"])
    assert slot[0]["hour_speaker"] == "w01_spk_0" and slot[0]["name"] == "Dana"
    assert ("step", "speakers") not in state.rows


def test_window_mode_passes_the_tail_through():
    out = _run(_ctx(FakeHttp(), FakeState(), step="assign", mode="window", voicePersistence="off",
                    transcript=json.dumps(CUES), hourSpeakers="[]"))  # fmt: skip
    assert json.loads(out.data["transcript"]) == CUES and out.data["speaker_map"] == {}


# ---------------------------------------------------------------------------- match


def test_match_votes_per_person_through_bound_vectors():
    http = FakeHttp()
    http.hits = [
        {"key": "old#seg:0-4000#opt:speaker", "assetId": "old", "score": 0.9},
        {"key": "hour-1#seg:0-4000#opt:speaker", "assetId": HOUR, "score": 0.99},
        {"key": "other#seg:0-1#opt:speaker", "assetId": "other", "score": 0.95},
    ]
    http.holders = {"old#seg:0-4000#opt:speaker": "p-1"}
    probes = [{"speaker_id": "H1", "sentence_id": f"s{i}", "vector": _vec(1.0)} for i in range(3)]
    out = _run(_ctx(http, FakeState(), step="match", probes=probes))
    assert out.routing_key is None and out.data["queries"] == 3
    assert out.data["matches"] == [
        {
            "speaker_id": "H1",
            "sentences": 3,
            "candidates": [
                {"entity_id": "p-1", "name": "Dana Reyes", "votes": 3, "mean_score": 0.9}
            ],
        }
    ]
    lookups = [u for m, u in http.calls if u.endswith("/by-evidence")]
    assert len(lookups) == 2  # once per key, never for this hour's own vector


def test_the_registry_and_the_manifest_name_the_same_routes():
    outputs = {o["name"] for o in MANIFEST["connections"]["outputs"] if "error" not in o["kinds"]}
    assert outputs == {"voice", "direct", "write", "skip", "output"}


# ---------------------------------------------------------------------------- 1.1.0 assign


def _voiced(monkeypatch, local: str = "w01_spk_0", count: int = 3, seconds: int = 3000):
    starts = [i * 5000 for i in range(count)]
    items = [
        {"id": f"u{s}_{local}", "embedding": _vec(1.0), "retained_sec": 3.0, "quality": "high"}
        for s in starts
    ]
    utterances = [
        {"id": f"u{s}_{local}", "speaker_id": local, "start_ms": s, "end_ms": s + seconds}
        for s in starts
    ]
    monkeypatch.setattr(h, "read_artifact", lambda _client, _ref: iter(items))
    return utterances


def _assign_ctx(http, state, utterances, **extra):
    ctx = _ctx(http, state, step="assign", mode="voiceprint", voicePersistence="persistent",
               utterances=utterances, embeddings={"uri": "s3://b/k"},
               transcript=json.dumps(CUES[:1]), segments=[], priorReadings=[], hourSpeakers="[]",
               sourceAssetId="src-1", policyRef="live-hour-interviews", **extra)  # fmt: skip
    ctx.s3 = type("S3", (), {"client": object()})()
    ctx.node_run_id = "run-1"
    return ctx


def test_a_speaker_with_enough_speech_is_resolved_and_global_ids_are_output(monkeypatch):
    monkeypatch.setattr(h, "_sleep", lambda _s: None)
    utterances = _voiced(monkeypatch)
    http = FakeHttp()
    http.resolve_answers = [
        Resp(200, {"data": {"speakers": [{"hourSpeakerId": "H1", "status": "minted",
                                          "globalSpeakerId": "vs_7", "number": 7}],
                            "merged": [], "refused": []}})
    ]  # fmt: skip
    state = FakeState()
    out = _run(_assign_ctx(http, state, utterances))
    body = http.resolve_bodies[0]
    assert body["hourAssetId"] == HOUR and body["sourceAssetId"] == "src-1"
    assert body["authorization"] == {"policyRef": "live-hour-interviews", "runId": "run-1"}
    entry = body["speakers"][0]
    assert entry["hourSpeakerId"] == "H1" and entry["resolve"] is True
    assert entry["windows"] == [1] and entry["sentences"] == 3 and entry["speechSeconds"] == 9.0
    assert len(entry["centroid"]) == 256
    assert out.data["global_speakers"] == {
        "H1": {"globalSpeakerId": "vs_7", "number": 7, "personId": None}
    }
    saved = state.rows[("step", "speakers")][0]
    assert saved["schema"] == "hour-speakers/2"
    assert out.data["assignment_id"] == saved["assignment_id"] and len(saved["assignment_id"]) == 16
    assert out.data["global_degraded"] is False


def test_too_little_speech_is_not_sent(monkeypatch):
    utterances = _voiced(monkeypatch, seconds=1000)
    http = FakeHttp()
    out = _run(_assign_ctx(http, FakeState(), utterances))
    assert http.resolve_bodies == [] and out.data["global_speakers"] == {}


def test_a_failed_resolve_is_retried_once_then_degrades_without_failing(monkeypatch):
    pauses: list[float] = []
    monkeypatch.setattr(h, "_sleep", pauses.append)
    utterances = _voiced(monkeypatch)
    http = FakeHttp()
    http.resolve_answers = [Resp(503), Resp(503)]
    out = _run(_assign_ctx(http, FakeState(), utterances))
    assert len(http.resolve_bodies) == 2 and len(pauses) == 1
    assert out.data["global_degraded"] is True and out.data["global_speakers"] == {}
    assert out.routing_key is None and out.data["route"] in ("match", "done")


def test_a_switch_that_left_persistent_is_not_a_degradation(monkeypatch):
    utterances = _voiced(monkeypatch)
    http = FakeHttp()
    http.resolve_answers = [Resp(409, {}, text="... [VOICEPRINTS_NOT_PERSISTENT]")]
    out = _run(_assign_ctx(http, FakeState(), utterances))
    assert len(http.resolve_bodies) == 1 and out.data["global_degraded"] is False


def test_a_client_error_degrades_once_without_a_retry(monkeypatch):
    monkeypatch.setattr(h, "_sleep", lambda _s: pytest.fail("no retry on a 4xx"))
    utterances = _voiced(monkeypatch)
    http = FakeHttp()
    http.resolve_answers = [Resp(403)]
    out = _run(_assign_ctx(http, FakeState(), utterances))
    assert out.data["global_degraded"] is True and len(http.resolve_bodies) == 1


def test_a_v1_state_is_migrated_with_a_new_assignment_id(monkeypatch):
    utterances = _voiced(monkeypatch)
    state = FakeState()
    state.rows[("step", "speakers")] = (
        {"schema": "hour-speakers/1", "next": 4, "centroids": {}, "counts": {}, "locals": {},
         "windows": {}, "best": {}, "merged": {}},
        3,
    )  # fmt: skip
    out = _run(_assign_ctx(FakeHttp(), state, utterances))
    saved = state.rows[("step", "speakers")][0]
    assert saved["schema"] == "hour-speakers/2" and saved["global"] == {}
    assert len(saved["assignment_id"]) == 16
    assert out.data["speaker_map"] == {"w01_spk_0": "H4"}


def test_a_new_state_numbers_above_the_hours_highest_speaker(monkeypatch):
    utterances = _voiced(monkeypatch)
    hour = {"speakers": {"H1": {}, "H5": {}, "w02_spk_0": {}}, "voice": {}}
    out = _run(_assign_ctx(FakeHttp(), FakeState(hour), utterances))
    assert out.data["speaker_map"] == {"w01_spk_0": "H6"}


def test_hour_only_never_calls_the_registry(monkeypatch):
    utterances = _voiced(monkeypatch)
    http = FakeHttp()
    ctx = _assign_ctx(http, FakeState(), utterances)
    ctx.config["voicePersistence"] = "hour_only"
    out = _run(ctx)
    assert http.resolve_bodies == [] and out.data["global_speakers"] == {}
    assert out.data["assignment_id"]


# ---------------------------------------------------------------------------- 1.3.0


def test_match_with_no_probes_returns_at_once():
    http = FakeHttp()
    out = _run(_ctx(http, FakeState(), step="match", probes=[]))
    assert out.routing_key is None
    assert out.data["matches"] == [] and out.data["queries"] == 0
    assert http.calls == []


def test_concurrent_match_keeps_probe_order_and_one_lookup_per_key():
    http = FakeHttp()
    http.hits = [
        {"key": "old#seg:0-4000#opt:speaker", "assetId": "old", "score": 0.9},
        {"key": "old2#seg:0-4000#opt:speaker", "assetId": "old2", "score": 0.8},
    ]
    http.holders = {"old#seg:0-4000#opt:speaker": "p-1", "old2#seg:0-4000#opt:speaker": "p-2"}
    probes = [
        {"speaker_id": speaker, "sentence_id": f"s{i}", "vector": _vec(1.0)}
        for i, speaker in enumerate(["H2", "H1", "H2", "H1", "H2", "H1"])
    ]
    out = _run(_ctx(http, FakeState(), step="match", probes=probes))
    assert [m["speaker_id"] for m in out.data["matches"]] == ["H1", "H2"]
    assert [m["sentences"] for m in out.data["matches"]] == [3, 3]
    assert [c["entity_id"] for c in out.data["matches"][0]["candidates"]] == ["p-1", "p-2"]
    lookups = [u for m, u in http.calls if u.endswith("/by-evidence")]
    reads = [u for m, u in http.calls if "/v1/entities/p-" in u]
    assert len(lookups) == 2 and len(reads) == 2


def test_relabel_maps_frames_to_hour_speakers_with_merges():
    frames = [
        {"time": 1.0, "speaker_id": "w03_spk_0", "frameUri": "s3://f/a.jpg"},
        {"time": 2.0, "speaker_id": "w03_spk_1", "frameUri": "s3://f/b.jpg"},
        {"time": 3.0, "speaker_id": "w03_spk_2", "frameUri": "s3://f/c.jpg"},
    ]
    out = _run(
        _ctx(
            FakeHttp(),
            FakeState(),
            step="relabel",
            rows=frames,
            speakerMap={"w03_spk_0": "H1", "w03_spk_1": "H2"},
            speakerMerges=[{"from": "w03_spk_2", "into": "H1"}],
        )
    )
    assert out.routing_key is None
    assert [f["speaker_id"] for f in out.data["frames"]] == ["H1", "H2", "H1"]
    assert out.data["frames"][0]["frameUri"] == "s3://f/a.jpg"


def test_relabel_reads_the_input_frames_when_rows_is_blank():
    ctx = _ctx(FakeHttp(), FakeState(), step="relabel", speakerMap={"w03_spk_0": "H1"})
    out = h.handler.__wrapped__(
        ctx, NodeInput(data={"frames": [{"speaker_id": "w03_spk_0", "frameUri": "s3://f/a.jpg"}]})
    )
    assert [f["speaker_id"] for f in out.data["frames"]] == ["H1"]


def test_relabel_refuses_rows_that_are_not_a_list():
    with pytest.raises(NodePermanentError, match="rows must be a list"):
        _run(_ctx(FakeHttp(), FakeState(), step="relabel", rows={"x": 1}, speakerMap={}))
