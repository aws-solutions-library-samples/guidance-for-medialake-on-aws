"""Cue clamping, the transcript summary, and the lyric-specific quality block.

Shared node logic, in the layer for the same reason ``shots.py`` and ``faces.py`` are:
nodes are packaged independently per directory, so the layer is the ONLY import path
between them. This module started life duplicated — byte-identical copies in
``lyrics-transcribe`` and ``lyrics-collect``, because the second was created by splitting
the first around a ``wait-for-async-job`` — and the duplication was recorded as follow-up
work at the time rather than left implicit. This is that follow-up.

A THIRD INSTANCE REMAINS, DELIBERATELY. ``transcribe-audio`` carries the same behaviour as
private functions inside its own ``handler.py`` (``_clamp_segments``, ``_transcript_summary``,
``_transcript_extent_seconds``, ``_range_bounds``). It is NOT migrated here, and that is a
judgement rather than an oversight: 1.4.1 is a shipped, deployed node version with 76
tests, and rewriting its internals to remove a duplication that costs nothing at runtime
would change a working artifact for tidiness. The behaviours are identical by design — the
lyrics output has to be ``transcribe-audio``-compatible so one pipeline template and one
transcript viewer serve both — so if they ever diverge, THAT is the bug, and it will show
up as a template that works against one lane and not the other. Migrating it belongs to
the next change that already has reason to touch that node.

WHAT THE CLAMP IS FOR, RESTATED BECAUSE IT IS THE SUBTLE PART

Whisper-family models routinely end their final cue a few hundredths of a second past
the media, and sung audio makes it worse. The segment plane validates a batch
ALL-OR-NOTHING, so the alternative to trimming that one cue is discarding the entire
transcript at the write step. A cue that STARTS at or after the end of the media is
dropped instead — there is no honest range to trim it to.

WHAT IS GENUINELY DIFFERENT HERE

The quality block. ``transcribe-audio`` has no notion of a decode loop because external
providers do not report one; the internal runner does, and sung audio triggers it far
more than speech. So the summary carries the score, the compression ratio and the loop
verdict, and ``probableLoop`` is REPORTED rather than acted on — "this region
transcribed badly" is a judgement for a reviewer and for the WER baseline, not grounds
for this node to silently discard a transcript.

"""

from __future__ import annotations

import contextlib
from typing import Any

__all__ = [
    "clamp_segments",
    "range_bounds",
    "transcript_extent_seconds",
    "transcript_summary",
]


def range_bounds(time_range: Any) -> tuple[float, float, float, float] | None:
    """``(start_s, end_s, start_rate, duration_rate)`` for an OTIO range, or None.

    Accepts BOTH ``start_time`` and ``startTime``. That is not legacy tolerance: the
    Models Service REST response is camelCase and the segment plane's OTIO struct is
    snake_case, and this function sits exactly where the wire is crossed. The rates come
    back out so a clamp can be re-expressed in the producer's own timebase instead of
    being silently normalised to seconds.
    """
    if not isinstance(time_range, dict):
        return None
    start = time_range.get("start_time") or time_range.get("startTime")
    duration = time_range.get("duration")
    if not isinstance(start, dict) or not isinstance(duration, dict):
        return None
    try:
        start_rate = float(start.get("rate") or 1) or 1.0
        duration_rate = float(duration.get("rate") or 1) or 1.0
        start_s = float(start.get("value", 0)) / start_rate
        duration_s = float(duration.get("value", 0)) / duration_rate
    except (TypeError, ValueError):
        return None
    return start_s, start_s + duration_s, start_rate, duration_rate


def clamp_segments(
    segments: list[Any],
    duration_seconds: float | None,
    *,
    language: Any = None,
    translated: bool = False,
    offset_seconds: float = 0.0,
) -> tuple[list[dict[str, Any]], int, int]:
    """Wire segments to segment-plane items, clamping ends to the media.

    Returns ``(items, clamped_count, dropped_count)``. Each item is
    ``{"timeRange": {...OTIO...}, "payload": {...}}`` ready for an
    ``update-asset-metadata`` step's ``itemsSourcePath`` at ``grain=segments``, with the
    payload in the field names of the seeded ``sch-system-segment-transcript`` schema —
    the lyric line as ``label``, plus ``confidence``, ``language`` and ``translated``
    when known.

    ``offset_seconds`` REBASES every cue from the transcribed audio's own timeline into
    asset time, and it is the ONLY place that happens. A separated stem starts at zero
    while the music it came from starts somewhere else in the asset, so a transcriber
    handed a cropped stem returns times that are correct about the stem and wrong about
    the asset. Doing it here rather than in the runner keeps it to one place: the runner
    also rebases when it is given ``regions`` to crop, and two rebases would apply the
    offset twice — a fault that is invisible in the output, because the cues still look
    like plausible cues.

    Ids are NOT set: the server derives content-addressed deterministic ids, and
    inventing one here would defeat the dedup that gives.
    """
    items: list[dict[str, Any]] = []
    clamped = 0
    dropped = 0

    for segment in segments:
        if not isinstance(segment, dict):
            dropped += 1
            continue
        time_range = segment.get("timeRange") or segment.get("time_range") or {}
        text = str(segment.get("text") or "").strip()
        bounds = range_bounds(time_range)
        if not text or bounds is None:
            dropped += 1
            continue

        start_s, end_s, start_rate, duration_rate = bounds
        if start_s < 0:
            dropped += 1
            continue

        # Rebase into asset time BEFORE any bound is tested. The duration below is the
        # ASSET's, so comparing an un-rebased stem-local time against it would clamp the
        # wrong cues — and on a stem that starts late, would clamp none while placing
        # every cue too early.
        if offset_seconds:
            start_s += offset_seconds
            end_s += offset_seconds

        if duration_seconds is not None:
            if start_s >= duration_seconds:
                # Entirely past the media — nothing truthful to trim it to.
                dropped += 1
                continue
            if end_s > duration_seconds:
                end_s = duration_seconds
                clamped += 1

        duration_s = end_s - start_s
        if duration_s <= 0:
            dropped += 1
            continue

        # The lyric line IS the segment label — the field the asset UI's segment tab
        # renders and search indexes. There is deliberately no `text` field on the
        # transcript schema, and a test in the schema domain asserts its absence.
        payload: dict[str, Any] = {"label": text}
        speaker = segment.get("speaker")
        if speaker:
            payload["speaker"] = str(speaker)
        confidence = segment.get("confidence")
        if confidence is not None:
            # A non-numeric confidence costs the field, never the cue: the lyric line is
            # the payload that matters and a provider's malformed score should not
            # discard it.
            with contextlib.suppress(TypeError, ValueError):
                payload["confidence"] = float(confidence)
        cue_language = segment.get("language") or language
        if cue_language:
            payload["language"] = str(cue_language)
        if translated:
            payload["translated"] = True

        items.append(
            {
                # Rebuilt in the producer's own timebase so a rate other than seconds
                # survives the clamp intact.
                "timeRange": {
                    "start_time": {"value": start_s * start_rate, "rate": start_rate},
                    "duration": {"value": duration_s * duration_rate, "rate": duration_rate},
                },
                "payload": payload,
            }
        )

    return items, clamped, dropped


def transcript_extent_seconds(items: list[dict[str, Any]]) -> float | None:
    """The end of the last cue — a duration the transcript itself proves.

    Used only when the asset has no probed duration. A LOWER BOUND on the media rather
    than its duration (trailing silence is invisible to a transcript), which is the
    honest thing to publish when nothing probed the media, and strictly better than 0 —
    0 beside a completed status and a non-empty transcript describes something that did
    not happen.
    """
    ends = [
        bounds[1]
        for item in items
        if (bounds := range_bounds(item.get("timeRange") or {})) is not None
    ]
    return max(ends) if ends else None


def transcript_summary(
    *,
    status: str,
    language: Any,
    model_id: str,
    cue_count: int,
    character_count: int,
    duration_seconds: float | None,
    clamped_count: int,
    dropped_count: int,
    quality: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The asset-grain summary block, as ONE dict.

    One dict rather than eight outputs because a pipeline references it with a single
    ``sourcePath``. That is not tidiness: an unresolved ``{{nodes...}}`` placeholder is
    substituted as the LITERAL string, which a governed namespace either persists into a
    string field or rejects with a 422 that kills the step. One dict cannot be
    half-resolved.

    ``transcriptLayer`` is deliberately absent — this node does not write the lane and
    cannot know which namespace the pipeline's segment writer targets. The template
    supplies it, which is exactly what lets the same producer feed ``audio.lyrics`` or
    ``audio.transcript`` without a code change.

    Every key is always present and correctly typed on every return path. ``language``
    degrades to ``"und"`` (ISO 639-2 for undetermined) rather than None, because the
    field is filterable and a missing value is an unfilterable hole.
    """
    summary: dict[str, Any] = {
        "transcriptStatus": status,
        "transcriptLanguage": str(language) if language else "und",
        "transcriptModel": model_id,
        "transcriptCueCount": cue_count,
        "transcriptCharacterCount": character_count,
        # 0 only when there is genuinely nothing to report. The field is a number and
        # null is not one, so the caller derives a duration from the transcript itself
        # rather than passing None — see transcript_extent_seconds.
        "transcriptDurationSeconds": float(duration_seconds) if duration_seconds else 0.0,
        "transcriptClampedCount": clamped_count,
        "transcriptDroppedCount": dropped_count,
    }
    if quality:
        # Flattened onto the summary rather than nested, so a governed asset-grain
        # namespace can declare each as its own filterable field. A nested object would
        # need a schema that models it, and the point of these is to be facetable.
        score = quality.get("score")
        if score is not None:
            summary["transcriptQualityScore"] = float(score)
        ratio = quality.get("compressionRatio")
        if ratio is not None:
            summary["transcriptCompressionRatio"] = float(ratio)
        # Always present when a quality block exists, including False: a filter on
        # "show me the loops" matches nothing if the good rows omit the field.
        summary["transcriptProbableLoop"] = bool(quality.get("probableLoop"))
    return summary
