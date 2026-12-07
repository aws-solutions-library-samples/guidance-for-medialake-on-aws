"""assign-hour-faces' handler: assign, appearances and seal over the hour-faces document."""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any

import entities_client
import handler as h
import pytest
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from medialake_node_core.state import DELETE, NO_CHANGE, StateDocument
from node_middleware import NodeContext, NodeInput

MANIFEST = load_manifest(pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")
BASE = "https://api.example/v1"
HOUR = "hour-1"
ASSIGNMENT = "0123456789abcdef"
CROPS = [
    {"key": f"tenants/t-1/faces/live/{HOUR}/T1/{i:08d}.jpg", "frameTimeMs": i, "box": {},
     "quality": {"heightPx": 200.0, "yaw": 0.0, "sharpness": 80.0}}
    for i in (0, 2000, 4000)
]  # fmt: skip
_PATHS = [p["path"] for p in MANIFEST["connections"]["outputs"][0]["output_schema"]]
_APPEARANCES = [
    "step",
    "route",
    "reason",
    "hour_asset_id",
    "items",
    "rows",
    "slice_start_seconds",
    "slice_end_seconds",
]
#: One output for three steps: each step's check excuses the other steps' fields.
ASSIGN_ONLY = [p for p in _PATHS if p.startswith("faces_seal") or p in _APPEARANCES]
SEAL_ONLY = [p for p in _PATHS if p.startswith("faces_assign") or p in _APPEARANCES]
APPEARANCES_ONLY = [p for p in _PATHS if p.startswith(("faces_assign", "faces_seal"))]


class Resp:
    def __init__(self, status: int, body: Any = None) -> None:
        self.status_code = status
        self._body = body if body is not None else {}

    def json(self) -> Any:
        return self._body


class FakeHttp:
    def __init__(self, mode: str = "persistent") -> None:
        self.mode = mode
        self.calls: list[tuple[str, str, Any]] = []
        self.resolve_answer: dict[str, Any] = {"faces": []}
        self.fail: set[str] = set()
        self.identify_response: Resp = Resp(200, {"data": {"candidates": []}})

    def _path(self, url: str) -> str:
        return url[len(BASE) + 1 :].split("?", 1)[0]

    def get(self, url: str, **_: Any) -> Resp:
        path = self._path(url)
        self.calls.append(("GET", path, None))
        if path == "entities/settings/faces":
            return Resp(200, {"data": {"effective": self.mode}})
        if path == "entities/faces/labels":
            return Resp(200, {"data": {"faces": {}, "persons": {}}})
        if path == "entities/identity/human-decisions":
            return Resp(200, {"data": {"items": []}})
        raise AssertionError(url)

    def post(self, url: str, json: dict[str, Any] | None = None, **_: Any) -> Resp:  # noqa: A002
        path = self._path(url)
        self.calls.append(("POST", path, json))
        if path in self.fail:
            return Resp(503, {"error": {"code": "INTERNAL"}})
        if path == "entities/faces/clusters/retire":
            return Resp(200, {"data": {"retiredContributions": 1}})
        if path == "entities/identify":
            return self.identify_response
        if path == "entities/faces/clusters/resolve":
            return Resp(200, {"data": self.resolve_answer})
        if path == "entities/faces/clusters/bind":
            return Resp(200, {"data": {"bound": [], "proposalIds": []}})
        raise AssertionError(url)

    def delete(self, url: str, **_: Any) -> Resp:
        self.calls.append(("DELETE", self._path(url), None))
        return Resp(200, {"data": {}})

    def paths(self, method: str) -> list[str]:
        return [p for m, p, _b in self.calls if m == method]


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
    def __init__(self, doc: dict[str, Any] | None, hour: dict[str, Any] | None = None) -> None:
        self.rows: dict[Any, Any] = {("pipeline", "hour"): (hour or {"speakers": {}}, 1)}
        if doc is not None:
            self.rows[("pipeline", "faces")] = (doc, 1)

    def pipeline(self, group: str | None = None) -> FakeScope:
        return FakeScope(self.rows, "pipeline")

    def doc(self) -> dict[str, Any]:
        return self.rows[("pipeline", "faces")][0]


class FakeAssets:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []

    def list_segments(self, asset_id: str, namespace: str, **_: Any) -> list[dict[str, Any]]:
        assert namespace == "appearances.people"
        return list(self.rows)


@pytest.fixture(autouse=True)
def _base(monkeypatch):
    monkeypatch.setattr(entities_client, "get_base_url", lambda: BASE)
    monkeypatch.setattr(entities_client, "_sleep", lambda _s: None)


def _doc(**extra: Any) -> dict[str, Any]:
    return {
        "schema": "hour-faces/1",
        "assignment_id": ASSIGNMENT,
        "collection_id": "ml-dev-ft-hour-0123abcd-hour-1",
        "faces": {"F1": {"tracks": ["T1"], "frames": [[0, 58_000]], "screen_ms": 60_000, "best_crops": CROPS,
                          "crop_rev": 1}},
        "frame_faces": {str(t): {"F1": 0.1} for t in range(0, 60_000, 2000)},
        "covered_until_ms": 60_000,
        **extra,
    }  # fmt: skip


def _ctx(
    http: FakeHttp, state: FakeState, assets: FakeAssets | None = None, **config: Any
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="assign-hour-faces",
        instance_id="n_faces",
        version="1.0.3",
        config={"hourAssetId": HOUR, **config},
        logger=logging.getLogger("assign-hour-faces-test"),
        state=state,
        http=http,
    )
    ctx.assets = assets or FakeAssets()
    return ctx


def _run(ctx: NodeContext, **kw: Any) -> Any:
    return h.handler.__wrapped__(ctx, NodeInput(data={}))


TRANSCRIPT = json.dumps(
    [
        {
            "id": 0,
            "start_time": "00:00:00.000",
            "end_time": "00:00:20.000",
            "speaker_id": "H1",
            "text": "a",
        },
        {
            "id": 1,
            "start_time": "00:00:20.000",
            "end_time": "00:00:40.000",
            "speaker_id": "H2",
            "text": "b",
        },
        {
            "id": 2,
            "start_time": "00:00:40.000",
            "end_time": "00:01:00.000",
            "speaker_id": "H1",
            "text": "c",
        },
    ]
)


def test_assign_under_hour_only_uses_no_registry_and_writes_the_document():
    http = FakeHttp("hour_only")
    state = FakeState(_doc())
    out = _run(_ctx(http, state, step="assign", transcript=TRANSCRIPT))
    assert out.routing_key is None
    assert_output_matches_manifest(out.data, MANIFEST, handle="output", absent_ok=ASSIGN_ONLY)
    assert out.data["faces_assign"]["status"] == "done"
    assert out.data["faces_assign"]["registry"] is False
    assert not [p for p in http.paths("POST") if "clusters" in p or "identify" in p]
    doc = state.doc()
    assert doc["turns"] == {"H1": [[0, 20_000], [40_000, 60_000]], "H2": [[20_000, 40_000]]}
    assert doc["face_people"]["F1"]["label"] == "Face F1"


def test_assign_retires_first_when_the_document_was_reset_and_clears_the_flag():
    http = FakeHttp()
    http.resolve_answer = {
        "faces": [{"faceId": "F1", "status": "minted", "globalFaceId": "fc_3", "number": 3}]
    }
    state = FakeState(_doc(retire_pending=True))
    out = _run(_ctx(http, state, step="assign", transcript=TRANSCRIPT))
    posts = http.paths("POST")
    assert posts.index("entities/faces/clusters/retire") < posts.index(
        "entities/faces/clusters/resolve"
    )
    assert state.doc()["retire_pending"] is False
    assert out.data["faces_assign"]["face_people"]["F1"]["label"] == "Face 3"
    resolve = next(b for m, p, b in http.calls if p == "entities/faces/clusters/resolve")
    assert resolve["assignmentId"] == ASSIGNMENT and resolve["faces"][0]["resolve"] is True


def test_leaving_persistent_drops_the_cached_registry_view():
    http = FakeHttp()
    http.resolve_answer = {"faces": [{"faceId": "F1", "status": "minted", "globalFaceId": "fc_3", "number": 3,
                                      "personId": "p-9", "boundVia": "card"}]}  # fmt: skip
    state = FakeState(_doc())
    first = _run(_ctx(http, state, step="assign", transcript=TRANSCRIPT))
    assert first.data["faces_assign"]["face_people"]["F1"]["personId"] == "p-9"
    assert state.doc()["registry"]["F1"]["globalFaceId"] == "fc_3"
    http.mode = "hour_only"
    second = _run(_ctx(http, state, step="assign", transcript=TRANSCRIPT))
    person = second.data["faces_assign"]["face_people"]["F1"]
    assert person["personId"] is None and person["globalFaceId"] is None
    assert person["label"] == "Face F1" and person["nameSource"] == "none"
    doc = state.doc()
    assert "registry" not in doc and "identify" not in doc and "celebrity" not in doc
    assert doc["face_people"]["F1"]["globalFaceId"] is None


def test_an_unusable_identify_crop_is_final_and_the_face_still_resolves():
    http = FakeHttp()
    http.identify_response = Resp(422, {"error": {"code": "FACE_CROP_UNUSABLE"}})
    http.resolve_answer = {
        "faces": [{"faceId": "F1", "status": "minted", "globalFaceId": "fc_4", "number": 4}]
    }
    state = FakeState(_doc())
    out = _run(_ctx(http, state, step="assign", transcript=TRANSCRIPT))
    assert http.paths("POST").count("entities/identify") == 3
    assert "F1" not in out.data["faces_assign"]["degraded"]
    assert (
        state.doc()["identify"]["F1"]["rev"] == 1 and state.doc()["identify"]["F1"]["score"] == 0.0
    )
    assert "entities/faces/clusters/resolve" in http.paths("POST")
    _run(_ctx(http, state, step="assign", transcript=TRANSCRIPT))
    assert http.paths("POST").count("entities/identify") == 3


def test_a_transient_identify_failure_degrades_the_face():
    http = FakeHttp()
    http.identify_response = Resp(503, {"error": {"code": "INTERNAL"}})
    state = FakeState(_doc())
    out = _run(_ctx(http, state, step="assign", transcript=TRANSCRIPT))
    assert out.data["faces_assign"]["degraded"].count("F1") >= 1
    assert "F1" not in (state.doc().get("identify") or {})


def test_a_failed_retire_skips_the_registry_and_keeps_the_flag():
    http = FakeHttp()
    http.fail = {"entities/faces/clusters/retire"}
    state = FakeState(_doc(retire_pending=True))
    out = _run(_ctx(http, state, step="assign", transcript=TRANSCRIPT))
    assert out.data["faces_assign"]["reason"] == "retire_failed"
    assert "entities/faces/clusters/resolve" not in http.paths("POST")
    assert state.doc()["retire_pending"] is True


def test_a_failed_resolve_marks_the_faces_degraded_and_does_not_fail():
    http = FakeHttp()
    http.fail = {"entities/faces/clusters/resolve"}
    out = _run(_ctx(http, FakeState(_doc()), step="assign", transcript=TRANSCRIPT))
    assert out.data["faces_assign"]["degraded"] == ["F1"]


def test_off_passes_through():
    out = _run(_ctx(FakeHttp("off"), FakeState(_doc()), step="assign"))
    assert out.data["faces_assign"]["reason"] == "faces_off"


def test_appearances_writes_the_changed_range_then_skips():
    state = FakeState(_doc(face_people={"F1": {"nameSource": "none", "label": "Face F1"}}))
    out = _run(_ctx(FakeHttp(), state, step="appearances", headMs=60_000))
    assert out.routing_key is None and out.data["route"] == "write"
    assert_output_matches_manifest(out.data, MANIFEST, handle="output", absent_ok=APPEARANCES_ONLY)
    (item,) = out.data["items"]
    assert item["hourFaceId"] == "F1" and item["faceAssignmentId"] == ASSIGNMENT
    assert out.data["slice_start_seconds"] == 0.0
    written = [{"timeRange": item["timeRange"], "payload": item}]
    again = _run(_ctx(FakeHttp(), state, FakeAssets(written), step="appearances", headMs=60_000))
    assert again.data["route"] == "skip" and again.data["reason"] == "no_change"
    # A skip carries no items and no slice: the lane step (skipIfEmpty) writes nothing.
    assert again.data["items"] == [] and again.data["slice_start_seconds"] is None


def test_seal_resolves_in_batches_and_a_failed_batch_does_not_stop_the_rest():
    # 1.0.3: twelve qualifying faces go out as 5 + 5 + 2; the second request fails.
    faces = {
        f"F{i}": {"tracks": [f"T{i}"], "frames": [[0, 58_000]], "screen_ms": 60_000, "best_crops": CROPS,
                  "crop_rev": 1}
        for i in range(12)
    }  # fmt: skip
    http = FakeHttp()
    sent: list[int] = []
    post = http.post

    def resolve(url: str, json: dict[str, Any] | None = None, **kw: Any) -> Resp:  # noqa: A002
        if url.endswith("entities/faces/clusters/resolve"):
            sent.append(len(json["faces"]))
            if len(sent) == 2:
                return Resp(504, {"message": "Endpoint request timed out"})
            return Resp(200, {"data": {"faces": [{"faceId": f["faceId"]} for f in json["faces"]]}})
        return post(url, json=json, **kw)

    http.post = resolve  # type: ignore[method-assign]
    state = FakeState(_doc(faces=faces))
    out = _run(_ctx(http, state, step="seal"))
    assert sent == [5, 5, 2]
    seal_out = out.data["faces_seal"]
    assert seal_out["resolved"] == 7
    assert seal_out["resolve_batches"] == {"total": 3, "failed": 1, "skipped": 0}
    assert seal_out["collection_deleted"] is True and state.doc()["sealed"] is True


def test_seal_resolves_deletes_the_collection_and_redacts():
    http = FakeHttp()
    state = FakeState(_doc(turns={"H1": [[0, 20_000]]}, face_people={"F1": {}}))
    out = _run(_ctx(http, state, step="seal"))
    assert out.routing_key is None
    assert_output_matches_manifest(out.data, MANIFEST, handle="output", absent_ok=SEAL_ONLY)
    assert http.paths("DELETE") == [
        "entities/faces/transient-collections/ml-dev-ft-hour-0123abcd-hour-1"
    ]
    assert out.data["faces_seal"]["collection_deleted"] is True
    doc = state.doc()
    assert doc["sealed"] is True and "faces" not in doc and "frame_faces" not in doc
    assert doc["turns"] == {"H1": [[0, 20_000]]}
    again = _run(_ctx(http, state, step="seal"))
    assert again.data["faces_seal"]["reason"] == "sealed"
