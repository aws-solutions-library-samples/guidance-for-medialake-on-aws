"""validate-hour: the diff, the whole-hour reference call, and report-only behaviour."""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any

import compare as c
import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import NO_CHANGE, StateDocument
from node_middleware import NodeContext, NodeInput, NodePermanentError

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")
HOUR = "hour-1"
MODEL = {"kind": "providerModel", "providerId": "bedrock", "providerModelId": "m"}
PROMPT = {"promptId": "prm-dialogue", "alias": "latest"}


# ---------------------------------------------------------------------------- compare


def _span(key: str, start: int, end: int, *speakers: str) -> c.Span:
    return c.Span(key, start, end, frozenset(speakers))


def test_matching_interviews_within_the_tolerances_pass():
    diff = c.compare(
        [_span("a", 0, 300_000, "s1", "s2"), _span("b", 400_000, 700_000)],
        [_span("x", 10_000, 300_000, "s1", "s2"), _span("y", 400_000, 690_000)],
    )
    assert diff["matched_count"] == 2 and diff["count_delta"] == 0
    assert diff["max_start_offset_ms"] == 10_000
    assert diff["matched"][0]["participants_jaccard"] == 1.0
    assert diff["within_tolerance"] is True


def test_a_late_start_or_a_low_iou_fails_its_check():
    diff = c.compare([_span("a", 60_000, 300_000)], [_span("x", 0, 300_000)])
    assert diff["checks"] == {"count": True, "iou": False, "starts": False}
    assert diff["within_tolerance"] is False


def test_two_interviews_too_many_fail_the_count():
    diff = c.compare(
        [_span("a", 0, 100_000), _span("b", 200_000, 300_000), _span("c", 400_000, 500_000)],
        [_span("x", 0, 100_000)],
    )
    assert diff["count_delta"] == 2 and diff["checks"]["count"] is False
    assert [u["key"] for u in diff["unmatched_incremental"]] == ["b", "c"]


def test_matching_is_one_to_one_by_largest_overlap():
    diff = c.compare([_span("a", 0, 200_000)], [_span("x", 0, 90_000), _span("y", 90_000, 200_000)])
    assert [(m["incremental"], m["reference"]) for m in diff["matched"]] == [("a", "y")]


def test_back_to_back_interviews_fuse_and_a_gap_keeps_them_apart():
    spans = [_span("x", 0, 90_000, "s1"), _span("y", 91_000, 200_000, "s2"),
             _span("z", 210_000, 300_000)]  # fmt: skip
    fused = c.fuse(spans, 2000)
    assert [(s.key, s.start_ms, s.end_ms) for s in fused] == [
        ("x+y", 0, 200_000),
        ("z", 210_000, 300_000),
    ]
    assert fused[0].speakers == frozenset({"s1", "s2"})
    assert [s.key for s in c.fuse(spans, 0)] == ["x", "y", "z"]


def test_the_same_interview_across_an_ad_break_is_one_and_a_new_guest_is_not():
    """McKnight resumed after a break is one interview; Dudley then Judge
    (the same host, a different guest) stay two."""
    resumed = [_span("a", 0, 300_000, "H1", "H2"), _span("b", 420_000, 700_000, "H1", "H2")]
    assert [(s.start_ms, s.end_ms) for s in c.fuse(resumed, 2000, 300_000)] == [(0, 700_000)]
    new_guest = [_span("a", 0, 300_000, "H1", "H2"), _span("b", 360_000, 600_000, "H1", "H3")]
    assert len(c.fuse(new_guest, 2000, 300_000)) == 2
    too_far = [_span("a", 0, 300_000, "H1", "H2"), _span("b", 700_000, 900_000, "H1", "H2")]
    assert len(c.fuse(too_far, 2000, 300_000)) == 2
    assert len(c.fuse(resumed, 2000, 0)) == 2


def test_the_reference_is_aligned_to_the_live_guest_changes_and_joined_breaks():
    """The reference merged Dudley and Judge into one and split McKnight at the break; on
    granularity it is two and one."""
    live = [
        _span("dudley", 89_000, 400_000, "H3", "H5"),
        _span("judge", 401_000, 728_000, "H3", "H6"),
        _span("mcknight", 1_000_000, 2_000_000, "H1", "H2"),
    ]
    reference = [
        _span("r0", 90_000, 727_000, "w02_spk_0", "w02_spk_1"),
        _span("r1", 1_000_000, 1_400_000, "w17_spk_0"),
        _span("r2", 1_520_000, 2_000_000, "w26_spk_1"),
    ]
    aligned = c.align_to_d14(reference, live, 300_000, [(1_400_000, 1_520_000)])
    assert [(s.start_ms, s.end_ms) for s in aligned] == [
        (90_000, 400_500),
        (400_500, 727_000),
        (1_000_000, 2_000_000),
    ]
    assert c.align_to_d14(reference, live, 0) == reference
    # Without a live break in the gap, two reference interviews stay two.
    no_break = c.align_to_d14(reference, live, 300_000, [])
    assert len([s for s in no_break if s.start_ms >= 1_000_000]) == 2


def test_lane_part_rows_are_one_interview_and_an_ad_break_row_is_none():
    def row(start, end, **payload):
        return {
            "timeRange": {
                "start_time": {"value": start, "rate": 1},
                "duration": {"value": end - start, "rate": 1},
            },
            **payload,
        }

    rows = [
        row(0, 300, interviewEntityId="e1", part=1),
        row(300, 420, kind="ad_break", label="Ad break"),
        row(420, 700, interviewEntityId="e1", part=2),
        row(800, 900, interviewEntityId="e2"),
    ]
    spans = c.lane_interviews(rows)
    assert [(s.start_ms, s.end_ms) for s in spans] == [(0, 700_000), (800_000, 900_000)]


def test_the_medoid_is_the_sample_that_agrees_most_with_the_others():
    one = [_span("a", 0, 100_000)]
    other = [_span("a", 0, 50_000), _span("b", 300_000, 400_000)]
    best, scores = c.medoid([other, one, one])
    assert best == 1 and scores[1] == scores[2] > scores[0]


def test_state_partition_and_lane_interviews_are_read():
    hour = {"segments": [
        {"seq": 1, "kind": "interview", "start_ms": 0, "end_ms": 60_000,
         "participants": [{"speaker_id": "w01_spk_0"}]},
        {"seq": 2, "kind": "monologue", "start_ms": 60_000, "end_ms": 90_000},
    ]}  # fmt: skip
    assert [s.key for s in c.state_interviews(hour)] == ["seq:1"]
    segments = [{"kind": "interview", "start_time": "00:00:01.000", "end_time": "00:01:00.000"}]
    assert [(s.start_ms, s.end_ms) for s in c.partition_interviews(segments)] == [(1000, 60_000)]
    rows = [{"timeRange": {"start_time": {"value": 5, "rate": 1}, "duration": {"value": 55, "rate": 1}},
             "payload": {}}]  # fmt: skip
    assert [(s.start_ms, s.end_ms) for s in c.lane_interviews(rows)] == [(5000, 60_000)]


# ---------------------------------------------------------------------------- fakes


class FakeScope:
    def __init__(self, store: FakeStore) -> None:
        self._store = store

    def get(self, name: str) -> StateDocument | None:
        row = self._store.rows.get(name)
        return None if row is None else StateDocument(name=name, value=row[0], revision=row[1])

    def update(self, name: str, fn: Any) -> StateDocument | None:
        current = self.get(name)
        outcome = fn(None if current is None else json.loads(json.dumps(current.value)))
        if outcome is NO_CHANGE:
            return current
        revision = (current.revision if current else 0) + 1
        self._store.rows[name] = (outcome, revision)
        return StateDocument(name=name, value=outcome, revision=revision)


class FakeStore:
    def __init__(self, hour: dict[str, Any] | None) -> None:
        self.rows: dict[str, tuple[dict[str, Any], int]] = {}
        if hour is not None:
            self.rows["hour"] = (hour, 5)

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self)


def _row(start_ms: int, end_ms: int, speaker: str, run: str) -> dict[str, Any]:
    return {
        "timeRange": {
            "start_time": {"value": start_ms / 1000, "rate": 1},
            "duration": {"value": (end_ms - start_ms) / 1000, "rate": 1},
        },
        "payload": {"label": "words", "speaker": speaker},
        "createdByRunId": run,
    }


ROWS = [_row(0, 60_000, "spk_0", "r1"), _row(60_000, 120_000, "spk_1", "r2")]


class FakeAssets:
    """``lanes`` are the rows; a lane with rows has one committed version unless
    ``histories`` gives, per lane, the history each successive check reads (the last
    one repeats)."""

    def __init__(
        self,
        lanes: dict[str, list[dict[str, Any]]],
        histories: dict[str, list[list[dict[str, Any]]]] | None = None,
    ) -> None:
        self.lanes = lanes
        self.histories = histories or {}
        self.reads: list[tuple[str, int, int]] = []
        self.history_reads = 0

    def list_segment_versions(self, asset_id: str, namespace: str, *, appends: bool = False):
        if appends:
            return []
        self.history_reads += 1
        if namespace in self.histories:
            queue = self.histories[namespace]
            return queue.pop(0) if len(queue) > 1 else list(queue[0])
        if self.lanes.get(namespace):
            return [{"version": 1, "kind": "replace", "outcome": "production"}]
        return []

    def list_segments(self, asset_id: str, namespace: str, *, from_ms=None, to_ms=None, **_kw):
        self.reads.append((namespace, from_ms, to_ms))
        return list(self.lanes.get(namespace, []))


def _answer(*segments: dict[str, Any]) -> str:
    return json.dumps({"segments": list(segments)})


GOOD = _answer(
    {"kind": "interview", "start_time": "00:00:00.000", "end_time": "00:02:00.000",
     "participants": [{"speaker_id": "w01_spk_0"}, {"speaker_id": "w02_spk_1"}]},
)  # fmt: skip
PLACEHOLDER = _answer({"kind": "interview", "start_time": "x", "end_time": "x"})


class FakeModels:
    def __init__(self, answers: list[str], status: str = "completed") -> None:
        self.answers = list(answers)
        self.status = status
        self.invocations: list[dict[str, Any]] = []

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.invocations.append(kwargs)
        return {"jobId": f"job-{len(self.invocations)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        n = int(job_id.split("-")[1])
        if self.status != "completed":
            return {"jobId": job_id, "status": self.status, "error": {"code": "X"}}
        # A call past the scripted answers gets the last one again.
        answer = self.answers[min(n, len(self.answers)) - 1]
        body = {"output": {"messages": [{"content": answer}]}}
        return {"jobId": job_id, "status": "completed", "result": body}


def _hour(**fields: Any) -> dict[str, Any]:
    base = {
        "hour_asset_id": HOUR,
        "source_asset_id": "source-1",
        "status": "final",
        "hour_end_ms": 120_000,
        "segments": [
            {"seq": 1, "kind": "interview", "start_ms": 0, "end_ms": 120_000, "status": "settled",
             "participants": [{"speaker_id": "w01_spk_0"}, {"speaker_id": "w02_spk_1"}]},
        ],
        "outbox": {"seq": 1, "pending": [], "failed": [{"id": "a1", "kind": "upsert_interview",
                                                        "attempts": 3, "last_error": "400 X"}]},
        "shadow": {"reference_diff": None},
    }  # fmt: skip
    base.update(fields)
    return base


def _ctx(store: FakeStore, assets: FakeAssets, models: FakeModels | None, **config: Any):
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="validate-hour",
        instance_id="n_validate",
        version="1.1.0",
        config={"prompt": dict(PROMPT), "model": dict(MODEL), **config},
        models=models,
        logger=logging.getLogger("validate-hour-test"),
        state=store,
    )
    ctx.assets = assets
    saved: dict[str, Any] = {}

    def save_artifact(name: str, body: bytes, content_type: str) -> str:
        saved[name] = json.loads(body)
        return f"s3://data/{name}"

    ctx.save_artifact = save_artifact  # type: ignore[method-assign]
    ctx.saved = saved  # type: ignore[attr-defined]
    return ctx


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """A fake clock: sleeping moves it on, nothing waits."""
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(h, "_sleep", sleep)
    monkeypatch.setattr(h, "_monotonic", lambda: now[0])
    return now


def _run(ctx: NodeContext):
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, MANIFEST)
    return out


# ---------------------------------------------------------------------------- handler


def test_a_matching_reference_is_reported_within_tolerance_and_stored_on_the_hour():
    store = FakeStore(_hour())
    models = FakeModels([GOOD])
    ctx = _ctx(store, FakeAssets({"audio.transcript": ROWS}), models)
    out = _run(ctx)
    assert out.data["reference_status"] == "ok" and out.data["within_tolerance"] is True
    assert out.data["disagreement"] is False and out.data["dead_lettered_count"] == 1
    sent = json.loads(models.invocations[0]["prompt"]["slots"]["transcript"])
    assert [cue["id"] for cue in sent] == [0, 1]
    assert [cue["speaker_id"] for cue in sent] == ["w01_spk_0", "w02_spk_1"]
    assert models.invocations[0]["input"] == {"maxTokens": 40000, "reasoning": {"effort": "low"}}
    stored = store.rows["hour"][0]["shadow"]["reference_diff"]
    assert stored["within_tolerance"] is True and stored["report_uri"] == out.data["report_uri"]
    report = ctx.saved["validate-hour.json"]
    assert report["diff"]["matched_count"] == 1
    assert report["dead_lettered"] == [
        {"id": "a1", "kind": "upsert_interview", "attempts": 3, "last_error": "400 X"}
    ]


def test_a_placeholder_reference_is_retried_at_the_retry_effort():
    models = FakeModels([PLACEHOLDER, GOOD])
    ctx = _ctx(FakeStore(_hour()), FakeAssets({"audio.transcript": ROWS}), models,
               referenceSamples=1)  # fmt: skip
    out = _run(ctx)
    assert out.data["reference_attempts"] == 2
    assert out.data["attempt_efforts"] == ["low", "high"]
    assert models.invocations[1]["input"]["reasoning"] == {"effort": "high"}


def test_the_reference_is_the_medoid_of_the_samples_and_their_noise_is_reported():
    stray = _answer(
        {"kind": "interview", "start_time": "00:00:00.000", "end_time": "00:00:40.000"},
        {"kind": "interview", "start_time": "00:01:10.000", "end_time": "00:02:00.000"},
    )  # fmt: skip
    split = _answer(
        {"kind": "interview", "start_time": "00:00:00.000", "end_time": "00:01:00.000"},
        {"kind": "interview", "start_time": "00:01:00.500", "end_time": "00:02:00.000"},
    )  # fmt: skip
    models = FakeModels([stray, PLACEHOLDER, GOOD, split])
    ctx = _ctx(FakeStore(_hour()), FakeAssets({"audio.transcript": ROWS}), models)
    out = _run(ctx)
    assert out.data["attempt_efforts"] == ["low", "low", "low", "high"]
    assert out.data["reference_samples"] == 3 and out.data["within_tolerance"] is True
    consensus = ctx.saved["validate-hour.json"]["reference"]["consensus"]
    assert consensus["sample_interviews"] == [2, 1, 1] and consensus["medoid"] == 1
    assert consensus["self_agreement"] == {"pairs": 3, "within_tolerance": 1}
    unfused = ctx.saved["validate-hour.json"]["diff_unfused"]
    assert unfused["reference_interviews"] == 1 and out.data["within_tolerance_unfused"] is True


def test_a_placeholder_after_every_retry_is_reported_degenerate_not_failed():
    models = FakeModels([PLACEHOLDER] * 3)
    out = _run(_ctx(FakeStore(_hour()), FakeAssets({"audio.transcript": ROWS}), models))
    assert out.data["reference_status"] == "degenerate"
    assert out.data["within_tolerance"] is None and out.data["disagreement"] is False


def test_a_failed_reference_job_is_reported_unavailable():
    models = FakeModels([GOOD], status="failed")
    out = _run(_ctx(FakeStore(_hour()), FakeAssets({"audio.transcript": ROWS}), models))
    assert out.data["reference_status"] == "unavailable"


def test_a_disagreement_emits_the_metric(capsys):
    late = _answer(
        {"kind": "interview", "start_time": "00:01:00.000", "end_time": "00:02:00.000",
         "participants": []},
        {"kind": "interview", "start_time": "00:00:00.000", "end_time": "00:00:25.000",
         "participants": []},
        {"kind": "interview", "start_time": "00:00:30.000", "end_time": "00:00:55.000",
         "participants": []},
    )  # fmt: skip
    out = _run(_ctx(FakeStore(_hour()), FakeAssets({"audio.transcript": ROWS}), FakeModels([late])))
    assert out.data["disagreement"] is True
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x]
    assert any(doc.get("LiveHourValidationDisagreement") == 1 for doc in lines)


def test_the_lane_reference_reads_the_hour_pipelines_interviews():
    lane = [{"timeRange": {"start_time": {"value": 0, "rate": 1},
                           "duration": {"value": 120, "rate": 1}}, "payload": {}}]  # fmt: skip
    assets = FakeAssets({"editorial.interviews": lane})
    out = _run(_ctx(FakeStore(_hour()), assets, None, reference="lane"))
    assert out.data["reference_status"] == "ok" and out.data["reference_attempts"] == 0
    assert assets.reads == [("editorial.interviews", 0, 120_000)]


def test_the_lane_reference_waits_for_the_hour_pipelines_commit(clock):
    lane = [{"timeRange": {"start_time": {"value": 0, "rate": 1},
                           "duration": {"value": 120, "rate": 1}}, "payload": {}}]  # fmt: skip
    committed = [{"version": 1, "kind": "replace", "outcome": "production"}]
    pending = [{"version": 1, "kind": "replace", "outcome": "pending"}]
    assets = FakeAssets(
        {"editorial.interviews": lane}, {"editorial.interviews": [[], pending, committed]}
    )
    ctx = _ctx(FakeStore(_hour()), assets, None, reference="lane")
    out = _run(ctx)
    assert out.data["reference_status"] == "ok" and out.data["within_tolerance"] is True
    assert assets.history_reads == 3 and clock[0] == 2 * h.LANE_POLL_SECONDS
    assert ctx.saved["validate-hour.json"]["reference"]["lane_checks"] == 3


def test_a_lane_never_committed_within_the_wait_is_unavailable(clock):
    assets = FakeAssets({})
    out = _run(_ctx(FakeStore(_hour()), assets, None, reference="lane", referenceWaitSeconds=60))
    assert out.data["reference_status"] == "unavailable"
    assert clock[0] == 60 and assets.reads == []


def test_no_hour_document_is_permanent():
    with pytest.raises(NodePermanentError, match="no hour document"):
        _run(_ctx(FakeStore(None), FakeAssets({}), FakeModels([])))


def test_the_node_writes_no_entity_or_lane():
    source = (pathlib.Path(h.__file__)).read_text()
    for forbidden in ("update_metadata", "/entities", "put_segments", "boto3"):
        assert forbidden not in source


def test_the_face_checks_read_the_hour_faces_document_and_the_appearances_lane():
    """1.1.0 (person-faces): hour faces, lane coverage, the collection still open."""
    store = FakeStore(_hour())
    store.rows["faces"] = (
        {
            "assignment_id": "0123456789abcdef",
            "collection_id": "ml-dev-ft-hour-0123abcd-hour-1",
            "faces": {"F1": {"frames": [[0, 18_000]]}, "F2": {"frames": [[40_000, 48_000]]}},
            "face_people": {"F1": {"personId": "p-1"}, "F2": {}},
            "speaker_faces": {"H1": {"faceId": "F1"}},
        },
        2,
    )
    lane = [_row(0, 20_000, "", "r1")]
    out = _run(_ctx(store, FakeAssets({"audio.transcript": ROWS, "appearances.people": lane}), FakeModels([GOOD])))
    faces = out.data["faces"]
    assert faces["status"] == "ok" and faces["hour_faces"] == 2 and faces["named_faces"] == 1
    assert faces["on_screen_ms"] == 30_000 and faces["lane_ms"] == 20_000
    assert faces["lane_coverage"] == round(20_000 / 30_000, 4)
    assert faces["collection_open"] is True
    assert store.rows["faces"][1] == 2  # read only


def test_without_a_faces_document_the_face_checks_are_absent():
    out = _run(_ctx(FakeStore(_hour()), FakeAssets({"audio.transcript": ROWS}), FakeModels([GOOD])))
    assert out.data["faces"]["status"] == "absent"
