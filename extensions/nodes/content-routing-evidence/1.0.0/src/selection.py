"""Frame selection for ``content-routing-evidence`` (the sixteen-frame target).

Ingest gives every video a 1 fps, 320 px JPEG filmstrip (``still/filmstrip``), so coverage is
dense and the job is to PICK, not to extract: for each of 16 normalised positions, look at the
frames within ±``window_seconds`` and choose the best one by simple, explainable quality gates.
Every rejected candidate is recorded with its reason, so a routing result can be audited back
to the pixels it saw.

Gates (computed on a small grayscale copy, cheap at 320 px):
* ``black``  — mean luma below ``BLACK_LUMA`` or > ``BLACK_FRACTION`` of pixels near black
  (fades, slugs, letterbox-only frames);
* ``flat``   — luma standard deviation below ``FLAT_STD`` (solid colour cards, white flashes);
* ``blur``   — variance of a 4-neighbour Laplacian below ``BLUR_VAR`` (motion smear, defocus);
* ``duplicate`` — dHash within ``DUP_HAMMING`` bits of a frame already chosen (static shots,
  held graphics), so 16 positions are 16 different looks at the content.

The thresholds are initial defaults, not accuracy claims; they are recorded in the manifest
(``SAMPLING_POLICY_VERSION``) so a re-tune is a new policy version rather than silent drift.
Pure functions: the caller supplies frame bytes, this module never touches S3. Lives with the
node (not the middleware): only this node selects frames.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

SAMPLING_POLICY_VERSION: Final = "visual-16-regional/1.0.0"

FRAME_POSITIONS: Final[tuple[float, ...]] = (
    0.02,
    0.07,
    0.13,
    0.19,
    0.25,
    0.31,
    0.38,
    0.44,
    0.50,
    0.57,
    0.64,
    0.71,
    0.78,
    0.85,
    0.92,
    0.97,
)
#: Four temporal regions; A and C are widely separated (the early-decision pair), B and D fill in.
BATCHES: Final[dict[str, tuple[int, ...]]] = {
    "A": (0, 1, 2, 3),
    "B": (4, 5, 6, 7),
    "C": (8, 9, 10, 11),
    "D": (12, 13, 14, 15),
}

BLACK_LUMA: Final = 18.0
BLACK_FRACTION: Final = 0.92
FLAT_STD: Final = 6.0
BLUR_VAR: Final = 25.0
DUP_HAMMING: Final = 6
MIN_USABLE_PER_BATCH: Final = 2


@dataclass
class FrameQuality:
    mean_luma: float
    black_fraction: float
    luma_std: float
    sharpness: float
    dhash: int

    def reject_reason(self) -> str | None:
        if self.mean_luma < BLACK_LUMA or self.black_fraction > BLACK_FRACTION:
            return "black"
        if self.luma_std < FLAT_STD:
            return "flat"
        if self.sharpness < BLUR_VAR:
            return "blur"
        return None

    def score(self) -> float:
        """Higher is better among passing frames: detail first, then tonal range."""
        return self.sharpness + 2.0 * self.luma_std

    def to_dict(self) -> dict[str, Any]:
        return {
            "meanLuma": round(self.mean_luma, 1),
            "blackFraction": round(self.black_fraction, 3),
            "lumaStd": round(self.luma_std, 1),
            "sharpness": round(self.sharpness, 1),
            "dhash": f"{self.dhash:016x}",
        }


def analyze_frame(data: bytes) -> FrameQuality:
    """Quality features from JPEG bytes (Pillow + numpy, imported lazily)."""
    import numpy as np  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    img = Image.open(io.BytesIO(data)).convert("L")
    small = img.resize((160, max(1, round(160 * img.height / max(1, img.width)))))
    a = np.asarray(small, dtype=np.float32)
    lap = -4 * a[1:-1, 1:-1] + a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]
    d = np.asarray(img.resize((9, 8)), dtype=np.int16)
    bits = (d[:, 1:] > d[:, :-1]).flatten()
    dhash = 0
    for b in bits:
        dhash = (dhash << 1) | int(b)
    return FrameQuality(
        mean_luma=float(a.mean()),
        black_fraction=float((a < BLACK_LUMA).mean()),
        luma_std=float(a.std()),
        sharpness=float(lap.var()),
        dhash=dhash,
    )


def _hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


@dataclass
class SelectedFrame:
    target: float
    position_index: int
    batch: str
    frame_index: int | None
    timestamp_seconds: float | None
    uri: str | None
    quality: dict[str, Any] | None
    rejected: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "positionIndex": self.position_index,
            "batch": self.batch,
            "frameIndex": self.frame_index,
            "timestampSeconds": self.timestamp_seconds,
            "uri": self.uri,
            "quality": self.quality,
            "rejected": self.rejected,
        }


def candidate_indices(
    target: float, frame_count: int, interval_seconds: float, window_seconds: float
) -> list[int]:
    """Frame indices within ±window of the target, nearest first (ties prefer earlier)."""
    if frame_count <= 0:
        return []
    centre = min(frame_count - 1, max(0, round(target * (frame_count - 1))))
    radius = max(0, int(round(window_seconds / max(interval_seconds, 1e-6))))
    out = [centre]
    for k in range(1, radius + 1):
        for idx in (centre - k, centre + k):
            if 0 <= idx < frame_count:
                out.append(idx)
    return out


#: The second tier's denser set: 32 positions for two 4x4 contact sheets, ±2 s windows
#: (the configuration evaluated as the escalation tier).
SHEET_POSITIONS: Final[tuple[float, ...]] = tuple(
    round(0.02 + i * (0.96 / 31), 4) for i in range(32)
)
SHEET_WINDOW_SECONDS: Final = 2.0


def select_evidence(
    *,
    frame_count: int,
    interval_seconds: float,
    frame_uri: Callable[[int], str],
    fetch: Callable[[str], bytes],
    window_seconds: float = 3.0,
    positions: Sequence[float] = FRAME_POSITIONS,
) -> list[SelectedFrame]:
    """Choose one frame per position. ``fetch`` reads bytes for a URI (the caller does I/O)."""
    chosen_hashes: list[int] = []
    out: list[SelectedFrame] = []
    batch_of = {i: b for b, idxs in BATCHES.items() for i in idxs}
    for i, target in enumerate(positions):
        rejected: list[dict[str, Any]] = []
        best: tuple[float, int, FrameQuality] | None = None
        for idx in candidate_indices(target, frame_count, interval_seconds, window_seconds):
            uri = frame_uri(idx)
            try:
                q = analyze_frame(fetch(uri))
            except Exception as exc:  # unreadable frame: record it, keep looking
                rejected.append({"frameIndex": idx, "reason": f"unreadable: {type(exc).__name__}"})
                continue
            reason = q.reject_reason()
            if reason is None and any(_hamming(q.dhash, h) <= DUP_HAMMING for h in chosen_hashes):
                reason = "duplicate"
            if reason is not None:
                rejected.append({"frameIndex": idx, "reason": reason})
                continue
            if best is None or q.score() > best[0]:
                best = (q.score(), idx, q)
        # Positions beyond the 16 batch slots (a denser sampling) belong to no batch.
        batch = batch_of.get(i, "")
        if best is None:
            out.append(SelectedFrame(target, i, batch, None, None, None, None, rejected))
            continue
        _, idx, q = best
        chosen_hashes.append(q.dhash)
        out.append(
            SelectedFrame(
                target,
                i,
                batch,
                idx,
                round(idx * interval_seconds, 3),
                frame_uri(idx),
                q.to_dict(),
                rejected,
            )
        )
    return out


def batch_frames(selected: Sequence[SelectedFrame]) -> dict[str, list[SelectedFrame]]:
    """Usable frames per batch, in position order."""
    out: dict[str, list[SelectedFrame]] = {b: [] for b in BATCHES}
    for f in selected:
        if f.uri is not None and f.batch in out:
            out[f.batch].append(f)
    return out


def manifest(
    asset_id: str,
    tenant_id: str,
    filmstrip: dict[str, Any],
    duration_seconds: float,
    selected: Sequence[SelectedFrame],
) -> dict[str, Any]:
    """The evidence manifest."""
    batches = batch_frames(selected)
    return {
        "manifestVersion": "1.0",
        "assetId": asset_id,
        "tenantId": tenant_id,
        "filmstrip": filmstrip,
        "durationSeconds": duration_seconds,
        "samplingPolicyVersion": SAMPLING_POLICY_VERSION,
        "gates": {
            "blackLuma": BLACK_LUMA,
            "blackFraction": BLACK_FRACTION,
            "flatStd": FLAT_STD,
            "blurVar": BLUR_VAR,
            "dupHamming": DUP_HAMMING,
        },
        "frames": [f.to_dict() for f in selected],
        "batches": {
            b: {"usableFrames": len(fs), "complete": len(fs) >= MIN_USABLE_PER_BATCH}
            for b, fs in batches.items()
        },
    }
