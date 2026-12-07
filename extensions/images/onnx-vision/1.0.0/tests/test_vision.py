"""onnx-vision preprocessing and post-processing, without ONNX or AWS."""

from __future__ import annotations

import io
import json
import types

import handler
import numpy as np
import pytest
import vision
from PIL import Image


def _png(w: int = 64, h: int = 32, colour=(200, 10, 10)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, format="PNG")
    return buf.getvalue()


def test_the_preprocessor_follows_the_hub_config() -> None:
    pre = vision.Preprocessor.from_config(
        {
            "size": {"height": 8, "width": 4},
            "do_rescale": True,
            "rescale_factor": 1 / 255,
            "do_normalize": True,
            "image_mean": [0.5, 0.5, 0.5],
            "image_std": [0.5, 0.5, 0.5],
        }
    )
    t = vision.to_tensor(vision.decode(_png()), pre)
    assert t.shape == (1, 3, 8, 4) and t.dtype == np.float32
    # Red 200/255 normalized by 0.5/0.5 is about 0.57; blue 10/255 about -0.92.
    assert abs(float(t[0, 0].mean()) - (200 / 255 - 0.5) / 0.5) < 0.02
    assert abs(float(t[0, 2].mean()) - (10 / 255 - 0.5) / 0.5) < 0.02


def test_no_normalize_keeps_rescaled_pixels() -> None:
    pre = vision.Preprocessor.from_config(
        {"size": {"height": 4, "width": 4}, "do_normalize": False}
    )
    t = vision.to_tensor(vision.decode(_png(colour=(255, 0, 0))), pre)
    assert float(t.max()) <= 1.0 and float(t[0, 0].mean()) > 0.99


def test_an_undecodable_image_is_the_callers_fault() -> None:
    with pytest.raises(vision.VisionRequestError):
        vision.decode(b"not an image")


def test_classify_returns_the_top_labels_with_softmax_scores() -> None:
    out = vision.classify(np.array([0.0, 5.0, 1.0]), ["a", "b", "c"], 2)
    assert [o["label"] for o in out] == ["b", "c"]
    assert 0.9 < out[0]["score"] < 1.0


def test_sigmoid_detection_maps_boxes_to_source_pixels() -> None:
    logits = np.array([[4.0, -4.0], [-4.0, -4.0]])  # query 0 is label 0, query 1 is nothing
    boxes = np.array([[0.5, 0.5, 0.5, 0.25], [0.1, 0.1, 0.1, 0.1]])
    out = vision.detect(
        logits,
        boxes,
        ["dog", "cat"],
        "RtDetrV2ForObjectDetection",
        threshold=0.5,
        width=200,
        height=100,
    )
    assert out == [
        {
            "label": "dog",
            "score": round(1 / (1 + np.exp(-4.0)), 6),
            "box": {"x": 50.0, "y": 37.5, "width": 100.0, "height": 25.0},
        }
    ]


def test_softmax_detection_drops_the_no_object_class() -> None:
    logits = np.array([[0.0, 0.0, 9.0]])  # the last column is "no object"
    out = vision.detect(
        logits,
        np.array([[0.5, 0.5, 0.2, 0.2]]),
        ["a", "b"],
        "DetrForObjectDetection",
        threshold=0.3,
        width=10,
        height=10,
    )
    assert out == []


def test_an_unreviewed_detection_head_is_refused() -> None:
    with pytest.raises(ValueError, match="not a reviewed"):
        vision.detect(
            np.zeros((1, 2)),
            np.zeros((1, 4)),
            ["a", "b"],
            "Unknown",
            threshold=0.5,
            width=1,
            height=1,
        )


# ── handler ────────────────────────────────────────────────────────────────


class FakeS3:
    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": io.BytesIO(self.objects[f"s3://{Bucket}/{Key}"])}


def _ready(monkeypatch, task="image-classification", outputs=None):
    session = types.SimpleNamespace(run=lambda names, feed: outputs)
    monkeypatch.setattr(
        handler,
        "_STATE",
        {
            "contract": {
                "task": task,
                "input_name": "pixel_values",
                "output_names": ["logits"]
                if task == "image-classification"
                else ["logits", "pred_boxes"],
                "num_labels": 2,
            },
            "labels": ["dog", "cat"],
            "architecture": "RtDetrV2ForObjectDetection",
            "pre": vision.Preprocessor.from_config({"size": {"height": 4, "width": 4}}),
            "session": session,
            "model_id": "m",
        },
    )


EVENT = {"references": ["s3://b/tenant/t-1/a.png"], "allowedPrefixes": ["s3://b/tenant/t-1/"]}


def test_the_handler_classifies_each_reference(monkeypatch) -> None:
    _ready(monkeypatch, outputs=[np.array([[3.0, 0.0]])])
    out = handler.handler(dict(EVENT, topK=1), s3_client=FakeS3({EVENT["references"][0]: _png()}))
    assert out["task"] == "image-classification" and out["count"] == 1
    (r,) = out["results"]
    assert r["width"] == 64 and r["labels"][0]["label"] == "dog"


def test_the_handler_detects(monkeypatch) -> None:
    _ready(
        monkeypatch,
        "object-detection",
        outputs=[np.array([[[5.0, -5.0]]]), np.array([[[0.5, 0.5, 0.5, 0.5]]])],
    )
    out = handler.handler(EVENT, s3_client=FakeS3({EVENT["references"][0]: _png()}))
    (det,) = out["results"][0]["detections"]
    assert det["label"] == "dog" and det["box"] == {
        "x": 16.0,
        "y": 8.0,
        "width": 32.0,
        "height": 16.0,
    }


@pytest.mark.parametrize(
    "event",
    [
        {"references": ["s3://b/tenant/t-2/a.png"], "allowedPrefixes": ["s3://b/tenant/t-1/"]},
        {"references": [], "allowedPrefixes": ["s3://b/tenant/t-1/"]},
        {"references": ["s3://b/tenant/t-1/a.png"]},
        dict(EVENT, topK=99),
        dict(EVENT, threshold=2),
    ],
)
def test_requests_outside_the_contract_are_refused(monkeypatch, event) -> None:
    _ready(monkeypatch, outputs=[np.array([[1.0, 0.0]])])
    with pytest.raises(vision.VisionRequestError):
        handler.handler(event, s3_client=FakeS3({}))


def test_the_contract_must_name_a_known_task() -> None:
    with pytest.raises(RuntimeError):
        handler.contract_from_env(
            {
                "MEDIALAKE_MODEL_CONTRACT": json.dumps(
                    {
                        "task": "segmentation",
                        "input_name": "x",
                        "output_names": ["y"],
                        "num_labels": 1,
                    }
                )
            }
        )
