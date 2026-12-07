"""Unit tests for the segment-image node handler (1.0.0).

Pins what a pipeline relies on: frames from extract-frames are sampled evenly and presigned;
without frames the asset's own image is used; SAM 3 concepts are one request each and the
result names the concepts found; everything is submitted before anything is polled; and the
output is the ``segmentation.*`` namespace shape.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import (
    build_segmentation,
    frame_time,
    handler,
    parse_concepts,
    sample_evenly,
)
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from node_middleware import NodeContext, NodeInput

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")

SAM3 = {
    "kind": "providerModel",
    "providerId": "internal",
    "providerModelId": "huggingface/facebook/sam3#default",
}
SAM2 = {
    "kind": "providerModel",
    "providerId": "internal",
    "providerModelId": "huggingface/facebook/sam2.1-hiera-large#default",
}


def _result(n: int = 1) -> dict[str, Any]:
    return {
        "width": 1280,
        "height": 720,
        "instances": [
            {
                "score": 0.9 - i * 0.1,
                "box": {"x": 10 * i, "y": 5, "width": 100, "height": 200},
                "mask": {"s3Uri": f"s3://media/jobs/j/mask-{i}.png", "area": 1000 + i},
            }
            for i in range(n)
        ],
    }


class FakeModels:
    def __init__(self, per_text: dict[str | None, Any] | None = None) -> None:
        self.per_text = per_text or {}
        self.submits: list[dict[str, Any]] = []
        self.order: list[str] = []
        self._jobs: dict[str, dict[str, Any]] = {}

    def segment(self, model: Any, image: dict[str, Any], **kw: Any) -> dict[str, Any]:
        job_id = f"job-{len(self.submits)}"
        self.submits.append({"model": model, "image": image, **kw})
        self.order.append(f"submit:{job_id}")
        outcome = self.per_text.get(kw.get("text"), _result(2))
        if isinstance(outcome, str):
            self._jobs[job_id] = {"status": "failed", "result": {"error": {"message": outcome}}}
        else:
            self._jobs[job_id] = {"status": "succeeded", "result": outcome}
        return {"jobId": job_id, "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.order.append(f"get:{job_id}")
        return self._jobs[job_id]


class FakeS3Client:
    def __init__(self, keys: list[str]) -> None:
        self.keys = keys

    def list_objects_v2(self, **kw: Any) -> dict[str, Any]:
        return {"Contents": [{"Key": k} for k in self.keys], "IsTruncated": False}

    def generate_presigned_url(self, ClientMethod: str, Params: dict, ExpiresIn: int) -> str:  # noqa: N803
        return f"https://signed/{Params['Bucket']}/{Params['Key']}"


class FakeComponent:
    component_id = "c1"
    uri = "s3://media/thumbs/a-1.jpg"
    delivery = "cloudfront"


class FakeSubject:
    purpose = "still/thumbnail"

    def primary(self) -> FakeComponent:
        return FakeComponent()

    def component(self, _cid: str) -> FakeComponent:
        return FakeComponent()

    def url(self, _cid: str) -> str:
        return "https://cookie-gated/thumb.jpg"


class FakeAssets:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def resolve_subject(self, asset_id: str, accepts: tuple[str, ...]) -> FakeSubject:
        self.calls.append((asset_id, tuple(accepts)))
        return FakeSubject()


def _ctx(
    models: FakeModels, config: dict[str, Any], assets: FakeAssets | None = None
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="segment-image",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        s3=None,
        models=models,
        logger=logging.getLogger("test-segment-image"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )
    if assets is not None:
        ctx.assets = assets  # type: ignore[attr-defined]
    return ctx


FRAMES = [f"executions/t-1/p/e/nodes/x/frames/frame_{i:06d}.jpg" for i in range(1, 13)]
GRID = {
    "frames_prefix": "s3://pipe/executions/t-1/p/e/nodes/x/frames/",
    "extracted_fps": 0.1,
    "first_frame_index": 0,
    "start_seconds": 60,
}


@pytest.fixture(autouse=True)
def s3(monkeypatch) -> FakeS3Client:
    fake = FakeS3Client(FRAMES + ["executions/t-1/p/e/nodes/x/frames/manifest.json"])
    monkeypatch.setattr(handler_module, "_s3_client", fake)
    monkeypatch.setattr(handler_module.time, "sleep", lambda _s: None)
    return fake


def test_concepts_are_parsed_deduplicated_and_bounded() -> None:
    assert parse_concepts(" person, microphone ,person,, ") == ["person", "microphone"]
    with pytest.raises(ValueError, match="at most 8"):
        parse_concepts(",".join(str(i) for i in range(9)))


def test_frames_are_sampled_evenly() -> None:
    assert sample_evenly(list(range(12)), 4) == [0, 4, 7, 11]
    assert sample_evenly([1, 2], 4) == [1, 2]
    assert sample_evenly(list(range(9)), 1) == [4]


def test_frame_time_uses_the_grid() -> None:
    assert frame_time(1, GRID) == 60.0
    assert frame_time(5, GRID) == 100.0
    assert frame_time(5, {}) is None


def test_sam3_segments_each_concept_on_sampled_frames() -> None:
    models = FakeModels({"person": _result(2), "microphone": _result(0)})
    ctx = _ctx(models, {"model": SAM3, "concepts": "person, microphone", "maxFrames": 2})
    out = handler.__wrapped__(ctx, NodeInput(data=GRID))
    seg = out.data["segmentation"]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="segmentation", label="sam3")
    assert len(models.submits) == 4  # 2 frames x 2 concepts
    assert {s["text"] for s in models.submits} == {"person", "microphone"}
    first = models.submits[0]
    assert first["image"] == {"kind": "url", "url": "https://signed/pipe/" + FRAMES[0]}
    assert first["options"] == {"maxInstances": 20}
    # Everything is submitted before anything is polled.
    assert [o.split(":")[0] for o in models.order[:4]] == ["submit"] * 4
    assert seg["segmentationModel"] == SAM3["providerModelId"]
    assert seg["segmentationPrompt"] == "person, microphone"
    assert seg["segmentationFrameCount"] == 2
    assert seg["segmentationInstanceCount"] == 4
    assert seg["segmentationConcepts"] == ["person"]
    frame = seg["segmentationFrames"][1]
    assert frame["frame"] == 12 and frame["timeSeconds"] == 170.0
    assert frame["imageUri"] == "s3://pipe/" + FRAMES[11]
    assert (frame["width"], frame["height"]) == (1280, 720)
    assert frame["instances"][0] == {
        "concept": "person",
        "score": 0.9,
        "box": {"x": 0, "y": 5, "width": 100, "height": 200},
        "maskUri": "s3://media/jobs/j/mask-0.png",
        "area": 1000,
    }


def test_sam2_with_no_prompt_segments_everything_on_the_asset_image() -> None:
    models = FakeModels()
    assets = FakeAssets()
    ctx = _ctx(models, {"model": SAM2, "maxInstances": 5}, assets)
    out = handler.__wrapped__(ctx, NodeInput(data={"assetId": "a-1"}))
    assert assets.calls == [("a-1", ("proxy/viewing", "still/thumbnail", "source/original"))]
    (submit,) = models.submits
    # A cookie-gated delivery URL is never sent: the underlying object is presigned.
    assert submit["image"] == {"kind": "url", "url": "https://signed/media/thumbs/a-1.jpg"}
    assert "text" not in submit and "boxes" not in submit
    assert submit["options"] == {"maxInstances": 5}
    assert_output_matches_manifest(
        out.data, _MANIFEST, handle="segmentation", label="sam2, no prompt"
    )
    seg = out.data["segmentation"]
    assert seg["segmentationPrompt"] == "everything"
    assert seg["segmentationConcepts"] == []
    assert seg["segmentationFrames"][0]["imageUri"] == "s3://media/thumbs/a-1.jpg"


def test_boxes_and_threshold_are_passed_through() -> None:
    models = FakeModels()
    ctx = _ctx(
        models,
        {"model": SAM2, "boxes": '[{"x":1,"y":2,"width":3,"height":4}]', "threshold": 0.7},
        FakeAssets(),
    )
    out = handler.__wrapped__(ctx, NodeInput(data={"assetId": "a-1"}))
    assert models.submits[0]["boxes"] == [{"x": 1, "y": 2, "width": 3, "height": 4}]
    assert models.submits[0]["options"] == {"maxInstances": 20, "threshold": 0.7}
    assert out.data["segmentation"]["segmentationPrompt"] == "boxes"


def test_a_failed_job_is_reported_on_its_frame_and_does_not_fail_the_step() -> None:
    models = FakeModels({"person": _result(1), "screen": "endpoint error"})
    ctx = _ctx(models, {"model": SAM3, "concepts": "person, screen", "maxFrames": 1})
    seg = handler.__wrapped__(ctx, NodeInput(data=GRID)).data["segmentation"]
    frame = seg["segmentationFrames"][0]
    assert frame["instanceCount"] == 1
    assert frame["errors"] == [{"concept": "screen", "message": "endpoint error"}]


def test_every_job_failing_fails_the_step() -> None:
    models = FakeModels({"person": "no capacity"})
    ctx = _ctx(models, {"model": SAM3, "concepts": "person", "maxFrames": 1})
    with pytest.raises(RuntimeError, match="every segmentation job failed: no capacity"):
        handler.__wrapped__(ctx, NodeInput(data=GRID))


@pytest.mark.parametrize(
    "config, match",
    [
        ({}, "'model' config field is required"),
        ({"model": SAM3, "maxFrames": 17}, "maxFrames"),
        ({"model": SAM3, "maxInstances": 0}, "maxInstances"),
        ({"model": SAM3, "threshold": 2}, "threshold"),
        ({"model": SAM3, "boxes": '{"x": 1}'}, "boxes"),
    ],
)
def test_bad_config_is_refused_before_any_job(config, match) -> None:
    models = FakeModels()
    with pytest.raises(ValueError, match=match):
        handler.__wrapped__(_ctx(models, config), NodeInput(data=GRID))
    assert models.submits == []


def test_no_frames_and_no_asset_is_refused() -> None:
    with pytest.raises(ValueError, match="no frames upstream and no asset"):
        handler.__wrapped__(_ctx(FakeModels(), {"model": SAM2}), NodeInput(data={}))


def test_the_output_matches_the_namespace_fields() -> None:
    seg = build_segmentation(
        model_label="m", prompt="everything", targets=[{"frame": None}], jobs={}, plan=[]
    )
    assert set(seg) == {
        "segmentationModel",
        "segmentationPrompt",
        "segmentationInstanceCount",
        "segmentationFrameCount",
        "segmentationConcepts",
        "segmentationFrames",
        "analyzedAt",
    }
