"""face-window-detect's handler: the switch, the document, the collection, one run."""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any

import boto3
import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import DELETE, NO_CHANGE, StateDocument
from moto import mock_aws
from node_middleware import NodeContext, NodeInput, NodePermanentError, S3Helpers

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")
BASE = "https://api.example/v1"
TENANT = "t-1"
HOUR = "hour-1"
DERIVED = "derived"
DATA = "pipeline-data"
EXEC_PREFIX = f"executions/{TENANT}/p-1/e-1/"
BOX = {"Left": 0.4, "Top": 0.2, "Width": 0.2, "Height": 0.3}


class Resp:
    def __init__(self, status: int, body: Any = None) -> None:
        self.status_code = status
        self._body = body if body is not None else {}

    def json(self) -> Any:
        return self._body


class FakeHttp:
    def __init__(self, mode: str = "persistent", open_status: int = 200) -> None:
        self.mode = mode
        self.open_status = open_status
        self.calls: list[tuple[str, str, Any]] = []

    def get(self, url: str, **_: Any) -> Resp:
        self.calls.append(("GET", url, None))
        assert url == f"{BASE}/entities/settings/faces"
        if self.mode == "fail":
            return Resp(503)
        return Resp(200, {"data": {"faces": self.mode, "effective": self.mode}})

    def delete(self, url: str, **_: Any) -> Resp:
        self.calls.append(("DELETE", url, None))
        return Resp(200, {"data": {}})

    def post(self, url: str, json: dict[str, Any] | None = None, **_: Any) -> Resp:  # noqa: A002
        self.calls.append(("POST", url, json))
        assert url == f"{BASE}/entities/faces/transient-collections"
        assert json["scope"] == "hour" and json["key"] == HOUR
        if self.open_status != 200:
            return Resp(self.open_status, {"error": {"code": "INTERNAL"}})
        return Resp(200, {"data": {"collectionId": "ml-dev-ft-hour-0123abcd-hour-1", "created": True}})


class FakeScope:
    def __init__(self, rows: dict[Any, Any], key: str) -> None:
        self.rows, self.key = rows, key

    def get(self, name: str) -> StateDocument | None:
        row = self.rows.get((self.key, name))
        return None if row is None else StateDocument(name=name, value=row[0], revision=row[1])

    def put(self, name: str, value: dict[str, Any], *, expected_revision: int) -> StateDocument:
        found = self.rows.get((self.key, name), (None, 0))[1]
        assert found == expected_revision
        self.rows[(self.key, name)] = (json.loads(json.dumps(value)), found + 1)
        return StateDocument(name=name, value=value, revision=found + 1)

    def update(self, name: str, fn: Any, **_: Any) -> StateDocument | None:
        current = self.get(name)
        outcome = fn(None if current is None else current.value)
        if outcome is NO_CHANGE:
            return current
        if outcome is DELETE:
            self.rows.pop((self.key, name), None)
            return None
        return self.put(name, outcome, expected_revision=current.revision if current else 0)


class FakeState:
    def __init__(self) -> None:
        self.rows: dict[Any, Any] = {("pipeline", "hour"): ({}, 1)}

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self.rows, "pipeline")

    def step(self, group: str | None = None) -> FakeScope:
        return FakeScope(self.rows, "step")


class FakeImage:
    width, height = 1280, 720


class FakeImaging:
    CROP_JPEG_QUALITY = 95

    @staticmethod
    def decode(_body: bytes) -> FakeImage:
        return FakeImage()

    @staticmethod
    def encode_jpeg(_image: Any, quality: int = 90) -> bytes:
        return b"\xff\xd8crop"

    @staticmethod
    def crop(image: Any, _box: dict, padding: float = 0.25) -> Any:
        return image

    @staticmethod
    def compose_grid(*_a: Any) -> Any:
        return FakeImage()

    @staticmethod
    def dhash(_image: Any, side: int = 8) -> str:
        return "0" * 16  # one shot: every region hashes alike


class FakeRekognition:
    def __init__(self) -> None:
        self.indexed: list[str] = []
        self.searched: list[str] = []

    def index_faces(self, **kw: Any) -> dict[str, Any]:
        self.indexed.append(kw["ExternalImageId"])
        return {"FaceRecords": [{"Face": {"FaceId": f"face-{len(self.indexed)}"}}]}

    def search_faces(self, **kw: Any) -> dict[str, Any]:
        self.searched.append(kw["FaceId"])
        return {"FaceMatches": []}


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setattr(h, "get_base_url", lambda: BASE)
    monkeypatch.setattr(h, "_load_imaging", lambda: FakeImaging)
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=DERIVED)
        s3.create_bucket(Bucket=DATA)
        yield s3


def _frames(s3: Any, times: list[int]) -> None:
    prefix = h.faces_prefix(TENANT, HOUR)
    for t in times:
        s3.put_object(Bucket=DERIVED, Key=f"{prefix}{t:08d}.jpg", Body=b"\xff\xd8")


def _ctx(s3: Any, http: FakeHttp, state: FakeState, rek: FakeRekognition | None = None, **config: Any) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id=TENANT,
        node_id="face-window-detect",
        instance_id="n_faces_detect",
        version="1.0.4",
        config={"hourAssetId": HOUR, "headMs": 20_000, **config},
        logger=logging.getLogger("face-window-detect-test"),
        state=state,
        http=http,
        s3=S3Helpers(
            bucket=DATA,
            tenant_id=TENANT,
            pipeline_id="p-1",
            execution_id="e-1",
            correlation_id="c-1",
            s3_client=s3,
            execution_prefix=EXEC_PREFIX,
        ),
        data_bucket=DATA,
        execution_prefix=EXEC_PREFIX,
        derived_bucket=DERIVED,
    )
    ctx.rekognition = rek or FakeRekognition()
    return ctx


def _run(ctx: NodeContext) -> Any:
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, MANIFEST)
    assert out.routing_key is None
    return out


def test_off_empties_the_hour_document_and_passes_through(world):
    state = FakeState()
    state.rows[("pipeline", "faces")] = (
        {"assignment_id": "a" * 16, "collection_id": "ml-dev-ft-hour-0123abcd-hour-1", "faces": {"F1": {}}},
        3,
    )
    http = FakeHttp("off")
    out = h.handler.__wrapped__(_ctx(world, http, state), NodeInput(data={"head_ms": 5}))
    # The DELETE route has no face-mode check: the hour's vectors go when the switch does.
    assert ("DELETE", f"{BASE}/entities/faces/transient-collections/ml-dev-ft-hour-0123abcd-hour-1", None) in http.calls
    assert out.data["head_ms"] == 5  # passed through
    assert out.data["faces_window"]["status"] == "skipped"
    assert out.data["faces_window"]["reason"] == "faces_off"
    assert state.rows[("pipeline", "faces")] == ({}, 4)


def test_a_failed_switch_read_is_degraded_and_changes_nothing(world):
    state = FakeState()
    out = _run(_ctx(world, FakeHttp("fail"), state))
    assert out.data["faces_window"]["reason"] == "degraded"
    assert ("pipeline", "faces") not in state.rows


def test_a_failed_collection_open_is_degraded_and_changes_nothing(world):
    state = FakeState()
    _frames(world, list(range(0, 20_000, 2000)))
    out = _run(_ctx(world, FakeHttp(open_status=503), state))
    assert out.data["faces_window"]["reason"] == "degraded"
    assert ("pipeline", "faces") not in state.rows
    assert ("step", "cursor") not in state.rows


def test_an_hour_without_faces_frames_is_skipped(world):
    out = _run(_ctx(world, FakeHttp(), FakeState()))
    assert out.data["faces_window"]["reason"] == "no_faces_frames"


def test_a_reset_document_sets_retire_pending_and_restarts_the_cursor(world, monkeypatch):
    state = FakeState()
    state.rows[("step", "cursor")] = ({"covered_until_ms": 10_000, "open_tracks": {}, "next_track": 4}, 2)
    _frames(world, list(range(0, 20_000, 2000)))
    monkeypatch.setattr(h.grid, "detect", lambda *a, **k: [])
    out = _run(_ctx(world, FakeHttp(), state))
    doc = state.rows[("pipeline", "faces")][0]
    assert doc["retire_pending"] is True
    assert len(doc["assignment_id"]) == 16
    assert state.rows[("step", "cursor")][0]["covered_until_ms"] == 20_000
    assert out.data["faces_window"]["summary"]["frames"] == 10


def test_one_run_tracks_crops_indexes_and_mints_an_hour_face(world, monkeypatch):
    state = FakeState()
    _frames(world, list(range(0, 20_000, 2000)))
    dets = [
        {"t_ms": t, "box": BOX, "confidence": 99.0, "yaw": 0.0, "pitch": 0.0, "sharpness": 80.0, "height_px": 216.0}
        for t in range(0, 20_000, 2000)
    ]
    monkeypatch.setattr(h.grid, "detect", lambda *a, **k: dets)
    rek = FakeRekognition()
    out = _run(_ctx(world, FakeHttp(), state, rek))

    window = out.data["faces_window"]
    assert window["status"] == "done"
    assert window["collection_id"] == "ml-dev-ft-hour-0123abcd-hour-1"
    doc = state.rows[("pipeline", "faces")][0]
    assert doc["tracks"] == {"T1": "F1"}
    face = doc["faces"]["F1"]
    assert face["frames"] == [[0, 18_000]]
    assert face["screen_ms"] == 20_000
    # 1.0.2: two crops per track by default.
    assert len(face["best_crops"]) == 2
    assert all(c["key"].startswith(f"tenants/{TENANT}/faces/live/{HOUR}/T1/") for c in face["best_crops"])
    assert rek.indexed == ["T1", "T1"]
    # The crops are published ephemeral (the 7-day ExpireEphemeralFrames rule).
    tags = world.get_object_tagging(Bucket=DERIVED, Key=face["best_crops"][0]["key"])["TagSet"]
    assert {"Key": "medialake:retention", "Value": "ephemeral"} in tags
    assert set(doc["frame_faces"]) == {str(t) for t in range(0, 20_000, 2000)}
    assert window["calls"]["index_faces"] == 2
    assert window["crop_settings"] == {"min_box_height_px": 120.0, "crops_per_track": 2}


def test_the_crop_settings_come_from_the_configuration(world, monkeypatch):
    state = FakeState()
    _frames(world, list(range(0, 20_000, 2000)))
    dets = [
        {"t_ms": t, "box": BOX, "confidence": 99.0, "yaw": 0.0, "pitch": 0.0, "sharpness": 80.0, "height_px": 100.0}
        for t in range(0, 20_000, 2000)
    ]
    monkeypatch.setattr(h.grid, "detect", lambda *a, **k: dets)
    rek = FakeRekognition()
    # A 100 px face is below the 120 px default: tracked and minted, never cropped.
    out = _run(_ctx(world, FakeHttp(), state, rek))
    assert out.data["faces_window"]["calls"]["index_faces"] == 0
    assert state.rows[("pipeline", "faces")][0]["tracks"] == {"T1": "F1"}

    state, rek = FakeState(), FakeRekognition()
    out = _run(_ctx(world, FakeHttp(), state, rek, minBoxHeightPx="90", cropsPerTrack="3"))
    assert out.data["faces_window"]["calls"]["index_faces"] == 3
    assert out.data["faces_window"]["crop_settings"] == {"min_box_height_px": 90.0, "crops_per_track": 3}


@pytest.mark.parametrize(
    "config",
    [{"minBoxHeightPx": 60}, {"minBoxHeightPx": "tall"}, {"cropsPerTrack": 4}, {"cropsPerTrack": 1.5}],
)
def test_crop_settings_out_of_bounds_are_refused(config):
    with pytest.raises(NodePermanentError):
        h.crop_settings(config)
