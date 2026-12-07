"""CTranslate2 Whisper speech recognition — faster-whisper, m2cv6's decoder, m2cv6's batching.

A SECOND decoder beside ``onnx-asr``, not a replacement for it. Same request, same
``audio.transcription-result.v1`` response, so a pipeline switches between them by changing
``transcribe-window``'s ``model`` and nothing else — which is what lets the two be run side
by side on the same assets.

Why it exists, measured on AMI against human ground truth (3 meetings, 5,973 tokens,
identical windows): the ONNX image as shipped scored docWER 0.3283; faster-whisper fed the
SAME VAD regions through m2cv6's batch composition scored 0.2915, where m2cv6 itself
scored 0.3000. Neither the ONNX int8 export nor its grammar, beam or loop rules closed that
gap; the decoder and the composition together did.

What it does, all of it m2cv6's (``lib/transcribe.py``), nothing re-tuned:

* regions arrive as speech GROUPS (``transcribe-window`` merges regions closer than 1 s and
  pads nothing); each is followed by 0.5 s of silence and they are packed to 28 s
  (``batching.build_batches``);
* one ``WhisperModel.transcribe`` call per batch — ``beam_size`` from the request (the
  pipeline sends m2cv6's 2), ``word_timestamps=True``, ``vad_filter=False`` and every other
  option at faster-whisper's default, which is what m2cv6's ``whisper_kwargs`` leave in
  force: temperature fallback ladder, ``condition_on_previous_text``, length penalty 1;
* words are assigned to groups by their start with soft boundaries and mapped back to asset
  time (``batching.words_to_cues``).

The model is a CTranslate2 directory staged by the registry (``ct2_assets``); for
``whisper-large-v3-turbo-ct2`` it is built in each deployment from
``openai/whisper-large-v3-turbo`` and is byte-identical to the conversion m2cv6 ships.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time
import wave
from collections.abc import Sequence
from typing import Any, Final

import batching
import ct2_assets

logger = logging.getLogger(__name__)
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
if not logging.getLogger().handlers:  # pragma: no cover
    logging.basicConfig(level=logging.INFO)

RESULT_SCHEMA: Final = "audio.transcription-result.v1"
DEFAULT_MODEL_ID: Final = "whisper-large-v3-turbo-ct2"
SAMPLE_RATE: Final = 16000

#: m2cv6's ``asr_cfg.beam_size``, used when a request names none.
DEFAULT_BEAM_SIZE: Final = 2
MAX_BEAM_SIZE: Final = 5

#: faster-whisper ``compute_type``. ``int8`` is m2cv6's. Overridable per function so a
#: side-by-side run can price ``int8_float32`` / ``float32`` without an image rebuild.
COMPUTE_TYPE_ENV: Final = "CT2_COMPUTE_TYPE"
DEFAULT_COMPUTE_TYPE: Final = "int8"


class TranscriptionRequestError(ValueError):
    """The request is malformed."""


# =============================================================================
# Pure request handling
# =============================================================================


def resolve_beam_size(raw: Any) -> int:
    if raw is None:
        return DEFAULT_BEAM_SIZE
    try:
        width = int(raw)
    except (TypeError, ValueError) as exc:
        raise TranscriptionRequestError(f"beamSize must be an integer: {exc}") from exc
    if not 1 <= width <= MAX_BEAM_SIZE:
        raise TranscriptionRequestError(
            f"beamSize must be between 1 and {MAX_BEAM_SIZE} (got {width})"
        )
    return width


def resolve_spans(
    regions: list[dict[str, Any]] | None, *, total_seconds: float
) -> list[tuple[float, float]]:
    """``{startMs, endMs}`` regions → asset-time spans clamped to the audio; none = whole file.

    ``endMs`` 0 or absent means "to the end of the file"; a region wholly past the audio is
    dropped rather than clamped into a zero-length span.
    """
    if not regions:
        return [(0.0, total_seconds)]
    spans: list[tuple[float, float]] = []
    for region in regions:
        start = max(0.0, float(region.get("startMs") or 0) / 1000.0)
        raw_end = float(region.get("endMs") or 0) / 1000.0
        end = total_seconds if raw_end <= 0 else min(raw_end, total_seconds)
        if start >= total_seconds or end <= start:
            logger.warning(
                "region %.3f-%.3f s lies outside %.3f s of audio — skipped",
                start,
                raw_end,
                total_seconds,
            )
            continue
        spans.append((start, end))
    return sorted(spans)


def resolve_max_input_seconds(env: dict[str, str] | None = None) -> float | None:
    raw = (os.environ if env is None else env).get("AUDIO_MAX_INPUT_SECONDS")
    try:
        value = float(raw) if raw else 0.0
    except ValueError:
        logger.warning("ignoring AUDIO_MAX_INPUT_SECONDS=%r: not a number", raw)
        return None
    return value if value > 0 else None


def refuse_over_long_input(content_seconds: float, ceiling: float | None) -> None:
    """Refuse with a number instead of dying at the Lambda wall with a truncated log."""
    if ceiling is not None and content_seconds > ceiling:
        raise TranscriptionRequestError(
            f"{content_seconds:.1f}s of audio to decode exceeds this model's "
            f"{ceiling:.0f}s ceiling (AUDIO_MAX_INPUT_SECONDS); submit shorter windows"
        )


def read_wav_mono16k(path: str) -> Any:
    """A 16 kHz mono 16-bit PCM WAV → float32 in [-1, 1). ``audio-normalize``'s derivative."""
    import numpy as np  # noqa: PLC0415

    with wave.open(path, "rb") as handle:
        if (
            handle.getnchannels() != 1
            or handle.getframerate() != SAMPLE_RATE
            or handle.getsampwidth() != 2
        ):
            raise TranscriptionRequestError(
                f"expected 16 kHz mono 16-bit PCM, got {handle.getframerate()} Hz, "
                f"{handle.getnchannels()} ch, {8 * handle.getsampwidth()}-bit"
            )
        raw = handle.readframes(handle.getnframes())
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def batch_audio(
    samples: Any, batch: Sequence[batching.Group], *, pad_seconds: float = batching.PAD_SECONDS
) -> Any:
    """Each group's audio followed by ``pad_seconds`` of zeros — m2cv6's combined buffer."""
    import numpy as np  # noqa: PLC0415

    silence = np.zeros(int(pad_seconds * SAMPLE_RATE), dtype=np.float32)
    parts = []
    for group in batch:
        parts.append(samples[int(group.start * SAMPLE_RATE) : int(group.end * SAMPLE_RATE)])
        parts.append(silence)
    return np.concatenate(parts).astype(np.float32)


def build_result(
    *,
    cues: list[dict[str, Any]],
    language: str | None,
    language_confidence: float | None,
    duration: float,
    quality: dict[str, Any],
    beam_size: int,
    initial_prompt: str,
    compute_type: str,
) -> dict[str, Any]:
    """The ``TranscriptionResult`` the Models Service normalizes — identical keys to onnx-asr's."""
    return {
        "schema": RESULT_SCHEMA,
        "text": " ".join(cue["text"] for cue in cues).strip(),
        "language": language,
        **(
            {
                "languageConfidence": round(language_confidence, 6),
                "languageDetection": {"method": "faster-whisper", "probesUsed": 1},
            }
            if language_confidence is not None
            else {}
        ),
        "durationSeconds": round(duration, 6),
        "segments": [
            {
                "timeRange": {
                    "startTime": {"value": round(cue["start"], 6), "rate": 1},
                    "duration": {"value": round(max(0.0, cue["end"] - cue["start"]), 6), "rate": 1},
                },
                "text": cue["text"],
                "speaker": None,
                "confidence": quality.get("score"),
                **({"words": cue["words"]} if cue.get("words") else {}),
                **({"wordTimings": cue["wordTimings"]} if cue.get("wordTimings") else {}),
                **(
                    {"wordProbabilities": cue["wordProbabilities"]}
                    if cue.get("wordProbabilities")
                    else {}
                ),
            }
            for cue in cues
        ],
        "quality": quality,
        "provenance": {
            "model": os.environ.get("AUDIO_MODEL_ID") or DEFAULT_MODEL_ID,
            "decoder": "faster-whisper",
            "computeType": compute_type,
            "decoding": "greedy" if beam_size <= 1 else "beam",
            "beams": beam_size,
            "prompted": bool(initial_prompt.strip()),
        },
    }


# =============================================================================
# The decode
# =============================================================================


def _eot(model: Any) -> int | None:
    """The end-of-text token id, above which faster-whisper's timestamp tokens sit."""
    tokenizer = getattr(model, "hf_tokenizer", None)
    if tokenizer is not None:
        try:
            return int(tokenizer.token_to_id("<|endoftext|>"))
        except (TypeError, ValueError):
            return None
    return None


def _decode_batch(
    model: Any, audio: Any, decode: dict[str, Any], *, word_timestamps: bool
) -> tuple[list[Any], Any]:
    """Run one batch to the end. The segments are a lazy generator, so a failure inside
    faster-whisper surfaces while iterating; consuming here keeps a retry whole."""
    segments, info = model.transcribe(audio, word_timestamps=word_timestamps, **decode)
    return list(segments), info


def transcribe_samples(
    samples: Any,
    *,
    model: Any,
    spans: list[tuple[float, float]],
    language: str | None = None,
    translate: bool = False,
    beam_size: int = DEFAULT_BEAM_SIZE,
    initial_prompt: str = "",
    compute_type: str = DEFAULT_COMPUTE_TYPE,
    duration: float = 0.0,
) -> dict[str, Any]:
    """Decode ``spans`` of ``samples`` batch by batch and assemble the result."""
    cues: list[dict[str, Any]] = []
    logprobs: list[float] = []
    no_speech: list[float] = []
    fallbacks = 0
    word_fallbacks = 0
    detected: tuple[str, float] | None = None
    batches = batching.build_batches(spans)
    for number, batch in enumerate(batches, start=1):
        audio = batch_audio(samples, batch)
        started = time.monotonic()
        decode = {
            "language": language or None,
            "task": "translate" if translate else "transcribe",
            "beam_size": beam_size,
            "vad_filter": False,
            "initial_prompt": initial_prompt.strip() or None,
        }
        estimated: list[tuple[int, ...]] = []
        model.estimated_tokens = estimated
        try:
            decoded, info = _decode_batch(model, audio, decode, word_timestamps=True)
        except IndexError as exc:
            # Last resort: word alignment failed in a way `word_alignments` does not
            # recover. The decode itself is fine, so the batch is decoded again without
            # word timings; every segment then gets estimated timings and no scores.
            logger.warning("batch %d: word alignment failed (%s); decoding without", number, exc)
            decoded, info = _decode_batch(model, audio, decode, word_timestamps=False)
            word_fallbacks += 1
        eot = _eot(model)
        words: list[batching.Word] = []
        flagged = {"segments": 0, "words": 0, "unscored": 0}
        for seg_index, segment in enumerate(decoded):
            logprobs.append(float(segment.avg_logprob))
            no_speech.append(float(segment.no_speech_prob))
            if float(getattr(segment, "temperature", 0.0) or 0.0) > 0.0:
                fallbacks += 1
            if segment.words:
                was_estimated = _is_estimated(segment, estimated, eot)
                seg_words = [
                    batching.Word(
                        float(w.start),
                        float(w.end),
                        str(w.word),
                        None if w.probability is None else float(w.probability),
                        seg_index,
                        estimated=was_estimated,
                    )
                    for w in segment.words
                ]
            elif str(segment.text).strip():
                # No word timings at all (the batch retry): keep every word, spread over
                # the segment, with no score rather than a 0.0 nobody measured.
                was_estimated = True
                seg_words = [
                    batching.Word(st, en, text, None, seg_index, estimated=True)
                    for st, en, text in split_text_words(
                        float(segment.start), float(segment.end), str(segment.text)
                    )
                ]
            else:
                continue
            if was_estimated:
                flagged["segments"] += 1
                flagged["words"] += len(seg_words)
                flagged["unscored"] += sum(1 for w in seg_words if w.probability is None)
            words.extend(seg_words)
        if flagged["segments"]:
            logger.warning(
                "WORD_TIMINGS_ESTIMATED batch %d: %d segment(s), %d word(s), %d without a "
                "decoder probability",
                number,
                flagged["segments"],
                flagged["words"],
                flagged["unscored"],
            )
        if language is None and detected is None and getattr(info, "language", None):
            detected = (str(info.language), float(info.language_probability))
        batch_cues = batching.words_to_cues(words, batch)
        cues.extend(batch_cues)
        logger.info(
            "batch %d/%d %.3f-%.3f: %d group(s), %.1fs audio, %d word(s) -> %d cue(s) in %.1fs",
            number,
            len(batches),
            batch[0].start,
            batch[-1].end,
            len(batch),
            len(audio) / SAMPLE_RATE,
            len(words),
            len(batch_cues),
            time.monotonic() - started,
        )
    cues.sort(key=lambda cue: (cue["start"], cue["end"]))
    text = " ".join(cue["text"] for cue in cues).strip()
    quality = batching.quality_signals(
        text=text,
        avg_logprob=(sum(logprobs) / len(logprobs)) if logprobs else None,
        no_speech_prob=(sum(no_speech) / len(no_speech)) if no_speech else None,
    )
    quality["temperatureFallbacks"] = fallbacks
    quality["wordTimingFallbacks"] = word_fallbacks
    quality["wordTimingsEstimatedSegments"] = sum(
        1 for cue in cues if cue.get("wordTimings") == "estimated"
    )
    quality["wordProbabilitiesUnavailableSegments"] = sum(
        1 for cue in cues if cue.get("wordProbabilities") == "unavailable"
    )
    quality["batches"] = len(batches)
    return build_result(
        cues=cues,
        language=language or (detected[0] if detected else None),
        language_confidence=None if language or not detected else detected[1],
        duration=duration,
        quality=quality,
        beam_size=beam_size,
        initial_prompt=initial_prompt,
        compute_type=compute_type,
    )


# =============================================================================
# The infrastructure edge
# =============================================================================

_MODEL: Any = None


def _cpu_threads() -> int:
    """The vCPUs this function is entitled to — Lambda sets affinity to its allocation."""
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except AttributeError:  # pragma: no cover — macOS
        return max(1, os.cpu_count() or 1)


def estimate_alignment(
    words: list[str],
    word_tokens: list[list[int]],
    probs: Any,
    n_tokens: int,
    span_seconds: float,
) -> list[dict[str, Any]]:
    """Words for a segment CTranslate2 returned no alignment for.

    The words are the decoder's, split as faster-whisper splits them. Each word's
    probability is the mean of its token probabilities when CTranslate2 returned one per
    token (they come from the decoder, not from the alignment), and ``None`` otherwise:
    a score that was not measured is never written as 0.0. Timings are spread across the
    decode window by character count; the caller marks the segment ``estimated``.
    """
    import numpy as np  # noqa: PLC0415

    have_probs = probs is not None and len(probs) == n_tokens and n_tokens > 0
    weights = [max(1, len(w.strip())) for w in words]
    total = float(sum(weights)) or 1.0
    span = max(0.0, float(span_seconds))
    out: list[dict[str, Any]] = []
    cursor = 0.0
    token_cursor = 0
    for word, tokens, weight in zip(words, word_tokens, weights, strict=False):
        start = cursor
        cursor += span * weight / total
        probability: float | None = None
        if have_probs and tokens:
            chunk = probs[token_cursor : token_cursor + len(tokens)]
            if len(chunk):
                probability = float(np.mean(chunk))
        token_cursor += len(tokens)
        out.append(
            {
                "word": word,
                "tokens": tokens,
                "start": round(start, 3),
                "end": round(cursor, 3),
                "probability": probability,
            }
        )
    return out


def word_alignments(
    results: Any,
    tokenizer: Any,
    text_tokens: list[list[int]],
    tokens_per_second: float,
    *,
    span_seconds: float = 0.0,
    estimated: list[tuple[int, ...]] | None = None,
) -> list[list[dict[str, Any]]]:
    """faster-whisper 1.2.1's ``find_alignment`` loop, with empty alignments recovered.

    CTranslate2 can return an empty alignment for a segment (seen on the arm64 Lambda,
    for the last second of one news programme). The library then raised IndexError and
    the whole request failed. Here that segment's words are recovered by
    :func:`estimate_alignment` and its tokens appended to *estimated*, so the caller can
    flag the segment; every other segment keeps its aligned words.
    """
    import numpy as np  # noqa: PLC0415

    out: list[list[dict[str, Any]]] = []
    for result, tokens in zip(results, text_tokens, strict=False):
        probs = result.text_token_probs
        pairs = result.alignments
        text_indices = np.array([pair[0] for pair in pairs])
        time_indices = np.array([pair[1] for pair in pairs])
        words, word_tokens = tokenizer.split_to_word_tokens(tokens + [tokenizer.eot])
        if len(word_tokens) <= 1:
            out.append([])
            continue
        boundaries = np.pad(np.cumsum([len(t) for t in word_tokens[:-1]]), (1, 0))
        jumps = np.pad(np.diff(text_indices), (1, 0), constant_values=1).astype(bool)
        jump_times = (
            time_indices[jumps] / tokens_per_second
            if len(time_indices) and len(jumps) == len(time_indices)
            else np.array([])
        )
        if len(boundaries) <= 1 or len(jump_times) <= int(boundaries[-1]):
            # Drop the trailing eot pseudo-word faster-whisper's split adds.
            out.append(
                estimate_alignment(words[:-1], word_tokens[:-1], probs, len(tokens), span_seconds)
            )
            if estimated is not None:
                estimated.append(tuple(tokens))
            continue
        starts = jump_times[boundaries[:-1]]
        ends = jump_times[boundaries[1:]]
        word_probs = [
            float(np.mean(probs[i:j]))
            for i, j in zip(boundaries[:-1], boundaries[1:], strict=False)
        ]
        out.append(
            [
                {"word": w, "tokens": t, "start": st, "end": en, "probability": pr}
                for w, t, st, en, pr in zip(
                    words, word_tokens, starts, ends, word_probs, strict=False
                )
            ]
        )
    return out


def _guarded_model_class(base: Any) -> Any:
    class GuardedWhisperModel(base):  # type: ignore[misc, valid-type]
        #: Token sequences whose word timings were estimated, since the last reset.
        estimated_tokens: list[tuple[int, ...]]

        def find_alignment(  # noqa: PLR0913 — faster-whisper's signature
            self,
            tokenizer: Any,
            text_tokens: list[list[int]],
            encoder_output: Any,
            num_frames: int,
            median_filter_width: int = 7,
        ) -> list[list[dict[str, Any]]]:
            if len(text_tokens) == 0:
                return []
            results = self.model.align(
                encoder_output,
                tokenizer.sot_sequence,
                text_tokens,
                num_frames,
                median_filter_width=median_filter_width,
            )
            if not hasattr(self, "estimated_tokens"):
                self.estimated_tokens = []
            return word_alignments(
                results,
                tokenizer,
                text_tokens,
                self.tokens_per_second,
                span_seconds=num_frames / self.frames_per_second,
                estimated=self.estimated_tokens,
            )

    return GuardedWhisperModel


def _is_estimated(segment: Any, estimated: list[tuple[int, ...]], eot: int | None) -> bool:
    """Whether a yielded segment's text tokens lie inside an estimated alignment.

    One alignment covers a decode window, which faster-whisper may yield as several
    segments, so a segment matches when its tokens are a contiguous run of one.
    """
    tokens = [t for t in (getattr(segment, "tokens", None) or []) if eot is None or t < eot]
    if not tokens:
        return False
    n = len(tokens)
    for run in estimated:
        for i in range(len(run) - n + 1):
            if list(run[i : i + n]) == tokens:
                return True
    return False


def split_text_words(start: float, end: float, text: str) -> list[tuple[float, float, str]]:
    """A segment's text as words with timings spread by character count (no alignment)."""
    tokens = text.split()
    if not tokens:
        return []
    weights = [len(t) for t in tokens]
    total = float(sum(weights))
    span = max(0.0, end - start)
    out: list[tuple[float, float, str]] = []
    cursor = start
    for token, weight in zip(tokens, weights, strict=False):
        nxt = cursor + span * weight / total
        out.append((cursor, nxt, " " + token))
        cursor = nxt
    return out


def _model() -> Any:
    """The loaded WhisperModel, reused across warm invocations."""
    global _MODEL
    if _MODEL is None:
        from faster_whisper import WhisperModel as _Base  # noqa: PLC0415 — heavy, absent in tests

        WhisperModel = _guarded_model_class(_Base)  # noqa: N806

        model_dir = ct2_assets.ensure_bundle(ct2_assets.bundle_from_env())
        compute_type = os.environ.get(COMPUTE_TYPE_ENV) or DEFAULT_COMPUTE_TYPE
        started = time.monotonic()
        _MODEL = WhisperModel(
            model_dir,
            device="cpu",
            compute_type=compute_type,
            cpu_threads=_cpu_threads(),
            num_workers=1,
            local_files_only=True,
        )
        logger.info(
            "loaded %s (%s, %d threads) in %.1fs",
            model_dir,
            compute_type,
            _cpu_threads(),
            time.monotonic() - started,
        )
    return _MODEL


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    """Lambda entry: ``{audioUri, language?, translate?, regions?, beamSize?, initialPrompt?}``."""
    event = event or {}
    audio_uri = event.get("audioUri")
    if not isinstance(audio_uri, str) or not audio_uri.startswith("s3://"):
        raise TranscriptionRequestError(
            f"audioUri must be an s3:// URI to a 16 kHz mono WAV, got {audio_uri!r}"
        )
    beam_size = resolve_beam_size(event.get("beamSize"))

    import boto3  # noqa: PLC0415 — absent from the test environment by design

    bucket, key = ct2_assets.parse_s3_uri(audio_uri)
    model = _model()
    with tempfile.TemporaryDirectory() as workdir:
        local = os.path.join(workdir, "audio.wav")
        boto3.client("s3").download_file(bucket, key, local)
        samples = read_wav_mono16k(local)
    total = len(samples) / SAMPLE_RATE
    spans = resolve_spans(
        event.get("regions") if isinstance(event.get("regions"), list) else None,
        total_seconds=total,
    )
    refuse_over_long_input(sum(end - start for start, end in spans), resolve_max_input_seconds())
    return transcribe_samples(
        samples,
        model=model,
        spans=spans,
        language=event.get("language") or None,
        translate=bool(event.get("translate", False)),
        beam_size=beam_size,
        initial_prompt=str(event.get("initialPrompt") or ""),
        compute_type=os.environ.get(COMPUTE_TYPE_ENV) or DEFAULT_COMPUTE_TYPE,
        duration=total,
    )
