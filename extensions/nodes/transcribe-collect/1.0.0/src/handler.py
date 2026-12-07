"""Transcribe (Collect) node handler — READ a finished async transcript.

A transcript of a PADDED window keeps only the words the window owns. A window staged
from whole store segments carries a few seconds of its neighbours' audio; the downstream
slice write clips each cue's TIME to the window but keeps its TEXT, so a cue straddling
the edge would be kept whole by one window and its words transcribed again by the next.
With ``sliceStartSeconds`` / ``sliceEndSeconds`` (and the stem's ``timeOffsetSeconds``)
set, a cue the provider times word by word is cut to the words that START inside the
slice, its text and range rebuilt from them; a cue with none is dropped. Each word is
published once, by the window it starts in, and that window heard all of it.

Same outputs as 1.2.0, different input. Where 1.2.0 calls a synchronous provider
and waits inside the Lambda, 1.3.0 reads a job that has *already* completed: the
pipeline submitted it with ``transcribe-submit``, parked on
``wait-for-async-job``, and the provider's own completion event resumed the
execution through the async-job completion router. This node then makes exactly
one read. **It never polls** — there is nothing left to wait for by the time it
runs.

    presign-url → transcribe-submit → wait-for-async-job
                → transcribe-audio 1.3.0 → update-asset-metadata ×2

Use 1.2.0 for a synchronous provider (fal), 1.3.0 for a batch one (Amazon
Transcribe). Nothing else differs, and that is deliberate: **the output surface is
byte-identical to 1.2.0's** apart from an added ``job_id``, so both feed the same
two ``update-asset-metadata`` steps with the same ``itemsSourcePath: segments``
and ``sourcePath: transcript_summary``, and swapping versions in a pipeline needs
no other edit.

The subject asset id comes off the job handle's ``metadata``, not the trigger
payload: after the pause the trigger is out of scope, and ``metadata`` is the only
channel the completion router carries through the resume.

This node is a PURE PRODUCER — it writes no metadata anywhere. Every metadata
mutation in a pipeline must be visible in the DAG as one of the two dedicated
metadata nodes, so the canonical transcription pipeline pairs this node
with two `update-asset-metadata` steps: one at `grain=segments` publishing
`output.segments` as a new version of a timeline namespace, and one at
`grain=asset` recording `output.transcript_summary` in the governed
`sch-system-asset-transcript` namespace.

Three boundaries are deliberate:

* **The provider is never touched here.** ``ctx.models.get_job()``
  calls the Models Service, which owns credential resolution, per-tenant policy,
  cost attribution and the provider-specific response shape. No API key is ever
  in reach of this node.
* **Normalization already happened.** The Models Service returns OpenTimelineIO
  time ranges (``start_time`` + ``duration`` — never an end), matching the Asset
  Service's ``TimeRange``. The timings pass through untouched — a node that
  recomputed timings would be a second place for the timebase to drift.
* **The output surface is TOTAL.** Every key this handler returns is present on
  every outcome, empty transcript included, and ``transcript_summary`` pre-shapes
  the asset-whole report in the governed namespace's own field names. Both
  properties exist for the same reason: a pipeline template that references a key
  which is absent gets the literal ``"{{nodes...}}"`` string substituted, and a
  governed namespace will either persist that verbatim into a string field or
  reject the whole write with a 422. A partial output surface is therefore a
  correctness problem downstream, not a convenience one.

The one piece of real arithmetic is the end clamp. Whisper-family models report
a final cue that ends slightly past the media (observed live: a 21.64s cue end on
21.6s of audio), and the segment plane validates a batch ALL-OR-NOTHING against
the asset's probed duration — so a single 40-millisecond overshoot would
otherwise discard an entire transcript at the downstream write. Cue ends are
clamped to the asset's own probed duration, which is the exact bound the write
path checks.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
from typing import Any

# Add src to path for sibling module imports.
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside Lambda (tests).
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
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Journal event names.
JOURNAL_TRANSCRIBED = "AUDIO_TRANSCRIBED"
JOURNAL_EMPTY = "TRANSCRIPT_EMPTY"

#: Fallback model id reported on the outputs when the job handle carried none.
#:
#: Only provenance — this version never chooses a model. The model was chosen and
#: invoked by ``transcribe-submit``, which records what actually ran on the job
#: handle's metadata.
DEFAULT_MODEL = "aws-transcribe/batch"


def _coerce_positive_float(value: Any) -> float | None:
    """Coerce a config value (int/float/blank string) to a float > 0, else None."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _seconds_param(
    config: dict[str, Any], name: str, *, allow_negative: bool = False
) -> float | None:
    """A finite number of seconds from config, ``None`` when blank or absent.

    Non-negative unless ``allow_negative``: a media offset is below zero when the
    media starts before the asset (a cut's first window, staged from a store
    segment that began before the cut).
    """
    value = config.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, str) and "{{" in value:
        raise ValueError(
            f"transcribe-audio: unresolved variable in {name} {value!r} — the referenced "
            "upstream output was not present."
        )
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"transcribe-audio: {name} must be a number of seconds, not {value!r}"
        ) from None
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"transcribe-audio: {name} must be a finite number, not {value!r}")
    if number < 0 and not allow_negative:
        raise ValueError(f"transcribe-audio: {name} must be a finite number >= 0, not {value!r}")
    return number


def _slice_config(config: dict[str, Any]) -> tuple[float, tuple[float, float]] | None:
    """``(offset, (slice_start, slice_end))`` when a slice is configured, else ``None``.

    The slice is on the ASSET timeline, as the downstream segment write takes it; the
    offset places the transcribed media on it (a cue at ``t`` in the media is at
    ``t + offset`` on the asset).
    """
    start = _seconds_param(config, "sliceStartSeconds")
    end = _seconds_param(config, "sliceEndSeconds")
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise ValueError(
            "transcribe-audio: 'sliceStartSeconds' and 'sliceEndSeconds' are set together or not at all"
        )
    if not start < end:
        raise ValueError(
            f"transcribe-audio: the slice must be [start, end) with start < end; got [{start}, {end})"
        )
    return _seconds_param(config, "timeOffsetSeconds", allow_negative=True) or 0.0, (start, end)


def _timed_words(segment: dict[str, Any]) -> list[tuple[str, float, float, float | None]] | None:
    """The cue's words as ``(word, start, end, probability)``, or ``None``.

    ``None`` unless EVERY word is timed and the words rebuild the cue's text: only
    then can the cue be cut at a word without losing or inventing any of it. A
    provider that times no words, or reports only some of them, leaves the cue whole.
    """
    raw = segment.get("words")
    if not isinstance(raw, list) or not raw:
        return None
    words: list[tuple[str, float, float, float | None]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            return None
        word = str(entry.get("word") or "").strip()
        try:
            start = float(entry["start"])
            end = float(entry["end"])
        except (KeyError, TypeError, ValueError):
            return None
        if not word or end < start:
            return None
        probability = entry.get("probability")
        words.append(
            (
                word,
                start,
                end,
                float(probability) if isinstance(probability, (int, float)) else None,
            )
        )
    text = " ".join(str(segment.get("text") or "").split())
    if " ".join(w[0] for w in words) != text:
        return None
    return words


def _own_slice_words(
    segments: list[dict[str, Any]], offset: float, span: tuple[float, float]
) -> tuple[list[dict[str, Any]], int]:
    """Keep, of each cue, the words that start inside the slice.

    Returns ``(segments, trimmed_count)``: a cue wholly the slice's passes through
    unchanged; one with some words outside it is rebuilt from the rest (text, range
    and confidence), in its own timebase; one with none inside is removed. Both of
    the last two count as trimmed. A cue without complete word timings is left for
    the segment write to clip by time, as before.
    """
    low, high = span
    kept: list[dict[str, Any]] = []
    trimmed = 0
    for segment in segments:
        if not isinstance(segment, dict):
            kept.append(segment)
            continue
        words = _timed_words(segment)
        if words is None:
            kept.append(segment)
            continue
        owned = [w for w in words if low <= w[1] + offset < high]
        if len(owned) == len(words):
            kept.append(segment)
            continue
        trimmed += 1
        if not owned:
            continue
        time_range = segment.get("timeRange") or segment.get("time_range") or {}
        bounds = _range_bounds(time_range)
        start_rate, duration_rate = (bounds[2], bounds[3]) if bounds is not None else (1.0, 1.0)
        start = owned[0][1]
        end = max(w[2] for w in owned)
        rebuilt = {
            key: value
            for key, value in segment.items()
            if key not in ("timeRange", "time_range", "text", "words", "confidence")
        }
        rebuilt["timeRange"] = {
            "start_time": {"value": start * start_rate, "rate": start_rate},
            "duration": {"value": (end - start) * duration_rate, "rate": duration_rate},
        }
        rebuilt["text"] = " ".join(w[0] for w in owned)
        probabilities = [w[3] for w in owned if w[3] is not None]
        rebuilt["confidence"] = (
            round(sum(probabilities) / len(probabilities), 4)
            if len(probabilities) == len(owned)
            else segment.get("confidence")
        )
        kept.append(rebuilt)
    return kept, trimmed


def _job_handle(data: dict[str, Any]) -> dict[str, Any]:
    """The job handle carried through the pause by the completion router.

    The resume payload is
    ``{job_handle: {event_source, job_id, metadata}, terminal_status, ...}``.
    An early-arrival (buffered) completion produces the same shape, so both paths
    read identically here.
    """
    handle = data.get("job_handle")
    return handle if isinstance(handle, dict) else {}


def _handle_metadata(data: dict[str, Any]) -> dict[str, Any]:
    """The submit node's metadata block, as persisted with the task token."""
    metadata = _job_handle(data).get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the subject asset id from config, then the job handle.

    The job handle's ``metadata`` is checked before the raw payload because after
    the pause it is the only place the id still exists — the pipeline's trigger
    payload is out of scope by the time this node runs.
    """
    asset_id = str(config.get("assetId") or "").strip()
    if asset_id:
        return asset_id
    from_handle = _handle_metadata(data).get("asset_id")
    if from_handle:
        return str(from_handle).strip()
    detail = data.get("detail")
    if not isinstance(detail, dict):
        detail = {}
    candidate = (
        data.get("asset_id")
        or data.get("assetId")
        or detail.get("asset_id")
        or detail.get("assetId")
    )
    return str(candidate).strip() if candidate else ""


def _resolve_job_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the transcription job id from config, then the job handle.

    ``inputs.data.job_handle.job_id`` is what ``wait-for-async-job`` emits on
    resume, which makes "submit → wait → read" work with no configuration.
    """
    configured = str(config.get("jobId") or "").strip()
    if configured:
        return configured
    candidate = _job_handle(data).get("job_id") or data.get("job_id") or data.get("jobId")
    return str(candidate).strip() if candidate else ""


def _resolve_model_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Model id to report as provenance.

    Taken from the job handle, because that records what the submit step actually
    resolved and invoked. A configured value may be an alias, and an alias can be
    re-pointed later, so recording it would leave the outputs claiming a model
    that no longer means what it did at transcription time.
    """
    from_handle = str(_handle_metadata(data).get("model_id") or "").strip()
    if from_handle:
        return from_handle
    override = str(config.get("modelOverride") or "").strip()
    if override:
        return override
    return str(config.get("model") or "").strip() or DEFAULT_MODEL


def _transcript_summary(
    *,
    status: str,
    language: Any,
    model_id: str,
    cue_count: int,
    character_count: int,
    duration_seconds: float | None,
    clamped_count: int,
    dropped_count: int,
) -> dict[str, Any]:
    """The asset-whole summary block, in the field names of the governed
    ``sch-system-asset-transcript`` namespace.

    Emitted as ONE dict so the pipeline's ``update-asset-metadata`` step can
    reference it with a single ``sourcePath`` rather than eight
    ``{{nodes.transcribe.output.*}}`` placeholders. That is not a cosmetic
    preference: an unresolved placeholder is substituted as the LITERAL
    ``"{{nodes...}}"`` string, which a governed namespace either persists
    verbatim into a string field or rejects with a 422 that kills the step. One
    dict cannot be half-resolved.

    ``transcriptLayer`` is deliberately NOT here: this node does not write the
    lane and cannot know which namespace the pipeline's segment-writer step
    targets. The writer's step (or the template) supplies it — the canonical
    template merges a static ``{"transcriptLayer": "audio.transcript"}`` under
    this block.

    **Every key is always present and correctly typed**, on every return path
    of this handler. ``language`` degrades to ``"und"`` (ISO 639-2 for
    undetermined) rather than ``None``, because the field is filterable and a
    missing value would otherwise become an unfilterable hole; ``und`` is the
    standard way to say "the model did not tell us".
    """
    return {
        "transcriptStatus": status,
        "transcriptLanguage": str(language) if language else "und",
        "transcriptModel": model_id,
        "transcriptCueCount": cue_count,
        "transcriptCharacterCount": character_count,
        # 0 only when there is genuinely nothing to report — an empty transcript
        # of an unprobed source. The field is a number and null is not one, so
        # there is no way to say "unknown" in it; 0 next to
        # `transcriptStatus: completed` and a non-zero cue count read as a broken
        # run, which is why the caller derives a duration from the transcript
        # itself rather than passing None. See `_transcript_extent_seconds`.
        "transcriptDurationSeconds": float(duration_seconds) if duration_seconds else 0.0,
        "transcriptClampedCount": clamped_count,
        "transcriptDroppedCount": dropped_count,
    }


def _transcript_extent_seconds(items: list[dict[str, Any]]) -> float | None:
    """The end of the last cue, in seconds — a duration the transcript itself proves.

    Used only when the asset has no probed duration. Reporting 0 there was
    deliberate (the field is a number and null is not one) but it reads as a
    failed run: 0 seconds beside `transcriptStatus: completed` and a four-cue
    transcript describes something that did not happen. The last cue's end is a
    real, defensible number — speech was observed up to it — and it is always
    available on this path because a transcript with no readable cue does not
    reach here.

    It is a LOWER BOUND on the media, not the media's duration: trailing silence
    is invisible to a transcript. That is the honest thing to publish when the
    media was never probed, and it is strictly better than 0, which is not a
    lower bound on anything.

    Returns None when no cue has a readable range, so the caller keeps its own
    "nothing to report" answer rather than inheriting a fabricated 0.
    """
    ends = [
        bounds[1]
        for item in items
        if (bounds := _range_bounds(item.get("timeRange") or {})) is not None
    ]
    return max(ends) if ends else None


def _range_bounds(
    time_range: dict[str, Any],
) -> tuple[float, float, float, float] | None:
    """Return ``(start_s, end_s, start_rate, duration_rate)`` for an OTIO range.

    ``None`` when the range is not a readable OTIO ``{start_time, duration}``
    pair. The rates are carried back out so a clamp can be re-expressed in the
    provider's own timebase rather than silently normalising it to seconds.
    """
    if not isinstance(time_range, dict):
        return None
    # The one case boundary: the Models Service REST response is camelCase
    # (``startTime``); the segment plane's OTIO struct is snake
    # (``start_time``). Both are accepted here because this is exactly where
    # the wire is crossed — it is a case translation, not legacy tolerance.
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


def _clamp_segments(
    segments: list[dict[str, Any]],
    duration_seconds: float | None,
    *,
    language: Any = None,
    translated: bool = False,
) -> tuple[list[dict[str, Any]], int, int]:
    """Convert wire segments to segment-plane items, clamping ends to the media.

    Returns ``(items, clamped_count, dropped_count)`` where each item is ready
    for a downstream ``update-asset-metadata`` step's ``itemsSourcePath``
    (grain=segments): ``{"timeRange": {...OTIO...}, "payload": {...}}``, the
    payload in the field names of the seeded ``sch-system-segment-transcript``
    schema — the cue text as ``label``, the provider's speaker tag verbatim as
    ``speaker`` (``speaker_0``; no cosmetic "Speaker X" prefix — display
    belongs to the UI), plus ``confidence``, ``language`` and ``translated``
    when known. Ids are NOT set: the server derives content-addressed
    deterministic ids.

    Why clamping rather than rejecting: a model's final cue routinely ends a few
    hundredths of a second past the media, and the segment plane validates a
    batch all-or-nothing, so the alternative to trimming that cue is throwing
    away the whole transcript at the write step. A cue that starts at or after
    the end of the media is dropped instead — there is no honest range to trim
    it to.
    """
    items: list[dict[str, Any]] = []
    clamped = 0
    dropped = 0

    for segment in segments:
        if not isinstance(segment, dict):
            dropped += 1
            continue
        # The Models Service speaks camelCase on the wire; the OTIO struct is snake.
        time_range = segment.get("timeRange") or segment.get("time_range") or {}
        text = str(segment.get("text") or "").strip()
        bounds = _range_bounds(time_range)
        if not text or bounds is None:
            dropped += 1
            continue

        start_s, end_s, start_rate, duration_rate = bounds
        if start_s < 0:
            dropped += 1
            continue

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

        # The transcript text IS the segment label — that is the field the
        # asset UI's Segment Metadata tab renders and search indexes.
        payload: dict[str, Any] = {"label": text}
        speaker = segment.get("speaker")
        if speaker:
            payload["speaker"] = str(speaker)
        confidence = segment.get("confidence")
        if confidence is not None:
            with contextlib.suppress(TypeError, ValueError):
                payload["confidence"] = float(confidence)
        cue_language = segment.get("language") or language
        if cue_language:
            payload["language"] = str(cue_language)
        if translated:
            payload["translated"] = True

        items.append(
            {
                # Rebuilt in the provider's own timebase so a rate other than
                # seconds survives the clamp intact.
                "timeRange": {
                    "start_time": {"value": start_s * start_rate, "rate": start_rate},
                    "duration": {
                        "value": duration_s * duration_rate,
                        "rate": duration_rate,
                    },
                },
                "payload": payload,
            }
        )

    return items, clamped, dropped


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Read a completed transcription job and emit the transcript as outputs.

    Flow:
        1. Resolve the job id (config → ``inputs.data.job_handle.job_id``) and the
           subject asset id (config → ``job_handle.metadata.asset_id``).
        2. Call ``ctx.models.get_job()`` — ONCE. The job is already
           terminal; the ``ModelJobCompleted`` event is what resumed this
           execution.
        3. Clamp cue ends to the asset's probed duration (see
           :func:`_clamp_segments`).
        4. Emit everything as outputs. WRITES ARE NOT THIS NODE'S JOB: wire
           ``output.segments`` into an ``update-asset-metadata`` step at
           ``grain=segments`` (via ``itemsSourcePath``) and
           ``output.transcript_summary`` into one at ``grain=asset`` (via
           ``sourcePath``), so every metadata mutation is visible in the DAG.

    Args:
        ctx: Node execution context (``ctx.models``, ``ctx.assets``).
        inputs: The ``wait-for-async-job`` resume payload — supplies the job id
            and, through the job handle's metadata, the asset id and model id.

    Returns:
        A :class:`NodeOutput` whose ``data`` carries ``text``, ``language``,
        ``segments`` (the clamped ``{timeRange, payload}`` items),
        ``segment_count``, ``character_count``, ``asset_id``, ``model_id``,
        ``job_id``, ``duration_seconds``, ``clamped_count``, ``dropped_count``,
        ``skipped``, ``status`` and ``transcript_summary``. An empty transcript
        returns ``status="skipped"`` unless ``failOnEmpty`` is on.

    Raises:
        ValueError: No job id, or an empty transcript with ``failOnEmpty`` on.
        RuntimeError: ``ctx.models`` not wired, the provider job failed, or the
            job is somehow still running.
    """
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    job_id = _resolve_job_id(config, data)
    asset_id = _resolve_asset_id(config, data)
    model_id = _resolve_model_id(config, data)
    fail_on_empty = bool(config.get("failOnEmpty", False))
    slice_config = _slice_config(config)
    handle_metadata = _handle_metadata(data)
    translate = bool(handle_metadata.get("translate", config.get("translate", False)))

    if not job_id:
        raise ValueError(
            "transcribe-audio: no transcription job id available — connect a "
            "Wait For Async Job node upstream (its output carries "
            "job_handle.job_id), or set 'jobId' explicitly."
        )
    if "{{" in job_id:
        raise ValueError(
            f"transcribe-audio: unresolved variable in jobId {job_id!r} — the "
            "referenced upstream output was not present."
        )
    if ctx.models is None:
        raise RuntimeError(
            "transcribe-audio: ctx.models is not configured; cannot reach the "
            "Models Service (MODELS_SERVICE_URL missing?)."
        )

    log.info(
        "transcribe-audio: reading completed transcription",
        extra={
            "job_id": job_id,
            "model_id": model_id,
            "asset_id": asset_id,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    job = ctx.models.get_job(job_id)

    status = str(job.get("status") or "").strip().lower()
    if status == "failed":
        # The job's own recorded reason, not a generic one — this is the line an
        # operator reads in the execution history.
        error = job.get("error")
        reason = (
            str(error.get("message") or error.get("code") or error)
            if isinstance(error, dict)
            else str(error or "no reason reported")
        )
        raise RuntimeError(f"transcribe-audio: transcription job {job_id} failed — {reason}")
    if status != "succeeded":
        # Reaching here means the completion event resumed the execution before
        # the job actually finished, which would be a correlation bug. Fail
        # loudly rather than writing an empty transcript over a real one.
        raise RuntimeError(
            f"transcribe-audio: transcription job {job_id} is not complete "
            f"(status={status or 'unknown'!r}); the execution was resumed too early."
        )

    # The transcription envelope the Models Service stored on the job. It is the
    # same shape the inline path returns, so this reader is identical whether the
    # transcription was queued for a batch provider or answered inline by a fast one.
    payload = job.get("result")
    payload = payload if isinstance(payload, dict) else {}
    output = payload.get("output") or {}
    text = str(output.get("text") or "").strip()
    detected_language = output.get("language")
    raw_segments = output.get("segments")
    raw_segments = raw_segments if isinstance(raw_segments, list) else []
    trimmed = 0
    if slice_config is not None:
        raw_segments, trimmed = _own_slice_words(raw_segments, *slice_config)
        # The full text is the provider's, padding included; the slice's is its cues'.
        text = " ".join(
            str(segment.get("text") or "").strip()
            for segment in raw_segments
            if isinstance(segment, dict) and str(segment.get("text") or "").strip()
        )

    log.info(
        JOURNAL_TRANSCRIBED,
        extra={
            "journal_event": JOURNAL_TRANSCRIBED,
            "model_id": model_id,
            "job_id": job_id,
            "asset_id": asset_id,
            "character_count": len(text),
            "cue_count": len(raw_segments),
            "language": detected_language,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # --- No speech ---------------------------------------------------------
    if not text and not raw_segments:
        reason = "the model found no speech in the audio"
        if fail_on_empty:
            raise ValueError(f"transcribe-audio: {reason}.")
        log.info(
            JOURNAL_EMPTY,
            extra={
                "journal_event": JOURNAL_EMPTY,
                "asset_id": asset_id,
                "model_id": model_id,
                "job_id": job_id,
                "tenant_id": ctx.tenant_id,
            },
        )
        # The empty path carries the SAME keys as the success path. A downstream
        # step that reads `duration_seconds` must not have to know which branch
        # produced its input — a template reference to a missing key resolves to
        # the literal placeholder text.
        return NodeOutput(
            data={
                "text": "",
                "language": detected_language,
                "segments": [],
                "segment_count": 0,
                "character_count": 0,
                "asset_id": asset_id,
                "model_id": model_id,
                "job_id": job_id,
                "duration_seconds": None,
                "clamped_count": 0,
                "dropped_count": 0,
                "slice_trimmed_count": trimmed,
                "skipped": True,
                "skipped_reason": reason,
                "status": "empty",
                "transcript_summary": _transcript_summary(
                    status="empty",
                    language=detected_language,
                    model_id=model_id,
                    cue_count=0,
                    character_count=0,
                    duration_seconds=None,
                    clamped_count=0,
                    dropped_count=0,
                ),
            },
            status="skipped",
        )

    # --- Clamp to the media -------------------------------------------------
    # Only read the asset when a bound is actually needed: an explicit override
    # short-circuits it.
    duration_seconds = _coerce_positive_float(config.get("durationSeconds"))
    duration_source = "config" if duration_seconds is not None else "none"
    if duration_seconds is None and asset_id and ctx.assets is not None:
        duration_seconds = ctx.assets.get_duration_seconds(asset_id)
        duration_source = "asset" if duration_seconds is not None else "unprobed"

    items, clamped, dropped = _clamp_segments(
        raw_segments,
        duration_seconds,
        language=detected_language,
        translated=translate,
    )

    # What the SUMMARY reports, which is not always the clamp bound. With no probe
    # there is no bound — nothing was clamped — but the transcript still proves
    # speech up to its last cue, so that is what gets published instead of 0.
    reported_duration = duration_seconds
    if reported_duration is None:
        reported_duration = _transcript_extent_seconds(items)
        if reported_duration is not None:
            duration_source = "transcript"

    if duration_seconds is None:
        # UNCONDITIONAL. This used to live inside `if clamped or dropped:`, so an
        # unprobed asset produced no signal at all: no clamp (there was no bound
        # to clamp against), no warning, and a 0 in the summary. The absence of a
        # bound is the thing worth knowing — a cue that overshoots the media is
        # written as-is on this path.
        log.warning(
            "transcribe-audio: no media duration available, cues are unbounded",
            extra={
                "asset_id": asset_id,
                "duration_source": duration_source,
                "reported_duration_seconds": reported_duration,
                "cue_count": len(items),
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
            },
        )

    if trimmed:
        log.info(
            "transcribe-audio: cut cues to the words the slice owns",
            extra={
                "asset_id": asset_id,
                "slice": list(slice_config[1]) if slice_config else None,
                "offset_seconds": slice_config[0] if slice_config else None,
                "trimmed": trimmed,
                "tenant_id": ctx.tenant_id,
            },
        )

    if clamped or dropped:
        log.info(
            "transcribe-audio: adjusted cues to the media bound",
            extra={
                "asset_id": asset_id,
                "duration_seconds": duration_seconds,
                "duration_source": duration_source,
                "clamped": clamped,
                "dropped": dropped,
                "tenant_id": ctx.tenant_id,
            },
        )

    return NodeOutput(
        data={
            "text": text,
            "language": detected_language,
            "segments": items,
            "segment_count": len(items),
            "character_count": len(text),
            "asset_id": asset_id,
            "model_id": model_id,
            "job_id": job_id,
            "duration_seconds": duration_seconds,
            "clamped_count": clamped,
            "dropped_count": dropped,
            "slice_trimmed_count": trimmed,
            "skipped": False,
            # ``NodeOutput.status`` lands in metadata.json, which templates cannot
            # reach — so the outcome is restated here, in data, where a downstream
            # node can actually read it.
            "status": "completed",
            "transcript_summary": _transcript_summary(
                status="completed",
                language=detected_language,
                model_id=model_id,
                cue_count=len(items),
                character_count=len(text),
                duration_seconds=reported_duration,
                clamped_count=clamped,
                dropped_count=dropped,
            ),
        }
    )
