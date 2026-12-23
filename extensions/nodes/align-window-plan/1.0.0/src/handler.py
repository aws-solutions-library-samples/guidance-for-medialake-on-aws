"""Plan a transcript's alignment into bounded batches for a ``map-items`` fan-out.

``transcribe-speech`` → this → ``map-items`` (processor: ``align-window-submit``) →
``align-window-collect`` → ``split-sentences-submit``.

WHY THE ALIGNMENT IS BATCHED

``align-words-submit`` 1.0.0 puts EVERY span of the programme into one ``transcriptSpans``
list, so the whole asset is aligned by one model invocation. That invocation runs in a Lambda
worker whose ceiling is about 840 s, and the measured worst case is 0.21 s of model time per
audio second. On a test deployment three programmes of 4140-5687 s failed alignment at 840-847 s: the job
was one whole-asset job, and nothing was wrong with any of its spans.

This node plans the spans exactly as ``align-words-submit`` does (the planning code below is
a verbatim copy, kept in step by ``extensions/nodes/tests/test_windowed_alignment_composes_
with_collect.py``), then groups consecutive spans into batches whose extent is at most
``batchSeconds``. Each batch becomes one Map iteration and one alignment job, so one job's
worst-case model time is ``batchSeconds * 0.21`` rather than the programme's.

The whole-buffer path is kept: audio no longer than one encoder pass is planned as ONE item
with no spans, which is the path whose parity numbers were measured.

"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core import cues  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)

log = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_BATCH_SECONDS",
    "MAX_BATCH_SECONDS",
    "MAX_SPANS_PER_BATCH",
    "MIN_BATCH_SECONDS",
    "audio_seconds_to_encode",
    "group_spans",
    "handler",
    "plan_transcript_spans",
    "resolve_transcript",
    "split_oversized_spans",
    "transcript_digest",
]

#: Audio seconds per alignment job by default. 1200 s costs at most ~252 s of model time at
#: the measured worst case of 0.21 s per audio second, well under the ~840 s worker ceiling.
DEFAULT_BATCH_SECONDS = 1200.0

#: The smallest batch accepted: one encoder pass. A smaller batch only multiplies jobs.
MIN_BATCH_SECONDS = 120.0

#: The largest batch accepted. 3000 s costs ~630 s of model time at the measured worst case,
#: plus the cold start and model download, which is as close to the ~840 s worker ceiling as
#: is safe to go.
MAX_BATCH_SECONDS = 3000.0

#: The Models Service schema's cap on ``transcriptSpans`` per request (models.ts).
MAX_SPANS_PER_BATCH = 500

JOURNAL_PLANNED = "WORD_ALIGNMENT_PLANNED"
JOURNAL_NO_SPEECH = "WORD_ALIGNMENT_NO_SPEECH"

#: What the run's output says when the file has no speech.
NO_SPEECH_NOTE = (
    "Transcription heard no speech in this file, so there is nothing to align or diarize: "
    "no speaker turns and no captions were written."
)

#: The service schema's cap on the transcript, restated so a caller is not told a
#: different limit depending on which side rejects first.
#:
#: This is a TRANSCRIPT-shaped bound and it is not the binding one. The registry caps the
#: model at 720 seconds of audio — m2cv6's largest chunk — and at any realistic speaking
#: rate that is reached first: 720 s is roughly 2,000 words, well under 20,000 characters.
#: The character cap is here for the pathological input (a wall of text against a short
#: clip) that would otherwise build a trellis out of proportion to the audio.
MAX_TRANSCRIPT_CHARS = 1_000_000

#: Longest audio the alignment image will encode in ONE forward pass, in seconds. Restated
#: from ``align.MAX_ALIGN_SECONDS_PER_PASS`` so the caller decides to split BEFORE paying for
#: a refusal, and gated against drift by
#: ``extensions/nodes/tests/test_align_span_budget_matches_image.py``.
MAX_SINGLE_PASS_SECONDS = 120.0

#: Budget for one planned span. Below the image's per-pass ceiling on purpose: the ceiling is
#: where it is KNOWN to fail and this is where it is known to work, and a span is only ever
#: cut at an ASR cue boundary, so the planner cannot always hit its budget exactly.
DEFAULT_SPAN_SECONDS = 60.0

#: A span shorter than this is REFUSED by the image, so the planner must not emit one.
#:
#: wav2vec2's feature extractor has a 320-sample stride, and the image sanity-checks the
#: stride it DERIVES from the graph's own shapes — ``samples / frames`` — against that nominal
#: value with a tolerance of 8. As the image's own comment notes, the derived value "runs
#: slightly high on short inputs" because the final frame is partial: the ratio approaches 320
#: from above as the input grows. Below about 1.7 s it exceeds 328 and the bundle is refused.
#:
#: Measured, not assumed. A 61-minute run failed alignment on exactly this:
#:
#:     derived stride 332.8 samples/frame is not within 8 of wav2vec2's nominal 320:
#:     9984 samples produced 30 frames
#:
#: 9984 samples is 0.624 s — a single short trailing cue that became its own span. 3.0 s
#: derives 324.3, which clears the tolerance with room, and costs nothing: a coalesced span is
#: at most 63 s against the image's 120 s per-pass ceiling.
#:
#: This is a LATENT limit that a longer asset merely makes likely. The 20-minute run's 78 cues
#: happened not to leave a short remainder; the 61-minute run's 261 cues did.
MIN_SPAN_SECONDS = 3.0


def _cue_rows(segments: Any) -> list[tuple[float, float, str]]:
    """``(start, end, text)`` per cue, from the segment-plane rows ``transcribe-speech`` emits.

    Reads the same OTIO ``timeRange`` and ``payload.label`` the transcribe step wrote, via the
    layer's own ``range_bounds`` rather than a second parser — one shape, one reader.
    """
    if not isinstance(segments, list):
        return []
    rows: list[tuple[float, float, str]] = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        bounds = cues.range_bounds(segment.get("timeRange") or segment.get("time_range") or {})
        payload = segment.get("payload")
        text = ""
        if isinstance(payload, dict):
            text = str(payload.get("label") or "").strip()
        if bounds is None or not text:
            continue
        rows.append((bounds[0], bounds[1], text))
    rows.sort(key=lambda row: (row[0], row[1]))
    return rows


def audio_seconds_to_encode(data: dict[str, Any]) -> tuple[float | None, str]:
    """``(seconds, where it came from)`` — how much AUDIO a single pass would encode.

    THE AUDIO DURATION, NOT THE TRANSCRIPT EXTENT, and the distinction is not academic. With
    no spans the image encodes the whole buffer it loaded, including any stretch the VAD found
    no speech in. A 206 s asset whose speech stops at 105 s has a 105 s transcript and still
    costs 206 s of self-attention: gating on the extent let exactly that asset through to be
    refused by the image, which is how this was found.

    The extent remains the fallback because it is a genuine LOWER BOUND on the media when
    nothing upstream probed a duration — it cannot see trailing silence, which is precisely
    the case that matters here, so it is used only when there is nothing better.
    """
    for key in ("duration_seconds", "durationSeconds"):
        value = data.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return float(value), key
    segments = data.get("segments")
    extent = cues.transcript_extent_seconds(segments if isinstance(segments, list) else [])
    if extent is not None:
        return extent, "transcript_extent"
    return None, "unknown"


def plan_transcript_spans(
    segments: Any,
    *,
    span_seconds: float = DEFAULT_SPAN_SECONDS,
    min_span_seconds: float = MIN_SPAN_SECONDS,
) -> list[dict[str, Any]]:
    """Group ASR cues into spans small enough for one encoder pass each.

    Cut ONLY at cue boundaries. A cue boundary is a pause the decoder itself noticed, so the
    crop lands in silence; cutting on a fixed clock would truncate a word mid-utterance and
    the trellis would place the surviving half against whatever audio remained, silently.

    A single cue longer than the budget becomes its own oversized span rather than being
    split — there is no boundary inside it to cut at, and the image refuses anything still
    over its own per-pass ceiling with a message that names the cause. Truncating the text to
    fit would be the one outcome worse than refusing.

    The concatenated span transcripts equal the transcript ``transcribe-speech`` publishes,
    because that field is likewise ``" ".join(cue labels)``. That is what keeps the submitted
    digest meaningful when spans are used.

    Returns:
        ``[{start, end, transcript}]`` in time order, or ``[]`` when there are no usable cues.
    """
    rows = _cue_rows(segments)
    if not rows:
        return []

    spans: list[dict[str, Any]] = []
    start, end, parts = rows[0][0], rows[0][1], [rows[0][2]]
    for cue_start, cue_end, text in rows[1:]:
        # Extent from the span's start, not the sum of cue durations: what the encoder pays
        # for is the CROP, which includes the pauses between cues.
        if max(cue_end, end) - start > span_seconds and parts:
            spans.append({"start": start, "end": end, "transcript": " ".join(parts)})
            start, end, parts = cue_start, cue_end, [text]
            continue
        end = max(end, cue_end)
        parts.append(text)
    spans.append({"start": start, "end": end, "transcript": " ".join(parts)})
    return _absorb_short_spans(spans, min_seconds=min_span_seconds)


def _absorb_short_spans(spans: list[dict[str, Any]], *, min_seconds: float) -> list[dict[str, Any]]:
    """Ensure no span is short enough for the image to refuse on its derived stride.

    Coalescing FIRST, widening only when coalescing cannot apply, and the order matters.
    Merging a short remainder into its neighbour keeps text and audio matched — the
    neighbour's crop simply grows to cover both — whereas widening a crop past its text
    leaves the CTC blank to absorb audio that has no words in it. Both are safe; the first
    is better.

    But coalescing is REFUSED when it would push the neighbour past
    :data:`MAX_SINGLE_PASS_SECONDS`. That is not hypothetical tidiness: a single oversized
    cue is already allowed to be its own 200-second span, and merging a 1-second remainder
    into it would trade a stride refusal for a per-pass refusal — the same failure with a
    different message. When that happens the short span is widened in place instead, which
    leaves every other span untouched.

    Merged BACKWARDS into the predecessor by preference, because a short span is almost
    always the trailing remainder of the grouping loop: the last cue after the budget forced
    a cut. A leading short span has no predecessor and merges forward instead.

    Either way the concatenated transcripts are unchanged, which is what keeps the submitted
    digest meaningful.
    """
    if not spans:
        return spans

    def length(span: dict[str, Any]) -> float:
        return span["end"] - span["start"]

    def join(first: dict[str, Any], second: dict[str, Any]) -> str:
        return " ".join(part for part in (first["transcript"], second["transcript"]) if part)

    absorbed: list[dict[str, Any]] = []
    for span in spans:
        current = dict(span)
        if absorbed and length(current) < min_seconds:
            previous = absorbed[-1]
            if current["end"] - previous["start"] <= MAX_SINGLE_PASS_SECONDS:
                previous["transcript"] = join(previous, current)
                previous["end"] = max(previous["end"], current["end"])
                continue
        absorbed.append(current)

    # A leading short span has no predecessor; give it the NEXT one where that fits.
    while (
        len(absorbed) > 1
        and length(absorbed[0]) < min_seconds
        and absorbed[1]["end"] - absorbed[0]["start"] <= MAX_SINGLE_PASS_SECONDS
    ):
        head, following = absorbed[0], absorbed[1]
        following["transcript"] = join(head, following)
        following["start"] = min(head["start"], following["start"])
        absorbed.pop(0)

    # Whatever could not be coalesced is widened in place. The crop grows; the text does not.
    # This is the same remedy ``plan_windows`` applies to a short decode window in the ASR
    # path, for the same reason — a crop can be widened but a model's front end cannot be
    # talked out of its stride.
    for span in absorbed:
        if length(span) < min_seconds:
            span["end"] = span["start"] + min_seconds

    return _absorb_unalignable_spans(absorbed)


#: What the alignment model's alphabet can score: ``a-z``, apostrophe, hyphen. Restated from
#: the image's ``tokenize`` so a span it cannot possibly place is never submitted.
_ALIGNABLE = re.compile(r"[A-Za-z'\-]")


def _absorb_unalignable_spans(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove any span whose transcript has nothing the alphabet can score.

    The image refuses such a span — "the transcript contains no characters this alphabet can
    align (a-z, apostrophe, hyphen)" — and it refuses the WHOLE JOB, so one unalignable span
    loses the alignment for the entire asset. Measured on a 51-minute drama: the run died at
    ``wait_align`` after transcription had already succeeded.

    It never came up on the podcast corpus because every cue there had words in it. On
    theatrical content the ASR legitimately returns cues that are all music notation or
    punctuation over a scored passage, and a span built only from those is unalignable while
    being a correct transcript of that audio.

    MERGED WHERE THAT FITS, DROPPED WHERE IT DOES NOT — and the difference from
    :func:`_absorb_short_spans` is the point. A short span holds real words that need timing,
    so it must never be discarded; it is widened in place when it cannot be coalesced. An
    unalignable span holds NO alignable words by definition, so there is nothing to lose by
    dropping it, and widening it would submit the same refusal with a longer crop. A first
    version of this function only merged, which left every unalignable span whose neighbour
    would exceed ``MAX_SINGLE_PASS_SECONDS`` still going to the model — the exact case that
    fails, since a music passage tends to sit minutes away from the nearest dialogue.

    The concatenated span transcripts therefore no longer equal ``transcribe-speech``'s
    transcript when a span is dropped. That is safe HERE and only here: the digest this node
    records is never verified at collect (see the handler's note — the resume payload carries
    no second copy to compare against), and the meaningful digest check is
    ``split-sentences``', which is built from the aligner's WORD LIST rather than from these
    spans. The dropped text is still in the transcript document; it simply has no word timings,
    which is the truth about music.

    If EVERY span is unalignable the list is returned unchanged: the asset genuinely has no
    alignable text, and the image's refusal is then the correct answer rather than something to
    work around by submitting nothing.
    """
    if not spans:
        return spans

    def alignable(span: dict[str, Any]) -> bool:
        return bool(_ALIGNABLE.search(str(span.get("transcript") or "")))

    if not any(alignable(span) for span in spans):
        return spans

    def join(first: dict[str, Any], second: dict[str, Any]) -> str:
        return " ".join(part for part in (first["transcript"], second["transcript"]) if part)

    merged: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    for span in spans:
        current = dict(span)
        if not alignable(current):
            if merged and current["end"] - merged[-1]["start"] <= MAX_SINGLE_PASS_SECONDS:
                previous = merged[-1]
                previous["transcript"] = join(previous, current)
                previous["end"] = max(previous["end"], current["end"])
            else:
                # No reachable neighbour. Held back rather than merged forward blindly: the
                # next span may itself be unalignable, and chaining them would build a crop
                # of pure music.
                pending.append(current)
            continue

        # An alignable span absorbs whatever is pending, where the combined crop fits.
        for held in pending:
            if current["end"] - held["start"] <= MAX_SINGLE_PASS_SECONDS:
                current["transcript"] = join(held, current)
                current["start"] = min(held["start"], current["start"])
        pending.clear()
        merged.append(current)

    return merged


def split_oversized_spans(
    spans: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(alignable, oversized)`` — spans the image can encode in one pass, and the rest.

    An oversized span is a SINGLE cue longer than :data:`MAX_SINGLE_PASS_SECONDS`: the planner
    never joins cues past the budget, so only one cue can produce one. There is no boundary
    inside it to cut at, and cutting on a clock would time its words against the wrong audio
    without any error. The image refuses such a span, and it refuses the WHOLE JOB — on a test deployment a
    single 122.1 s cue in a 22-minute interview lost the word timings for all of it.

    So it is left out of alignment, exactly as an unalignable span is: its words keep the
    cue-level timing the ASR gave them, and every other span aligns. Reported, not silent —
    the caller counts it into the output.

    If EVERY span is oversized the list is returned unchanged, so the image's refusal (which
    names the cause) is still the answer rather than an empty submission.
    """
    fits = [s for s in spans if s["end"] - s["start"] <= MAX_SINGLE_PASS_SECONDS]
    if not fits:
        return spans, []
    return fits, [s for s in spans if s["end"] - s["start"] > MAX_SINGLE_PASS_SECONDS]


def _resolve(data: dict[str, Any], path: str) -> Any:
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def transcript_digest(text: str) -> str:
    """SHA-256 of exactly what was submitted.

    The collect step re-derives this from the transcript it holds and refuses on a
    mismatch. Without it, a pipeline that changed the transcript between the two steps
    would map word timings onto different words and report success.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def resolve_transcript(config: dict[str, Any], data: dict[str, Any]) -> tuple[str | None, str]:
    """``(text, path)`` — the transcript to align, and where it was read from.

    ``text`` is ``None`` when the path holds no string at all (a broken wire), and ``""``
    when transcription ran and heard nothing (a file with no speech)."""
    path = str(config.get("transcriptPath") or "text")
    value = _resolve(data, path)
    if isinstance(value, str):
        return value, path
    return None, path


def group_spans(
    spans: list[dict[str, Any]],
    *,
    batch_seconds: float,
    max_spans: int = MAX_SPANS_PER_BATCH,
) -> list[dict[str, Any]]:
    """Group consecutive spans into batches of at most ``batch_seconds`` extent.

    Extent from the batch's first start to its last end, pauses included, because every span
    of a batch is aligned by the same job and that job's model time grows with the audio it
    encodes. A span is never split: a single span longer than the budget (only possible when
    the planner had nothing else to offer) becomes its own batch.

    Returns ``[{index, start, end, spans, transcript}]`` in time order, where ``transcript``
    is the batch's span transcripts joined with a space.
    """
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for span in spans:
        if current:
            extent = max(span["end"], current[-1]["end"]) - current[0]["start"]
            if extent > batch_seconds or len(current) >= max_spans:
                batches.append(current)
                current = []
        current.append(span)
    if current:
        batches.append(current)

    items: list[dict[str, Any]] = []
    for index, batch in enumerate(batches):
        items.append(
            {
                "index": index,
                "start": batch[0]["start"],
                "end": max(span["end"] for span in batch),
                "spans": [
                    {"start": s["start"], "end": s["end"], "transcript": s["transcript"]}
                    for s in batch
                ],
                "transcript": " ".join(s["transcript"] for s in batch),
            }
        )
    return items


def _batch_seconds(config: dict[str, Any]) -> float:
    raw = config.get("batchSeconds")
    if raw in (None, ""):
        return DEFAULT_BATCH_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"batchSeconds must be a number, got {raw!r}") from exc
    if value < MIN_BATCH_SECONDS:
        raise NodeContractError(
            f"batchSeconds is {value:g}; the minimum is {MIN_BATCH_SECONDS:g} (one encoder "
            "pass). A smaller batch only multiplies jobs."
        )
    if value > MAX_BATCH_SECONDS:
        raise NodeContractError(
            f"batchSeconds is {value:g}; the maximum is {MAX_BATCH_SECONDS:g}. Each batch is "
            "one alignment job in a Lambda worker with a ~840 s ceiling, and the measured "
            "worst case is 0.21 s of model time per audio second, so a larger batch can run "
            "out of time on a long programme."
        )
    return value


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    batch_seconds = _batch_seconds(config)
    transcript, path = resolve_transcript(config, data)
    if transcript is None:
        raise NodeContractError(
            f"{path} resolved to no transcript — this node plans the alignment of a KNOWN "
            "transcript, so it runs downstream of transcription"
        )
    if not transcript.strip():
        # Transcription ran and heard no words: music, silence, effects. That is normal
        # input, not a fault, so the plan is empty and says why; the pipeline routes on
        # `no_speech` and ends the run with nothing written.
        log.info(
            JOURNAL_NO_SPEECH,
            extra={
                "journal_event": JOURNAL_NO_SPEECH,
                "transcript_path": path,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(
            data={
                "items": [],
                "item_count": 0,
                "span_count": 0,
                "oversized_cues_skipped": 0,
                "transcript_sha256": transcript_digest(""),
                "audio_seconds": None,
                "batch_seconds": batch_seconds,
                "no_speech": True,
                "note": NO_SPEECH_NOTE,
            }
        )
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        raise NodeContractError(
            f"the transcript is {len(transcript)} characters, over the {MAX_TRANSCRIPT_CHARS} cap"
        )

    span_seconds = float(config.get("spanSeconds") or DEFAULT_SPAN_SECONDS)
    encode_seconds, duration_source = audio_seconds_to_encode(data)
    span_count = 0
    oversized: list[dict[str, Any]] = []

    # Split ONLY when a single pass cannot work, exactly as align-words-submit does. Below the
    # ceiling the whole-buffer path is the one whose parity numbers were measured.
    if encode_seconds is not None and encode_seconds > MAX_SINGLE_PASS_SECONDS:
        spans = plan_transcript_spans(data.get("segments"), span_seconds=span_seconds)
        if not spans:
            raise NodeContractError(
                f"the audio is {encode_seconds:.1f}s (from {duration_source}), over the "
                f"{MAX_SINGLE_PASS_SECONDS:.0f}s the aligner can encode in one pass, but the "
                "upstream cues could not be read to split it (expected segment-plane rows "
                f"with timeRange + payload.label in {sorted(data)}). Aligning it whole would "
                "be killed by the runtime, so this refuses instead of planning a request "
                "that cannot succeed."
            )
        spans, oversized = split_oversized_spans(spans)
        if oversized:
            log.warning(
                "WORD_ALIGNMENT_OVERSIZED_CUES_SKIPPED",
                extra={
                    "journal_event": "WORD_ALIGNMENT_OVERSIZED_CUES_SKIPPED",
                    "count": len(oversized),
                    "seconds": [round(s["end"] - s["start"], 1) for s in oversized],
                    "limit_seconds": MAX_SINGLE_PASS_SECONDS,
                    "correlation_id": ctx.correlation_id,
                },
            )
        span_count = len(spans)
        items = group_spans(spans, batch_seconds=batch_seconds)
    else:
        items = [
            {
                "index": 0,
                "start": 0.0,
                "end": encode_seconds,
                "spans": None,
                "transcript": transcript,
            }
        ]

    digest = transcript_digest(transcript)
    log.info(
        JOURNAL_PLANNED,
        extra={
            "journal_event": JOURNAL_PLANNED,
            "item_count": len(items),
            "span_count": span_count,
            "batch_seconds": batch_seconds,
            "audio_seconds": encode_seconds,
            "duration_source": duration_source,
            "transcript_sha256": digest,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "items": items,
            "item_count": len(items),
            "span_count": span_count,
            "oversized_cues_skipped": len(oversized),
            "transcript_sha256": digest,
            "audio_seconds": encode_seconds,
            "batch_seconds": batch_seconds,
            "no_speech": False,
            "note": None,
        }
    )
