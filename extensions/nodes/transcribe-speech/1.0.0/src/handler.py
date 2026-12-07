"""Collect a finished SPEECH transcription.

The second half of the diarization transcribe pair: ``transcribe-speech-submit`` →
``wait-for-async-job`` → this. Reads the job's result, merges cues the model split across a
pause shorter than the threshold, clamps them to the media, and emits the surface
``align-words`` and ``split-sentences`` already consume.

WHY THIS EXISTS RATHER THAN REUSING ``lyrics-collect``

See ``transcribe-speech-submit`` for the whole argument. Two of the five consequences land
specifically here:

* **``language_confidence``.** m2cv6 reports ``0.9999``; the native document reported ``0.0``
  because the lyrics collect surface carries a language NAME and no probability, and
  ``build-diarization-output`` defaulted the field. A document that is diffed against m2cv6
  stating 0.0 as fact is a wrong answer rather than a missing one. This node passes the
  probability through when the model reports one, and reports ``None`` — not 0.0 — when it
  does not, so "unknown" and "certainly not" stop looking identical. Full parity on the value
  additionally needs language DETECTION, which the ONNX ASR image does not implement and the
  templates paper over by hard-coding ``language: "en"``; that is recorded as an open item
  rather than hidden by a default.
* **``merge_gap_threshold_sec``.** m2cv6's ASR config carries ``0.2`` and a lyrics node had no
  reason to. Whisper emits a fresh cue after any pause it notices, including the sub-quarter-
  second breath inside one clause, and those fragments then reach the sentence splitter as
  separate rows.

WHAT IT DELIBERATELY DOES NOT DO

Rebase by a region offset. The lyrics path needs that because it can transcribe a cropped
vocal stem whose own timeline starts at zero. This path always transcribes the whole ASR
derivative with ``regions``, and the ASR crops per region and returns cues in ASSET time, so
an offset here would be applied twice.

"""

from __future__ import annotations

import contextlib
import logging
import os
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

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    cues,
    node_handler,
)
from node_middleware.artifact_io import write_artifact  # noqa: E402

__all__ = [
    "DEFAULT_MAX_MERGED_CUE_SECONDS",
    "DEFAULT_MERGE_GAP_THRESHOLD_SECONDS",
    "collect_asr_words",
    "fold_map_manifest",
    "handler",
    "merge_close_cues",
    "resolve_job_id",
    "resolve_language_confidence",
]

logger = logging.getLogger(__name__)

#: The artifact stage the ASR's per-word probabilities are written under.
ASR_WORDS_ARTIFACT_STAGE = "asr-words"

JOURNAL_TRANSCRIBED = "SPEECH_TRANSCRIBED"
JOURNAL_EMPTY = "SPEECH_TRANSCRIBE_EMPTY"
JOURNAL_FOLDED = "SPEECH_TRANSCRIBE_WINDOWS_FOLDED"

#: m2cv6's ``asr_cfg.merge_gap_threshold_sec``. Cues separated by less than this become one.
#:
#: Whisper opens a new cue at any pause it notices, including the breath inside a single
#: clause, and those fragments reach the sentence splitter as separate rows — which is part of
#: why the native run emitted 23 sentences where m2cv6 emitted 21 on the same audio. Merging
#: below the threshold is what m2cv6 does and it is a transcription concern, not a splitting
#: one: the splitter should be given clauses, not breaths.
DEFAULT_MERGE_GAP_THRESHOLD_SECONDS: float = 0.2

#: Longest cue the merge may PRODUCE, in seconds. The merge is transitive and continuous
#: speech offers no 0.2 s pause to stop it, so without a bound it chains minutes of broadcast
#: speech into one cue.
#:
#: The value is not free. ``align-words-submit`` plans its alignment spans by grouping cues and
#: cuts ONLY at cue boundaries, so the longest cue reaching it is a floor on its longest span,
#: and the alignment image refuses any span over ``MAX_SINGLE_PASS_SECONDS`` (120 s). This is
#: set to that node's own per-span budget, ``DEFAULT_SPAN_SECONDS`` (60 s), which leaves the
#: planner able to hit its budget with a single cue and keeps 2x headroom under the image's
#: ceiling. Pinned against both constants by
#: ``extensions/nodes/tests/test_merged_cue_fits_align_span_budget.py`` so the three cannot
#: drift apart silently.
#:
#: Measured, not assumed: a 4.2 GiB news programme produced cues of 132 s, 106 s and 88 s and
#: died at ``wait_align`` — "aligning 132.0s in one pass exceeds the 120s this function can
#: encode" — with the whole run lost after 12 minutes of successful work.
DEFAULT_MAX_MERGED_CUE_SECONDS: float = 60.0


def _as_record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def resolve_job_id(data: dict[str, Any]) -> str | None:
    """The job to collect, from any of the three shapes the wait can hand over."""
    for candidate in (
        data.get("job_id"),
        _as_record(data.get("job_handle")).get("job_id"),
        _as_record(data.get("completion_result")).get("job_id"),
    ):
        if isinstance(candidate, str) and candidate:
            return candidate
    return None


def resolve_language_confidence(output: dict[str, Any]) -> float | None:
    """The model's confidence in the language it reported, or None if it did not say.

    ``None`` and not ``0.0``. A default of 0.0 is a claim — that the language is almost
    certainly wrong — and it was published as one: the native diarization document reported
    ``language_confidence: 0.0`` against m2cv6's ``0.9999`` purely because nothing filled the
    field in. Absent has to stay distinguishable from certain-of-nothing, and every consumer
    of this surface can render "unknown" where it cannot render "0.0" honestly.
    """
    for key in ("languageConfidence", "language_confidence", "languageProbability"):
        value = output.get(key)
        if value is None:
            continue
        try:
            confidence = float(value)
        except (TypeError, ValueError):
            continue
        if 0.0 <= confidence <= 1.0:
            return confidence
    quality = _as_record(output.get("quality"))
    for key in ("languageConfidence", "languageProbability"):
        value = quality.get(key)
        if value is None:
            continue
        try:
            confidence = float(value)
        except (TypeError, ValueError):
            continue
        if 0.0 <= confidence <= 1.0:
            return confidence
    return None


def merge_close_cues(
    items: list[dict[str, Any]], *, threshold_seconds: float, max_cue_seconds: float = 0.0
) -> tuple[list[dict[str, Any]], int]:
    """Join cues separated by less than ``threshold_seconds``. Returns ``(cues, merged)``.

    Operates on the already-clamped OTIO shape, so the times read here are the ones that will
    be published. Text is joined with a single space: the cues are consecutive fragments of
    one clause, and the model does not put trailing whitespace on either side.

    A threshold of zero or less disables merging entirely rather than merging everything that
    abuts, because zero should mean "do not do this" and not "do it maximally".

    **The input is SORTED BY TIME first, and that is load-bearing.** The windowed fan-out folds
    per-window cue lists by window order, and adjacent windows overlap: measured on a real
    programme, window 22's first cue started 1.0 s BEFORE window 21's last cue ended. A gap
    test and a running end are both meaningless on an out-of-order list, and the aligner
    downstream sorts its own input — time order is the contract, so it is established here
    rather than assumed.

    **The merged range grows to the LATEST end seen, never to the last one seen.** Storing the
    last cue's end truncates the range whenever a shorter cue is merged after a longer one,
    while keeping its text — which is not a cosmetic error: it published a cue holding 890
    characters in a 15.50 s range, the span planner passed it through as one span because it
    can only cut at cue boundaries, and the aligner refused it outright ("774 frames cannot
    hold 877 target tokens"), failing the whole run. Sorted input makes that rarer; using the
    max makes it impossible.

    ``max_cue_seconds`` BOUNDS THE RESULT, and it is not optional tidiness. The merge is
    transitive: each join extends the open cue, so the next cue is compared against the new
    end and can join too. Continuous speech has no pauses of 0.2 s to stop it. Measured on a
    real broadcast programme: the merge chained whole minutes into single cues (132 s, 106 s,
    88 s) — and the aligner's span planner can only cut at CUE boundaries, so a cue longer
    than the alignment image's 120 s per-pass ceiling is unsplittable and the run dies at
    ``wait_align`` with "aligning 132.0s in one pass exceeds the 120s this function can
    encode". The cap closes a cue rather than growing it past the bound; the intent (gluing
    the breath-pause fragments of one clause) needs seconds, not minutes, so nothing is lost.
    Zero or less means unbounded, preserving the old behaviour for a caller that wants it.
    """
    if threshold_seconds <= 0 or len(items) < 2:
        return items, 0

    def _start_of(cue: dict[str, Any]) -> float:
        bounds = cues.range_bounds(cue.get("timeRange"))
        return bounds[0] if bounds else 0.0

    # Stable sort: cues that genuinely share a start keep the order the fold gave them.
    items = sorted(items, key=_start_of)

    merged: list[dict[str, Any]] = [dict(items[0])]
    joins = 0
    for cue in items[1:]:
        previous = merged[-1]
        previous_bounds = cues.range_bounds(previous.get("timeRange"))
        current_bounds = cues.range_bounds(cue.get("timeRange"))
        if previous_bounds is None or current_bounds is None:
            merged.append(dict(cue))
            continue
        # range_bounds returns (start_s, end_s, start_rate, duration_rate) — the last two are
        # RATES, not times. Taking the fourth as the end reads 1.0 for every cue at rate 1,
        # which inflates every gap and silently merges nothing.
        previous_start, previous_end, _, _ = previous_bounds
        current_start, current_end, _, _ = current_bounds
        if current_start - previous_end >= threshold_seconds:
            merged.append(dict(cue))
            continue
        # The end after this join: the LATEST end either cue reaches. A cue wholly inside the
        # open one (which overlapping windows produce) must not pull the end backwards.
        joined_end = max(previous_end, current_end)
        # Would this join push the open cue past the bound? Then close it and start a new one.
        # Checked BEFORE joining: a cue that is already over the bound on its own (a single
        # model cue longer than the cap) is left alone rather than being made worse.
        if max_cue_seconds > 0 and (joined_end - previous_start) > max_cue_seconds:
            merged.append(dict(cue))
            continue

        previous_text = str(_as_record(previous.get("payload")).get("label") or "").strip()
        current_text = str(_as_record(cue.get("payload")).get("label") or "").strip()
        joined = " ".join(part for part in (previous_text, current_text) if part)
        previous["timeRange"] = {
            "start_time": {"value": round(previous_start, 6), "rate": 1.0},
            "duration": {
                "value": round(max(0.0, joined_end - previous_start), 6),
                "rate": 1.0,
            },
        }
        payload = dict(_as_record(previous.get("payload")))
        payload["label"] = joined
        previous["payload"] = payload
        joins += 1
    return merged, joins


def fold_map_manifest(
    ctx: NodeContext, data: dict[str, Any], manifest_uri: str
) -> tuple[dict[str, Any], int, int, int]:
    """Combine a Map's per-window chunk outputs into ONE ``result.output`` block.

    Returns ``(output, folded_chunks, failed_chunks, region_count)``.

    ``map-items``' own ``concat`` reduce cannot be used for this: it reads ``results`` or
    ``items`` off the chunk output ENVELOPE, and the middleware writes
    ``{data, source_instance_id, source_handle, artifacts}`` — so a concat over node outputs
    combines nothing. Folding the manifest is the idiom that DOES work and is what
    ``identity-apply``, ``separation-collect`` and ``face-track`` all do.

    Chunks are read in index order, which is window order, which is ascending time. The cues
    are then sorted by their own start anyway, because padded windows are left overlapping on
    purpose (``plan_windows``) and a later window's first cue can legitimately precede an
    earlier window's last. The sort key carries the chunk index as a tie-break so the order is
    TOTAL and two identical runs cannot produce different transcripts.

    No offset arithmetic, deliberately. The ASR is handed the full derivative plus ``regions``
    and returns cues in ASSET time, so a window's cues are already absolute and folding is a
    concatenation. Adding an offset here would double-apply it — invisibly, because the cues
    would still look like plausible cues.

    A FAILED chunk is counted and reported, never silently omitted. Under
    ``failure_policy.mode: tolerate`` map-items lets a run continue past a failed iteration,
    and that iteration's window is a hole in the middle of the transcript. The count is
    returned so the caller can put it in the output where a consumer will see it; hiding it
    would make a partial transcript indistinguishable from a complete one.
    """
    manifest = ctx.s3.get_json(manifest_uri)
    chunks = manifest.get("chunks") if isinstance(manifest, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise NodeContractError(
            f"map manifest {manifest_uri} lists no chunks. The windowed fan-out produced "
            "nothing, which is a broken wire rather than an asset with no speech — a "
            "genuinely silent asset yields no planned windows and map-items reports "
            "`empty: true` instead."
        )

    collected: list[tuple[float, int, dict[str, Any]]] = []
    languages: list[str] = []
    confidences: list[float] = []
    folded = 0
    failed = 0
    regions_seen = 0

    for chunk in sorted(chunks, key=lambda entry: int(entry.get("index") or 0)):
        index = int(chunk.get("index") or 0)
        output_uri = str(chunk.get("output_uri") or "")
        if not output_uri:
            raise NodeContractError(
                f"map manifest {manifest_uri} chunk {index} names no output document; that "
                "window's transcript would be silently dropped."
            )
        try:
            document = ctx.s3.get_json(output_uri)
        except Exception:
            # The chunk failed before writing an output; map-items already applied the
            # failure policy and let the run continue, so this is a known hole.
            failed += 1
            continue

        payload = document.get("data") if isinstance(document, dict) else None
        if not isinstance(payload, dict):
            raise NodeContractError(
                f"map chunk output {output_uri} carries no 'data' envelope; a node output "
                "document always has one, so this is not a transcript that can be folded."
            )
        block = payload.get("asr_output")
        if not isinstance(block, dict):
            raise NodeContractError(
                f"map chunk output {output_uri} carries no 'asr_output' block (data keys: "
                f"{sorted(payload)}). The Map's processor must be transcribe-window, which "
                "emits it; a different processor cannot produce a transcript here."
            )

        segments = block.get("segments")
        for segment in segments if isinstance(segments, list) else []:
            collected.append((_cue_start(segment), index, segment))
        language = block.get("language")
        if language:
            languages.append(str(language))
        confidence = block.get("languageConfidence")
        if confidence is None:
            confidence = block.get("language_confidence")
        if confidence is not None:
            with contextlib.suppress(TypeError, ValueError):
                confidences.append(float(confidence))
        # Each window's own region count, summed. `region_count` cannot come from config
        # on this path — map-items' output has no such field and a template reference cannot
        # add up N chunks — and reporting 0 for a fanned-out asset is exactly the kind of
        # quietly-wrong metric that made the lyrics collect report `region_count: 0` on every
        # diarization run.
        window_regions = payload.get("region_count")
        if isinstance(window_regions, int):
            regions_seen += window_regions
        folded += 1

    # Trust the finalize count over the probe when it is higher: map-items lists a failed
    # chunk's failure_uri and may have already established it produced nothing.
    reported_failures = data.get("failed_chunk_count")
    if isinstance(reported_failures, int) and reported_failures > failed:
        failed = reported_failures

    collected.sort(key=lambda entry: (entry[0], entry[1]))
    return (
        {
            "segments": [segment for _, _, segment in collected],
            # First language, and the LOWEST confidence rather than the mean: the weakest
            # window is what a consumer deciding whether to trust the language should see,
            # and a mean would let one confident window mask a doubtful one.
            "language": languages[0] if languages else None,
            "languageConfidence": min(confidences) if confidences else None,
        },
        folded,
        failed,
        regions_seen,
    )


def _cue_start(segment: Any) -> float:
    """A cue's start in seconds, for ordering only.

    Defers to ``cues.range_bounds``, which knows the ASR's OTIO shape — ``startTime`` is
    ``{value, rate}`` and NOT a number — and handles both the camelCase wire form and the
    snake_case segment-plane form. An unreadable cue sorts first rather than raising: one
    malformed cue must not lose a whole window, and the chunk-index tie-break keeps the
    result deterministic either way.
    """
    if not isinstance(segment, dict):
        return 0.0
    bounds = cues.range_bounds(segment.get("timeRange") or segment.get("time_range") or {})
    return bounds[0] if bounds is not None else 0.0


def _empty_output(
    *,
    asset_id: str,
    model_id: str,
    duration_seconds: float | None,
    reason: str,
    region_count: int,
) -> NodeOutput:
    """The nothing-transcribed answer, total so a consumer cannot KeyError only here."""
    return NodeOutput(
        data={
            "text": "",
            "language": None,
            "language_confidence": None,
            "segments": [],
            "segment_count": 0,
            "character_count": 0,
            "asset_id": asset_id,
            "model_id": model_id,
            "duration_seconds": duration_seconds,
            "region_count": region_count,
            "clamped_count": 0,
            "dropped_count": 0,
            "merged_count": 0,
            "folded_window_count": 0,
            "failed_window_count": 0,
            "quality": None,
            # Total with the success path: a consumer reading these on the skip path must get
            # "no words" rather than a KeyError, which is the whole point of that invariant.
            "asr_words_artifact": None,
            "asr_word_count": 0,
            "skipped": True,
            "skipped_reason": reason,
            "status": "skipped",
        }
    )


def collect_asr_words(raw_segments: list[Any]) -> list[dict[str, Any]]:
    """Flatten the model's per-word probabilities into transcript order.

    The ASR reports ``words: [{word, probability}]`` per segment and NO per-word timings —
    Whisper word timings need cross-attention DTW, which this port does not implement and
    which is the whole reason the wav2vec2 aligner is in the pipeline. So this carries the
    CONFIDENCE forward and leaves timing to the aligner. That differs from m2cv6, which has
    faster-whisper's DTW timings and re-times only the words it scored below 0.8; the
    published probability is the same quantity in both.

    Segment order is transcript order, and word order within a segment is the order the
    decoder emitted them, so the flattened list lines up with the transcript the aligner is
    given. A segment with no ``words`` contributes nothing rather than a placeholder: a
    positional join would then be silently wrong for every word after it, and
    :func:`align_words.join_asr_probabilities` walks by text precisely so it can survive that.
    """
    out: list[dict[str, Any]] = []
    for segment in raw_segments:
        if not isinstance(segment, dict):
            continue
        words = segment.get("words")
        if segment.get("wordProbabilities") == "unavailable" and not words:
            # The decoder produced no score for these words (an empty word alignment), and
            # the Models Service publishes such words without them. They are written as
            # `unmeasured` so the join still lines them up and the coverage check knows
            # there was nothing to join, instead of counting them as a lost join.
            out.extend(
                {"word": token, "unmeasured": True}
                for token in str(segment.get("text") or "").split()
            )
            continue
        if not isinstance(words, list):
            continue
        for entry in words:
            if not isinstance(entry, dict):
                continue
            token = str(entry.get("word") or "").strip()
            if not token:
                continue
            row: dict[str, Any] = {"word": token}
            probability = entry.get("probability")
            if isinstance(probability, (int, float)) and not isinstance(probability, bool):
                value = float(probability)
                if 0.0 <= value <= 1.0:
                    row["probability"] = value
            out.append(row)
    return out


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Read the finished job and emit the speech transcript."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    asset_id = str(config.get("assetId") or "").strip() or data.get("asset_id") or ""
    submitted_language = data.get("language")
    translate = bool(data.get("translate", False))
    model = str(data.get("model") or "speech-transcribe-default")
    fail_on_empty = bool(config.get("failOnEmpty", False))

    # Config first for both of these. `wait-for-async-job` does not forward the submit node's
    # data — its output is `job_handle`, `output_paths`, `terminal_status` and friends — so a
    # value "carried across the wait" never arrives. That is why the lyrics collect reported
    # `region_count: 0` on every diarization run: it read a key the wait had dropped. Reading
    # it from a template ref to the submit node's output is the only way it survives.
    region_count = 0
    for candidate in (config.get("regionCount"), data.get("region_count")):
        if candidate in (None, ""):
            continue
        try:
            region_count = int(candidate)
        except (TypeError, ValueError):
            continue
        else:
            break

    duration_seconds: float | None = None
    for candidate in (config.get("durationSeconds"), data.get("duration_seconds")):
        if candidate in (None, ""):
            continue
        try:
            duration_seconds = float(candidate)
        except (TypeError, ValueError):
            continue
        else:
            break

    merge_threshold = DEFAULT_MERGE_GAP_THRESHOLD_SECONDS
    configured_threshold = config.get("mergeGapThresholdSeconds")
    if configured_threshold not in (None, ""):
        try:
            merge_threshold = float(configured_threshold)
        except (TypeError, ValueError):
            merge_threshold = DEFAULT_MERGE_GAP_THRESHOLD_SECONDS

    max_merged_cue = DEFAULT_MAX_MERGED_CUE_SECONDS
    configured_max_cue = config.get("maxMergedCueSeconds")
    if configured_max_cue not in (None, ""):
        try:
            max_merged_cue = float(configured_max_cue)
        except (TypeError, ValueError):
            max_merged_cue = DEFAULT_MAX_MERGED_CUE_SECONDS

    # The submit node self-skipped, so there is no job. Not an error: an asset with no speech
    # legitimately reaches here with nothing behind it.
    if data.get("skipped") is True and not resolve_job_id(data):
        reason = str(data.get("skipped_reason") or "upstream_skipped")
        log.info(
            JOURNAL_EMPTY,
            extra={
                "journal_event": JOURNAL_EMPTY,
                "asset_id": asset_id,
                "detail": f"Upstream skipped ({reason}); there is no job to collect.",
                "correlation_id": ctx.correlation_id,
            },
        )
        return _empty_output(
            asset_id=asset_id,
            model_id=model,
            duration_seconds=duration_seconds,
            reason=reason,
            region_count=region_count,
        )

    # A windowed fan-out has already done the model work. Three shapes reach here, and
    # everything BELOW this point is the same code for all of them — the clamping, the merge
    # threshold, the text join, the quality block and the transcript summary are measured
    # behaviour, and a long asset that skipped them would produce a transcript subtly unlike
    # a short one while reporting success. So each shape's only job is to produce `output`:
    #
    #   1. `job_id`      — one whole-asset job. The original path.
    #   2. `asr_output`   — `transcribe-window` handled every window in one invocation and
    #                       hands over the merged block directly.
    #   3. `manifest_uri` — `map-items` fanned `transcribe-window` out one window per
    #                       iteration; each chunk output holds that window's `asr_output`.
    #                       This is the shape with no length ceiling, because each iteration
    #                       is its own Lambda with its own timeout rather than N windows
    #                       sharing one.
    manifest_uri = str(data.get("manifest_uri") or "").strip()
    inline_output = data.get("asr_output")
    if isinstance(inline_output, dict):
        job_id = None
        job: dict[str, Any] = {}
        result: dict[str, Any] = {}
        output = _as_record(inline_output)
        folded_chunks = 0
        failed_chunks = 0
    elif manifest_uri:
        if data.get("empty") is True:
            # A zero-item Map: the planner produced no windows, which means the segmenter
            # found no speech. Not an error, and the same answer the submit node's own skip
            # produces — but it must NOT fall through to the fold, which would raise on a
            # manifest listing no chunks.
            log.info(
                JOURNAL_EMPTY,
                extra={
                    "journal_event": JOURNAL_EMPTY,
                    "asset_id": asset_id,
                    "detail": "The windowed fan-out had no items; there is no speech.",
                    "correlation_id": ctx.correlation_id,
                },
            )
            return _empty_output(
                asset_id=asset_id,
                model_id=model,
                duration_seconds=duration_seconds,
                reason="no_windows_planned",
                region_count=region_count,
            )
        job_id = None
        job = {}
        result = {}
        output, folded_chunks, failed_chunks, folded_regions = fold_map_manifest(
            ctx, data, manifest_uri
        )
        # Only when nothing more specific was supplied. An explicit `regionCount` config
        # reference still wins, so an author who wires one is not overridden.
        if not region_count and folded_regions:
            region_count = folded_regions
        log.info(
            JOURNAL_FOLDED,
            extra={
                "journal_event": JOURNAL_FOLDED,
                "asset_id": asset_id,
                "manifest_uri": manifest_uri,
                "folded_chunks": folded_chunks,
                "failed_chunks": failed_chunks,
                "raw_segment_count": len(output.get("segments") or []),
                "correlation_id": ctx.correlation_id,
            },
        )
    else:
        folded_chunks = 0
        failed_chunks = 0
        job_id = resolve_job_id(data)
        if job_id is None:
            raise NodeContractError(
                "no job_id in the upstream output. Expected the submit node's flat "
                "`job_id`, a `job_handle.job_id`, or `completion_result.job_id` — or, on "
                "the windowed path, `asr_output` from transcribe-window (keys present: "
                f"{sorted(data)}). Without one there is no result to collect."
            )
        if ctx.models is None:
            raise RuntimeError(
                "ctx.models is not configured; cannot reach the Models Service "
                "(MODELS_SERVICE_URL missing?)."
            )

        job = ctx.models.get_job(job_id)
        status = job.get("status")
        if status != "succeeded":
            raise RuntimeError(
                f"job {job_id} is {status!r}, not 'succeeded': "
                f"{job.get('error') or job.get('result')}"
            )

        result = _as_record(job.get("result"))
        output = _as_record(result.get("output"))
    detected_language = output.get("language") or submitted_language
    language_confidence = resolve_language_confidence(output)
    raw_segments = output.get("segments")
    raw_segments = raw_segments if isinstance(raw_segments, list) else []
    quality = output.get("quality") if isinstance(output.get("quality"), dict) else None
    provider = _as_record(result.get("provider")) or _as_record(job.get("provider"))
    model_id = str(
        provider.get("providerModelId")
        or provider.get("modelId")
        or job.get("providerModelId")
        or model
    )

    # No `offset_seconds`: the ASR crops per region and returns cues in asset time already.
    items, clamped, dropped = cues.clamp_segments(
        raw_segments,
        duration_seconds,
        language=detected_language,
        translated=translate,
    )
    items, merged_count = merge_close_cues(
        items, threshold_seconds=merge_threshold, max_cue_seconds=max_merged_cue
    )
    text = " ".join(
        str(_as_record(item.get("payload")).get("label") or "").strip() for item in items
    ).strip()

    # THE ASR'S OWN PER-WORD PROBABILITIES, kept before the cue conversion throws them away.
    #
    # `cues.clamp_segments` builds each cue's payload from {label, speaker, confidence,
    # language} and never copies `words`, which is correct for a cue: those payloads become
    # the asset's segment metadata and search-index rows, and 4600 word/probability pairs do
    # not belong there. But it is also the point where the only per-word confidence in the
    # pipeline was being lost.
    #
    # It matters because `align-words` publishes the wav2vec2 aligner's CTC posterior under
    # the same field name, and the two are different quantities: measured on IRWD_202 the
    # document's median word probability was 0.2130 where the ASR reported 0.9785 and m2cv6
    # reported 0.9930. m2cv6 publishes WHISPER's probability (`transcribe.py`:
    # `round(w.probability, 3)`) and averages it into each sentence's confidence, which is
    # why its sentence confidence sits at 0.9450 and ours sat at 0.2045.
    #
    # Written to S3 rather than carried inline for the reason `align-words` records about its
    # own rows: one entry per spoken word overflows a 256 KB Step Functions payload on a
    # long asset.
    asr_words = collect_asr_words(raw_segments)
    asr_words_reference = (
        write_artifact(
            ctx.s3.client,
            bucket=ctx.data_bucket,
            tenant_id=ctx.tenant_id,
            run_id=ctx.node_run_id,
            stage=ASR_WORDS_ARTIFACT_STAGE,
            items=asr_words,
            producer={
                "node_id": ctx.node_id,
                "version": ctx.version,
                "model_id": model_id,
            },
        )
        if asr_words
        else None
    )

    if not items:
        if fail_on_empty:
            raise RuntimeError(
                "the model returned no usable cues and failOnEmpty is set "
                f"(raw segments: {len(raw_segments)}, dropped: {dropped})."
            )
        log.warning(
            JOURNAL_EMPTY,
            extra={
                "journal_event": JOURNAL_EMPTY,
                "asset_id": asset_id,
                "model_id": model_id,
                "job_id": job_id,
                "raw_segment_count": len(raw_segments),
                "dropped_count": dropped,
                "detail": (
                    "No usable speech cues. Unlike the lyrics path this is NOT an ordinary "
                    "outcome — the segmenter said there was speech here, so an empty "
                    "transcript means the decoder disagreed with the VAD."
                ),
                "correlation_id": ctx.correlation_id,
            },
        )
        return _empty_output(
            asset_id=asset_id,
            model_id=model_id,
            duration_seconds=duration_seconds,
            reason="no_speech_transcribed",
            region_count=region_count,
        )

    reported_duration = duration_seconds
    duration_source = "submitted" if duration_seconds is not None else "transcript"
    if reported_duration is None:
        reported_duration = cues.transcript_extent_seconds(items)

    if quality and quality.get("probableLoop"):
        # Acted on differently from the lyrics path, where repetition is often the real
        # lyric. Repeated speech is not normal, so this is a warning about the transcript
        # rather than a note about the genre.
        log.warning(
            "SPEECH_PROBABLE_LOOP",
            extra={
                "journal_event": "SPEECH_PROBABLE_LOOP",
                "asset_id": asset_id,
                "job_id": job_id,
                "compression_ratio": quality.get("compressionRatio"),
                "detail": (
                    "The transcript is repetitive enough to look like a decode loop. On "
                    "speech this usually means a decode window held little speech — see the "
                    "ASR image's batching, which fills the encoder window to prevent it."
                ),
                "correlation_id": ctx.correlation_id,
            },
        )

    log.info(
        JOURNAL_TRANSCRIBED,
        extra={
            "journal_event": JOURNAL_TRANSCRIBED,
            "job_id": job_id,
            "model_id": model_id,
            "asset_id": asset_id,
            "cue_count": len(items),
            "character_count": len(text),
            "region_count": region_count,
            "language": detected_language,
            "language_confidence": language_confidence,
            "clamped_count": clamped,
            "dropped_count": dropped,
            "merged_count": merged_count,
            "duration_source": duration_source,
            "quality_score": (quality or {}).get("score"),
            "tenant_id": ctx.tenant_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            "text": text,
            "language": detected_language,
            "language_confidence": language_confidence,
            "segments": items,
            "segment_count": len(items),
            "character_count": len(text),
            "asset_id": asset_id,
            "model_id": model_id,
            "duration_seconds": reported_duration,
            "region_count": region_count,
            "clamped_count": clamped,
            "dropped_count": dropped,
            "merged_count": merged_count,
            # Present only on the windowed-Map path, and present even when zero. A failed
            # chunk under `failure_policy.mode: tolerate` is a HOLE in the middle of the
            # transcript, and the difference between a complete transcript and one missing a
            # window is not visible in the text — so it is reported here rather than left for
            # someone to infer from a cue count.
            "folded_window_count": folded_chunks,
            "failed_window_count": failed_chunks,
            "quality": quality,
            # An S3 reference to `[{word, probability}]` in transcript order — Whisper's own
            # per-word confidence, for `align-words` to join onto the rows the aligner times.
            # None when the model reported no words, so a consumer can tell "this ASR does not
            # report word confidence" from "it reported zero confidence".
            "asr_words_artifact": (
                asr_words_reference.to_payload() if asr_words_reference else None
            ),
            "asr_word_count": len(asr_words),
            "skipped": False,
            "skipped_reason": None,
            "status": "completed",
            "transcript_summary": cues.transcript_summary(
                status="completed",
                language=detected_language,
                model_id=model_id,
                cue_count=len(items),
                character_count=len(text),
                duration_seconds=reported_duration,
                clamped_count=clamped,
                dropped_count=dropped,
                quality=quality,
            ),
        }
    )
