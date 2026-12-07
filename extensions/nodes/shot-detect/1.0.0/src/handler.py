"""shot-detect — fold the embeddings into the shots lane.

Third and last of the shot nodes. It runs AFTER the fan-out, folds every batch's
embeddings back into one ordered sequence, runs the boundary algorithm, and emits the
`video.shots` lane rows plus the centroid embeddings a vector index can consume.

**Why it reads the map MANIFEST rather than the map's output.** ``map-items`` keeps
per-chunk outputs out of its own output, so the only way a downstream node can see what N
parallel invocations produced is through the manifest of their artifacts. Same route
`face-track` uses for `face-detect`'s windows, and `appearance-identify` for the identity
overlays.

**Reassembly is by coarse index, never by arrival order.** `map-items` makes no ordering
promise. Every distance in this pipeline is between CONSECUTIVE frames, so a single
misordering does not error — it invents boundaries where the sequence jumped and misses
the real ones, producing a lane that looks plausible and is wrong. Sorting by the global
index each batch stamped makes that failure unrepresentable rather than unlikely.

Profile ``HEAVY``: it holds every coarse embedding for the asset at once. At 4 fps a
two-hour programme is ~29k × 384 floats — around 45 MB as Python floats, several times
that during the fold — and the pass is a single sequential walk, so memory is the
constraint rather than time.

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
from node_middleware.artifact_io import read_artifact, write_artifact  # noqa: E402
from node_middleware.shots import (  # noqa: E402
    SHOT_TYPE_BLACK,
    absorb_peaks,
    assert_no_gaps,
    consecutive_distances,
    find_drift_splits,
    find_fade_splits,
    group_recurrences,
    heal_anomalies,
    mean_vector,
    reconcile_shots,
    shots_from_boundaries,
)

logger = logging.getLogger(__name__)

#: The lane this node writes. See the schema seeder for why it is
#: `video.shots` rather than a bare `shots`.
SHOTS_NAMESPACE = "video.shots"


class ShotDetectError(RuntimeError):
    """A fold that cannot produce a trustworthy lane."""


def fold_batches(batches: list[dict[str, Any]]) -> tuple[list[str], list[list[float]]]:
    """Reassemble every batch's rows into one ordered sequence.

    Sorted by the GLOBAL coarse index each batch stamped, and the ordering is checked for
    completeness afterwards: a missing index is refused rather than closed over. The
    reason is the same one that makes this whole function careful — a gap in the sequence
    silently moves every boundary after it, so a lane built over a gap is wrong in a way
    that produces no error and looks correct.

    Raises:
        ShotDetectError: On no rows, a duplicate index, or a gap in the indices.
    """
    rows: list[dict[str, Any]] = []
    for batch in batches:
        for row in batch.get("rows") or []:
            if isinstance(row, dict) and "coarse_index" in row:
                rows.append(row)
    if not rows:
        raise ShotDetectError(
            "no embedding rows across the map manifest. A lane built from nothing would "
            "be a single shot spanning the asset, which is indistinguishable from a "
            "genuinely single-shot video."
        )

    rows.sort(key=lambda r: int(r["coarse_index"]))
    indices = [int(r["coarse_index"]) for r in rows]
    duplicates = sorted({i for i in indices if indices.count(i) > 1})
    if duplicates:
        raise ShotDetectError(
            f"duplicate coarse indices {duplicates[:10]} in the folded sequence. Two "
            "batches claim the same frames, so one of them is misindexed and the "
            "distances either side of the overlap are meaningless."
        )
    expected = list(range(indices[0], indices[0] + len(indices)))
    if indices != expected:
        missing = sorted(set(expected) - set(indices))
        raise ShotDetectError(
            f"the folded sequence has gaps at coarse indices {missing[:10]}. Refusing to "
            "build a lane: a gap moves every boundary after it, with no error and no "
            "visible symptom."
        )

    keys = [str(r.get("frame_key") or "") for r in rows]
    embeddings = [[float(v) for v in (r.get("embedding") or [])] for r in rows]
    return keys, embeddings


def detect_shots(
    embeddings: list[list[float]],
    *,
    frame_stride: int,
    source_fps: float,
    black_frame_keys: set[str] | None = None,
    frame_keys: list[str] | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    """Run the full shot-detection pipeline over one ordered embedding sequence.

    Order of passes, and why each is where it is:

    1. **Distances**, then **peak absorption** — one boundary per cut rather than a
       cluster of one-frame shots.
    2. **Fade splits ADDED to the boundary set**, then **drift splits over the segments
       those two passes produced.** A fade is not absorbed (its frames are all mutually
       distant, so absorption would collapse a two-second fade to one boundary in its
       middle). Drift is different in kind: it is a RESCUE for a shot that came out
       implausibly long, so it needs the boundaries already found in order to know what a
       segment IS — measuring drift across a real cut would propose that cut again.
    3. **Anomaly healing REMOVES boundaries**, and it runs after the additions rather
       than before. A sync pop can sit inside a fade region, and healing first would let
       the fade pass re-add the boundary it had just removed.
    4. **Reconcile** merges what is left that is too short, with the runaway guard.
    5. **Centroids**, then **recurrence grouping** — grouping needs centroids, and
       centroids need final boundaries, so both come last.

    Returns ``(shots, diagnostics)``.
    """
    if len(embeddings) < 2:
        # One coarse frame is one shot. Not an error: a still image or a very short clip
        # is a legitimate asset, and refusing it would make the pipeline unusable for
        # exactly the material that needs no detection.
        single = shots_from_boundaries([], max(1, len(embeddings)))
        return single, {"distance_count": 0, "anomalies": [], "boundary_count": 0}

    coarse_fps = _coarse_fps(source_fps, frame_stride)
    distances = consecutive_distances(embeddings)
    boundaries = set(absorb_peaks(distances))
    boundaries.update(find_fade_splits(distances))
    # Drift takes the boundary set it is adding to, which is what scopes it to the
    # segments the earlier passes left. Passing only distances — as this did until the
    # pass was ported faithfully — made it a general splitter: 1,053 splits on a
    # 55-minute asset against the reference pipeline's zero on the same file.
    boundaries.update(
        find_drift_splits(
            embeddings,
            fps=coarse_fps,
            boundaries=boundaries,
            distances=distances,
        )
    )

    drops, anomalies = heal_anomalies(distances)
    boundaries.difference_update(drops)

    # A boundary at the final index would produce a zero-length last shot; the pass that
    # added it does not know the sequence length, so it is dropped here rather than
    # letting `shots_from_boundaries` refuse the whole fold.
    ordered = sorted(b for b in boundaries if 0 <= b < len(embeddings) - 1)

    built = shots_from_boundaries(ordered, len(embeddings))
    built = reconcile_shots(
        built, fps=coarse_fps, distances=distances
    )

    black_keys = black_frame_keys or set()
    for shot in built:
        window = embeddings[shot.start_frame : shot.end_frame + 1]
        if window:
            shot.centroid = mean_vector(window)
        if frame_keys is not None and _all_black(shot, frame_keys, black_keys):
            # The Models Service already measured this — it reports `blackFrames` per
            # batch. Re-deriving luma here would mean this node reading the frames, which
            # it has no reason (and no grant) to do.
            shot.shot_type = SHOT_TYPE_BLACK

    for shot_index, group_id in group_recurrences(built).items():
        built[shot_index].recurrence_group = group_id

    for anomaly in anomalies:
        for shot in built:
            if shot.start_frame <= anomaly.frame <= shot.end_frame:
                if anomaly.kind == "sync_pop":
                    shot.sync_pop = True
                else:
                    shot.flash_frame = True
                break

    assert_no_gaps(built)
    return built, {
        "distance_count": len(distances),
        "boundary_count": len(ordered),
        "anomalies": [{"frame": a.frame, "kind": a.kind} for a in anomalies],
    }


def _coarse_fps(source_fps: float, frame_stride: int) -> float:
    """The effective rate of the COARSE sequence.

    Every duration test in the reconcile pass is in seconds, and the shots at this point
    are indexed in coarse frames — so using the SOURCE rate here would make every shot
    look ``frame_stride`` times shorter than it is, and the minimum-duration merge would
    swallow the whole asset.
    """
    if frame_stride <= 0:
        raise ShotDetectError(f"frame_stride must be positive, got {frame_stride}")
    return source_fps / frame_stride


def _all_black(shot: Any, frame_keys: list[str], black_keys: set[str]) -> bool:
    """Whether every frame in the shot was reported black.

    EVERY frame, not any: one black frame inside a content shot is a flash or a fade
    through black, and calling the shot black would tell dense-skip there is nothing to
    look at in material that has people in it.
    """
    if not black_keys:
        return False
    window = frame_keys[shot.start_frame : shot.end_frame + 1]
    return bool(window) and all(key in black_keys for key in window)


def lane_rows(
    shots_list: list[Any],
    *,
    frame_stride: int,
    source_fps: float,
    frame_offset: int = 0,
) -> list[dict[str, Any]]:
    """Render shots as `video.shots` lane rows.

    Frames are converted from COARSE indices back to SOURCE frame numbers using the
    stride `shot-plan` recorded, because the lane describes the asset rather than the
    grid this pipeline happened to sample it on. The stride is carried through the plan
    rather than re-derived from the rate here — deriving it twice is where an off-by-one
    lives, and a one-frame shift on every boundary is invisible in review.

    ``recurrenceGroup`` is OMITTED when a shot is not in a group, not written as null. The
    field is filterable, and an explicit empty value would make "ungrouped" a facet value
    that a reader could select — implying it means something.

    The 384-d centroid is deliberately NOT on the row: a segment row is not a vector
    store, and 384 floats on every shot of every asset would make the lane unreadable in
    the timeline and useless as a facet. It travels in the sibling embeddings artifact.
    """
    rows: list[dict[str, Any]] = []
    for shot in shots_list:
        start_source = frame_offset + shot.start_frame * frame_stride
        end_source = frame_offset + shot.end_frame * frame_stride + (frame_stride - 1)
        payload: dict[str, Any] = {
            "shotIndex": shot.index,
            "shotType": shot.shot_type,
            "syncPop": shot.sync_pop,
            "flashFrame": shot.flash_frame,
        }
        if shot.recurrence_group:
            payload["recurrenceGroup"] = shot.recurrence_group
        rows.append(
            {
                # OTIO RationalTime pairs, NOT plain seconds. The segment plane's
                # `_rational_seconds` returns None for anything that is not a
                # `{value, rate}` dict with a positive rate, and `_range_seconds` then
                # raises "timeRange must be an OTIO TimeRange" — so a bare float here
                # fails EVERY row of the lane write, and does it at the write step rather
                # than anywhere near this function.
                #
                # Expressed as FRAMES over the source rate rather than as seconds over
                # rate 1.0, which is exactly what a rational time is for: at 30000/1001 a
                # seconds value is a repeating decimal and every boundary picks up a
                # rounding error, while frames-over-fps is exact. It also keeps the lane
                # agreeing with the gap guarantee, which is only expressible on frames.
                "timeRange": {
                    "start_time": {"value": start_source, "rate": source_fps},
                    "duration": {
                        "value": end_source - start_source + 1,
                        "rate": source_fps,
                    },
                },
                "payload": payload,
            }
        )
    return rows


def centroid_rows(
    shots_list: list[Any],
    *,
    frame_stride: int,
    source_fps: float,
    frame_offset: int = 0,
) -> list[dict[str, Any]]:
    """The centroid embeddings, for `store-embeddings` to put in a vector index.

    A separate artifact rather than a field on the lane row. The design calls these "a reusable
    artifact" and that is the whole reason they exist beyond boundary detection — visual
    similarity and near-duplicate search over shots. Shots with no centroid (a
    single-frame fold) are omitted rather than sent as empty vectors, which an index
    would reject with a dimension error naming nothing useful.

    **Shaped as Models Service entries, and deliberately NOT pre-keyed.** `vector` plus a
    `metadata` block carrying the time range is exactly what `store-embeddings`'
    `_records_from_service_entries` consumes, so this artifact goes through the same
    normalisation as its inline and async paths and comes out with identical keys. Building
    a `key` here instead would mean reimplementing `vector_key`'s four-axis scheme outside
    the node that owns vector identity, and the first divergence would duplicate every
    vector on a re-run rather than replacing it.

    Times are SOURCE-relative, converted with the same stride and offset `lane_rows` uses,
    because the key's `#seg:` axis has to describe the asset rather than the coarse grid
    this run sampled it on — otherwise the same shot re-detected at a different stride
    would key differently and accumulate a duplicate.
    """
    rows: list[dict[str, Any]] = []
    for shot in shots_list:
        if not shot.centroid:
            continue
        start_source = frame_offset + shot.start_frame * frame_stride
        end_source = frame_offset + shot.end_frame * frame_stride + (frame_stride - 1)
        metadata: dict[str, Any] = {
            "startMs": round(start_source / source_fps * 1000),
            "endMs": round((end_source + 1) / source_fps * 1000),
            # Distinguishes a shot centroid from any other vector that might share a time
            # range on the same asset — the `#opt:` axis exists for exactly this, and
            # Marengo already proved that omitting it collapses distinct vectors onto one
            # key.
            "embeddingOption": "shot",
            "shotIndex": shot.index,
            "shotType": shot.shot_type,
        }
        if shot.recurrence_group:
            metadata["recurrenceGroup"] = shot.recurrence_group
        rows.append({"vector": shot.centroid, "metadata": metadata})
    return rows


def _read_manifest_batches(
    context: NodeContext, manifest_uri: str
) -> list[dict[str, Any]]:
    """Read every per-chunk artifact the map manifest names.

    A manifest with ZERO chunks raises. An empty fan-out is a wiring fault, not an empty
    asset: `shot-plan` refuses to emit an empty plan, so a manifest with no chunks means
    the map never ran — and treating that as "no shots" would publish a single-shot lane
    for a two-hour programme.

    A chunk whose output is missing also raises, rather than being skipped. Skipping would
    leave a gap in the coarse sequence, which `fold_batches` would then refuse anyway —
    but with a message about indices rather than about the chunk that failed.
    """
    manifest = context.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise ShotDetectError(
            f"the map manifest at {manifest_uri} names no chunks. shot-plan never emits "
            "an empty plan, so the fan-out did not run — and publishing a single-shot "
            "lane for that would be worse than failing."
        )

    batches: list[dict[str, Any]] = []
    # Sorted by the map's own chunk index so the fold sees the batches in the order the
    # plan created them. `fold_batches` re-sorts by GLOBAL coarse index anyway and refuses
    # gaps, but reading them in order means its error message names the right chunk.
    for chunk in sorted(chunks, key=lambda entry: int(entry.get("index") or 0)):
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            raise ShotDetectError(
                f"map manifest {manifest_uri} chunk {chunk.get('index')} names no output "
                "document. Skipping it would leave a gap in the coarse sequence and "
                "silently move every boundary after it."
            )
        try:
            document = context.s3.get_json(output_uri)
        except Exception as exc:
            raise ShotDetectError(
                f"map chunk {chunk.get('index')} has no output at {output_uri}: those "
                f"frames' embeddings are missing, and continuing would move every "
                f"boundary after them ({exc})"
            ) from exc
        payload = document.get("data") if isinstance(document, dict) else None
        if not isinstance(payload, dict):
            raise ShotDetectError(
                f"map chunk output {output_uri} carries no 'data' envelope; a node output "
                "document is always {data, source_instance_id, ...}"
            )
        reference = payload.get("embeddings")
        if not reference:
            raise ShotDetectError(
                f"map chunk {chunk.get('index')} output at {output_uri} names no "
                "'embeddings' artifact; shot-embed always emits one"
            )
        batches.append(
            {
                "rows": list(read_artifact(context.s3.client, reference)),
                # Rebuilt from the chunk's own output rather than read from the artifact
                # manifest: `first_coarse_index` is what makes a chunk's local indices
                # global, and `black_frames` is a diagnostic shot-embed reports beside the
                # vectors rather than inside them.
                "metadata": {
                    "first_coarse_index": payload.get("first_coarse_index"),
                    "black_frames": payload.get("black_frames") or [],
                },
            }
        )
    return batches


@node_handler
def handler(context: NodeContext, node_input: NodeInput) -> NodeOutput:
    """Fold the fan-out, detect the shots, and emit the lane plus the centroids."""
    # Config lives on the CONTEXT, not the input: `NodeInput` carries only `data`,
    # `source_instance_id`, `source_handle` and `artifacts`. Reading it off the input
    # raised "'NodeInput' object has no attribute 'config'" on every real invocation.
    config = context.config or {}
    data = node_input.data if isinstance(node_input.data, dict) else {}

    manifest_uri = (
        config.get("mapManifestUri")
        or data.get("manifest_uri")
        or data.get("map_manifest_uri")
    )
    if not manifest_uri:
        raise ShotDetectError(
            "no mapManifestUri. shot-detect runs downstream of shot-embed's fan-out and "
            "reads the map MANIFEST, because map-items keeps per-chunk outputs out of its "
            "own output."
        )

    frame_stride = int(config.get("frameStride") or data.get("frame_stride") or 0)
    source_fps = float(config.get("sourceFps") or data.get("source_fps") or 0)
    if frame_stride <= 0 or source_fps <= 0:
        raise ShotDetectError(
            "frameStride and sourceFps are both required and must be positive. They come "
            "from shot-plan, and both are needed to convert coarse indices back to source "
            "frames — a wrong value shifts every boundary in the lane with no error."
        )

    # Carried through only so the centroid artifact can be stored. NOT required here: the
    # LANE write does not need it (update-asset-metadata carries its own assetId), and
    # `store-embeddings` already refuses a payload with no asset_id by name — so an absent
    # value fails at the step that actually needs it, with a message about vectors, rather
    # than failing shot detection over something the lane does not use.
    asset_id = str(config.get("assetId") or data.get("asset_id") or "").strip()

    batches = _read_manifest_batches(context, str(manifest_uri))
    frame_keys, embeddings = fold_batches(batches)

    black_keys: set[str] = set()
    for batch in batches:
        for key in (batch.get("metadata") or {}).get("black_frames") or []:
            black_keys.add(str(key))

    shots_list, diagnostics = detect_shots(
        embeddings,
        frame_stride=frame_stride,
        source_fps=source_fps,
        black_frame_keys=black_keys,
        frame_keys=frame_keys,
    )

    rows = lane_rows(shots_list, frame_stride=frame_stride, source_fps=source_fps)
    lane_artifact = write_artifact(
        context.s3.client,
        bucket=context.data_bucket,
        tenant_id=context.tenant_id,
        run_id=context.node_run_id,
        stage="segments",
        items=rows,
        producer={
            "node_id": context.node_id,
            "version": context.version,
            "namespace": SHOTS_NAMESPACE,
            "shot_count": len(shots_list),
            "coarse_frame_count": len(embeddings),
            "frame_stride": frame_stride,
            "source_fps": source_fps,
        },
    )
    centroids = centroid_rows(
        shots_list, frame_stride=frame_stride, source_fps=source_fps
    )
    centroid_artifact = write_artifact(
        context.s3.client,
        bucket=context.data_bucket,
        tenant_id=context.tenant_id,
        run_id=context.node_run_id,
        stage="shot-centroids",
        items=centroids,
        producer={
            "node_id": context.node_id,
            "version": context.version,
            "shot_count": len(centroids),
            "dimension": len(centroids[0]["vector"]) if centroids else 0,
            # `store-embeddings` resolves by modality unless an index is pinned, and a
            # shot centroid has no modality of its own — it is a video-derived vector.
            "modality": "video",
        },
    )

    logger.info(
        "shots detected",
        extra={
            "shot_count": len(shots_list),
            "coarse_frame_count": len(embeddings),
            "boundary_count": diagnostics["boundary_count"],
            "anomaly_count": len(diagnostics["anomalies"]),
            "black_frame_count": len(black_keys),
        },
    )

    return NodeOutput(
        data={
            # `to_payload()["artifact"]` — the BARE block, matching every other node
            # (`face-detect`, `face-plan`, `face-resolve`, `face-cluster`). Two reasons it
            # cannot be the dataclass: a NodeOutput is serialized to JSON, so the dataclass
            # travelled as its repr and the next node refused it with "Not an s3:// URI";
            # and the pipeline template addresses
            # `{{nodes.shot_detect.output.shots.uri}}`, so `uri` has to be a top-level key
            # of this block. Wrapping it as `{"artifact": {...}}` would leave that
            # placeholder unresolved and pass the literal `{{...}}` string downstream.
            "shots": lane_artifact.to_payload()["artifact"],
            "centroids": centroid_artifact.to_payload()["artifact"],
            # `store-embeddings` reads both off this envelope: `centroids` as its vectors
            # artifact, and these two as the vector identity and index-resolution context.
            "asset_id": asset_id,
            "modality": "video",
            "shot_count": len(shots_list),
            "namespace": SHOTS_NAMESPACE,
            # Shot-start SOURCE frame numbers, in the comma-separated form face-plan's
            # `shotBoundaries` field already accepts. Emitted so the face pipeline
            # can consume this lane with no adapter node in between.
            "shot_boundaries": ",".join(
                str(shot.start_frame * frame_stride) for shot in shots_list
            ),
            "anomalies": diagnostics["anomalies"],
        }
    )
