"""``face-track`` — cuts, tracks, pose gating and best-frame selection.

Pure Python, one invocation per asset. Consumes every window's ``detect`` artifact and
produces the ``track`` artifact: one row per track, carrying its detections and its
ranked best frames.

Four things happen here, in this order, and the order is the content:

1. **Cut detection** from the per-frame difference hashes. This runs *first* because it
   bounds everything after it: without cuts a track continues across a shot change, and
   two different people who stand in the same part of frame become one track and then
   one identity.
2. **Track assembly** by greedy IoU within shots. Greedy rather than optimal
   assignment: at 1 fps consecutive detections of one person overlap heavily and
   detections of different people rarely do, and where it is genuinely ambiguous the
   cluster step resolves it by vector similarity — a better signal than geometry.
3. **Pose gating** as a partition, not a filter. Frontal faces sort ahead of profiles,
   but a track with only profiles still yields a best frame. Losing a person entirely
   is worse than showing a reviewer an imperfect crop.
4. **Relative quality ranking**, with no absolute floor. This is the quality-ranking fairness
   finding, and it is the one thing in this node that must not be "improved": absolute
   sharpness and brightness windows were removed after measurement on a two-hour
   broadcast (7,327 faces) where the sharpness floor rejected 86.8% of faces and the
   brightness ceiling rejected 47% — "including 98-100% of the LIGHTEST-lit people's
   faces while passing 89% of a dark-skinned anchor's". Ranking within the asset removes
   that measured skin-tone-correlated rejection bias.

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
from node_middleware.artifact_io import (  # noqa: E402
    ArtifactReference,
    read_artifact,
    write_artifact,
)
from node_middleware.faces import (  # noqa: E402
    DEFAULT_FRAME_INTERVAL_SEC,
    config_int,
    config_number,
    TRACK_IOU_THRESHOLD,
    TRACK_MAX_FRAME_GAP,
    BoundingBox,
    Detection,
    assemble_tracks,
    detect_cuts,
    rank_faces_by_quality,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_TRACKS_BUILT = "FACE_TRACK_TRACKS_BUILT"

#: Best frames retained per track. Ten is the number the celebrity vote needs
#: (``NAME_VOTE_MIN_DATAPOINTS``) and the ceiling on what a reviewer is shown; keeping
#: more would grow the artifact without any consumer for the extra rows.
BEST_FRAMES_PER_TRACK = 10

#: dHash bit distance at which the picture is treated as a new shot. 22 of 64 bits.
CUT_HASH_DISTANCE = 22


def _shot_boundaries(config: dict, inputs: NodeInput) -> set[int]:
    """Shot-start frame numbers from a shots lane, if this run has one.

    Accepts the comma-separated form `shot-detect` emits — the same shape `face-plan`'s
    `shotBoundaries` field already takes, so one producer feeds both consumers with no
    adapter and no second format to keep in step.

    Returns an EMPTY set when there is nothing to parse, and tolerates junk inside an
    otherwise-usable list rather than failing the node. The reasoning is asymmetric: a
    shots lane is an OPTIONAL input, so refusing the whole run over a malformed
    boundary list would make an optional enhancement able to break the pipeline it was
    meant to improve. A dropped boundary costs one missed containment cut, which the
    dHash detector may catch anyway and which the cluster step can still reunite.
    """
    raw = config.get("shotBoundaries")
    if raw is None:
        data = inputs.data if isinstance(getattr(inputs, "data", None), dict) else {}
        raw = data.get("shot_boundaries")
    if raw is None:
        return set()

    tokens: list[str] = []
    if isinstance(raw, str):
        tokens = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        tokens = [str(item) for item in raw]

    boundaries: set[int] = set()
    for token in tokens:
        text = str(token).strip()
        if not text:
            continue
        try:
            value = int(text)
        except ValueError:
            continue
        if value >= 0:
            boundaries.add(value)
    return boundaries


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Assemble tracks from every window's detections and write the ``track`` artifact.

    Returns:
        NodeOutput with ``tracks`` (the artifact reference), ``track_count``,
        ``cut_count``, ``detection_count`` and ``frame_interval_sec``.

    Raises:
        ValueError: on a missing asset id or no detection artifacts to read.
        ArtifactIntegrityError: when a window's artifact is not what its producer wrote
            — never absorbed, because a truncated detection set would produce tracks
            that look complete.
    """
    log = ctx.logger or logger
    config = ctx.config
    data = inputs.data or {}

    asset_id = _resolve_asset_id(config, data)
    references = _resolve_detection_references(ctx, config, data)
    if not references:
        raise ValueError(
            "no detection artifacts to read: wire this node's input to the map-items "
            "result of face-detect. An empty reference list is not an asset with no "
            "faces — it is a broken wire, and treating it as the former would publish "
            "an empty appearances lane."
        )

    interval = config_number(
        config,
        "frameIntervalSec",
        config_number(data, "frame_interval_sec", DEFAULT_FRAME_INTERVAL_SEC),
    )

    detections: list[Detection] = []
    frame_hashes: dict[int, str] = {}
    for reference in references:
        for row in read_artifact(ctx.s3.client, reference):
            if "frame_hash" in row:
                entry = row["frame_hash"]
                frame_hashes[int(entry["frame_index"])] = str(entry.get("dhash") or "")
                continue
            detections.append(_detection_from_row(row))

    ordered_hashes = [(index, frame_hashes[index]) for index in sorted(frame_hashes)]
    cuts = set(
        detect_cuts(
            ordered_hashes,
            threshold=config_int(config, "cutHashDistance", CUT_HASH_DISTANCE, minimum=1),
        )
    )

    # SHOT CONTAINMENT. A shot lane, when one exists, contributes
    # its boundaries to the SAME cut set the dHash detector feeds, and `assemble_tracks`
    # already terminates every open track at a cut — so containment needs no new
    # mechanism, only the boundaries.
    #
    # UNIONED, not substituted, and that is the whole decision. The two detectors fail in
    # opposite directions: dHash is a perceptual heuristic on downscaled frames that misses
    # a cut between two similarly-lit shots, while the shot lane is a measured cosine
    # boundary that can be coarser than the frame grid (see the shot pipeline's
    # uncalibrated-grid note). Taking either alone would silently drop the cuts only the
    # other one finds — and a MISSED cut is the expensive direction here: it lets two people
    # who stand in the same part of frame become one track and then one identity. An extra
    # cut merely splits one person's presence into two tracks, which the cluster step
    # reunites by vector similarity.
    #
    # Absent boundaries change nothing: this is additive, so the face pipeline keeps working
    # with no shots lane exactly as before (shots stay OPTIONAL for faces).
    cuts.update(_shot_boundaries(config, inputs))

    tracks = assemble_tracks(
        detections,
        cuts=sorted(cuts),
        iou_threshold=config_number(config, "trackIouThreshold", TRACK_IOU_THRESHOLD),
        max_frame_gap=config_int(
            config, "trackMaxFrameGap", TRACK_MAX_FRAME_GAP, minimum=0
        ),
    )

    best_frames_per_track = config_int(
        config, "bestFramesPerTrack", BEST_FRAMES_PER_TRACK, minimum=1
    )
    rows = [
        _track_row(track, interval=interval, best_frames=best_frames_per_track)
        for track in tracks
    ]

    reference = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="track",
        items=rows,
        producer={"node_id": ctx.node_id, "version": ctx.version, "asset_id": asset_id},
    )

    log.info(
        JOURNAL_TRACKS_BUILT,
        extra={
            "journal_event": JOURNAL_TRACKS_BUILT,
            "asset_id": asset_id,
            "track_count": len(rows),
            "cut_count": len(cuts),
            "detection_count": len(detections),
            "tracks_artifact": reference.uri,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
            "node_run_id": ctx.node_run_id,
        },
    )

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "tracks": reference.to_payload()["artifact"],
            "track_count": len(rows),
            "cut_count": len(cuts),
            "detection_count": len(detections),
            "frame_interval_sec": interval,
        }
    )


def _track_row(track: Any, *, interval: float, best_frames: int) -> dict[str, Any]:
    """One artifact row per track.

    ``best_frame_indices`` is ranked, and the ranking is RELATIVE within the track's own
    detections — see the module docstring for why an absolute quality gate is not an
    option here.
    """
    ranked = rank_faces_by_quality(track.detections)[:best_frames]
    first, last = track.frame_span
    return {
        "track_id": track.track_id,
        "frame_start": first,
        "frame_end": last,
        "frame_count": track.frame_count,
        "screen_time_ms": track.screen_time_ms(interval),
        "pose_ok_count": sum(1 for detection in track.detections if detection.pose_ok),
        "best_frames": [
            {
                "frame_index": detection.frame_index,
                "box": detection.box.to_rekognition(),
                "confidence": detection.confidence,
                "yaw": detection.yaw,
                "pitch": detection.pitch,
                "sharpness": detection.sharpness,
                "brightness": detection.brightness,
                "pose_ok": detection.pose_ok,
                "quality_rank": rank + 1,
            }
            for rank, detection in enumerate(ranked)
        ],
    }


def _detection_from_row(row: dict[str, Any]) -> Detection:
    return Detection(
        frame_index=int(row.get("frame_index") or 0),
        box=BoundingBox.from_rekognition(row.get("box") or {}),
        confidence=float(row.get("confidence") or 0.0),
        yaw=float(row.get("yaw") or 0.0),
        pitch=float(row.get("pitch") or 0.0),
        sharpness=float(row.get("sharpness") or 0.0),
        brightness=float(row.get("brightness") or 0.0),
    )


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    asset_id = config.get("assetId") or data.get("asset_id")
    if not asset_id and isinstance(data.get("results"), list) and data["results"]:
        first = data["results"][0]
        if isinstance(first, dict):
            asset_id = first.get("asset_id")
    if not asset_id:
        raise ValueError(
            "Missing asset_id: set 'assetId' in config. It is not derivable from a "
            "map-items output — that node reports counts and a manifest URI, not the "
            "per-window payloads — so the template must name it, normally from the "
            "trigger or the plan step."
        )
    return str(asset_id)


def _resolve_detection_references(
    ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]
) -> list[ArtifactReference]:
    """Every window's detect-artifact reference.

    Four sources, tried in order:

    1. an explicit ``detectionArtifacts`` config list — the escape hatch;
    2. a ``map-items`` **manifest**, named by ``mapManifestUri`` or by the
       ``manifest_uri`` the finalize step puts on its output. This is the normal
       wire and the reason the branch exists: ``map-items`` deliberately keeps
       per-chunk outputs out of its own output (a Map result that accumulated 7,327
       detections inline is the thing the artifact contract exists to prevent), so
       there is nothing on ``map.output`` to read except the manifest that locates
       each chunk's output document;
    3. a list of per-window outputs on the input, each carrying ``detections``;
    4. a bare list of reference blocks.

    Deliberately permissive on shape and strict on content — a reference that cannot be
    parsed raises rather than being skipped, because a skipped window is a silently
    shorter timeline.
    """
    candidates: list[Any] = []
    explicit = config.get("detectionArtifacts")
    if explicit:
        candidates = list(explicit) if isinstance(explicit, list) else [explicit]
    else:
        manifest_uri = str(
            config.get("mapManifestUri") or data.get("manifest_uri") or ""
        )
        if manifest_uri:
            candidates = _chunk_outputs(ctx, manifest_uri)
        else:
            for source in (
                data.get("results"),
                data.get("windows"),
                data.get("detections"),
            ):
                if isinstance(source, list):
                    candidates = list(source)
                    break
                if isinstance(source, dict):
                    candidates = [source]
                    break

    references: list[ArtifactReference] = []
    for entry in candidates:
        block = entry
        if isinstance(entry, dict) and "detections" in entry:
            block = entry["detections"]
        references.append(
            ArtifactReference.from_payload(block)
            if isinstance(block, dict)
            else ArtifactReference(uri=str(block))
        )
    return references


def _chunk_outputs(ctx: NodeContext, manifest_uri: str) -> list[dict[str, Any]]:
    """Each map chunk's output payload, read from the manifest's chunk list.

    A chunk whose output document is missing RAISES. ``map-items`` under its default
    ``fail_fast`` policy already failed the run if a chunk failed, so a missing output
    here means the manifest and the map run disagree — and the alternative, skipping it,
    is the silently shorter timeline this node exists to refuse. A run configured to
    tolerate chunk failures therefore cannot feed this node, which is correct: tolerating
    a lost window means accepting an appearances lane with a hole in it.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise ValueError(
            f"map manifest {manifest_uri} lists no chunks; the fan-out over face-plan's "
            "windows produced nothing, which is a broken wire rather than an asset with "
            "no faces in it"
        )

    outputs: list[dict[str, Any]] = []
    for chunk in sorted(chunks, key=lambda c: int(c.get("index") or 0)):
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            raise ValueError(
                f"map manifest {manifest_uri} chunk {chunk.get('index')} names no "
                "output document"
            )
        try:
            document = ctx.s3.get_json(output_uri)
        except Exception as exc:
            raise ValueError(
                f"map chunk {chunk.get('index')} has no output at {output_uri}: that "
                "window's detections are missing, and continuing would publish an "
                f"appearances lane with a hole in it ({exc})"
            ) from exc
        payload = document.get("data") if isinstance(document, dict) else None
        if not isinstance(payload, dict):
            raise ValueError(
                f"map chunk output {output_uri} carries no 'data' envelope; a node "
                "output document is always {data, source_instance_id, ...}"
            )
        outputs.append(payload)
    return outputs
