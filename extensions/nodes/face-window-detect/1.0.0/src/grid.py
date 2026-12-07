"""Grid-packed ``DetectFaces`` over a run's frames (copied from ``face-detect`` 1.0.0).

``DetectFaces`` is billed per image, so 30 frames are packed into one 1920x1080 canvas
(``node_middleware.faces.build_grid_plan``) and detected in one call. The call returns at
most the 100 largest faces per image and does not say when it truncated, so a grid that
returns :data:`GRID_TRUNCATION_WATERMARK` (80) or more faces is re-run at half density,
down to single frames. Each detection is mapped back onto its source frame by its centre
(``cell_for_canvas_box``) and un-letterboxed (``unmap_grid_box``). Nodes share no source,
so this is a copy of ``face-detect``'s packing, adapted to frames keyed by time.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from node_middleware.faces import (
    GRID_MAX_CELLS,
    GRID_TRUNCATION_WATERMARK,
    BoundingBox,
    build_grid_plan,
    cell_for_canvas_box,
    unmap_grid_box,
)

CANVAS_WIDTH = 1920
CANVAS_HEIGHT = 1080


@dataclass
class Frame:
    """One decoded ``faces`` frame: its grid time and the pyvips image."""

    t_ms: int
    image: Any


@dataclass
class Stats:
    calls: int = 0
    truncation_retries: int = 0


def detection_row(t_ms: int, box: BoundingBox, face: dict[str, Any], height_px: int) -> dict[str, Any]:
    """One detection on its source frame: box, pose and the quality signals."""
    pose = face.get("Pose") or {}
    quality = face.get("Quality") or {}
    return {
        "t_ms": int(t_ms),
        "box": box.to_rekognition(),
        "confidence": float(face.get("Confidence") or 0.0),
        "yaw": float(pose.get("Yaw") or 0.0),
        "pitch": float(pose.get("Pitch") or 0.0),
        "sharpness": float(quality.get("Sharpness") or 0.0),
        "height_px": round(box.height * float(height_px), 1),
    }


def detect(
    frames: list[Frame],
    detect_faces: Any,
    encode_jpeg: Any,
    compose_grid: Any,
    stats: Stats,
    *,
    log: Any,
) -> list[dict[str, Any]]:
    """Every detection over ``frames`` (``detect_faces(bytes) -> FaceDetails``)."""
    out: list[dict[str, Any]] = []
    for start in range(0, len(frames), GRID_MAX_CELLS):
        _detect_recursive(
            frames[start : start + GRID_MAX_CELLS], detect_faces, encode_jpeg, compose_grid, stats, out, log
        )
    return out


def _detect_recursive(
    frames: list[Frame],
    detect_faces: Any,
    encode_jpeg: Any,
    compose_grid: Any,
    stats: Stats,
    out: list[dict[str, Any]],
    log: Any,
) -> None:
    if not frames:
        return
    if len(frames) == 1:
        frame = frames[0]
        stats.calls += 1
        for face in detect_faces(encode_jpeg(frame.image)):
            box = BoundingBox.from_rekognition(face.get("BoundingBox") or {})
            out.append(detection_row(frame.t_ms, box, face, frame.image.height))
        return
    # Grid cells are keyed by position, so a time stands in for the frame index.
    plan = build_grid_plan(
        [f.t_ms for f in frames],
        canvas_width=CANVAS_WIDTH,
        canvas_height=CANVAS_HEIGHT,
        max_cells=max(GRID_MAX_CELLS, len(frames)),
    )
    canvas = compose_grid([f.image for f in frames], plan, CANVAS_WIDTH, CANVAS_HEIGHT)
    stats.calls += 1
    faces = detect_faces(encode_jpeg(canvas))
    if len(faces) >= GRID_TRUNCATION_WATERMARK:
        stats.truncation_retries += 1
        half = max(1, len(frames) // 2)
        log.warning(
            "face-window-detect: a grid returned %s faces; re-detecting at half density",
            len(faces),
        )
        _detect_recursive(frames[:half], detect_faces, encode_jpeg, compose_grid, stats, out, log)
        _detect_recursive(frames[half:], detect_faces, encode_jpeg, compose_grid, stats, out, log)
        return
    by_time = {f.t_ms: f for f in frames}
    for face in faces:
        canvas_box = BoundingBox.from_rekognition(face.get("BoundingBox") or {})
        cell = cell_for_canvas_box(canvas_box, plan)
        if cell is None or cell.frame_index not in by_time:
            continue
        frame = by_time[cell.frame_index]
        box = unmap_grid_box(
            canvas_box,
            cell,
            plan,
            frame_width=frame.image.width,
            frame_height=frame.image.height,
        )
        out.append(detection_row(frame.t_ms, box, face, frame.image.height))
