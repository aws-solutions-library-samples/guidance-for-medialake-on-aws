"""Frame preprocessing — the calibrated half of shot embedding.

Turns a JPEG frame into the normalized square float32 tensor the embedding model expects,
and decides whether the frame is black. Every dimension and constant comes from
`medialake_node_core.shots`, so this file names no model — which is what keeps "adding a
model is one registry entry and one construct call" true.

**This file is a transcription, not a design.** Every number and every operation comes
from the reference implementation this pipeline is a port of
(`states/run_dino_v2_model/lambda_function.py::_preprocess_frame` and `::_analyze_frame`,
Media2Cloud shot-segmentation `alpha.20260807c`). The constants live in
`medialake_node_core.shots` next to the distance thresholds they were measured with, and
are imported rather than restated.

Why this is the most dangerous file in the feature
--------------------------------------------------
Getting it wrong does not raise. A bilinear resize instead of LANCZOS, a grey pad instead
of black, normalizing before scaling instead of after — each produces 384 finite,
plausible numbers, and each shifts the embedding distribution that
`COSDIST_THRESHOLD = 0.10` and every other threshold in `shots` was measured against. The
symptom is shots that are subtly wrong, with nothing in any log and nothing detectable
from the output. `shots`'s own module docstring says exactly this about the geometry.

So the operations are in the reference's order, the filter and pad colour are named
constants rather than literals, and the tests assert the arithmetic rather than only the
output shape.

"""

from __future__ import annotations

import io
from typing import Any

import numpy as np
from medialake_node_core import shots
from PIL import Image

#: Geometries the reference offers. `letterbox` is the calibrated one; the other two are
#: accepted because the route's contract exposes them, and each is a documented way to
#: de-calibrate every threshold in `shots`.
GEOMETRY_LETTERBOX = "letterbox"
GEOMETRY_SQUEEZE = "squeeze"
GEOMETRY_CROP = "crop"
GEOMETRIES = (GEOMETRY_LETTERBOX, GEOMETRY_SQUEEZE, GEOMETRY_CROP)

_MEAN = np.array(shots.IMAGENET_MEAN, dtype=np.float32)
_STD = np.array(shots.IMAGENET_STD, dtype=np.float32)
_LUMA = shots.LUMA_WEIGHTS_RGB


def _resample_filter() -> int:
    """Resolve the calibrated resampling filter on this Pillow.

    Looked up by NAME from `shots.EMBED_RESAMPLE_FILTER` rather than hard-coded, so the
    calibration constant and the code cannot disagree — and so a Pillow that no longer
    exposes it fails loudly here instead of silently resampling differently.
    """
    name = shots.EMBED_RESAMPLE_FILTER
    resampling = getattr(Image, "Resampling", Image)
    filter_value = getattr(resampling, name, None)
    if filter_value is None:
        filter_value = getattr(Image, name, None)
    if filter_value is None:
        raise RuntimeError(
            f"Pillow does not expose the calibrated resampling filter {name!r}. "
            "Every distance threshold in medialake_node_core.shots was measured with it, "
            "so falling back to another filter would de-calibrate them silently."
        )
    return int(filter_value)


def decode_frame(data: bytes) -> Image.Image:
    """Decode JPEG bytes to RGB.

    `convert("RGB")` unconditionally, matching the reference: a greyscale or CMYK frame
    would otherwise reach `np.array` with the wrong channel count and either crash on the
    normalization broadcast or, worse, broadcast successfully against a 3-vector.
    """
    return Image.open(io.BytesIO(data)).convert("RGB")


def resize_to_geometry(img: Image.Image, geometry: str) -> Image.Image:
    """Resize `img` to the model's square input under `geometry`.

    Reference behaviour, preserved exactly:

    * **letterbox** — scale by `224 / max(w, h)` so the whole frame fits, then paste it
      centred on a black 224x224 canvas. Nothing is discarded.
    * **crop** — scale by `224 / min(w, h)`, then centre-crop. Discards the periphery.
    * **squeeze** — resize straight to 224x224, ignoring aspect ratio.

    A frame already exactly 224x224 is returned untouched, which is the reference's
    `if img.size != (S, S)` guard: resampling an image to its own size is not a no-op for
    a windowed filter, so re-running it would move the values.
    """
    if geometry not in GEOMETRIES:
        raise ValueError(f"unknown geometry {geometry!r}; expected one of {', '.join(GEOMETRIES)}")

    size = shots.DINO_INPUT_SIZE
    if img.size == (size, size):
        return img

    width, height = img.size
    resample = _resample_filter()

    if geometry == GEOMETRY_SQUEEZE:
        return img.resize((size, size), resample)

    if geometry == GEOMETRY_CROP:
        scale = size / min(width, height)
        new_w, new_h = round(width * scale), round(height * scale)
        scaled = img.resize((new_w, new_h), resample)
        left = (new_w - size) // 2
        top = (new_h - size) // 2
        return scaled.crop((left, top, left + size, top + size))

    # letterbox
    scale = size / max(width, height)
    new_w, new_h = round(width * scale), round(height * scale)
    scaled = img.resize((new_w, new_h), resample)
    canvas = Image.new("RGB", (size, size), shots.LETTERBOX_PAD_RGB)
    canvas.paste(scaled, ((size - new_w) // 2, (size - new_h) // 2))
    return canvas


def to_tensor(img: Image.Image) -> np.ndarray:
    """Normalize an RGB 224x224 image to a `[1, 3, 224, 224]` float32 tensor.

    Order is load-bearing and matches the reference: scale to 0..1 FIRST, then subtract
    the ImageNet mean and divide by the std. Doing it in the other order applies
    fractional constants to 0..255 data and produces a plausible tensor with the wrong
    distribution.
    """
    arr = np.array(img, dtype=np.float32) / 255.0
    arr = (arr - _MEAN) / _STD
    return np.ascontiguousarray(arr.transpose(2, 0, 1)[np.newaxis])


def preprocess_frame(data: bytes, geometry: str) -> np.ndarray:
    """Decode, resize under `geometry`, and normalize — one frame, one tensor."""
    return to_tensor(resize_to_geometry(decode_frame(data), geometry))


def analyze_frame(img: Image.Image) -> tuple[bool, float]:
    """Return `(is_black, luma_entropy)` for a decoded frame.

    Entropy is always computed: `shots` uses it to tell a SYNC POP (monochrome-solid)
    from a FLASH FRAME, so it is useful even when the frame is plainly not black.

    Black requires ALL THREE reference conditions, and the third is the one that earns
    its keep: a title card on black passes the coverage test and fails the
    brightest-pixel test, so it stays `content` instead of being swallowed as black.
    """
    arr = np.array(img, dtype=np.float32)
    luma = _LUMA[0] * arr[:, :, 0] + _LUMA[1] * arr[:, :, 1] + _LUMA[2] * arr[:, :, 2]
    total = luma.size

    counts = np.bincount(np.clip(luma, 0, 255).astype(np.uint8).ravel(), minlength=256)
    probs = counts[counts > 0].astype(np.float64) / total
    entropy = round(float(-np.sum(probs * np.log2(probs))), 4)

    dark = int(np.sum(luma < shots.BLACK_PIXEL_THRESHOLD * 255.0))
    if dark < (shots.BLACK_COVERAGE_PCT / 100.0) * total:
        return False, entropy
    if float(np.max(luma)) >= shots.BLACK_MAX_BRIGHT_PIXEL:
        return False, entropy
    return entropy < shots.BLACK_ENTROPY_MAX, entropy


def preprocess_and_analyze(data: bytes, geometry: str) -> tuple[np.ndarray, bool, float]:
    """Both halves from ONE decode.

    The reference explicitly accepts a pre-decoded array to avoid decoding each frame
    twice — once for the tensor and once for the luma analysis. At 256 frames a call that
    second decode is pure cost, so the decode happens here and both consumers share it.
    """
    img = decode_frame(data)
    is_black, entropy = analyze_frame(img)
    return to_tensor(resize_to_geometry(img, geometry)), is_black, entropy


def stack_batches(tensors: list[np.ndarray], subbatch: int | None = None) -> Any:
    """Yield `[n, 3, 224, 224]` tensors of at most `subbatch` frames.

    The request cap (`shots.MAX_EMBED_BATCH`, 256) and the tensor cap
    (`shots.EMBED_SUBBATCH`, 16) are different limits: 256 frames in one float32 tensor
    is ~154 MB before activations. The reference chunks at 16 however many frames it was
    handed, so the split is part of the port rather than an optimization.
    """
    size = subbatch or shots.EMBED_SUBBATCH
    for start in range(0, len(tensors), size):
        yield np.concatenate(tensors[start : start + size])
