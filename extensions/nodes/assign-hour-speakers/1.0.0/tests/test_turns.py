"""assign-hour-speakers 1.1.0's turns step: the speaker-turns lane by range (D17–)."""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any

import handler as h
import pytest
import turns as tn
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import StateDocument
from node_middleware import NodeContext, NodeInput

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")
HOUR = "hour-1"
BASE = "https://api.example/v1"


def _lane_row(start_ms: int, end_ms: int, run: str | None = None, **payload: Any) -> dict:
    row = {
        "timeRange": {
            "start_time": {"value": start_ms / 1000.0, "rate": 1},
            "duration": {"value": (end_ms - start_ms) / 1000.0, "rate": 1},
        },
        "payload": payload,
    }
    if run:
        row["createdByRunId"] = run
    return row


#: Two windows, Transcribe numbering each from spk_0.
TRANSCRIPT = [
    _lane_row(0, 4000, "r1", label="Good evening.", speaker="spk_0", confidence=0.9),
    _lane_row(4000, 8000, "r1", label="Thanks for having me.", speaker="spk_1", confidence=0.8),
    _lane_row(60_000, 64_000, "r2", label="Let us begin.", speaker="spk_0", confidence=0.7),
    _lane_row(64_000, 68_000, "r2", label="Sure.", speaker="spk_1", confidence=0.6),
]


# ---------------------------------------------------------------- pure rules


def test_cues_carry_window_scoped_ids_as_prepare_builds_them():
    cues = tn.build_cues(TRANSCRIPT)
    assert [c["speaker_id"] for c in cues] == ["w01_spk_0", "w01_spk_1", "w02_spk_0", "w02_spk_1"]
    assert cues[0]["confidence"] == 0.9


def test_voiceprint_keys_go_through_the_speaker_map_and_unknown_locals_are_none():
    cues = tn.build_cues(TRANSCRIPT)
    keys = tn.final_keys(cues, "voiceprint", {"w01_spk_0": "H1", "w02_spk_0": "H1"}, {})
    assert keys == ["H1", None, "H1", None]


def test_model_hint_keys_are_the_joins_else_the_local():
    cues = tn.build_cues(TRANSCRIPT)
    hour = {"w01_spk_0": {"locals": ["w01_spk_0", "w02_spk_1"]}}
    keys = tn.final_keys(cues, "model_hint", None, hour)
    assert keys == ["w01_spk_0", "w01_spk_1", "w02_spk_0", "w01_spk_0"]


def test_window_keys_are_the_locals():
    cues = tn.build_cues(TRANSCRIPT)
    assert tn.final_keys(cues, "window", {}, {}) == [c["speaker_id"] for c in cues]


def test_numbers_follow_first_heard_and_a_join_leaves_a_gap():
    cues = tn.build_cues(TRANSCRIPT)
    keys = tn.final_keys(cues, "window", {}, {})
    state, reset = tn.number(cues, keys, None, [], mode="window", hour_speakers={})
    assert reset is False
    assert state["numbers"] == {"w01_spk_0": 1, "w01_spk_1": 2, "w02_spk_0": 3, "w02_spk_1": 4}
    # A later run joins w02_spk_1 into w01_spk_0: its number becomes a gap; no other shifts.
    hour = {"w01_spk_0": {"locals": ["w01_spk_0", "w02_spk_1"]}}
    keys = tn.final_keys(cues, "model_hint", None, hour)
    again, _ = tn.number(cues, keys, {**state, "mode": "model_hint"}, [], mode="model_hint",
                         hour_speakers=hour)  # fmt: skip
    assert again["numbers"]["w01_spk_0"] == 1 and again["numbers"]["w02_spk_0"] == 3
    assert again["next"] == 5


def test_a_lost_numbering_is_reseeded_from_the_lane():
    cues = tn.build_cues(TRANSCRIPT)
    keys = tn.final_keys(cues, "window", {}, {})
    existing = tn.existing_rows(
        [_lane_row(0, 4000, speaker="H7"), _lane_row(4000, 8000, speaker="H9")]
    )
    state, reset = tn.number(cues, keys, None, existing, mode="window", hour_speakers={})
    assert reset is False
    assert state["numbers"]["w01_spk_0"] == 7 and state["numbers"]["w01_spk_1"] == 9
    assert state["numbers"]["w02_spk_0"] == 10


def test_a_mode_change_resets_the_numbering():
    cues = tn.build_cues(TRANSCRIPT)
    keys = tn.final_keys(cues, "window", {}, {})
    old = {"schema": tn.TURNS_SCHEMA, "mode": "model_hint", "numbers": {"x": 5}, "next": 6}
    state, reset = tn.number(cues, keys, old, [], mode="window", hour_speakers={})
    assert reset is True and state["numbers"]["w01_spk_0"] == 1


@pytest.mark.parametrize(
    ("record", "tag", "cluster", "persons", "expected"),
    [
        ({"name": "Ann", "name_source": "confirmed", "entity_id": "p-1"}, None, None, {},
         {"nameSource": "human", "personId": "p-1"}),
        ({"name": "Ann", "name_source": "own_turn"}, None, None, {},
         {"nameSource": "name_card", "speakerName": "Ann"}),
        ({"name": "Ann", "name_source": "own_turn"}, {"entity_id": "p-1", "via": "card"}, None, {},
         {"nameSource": "name_card", "personId": "p-1"}),
        ({}, None, "p-2", {}, {"nameSource": "voice_match", "personId": "p-2"}),
        ({}, {"entity_id": "p-3", "via": "voice_match"}, None, {},
         {"nameSource": "voice_match", "personId": "p-3"}),
        ({"name": "Sam", "name_source": "transcript"}, {"entity_id": "p-3", "via": "voice_match"},
         "p-2", {}, {"nameSource": "transcript_inference", "speakerName": "Sam"}),
        ({"name": "Sam", "name_source": "transcript"}, None, None, {},
         {"nameSource": "transcript_inference", "speakerName": "Sam"}),
        ({"name": "Ann", "name_source": "own_turn", "entity_id": "p-1"}, None, None,
         {"p-1": {"status": "erased"}}, {}),
        ({"name": "Ann", "name_source": "confirmed", "entity_id": "p-1"}, None, None,
         {"p-1": {"status": "active", "resolvedId": "p-9"}},
         {"nameSource": "human", "personId": "p-9"}),
        ({}, None, None, {}, {}),
    ],
)  # fmt: skip
def test_name_precedence(record, tag, cluster, persons, expected):
    assert tn.precedence([record], tag, cluster, persons) == expected


def test_an_absorbed_record_fills_only_what_the_survivor_lacks():
    survivor = {"locals": ["w01_spk_0"]}
    absorbed = {"name": "Ann", "name_source": "own_turn", "locals": ["w02_spk_0"]}
    hour = {"H1": survivor, "H4": absorbed}
    groups = tn.absorbed_records(hour, {"w01_spk_0": "H1", "w02_spk_0": "H1"}, "voiceprint")
    assert groups == {"H1": ["H4"]}
    records = tn.records_for("H1", hour, groups)
    assert tn.precedence(records, None, None, {}) == {
        "nameSource": "name_card",
        "speakerName": "Ann",
    }


def _desired(cues, keys, existing=(), head=100_000, names=None, gids=None, assignment=None):
    speaker_of = {k: (k if k.startswith("H") else "H1") for k in keys if k}
    return tn.desired_rows(cues, keys, list(existing), head_ms=head, speaker_of=speaker_of,
                           names=names or {}, global_ids=gids or {}, assignment_id=assignment)  # fmt: skip


def test_consecutive_cues_of_one_speaker_are_one_turn_and_carry_names_and_ids():
    cues = tn.build_cues(TRANSCRIPT)
    keys = ["H1", "H2", "H2", "H1"]
    rows = _desired(cues, keys, names={"H2": {"speakerName": "Sam", "nameSource": "transcript_inference"}},
                    gids={"H1": "vs_4"}, assignment="a" * 16)  # fmt: skip
    assert [(r["start_ms"], r["end_ms"], r["speaker"]) for r in rows] == [
        (0, 4000, "H1"), (4000, 64_000, "H2"), (64_000, 68_000, "H1")
    ]  # fmt: skip
    assert rows[1]["label"] == "Thanks for having me. Let us begin."
    assert rows[1]["confidence"] == 0.75 and rows[1]["speakerName"] == "Sam"
    assert rows[0]["globalSpeakerId"] == "vs_4" and rows[0]["speakerAssignmentId"] == "a" * 16


def test_cues_older_than_a_reset_keep_their_existing_rows():
    cues = tn.build_cues(TRANSCRIPT)
    old = tn.existing_rows([_lane_row(4000, 8000, speaker="H3", label="Thanks for having me.")])
    rows = _desired(cues, ["H1", None, "H1", "H1"], existing=old)
    assert rows[1]["speaker"] == "H3" and rows[1]["start_ms"] == 4000


def test_no_window_scoped_label_ever_reaches_a_row():
    cues = tn.build_cues(TRANSCRIPT)
    rows = _desired(cues, tn.final_keys(cues, "voiceprint", {"w01_spk_0": "H1"}, {}))
    assert all(not str(r["speaker"]).startswith("w") for r in rows)


def test_notes_carry_over_on_the_same_bounds_and_speaker():
    cues = tn.build_cues(TRANSCRIPT[:1])
    old = tn.existing_rows([_lane_row(0, 4000, speaker="H1", label="x", notes="checked")])
    assert _desired(cues, ["H1"], existing=old)[0]["notes"] == "checked"


def _turn(start, end, speaker="H1", **extra):
    return {"start_ms": start, "end_ms": end, "speaker": speaker, "label": "t", **extra}


def test_no_difference_skips():
    rows = [_turn(0, 10), _turn(10, 20, "H2")]
    assert tn.diff_slice(rows, [dict(r) for r in rows]) == ("skip", {"reason": "no_change"})


def test_a_rename_rewrites_from_the_speakers_first_changed_turn():
    existing = [_turn(0, 10), _turn(10, 20, "H2"), _turn(20, 30)]
    desired = [_turn(0, 10), _turn(10, 20, "H2", speakerName="Sam"), _turn(20, 30)]
    route, result = tn.diff_slice(desired, existing)
    assert route == "write" and result["from_ms"] == 10 and result["to_ms"] == 30
    assert [r["start_ms"] for r in result["items"]] == [10, 20]


def test_a_merge_rewrites_from_the_merged_speakers_first_turn():
    existing = [_turn(0, 10), _turn(10, 20, "H2"), _turn(20, 30, "H3")]
    desired = [_turn(0, 10), _turn(10, 20, "H2"), _turn(20, 30, "H2")]
    _route, result = tn.diff_slice(desired, existing)
    assert result["from_ms"] == 20


def test_a_removal_only_widens_back_to_the_previous_desired_row():
    existing = [_turn(0, 10), _turn(10, 20, "H2")]
    desired = [_turn(0, 10)]
    route, result = tn.diff_slice(desired, existing)
    assert route == "write" and result["from_ms"] == 0 and len(result["items"]) == 1


def test_no_desired_rows_is_never_a_lane_removal():
    assert tn.diff_slice([], [_turn(0, 10)]) == ("skip", {"reason": "no_rows"})


def test_an_oversized_slice_narrows_forward():
    desired = [_turn(i * 10, i * 10 + 10, speakerName="x") for i in range(1200)]
    existing = [_turn(i * 10, i * 10 + 10) for i in range(1200)]
    _route, result = tn.diff_slice(desired, existing)
    assert len(result["items"]) == tn.MAX_SLICE_ROWS and result["narrowed"] is True
    assert result["from_ms"] == 2000


def test_a_lane_item_never_carries_a_name_beside_a_person():
    item = tn.lane_item(_turn(0, 1500, personId="p-1", speakerName="Ann", nameSource="name_card"))
    assert item["personId"] == "p-1" and "speakerName" not in item
    assert item["timeRange"] == {"start_time": {"value": 0.0, "rate": 1},
                                 "duration": {"value": 1.5, "rate": 1}}  # fmt: skip


def test_the_names_only_pass_keeps_every_row_but_its_names():
    existing = [
        _turn(0, 10, "H1", speakerName="Old", nameSource="name_card", globalSpeakerId="vs_1")
    ]
    rows = tn.names_only(existing, key_of={"H1": "H1"}, names={"H1": {}})
    assert rows == [_turn(0, 10, "H1", globalSpeakerId="vs_1")]


# ---------------------------------------------------------------- the step


class Resp:
    def __init__(self, status: int, body: Any = None) -> None:
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = ""

    def json(self) -> Any:
        return self._body


class FakeHttp:
    def __init__(self, labels: Resp | None = None) -> None:
        self.labels = labels or Resp(
            200, {"data": {"voiceMatching": False, "speakers": {}, "persons": {}}}
        )
        self.calls: list[tuple[str, str, Any]] = []

    def get(self, url: str, params: dict[str, str] | None = None, **_: Any) -> Resp:
        self.calls.append(("GET", url, params))
        assert url == f"{BASE}/entities/voices/labels", url
        return self.labels

    def post(self, url: str, json: dict[str, Any] | None = None, **_: Any) -> Resp:  # noqa: A002
        self.calls.append(("POST", url, json))
        assert url == f"{BASE}/entities/voices/bind", url
        return Resp(200, {"data": {}})


class FakeAssets:
    def __init__(self, transcript: list[dict], turns: list[dict]) -> None:
        self.lanes = {"audio.transcript": transcript, "audio.speaker-turns": turns}
        self.reads: list[tuple[str, str, Any, Any]] = []

    def list_segments(self, asset_id: str, namespace: str, *, from_ms=None, to_ms=None, **_):
        self.reads.append((asset_id, namespace, from_ms, to_ms))
        return list(self.lanes[namespace])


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


class FakeState:
    def __init__(self, hour: dict[str, Any]) -> None:
        self.rows: dict[Any, Any] = {("pipeline", "hour"): (hour, 1)}

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self.rows, "pipeline")

    def step(self, group: str | None = None) -> FakeScope:
        return FakeScope(self.rows, "step")


@pytest.fixture(autouse=True)
def _base(monkeypatch):
    monkeypatch.setattr(h, "get_base_url", lambda: BASE)


def _ctx(http, state, assets, **config) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="assign-hour-speakers",
        instance_id="n_turns",
        version="1.3.0",
        config={"step": "turns", "hourAssetId": HOUR, **config},
        logger=logging.getLogger("assign-hour-speakers-turns-test"),
        state=state,
        http=http,
    )
    ctx.assets = assets
    ctx.node_run_id = "run-9"
    return ctx


def _run(ctx: NodeContext):
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, MANIFEST, handle=out.routing_key)
    return out


def test_model_hint_writes_numbered_turns_by_range():
    hour = {"speakers": {"w01_spk_1": {"name": "Sam", "name_source": "transcript",
                                       "locals": ["w01_spk_1", "w02_spk_1"]}}, "voice": {}}  # fmt: skip
    assets = FakeAssets(TRANSCRIPT, [])
    state = FakeState(hour)
    out = _run(_ctx(FakeHttp(), state, assets, mode="model_hint", voicePersistence="off",
                    speakerMap={}, headMs=120_000))  # fmt: skip
    assert out.routing_key == "write"
    assert [i["speaker"] for i in out.data["items"]] == ["H1", "H2", "H3", "H2"]
    assert out.data["items"][1]["speakerName"] == "Sam"
    assert out.data["items"][1]["nameSource"] == "transcript_inference"
    assert out.data["slice_start_seconds"] == 0.0 and out.data["slice_end_seconds"] == 68.0
    assert state.rows[("step", "turns")][0]["mode"] == "model_hint"
    # Every lane read is ranged, and audio.transcript is only read.
    assert {r[2:] for r in assets.reads} == {(0, 120_000)}


def test_window_mode_writes_rows_too():
    out = _run(_ctx(FakeHttp(), FakeState({"speakers": {}, "voice": {}}), FakeAssets(TRANSCRIPT, []),
                    mode="window", voicePersistence="off", speakerMap={}, headMs=120_000))  # fmt: skip
    assert out.routing_key == "write" and len(out.data["items"]) == 4


def test_an_unchanged_lane_skips():
    assets = FakeAssets(TRANSCRIPT, [])
    state = FakeState({"speakers": {}, "voice": {}})
    first = _run(_ctx(FakeHttp(), state, assets, mode="window", voicePersistence="off",
                      speakerMap={}, headMs=120_000))  # fmt: skip
    assets.lanes["audio.speaker-turns"] = [
        {"timeRange": i["timeRange"], "payload": {k: v for k, v in i.items() if k != "timeRange"}}
        for i in first.data["items"]
    ]
    again = _run(_ctx(FakeHttp(), state, assets, mode="window", voicePersistence="off",
                      speakerMap={}, headMs=120_000))  # fmt: skip
    assert again.routing_key == "skip" and again.data["reason"] == "no_change"


def test_shadow_skips_before_reading_anything():
    assets = FakeAssets(TRANSCRIPT, [])
    out = _run(_ctx(FakeHttp(), FakeState({}), assets, shadow=True, headMs=1))
    assert out.routing_key == "skip" and out.data["reason"] == "shadow" and assets.reads == []


def test_a_stall_close_with_no_head_uses_classifys_head_and_reads_ranged():
    assets = FakeAssets(TRANSCRIPT, [_lane_row(0, 4000, speaker="H1", label="Good evening.")])
    state = FakeState({"speakers": {"H1": {"name": "Ann", "name_source": "own_turn"}}, "voice": {}})
    state.rows[("step", "turns")] = ({"schema": tn.TURNS_SCHEMA, "mode": "voiceprint",
                                      "numbers": {}, "next": 1}, 1)  # fmt: skip
    out = _run(_ctx(FakeHttp(), state, assets, mode=None, speakerMap=None, headMs=None,
                    closeHeadMs=90_000))  # fmt: skip
    assert out.routing_key == "write"
    assert out.data["items"][0]["speakerName"] == "Ann"
    assert all(r[2:] == (0, 90_000) for r in assets.reads)
    assert all(r[1] == "audio.speaker-turns" for r in assets.reads)


def test_no_head_anywhere_is_no_range():
    out = _run(_ctx(FakeHttp(), FakeState({"speakers": {}}), FakeAssets([], []), speakerMap=None))
    assert out.data["reason"] == "no_range"


def test_the_close_route_with_no_recorded_mode_skips():
    out = _run(_ctx(FakeHttp(), FakeState({"hour_end_ms": 3_600_000}), FakeAssets([], []),
                    speakerMap=None))  # fmt: skip
    assert out.data["reason"] == "no_speaker_map"


def test_a_failed_entity_check_writes_nothing():
    hour = {"speakers": {"H1": {"name": "Ann", "name_source": "own_turn", "entity_id": "p-1"}}}
    out = _run(_ctx(FakeHttp(Resp(503)), FakeState(hour), FakeAssets(TRANSCRIPT, []),
                    mode="voiceprint", voicePersistence="hour_only",
                    speakerMap={"w01_spk_0": "H1"}, headMs=120_000))  # fmt: skip
    assert out.routing_key == "skip" and out.data["reason"] == "entity_check_degraded"


def test_an_erased_person_is_not_written_back_by_name():
    hour = {"speakers": {"H1": {"name": "Ann", "name_source": "own_turn", "entity_id": "p-1"}}}
    labels = Resp(200, {"data": {"voiceMatching": False, "speakers": {},
                                 "persons": {"p-1": {"status": "erased"}}}})  # fmt: skip
    out = _run(_ctx(FakeHttp(labels), FakeState(hour), FakeAssets(TRANSCRIPT, []),
                    mode="voiceprint", voicePersistence="hour_only",
                    speakerMap={"w01_spk_0": "H1", "w02_spk_0": "H1"}, headMs=120_000))  # fmt: skip
    row = out.data["items"][0]
    assert "personId" not in row and "speakerName" not in row and "nameSource" not in row


def test_persistent_binds_card_persons_and_names_by_the_cluster():
    hour = {
        "speakers": {"H1": {"name": "Ann", "name_source": "own_turn", "entity_id": "p-1"}},
        "voice": {"tags": {}},
    }
    assignment = "b" * 16
    labels = Resp(200, {"data": {
        "voiceMatching": True,
        "speakers": {f"{assignment}/H1": {"status": "active", "globalSpeakerId": "vs_3",
                                          "number": 3, "personId": "p-1"}},
        "persons": {"p-1": {"status": "active", "name": "Ann", "resolvedId": "p-1"}},
    }})  # fmt: skip
    http = FakeHttp(labels)
    out = _run(_ctx(http, FakeState(hour), FakeAssets(TRANSCRIPT, []), mode="voiceprint",
                    voicePersistence="persistent", speakerMap={"w01_spk_0": "H1", "w02_spk_0": "H1"},
                    globalSpeakers={"H1": {"globalSpeakerId": "vs_3", "number": 3, "personId": None}},
                    assignmentId=assignment, headMs=120_000))  # fmt: skip
    posts = [c for c in http.calls if c[0] == "POST"]
    assert posts[0][2]["bindings"] == [{"hourSpeakerId": "H1", "personId": "p-1", "via": "card"}]
    assert posts[0][2]["authorization"] == {"policyRef": "live-hour-interviews", "runId": "run-9"}
    first = out.data["items"][0]
    assert first["personId"] == "p-1" and first["nameSource"] == "name_card"
    assert first["globalSpeakerId"] == "vs_3" and first["speakerAssignmentId"] == assignment
    assert "speakerName" not in first


def test_the_face_name_sources_are_in_the_vocabulary():
    """1.2.0 (person-faces): the two face sources map to themselves."""
    assert tn._NAME_SOURCES["face_match"] == "face_match"
    assert tn._NAME_SOURCES["voice_face_match"] == "voice_face_match"


# ---------------------------------------------------------------- the hour's decision


@pytest.mark.parametrize(
    ("decided", "persons", "expected"),
    [
        ({"name_source": "face_match", "person_id": "p-f", "row": 5}, {},
         {"nameSource": "face_match", "personId": "p-f"}),
        ({"name_source": "voice_face_match", "person_id": "p-v", "row": 3}, {},
         {"nameSource": "voice_face_match", "personId": "p-v"}),
        ({"name_source": "name_card", "name": "New Guest", "row": 2}, {},
         {"nameSource": "name_card", "speakerName": "New Guest"}),
        ({"name_source": "transcript_inference", "name": "Sam", "row": 7}, {},
         {"nameSource": "transcript_inference", "speakerName": "Sam"}),
        ({"name_source": "face_match", "person_id": "p-f", "row": 5},
         {"p-f": {"status": "erased"}}, {}),
        ({"name_source": "voice_match", "person_id": "p-v", "row": 4},
         {"p-v": {"status": "active", "resolvedId": "p-9"}},
         {"nameSource": "voice_match", "personId": "p-9"}),
        ({"name_source": "face_match", "row": 5}, {}, {}),
    ],
)  # fmt: skip
def test_the_hour_decision_names_the_row(decided, persons, expected):
    # The decision wins over what the 1.1.0 rules would read from the record and the tag.
    record = {"name": "Card Name", "name_source": "own_turn", "entity_id": "p-card",
              "decided": decided}  # fmt: skip
    tag = {"entity_id": "p-tag", "via": "voice_match"}
    assert tn.precedence([record], tag, "p-cluster", persons) == expected


def test_an_hour_without_a_decision_keeps_the_old_rules():
    record = {"name": "Ann", "name_source": "own_turn", "entity_id": "p-1"}
    assert tn.precedence([record], None, None, {}) == {"nameSource": "name_card", "personId": "p-1"}
