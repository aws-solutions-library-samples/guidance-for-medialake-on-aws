"""Our preprocessing must be BIT-IDENTICAL to the reference implementation's.

The design makes the acceptance gate a retrieval test against committed reference vectors.
Those vectors do not exist in this repo, and until they do this is the strongest check
available — and it is a strong one, because preprocessing is where a port silently
diverges. Every distance threshold in `medialake_node_core.shots` was measured through the
reference's exact pixel pipeline, so producing the same tensors is what makes them apply.

The reference functions below are copied VERBATIM from
`states/run_dino_v2_model/lambda_function.py` (Media2Cloud shot-segmentation
`alpha.20260807c`), not imported: that module pulls in ffmpeg and S3 helpers that do not
exist here. Copying is the mechanism — if our transcription drifts from it, the arrays stop
matching and this fails.

Bit-identical, not approximately equal. A tolerance here would accept a different
resampling filter, and the whole risk being managed is a change too small to see and large
enough to move every threshold.

"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

_MODULE_PATH = Path(__file__).resolve().parents[1] / "src" / "preprocess.py"
_spec = importlib.util.spec_from_file_location("onnx_preprocess_ref", _MODULE_PATH)
assert _spec is not None and _spec.loader is not None
ours = importlib.util.module_from_spec(_spec)
sys.modules["onnx_preprocess_ref"] = ours
_spec.loader.exec_module(ours)

# ─────────────────────────────────────────────────────────────────────────────
# REFERENCE — verbatim. Do not tidy, rename, or "improve" anything below.
# ─────────────────────────────────────────────────────────────────────────────
_DINO_INPUT_SIZE = 224
_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def _ref_preprocess_frame(frame, geometry="letterbox"):
    if isinstance(frame, np.ndarray):
        img = Image.fromarray(frame)
    else:
        img = Image.open(frame).convert("RGB")
    S = _DINO_INPUT_SIZE

    if img.size != (S, S):
        w, h = img.size
        if geometry == "squeeze":
            img = img.resize((S, S), Image.LANCZOS)
        elif geometry == "crop":
            scale = S / min(w, h)
            nw, nh = round(w * scale), round(h * scale)
            img = img.resize((nw, nh), Image.LANCZOS)
            left = (nw - S) // 2
            top = (nh - S) // 2
            img = img.crop((left, top, left + S, top + S))
        else:  # letterbox
            scale = S / max(w, h)
            nw, nh = round(w * scale), round(h * scale)
            img = img.resize((nw, nh), Image.LANCZOS)
            canvas = Image.new("RGB", (S, S), (0, 0, 0))
            canvas.paste(img, ((S - nw) // 2, (S - nh) // 2))
            img = canvas

    arr = np.array(img, dtype=np.float32) / 255.0
    arr = (arr - _IMAGENET_MEAN) / _IMAGENET_STD
    return np.ascontiguousarray(arr.transpose(2, 0, 1)[np.newaxis])


def _ref_analyze_frame(frame, blk_pix_thr, blk_cov_pct, blk_ent_max, blk_bright_max):
    if isinstance(frame, np.ndarray):
        img = frame.astype(np.float32)
    else:
        img = np.array(Image.open(frame).convert("RGB"), dtype=np.float32)
    luma = 0.2126 * img[:, :, 0] + 0.7152 * img[:, :, 1] + 0.0722 * img[:, :, 2]
    total = luma.size

    u8 = np.clip(luma, 0, 255).astype(np.uint8).ravel()
    counts = np.bincount(u8, minlength=256).astype(np.float64)
    probs = counts[counts > 0] / total
    entropy = round(float(-np.sum(probs * np.log2(probs))), 4)

    tol = blk_pix_thr * 255.0
    if int(np.sum(luma < tol)) < (blk_cov_pct / 100.0) * total:
        return False, entropy
    if float(np.max(luma)) >= blk_bright_max:
        return False, entropy
    is_black = entropy < blk_ent_max
    return is_black, entropy


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures spanning the shapes and contents that exercise every branch:
# wide, tall, square, already-224, odd/non-even dimensions, and extreme aspect.
# ─────────────────────────────────────────────────────────────────────────────
SHAPES = [
    (1920, 1080),  # 16:9 broadcast, the common case
    (1280, 720),
    (640, 480),  # 4:3
    (480, 640),  # portrait — exercises max() vs min() on the other axis
    (224, 224),  # the untouched-passthrough branch
    (321, 197),  # odd dimensions — exercises round() on both axes
    (100, 400),  # extreme aspect — largest pad area
]
CONTENTS = ["noise", "gradient", "black", "titlecard", "flat"]
GEOMETRIES = ["letterbox", "crop", "squeeze"]


def _jpeg(width: int, height: int, kind: str) -> bytes:
    rng = np.random.default_rng(1234 + width * height)
    if kind == "noise":
        arr = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
    elif kind == "gradient":
        arr = np.zeros((height, width, 3), dtype=np.uint8)
        arr[:, :, 0] = np.linspace(0, 255, width, dtype=np.float32)[None, :]
        arr[:, :, 1] = np.linspace(0, 255, height, dtype=np.float32)[:, None]
        arr[:, :, 2] = 128
    elif kind == "black":
        arr = np.zeros((height, width, 3), dtype=np.uint8)
    elif kind == "titlecard":
        arr = np.zeros((height, width, 3), dtype=np.uint8)
        arr[height // 2 - 3 : height // 2 + 3, width // 2 - 20 : width // 2 + 20] = 255
    else:
        arr = np.full((height, width, 3), 200, dtype=np.uint8)
    buffer = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


@pytest.mark.parametrize("shape", SHAPES, ids=lambda s: f"{s[0]}x{s[1]}")
@pytest.mark.parametrize("content", CONTENTS)
@pytest.mark.parametrize("geometry", GEOMETRIES)
def test_the_tensor_is_bit_identical_to_the_reference(
    shape: tuple[int, int], content: str, geometry: str
) -> None:
    data = _jpeg(shape[0], shape[1], content)
    mine = ours.preprocess_frame(data, geometry)
    theirs = _ref_preprocess_frame(io.BytesIO(data), geometry)
    assert mine.shape == theirs.shape
    assert mine.dtype == theirs.dtype
    assert np.array_equal(mine, theirs), (
        f"preprocessing diverged from the reference for {shape} {content} {geometry}; "
        f"max|delta|={float(np.abs(mine - theirs).max()):.3e}. Any difference moves the "
        "embedding distribution every threshold in medialake_node_core.shots was measured on."
    )


@pytest.mark.parametrize("shape", SHAPES, ids=lambda s: f"{s[0]}x{s[1]}")
@pytest.mark.parametrize("content", CONTENTS)
def test_black_detection_and_entropy_match_the_reference(
    shape: tuple[int, int], content: str
) -> None:
    data = _jpeg(shape[0], shape[1], content)
    mine = ours.analyze_frame(ours.decode_frame(data))
    theirs = _ref_analyze_frame(io.BytesIO(data), 0.04, 99.5, 0.20, 30.0)
    assert mine == theirs, (
        f"black/entropy diverged for {shape} {content}: ours={mine} reference={theirs}"
    )
