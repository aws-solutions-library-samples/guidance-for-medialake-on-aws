"""Submit a CTC forced alignment and return a job handle.

First half of the alignment chain: ``align-words-submit`` → ``wait-for-async-job`` →
``align-words``.

WHY THIS STEP EXISTS AT ALL

m2cv6's speech-diarization workflow runs one operation per chunk named
``StateRunWhisperAlignWtpsplitModels`` — "Run whisper, align, sentence splitting
models". Alignment sits between the other two because SaT returns CHARACTER offsets and
something has to turn those into times; words are the only thing carrying both
characters and timing. An ASR transcript alone reports segment bounds, so a sentence
boundary landing inside a segment has nowhere precise to go.

``split-sentences-submit`` states the same requirement from the other side: it builds
its text from the WORD LIST rather than the transcript, because a transcript's
punctuation, casing and spacing differ and its offsets would index a string the collect
step cannot reconstruct. This node is what produces that word list.

WHY IT IS ASYNC

Same reason as its three siblings and no other: a node reaches the Models Service
through API Gateway, whose 29-second integration timeout is a hard service limit, and a
request carries a cold start plus a 355 MB model download plus alignment over a chunk
whose size the pipeline chooses. Serving it inline would make the legal chunk size a
function of a gateway timeout.

THE AUDIO AND THE TRANSCRIPT MUST BE THE SAME CHUNK

Enforced as far as it can be here — both are required and the transcript's digest is
recorded — but the pairing itself cannot be verified from inside this node. Aligning a
transcript against audio it did not come from does not fail: the trellis finds a path
regardless and returns a full set of plausible, uniformly wrong timings. Hence the
digest, which lets the collect step prove it is reading the alignment of the text it
still holds.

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
    "handler",
    "resolve_audio_uri",
    "resolve_transcript",
    "transcript_digest",
    "MIN_SPAN_SECONDS",
    "plan_transcript_spans",
    "audio_seconds_to_encode",
]

MODELS_EVENT_SOURCE = "media-lake.models"
ALIGN_MODE = "audio-align"
ALIGN_MODEL_ID = "wav2vec2-align-en-onnx"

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


def resolve_audio_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The audio to align against: explicit config first, then the upstream payload.

    Config first because the pipeline author knows which derivative is the 16 kHz mono
    one, and the upstream of this node is a TRANSCRIPT step whose payload is about text.
    """
    configured = str(config.get("audioUri") or "").strip()
    if configured:
        return configured
    for key in ("audio_uri", "audioUri"):
        candidate = data.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def resolve_transcript(config: dict[str, Any], data: dict[str, Any]) -> tuple[str, str]:
    """``(text, path)`` — the transcript to align, and where it was read from."""
    path = str(config.get("transcriptPath") or "text")
    value = _resolve(data, path)
    if isinstance(value, str):
        return value, path
    return "", path


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    audio_uri = resolve_audio_uri(config, data)
    if not audio_uri.startswith("s3://"):
        raise NodeContractError(
            "no s3:// audio URI to align against — set audioUri, or point it at "
            "audio-normalize's 16 kHz mono asr_derivative "
            f"(resolved {audio_uri!r}). It must be the same audio the transcript came "
            "from: alignment against different audio returns wrong timings, not an error."
        )

    transcript, path = resolve_transcript(config, data)
    if not transcript.strip():
        raise NodeContractError(
            f"{path} resolved to no transcript — this node places a KNOWN transcript in "
            "time and does not decode, so it runs downstream of transcription"
        )
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        raise NodeContractError(
            f"the transcript is {len(transcript)} characters, over the "
            f"{MAX_TRANSCRIPT_CHARS} cap — align per chunk rather than per asset"
        )

    payload: dict[str, Any] = {"audioUri": audio_uri, "transcript": transcript}

    # Split ONLY when a single pass cannot work. Below the ceiling the whole-buffer path is
    # the one whose parity numbers were actually measured, and it normalises the waveform over
    # the whole utterance where the span path normalises per crop — so sending spans anyway
    # would change results on every asset to fix the few that need it.
    span_seconds = float(config.get("spanSeconds") or DEFAULT_SPAN_SECONDS)
    spans: list[dict[str, Any]] = []
    oversized: list[dict[str, Any]] = []
    encode_seconds, duration_source = audio_seconds_to_encode(data)
    if encode_seconds is not None and encode_seconds > MAX_SINGLE_PASS_SECONDS:
        spans = plan_transcript_spans(data.get("segments"), span_seconds=span_seconds)
        if not spans:
            raise NodeContractError(
                f"the audio is {encode_seconds:.1f}s (from {duration_source}), over the "
                f"{MAX_SINGLE_PASS_SECONDS:.0f}s the aligner can encode in one pass, but the "
                "upstream cues could not be read to split it (expected segment-plane rows "
                f"with timeRange + payload.label in {sorted(data)}). Aligning it whole would "
                "be killed by the runtime, so this refuses instead of submitting a request "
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
        payload["transcriptSpans"] = spans

    response = ctx.models.invoke(
        {"providerId": "internal", "providerModelId": ALIGN_MODEL_ID},
        payload,
        mode=ALIGN_MODE,
        async_=True,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
        },
    )

    job_id = response.get("jobId")
    if not job_id:
        raise NodeContractError(
            "the Models Service accepted the alignment request without returning a jobId "
            f"(response keys: {sorted(response)}). Nothing can wait on it."
        )

    digest = transcript_digest(transcript)
    log.info(
        "WORD_ALIGNMENT_SUBMITTED",
        extra={
            "journal_event": "WORD_ALIGNMENT_SUBMITTED",
            "job_id": job_id,
            "chars": len(transcript),
            "transcript_sha256": digest,
            "audio_uri": audio_uri,
            "span_count": len(spans),
            "audio_seconds": encode_seconds,
            "duration_source": duration_source,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # FLAT — what wait-for-async-job reads.
            "event_source": MODELS_EVENT_SOURCE,
            "job_id": job_id,
            "metadata": {
                "capability": ALIGN_MODE,
                "model": ALIGN_MODEL_ID,
                "audio_uri": audio_uri,
                # The digest, not the text: metadata is the only channel that survives
                # the pause, and a transcript is tens of kilobytes where a digest is 64
                # characters.
                "transcript_sha256": digest,
                "transcript_chars": len(transcript),
                "transcript_path": path,
                "span_count": len(spans),
                # Cues longer than one encoder pass, left out of alignment (their words keep
                # the ASR's cue timing). Zero on every asset whose cues all fit.
                "oversized_cues_skipped": len(oversized),
            },
        }
    )
