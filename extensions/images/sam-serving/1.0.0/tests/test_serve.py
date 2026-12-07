"""Tests for the sam-serving server.

What these exist to catch, without a GPU:

* The architecture allowlist drifting from the vetting profile (``hub_vetting.SAM_ASYNC``).
* A staged model with Python or pickle files, remote code, or the wrong model type starting
  the server.
* A malformed request, or a prompt the family cannot take, reaching S3 or the GPU.
* The ``result.json`` shape the worker's contract adapter reads: instances by score (in box
  order for box prompts), boxes in source pixels, one PNG mask each, and ``computeSeconds``.

Not covered, and only observable on a GPU endpoint (the live check): that the pinned
transformers loads the published checkpoints, and the masks they find.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import pathlib
import sys
import threading
from typing import Any

import numpy as np
import pytest
from PIL import Image

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[4]


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


mod = _load("sam_serve", HERE.parent / "src" / "serve.py")
vetting = _load("hub_vetting_for_sam", REPO / "scripts" / "model_runtime" / "hub_vetting.py")

OUT = "s3://io-bucket/results/tenant-a/job-1/"
SRC = "s3://io-bucket/async-input/tenant-a/job-1/source.png"


class FakeS3:
    def __init__(self, image: bytes):
        self.image = image
        self.put: dict[str, tuple[bytes, str]] = {}

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        return {"ContentLength": len(self.image)}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        return {"Body": io.BytesIO(self.image)}

    def put_object(self, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:  # noqa: N803
        self.put[f"s3://{Bucket}/{Key}"] = (Body, ContentType)


def _masks(w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    low = np.zeros((h, w), dtype=bool)
    low[0:2, 0:2] = True
    high = np.zeros((h, w), dtype=bool)
    high[1:5, 1:7] = True
    return low, high


class FakeEngine:
    """Two instances, the lower score first, so the server's ordering is what is tested."""

    def __init__(self, family: str = "sam3") -> None:
        self.family = family
        self.architecture = "Sam3VideoModel" if family == "sam3" else "Sam2VideoModel"
        self.lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []

    def segment(self, image, req):
        self.calls.append(
            {k: req[k] for k in ("text", "boxes", "box_labels", "points", "threshold")}
        )
        low, high = _masks(*image.size)
        out: dict[str, Any] = {"scores": [0.61, 0.93], "masks": [low, high]}
        if self.family == "sam3":
            out["boxes"] = [[0.0, 0.0, 2.0, 2.0], [1.0, 1.0, 7.0, 105.0]]  # second overflows
        return out


def _png(w: int = 8, h: int = 6) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _request(**update: Any) -> bytes:
    body: dict[str, Any] = {
        "schema": mod.REQUEST_SCHEMA,
        "jobId": "job-1",
        "input": {"imageUri": SRC, "text": "dog"},
        "output": {"resultPrefix": OUT},
    }
    for k, v in update.items():
        if k == "input":
            body["input"] = {**body["input"], **v}
        else:
            body[k] = v
    return json.dumps(body).encode()


def _sam2(**inp: Any) -> bytes:
    return _request(input={"text": None, **inp})


@pytest.fixture()
def s3(monkeypatch) -> FakeS3:
    fake = FakeS3(_png())
    monkeypatch.setattr(mod, "s3", fake)
    return fake


def _result(s3: FakeS3) -> dict[str, Any]:
    return json.loads(s3.put[f"{OUT}result.json"][0])


# ─── Allowlist and model checks ────────────────────────────────────────────


def test_the_architecture_allowlist_equals_the_vetting_profile() -> None:
    assert vetting.SAM_ASYNC.architectures == mod.ALLOWED_ARCHITECTURES
    assert set(mod.FAMILIES) == vetting.SAM_ASYNC.segmentation_model_types


def _model_dir(tmp_path: pathlib.Path, **config: Any) -> pathlib.Path:
    cfg = {"model_type": "sam3_video", "architectures": ["Sam3VideoModel"], **config}
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    (tmp_path / "model.safetensors").write_bytes(b"0")
    return tmp_path


@pytest.mark.parametrize(
    "model_type, arch, family",
    [
        ("sam3_video", "Sam3VideoModel", "sam3"),
        ("sam3", "Sam3Model", "sam3"),
        ("sam2_video", "Sam2VideoModel", "sam2"),
        ("sam2", "Sam2Model", "sam2"),
    ],
)
def test_a_sam_checkpoint_passes(tmp_path, model_type, arch, family) -> None:
    d = _model_dir(tmp_path, model_type=model_type, architectures=[arch])
    assert mod.check_model_dir(d) == (family, arch)


@pytest.mark.parametrize("name", ["modeling_sam.py", "sam2.1_hiera_large.pt", "weights.bin"])
def test_code_or_pickle_files_refuse_to_start(tmp_path, name) -> None:
    d = _model_dir(tmp_path)
    (d / name).write_bytes(b"x")
    with pytest.raises(mod.ModelRefused, match="code or pickle"):
        mod.check_model_dir(d)


@pytest.mark.parametrize(
    "config, match",
    [
        ({"model_type": "llama"}, "model_type"),
        ({"architectures": ["AutoModel"]}, "architectures"),
        ({"architectures": ["Sam3Model", "Sam3VideoModel"]}, "architectures"),
        # A SAM 2 class under a SAM 3 config would load the wrong model.
        ({"architectures": ["Sam2VideoModel"]}, "architectures"),
        ({"auto_map": {"AutoModel": "x.Y"}}, "remote code"),
    ],
)
def test_a_config_outside_the_allowlist_refuses_to_start(tmp_path, config, match) -> None:
    with pytest.raises(mod.ModelRefused, match=match):
        mod.check_model_dir(_model_dir(tmp_path, **config))


def test_missing_weights_refuse_to_start(tmp_path) -> None:
    d = _model_dir(tmp_path)
    (d / "model.safetensors").unlink()
    with pytest.raises(mod.ModelRefused, match="model.safetensors"):
        mod.check_model_dir(d)


# ─── Request validation ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "update, match",
    [
        ({"schema": "image.diffusers-request.v1"}, "schema"),
        ({"input": {"imageUri": "https://example.com/a.png"}}, "s3://"),
        ({"input": {"text": "   "}}, "non-empty"),
        ({"input": {"text": "x" * 201}}, "at most 200"),
        ({"input": {"boxes": [{"x": 0, "y": 0, "width": 0, "height": 4}]}}, "positive width"),
        ({"input": {"boxes": [{"x": -1, "y": 0, "width": 2, "height": 2}]}}, "non-negative"),
        (
            {"input": {"boxes": [{"x": 0, "y": 0, "width": 2, "height": 2, "label": "maybe"}]}},
            "positive or negative",
        ),
        ({"input": {"points": [{"x": 1}]}}, "points\\[0\\].y"),
        ({"input": {"points": [{"x": 1, "y": 1}] * 33}}, "at most 32"),
        ({"options": {"maskThreshold": 1.5}}, "maskThreshold"),
        ({"options": {"maxInstances": 0}}, "maxInstances"),
        ({"options": {"maxInstances": 101}}, "maxInstances"),
        ({"options": {"steps": 4}}, "unknown options"),
        ({"output": {"resultPrefix": "nowhere"}}, "s3://"),
    ],
)
def test_bad_requests_are_refused_before_any_work(update, match) -> None:
    with pytest.raises(mod.ContractError, match=match):
        mod.parse_request(_request(**update))


@pytest.mark.parametrize(
    "family, inp, match",
    [
        ("sam3", {"points": [{"x": 1, "y": 1}]}, "takes no points"),
        ("sam3", {"text": None}, "positive box"),
        (
            "sam3",
            {
                "text": None,
                "boxes": [{"x": 0, "y": 0, "width": 2, "height": 2, "label": "negative"}],
            },
            "positive box",
        ),
        ("sam2", {"text": "dog"}, "takes no text"),
        (
            "sam2",
            {
                "text": None,
                "boxes": [{"x": 0, "y": 0, "width": 2, "height": 2, "label": "negative"}],
            },
            "positive boxes only",
        ),
        (
            "sam2",
            {
                "text": None,
                "boxes": [{"x": 0, "y": 0, "width": 2, "height": 2}] * 2,
                "points": [{"x": 1, "y": 1}],
            },
            "at most one box",
        ),
        (
            "sam2",
            {"text": None, "points": [{"x": 1, "y": 1, "label": "negative"}]},
            "positive point",
        ),
        ("sam2", {"text": None, "options": None}, None),
    ],
)
def test_prompts_the_family_cannot_take_are_refused(family, inp, match) -> None:
    inp = {k: v for k, v in inp.items() if k != "options"}
    req = mod.parse_request(_request(input=inp))
    if match is None:
        assert mod.check_prompt(req, family) == "auto"
        assert req["threshold"] == mod.DEFAULT_AUTO_THRESHOLD
        return
    with pytest.raises(mod.ContractError, match=match):
        mod.check_prompt(req, family)


def test_boxes_become_corner_coordinates_with_labels() -> None:
    req = mod.parse_request(
        _request(
            input={
                "text": None,
                "boxes": [
                    {"x": 1, "y": 2, "width": 3, "height": 4},
                    {"x": 0, "y": 0, "width": 2, "height": 2, "label": "negative"},
                ],
            }
        )
    )
    assert req["boxes"] == [[1.0, 2.0, 4.0, 6.0], [0.0, 0.0, 2.0, 2.0]]
    assert req["box_labels"] == [1, 0]
    assert req["text"] is None


def test_a_box_or_point_outside_the_image_is_refused(s3) -> None:
    body = _request(input={"boxes": [{"x": 0, "y": 0, "width": 50, "height": 2}]})
    with pytest.raises(mod.ContractError, match="outside"):
        mod.handle_invocation(body, FakeEngine())
    with pytest.raises(mod.ContractError, match="outside"):
        mod.handle_invocation(_sam2(points=[{"x": 99, "y": 1}]), FakeEngine("sam2"))
    assert not s3.put


# ─── Result ────────────────────────────────────────────────────────────────


def test_sam3_writes_masks_and_result_by_score(s3) -> None:
    engine = FakeEngine()
    ack = mod.handle_invocation(_request(), engine)
    assert ack["schema"] == mod.ACK_SCHEMA
    assert ack["resultUri"] == f"{OUT}result.json"
    assert ack["summary"]["instances"] == 2
    result = _result(s3)
    assert result["schema"] == mod.RESULT_SCHEMA
    assert (result["family"], result["mode"]) == ("sam3", "concept")
    assert (result["width"], result["height"]) == (8, 6)
    assert result["prompt"] == {"text": "dog", "boxes": 0, "points": 0}
    first, second = result["instances"]
    assert first["score"] == 0.93 and second["score"] == 0.61
    # The overflowing box is clipped to the image.
    assert first["box"] == {"x": 1.0, "y": 1.0, "width": 6.0, "height": 5.0}
    assert first["mask"]["uri"] == f"{OUT}masks/0.png"
    assert first["mask"]["area"] == 24 and second["mask"]["area"] == 4
    data, content_type = s3.put[first["mask"]["uri"]]
    assert content_type == "image/png"
    png = Image.open(io.BytesIO(data))
    assert png.size == (8, 6) and png.mode == "1"
    assert np.asarray(png).sum() == 24
    assert first["mask"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert isinstance(result["computeSeconds"], float)
    assert result["provenance"]["image"] == "sam-serving@1.0.0"
    assert engine.calls[0]["threshold"] == mod.DEFAULT_THRESHOLD


def test_sam2_box_prompts_keep_box_order_and_derive_boxes_from_masks(s3) -> None:
    engine = FakeEngine("sam2")
    boxes = [{"x": 0, "y": 0, "width": 2, "height": 2}, {"x": 1, "y": 1, "width": 6, "height": 4}]
    mod.handle_invocation(_sam2(boxes=boxes), engine)
    result = _result(s3)
    assert (result["family"], result["mode"]) == ("sam2", "objects")
    first, second = result["instances"]
    # The n-th box is the n-th instance, whatever the scores.
    assert first["score"] == 0.61 and second["score"] == 0.93
    assert first["box"] == {"x": 0.0, "y": 0.0, "width": 2.0, "height": 2.0}
    assert second["box"] == {"x": 1.0, "y": 1.0, "width": 6.0, "height": 4.0}
    assert engine.calls[0]["boxes"] == [[0.0, 0.0, 2.0, 2.0], [1.0, 1.0, 7.0, 5.0]]


def test_sam2_with_no_prompt_segments_everything(s3) -> None:
    engine = FakeEngine("sam2")
    mod.handle_invocation(_sam2(), engine)
    result = _result(s3)
    assert result["mode"] == "auto"
    assert result["threshold"] == mod.DEFAULT_AUTO_THRESHOLD
    assert [i["score"] for i in result["instances"]] == [0.93, 0.61]


def test_max_instances_keeps_the_best(s3) -> None:
    mod.handle_invocation(_request(options={"maxInstances": 1}), FakeEngine())
    result = _result(s3)
    assert [i["score"] for i in result["instances"]] == [0.93]
    assert result["found"] == 2
    assert f"{OUT}masks/1.png" not in s3.put


def test_box_of_an_empty_mask_is_zero() -> None:
    assert mod.box_of(np.zeros((3, 3), dtype=bool)) == [0.0, 0.0, 0.0, 0.0]


def test_limits_match_the_worker_adapter() -> None:
    """The worker adapter validates with the same numbers (``sam-async.ts``)."""
    adapter = (REPO / "backend/src/models/infra/profiles/sam-async.ts").read_text()
    for name, value in (
        ("maxPromptChars", mod.MAX_PROMPT_CHARS),
        ("maxBoxes", mod.MAX_BOXES),
        ("maxPoints", mod.MAX_POINTS),
        ("maxInstances", mod.MAX_INSTANCES),
    ):
        assert f"{name}: {value}," in adapter, name
