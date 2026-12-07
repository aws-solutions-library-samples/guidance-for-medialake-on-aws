"""``face-detect`` — grid-packed detection with a truncation guard.

Runs N× under ``map-items``, once per window from ``face-plan``. The only node in the
face pipeline with native dependencies: libvips (via pyvips) to pack frames into a grid
and numpy for the perceptual hash. Both arrive as the ``imaging-python`` **layer**
 rather than being bundled — a zip node with a layer, not a container, because
these ship inside manylinux wheels and a container would cost a base-image build for no
capability.

**Why pack a grid at all.** ``DetectFaces`` is billed per image. 3,600 sampled frames
per content hour packed 30-to-a-grid is ~120 calls instead of 3,600. That is the
entire cost story of the pipeline, and it is why the grid exists.

**Why the grid cannot be naive.** ``DetectFaces`` returns at most the **100 largest
faces per image** — a documented bound, treated here as an invariant rather than as
tuning. Packing multiplies faces per call, so:

* density is capped at :data:`GRID_MAX_CELLS`;
* a call returning at least :data:`GRID_TRUNCATION_WATERMARK` faces is treated as
  *possibly truncated* and the window is re-processed at **half density**, recursively,
  down to per-frame calls. Crowd scenes cost more calls; they do not silently lose
  faces. ``truncation_retries`` is recorded per window so the cost metric can surface hot
  content.

**Boxes are un-mapped before they leave.** A detection on the canvas is renormalised
onto its source frame, attributed to a cell by its **centre** — a face straddling a
boundary otherwise gets credited to the neighbouring frame, and the crop cut from it
would be of a different second of video.

**The per-frame dHash** is what ``face-track`` uses for cut detection. Computed here
because the decoded frame is already in memory; recomputing it later would mean
re-reading every frame.

"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import write_artifact  # noqa: E402
from node_middleware.faces import (  # noqa: E402
    GRID_MAX_CELLS,
    GRID_TRUNCATION_WATERMARK,
    BoundingBox,
    build_grid_plan,
    cell_for_canvas_box,
    unmap_grid_box,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_WINDOW_DETECTED = "FACE_DETECT_WINDOW_COMPLETE"

#: Canvas the grid is packed onto. 1920x1080 matches the fit-inside bound the frame
#: extraction already applies, so a cell never has to upscale.
CANVAS_WIDTH = 1920
CANVAS_HEIGHT = 1080

#: dHash side. 8x8 over a 9x8 gradient is 64 bits — enough to separate shots and cheap
#: enough to compute on every frame.
DHASH_SIDE = 8

#: Rekognition's own per-image face ceiling. Not configurable: it is their documented
#: behaviour, and the truncation guard is calibrated against it.
DETECT_FACES_LIMIT = 100


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Detect faces across one window's frames and write the ``detect`` artifact.

    Returns:
        NodeOutput with ``detections`` (the artifact reference), ``window_index``,
        ``frame_count``, ``detection_count``, ``truncation_retries`` and
        ``detect_calls``.

    Raises:
        ValueError: on a malformed window payload.
        RuntimeError: when the imaging layer is missing — a node that silently skipped
            detection would report an asset with no faces in it.
    """
    log = ctx.logger or logger
    window = _resolve_window(ctx.config, inputs.data or {})
    asset_id = str(window["asset_id"])
    bucket = str(window["bucket"])
    frame_keys: list[str] = list(window["frame_keys"])
    frame_indices: list[int] = list(window["frame_indices"])

    imaging = _load_imaging()
    frames = _load_frames(ctx, bucket, frame_keys, frame_indices, imaging)

    detections: list[dict[str, Any]] = []
    stats = _DetectStats()
    _detect_recursive(ctx, frames, detections, stats, imaging, log=log)

    hashes = [
        {
            "frame_index": frame.frame_index,
            "key": frame.key,
            "dhash": frame.dhash,
        }
        for frame in frames
    ]

    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="detect",
        items=[*detections, *({"frame_hash": row} for row in hashes)],
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "asset_id": asset_id,
            "window_index": window.get("window_index"),
        },
        # The window index discriminates concurrent Map iterations writing the same
        # stage under the same run. Without it they would overwrite each other's
        # manifest and the Map result would reference one window's parts N times.
        attempt=f"w{int(window.get('window_index') or 0):05d}",
        model_versions={"rekognition_detect_faces": "aws-managed"},
    )

    log.info(
        JOURNAL_WINDOW_DETECTED,
        extra={
            "journal_event": JOURNAL_WINDOW_DETECTED,
            "asset_id": asset_id,
            "window_index": window.get("window_index"),
            "frame_count": len(frames),
            "detection_count": len(detections),
            "truncation_retries": stats.truncation_retries,
            "detect_calls": stats.calls,
            "detections_artifact": reference.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "window_index": window.get("window_index"),
            "detections": reference.to_payload()["artifact"],
            "frame_count": len(frames),
            "detection_count": len(detections),
            # Surfaced, not just logged: the cost metric uses it to find content whose
            # crowding is driving cost, and a Map result is the only place a per-window
            # number can be aggregated without reading every artifact.
            "truncation_retries": stats.truncation_retries,
            "detect_calls": stats.calls,
        }
    )


class _Frame:
    """A decoded frame plus the two things derived from it."""

    __slots__ = ("dhash", "frame_index", "image", "key")

    def __init__(self, frame_index: int, key: str, image: Any, dhash: str) -> None:
        self.frame_index = frame_index
        self.key = key
        self.image = image
        self.dhash = dhash


class _DetectStats:
    __slots__ = ("calls", "truncation_retries")

    def __init__(self) -> None:
        self.calls = 0
        self.truncation_retries = 0


def _detect_recursive(
    ctx: NodeContext,
    frames: list[_Frame],
    out: list[dict[str, Any]],
    stats: _DetectStats,
    imaging: Any,
    *,
    log: Any,
) -> None:
    """Detect over ``frames`` as one grid, halving density on suspected truncation.

    The guard is the whole reason this is recursive. A grid returning
    :data:`GRID_TRUNCATION_WATERMARK` or more faces may have hit Rekognition's 100-face
    ceiling, and there is no flag in the response saying so — the only signal is the
    count. Re-processing at half density is the sole way to find out, and it terminates
    because a single frame cannot be halved.
    """
    if not frames:
        return

    if len(frames) == 1:
        frame = frames[0]
        stats.calls += 1
        response = _detect_faces(ctx, imaging.encode_jpeg(frame.image))
        for face in response:
            out.append(
                _detection_row(
                    frame.frame_index,
                    BoundingBox.from_rekognition(face.get("BoundingBox") or {}),
                    face,
                )
            )
        return

    plan = build_grid_plan(
        [frame.frame_index for frame in frames],
        canvas_width=CANVAS_WIDTH,
        canvas_height=CANVAS_HEIGHT,
        max_cells=max(GRID_MAX_CELLS, len(frames)),
    )
    canvas = imaging.compose_grid(
        [frame.image for frame in frames], plan, CANVAS_WIDTH, CANVAS_HEIGHT
    )
    stats.calls += 1
    faces = _detect_faces(ctx, imaging.encode_jpeg(canvas))

    if len(faces) >= GRID_TRUNCATION_WATERMARK:
        stats.truncation_retries += 1
        half = max(1, len(frames) // 2)
        log.warning(
            "face-detect: grid returned %s faces (watermark %s) — re-processing at "
            "half density. Rekognition returns at most %s faces per image and does "
            "not say when it truncated, so the count is the only signal.",
            len(faces),
            GRID_TRUNCATION_WATERMARK,
            DETECT_FACES_LIMIT,
            extra={"frames": len(frames), "faces": len(faces)},
        )
        _detect_recursive(ctx, frames[:half], out, stats, imaging, log=log)
        _detect_recursive(ctx, frames[half:], out, stats, imaging, log=log)
        return

    by_index = {frame.frame_index: frame for frame in frames}
    for face in faces:
        canvas_box = BoundingBox.from_rekognition(face.get("BoundingBox") or {})
        cell = cell_for_canvas_box(canvas_box, plan)
        if cell is None or cell.frame_index not in by_index:
            # A detection whose centre falls in no cell cannot be attributed to a
            # frame, and guessing would put a crop on the wrong second of video.
            log.warning(
                "face-detect: dropped a detection whose centre fell outside every "
                "grid cell — it cannot be attributed to a source frame",
                extra={"box": canvas_box.to_rekognition()},
            )
            continue
        out.append(
            _detection_row(
                cell.frame_index,
                # The frame's own dimensions are required to undo the letterbox: a frame
                # is scaled to FIT its cell and centred, so a detection on the canvas is
                # relative to that drawn sub-rectangle and not to the whole cell. Without
                # them the box is compressed and shifted, which leaves it plausible and
                # puts the crop off the face — `face-cluster` then failed with
                # "There are no faces in the image", two nodes from the cause.
                unmap_grid_box(
                    canvas_box,
                    cell,
                    plan,
                    frame_width=by_index[cell.frame_index].image.width,
                    frame_height=by_index[cell.frame_index].image.height,
                ),
                face,
            )
        )


def _detection_row(
    frame_index: int, box: BoundingBox, face: dict[str, Any]
) -> dict[str, Any]:
    """One artifact row, in SOURCE-frame coordinates.

    Pose and the two quality signals ride along. Quality is carried but never
    thresholded here: the fairness measurement made absolute quality gates a fairness
    liability, so ranking happens later and relatively, within the asset.
    """
    pose = face.get("Pose") or {}
    quality = face.get("Quality") or {}
    return {
        "frame_index": frame_index,
        "box": box.to_rekognition(),
        "confidence": float(face.get("Confidence") or 0.0),
        "yaw": float(pose.get("Yaw") or 0.0),
        "pitch": float(pose.get("Pitch") or 0.0),
        "roll": float(pose.get("Roll") or 0.0),
        "sharpness": float(quality.get("Sharpness") or 0.0),
        "brightness": float(quality.get("Brightness") or 0.0),
    }


def _detect_faces(ctx: NodeContext, image_bytes: bytes) -> list[dict[str, Any]]:
    import boto3

    client = getattr(ctx, "rekognition", None) or boto3.client("rekognition")
    response = client.detect_faces(
        Image={"Bytes": image_bytes},
        # DEFAULT gives Pose and Quality; the tracking and ranking steps need both,
        # and a second call to get them would double the per-image bill.
        Attributes=["DEFAULT"],
    )
    return list(response.get("FaceDetails") or [])


def _resolve_window(config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """The window descriptor face-plan emitted, from the Map chunk, the input, or config.

    Three shapes, because the payload differs by how this node was invoked:

    * a ``map-items`` chunk iteration, whose input document is
      ``{items, chunk_index, chunk_id, chunk_key, item_range, map_run_id}`` — the
      normal case, and the reason this branch exists at all: the window is inside
      ``items``, not at the top level, so reading the document as a window found no
      ``asset_id`` and every fan-out invocation failed;
    * an explicit ``window`` on the input;
    * the input itself, for a direct single-window wire.
    """
    window = data.get("window") or _chunk_window(data) or data
    if not isinstance(window, dict):
        raise ValueError(
            f"window payload must be an object, got {type(window).__name__}"
        )
    merged = {
        **window,
        **{key: value for key, value in config.items() if value not in (None, "")},
    }

    missing = [
        key
        for key in ("asset_id", "bucket", "frame_keys", "frame_indices")
        if not merged.get(key)
    ]
    if missing:
        raise ValueError(
            f"window payload is missing {', '.join(missing)}; wire this node's input to "
            "face-plan's windows[] through map-items"
        )
    if len(merged["frame_keys"]) != len(merged["frame_indices"]):
        raise ValueError(
            f"window carries {len(merged['frame_keys'])} frame keys but "
            f"{len(merged['frame_indices'])} indices — a mismatch would attribute "
            "detections to the wrong frames"
        )
    return merged


def _chunk_window(data: dict[str, Any]) -> dict[str, Any] | None:
    """The single window in a ``map-items`` chunk document, or None if not a chunk.

    A chunk of more than one window is REFUSED rather than partly processed. This node
    detects one window per invocation — that is what its grid packing, its truncation
    retry and its per-window artifact attempt key are all built around — so a chunk of
    three would have two windows silently dropped, and the missing detections would
    read downstream as an asset where nobody appeared.
    """
    items = data.get("items")
    if not isinstance(items, list):
        return None
    if len(items) != 1:
        raise ValueError(
            f"this chunk carries {len(items)} windows; face-detect processes exactly "
            "one per invocation, so set the map-items chunking to "
            "{strategy: size, chunk_size: 1} — a larger chunk would drop every window "
            "but the first and read downstream as an asset with fewer faces in it"
        )
    entry = items[0]
    return entry if isinstance(entry, dict) else None


def _load_imaging() -> Any:
    """Import the imaging helpers, failing loudly when the layer is absent.

    A node that silently skipped detection would report an asset with no faces in it,
    which is indistinguishable from a correct result on a landscape shot.
    """
    try:
        import imaging  # noqa: PLC0415 - sibling module, resolved via sys.path above

        return imaging
    except ImportError as exc:  # pragma: no cover - layer presence is a deploy concern
        raise RuntimeError(
            "face-detect requires the 'imaging-python' layer (pyvips + numpy). It is "
            "declared in this node's manifest and resolved at provision time; a "
            f"missing layer is a deploy fault, not a runtime one. ({exc})"
        ) from exc


def _load_frames(
    ctx: NodeContext,
    bucket: str,
    keys: list[str],
    indices: list[int],
    imaging: Any,
) -> list[_Frame]:
    """Fetch, decode, and hash each frame once."""
    client = ctx.s3.client
    frames: list[_Frame] = []
    for frame_index, key in zip(indices, keys, strict=True):
        body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        image = imaging.decode(body)
        frames.append(
            _Frame(
                frame_index=int(frame_index),
                key=key,
                image=image,
                dhash=imaging.dhash(image, side=DHASH_SIDE),
            )
        )
    return frames
