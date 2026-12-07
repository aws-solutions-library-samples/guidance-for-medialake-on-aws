"""``assign-asset-faces`` end to end with fake services (person-faces)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as node
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest

MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
#: What a skip (faces off or refused mid-run) does not compute: the run stops before them.
SKIP_ABSENT = (
    "mode",
    "registry",
    "face_assignment_id",
    "speaker_assignment_id",
    "speaker_evidence",
    "cooccurrence",
    "proposal_ids",
    "degraded",
    "faces",
    "card_pairs",
    "participants_linked",
    "corroborated",
    "calls",
)

ASSET = "asset-1"


class _Response:
    def __init__(self, status_code: int, body: Any) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> Any:
        return self._body


class FakeEntities:
    def __init__(self, mode: str = "persistent", refuse: str = "") -> None:
        self.mode = mode
        self.refuse = refuse
        self.calls: list[tuple[str, str, Any]] = []

    def get(self, url: str, **_kwargs: Any) -> _Response:
        self.calls.append(("GET", url, None))
        if "/entities/settings/faces" in url:
            return _Response(200, {"data": {"effective": self.mode}})
        if "/relationships" in url:
            return _Response(200, {"data": {"groups": [], "pagination": {}}})
        if "/human-decisions" in url:
            return _Response(200, {"data": {"items": []}})
        if "/faces/labels" in url:
            return _Response(200, {"data": {"faces": {}, "persons": {}}})
        return _Response(404, {})

    def post(self, url: str, json: Any = None, **_kwargs: Any) -> _Response:
        self.calls.append(("POST", url, json))
        if self.refuse and url.endswith(self.refuse):
            return _Response(409, {"error": {"code": "FACES_OFF"}})
        if url.endswith("/entities/faces/clusters/retire"):
            return _Response(200, {"data": {"retiredContributions": 0, "deletedClusters": 0}})
        if url.endswith("/entities/identify"):
            return _Response(200, {"data": {"candidates": []}})
        if url.endswith("/entities/faces/clusters/resolve"):
            return _Response(
                200,
                {
                    "data": {
                        "faces": [
                            {"faceId": f["faceId"], "status": "minted", "globalFaceId": "fc_1", "number": 1}
                            for f in json["faces"]
                            if f.get("resolve")
                        ]
                    }
                },
            )
        return _Response(200, {"data": {}})

    def posted(self, suffix: str) -> list[Any]:
        return [body for method, url, body in self.calls if method == "POST" and url.endswith(suffix)]


@dataclass
class FakeCtx:
    execution_id: str = "exec-1"
    node_run_id: str = "run-1"
    tenant_id: str = "t-1"
    node_id: str = "assign-asset-faces"
    version: str = "1.0.0"
    instance_id: str = "n_assign"
    data_bucket: str = "data"
    config: dict = field(default_factory=dict)
    http: Any = None
    s3: Any = field(default_factory=MagicMock)  # read_artifact is patched; the client is a stand-in
    assets: Any = None
    logger: Any = None


CLUSTERS = [
    {
        "cluster_id": "cl-0000",
        "frame_intervals": [[0, 29]],
        "total_screen_time_ms": 30_000,
        "best_frames": [{"frame_index": i, "box": {"Width": 0.2, "Height": 0.3}, "quality_rank": i + 1} for i in range(3)],
    }
]
FRAMES = [{"frame_index": i, "key": f"f/{i}.jpg", "timestamp_ms": i * 1000} for i in range(30)]
APPEARANCES = [{"timeRange": {}, "payload": {"clusterId": "cl-0000", "nameSource": "none"}}]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_SERVICE_URL", "https://api.example")
    written: dict[str, list] = {}

    def fake_read(_client, reference):
        uri = getattr(reference, "uri", "")
        return {"clusters": CLUSTERS, "frames": FRAMES, "appearances": APPEARANCES}[uri.split("/")[-1]]

    def fake_write(_client, **kwargs):
        written[kwargs["stage"]] = list(kwargs["items"])
        ref = MagicMock()
        ref.to_payload.return_value = {"artifact": {"uri": f"s3://data/{kwargs['stage']}"}}
        return ref

    monkeypatch.setattr(node, "read_artifact", fake_read)
    monkeypatch.setattr(node, "write_artifact", fake_write)
    monkeypatch.setattr(
        node,
        "_publish_crops",
        lambda _ctx, face, *_a, **_k: [
            {"key": f"tenants/t-1/faces/candidates/run-1/{face['cluster_id']}/crop-{i}.jpg", "frameTimeMs": i * 1000, "box": {}}
            for i in range(3)
        ],
    )
    return written


def _ctx(entities: FakeEntities, execution_id: str = "exec-1") -> FakeCtx:
    assets = MagicMock()
    assets.list_segments.return_value = []
    return FakeCtx(
        execution_id=execution_id,
        http=entities,
        assets=assets,
        logger=MagicMock(),
        config={
            "assetId": ASSET,
            "clustersArtifact": "s3://data/clusters",
            "framesArtifact": "s3://data/frames",
            "appearancesArtifact": "s3://data/appearances",
            "transcript": {"segments": []},
        },
    )


def _inputs() -> Any:
    inputs = MagicMock()
    inputs.data = {}
    return inputs


def test_faces_off_is_a_skip_with_no_rows(_env):
    entities = FakeEntities(mode="off")
    out = node.handler.__wrapped__(_ctx(entities), _inputs())
    assert_output_matches_manifest(out.data, MANIFEST, absent_ok=SKIP_ABSENT, label="skipped")
    assert out.data["status"] == "skipped"
    assert out.data["reason"] == "faces_off"
    assert _env["segments"] == []
    assert not entities.posted("/entities/faces/clusters/resolve")


def test_persistent_retires_then_resolves_under_the_execution_assignment(_env):
    entities = FakeEntities()
    out = node.handler.__wrapped__(_ctx(entities), _inputs())
    assert_output_matches_manifest(out.data, MANIFEST, label="done")
    expected = hashlib.sha256(f"{ASSET}:exec-1".encode()).hexdigest()[:24]
    assert out.data["face_assignment_id"] == expected
    retire = entities.posted("/entities/faces/clusters/retire")
    resolve = entities.posted("/entities/faces/clusters/resolve")
    assert retire[0]["keepAssignmentId"] == expected
    assert resolve[0]["assignmentId"] == expected
    order = [url for method, url, _ in entities.calls if method == "POST"]
    assert order.index(next(u for u in order if u.endswith("/retire"))) < order.index(
        next(u for u in order if u.endswith("/resolve"))
    )
    payload = _env["segments"][0]["payload"]
    assert payload["globalFaceId"] == "fc_1"
    assert payload["nameSource"] == "machine_recurrence"


def test_a_rerun_with_a_new_execution_gets_a_new_assignment_and_retires(_env):
    first, second = FakeEntities(), FakeEntities()
    node.handler.__wrapped__(_ctx(first, "exec-1"), _inputs())
    node.handler.__wrapped__(_ctx(second, "exec-2"), _inputs())
    a = first.posted("/entities/faces/clusters/retire")[0]["keepAssignmentId"]
    b = second.posted("/entities/faces/clusters/retire")[0]["keepAssignmentId"]
    assert a != b


def test_a_node_retry_in_one_execution_sends_the_same_assignment(_env):
    first, second = FakeEntities(), FakeEntities()
    node.handler.__wrapped__(_ctx(first, "exec-1"), _inputs())
    node.handler.__wrapped__(_ctx(second, "exec-1"), _inputs())
    assert (
        first.posted("/entities/faces/clusters/retire")[0]["keepAssignmentId"]
        == second.posted("/entities/faces/clusters/retire")[0]["keepAssignmentId"]
    )


def test_hour_only_calls_neither_identify_nor_the_registry(_env):
    entities = FakeEntities(mode="hour_only")
    out = node.handler.__wrapped__(_ctx(entities), _inputs())
    assert out.data["status"] == "done"
    assert not entities.posted("/entities/identify")
    assert not entities.posted("/entities/faces/clusters/resolve")
    assert _env["segments"][0]["payload"]["label"] == "Face F1"


def test_a_refusal_after_the_switch_was_read_is_a_skip_with_no_rows(_env):
    """The tenant switched faces off during the run: nothing more is written."""
    entities = FakeEntities(refuse="/entities/faces/clusters/retire")
    out = node.handler.__wrapped__(_ctx(entities), _inputs())
    assert out.data["status"] == "skipped"
    assert out.data["reason"] == "faces_off"
    assert _env["segments"] == []
    assert not entities.posted("/entities/faces/clusters/resolve")


def test_a_rerun_with_no_faces_still_retires(_env, monkeypatch):
    entities = FakeEntities()
    monkeypatch.setattr(
        node,
        "read_artifact",
        lambda _c, ref: {"clusters": [], "frames": FRAMES, "appearances": []}[ref.uri.split("/")[-1]],
    )
    node.handler.__wrapped__(_ctx(entities), _inputs())
    assert entities.posted("/entities/faces/clusters/retire")
    assert not entities.posted("/entities/faces/clusters/resolve")


def test_unusable_crops_are_never_resolved(_env, monkeypatch):
    entities = FakeEntities()
    monkeypatch.setattr(
        node,
        "_publish_crops",
        lambda _ctx, face, *_a, **_k: [
            {"key": f"tenants/t-1/faces/candidates/run-1/x/crop-{i}.jpg", "box": {}, "quality": {"heightPx": 60}}
            for i in range(3)
        ],
    )
    node.handler.__wrapped__(_ctx(entities), _inputs())
    resolve = entities.posted("/entities/faces/clusters/resolve")
    assert all(not f.get("resolve") for f in resolve[0]["faces"])


def test_turns_reads_load_output_transcript_string_with_hms_times():
    """The shipped wiring: load-output's ``transcript`` JSON string, ``timeFormat: hms``."""
    import json

    transcript = json.dumps(
        [
            {"start_time": "00:00:01.000", "end_time": "00:00:04.500", "speaker_id": "spk_0", "text": "a"},
            {"start_time": "00:00:05.000", "end_time": "00:00:09.000", "speaker_id": "spk_0", "text": "b"},
            {"start_time": "00:01:00.000", "end_time": "00:01:03.250", "speaker_id": "spk_1", "text": "c"},
        ]
    )
    turns = node._turns(transcript)
    assert [(t.speaker, t.start_ms, t.end_ms) for t in turns] == [
        ("spk_0", 1000, 9000),
        ("spk_1", 60000, 63250),
    ]


def test_turns_reads_load_output_segments_rows():
    rows = [
        {
            "timeRange": {"start_time": {"value": 2.0, "rate": 1}, "duration": {"value": 3.0, "rate": 1}},
            "payload": {"speaker": "spk_2", "label": "x"},
        }
    ]
    assert [(t.speaker, t.start_ms, t.end_ms) for t in node._turns(rows)] == [("spk_2", 2000, 5000)]
