"""Derive transcription spans from where the singing actually is.

WHY THIS NODE EXISTS

Whisper's long-form algorithm cuts audio into fixed 30-second windows. A boundary that
lands mid-phrase, or inside an instrumental gap, hands the decoder a window that begins or
ends on something other than speech — which is the documented trigger for its worst failure
mode, emitting one phrase forever with plausible timestamps. Measured on this deployment,
three of four assets tripped the repetition threshold (compression ratio > 2.4, the value
openai/whisper itself uses) on BOTH whisper-small and whisper-large-v3-turbo. A bigger model
did not fix it, which is the clue that the cut points rather than the acoustic model are the
problem.

"Exploiting Music Source Separation for Automatic Lyrics Transcription with Whisper" (ICME
2025 Workshop AI for Music, arXiv:2506.15514) proposes using source separation as a vocal
activity detector to derive segment boundaries instead, and reports a consistent WER
reduction against Whisper's native long-form algorithm — state of the art for an open source
system on Jam-ALT with no training or fine-tuning. This node is that step.

WHAT THIS IS NOT

Three different things in this pipeline get called segmentation and only one of them is this:

- Demucs SOURCE separation splits audio by instrument. It answers "which sound", not "when",
  and emits no timing boundaries at all. Its internal ``segment`` parameter is a memory
  bound on its own processing, not an output.
- MUSIC regions answer "where in the asset is there music". For a two-minute clip that is one
  region covering everything, which is why the runner's ``regions`` parameter has never
  narrowed anything.
- VOCAL ACTIVITY, here, answers "where is someone singing" — many spans inside one music
  region, aligned to sung phrases.

Separation is what makes this possible rather than redundant: on the original mix, energy
tracks the drums. On the isolated vocal stem, energy tracks the voice.

WHY ENERGY AND NOT A VAD MODEL

A learned VAD (silero, webrtc) is trained to find speech in noise. That is the problem
separation has already solved here — the accompaniment is gone, so what remains is voice or
near-silence, and a threshold on frame energy is a direct reading of it. A model would add a
second set of weights to stage, a second cold start and a second thing to pin, to
re-establish a distinction the stem already makes. Reach for one only if the stem turns out
to be noisy enough that energy misreads it.

"""

from __future__ import annotations

import logging
import math
import os
import struct
import tempfile
import wave
from typing import Any

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
    parse_s3_uri,
)

log = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_MAX_SPAN_SECONDS",
    "DEFAULT_MERGE_GAP_MS",
    "DEFAULT_MIN_WINDOW_MS",
    "DEFAULT_MIN_SPAN_MS",
    "DEFAULT_PAD_MS",
    "compute_regions",
    "frame_energies",
    "handler",
]

#: Analysis frame. 20 ms is short enough to place a boundary inside the pause between two
#: sung lines and long enough that one glottal pulse does not read as a frame of silence.
FRAME_MS = 20

#: Gaps shorter than this do not split a span. A breath between lines is not a boundary, and
#: splitting on one produces two windows whose halves each start mid-sentence — the exact
#: failure this node exists to remove. 600 ms is longer than a breath and shorter than the
#: instrumental rest between a verse and a chorus.
DEFAULT_MERGE_GAP_MS = 600

#: Spans shorter than this are dropped. Isolated energy that brief is a cymbal bleeding
#: through the separation or a click, not a lyric, and transcribing it invites a hallucinated
#: word with a confident timestamp.
DEFAULT_MIN_SPAN_MS = 350

#: Padding on each edge. A sung onset ramps up from below the threshold, so a boundary placed
#: exactly where energy crosses it clips the first consonant; the same at the end for a
#: decaying vowel.
DEFAULT_PAD_MS = 250

#: Hard ceiling on one span, in seconds. Whisper's receptive field is 30 s: a longer span is
#: chunked by the runner at fixed offsets, which reintroduces precisely the arbitrary cut this
#: node removes. 28 s leaves room for the padding above without crossing the window.
DEFAULT_MAX_SPAN_SECONDS = 28.0

#: Floor on the audio handed to the decoder, in ms. Whisper pads anything shorter than its
#: 30 s window with silence, so a 1 s span arrives as 1 s of singing followed by 29 s of
#: nothing — a near-empty window, which is the same hallucination trigger this node exists to
#: remove. Measured on CarlyRae before this floor existed: spans of 4 s and under produced
#: 23.0 chars/s against 4.7 chars/s for spans over 10 s, and the transcript's compression
#: ratio went from 2.95 to 10.94 (runaway repetition) purely from the short spans.
#:
#: Short spans are EXPANDED to this length rather than dropped. Dropping loses a real sung
#: line, and the audio either side of a phrase is instrumental the decoder will simply not
#: transcribe — so widening the window costs nothing and gives it context to place the
#: phrase in.
DEFAULT_MIN_WINDOW_MS = 6000

#: Fraction of the loudest frame below which a frame counts as silence. Relative rather than
#: absolute because a stem's level depends on the mix and the separator, so any fixed dBFS
#: threshold would be right for one track and wrong for the next.
DEFAULT_SILENCE_RATIO = 0.02


def frame_energies(
    samples: list[int], *, sample_rate: int, frame_ms: int = FRAME_MS
) -> list[float]:
    """Root-mean-square energy per frame.

    RMS rather than peak: one sample of clipping in a quiet frame should not make it read as
    singing, and RMS is what the ratio threshold below is calibrated against.
    """
    frame_len = max(1, int(sample_rate * frame_ms / 1000))
    energies: list[float] = []
    for start in range(0, len(samples), frame_len):
        frame = samples[start : start + frame_len]
        if not frame:
            break
        total = 0.0
        for value in frame:
            total += float(value) * float(value)
        energies.append(math.sqrt(total / len(frame)))
    return energies


def _split_long_span(
    start_ms: int,
    end_ms: int,
    energies: list[float],
    *,
    max_span_ms: int,
    min_piece_ms: int = DEFAULT_MIN_WINDOW_MS,
) -> list[tuple[int, int]]:
    """Split a span longer than the window at its QUIETEST frame, recursively.

    The quietest point rather than the midpoint: the whole purpose of this node is that cuts
    land where nobody is singing. A span this long has no gap wide enough to have split it
    already, so there is no silence to find — but there is still a least-bad moment, and
    choosing it is strictly better than choosing a clock tick.

    ``min_piece_ms`` keeps every piece long enough to be a usable decoder window. Without it
    this step quietly undoes the widening done in :func:`compute_regions`: a cut placed near an
    edge carves off a sliver, and a sliver is the mostly-silence window that makes the decoder
    hallucinate. Observed on an asset whose singing is nearly continuous — widening merged it
    into one long span, and splitting that span then produced a 0.7 s piece.
    """
    if end_ms - start_ms <= max_span_ms:
        return [(start_ms, end_ms)]
    first = start_ms // FRAME_MS
    last = max(first + 1, end_ms // FRAME_MS)
    # Stay this far from both edges so a split cannot produce a piece below the window floor.
    margin = max(1, int(min_piece_ms / FRAME_MS))
    lo, hi = first + margin, min(last - margin, len(energies) - 1)
    if hi <= lo:
        return [(start_ms, end_ms)]
    quietest = min(range(lo, hi + 1), key=lambda i: energies[i])
    cut_ms = quietest * FRAME_MS
    if cut_ms <= start_ms or cut_ms >= end_ms:
        return [(start_ms, end_ms)]
    return _split_long_span(
        start_ms, cut_ms, energies, max_span_ms=max_span_ms, min_piece_ms=min_piece_ms
    ) + _split_long_span(
        cut_ms, end_ms, energies, max_span_ms=max_span_ms, min_piece_ms=min_piece_ms
    )


def compute_regions(
    energies: list[float],
    *,
    offset_ms: int = 0,
    total_ms: int | None = None,
    silence_ratio: float = DEFAULT_SILENCE_RATIO,
    merge_gap_ms: int = DEFAULT_MERGE_GAP_MS,
    min_span_ms: int = DEFAULT_MIN_SPAN_MS,
    pad_ms: int = DEFAULT_PAD_MS,
    max_span_seconds: float = DEFAULT_MAX_SPAN_SECONDS,
    min_window_ms: int = DEFAULT_MIN_WINDOW_MS,
) -> list[dict[str, int]]:
    """Frame energies to ``[{startMs, endMs}]`` spans in ASSET time.

    ``offset_ms`` is where this audio sits in the asset. It is added LAST, after every
    threshold and merge decision, so the arithmetic is done once in one place — a
    double-applied offset is invisible in the output, which is the same reason the runner
    rebases its own cues rather than asking the caller to.

    An all-silent input yields no spans rather than one covering everything. Returning the
    whole file would be indistinguishable from "no detector ran", and the downstream contract
    already treats an empty list that way — so silence has to be reported as silence.
    """
    if not energies:
        return []
    loudest = max(energies)
    if loudest <= 0.0:
        return []
    threshold = loudest * silence_ratio

    # Voiced frame runs.
    spans: list[tuple[int, int]] = []
    run_start: int | None = None
    for index, energy in enumerate(energies):
        if energy >= threshold:
            if run_start is None:
                run_start = index
        elif run_start is not None:
            spans.append((run_start * FRAME_MS, index * FRAME_MS))
            run_start = None
    if run_start is not None:
        spans.append((run_start * FRAME_MS, len(energies) * FRAME_MS))
    if not spans:
        return []

    # Merge across short gaps, then drop what is too brief to be a lyric. Merge BEFORE the
    # minimum-length filter: two 200 ms fragments separated by a 100 ms breath are one 500 ms
    # phrase, and filtering first would discard both.
    merged: list[list[int]] = [list(spans[0])]
    for start, end in spans[1:]:
        if start - merged[-1][1] <= merge_gap_ms:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    kept = [(s, e) for s, e in merged if e - s >= min_span_ms]
    if not kept:
        return []

    # Pad, widen anything too short to be a sane decoder window, re-merge whatever now
    # overlaps, split what exceeds the window, and only then shift into asset time.
    audio_end_ms = len(energies) * FRAME_MS if total_ms is None else total_ms
    max_span_ms = int(max_span_seconds * 1000)

    padded: list[list[int]] = []
    for start, end in kept:
        padded_start = max(0, start - pad_ms)
        padded_end = min(audio_end_ms, end + pad_ms)
        # Widen symmetrically toward the minimum window, then take the remainder from
        # whichever side has room — otherwise a phrase near the start or end of the file stays
        # short precisely because there is nothing before or after it to borrow.
        deficit = min_window_ms - (padded_end - padded_start)
        if deficit > 0:
            padded_start = max(0, padded_start - deficit // 2)
            padded_end = min(audio_end_ms, padded_start + min_window_ms)
            padded_start = max(0, min(padded_start, padded_end - min_window_ms))
        padded.append([padded_start, padded_end])

    # Widening can make neighbours overlap, and overlapping spans hand the same audio to the
    # decoder twice — which duplicates cues rather than improving them.
    joined: list[list[int]] = [padded[0]]
    for start, end in padded[1:]:
        if start <= joined[-1][1]:
            # ``max`` is defensive and currently unreachable: spans are ordered by start and
            # each is widened to the same width or clamped to the same audio end, so the later
            # span's end is always the greater one. It is kept so that changing the widening to
            # be asymmetric cannot silently start truncating spans.
            joined[-1][1] = max(joined[-1][1], end)
        else:
            joined.append([start, end])

    out: list[dict[str, int]] = []
    for start, end in joined:
        for piece_start, piece_end in _split_long_span(
            start, end, energies, max_span_ms=max_span_ms, min_piece_ms=min_window_ms
        ):
            out.append({"startMs": piece_start + offset_ms, "endMs": piece_end + offset_ms})
    return out


def _read_wav_mono(path: str) -> tuple[list[int], int]:
    """16-bit PCM WAV to samples + rate, mixing to mono if needed.

    The ASR derivative is already 16 kHz mono, so the mixdown is a guard rather than a
    feature: a stereo file here would otherwise have every second sample read as the next
    frame's, and the energies would be meaningless in a way nothing would report.
    """
    with wave.open(path, "rb") as wav:
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
    if width != 2:
        raise ValueError(
            f"expected 16-bit PCM (the analysis derivative's format), got {width * 8}-bit"
        )
    values = list(struct.unpack(f"<{len(frames) // 2}h", frames[: len(frames) // 2 * 2]))
    if channels > 1:
        values = [
            sum(values[i : i + channels]) // channels
            for i in range(0, len(values) - channels + 1, channels)
        ]
    return values, rate


@node_handler
def handler(ctx: NodeContext, node_input: NodeInput) -> NodeOutput:
    """Emit ``regions`` for the transcriber from the vocal stem's activity."""
    config = ctx.config or {}
    data = node_input.data or {}

    audio_uri = (
        config.get("audioS3Uri")
        or _dig(data, "asr_derivative", "uri")
        or _dig(data, "normalized", "uri")
        or data.get("uri")
    )
    if not isinstance(audio_uri, str) or not audio_uri.startswith("s3://"):
        raise ValueError(
            "vocal-activity-regions needs the 16 kHz mono ASR derivative's s3:// URI, from "
            "audioS3Uri or upstream asr_derivative.uri; got "
            f"{audio_uri!r}"
        )

    # Deliberately the SAME bytes the transcriber will read, not the full-rate stem. A
    # boundary derived from different audio than the audio it is applied to can drift, and
    # drift of a few frames is exactly what clips a consonant.
    offset_ms = int(config.get("offsetMs") or data.get("region_start_ms") or 0)
    with tempfile.TemporaryDirectory() as workdir:
        local = os.path.join(workdir, "vocals.wav")
        src_bucket, src_key = parse_s3_uri(audio_uri)
        ctx.s3.client.download_file(src_bucket, src_key, local)
        samples, rate = _read_wav_mono(local)

    total_ms = int(len(samples) * 1000 / rate) if rate else 0
    energies = frame_energies(samples, sample_rate=rate)
    regions = compute_regions(
        energies,
        offset_ms=offset_ms,
        total_ms=total_ms,
        silence_ratio=float(config.get("silenceRatio") or DEFAULT_SILENCE_RATIO),
        merge_gap_ms=int(config.get("mergeGapMs") or DEFAULT_MERGE_GAP_MS),
        min_span_ms=int(config.get("minSpanMs") or DEFAULT_MIN_SPAN_MS),
        pad_ms=int(config.get("padMs") or DEFAULT_PAD_MS),
        max_span_seconds=float(config.get("maxSpanSeconds") or DEFAULT_MAX_SPAN_SECONDS),
        min_window_ms=int(config.get("minWindowMs") or DEFAULT_MIN_WINDOW_MS),
    )

    voiced_ms = sum(r["endMs"] - r["startMs"] for r in regions)
    log.info(
        "vocal-activity-regions: derived %d span(s) covering %.1f%% of %d ms",
        len(regions),
        (100.0 * voiced_ms / total_ms) if total_ms else 0.0,
        total_ms,
        extra={
            "journal_event": "VOCAL_ACTIVITY_REGIONS",
            "region_count": len(regions),
            "voiced_ms": voiced_ms,
            "total_ms": total_ms,
            "audio_uri": audio_uri,
            "correlation_id": getattr(ctx, "correlation_id", None),
        },
    )

    return NodeOutput(
        data={
            # The key the transcriber reads. `lyrics-transcribe-submit.resolve_regions`
            # looks for `regions` on upstream data, so this needs no wiring beyond an edge.
            "regions": regions,
            "region_count": len(regions),
            "voiced_ms": voiced_ms,
            "total_ms": total_ms,
            # Carried through so the chain after this node does not have to reach back past
            # it for the audio it is about to transcribe.
            "audio_uri": audio_uri,
            "asset_id": data.get("asset_id") or config.get("assetId"),
        }
    )


def _dig(data: dict[str, Any], *path: str) -> Any:
    """Nested lookup that tolerates a missing or non-dict level."""
    cursor: Any = data
    for key in path:
        if not isinstance(cursor, dict):
            return None
        cursor = cursor.get(key)
    return cursor
