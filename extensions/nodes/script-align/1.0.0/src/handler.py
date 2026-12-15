"""script-align pipeline node — put a screenplay's scenes on a cut's timeline.

Reads the screenplay ``screenplay-parse`` staged (every scene's dialogue, and the
narrative-scene entity each landed on) and the cut's ``audio.transcript`` lane, places
each scene where its dialogue is spoken (``alignment.py`` says how), snaps the boundaries
to the cut's ``video.shots`` lane when it has one, and stages ``structure.scenes`` rows
for ``update-asset-metadata`` — each carrying the scene number, INT/EXT, time of day and
``narrativeSceneRef``, so the timeline names the story scene and the scene's page can find
the cut.

The lane, not an asset→scene edge per placement, is the positioned record: a lane version
replaces the whole lane, so re-aligning after a re-cut leaves nothing stale behind, where
positioned edges (whose position is part of their identity) would.

The cut is ``asset_id`` (config) or the run's single subject — never the upstream
payload's ``asset_id``, which is the SCRIPT that screenplay-parse read.

**1.1.0 — the picture pass.** When ``vision_segments`` is wired (Analyze Video's collected
``segments`` from the ``screenplay-scene-segments`` prompt), the scenes the dialogue could
not place are placed from the picture inside the gaps their placed neighbours bound
(``alignment.fill_from_picture``). Those rows carry ``placementMethod: vision``, the
picture's summary and a confidence of at most 0.5, and snap and split with the rest — the
node still stages ONE artifact, so the lane still takes ONE write.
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
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from alignment import (  # noqa: E402
    DEFAULT_MAX_GAP_MS,
    DEFAULT_MIN_ANCHORS,
    DEFAULT_NGRAM,
    DEFAULT_SNAP_TOLERANCE_MS,
    VISION,
    ScriptScene,
    TranscriptRow,
    VisionSegment,
    align,
    fill_from_picture,
    finalise,
    lane_row,
)
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import write_artifact  # noqa: E402

__all__ = ["handler", "MissingTranscriptError", "UnresolvedVisionSegmentsError"]

logger = logging.getLogger(__name__)

LANE = "structure.scenes"

#: The scene lane's closed vocabularies (scene-segment-schema): a picture value outside
#: them says nothing the alignment can compare, so it is read as unknown.
_INT_EXT = frozenset({"INT", "EXT", "INT-EXT", "EST"})
_LIGHT = frozenset({"DAY", "NIGHT", "DAWN", "DUSK"})


class UnresolvedVisionSegmentsError(ValueError):
    """``vision_segments`` names an upstream that never produced them.

    Refused rather than read as "no picture pass": a vision pipeline whose segments did
    not arrive would otherwise publish a dialogue-only lane on a SUCCESSFUL run, which is
    indistinguishable from a cut where the picture placed nothing.
    """


class MissingTranscriptError(ValueError):
    """The cut has no transcript to align against."""


def _configured(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and "{{" not in text else None


def _cut_asset_id(config: dict[str, Any], ctx: NodeContext) -> str:
    configured = _configured(config.get("asset_id"))
    if configured:
        return configured
    subjects = list(getattr(ctx, "subject_asset_ids", None) or [])
    if len(subjects) == 1:
        return str(subjects[0])
    raise ValueError("No cut to align against: set asset_id, or run on a single video asset.")


def _screenplay_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    configured = _configured(config.get("screenplay_uri"))
    if configured:
        return configured
    staged = data.get("screenplay") if isinstance(data.get("screenplay"), dict) else {}
    uri = _configured(staged.get("uri"))
    if not uri:
        raise ValueError(
            "No screenplay: wire Parse Screenplay into this step, or set screenplay_uri to "
            "its output.screenplay.uri."
        )
    return uri


def _rows(segments: list[dict[str, Any]]) -> list[TranscriptRow]:
    rows: list[TranscriptRow] = []
    for segment in segments:
        payload = segment.get("payload") if isinstance(segment.get("payload"), dict) else {}
        text = str(payload.get("label") or "").strip()
        start, end = segment.get("startMs"), segment.get("endMs")
        if (
            text
            and isinstance(start, (int, float))
            and isinstance(end, (int, float))
            and end > start
        ):
            rows.append(TranscriptRow(int(start), int(end), text))
    return rows


def _cuts(segments: list[dict[str, Any]]) -> list[int]:
    """Where shots start — every one but the first is a picture edit."""
    starts = {int(s["startMs"]) for s in segments if isinstance(s.get("startMs"), (int, float))}
    return sorted(start for start in starts if start > 0)


def _ms(segment: dict[str, Any], ms_key: str, seconds_key: str) -> int | None:
    value = segment.get(ms_key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    seconds = segment.get(seconds_key)
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
        return round(seconds * 1000)
    return None


def _closed(value: Any, vocabulary: frozenset[str]) -> str | None:
    text = str(value or "").strip().upper()
    return text if text in vocabulary else None


def _text(value: Any) -> str | None:
    text = str(value).strip() if isinstance(value, (str, int, float)) else ""
    return text or None


def _vision_segments(config: dict[str, Any]) -> list[VisionSegment] | None:
    """The picture pass's scenes, or ``None`` when no picture pass is wired.

    Analyze Video's collected ``segments`` (``{start_ms, end_ms, startSeconds, endSeconds,
    fields}``; the ms keys can be null, so seconds are the fallback). A blank value means
    no picture pass. A value still carrying ``{{`` is an upstream that never produced its
    segments, and is refused (see :class:`UnresolvedVisionSegmentsError`).
    """
    raw = config.get("vision_segments")
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        if "{{" in raw:
            raise UnresolvedVisionSegmentsError(
                f"vision_segments is the unresolved reference {raw!r}: the picture pass it "
                "names did not run or produced no output. Wire Analyze Video's collected "
                "output ({{nodes.<collect>.output.segments}}) or clear the field."
            )
        raise ValueError("vision_segments must be the list of Analyze Video's segments")
    if not isinstance(raw, list):
        raise ValueError("vision_segments must be the list of Analyze Video's segments")
    segments: list[VisionSegment] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        start, end = _ms(item, "start_ms", "startSeconds"), _ms(item, "end_ms", "endSeconds")
        if start is None or end is None or end <= start:
            continue
        fields = item.get("fields") if isinstance(item.get("fields"), dict) else {}
        confidence = fields.get("confidence")
        segments.append(
            VisionSegment(
                start_ms=start,
                end_ms=end,
                place=_text(fields.get("place")),
                int_ext=_closed(fields.get("intExt"), _INT_EXT),
                time_of_day=_closed(fields.get("timeOfDay"), _LIGHT),
                summary=_text(fields.get("summary")),
                confidence=(
                    max(0.0, min(1.0, float(confidence)))
                    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
                    else None
                ),
            )
        )
    return segments


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id = _cut_asset_id(config, ctx)
    # Before any read: an unwired picture pass fails the step, not a lane write later.
    vision = _vision_segments(config)
    screenplay = ctx.s3.get_json(_screenplay_uri(config, data))
    scenes: list[dict[str, Any]] = [
        s for s in screenplay.get("scenes") or [] if isinstance(s, dict)
    ]
    if not scenes:
        raise ValueError("The staged screenplay has no scenes.")

    transcript_lane = _configured(config.get("transcript_namespace")) or "audio.transcript"
    rows = _rows(ctx.assets.list_segments(asset_id, transcript_lane))
    if not rows:
        raise MissingTranscriptError(
            f"Asset {asset_id!r} has no {transcript_lane} lane to align against — transcribe "
            "it first."
        )
    shots_lane = _configured(config.get("shots_namespace"))
    if shots_lane is None and "shots_namespace" not in config:
        shots_lane = "video.shots"
    cuts = _cuts(ctx.assets.list_segments(asset_id, shots_lane)) if shots_lane else []

    script_scenes = [
        ScriptScene(
            key=str(scene.get("key")),
            lines=tuple(str(line.get("text") or "") for line in scene.get("dialogue") or []),
            setting=_text(scene.get("setting")),
            int_ext=_closed(scene.get("int_ext"), _INT_EXT),
            time_of_day=_text(scene.get("time_of_day")),
        )
        for scene in scenes
    ]
    placements = align(
        script_scenes,
        rows,
        ngram=int(config.get("ngram") or DEFAULT_NGRAM),
        min_anchors=int(config.get("min_anchors") or DEFAULT_MIN_ANCHORS),
        max_gap_ms=int(config.get("max_gap_ms") or DEFAULT_MAX_GAP_MS),
    )
    if vision is not None:
        # Before finalise, so the picture placements snap and split like every other one.
        fill_from_picture(placements, script_scenes, vision)
    finalise(
        placements,
        cuts,
        tolerance_ms=int(config.get("snap_tolerance_ms") or DEFAULT_SNAP_TOLERANCE_MS),
    )

    by_key = {str(scene.get("key")): scene for scene in scenes}
    placed = sorted((p for p in placements if p.placed), key=lambda p: p.start_ms or 0)
    lane_rows = [lane_row(p, by_key[p.key]) for p in placed]
    artifact = write_artifact(
        ctx.s3.client,
        bucket=ctx.data_bucket,
        tenant_id=ctx.tenant_id,
        run_id=ctx.node_run_id,
        stage="segments",
        items=lane_rows,
        producer={
            "node_id": ctx.node_id,
            "version": ctx.version,
            "namespace": LANE,
            "scene_count": len(lane_rows),
        },
    )
    unplaced = [
        {"key": p.key, "heading": by_key[p.key].get("heading"), "reason": p.reason}
        for p in placements
        if not p.placed
    ]
    vision_placed = sum(1 for p in placed if p.method == VISION)
    log.info(
        "SCRIPT_ALIGN_COMPLETED",
        extra={
            "journal_event": "SCRIPT_ALIGN_COMPLETED",
            "asset_id": asset_id,
            "scene_count": len(scenes),
            "placed": len(placed),
            "unplaced": len(unplaced),
            "cuts": len(cuts),
            "vision_segments": len(vision) if vision is not None else None,
            "vision_placed": vision_placed,
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(
        data={
            "asset_id": asset_id,
            # A staged artifact reference for update-asset-metadata's itemsSourceUri, the
            # same hand-off every lane producer uses.
            "scenes": artifact.to_payload()["artifact"],
            "report": {
                "placed": [
                    {
                        "key": p.key,
                        "heading": by_key[p.key].get("heading"),
                        "start_ms": p.start_ms,
                        "end_ms": p.end_ms,
                        "method": p.method,
                        "anchors": p.anchors,
                        "confidence": p.confidence,
                    }
                    for p in placed
                ],
                "unplaced": unplaced,
            },
            "summary": {
                "scene_count": len(scenes),
                "placed_count": len(placed),
                "unplaced_count": len(unplaced),
                "transcript_rows": len(rows),
                "cuts": len(cuts),
                "snapped": bool(cuts),
                # Whether a picture pass was wired, how many scenes it saw, and how many
                # of the placed scenes it placed (the rest were placed from dialogue).
                "vision_pass": vision is not None,
                "vision_segments": len(vision) if vision is not None else 0,
                "vision_placed_count": vision_placed,
            },
        }
    )
