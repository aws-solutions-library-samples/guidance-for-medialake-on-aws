"""Export Segment Transcript node handler (1.0.0).

Reads an asset's transcript segment lane (``audio.transcript`` by default) and writes
it as the rich JSON transcript document the VoD transcript consumers already read, so a
lane-only asset (a completed live-source hour) runs the same downstream chain as a file
that went through native diarization.

The document is the shape ``build-diarization-output`` registers as ``text/transcript``
(``transcript.py``'s ``build_transcript``) and ``load-output`` parses with
``segmentsPath=sentences``, ``start``/``end`` in seconds, ``speaker_id``, ``text`` and
``confidence``::

    {"audio_duration_sec", "language", "language_confidence", "model_variant",
     "num_global_speakers", "num_sentences",
     "sentences": [{"id", "text", "start", "end", "confidence", "speaker_id"}],
     "source": {...}}

``words`` and ``word_id_range`` are left out: a lane row is a cue, not aligned words,
and nothing downstream reads either.

**Speaker scope.** A live hour's lane is written window by window, one Amazon Transcribe
job per window, and Transcribe numbers the speakers of each job from ``spk_0``. The same
label in two windows is therefore two unrelated speakers as far as the producer knows,
and the downstream graph keys participants on ``{assetId}:{speaker_id}``, so exporting
the label verbatim would merge every window's ``spk_0`` into one person. With
``speakerScope=window`` (the default) each label is prefixed with the ordinal of the run
that wrote the row (``w03_spk_0``): one producer run is one window on a live hour, and a
whole-file producer has a single run, so its labels stay consistent across the asset.
``verbatim`` keeps the stored label.

Times are the lane's own: seconds from the asset's timeline start, which on a derived
hour is the hour's first instant.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections import Counter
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

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

#: The artifact name under the node's execution prefix.
ARTIFACT_NAME = "transcript.json"

_SCOPES = ("window", "verbatim")


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The asset id from config, then the upstream payload (flat or under ``detail``)."""
    asset_id = str(config.get("assetId") or "").strip()
    if asset_id and "{{" not in asset_id:
        return asset_id
    detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
    candidate = (
        data.get("asset_id")
        or data.get("assetId")
        or detail.get("asset_id")
        or detail.get("assetId")
    )
    return str(candidate).strip() if candidate else ""


def _coerce_float(value: Any) -> float | None:
    """int/float/numeric string to float, else None (booleans are not numbers here)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _rational_seconds(value: Any) -> float | None:
    """An OTIO RationalTime ``{value, rate}`` (or a bare number) in seconds."""
    if isinstance(value, dict):
        number = _coerce_float(value.get("value"))
        rate = _coerce_float(value.get("rate")) or 1.0
        return None if number is None else number / rate
    return _coerce_float(value)


def _dig(obj: Any, path: str) -> Any:
    """Follow a dot-path into nested dicts; None when any step is missing."""
    current = obj
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _row_bounds(row: dict[str, Any]) -> tuple[float, float] | None:
    """A row's (start, end) in seconds: its OTIO ``timeRange``, else ``startMs``/``endMs``."""
    time_range = row.get("timeRange") or {}
    start = _rational_seconds(time_range.get("start_time"))
    duration = _rational_seconds(time_range.get("duration"))
    if start is not None and duration is not None:
        return start, start + duration
    start_ms = _coerce_float(row.get("startMs"))
    end_ms = _coerce_float(row.get("endMs"))
    if start_ms is not None and end_ms is not None:
        return start_ms / 1000.0, end_ms / 1000.0
    return None


def _scope_key(row: dict[str, Any]) -> str | None:
    """What a speaker label is local to: the run that wrote the row, else its chunk."""
    run_id = row.get("createdByRunId")
    if run_id:
        return f"run:{run_id}"
    chunk = row.get("chunk")
    if chunk is not None:
        return f"chunk:{chunk}"
    return None


def _build_sentences(
    rows: list[dict[str, Any]],
    *,
    text_field: str,
    speaker_field: str,
    scope: str,
) -> tuple[list[dict[str, Any]], int, int, str | None]:
    """Lane rows to ``sentences[]``.

    Returns ``(sentences, dropped, window_count, language)``. A row with no usable time
    range, no positive length or no text is dropped: ``load-output`` would drop the first
    two anyway, and an empty cue gives a prompt nothing to read.
    """
    timed: list[tuple[float, float, dict[str, Any]]] = []
    dropped = 0
    for row in rows:
        bounds = _row_bounds(row)
        if bounds is None or bounds[0] < 0 or bounds[1] <= bounds[0]:
            dropped += 1
            continue
        payload = row.get("payload") or {}
        text = str(_dig(payload, text_field) or "").strip()
        if not text:
            dropped += 1
            continue
        timed.append((bounds[0], bounds[1], row))
    timed.sort(key=lambda item: (item[0], item[1]))

    # Ordinals in time order of each scope's first row, so w01 is the hour's first window.
    ordinals: dict[str, int] = {}
    for _, _, row in timed:
        key = _scope_key(row)
        if key is not None and key not in ordinals:
            ordinals[key] = len(ordinals) + 1
    width = max(2, len(str(len(ordinals))))

    languages: Counter[str] = Counter()
    sentences: list[dict[str, Any]] = []
    for index, (start, end, row) in enumerate(timed):
        payload = row.get("payload") or {}
        speaker = str(_dig(payload, speaker_field) or "").strip() if speaker_field else ""
        key = _scope_key(row)
        if speaker and scope == "window" and key is not None:
            speaker = f"w{ordinals[key]:0{width}d}_{speaker}"
        confidence = _coerce_float(payload.get("confidence"))
        language = payload.get("language")
        if isinstance(language, str) and language.strip():
            languages[language.strip()] += 1
        sentences.append(
            {
                "id": index,
                "text": str(_dig(payload, text_field)).strip(),
                "start": round(start, 3),
                "end": round(end, 3),
                "confidence": None if confidence is None else round(confidence, 3),
                "speaker_id": speaker,
            }
        )
    language = languages.most_common(1)[0][0] if languages else None
    return sentences, dropped, len(ordinals), language


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Export the asset's transcript lane as a rich JSON transcript and emit its uri."""
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    asset_id = _resolve_asset_id(config, data)
    if not asset_id:
        raise NodePermanentError(
            "export-segment-transcript: no asset id — set 'assetId' or connect an upstream "
            "node that emits asset_id."
        )
    namespace = str(config.get("laneNamespace") or "audio.transcript").strip()
    alias = str(config.get("laneAlias") or "production").strip()
    text_field = str(config.get("laneTextField") or "label").strip()
    # Empty means "omit speakers"; only an absent key takes the lane default.
    raw_speaker_field = config.get("laneSpeakerField")
    speaker_field = "speaker" if raw_speaker_field is None else str(raw_speaker_field).strip()
    scope = str(config.get("speakerScope") or "window").strip()
    if scope not in _SCOPES:
        raise NodePermanentError(
            f"export-segment-transcript: speakerScope must be one of {list(_SCOPES)}, "
            f"got {scope!r}."
        )
    fail_on_empty = bool(config.get("failOnEmpty", False))
    if ctx.assets is None:
        raise RuntimeError("export-segment-transcript: ctx.assets is not configured.")

    rows = ctx.assets.list_segments(asset_id, namespace, alias=alias)
    sentences, dropped, window_count, language = _build_sentences(
        rows, text_field=text_field, speaker_field=speaker_field, scope=scope
    )
    if not sentences and fail_on_empty:
        raise NodePermanentError(
            f"export-segment-transcript: asset {asset_id} has no usable rows in the "
            f"{namespace!r} lane ({alias}); {len(rows)} read, {dropped} dropped."
        )

    duration = ctx.assets.get_duration_seconds(asset_id)
    speakers = {s["speaker_id"] for s in sentences if s["speaker_id"]}
    document: dict[str, Any] = {
        "audio_duration_sec": None if duration is None else round(float(duration), 3),
        "language": language,
        "language_confidence": None,
        "model_variant": None,
        "num_global_speakers": len(speakers),
        "num_sentences": len(sentences),
        "sentences": sentences,
        "source": {
            "kind": "segment_lane",
            "asset_id": asset_id,
            "namespace": namespace,
            "alias": alias,
            "speaker_scope": scope,
            "window_count": window_count,
        },
    }
    uri = ctx.save_artifact(
        ARTIFACT_NAME,
        json.dumps(document, ensure_ascii=False).encode("utf-8"),
        "application/json",
    )
    bucket, _, key = uri[len("s3://") :].partition("/")
    log.info(
        "export-segment-transcript: wrote %d sentences (%d speakers, %d windows) for %s",
        len(sentences),
        len(speakers),
        window_count,
        asset_id,
        extra={"asset_id": asset_id, "rows_read": len(rows), "rows_dropped": dropped},
    )
    return NodeOutput(
        data={
            "uri": uri,
            "bucket": bucket,
            "key": key,
            "asset_id": asset_id,
            "namespace": namespace,
            "alias": alias,
            "sentence_count": len(sentences),
            "speaker_count": len(speakers),
            "window_count": window_count,
            "dropped_count": dropped,
            "duration_seconds": document["audio_duration_sec"],
            "language": language,
        },
        status="completed" if sentences else "skipped",
    )
