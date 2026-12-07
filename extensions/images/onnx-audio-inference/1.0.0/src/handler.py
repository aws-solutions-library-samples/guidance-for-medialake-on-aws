"""Audio ONNX inference Lambda — ONE image serving the audio models.

The audio counterpart to ``onnx-inference``. That image is generic over *models*
because every model it serves takes the same tensor from the same media type: a JPEG
decoded to a normalised square. Its genericity is bought with one fixed front end,
which is why it cannot serve these — it has no WAV reader, and its preprocessing is
shot-calibrated ImageNet normalisation.

This image is generic on the same terms, one level out: it reads a 16 kHz mono WAV and
then applies **the front end the model's own pinned ``preprocessor_config.json``
declares**. That file ships with the model and is digest-verified, so the front end is
selected by reviewed data rather than by a caller's argument or a node's config. It is
the one dispatch that must not be gettable-wrong: the wrong front end produces finite,
plausible, wrong numbers (``fbank``'s docstring enumerates how), and no downstream
assertion can detect it.

Two extractors are implemented, which is exactly the two models the diarization port
needs:

* ``PyAnnoteFeatureExtractor`` — raw waveform. ``pyannote/segmentation-3.0`` takes
  ``input_values [batch, channels, samples]`` and answers
  ``logits [batch, num_frames, 7]``, a powerset over at most 3 local speakers. Run as
  a **sliding window**, m2cv6's geometry (10 s window, 1 s step, batch 32) — see
  ``frames`` for why the window length is a correctness constraint and not a
  performance knob.
* ``WeSpeakerFeatureExtractor`` — kaldi fbank + utterance CMN.
  ``wespeaker-voxceleb-resnet34-LM`` takes ``input_features [B, T, 80]`` and answers a
  256-d voiceprint per item.

A model declaring anything else is REFUSED by name rather than served with the closest
available front end.

**Results go to S3, not through the response.** A 360-second chunk is 351 windows ×
589 frames × 7 classes ≈ 1.4 M floats. That does not fit a Step Functions payload
(256 KiB) and barely fits a Lambda response, so segmentation writes an ``.npy`` to the
caller's requested prefix and returns a reference plus the frame geometry needed to
interpret it. Embeddings are small — 256 floats per item — and come back inline.

"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Mapping, Sequence
from typing import Any, Final

import numpy as np

try:  # pragma: no cover - import shape differs between the image and the tests
    import align as align_mod
    import assets
    import audio_io
    import fbank as fbank_mod
    import frames as frames_mod
except ImportError:  # pragma: no cover
    from . import align as align_mod  # type: ignore[no-redef]
    from . import assets, audio_io  # type: ignore[no-redef]
    from . import fbank as fbank_mod  # type: ignore[no-redef]
    from . import frames as frames_mod  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

#: The ``feature_extractor_type`` values this image implements.
EXTRACTOR_PYANNOTE: Final = "PyAnnoteFeatureExtractor"
EXTRACTOR_WESPEAKER: Final = "WeSpeakerFeatureExtractor"
#: wav2vec2 CTC, used for FORCED ALIGNMENT rather than recognition — the model scores
#: a transcript this image is given and reports where each word sits. See `align.py`.
EXTRACTOR_WAV2VEC2: Final = "Wav2Vec2FeatureExtractor"
SUPPORTED_EXTRACTORS: Final = (
    EXTRACTOR_PYANNOTE,
    EXTRACTOR_WESPEAKER,
    EXTRACTOR_WAV2VEC2,
)

#: Hard ceiling on items in one embedding request, matching ``onnx-inference``'s cap so
#: a caller cannot discover a different limit depending on which side rejects first.
MAX_BATCH_ITEMS: Final = 256

_session_cache: dict[str, Any] = {}


class InferenceRequestError(ValueError):
    """A caller-fixable problem: bad shape, missing field, over a cap.

    THE CLASS NAME IS A WIRE CONTRACT, not a local choice. A Lambda function error
    arrives at the Models Service as a 200 with ``FunctionError`` set, and
    ``internal-lambda.ts`` splits caller-fixable from retryable by matching the
    ``errorType`` string against exactly ``InferenceRequestError`` and
    ``TranscriptionRequestError``. Anything else is classified as an infrastructure
    failure and RETRIED. So a differently named request error turns a 4xx the caller
    could fix into a retried 5xx — same behaviour ``onnx-inference`` names this way for.
    """


class ModelMismatchError(RuntimeError):
    """The loaded graph does not match what its preprocessor config implies."""


def resolve_max_input_seconds(env: Mapping[str, str] | None = None) -> float | None:
    """The per-model input ceiling from ``AUDIO_MAX_INPUT_SECONDS``, or ``None`` if unbounded.

    CDK sets this on every audio function from ``AudioModel.max_input_duration_seconds`` —
    3600 s for segmentation and embedding, 720 s for the aligner — with the recorded intent
    that an over-long job be refused with a number rather than killed at the Lambda timeout.
    **Nothing read it**, in this image or in ``onnx-asr``, so the refusal never happened.

    Deliberately duplicated rather than shared: these two images are packaged independently and
    already carry their own copies of ``audio_io``. A shared module between images does not
    exist, and inventing one for fifteen lines would put an import across a boundary that the
    build does not have.

    Zero, absent or unparseable means unbounded. Unparseable is not fatal — this resolves on the
    request path, and an operator's typo must not take inference down.
    """
    raw = (os.environ if env is None else env).get("AUDIO_MAX_INPUT_SECONDS")
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        logger.warning("ignoring AUDIO_MAX_INPUT_SECONDS=%r: not a number", raw)
        return None
    return value if value > 0 else None


def refuse_over_long_input(content_seconds: float, ceiling: float | None, *, task: str) -> None:
    """Raise if there is more audio to process than this model may accept.

    **Against the CONTENT, not the file.** Every request in the diarization chain passes the
    whole asset's WAV and names the part it wants: a ``startSec``/``endSec`` crop for a
    segmentation chunk, ``regions`` for embedding. Checking the file's length would refuse a
    3647-second asset for a 720-second chunk and break the very fan-out that exists to keep each
    request small.

    **And against ONE PASS, not the batch.** A first version summed a request's spans, and the
    align stage of the next pipeline run failed with "1855.0s of audio exceeds ... 720s" — 1855 s
    being the episode's total speech across hundreds of independently-encoded spans. Where a mode
    loops over items, the quantity that decides whether the model can cope is the LARGEST item.
    The single-pass modes (segmentation's crop) are the only ones where the request's whole
    content is also one pass.

    ``InferenceRequestError`` is load-bearing here: ``internal-lambda.ts`` matches that exact
    name to classify a failure as caller-fixable, so a refusal is reported rather than retried.
    """
    if ceiling is None or content_seconds <= ceiling:
        return
    raise InferenceRequestError(
        f"{task}: {content_seconds:.1f}s of audio exceeds this model's "
        f"AUDIO_MAX_INPUT_SECONDS of {ceiling:.0f}s — send a smaller crop, regions or spans "
        f"(the fan-out does this), or use a model with a longer ceiling"
    )


def _resolve_extractor(preprocessor: dict[str, Any]) -> str:
    """The declared front end, refused by name if not implemented.

    Defaulting here would be the single most damaging line in this image: it would
    turn "this model needs a front end nobody wrote" into "this model silently got
    the other model's front end".
    """
    declared = preprocessor.get("feature_extractor_type")
    if not declared:
        raise ModelMismatchError(
            "preprocessor_config.json declares no feature_extractor_type. The front end "
            "cannot be guessed — a wrong one returns plausible wrong numbers rather "
            "than failing."
        )
    if declared not in SUPPORTED_EXTRACTORS:
        raise ModelMismatchError(
            f"feature_extractor_type {declared!r} is not implemented by this image "
            f"(has {', '.join(SUPPORTED_EXTRACTORS)}). Add it deliberately, with a "
            "reference fixture, rather than routing to the nearest available front end."
        )
    return str(declared)


def _session(paths: dict[str, str], member: str, context: Any = None) -> Any:
    """Load and cache the ORT session for this execution environment.

    Built through ``ort_init.make_session`` from the base image rather than
    constructed here: that is where the intra-op thread pool is sized from the
    function's memory allocation and where the CPU provider is named explicitly. A
    second session constructor in this file would be a second place that sizing is
    decided, which is the drift the base exists to prevent.
    """
    path = paths[member]
    cached = _session_cache.get(path)
    if cached is not None:
        return cached

    import ort_init  # noqa: PLC0415 — provided by onnx-runtime-base, absent in tests

    session = ort_init.make_session(path, context)
    _session_cache[path] = session
    return session


def _input_name(session: Any) -> str:
    inputs = session.get_inputs()
    if len(inputs) != 1:
        raise ModelMismatchError(f"expected a single graph input, found {[i.name for i in inputs]}")
    return str(inputs[0].name)


# ---------------------------------------------------------------------------
# pyannote — sliding-window segmentation
# ---------------------------------------------------------------------------


def segment_samples(
    samples: np.ndarray,
    session: Any,
    *,
    duration_sec: float = frames_mod.WINDOW_DURATION_SEC,
    step_sec: float = frames_mod.WINDOW_STEP_SEC,
    batch_size: int = 32,
) -> tuple[np.ndarray, list[frames_mod.Window]]:
    """Run the segmentation graph over sliding windows.

    Returns:
        ``(logits, windows)`` where ``logits`` is
        ``(num_windows, frames_per_window, 7)`` and ``windows[i]`` places row ``i`` on
        the original timebase. The two are returned together because a window's start
        time is the only thing that makes its frame indices globally meaningful, and
        recomputing it downstream is how a sliding-window pipeline ends up reporting
        every timestamp relative to its own window.

        Rows are NOT aggregated across windows and local speaker indices are NOT
        stitched — see ``frames``' docstring. Both are deliberately the caller's
        problem, because both are identity decisions and this function has no
        voiceprints.
    """
    windows = frames_mod.plan_windows(samples.size, duration_sec=duration_sec, step_sec=step_sec)
    if not windows:
        return np.zeros((0, 0, frames_mod.NUM_POWERSET_CLASSES), dtype=np.float32), []

    name = _input_name(session)
    # A short final window has fewer frames than a full one, so it cannot share a
    # batch: ORT would need one padded shape and the padding would produce frames
    # that are not real. Uniform windows batch; odd ones run alone.
    uniform = [w for w in windows if w.num_samples == windows[0].num_samples]
    odd = [w for w in windows if w.num_samples != windows[0].num_samples]

    chunks: list[np.ndarray] = []
    ordered: list[frames_mod.Window] = []
    for batch in frames_mod.iter_batches(uniform, batch_size):
        stacked = np.stack([samples[w.start_sample : w.end_sample][None, :] for w in batch]).astype(
            np.float32
        )
        chunks.append(np.asarray(session.run(None, {name: stacked})[0], dtype=np.float32))
        ordered.extend(batch)

    for window in odd:
        one = samples[window.start_sample : window.end_sample][None, None, :]
        chunks.append(
            np.asarray(session.run(None, {name: one.astype(np.float32)})[0], dtype=np.float32)
        )
        ordered.append(window)

    if not chunks:
        return np.zeros((0, 0, frames_mod.NUM_POWERSET_CLASSES), dtype=np.float32), []

    widths = {c.shape[1] for c in chunks}
    if len(widths) > 1:
        # Only the anchored final window can differ, and plan_windows anchors it to a
        # FULL duration precisely so this does not happen. If it does, concatenating
        # would misalign every frame after it.
        raise ModelMismatchError(
            f"windows produced differing frame counts {sorted(widths)} — refusing to "
            "concatenate, because the result would misalign the timeline"
        )
    return np.concatenate(chunks, axis=0), ordered


#: Concurrent speaker count per powerset class, DERIVED from the class definition
#: rather than written out so the two cannot disagree: ``(0, 1, 1, 1, 2, 2, 2)``.
#:
#: This is the permutation-invariant quantity that makes the sliding window safe. Local
#: speaker indices are scoped to one window — the model has no notion of identity, only
#: of concurrency — so window 7's "speaker 1" and window 8's "speaker 1" are unrelated
#: and must never be stitched. The COUNT, being a function of the class alone, is
#: unaffected by which local index is which, so overlapping windows aggregate cleanly.
SPEAKER_COUNTS: Final = tuple(len(s) for s in frames_mod.POWERSET)
MAX_CONCURRENT: Final = max(SPEAKER_COUNTS)


def aggregate_speaker_counts(
    logits: np.ndarray,
    windows: Sequence[frames_mod.Window],
    *,
    total_frames: int | None = None,
) -> list[int]:
    """Fold ``[window, frame, 7]`` logits into one concurrent-speaker count per frame.

    Each window is placed on the global frame grid from ITS OWN start sample —
    ``round(start_sample / 270)`` — and the per-class softmax probabilities are summed
    into three COUNT probabilities (0, 1 or 2 speakers), averaged across every window
    covering a frame, then argmaxed.

    **Why the offset is per-window and not a fixed stride.** A 1-second step is
    ``16000 / 270 = 59.259`` frames, which is not an integer. A single rounded stride
    drifts by a quarter frame per window — measured, ~5 frames over the 21 windows of a
    30-second chunk, which reported 1,709 frames where the graph produced 1,775. Every
    region boundary after the drift starts is then wrong, and nothing raises.

    **Averaged, not most-context-wins.** The text splitter deliberately does the
    opposite, and the difference is how many estimates a position gets: at a 1-second
    step over a 10-second window an interior frame gets about ten, so edge bias washes
    out and the mean is the better estimator. A token in the text path typically gets
    one or two, where a single edge estimate would dominate a mean.

    Done HERE rather than in the node because the logits are already in memory as
    numpy: a 360-second chunk is ~1.4 M floats, which fits no Step Functions payload,
    and shipping it via S3 would need numpy in a zip-packaged node that has none.
    """
    if logits.size == 0 or not len(windows):
        return []
    num_windows, frames_per_window, classes = logits.shape
    if num_windows != len(windows):
        raise ModelMismatchError(
            f"{num_windows} logit rows against {len(windows)} windows — refusing to "
            "align them, because a wrong alignment shifts every region boundary"
        )
    if classes != len(SPEAKER_COUNTS):
        raise ModelMismatchError(
            f"expected {len(SPEAKER_COUNTS)} powerset classes, got {classes} — a "
            "different width means a different model"
        )

    # Softmax over the class axis, shifted by the max: the graph's logits are widened
    # from fp16 and an unshifted exp overflows inside the range they occupy.
    shifted = logits - logits.max(axis=-1, keepdims=True)
    exps = np.exp(shifted, dtype=np.float64)
    probabilities = exps / exps.sum(axis=-1, keepdims=True)

    # Collapse 7 classes to 3 counts.
    by_count = np.zeros((num_windows, frames_per_window, MAX_CONCURRENT + 1))
    for class_index, count in enumerate(SPEAKER_COUNTS):
        by_count[:, :, count] += probabilities[:, :, class_index]

    offsets = [int(round(w.start_sample / frames_mod.CONV_STEP_SAMPLES)) for w in windows]
    total = (
        total_frames if total_frames is not None else max(o + frames_per_window for o in offsets)
    )

    sums = np.zeros((total, MAX_CONCURRENT + 1))
    seen = np.zeros(total)
    for window_index, offset in enumerate(offsets):
        hi = min(offset + frames_per_window, total)
        if hi <= offset:
            continue
        sums[offset:hi] += by_count[window_index, : hi - offset]
        seen[offset:hi] += 1

    # A frame no window covered reads as silence. With anchored windows that cannot
    # happen; treating a coverage gap as speech would invent audio.
    sums[seen == 0, 0] = 1.0
    return [int(v) for v in sums.argmax(axis=1)]


def run_length_encode(counts: list[int]) -> list[list[int]]:
    """``[[count, length], …]``.

    Lossless and tiny: a 360-second chunk is 21,330 frames whose values are 0, 1 or 2,
    which encodes to a few hundred runs. The raw array would be ~60 KB of JSON against
    a 256 KiB Step Functions payload shared with everything else in the execution.
    """
    if not counts:
        return []
    runs: list[list[int]] = [[counts[0], 1]]
    for value in counts[1:]:
        if value == runs[-1][0]:
            runs[-1][1] += 1
        else:
            runs.append([value, 1])
    return runs


def _write_npy(array: np.ndarray, uri: str) -> dict[str, Any]:
    """Persist a large array and describe it. See the module docstring on why."""
    import boto3  # noqa: PLC0415 — absent from the test environment by design

    bucket, key = assets.parse_s3_uri(uri)
    with tempfile.TemporaryDirectory() as workdir:
        local = os.path.join(workdir, "logits.npy")
        np.save(local, array)
        boto3.client("s3").upload_file(local, bucket, key)
    return {
        "uri": uri,
        "dtype": str(array.dtype),
        "shape": list(array.shape),
    }


# ---------------------------------------------------------------------------
# WeSpeaker — voiceprints
# ---------------------------------------------------------------------------


def _region_audio(samples: np.ndarray, region: dict[str, Any], *, index: int) -> np.ndarray:
    """The audio for one region: either a single interval or a list of spans.

    ``spans`` exists for m2cv6's ``embedding.exclude_overlap: true``. A sentence whose
    middle overlaps another speaker is not one clean interval — it is the sentence minus
    the overlapped parts, which is several. The clean parts are CONCATENATED into one
    utterance and embedded once, because WeSpeaker characterises a voice over a
    variable-length utterance and one voiceprint per sentence is what the clustering
    consumes. Embedding each fragment separately would give several vectors for one
    sentence, and each short fragment would be a worse estimate than their union.

    The subtraction itself is the CALLER's, not this function's: the caller holds the
    overlap timeline, and the arithmetic is pure so it is testable there without audio.
    """
    spans = region.get("spans")
    if isinstance(spans, list) and spans:
        pieces: list[np.ndarray] = []
        for span_index, span in enumerate(spans):
            if not isinstance(span, (list, tuple)) or len(span) != 2:
                raise InferenceRequestError(
                    f"regions[{index}].spans[{span_index}] is not a [start, end] pair"
                )
            try:
                lo, hi = float(span[0]), float(span[1])
            except (TypeError, ValueError) as exc:
                raise InferenceRequestError(
                    f"regions[{index}].spans[{span_index}] is not numeric: {exc}"
                ) from exc
            pieces.append(audio_io.slice_seconds(samples, lo, hi))
        usable = [piece for piece in pieces if piece.size]
        if not usable:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(usable)

    try:
        return audio_io.slice_seconds(samples, float(region["start"]), float(region["end"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise InferenceRequestError(
            f"regions[{index}] needs numeric start/end, or a spans list: {exc}"
        ) from exc


def embed_regions(
    samples: np.ndarray,
    session: Any,
    regions: list[dict[str, Any]],
    *,
    preprocessor: dict[str, Any],
    min_duration_sec: float = 0.0,
) -> list[dict[str, Any]]:
    """Embed each region's audio, preserving the caller's ids and order.

    A region too short to embed comes back with ``embedding: None`` and a reason rather
    than being dropped or zero-filled. m2cv6 refuses to embed below 0.75 s, and such a
    region still carries transcript text — dropping it would silently delete speech, and
    a zero vector has no direction, so it would attract every neighbour in cosine space
    and merge unrelated speakers.

    The duration checked against the floor is the audio ACTUALLY RETAINED. For a region
    given as ``spans`` that is the sum of the clean parts, not the sentence's wall-clock
    span: a 4-second sentence of which 3.5 seconds is overlapped has half a second of
    usable voice, and treating it as 4 would produce a voiceprint of two people.
    """
    num_bins = int(preprocessor.get("num_mel_bins", 80))
    frame_length = float(preprocessor.get("frame_length", 25.0))
    frame_shift = float(preprocessor.get("frame_shift", 10.0))
    round_pow2 = bool(preprocessor.get("round_to_power_of_two", True))
    min_frames = int(preprocessor.get("min_num_frames", 0) or 0)

    name = _input_name(session)
    out: list[dict[str, Any]] = []
    for index, region in enumerate(regions):
        if not isinstance(region, dict):
            raise InferenceRequestError(f"regions[{index}] is not an object")
        rid = region.get("id", index)

        audio = _region_audio(samples, region, index=index)
        duration = audio_io.duration_seconds(audio)
        if duration < min_duration_sec:
            out.append(
                {
                    "id": rid,
                    "embedding": None,
                    "reason": (
                        f"region retains {duration:.3f}s of usable audio, below the "
                        f"{min_duration_sec}s floor"
                    ),
                }
            )
            continue

        features = fbank_mod.compute_fbank(
            audio,
            num_mel_bins=num_bins,
            frame_length_ms=frame_length,
            frame_shift_ms=frame_shift,
            round_to_power_of_two=round_pow2,
        )
        if features.shape[0] < max(1, min_frames):
            out.append(
                {
                    "id": rid,
                    "embedding": None,
                    "reason": (
                        f"region yields {features.shape[0]} frames, below the model's "
                        f"min_num_frames {min_frames}"
                    ),
                }
            )
            continue

        vector = session.run(None, {name: features[None].astype(np.float32)})[0]
        out.append(
            {
                "id": rid,
                "embedding": [float(x) for x in np.asarray(vector).reshape(-1)],
                "retainedSec": round(duration, 6),
            }
        )
    return out


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _load() -> tuple[dict[str, str], dict[str, Any], str, str]:
    bundle = assets.bundle_from_env()
    paths = assets.ensure_bundle(bundle)
    preprocessor = assets.load_json_member(paths, assets.PREPROCESSOR_MEMBER)
    return paths, preprocessor, _resolve_extractor(preprocessor), assets.graph_member(bundle)


def _crop_for_chunk(
    samples: np.ndarray, request: dict[str, Any], duration: float
) -> tuple[float, np.ndarray]:
    """The slice ``[startSec, endSec)`` asks for, and where its frame 0 lands in the asset.

    m2cv6's ``Map VAD processing`` segments one ``fixed_chunk_size_secs`` chunk per
    invocation, so a long asset never depends on a single VAD call finishing. Cropping here
    rather than in the caller is the same judgement ``transcribe_file`` records for its
    regions: the audio is already decoded and in memory, so a chunk is a numpy slice, and
    the component that knows how a span was cut is the one that must report where it starts.

    Neither bound is required. Absent means the whole file, which is the unchunked path and
    must stay byte-identical — so the early return is on "no bounds at all", not on bounds
    that happen to cover everything.

    ``endSec`` past the audio is CLAMPED, not refused: the final chunk of a fan-out is
    shorter than the chunk size, and making the planner know the exact duration to avoid an
    error would put a rounding difference between the plan and the audio.
    """
    start_raw = request.get("startSec")
    end_raw = request.get("endSec")
    if start_raw is None and end_raw is None:
        return 0.0, samples

    rate = audio_io.SAMPLE_RATE
    start_sec = max(0.0, float(start_raw or 0.0))
    end_sec = min(duration, float(end_raw) if end_raw is not None else duration)
    if end_sec <= start_sec:
        raise InferenceRequestError(
            f"startSec {start_sec:.3f} is at or past endSec {end_sec:.3f} after clamping to "
            f"{duration:.3f}s of audio — that chunk contains nothing to segment."
        )

    first = int(start_sec * rate)
    last = int(end_sec * rate)
    if first >= samples.size:
        raise InferenceRequestError(
            f"startSec {start_sec:.3f} is past the {duration:.3f}s of audio; the chunk plan "
            "and the audio do not describe the same asset."
        )
    # The sample index, not the requested second: they differ by up to one sample, and the
    # caller rebases every region of this chunk by the number returned here.
    return first / rate, samples[first:last]


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """``{audioUri, regions?, outputUri?, ...}`` in, result out.

    The mode is not a request field: it follows from the model wired to this function,
    which is what keeps a caller from asking a segmentation model for embeddings and
    getting something shaped like an answer.
    """
    request = event or {}
    audio_uri = request.get("audioUri")
    if not isinstance(audio_uri, str) or not audio_uri.startswith("s3://"):
        raise InferenceRequestError(
            f"audioUri must be an s3:// URI to a 16 kHz mono WAV, got {audio_uri!r}"
        )

    paths, preprocessor, extractor, graph = _load()
    session = _session(paths, graph, context)

    import boto3  # noqa: PLC0415 — absent from the test environment by design

    bucket, key = assets.parse_s3_uri(audio_uri)
    with tempfile.TemporaryDirectory() as workdir:
        local = os.path.join(workdir, "audio.wav")
        boto3.client("s3").download_file(bucket, key, local)
        samples = audio_io.read_wav_mono16k(local)

    duration = audio_io.duration_seconds(samples)

    if extractor == EXTRACTOR_PYANNOTE:
        chunk_start, chunk_samples = _crop_for_chunk(samples, request, duration)
        refuse_over_long_input(
            audio_io.duration_seconds(chunk_samples),
            resolve_max_input_seconds(),
            task="segmentation",
        )
        logits, windows = segment_samples(
            chunk_samples,
            session,
            duration_sec=float(request.get("windowSeconds", frames_mod.WINDOW_DURATION_SEC)),
            step_sec=float(request.get("stepSeconds", frames_mod.WINDOW_STEP_SEC)),
            batch_size=int(request.get("batchSize", 32)),
        )
        counts = aggregate_speaker_counts(
            logits, windows, total_frames=frames_mod.frames_for_samples(chunk_samples.size)
        )
        result: dict[str, Any] = {
            "task": "segmentation",
            "audioDurationSec": duration,
            # Where this chunk's frame 0 sits in the ASSET. 0.0 for an uncropped request.
            # Published rather than left to the caller's arithmetic: the crop rounds to a
            # sample boundary, so the caller's requested start and the one actually used
            # can differ by up to one sample, and rebasing by the request would drift.
            "chunkStartSec": round(chunk_start, 6),
            "chunkDurationSec": round(audio_io.duration_seconds(chunk_samples), 6),
            "frameDurationSec": frames_mod.FRAME_DURATION_SEC,
            "numPowersetClasses": frames_mod.NUM_POWERSET_CLASSES,
            "maxSpeakersPerWindow": frames_mod.MAX_SPEAKERS_PER_WINDOW,
            "numWindows": len(windows),
            "numFrames": len(counts),
            "maxConcurrent": MAX_CONCURRENT,
            # Per-frame CONCURRENT SPEAKER COUNT, run-length encoded. Not per-speaker
            # activity and not raw logits: local speaker indices are per-window and
            # must not be stitched, and 1.4 M floats fit no Step Functions payload.
            # The caller turns these into speech and overlap regions by applying its
            # own vad_cfg durations, which are pipeline configuration rather than a
            # property of the model.
            "speakerCountRuns": run_length_encode(counts),
        }
        # An explicit outputUri still persists the raw logits, for parity diffing
        # against m2cv6 rather than for the pipeline, which reads only the runs above.
        output_uri = request.get("outputUri")
        if output_uri:
            result["logits"] = _write_npy(logits, str(output_uri))
        return result

    regions = request.get("regions")
    if extractor == EXTRACTOR_WAV2VEC2:
        # Forced alignment: the transcript is an INPUT. The graph is a CTC head, and
        # this image deliberately does not decode with it — it places text the ASR step
        # already produced, which is what makes the timings comparable to that text.
        vocab = assets.load_json_member(paths, align_mod.VOCAB_MEMBER)

        def _forward(buffer: Any) -> Any:
            return session.run(
                ["logits"], {"input_values": align_mod.normalize_waveform(buffer)[None, :]}
            )[0][0]

        raw_spans = request.get("transcriptSpans")
        if raw_spans is not None:
            # Long-asset path: one encoder pass per speech span, each span's times offset
            # into asset time. See align_words_in_spans for why this is NOT bit-identical to
            # a single pass, and why a caller sends spans only when a single pass is
            # impossible.
            spans = align_mod.normalize_spans(raw_spans, duration_sec=duration)
            # NO env-ceiling check here, and the omission is deliberate — a first version added
            # one and broke the pipeline at the align stage on the first run: it summed the spans
            # (1855 s and 2293 s of speech across an episode) against a 720 s value that does not
            # describe a sum. This path makes ONE ENCODER PASS PER SPAN, so the only meaningful
            # limit is per pass, and `align_words_in_spans` already enforces it with
            # MAX_ALIGN_SECONDS_PER_PASS = 120 s — derived from wav2vec2's QUADRATIC attention
            # rather than from configuration, and stricter than the env value by six times.
            words = align_mod.align_words_in_spans(samples, spans, vocab, _forward)
            return {
                "task": "alignment",
                "audioDurationSec": duration,
                "numSpans": len(spans),
                # No single `frameDurationSec`/`numFrames`: both are per crop here, and
                # publishing one span's value as the request's would be a wrong answer
                # rather than a missing one.
                "words": words,
            }

        # Checked BEFORE the forward pass, because the failure it prevents is a runtime kill
        # rather than an exception — see MAX_ALIGN_SECONDS_PER_PASS.
        align_mod.check_alignable_duration(duration)
        logits = _forward(samples)
        return {
            "task": "alignment",
            "audioDurationSec": duration,
            "frameDurationSec": align_mod.frame_duration_seconds(
                int(samples.size), int(logits.shape[0])
            ),
            "numFrames": int(logits.shape[0]),
            # `{word, start, end}` rows — the shape `split-sentences-submit` reads.
            "words": align_mod.align_words(
                samples, logits, str(request.get("transcript") or ""), vocab
            ),
        }

    if not isinstance(regions, list) or not regions:
        raise InferenceRequestError("regions must be a non-empty list of {id, start, end}")
    if len(regions) > MAX_BATCH_ITEMS:
        raise InferenceRequestError(
            f"{len(regions)} regions exceeds the {MAX_BATCH_ITEMS} cap — window the "
            "request rather than discovering the limit here"
        )
    # The LARGEST region, not their sum. Each region is embedded in its own forward pass, so a
    # sum says nothing about whether any one of them fits — the same mistake, made once on the
    # alignment path above, refused 1855 s of legitimate per-span work against a 720 s per-pass
    # value. `MAX_BATCH_ITEMS` above is what bounds the batch; this bounds one item.
    refuse_over_long_input(
        max(
            (
                max(0.0, float(r.get("end", 0.0)) - float(r.get("start", 0.0)))
                for r in regions
                if isinstance(r, dict)
            ),
            default=0.0,
        ),
        resolve_max_input_seconds(),
        task="embedding",
    )
    return {
        "task": "embedding",
        "audioDurationSec": duration,
        "items": embed_regions(
            samples,
            session,
            regions,
            preprocessor=preprocessor,
            min_duration_sec=float(request.get("minDurationSec", 0.0)),
        ),
    }
