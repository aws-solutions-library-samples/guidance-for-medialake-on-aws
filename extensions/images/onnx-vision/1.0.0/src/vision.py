"""Pure preprocessing and post-processing for the onnx-vision handler (no AWS, no ONNX).

The preprocessing is the Hugging Face image processor's, read from the bundle's
``preprocessor_config.json``: convert to RGB, resize to ``size`` (``height``/``width``, or
``shortest_edge`` then a centre crop to ``crop_size``), rescale by ``rescale_factor``,
normalize by ``image_mean``/``image_std`` when ``do_normalize``, then NCHW float32.

Detection boxes come out normalized to the model input as centre x, centre y, width,
height. The resize is a plain stretch (no padding), so a normalized box maps to the source
image by its own width and height.
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image

#: Hugging Face's ``resample`` integers are PIL's.
_RESAMPLE = {0: Image.Resampling.NEAREST, 2: Image.Resampling.BILINEAR, 3: Image.Resampling.BICUBIC}

#: Detection heads whose class scores are independent sigmoids (no "no object" class).
SIGMOID_DETECTORS = frozenset(
    {"RTDetrForObjectDetection", "RtDetrV2ForObjectDetection", "DFineForObjectDetection"}
)
#: Detection heads that softmax over the labels plus a final "no object" class.
SOFTMAX_DETECTORS = frozenset({"DetrForObjectDetection", "YolosForObjectDetection"})

MAX_IMAGE_PIXELS = 40_000_000
MAX_TOP_K = 20


class VisionRequestError(ValueError):
    """The caller's fault (a bad image or option): answered 422, never retried."""


@dataclass(frozen=True)
class Preprocessor:
    height: int
    width: int
    crop: tuple[int, int] | None
    shortest_edge: int | None
    rescale: float | None
    mean: tuple[float, float, float] | None
    std: tuple[float, float, float] | None
    resample: Any

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> Preprocessor:
        size = config.get("size")
        shortest: int | None = None
        if isinstance(size, dict) and "height" in size and "width" in size:
            height, width = int(size["height"]), int(size["width"])
        elif isinstance(size, dict) and size.get("shortest_edge"):
            shortest = int(size["shortest_edge"])
            height = width = shortest
        elif isinstance(size, int):
            height = width = size
        else:
            raise ValueError(f"preprocessor_config.json size {size!r} is not supported")
        crop = None
        crop_size = config.get("crop_size")
        if config.get("do_center_crop") and isinstance(crop_size, dict):
            crop = (int(crop_size["height"]), int(crop_size["width"]))
        rescale = (
            float(config.get("rescale_factor", 1 / 255)) if config.get("do_rescale", True) else None
        )
        normalize = config.get("do_normalize", True)
        mean = tuple(config["image_mean"]) if normalize and config.get("image_mean") else None
        std = tuple(config["image_std"]) if normalize and config.get("image_std") else None
        resample = _RESAMPLE.get(int(config.get("resample", 2)), Image.Resampling.BILINEAR)
        return cls(height, width, crop, shortest, rescale, mean, std, resample)  # type: ignore[arg-type]


def decode(data: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_IMAGE_PIXELS:
            raise VisionRequestError(
                f"the image is {img.width}x{img.height}; the limit is {MAX_IMAGE_PIXELS} pixels"
            )
        return img.convert("RGB")
    except VisionRequestError:
        raise
    except Exception as exc:  # noqa: BLE001 - Pillow raises many types for a bad image
        raise VisionRequestError(f"the image cannot be decoded: {exc}") from exc


def to_tensor(img: Image.Image, pre: Preprocessor) -> np.ndarray:
    if pre.shortest_edge:
        scale = pre.shortest_edge / min(img.width, img.height)
        img = img.resize(
            (max(1, round(img.width * scale)), max(1, round(img.height * scale))), pre.resample
        )
    else:
        img = img.resize((pre.width, pre.height), pre.resample)
    if pre.crop:
        ch, cw = pre.crop
        left, top = (img.width - cw) // 2, (img.height - ch) // 2
        img = img.crop((left, top, left + cw, top + ch))
    arr = np.asarray(img, dtype=np.float32)
    if pre.rescale is not None:
        arr = arr * pre.rescale
    if pre.mean is not None and pre.std is not None:
        arr = (arr - np.array(pre.mean, dtype=np.float32)) / np.array(pre.std, dtype=np.float32)
    return arr.transpose(2, 0, 1)[None, ...].astype(np.float32)


def labels_of(config: dict[str, Any], count: int) -> list[str]:
    raw = config.get("id2label") or {}
    labels = [str(raw.get(str(i), raw.get(i, f"LABEL_{i}"))) for i in range(count)]
    return labels


def _softmax(x: np.ndarray, axis: int = -1) -> np.ndarray:
    z = x - x.max(axis=axis, keepdims=True)
    e = np.exp(z)
    return e / e.sum(axis=axis, keepdims=True)


def classify(logits: np.ndarray, labels: list[str], top_k: int) -> list[dict[str, Any]]:
    """Top-k ``{label, score}`` from one image's logits [labels], softmax scores."""
    if logits.ndim != 1 or logits.shape[0] != len(labels):
        raise ValueError(f"logits shape {logits.shape} does not match {len(labels)} labels")
    probs = _softmax(logits.astype(np.float64))
    order = np.argsort(-probs)[:top_k]
    return [{"label": labels[i], "score": round(float(probs[i]), 6)} for i in order]


def detect(
    logits: np.ndarray,
    boxes: np.ndarray,
    labels: list[str],
    architecture: str,
    *,
    threshold: float,
    width: int,
    height: int,
    max_detections: int = 100,
) -> list[dict[str, Any]]:
    """Labelled boxes in source pixels from one image's [queries, labels] and [queries, 4]."""
    if architecture in SIGMOID_DETECTORS:
        probs = 1 / (1 + np.exp(-logits.astype(np.float64)))
    elif architecture in SOFTMAX_DETECTORS:
        probs = _softmax(logits.astype(np.float64))[:, :-1]
    else:
        raise ValueError(f"{architecture} is not a reviewed detection head")
    if probs.shape[1] != len(labels):
        raise ValueError(f"{probs.shape[1]} class scores for {len(labels)} labels")
    best = probs.argmax(axis=1)
    scores = probs[np.arange(probs.shape[0]), best]
    keep = np.argsort(-scores)
    out: list[dict[str, Any]] = []
    for q in keep:
        score = float(scores[q])
        if score < threshold or len(out) >= max_detections:
            break
        cx, cy, w, h = (float(v) for v in boxes[q])
        if not all(math.isfinite(v) for v in (cx, cy, w, h)):
            continue
        x0 = max(0.0, (cx - w / 2) * width)
        y0 = max(0.0, (cy - h / 2) * height)
        x1 = min(float(width), (cx + w / 2) * width)
        y1 = min(float(height), (cy + h / 2) * height)
        if x1 <= x0 or y1 <= y0:
            continue
        out.append(
            {
                "label": labels[int(best[q])],
                "score": round(score, 6),
                "box": {
                    "x": round(x0, 1),
                    "y": round(y0, 1),
                    "width": round(x1 - x0, 1),
                    "height": round(y1 - y0, 1),
                },
            }
        )
    return out
