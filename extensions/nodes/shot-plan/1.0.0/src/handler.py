"""shot-plan — the coarse grid and the embed batches.

First of the three shot nodes. It turns "here is a directory of frames" into "here are
the batches to embed", and it is the node the whole cost argument lives in: sampling at
:data:`~medialake_node_core.shots.COARSE_FPS` (4) makes a two-hour programme roughly 29k
embeddings instead of 216k, and only the neighbourhood of a candidate boundary is ever
re-read frame-accurately.

Why the plan is separate from the embedding: `shot-embed` runs under ``map-items``, so
each invocation sees ONE batch and nothing else. Something has to decide the batches
while holding the whole frame list, and that something cannot also be the fan-out target.
The same split `face-plan` / `face-detect` uses, for the same reason.

Batches are windowed to the Models Service's published per-call cap
(:data:`~medialake_node_core.shots.MAX_EMBED_BATCH`) rather than left for the route to
reject: the cap is a catalog fact this node can read, and discovering it by ``413`` costs
a round trip and puts an error in the log for something that was knowable.

Profile ``API``: one ``ListObjectsV2`` walk and arithmetic. It runs once per asset.

"""

from __future__ import annotations

import logging
import os
import re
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
from node_middleware.shots import (  # noqa: E402
    COARSE_FPS,
    MAX_EMBED_BATCH,
    assert_grid_calibrated,
    coarse_frame_stride,
    plan_embed_batches,
)

logger = logging.getLogger(__name__)

#: Frame keys the listing accepts. Same convention `face-plan` uses — a zero-padded
#: ordinal somewhere in the name — because both read the same MediaConvert
#: frame-sequence output.
_FRAME_KEY = re.compile(r"(\d{4,})\.jpe?g$", re.IGNORECASE)

#: Ceiling on frames one plan will describe. Not a correctness limit — a guard. Beyond
#: this the plan artifact itself becomes the problem rather than the embedding, and a
#: caller has almost certainly pointed at a prefix holding more than one asset.
MAX_PLANNED_FRAMES = 200_000


class ShotPlanError(RuntimeError):
    """A planning problem the caller can fix — a bad prefix, no frames, a bad rate."""


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split ``s3://bucket/prefix`` into its parts.

    Raises:
        ShotPlanError: If it is not an ``s3://`` URI. Refused rather than coerced: a
            bare path would list nothing and report an empty asset, which reads as
            "this video has no frames" rather than "the wiring is wrong".
    """
    if not uri.startswith("s3://"):
        raise ShotPlanError(
            f"framesPrefix must be an s3:// URI, got {uri!r}. A bare path would list "
            "nothing and report an empty asset."
        )
    remainder = uri[len("s3://") :]
    bucket, _, prefix = remainder.partition("/")
    if not bucket:
        raise ShotPlanError(f"framesPrefix has no bucket: {uri!r}")
    return bucket, prefix


def frame_ordinal(key: str) -> int | None:
    """The frame ordinal in a frame-sequence key, or None if the key is not a frame.

    Returns ``None`` rather than raising so a prefix that also holds a thumbnail or a
    manifest is usable — the caller filters. Raising would make one stray object fail an
    asset that is otherwise perfectly analysable.
    """
    match = _FRAME_KEY.search(key)
    return int(match.group(1)) if match else None


def sort_frames(keys: list[str]) -> list[str]:
    """Order frame keys by their ORDINAL, not lexicographically.

    Lexicographic order is correct only while the padding width is constant, and it
    silently breaks at the 10,000th frame of a 4-padded sequence — putting frame 10000
    before frame 2. Every distance in this pipeline is between CONSECUTIVE frames, so a
    misordering does not error; it invents boundaries where the sequence jumped and
    misses the real ones.
    """
    numbered = [(frame_ordinal(k), k) for k in keys]
    return [k for ordinal, k in sorted(numbered, key=lambda p: (p[0] or 0, p[1]))]


def select_coarse_frames(
    frame_keys: list[str], *, source_fps: float, coarse_fps: int = COARSE_FPS
) -> tuple[list[str], int]:
    """Take every Nth frame, so the embed set is the coarse grid rather than everything.

    ``source_fps`` is the rate the frames IN THE PREFIX represent — one frame per second
    of source means 1.0, not 30.0. This is worth being explicit about because the two
    readings differ by the extraction interval, and taking it as the source video's rate
    would produce a stride of 8 over frames that are already a second apart: an 8-second
    grid, and a lane of shots nobody cut.

    Returns ``(selected_keys, stride)``. The stride is returned as well as applied
    because `shot-detect` needs it to convert coarse indices back into source frame
    numbers — and re-deriving it there from the rate would be a second computation of the
    same fact, which is where an off-by-one lives.

    A stride of 1 (a source at or below the coarse rate) selects everything, which is
    correct rather than a special case: a 4 fps source IS its own coarse grid.
    """
    stride = coarse_frame_stride(source_fps, coarse_fps=coarse_fps)
    return frame_keys[::stride], stride


def build_plan(
    frame_keys: list[str],
    *,
    bucket: str,
    source_fps: float,
    coarse_fps: int = COARSE_FPS,
    max_batch: int = MAX_EMBED_BATCH,
    acknowledge_uncalibrated_grid: bool = False,
) -> dict[str, Any]:
    """Assemble the plan: coarse selection, then batches at or under the cap.

    Pure, so the batching arithmetic is testable without S3. Every downstream index in
    this pipeline is an index into ``coarse_frames``, and the plan carries the stride and
    the source rate so nothing downstream has to guess how a coarse index maps back to a
    source frame.

    Raises:
        ShotPlanError: On an empty frame set, or a set larger than
            :data:`MAX_PLANNED_FRAMES`. An empty set is refused rather than planned
            because a plan with no batches produces no embeddings, no distances and no
            shots — a silently empty lane that looks like a video with one shot.
    """
    if not frame_keys:
        raise ShotPlanError(
            "no frames to plan. Either the prefix holds no frame-sequence output yet, "
            "or the keys do not match the expected zero-padded ordinal naming. An empty "
            "plan would produce an empty lane that reads as a single-shot video."
        )
    if len(frame_keys) > MAX_PLANNED_FRAMES:
        raise ShotPlanError(
            f"{len(frame_keys)} frames exceeds the {MAX_PLANNED_FRAMES} planning guard. "
            "This is almost always a prefix holding more than one asset."
        )

    # The grid density gate. Every threshold in the algorithm was measured on frames
    # 0.25 s apart, and this repo's managed frame-sequence output floors at 1 fps — so a
    # pipeline built on it CANNOT reach the calibrated grid. That is a real constraint, not
    # a hypothetical, which is why the gate has an acknowledgement rather than being
    # absolute: a hard refusal would make shot detection unreachable instead of merely
    # uncalibrated. Asking for it turns a silent over-cut into a recorded decision.
    assert_grid_calibrated(
        source_fps, coarse_fps=coarse_fps, acknowledged=acknowledge_uncalibrated_grid
    )

    coarse, stride = select_coarse_frames(
        frame_keys, source_fps=source_fps, coarse_fps=coarse_fps
    )
    batches = plan_embed_batches(coarse, max_batch=max_batch)
    return {
        "bucket": bucket,
        "source_fps": source_fps,
        "coarse_fps": coarse_fps,
        "grid_is_calibrated": source_fps >= coarse_fps,
        "frame_stride": stride,
        "frame_count": len(frame_keys),
        "coarse_frame_count": len(coarse),
        "batch_count": len(batches),
        "batches": [
            {
                # The coarse index of this batch's FIRST frame. Carried so a batch's
                # embeddings can be placed back into the global sequence without
                # relying on the order the map returns results in — map-items makes no
                # ordering promise, and positional reassembly of an unordered fan-out
                # is how every frame after the first gap ends up on the wrong shot.
                "batch_index": index,
                "first_coarse_index": index * max_batch,
                "frame_keys": batch,
                "item_count": len(batch),
                # A map ITEM must be self-contained: `shot-embed` receives only this dict,
                # never the plan around it, so a bucket present solely at the plan's top
                # level is invisible to it. It failed every fan-out invocation with "the
                # batch carries no bucket. shot-plan emits it on every batch" — a message
                # asserting a contract this planner did not keep. Same principle as
                # `frame-extract-plan`, whose every window carries its own source_uri.
                "bucket": bucket,
            }
            for index, batch in enumerate(batches)
        ],
    }


def _resolve_frames_prefix(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Find the frame-sequence prefix in the config or upstream output.

    Falls back through the shapes an upstream step actually emits, in the same order
    `face-plan` does. NO default: guessing a prefix would list something, find no frames,
    and report an empty asset.
    """
    for candidate in (
        config.get("framesPrefix"),
        data.get("frames_prefix"),
        (data.get("detail") or {}).get("frames_prefix")
        if isinstance(data.get("detail"), dict)
        else None,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()

    # `mediaconvert-proxy-finalize` emits a frame MANIFEST, not a prefix — the same shape
    # `face-plan` accommodates. Deriving the common prefix from it is what lets this node
    # sit directly downstream of the shipped extraction chain with no adapter.
    derived = _prefix_from_manifest(data)
    if derived:
        return derived

    raise ShotPlanError(
        "no framesPrefix. Set it on the node, or wire a step that emits frames_prefix. "
        "There is deliberately no default: a guessed prefix lists nothing and reports an "
        "empty asset."
    )


def _prefix_from_manifest(data: dict[str, Any]) -> str | None:
    """Longest common ``s3://`` prefix of an upstream frame manifest's entries.

    Returns None rather than raising when there is no manifest, so the caller's own
    "no prefix" message is what a misconfigured node reports — this function is one of
    several fallbacks and should not pre-empt the others' diagnosis.

    A manifest whose entries span TWO buckets yields None. The common prefix of two
    buckets is `s3://`, which would list nothing and report an empty asset — the exact
    failure the no-default rule exists to prevent.
    """
    entries = data.get("frame_manifest") or data.get("frames")
    if isinstance(entries, dict):
        entries = entries.get("frames") or entries.get("items") or entries.get("rows")
    if not isinstance(entries, list) or not entries:
        return None

    uris: list[str] = []
    for entry in entries:
        if isinstance(entry, str):
            uris.append(entry)
        elif isinstance(entry, dict):
            value = entry.get("uri") or entry.get("s3Uri") or entry.get("key")
            if isinstance(value, str):
                uris.append(value)
    uris = [u for u in uris if u.startswith("s3://")]
    if not uris:
        return None

    buckets = {u[len("s3://") :].partition("/")[0] for u in uris}
    if len(buckets) != 1:
        return None

    common = os.path.commonprefix(uris)
    # Trim back to a directory boundary: a raw common prefix of `.../frame_0001.jpg` and
    # `.../frame_0002.jpg` is `.../frame_000`, which as a listing prefix would silently
    # exclude every frame from 0010 onwards.
    return common.rsplit("/", 1)[0] + "/" if "/" in common else None


def _resolve_source_fps(config: dict[str, Any], data: dict[str, Any]) -> float:
    """The source frame rate, which the coarse stride is computed from.

    Refused rather than defaulted when absent. A wrong rate does not error — it changes
    the stride, so the grid is denser or sparser than 4 fps, and every threshold in the
    module was calibrated at 4 fps. A default of 25 or 30 would be right for some
    material and quietly wrong for the rest.
    """
    for candidate in (
        config.get("sourceFps"),
        data.get("source_fps"),
        data.get("frame_rate"),
    ):
        if candidate is None:
            continue
        try:
            value = float(candidate)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    raise ShotPlanError(
        "no sourceFps. The coarse stride is derived from it, and every distance "
        "threshold was calibrated at "
        f"{COARSE_FPS} fps — so a guessed rate silently changes the grid density rather "
        "than failing."
    )


def _list_frame_keys(ctx: NodeContext, bucket: str, prefix: str) -> list[str]:
    """Every frame-sequence key under ``prefix``, paginated.

    Non-frame objects are skipped rather than refused: a prefix that also holds a
    thumbnail or a manifest is perfectly analysable, and failing an asset over one stray
    object would be a worse trade than ignoring it.
    """
    client = ctx.s3.client
    keys: list[str] = []
    token: str | None = None
    while True:
        request: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
        if token:
            request["ContinuationToken"] = token
        response = client.list_objects_v2(**request)
        for item in response.get("Contents") or []:
            key = str(item.get("Key") or "")
            if frame_ordinal(key) is not None:
                keys.append(key)
        if not response.get("IsTruncated"):
            break
        token = response.get("NextContinuationToken")
        if not token:
            break
    return keys


@node_handler
def handler(context: NodeContext, node_input: NodeInput) -> NodeOutput:
    """List the frames, select the coarse grid, and emit the embed batches."""
    # Config lives on the CONTEXT, not the input: `NodeInput` carries only `data`,
    # `source_instance_id`, `source_handle` and `artifacts`. Reading it off the input
    # raised "'NodeInput' object has no attribute 'config'" on every real invocation.
    config = context.config or {}
    data = node_input.data if isinstance(node_input.data, dict) else {}

    frames_prefix = _resolve_frames_prefix(config, data)
    source_fps = _resolve_source_fps(config, data)
    bucket, prefix = parse_s3_uri(frames_prefix)

    explicit = config.get("frameKeys")
    if isinstance(explicit, list) and explicit:
        # The single-still and re-drive paths: a caller that already knows the keys does
        # not pay for a listing, and a re-drive gets exactly the frames the first run saw.
        frame_keys = sort_frames([str(k) for k in explicit])
    else:
        frame_keys = sort_frames(_list_frame_keys(context, bucket, prefix))

    plan = build_plan(
        frame_keys,
        bucket=bucket,
        source_fps=source_fps,
        acknowledge_uncalibrated_grid=bool(config.get("acknowledgeUncalibratedGrid")),
    )

    artifact = write_artifact(
        context.s3.client,
        bucket=context.data_bucket,
        tenant_id=context.tenant_id,
        run_id=context.node_run_id,
        stage="shot-plan",
        items=plan["batches"],
        # `producer` is the manifest's free-form record — there is no separate `metadata`
        # parameter. Nothing downstream READS these (shot-detect takes the stride and rate
        # from this node's OUTPUT, not from the artifact), so they are here to make a stored
        # plan self-describing when someone asks why a lane cut where it did. That includes
        # `grid_is_calibrated`, which is the single most important thing to be able to
        # answer after the fact.
        producer={
            "node_id": context.node_id,
            "version": context.version,
            "source_fps": plan["source_fps"],
            "coarse_fps": plan["coarse_fps"],
            "frame_stride": plan["frame_stride"],
            "frame_count": plan["frame_count"],
            "coarse_frame_count": plan["coarse_frame_count"],
            "grid_is_calibrated": plan["grid_is_calibrated"],
            "bucket": bucket,
        },
    )

    logger.info(
        "shot plan built",
        extra={
            "frame_count": plan["frame_count"],
            "coarse_frame_count": plan["coarse_frame_count"],
            "batch_count": plan["batch_count"],
            "frame_stride": plan["frame_stride"],
        },
    )

    return NodeOutput(
        data={
            # `batches` is the map-items payload. Emitted inline as well as in the
            # artifact because map-items reads its items from the step output, not from
            # an artifact reference.
            "batches": plan["batches"],
            "batch_count": plan["batch_count"],
            "frame_count": plan["frame_count"],
            "coarse_frame_count": plan["coarse_frame_count"],
            "frame_stride": plan["frame_stride"],
            "source_fps": plan["source_fps"],
            "coarse_fps": plan["coarse_fps"],
            # Carried onto the output so an operator reading a run can see whether the
            # boundaries came off the calibrated grid, without opening the artifact.
            "grid_is_calibrated": plan["grid_is_calibrated"],
            "bucket": bucket,
            # `to_payload()["artifact"]` — the BARE block, matching every other node.
            # `ArtifactReference` is a dataclass and is NOT JSON-serializable, so emitting
            # it directly fails when the middleware serializes the step output.
            "plan": artifact.to_payload()["artifact"],
        }
    )
