"""CTC forced alignment — turning a transcript plus audio into WORD timings.

This is the step m2cv6 performs between transcription and sentence splitting: its
speech-diarization state machine runs one operation named
``StateRunWhisperAlignWtpsplitModels`` — "Run whisper, align, sentence splitting
models" — per chunk. Word timings are what SaT's character offsets are mapped back
onto, and they are the only thing carrying both characters and time.

WHY ALIGNMENT AND NOT WHISPER'S OWN TIMINGS

Whisper reports SEGMENT bounds, not words. ``split-sentences-submit`` needs a word
list because it must map a character offset inside a sentence back to a moment in the
audio; with segment granularity every boundary lands on whichever segment happened to
contain it. Whisper can be made to emit word times by DTW over decoder
cross-attentions, but that requires those attentions as graph outputs, and it is not
what m2cv6 does — m2cv6 aligns with a separate wav2vec2 CTC model, which is also the
more accurate of the two.

WHAT THE MODEL PROVIDES

A wav2vec2 CTC head over a 33-token lowercase alphabet: ``a``-``z``, apostrophe,
hyphen, ``|`` as the word delimiter, plus ``<pad>`` (the CTC blank), ``<s>``, ``</s>``
and ``<unk>``. The graph takes a normalised raw waveform and returns
``[batch, frames, 33]`` logits. It does NOT decode — this module supplies the target
sequence and asks only WHERE each token sits, which is why a transcript is required
and why the answer is timings rather than text.

THE ARITHMETIC IS THE RISKY PART

An off-by-one in the trellis or the frame→second conversion shifts every word boundary
by one frame. That does not fail; it produces plausible timings that are all slightly
wrong, and downstream it surfaces as diffuse DER confusion that looks like a
clustering problem. So the frame duration is DERIVED from the graph's own output length
against the input length rather than assumed, and checked against the nominal stride.

"""

from __future__ import annotations

import math
import os
import re
from typing import Any, Final

import numpy as np

__all__ = [
    "AlignmentRequestError",
    "VOCAB_MEMBER",
    "WORD_DELIMITER",
    "align_path",
    "align_words",
    "frame_duration_seconds",
    "normalize_waveform",
    "tokenize",
    "MAX_ALIGN_SECONDS_PER_PASS",
    "check_alignable_duration",
    "align_words_in_spans",
    "normalize_spans",
    "trellis_budget_bytes",
]

#: The bundle member carrying the CTC alphabet. Required for an alignment model and
#: meaningless for the other two front ends, which is why it is named here rather than
#: in ``assets`` alongside the members every bundle must have.
VOCAB_MEMBER: Final = "vocab.json"

#: The CTC blank. ``<pad>`` is id 0 in every wav2vec2 CTC vocabulary of this family,
#: but it is read from the vocabulary rather than assumed — see :func:`blank_id`.
_PAD_TOKEN: Final = "<pad>"

#: The token that separates words in the CTC alphabet.
WORD_DELIMITER: Final = "|"

#: wav2vec2's convolutional feature extractor stride at 16 kHz: 320 samples, 20 ms.
#: Used only as a SANITY BOUND on the value derived from the graph's own shapes.
_NOMINAL_SAMPLES_PER_FRAME: Final = 320

#: How far the derived stride may sit from nominal before the bundle is refused. The
#: derived value is `samples / frames`, which is the nominal stride plus a partial
#: final frame, so it runs slightly high on short inputs and must not be pinned exact.
_STRIDE_TOLERANCE: Final = 8

SAMPLE_RATE: Final = 16000

#: Fraction of the function's own memory the Viterbi backpointer matrix may claim.
#:
#: The trellis is O(frames x extended-targets) BYTES — one ``int8`` per cell — and both
#: axes grow with audio length, so the matrix grows QUADRATICALLY with duration. Measured
#: on the 65 s validation clip (3250 frames, 528 target tokens, 3.4 MB) the growth is
#: ~0.8 GiB per 1000 s squared: 15 min needs 0.6 GiB, 30 min 2.4 GiB, and the 3600 s the
#: model registry advertises needs 9.8 GiB on a 4 GiB function. Dense speech roughly
#: doubles each figure.
#:
#: Without a bound the allocation is simply killed by the runtime — no exception, no
#: message, and the node middleware classifies an OOM kill as RETRYABLE, so the same
#: impossible request is paid for once per attempt. A quarter leaves room for the
#: 355 MB graph, the float32 samples, the float32 logits and the float64 log-probs that
#: are all live at the same moment.
_TRELLIS_MEMORY_FRACTION: Final = 0.25

#: Assumed function memory when ``AWS_LAMBDA_FUNCTION_MEMORY_SIZE`` is unset, which is
#: every local and unit-test invocation. Matches the smallest profile this image is
#: deployed under, so a local run cannot pass a size the deployed one would refuse.
_DEFAULT_MEMORY_MB: Final = 2048


class AlignmentRequestError(ValueError):
    """The request cannot be aligned — no transcript, or nothing alignable in it."""


def trellis_budget_bytes() -> int:
    """How many bytes the backpointer matrix may occupy.

    Read from ``AWS_LAMBDA_FUNCTION_MEMORY_SIZE``, which the runtime always sets, so the
    bound tracks the function's actual entitlement instead of a number compiled in here
    that a profile change would silently invalidate.
    """
    raw = os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE") or ""
    try:
        memory_mb = int(raw)
    except ValueError:
        memory_mb = _DEFAULT_MEMORY_MB
    if memory_mb <= 0:
        memory_mb = _DEFAULT_MEMORY_MB
    return int(memory_mb * 1024 * 1024 * _TRELLIS_MEMORY_FRACTION)


def blank_id(vocab: dict[str, int]) -> int:
    """The CTC blank id, read from the vocabulary.

    Assuming 0 would be right for every wav2vec2 CTC vocabulary seen so far and wrong
    silently for one that is not: the blank participates in every trellis transition,
    so a wrong id aligns the transcript against the wrong symbol and returns timings
    that are confidently meaningless.
    """
    if _PAD_TOKEN not in vocab:
        raise AlignmentRequestError(
            f"vocab.json declares no {_PAD_TOKEN!r} token, so the CTC blank cannot be "
            "identified. This image aligns with a wav2vec2 CTC vocabulary; a model "
            "without a blank is a different contract."
        )
    return int(vocab[_PAD_TOKEN])


#: Longest audio the wav2vec2 CTC graph may be handed in ONE forward pass, in seconds.
#:
#: A DIFFERENT bound from ``trellis_budget_bytes`` and it fires first. That one sizes the
#: Viterbi backpointer matrix; this one sizes the ENCODER, whose self-attention is quadratic
#: in frames — at 50 frames per second a 206 s asset is ~10 300 frames, so one attention
#: matrix is 10 300² × 4 bytes ≈ 424 MB before any multiple for heads and layers.
#:
#: Measured: the 65 s validation clip (3 250 frames) aligns inside 10 GiB, and a 206 s asset
#: was killed with ``Runtime.OutOfMemory`` at ``Max Memory Used: 10240 MB`` — the maximum a
#: Lambda can have. The trellis guard did not fire because the trellis for that asset is only
#: ~90 MB; the process died in the forward pass, well before it.
#:
#: 120 s is deliberately conservative against the 206 s that is known to fail and the 65 s
#: known to pass, because the real limit depends on how many attention heads and layers the
#: pinned graph has, which this module does not inspect.
#:
#: WHY A REFUSAL AND NOT A FIX, AND WHAT REPLACED IT. Aligning long audio in one pass needs
#: the forward pass WINDOWED and the logits stitched, and the frame→second mapping is exactly
#: what this module warns is easy to get wrong. So the long-audio path does NOT stitch: it
#: aligns each SPEECH SPAN separately and offsets that span's own word times into asset time
#: — see :func:`align_words_in_spans`. This constant remains the per-pass ceiling and is now
#: applied per SPAN, so a single span longer than it still refuses rather than being killed.
#: The refusal is what a caller sees when it hands over a whole long asset with no spans:
#: an unbounded request is killed by the runtime with no exception and no message, and the
#: node middleware classifies an OOM kill as RETRYABLE, so the same impossible request is
#: paid for once per attempt.
MAX_ALIGN_SECONDS_PER_PASS: Final = 120.0


def check_alignable_duration(
    duration_sec: float, *, limit: float = MAX_ALIGN_SECONDS_PER_PASS
) -> None:
    """Refuse audio too long for a single encoder pass, naming the fix.

    Raises:
        AlignmentRequestError: When ``duration_sec`` exceeds ``limit``.
    """
    if duration_sec > limit:
        raise AlignmentRequestError(
            f"aligning {duration_sec:.1f}s in one pass exceeds the {limit:.0f}s this "
            "function can encode: wav2vec2's self-attention is QUADRATIC in frames, so a "
            f"{duration_sec:.0f}s asset needs roughly "
            f"{(duration_sec * 50) ** 2 * 4 / 1024**3:.1f} GiB per attention matrix before "
            "any multiple for heads and layers. Align per speech chunk rather than per "
            "asset — which is also what Media2Cloud V6 does, inside its transcribe worker. "
            "Without this refusal the runtime kills the process with no message and the "
            "middleware retries it as though it were transient."
        )


def normalize_waveform(samples: np.ndarray) -> np.ndarray:
    """Zero mean, unit variance — what ``do_normalize: true`` means for wav2vec2.

    Applied over the WHOLE utterance, matching ``Wav2Vec2FeatureExtractor``. Per-window
    normalisation would rescale quiet passages independently and move the boundaries
    this module exists to place.
    """
    x = samples.astype(np.float32, copy=False)
    return (x - x.mean()) / np.sqrt(x.var() + 1e-7)


def tokenize(text: str, vocab: dict[str, int]) -> tuple[list[int], list[str], list[int]]:
    """Transcript → CTC target ids, the surviving words, and each id's owning word.

    Alignment runs over the ACOUSTIC alphabet, so casing, digits and punctuation are
    dropped — ``a-z``, apostrophe and hyphen are all the model can score. The original
    word strings are returned untouched alongside, because the caller's output must
    carry the transcript's words as written, not the lowercased letters that were
    aligned.

    A word that contributes no alignable character (``"..."``, ``"42"``) is skipped
    entirely rather than emitted with a guessed time: it has no characters for a
    boundary to land on.

    Returns:
        ``(ids, words, owner)`` where ``owner[i]`` is the index in ``words`` that
        ``ids[i]`` belongs to, or ``-1`` for a word-delimiter id.
    """
    if WORD_DELIMITER not in vocab:
        raise AlignmentRequestError(
            f"vocab.json declares no {WORD_DELIMITER!r} word delimiter, so word "
            "boundaries cannot be expressed in the target sequence."
        )
    delimiter = int(vocab[WORD_DELIMITER])

    ids: list[int] = []
    words: list[str] = []
    owner: list[int] = []
    for raw_word in (w for w in re.split(r"\s+", text.strip()) if w):
        chars = [c for c in raw_word.lower() if c in vocab and c != WORD_DELIMITER]
        if not chars:
            continue
        index = len(words)
        words.append(raw_word)
        if ids:
            ids.append(delimiter)
            owner.append(-1)
        for char in chars:
            ids.append(int(vocab[char]))
            owner.append(index)
    if not ids:
        raise AlignmentRequestError(
            "the transcript contains no characters this alphabet can align "
            "(a-z, apostrophe, hyphen). Nothing to place in time."
        )
    return ids, words, owner


def frame_duration_seconds(num_samples: int, num_frames: int) -> float:
    """Seconds per output frame, DERIVED from the graph's own shapes.

    Not a constant: the value depends on the model's convolutional stride, and this
    image is asked to serve whatever bundle it is handed. Deriving it means a model
    with a different stride produces correct timings instead of timings that are
    uniformly wrong by the ratio of the two strides — the single most damaging silent
    failure available here.

    The nominal 320-sample stride is still asserted as a BOUND, because a derived value
    far from it means the graph is not the shape this front end understands.

    This function used to compute ``stride``, use it only for that bound, and then return
    ``_NOMINAL_SAMPLES_PER_FRAME / SAMPLE_RATE`` regardless — so the protection described
    above did not exist. With ``_STRIDE_TOLERANCE = 8`` a bundle at 312 or 328 samples per
    frame passed the check and had every word time scaled wrong by up to 2.5%, which at the
    60 s span budget is 1.5 s of drift and never raises anything.

    The measured cost of the correction on the CURRENT bundle is nil: the real graph produced
    3250 frames from 1,040,254 samples, a derived stride of 320.078 against the nominal 320,
    so word times move by 0.024%. That is the point — a no-op for the bundle we ship and a fix
    for one we might be handed.
    """
    if num_frames <= 0:
        raise AlignmentRequestError("the graph returned no frames to align against")
    stride = num_samples / num_frames
    if abs(stride - _NOMINAL_SAMPLES_PER_FRAME) > _STRIDE_TOLERANCE:
        raise AlignmentRequestError(
            f"derived stride {stride:.1f} samples/frame is not within "
            f"{_STRIDE_TOLERANCE} of wav2vec2's nominal {_NOMINAL_SAMPLES_PER_FRAME}: "
            f"{num_samples} samples produced {num_frames} frames. This front end "
            "aligns a wav2vec2 CTC graph; a different downsampling factor is a "
            "different model."
        )
    return stride / SAMPLE_RATE


def log_softmax(logits: np.ndarray) -> np.ndarray:
    """Row-wise log-softmax in float64.

    float64 deliberately: the trellis accumulates one addition per frame over
    thousands of frames, and float32 rounding there is a systematic drift in the
    score rather than noise.
    """
    x = logits.astype(np.float64, copy=False)
    shifted = x - x.max(axis=-1, keepdims=True)
    return shifted - np.log(np.exp(shifted).sum(axis=-1, keepdims=True))


def align_path(logprobs: np.ndarray, targets: list[int], blank: int) -> list[int]:
    """Viterbi forced alignment over the standard CTC trellis.

    The extended target sequence interleaves the blank around every symbol
    (``blank, t0, blank, t1, ... blank``), which is what lets a repeated letter occupy
    two separate runs of frames instead of collapsing into one.

    Three transitions are legal into extended position ``s``: stay at ``s``, advance
    from ``s-1``, or SKIP from ``s-2``. The skip is what allows a blank to be omitted
    between two different symbols, and it is illegal when ``ext[s] == ext[s-2]`` —
    without that guard ``"ll"`` would align to a single ``l``.

    Returns:
        One entry per frame: the index into ``targets`` that frame was assigned, or
        ``-1`` where the frame aligned to a blank.
    """
    num_frames = int(logprobs.shape[0])
    extended: list[int] = [blank]
    for token in targets:
        extended.append(token)
        extended.append(blank)
    size = len(extended)

    # Every symbol needs at least one frame, and a blank is required between two
    # identical neighbours. Refusing here names the cause; letting the trellis run
    # would return an alignment that silently drops the tail of the transcript.
    minimum = len(targets) + sum(1 for i in range(1, len(targets)) if targets[i] == targets[i - 1])
    if num_frames < minimum:
        raise AlignmentRequestError(
            f"{num_frames} frames cannot hold {len(targets)} target tokens "
            f"(minimum {minimum} including the blanks repeated symbols require). The "
            "transcript is longer than the audio it was supposed to describe — check "
            "that both refer to the same chunk."
        )

    neg = -np.inf
    ext = np.asarray(extended, dtype=np.int64)

    # REFUSED BEFORE ALLOCATING, because the allocation is the failure. `back` is one
    # int8 per (frame, extended position) and both axes scale with duration, so it grows
    # quadratically: the 3600 s the registry advertises needs 9.8 GiB on a 4 GiB
    # function. numpy would raise MemoryError if it were lucky and the runtime would
    # simply kill the process if it were not — and an OOM kill is classified RETRYABLE,
    # so the same impossible request is retried and paid for again. Naming it here tells
    # the pipeline author the one thing that fixes it, which is the same advice
    # `align-words-submit` already gives for an over-long transcript.
    required = num_frames * size
    budget = trellis_budget_bytes()
    if required > budget:
        raise AlignmentRequestError(
            f"aligning {num_frames} frames against {len(targets)} target tokens needs a "
            f"{required / 1024**3:.2f} GiB Viterbi backpointer matrix, over this "
            f"function's {budget / 1024**3:.2f} GiB budget. The matrix is "
            f"frames x (2*tokens+1) bytes, so it grows with the SQUARE of duration. "
            f"Align per chunk rather than per asset — roughly "
            f"{(budget / max(required, 1)) ** 0.5 * num_frames / 50 / 60:.0f} minutes of "
            f"audio at this token density fits."
        )
    # Precompute which positions may be entered by a skip: symbol positions whose
    # symbol differs from the one two back.
    skip_allowed = np.zeros(size, dtype=bool)
    if size > 2:
        skip_allowed[2:] = (ext[2:] != blank) & (ext[2:] != ext[:-2])

    score = np.full(size, neg, dtype=np.float64)
    score[0] = logprobs[0, ext[0]]
    if size > 1:
        score[1] = logprobs[0, ext[1]]
    back = np.zeros((num_frames, size), dtype=np.int8)

    for frame in range(1, num_frames):
        emit = logprobs[frame, ext]
        stay = score
        advance = np.concatenate(([neg], score[:-1]))
        skip = np.where(
            skip_allowed, np.concatenate(([neg, neg], score[:-2])) if size > 2 else neg, neg
        )
        stacked = np.vstack((stay, advance, skip))
        choice = stacked.argmax(axis=0)
        score = stacked[choice, np.arange(size)] + emit
        back[frame] = choice.astype(np.int8)

    # Terminate on the final symbol or the trailing blank, whichever scored better —
    # an utterance may or may not end in silence.
    position = size - 1 if score[size - 1] >= score[size - 2] else size - 2
    assignment = [0] * num_frames
    for frame in range(num_frames - 1, -1, -1):
        assignment[frame] = position
        position -= int(back[frame][position])

    return [-1 if ext[pos] == blank else (pos - 1) // 2 for pos in assignment]


def align_words(
    samples: np.ndarray,
    logits: np.ndarray,
    transcript: str,
    vocab: dict[str, int],
) -> list[dict[str, Any]]:
    """Word timings for one transcript against one audio buffer.

    Returns rows of ``{word, start, end, probability}`` in seconds — the shape
    ``split-sentences-submit`` reads, whose ``join_words`` requires a token plus
    numeric ``start``/``end``. ``probability`` is the acoustic posterior for the word;
    see the field's comment below for how its provenance differs from m2cv6's.
    """
    if not isinstance(transcript, str) or not transcript.strip():
        raise AlignmentRequestError(
            "transcript is required: this front end places a KNOWN transcript in time "
            "and does not decode. Pass the text the ASR step produced for this audio."
        )

    ids, words, owner = tokenize(transcript, vocab)
    frame_seconds = frame_duration_seconds(int(samples.size), int(logits.shape[0]))
    log_probs = log_softmax(logits)
    path = align_path(log_probs, ids, blank_id(vocab))

    first: dict[int, int] = {}
    last: dict[int, int] = {}
    # Per-word emission log-probabilities along the winning path, for `probability`.
    scores: dict[int, list[float]] = {}
    for frame, target in enumerate(path):
        if target < 0:
            continue
        word_index = owner[target]
        if word_index < 0:
            continue
        first.setdefault(word_index, frame)
        last[word_index] = frame
        scores.setdefault(word_index, []).append(float(log_probs[frame, ids[target]]))

    out: list[dict[str, Any]] = []
    for index, word in enumerate(words):
        if index not in first:
            continue
        out.append(
            {
                "word": word,
                # `end` is the frame AFTER the last aligned one: a frame covers a span,
                # so a single-frame word must have non-zero duration.
                "start": round(first[index] * frame_seconds, 3),
                "end": round((last[index] + 1) * frame_seconds, 3),
                # Geometric mean of the acoustic posterior over the frames this word
                # occupies. Published because every sentence downstream needs a
                # `confidence` and the mean of its words' probabilities is how m2cv6
                # computes one; without this the field can only ever be 0.0.
                #
                # PROVENANCE DIFFERS FROM m2cv6 and that is recorded rather than glossed:
                # m2cv6 reports Whisper's own token probability for the word, because its
                # word list IS Whisper's. Ours is the CTC alignment posterior, because in
                # this pipeline the word list is created here. Same range, same meaning —
                # "how sure was the model about this word" — measured by a different model.
                "probability": round(math.exp(sum(scores[index]) / len(scores[index])), 6)
                if scores.get(index)
                else 0.0,
            }
        )
    return out


def normalize_spans(raw: Any, *, duration_sec: float) -> list[dict[str, Any]]:
    """Validate ``[{start, end, transcript}]`` and put it in time order.

    Bounds are clamped to the audio rather than refused, because the caller's spans come
    from an ASR step whose last cue can end a few milliseconds past the decoded duration
    — the same clamp ``transcribe-speech`` already applies to its cues, for the same
    reason. A span that is entirely outside the audio IS refused, since that means the
    caller paired the spans with the wrong asset.

    Raises:
        AlignmentRequestError: On a non-list, a non-object row, unusable numbers, a
            non-positive extent, a span wholly outside the audio, or a span longer than
            :data:`MAX_ALIGN_SECONDS_PER_PASS`.
    """
    if not isinstance(raw, list) or not raw:
        raise AlignmentRequestError(
            "transcriptSpans must be a non-empty list of {start, end, transcript} — omit the "
            "field entirely to align the whole buffer in one pass"
        )

    out: list[dict[str, Any]] = []
    for index, row in enumerate(raw):
        if not isinstance(row, dict):
            raise AlignmentRequestError(f"transcriptSpans[{index}] is not an object")
        try:
            start = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AlignmentRequestError(
                f"transcriptSpans[{index}] has no usable start/end: {exc}"
            ) from exc
        transcript = str(row.get("transcript") or "")
        if not transcript.strip():
            raise AlignmentRequestError(
                f"transcriptSpans[{index}] ({start:.3f}-{end:.3f}) carries no transcript. This front "
                "end places KNOWN text in time; a span with nothing to place is a caller "
                "bug, not an empty result."
            )
        if start >= duration_sec:
            raise AlignmentRequestError(
                f"transcriptSpans[{index}] starts at {start:.3f}s, at or past the {duration_sec:.3f}s "
                "of audio — the spans do not belong to this asset"
            )
        start = max(0.0, start)
        end = min(float(duration_sec), end)
        if end - start <= 0.0:
            raise AlignmentRequestError(
                f"transcriptSpans[{index}] has a non-positive extent after clamping to "
                f"{duration_sec:.3f}s of audio ({start:.3f}-{end:.3f})"
            )
        check_alignable_duration(end - start)
        out.append({"start": start, "end": end, "transcript": transcript})

    out.sort(key=lambda span: (span["start"], span["end"]))
    return out


def align_words_in_spans(
    samples: np.ndarray,
    spans: list[dict[str, Any]],
    vocab: dict[str, int],
    forward: Any,
) -> list[dict[str, Any]]:
    """Word timings for a long asset, one encoder pass per SPEECH SPAN.

    This is how a whole podcast is aligned without a stitched forward pass, and it is what
    Media2Cloud V6 does — its ``StateRunWhisperAlignWtpsplitModels`` operation aligns the
    chunk it just transcribed, never the asset.

    Each span is cropped, encoded, aligned against ITS OWN transcript, and its word times
    are shifted by the span's start. The shift is applied to the seconds this module already
    returns rather than to frame indices, which keeps the frame→second derivation in exactly
    one place (:func:`frame_duration_seconds`, per crop) instead of introducing a second
    mapping that could disagree with it.

    TWO CONSEQUENCES WORTH STATING, because neither is visible in the output:

    * **Normalisation becomes per span.** :func:`normalize_waveform` is documented as
      whole-utterance, matching ``Wav2Vec2FeatureExtractor``; here the utterance IS the span.
      That is the correct reading for a chunked aligner — the reference implementations
      normalise the chunk they were handed — but it does mean a quiet span is rescaled
      independently of a loud one, so results are NOT bit-identical to a single pass over
      the same audio. Callers therefore send spans only when a single pass is impossible,
      which keeps every asset that fits in one pass on the previously measured path.
    * **Cropping must land in silence.** A crop through the middle of a word truncates the
      acoustic evidence for it and the trellis places the remainder against whatever is
      left. Spans are expected to come from ASR cue boundaries, which sit in pauses. This
      function cannot verify that and does not pretend to.

    Args:
        samples: The whole asset at :data:`SAMPLE_RATE`.
        spans: Already through :func:`normalize_spans` — ordered, clamped, non-empty.
        vocab: The CTC alphabet.
        forward: ``crop -> logits``; the caller owns the session so this module stays
            free of onnxruntime.

    Returns:
        ``{word, start, end, probability}`` rows in asset time, concatenated in span order.
    """
    out: list[dict[str, Any]] = []
    for span in spans:
        offset = float(span["start"])
        begin = int(round(offset * SAMPLE_RATE))
        finish = int(round(float(span["end"]) * SAMPLE_RATE))
        crop = samples[begin:finish]
        if crop.size == 0:
            # Only reachable if the caller passed samples shorter than the duration the
            # spans were validated against, i.e. a different buffer. Refuse rather than
            # silently contributing no words for this span.
            raise AlignmentRequestError(
                f"span {offset:.3f}-{float(span['end']):.3f}s selects no samples from a "
                f"{samples.size}-sample buffer"
            )
        logits = forward(crop)
        for word in align_words(crop, logits, str(span["transcript"]), vocab):
            # SHIFTED, not rebuilt. Listing the fields here is what dropped `probability`
            # on every asset that takes the span path — which is every asset long enough to
            # need one, i.e. all of them in practice. Only the times are span-relative, so
            # only the times are touched.
            out.append(
                {
                    **word,
                    "start": round(word["start"] + offset, 3),
                    "end": round(word["end"] + offset, 3),
                }
            )
    return out
