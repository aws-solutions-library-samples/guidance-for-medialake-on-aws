"""Transcribe an asset window by window, one Models job per window, all of them at once.

``plan-time-windows`` → this → ``align-words`` / ``split-sentences``.

It replaces the whole-asset ``transcribe-speech-submit`` → ``wait-for-async-job`` →
``transcribe-speech`` chain for assets that chain cannot handle: one Models job is one model
invocation on a Lambda pinned at 900 s, and at this deployment's measured real-time factor of
1.121 that decodes about 800 s of speech, so an asset of 13 minutes or more cannot be
transcribed in one pass at all.

Two phases, and the order is what makes it work: queue EVERY window's job, then wait on all
of them under one budget. The jobs decode concurrently in separate model Lambdas, so the wall
cost is the slowest window rather than the sum — waiting per window would serialise four
~400 s decodes into 1600 s against this node's 870 s ceiling.

It reads its windows from ``items``, which is both ``plan-time-windows``' output key and the
key inside a ``map-items`` chunk, so the same implementation serves a direct edge and a Map
processor slot with no configuration between them. The direct edge is the one to use; see
``resolve_windows`` for why the Map route buys nothing here today.

See ``decode.py`` for the rest of the reasoning: why the fan-out belongs in the pipeline
rather than inside a Models job, why this polls instead of parking on a task token, and why
there is no offset arithmetic anywhere in it.

"""

from __future__ import annotations

import logging
import os
import sys
import time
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

from decode import (  # noqa: E402
    DEFAULT_MAX_WAIT_SECONDS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DecodeError,
    JobFailed,
    await_jobs,
    concat_segments,
    content_seconds,
    is_transient_failure,
    max_content_seconds,
    window_regions,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from windows import (  # noqa: E402
    DEFAULT_MERGE_GAP_SECONDS,
    DEFAULT_MIN_WINDOW_SECONDS,
    DEFAULT_PAD_SECONDS,
    RegionError,
    coerce_regions,
    plan_windows,
)

__all__ = ["handler", "resolve_audio", "resolve_windows", "submit_one_window"]

logger = logging.getLogger(__name__)

JOURNAL_SUBMITTED = "WINDOW_TRANSCRIBE_SUBMITTED"
JOURNAL_COMPLETED = "WINDOW_TRANSCRIBE_COMPLETED"
JOURNAL_RETRIED = "WINDOW_TRANSCRIBE_RETRIED"

#: How many times a window whose job failed for an INFRASTRUCTURE reason is resubmitted.
#:
#: One is enough for the fault this exists for: the signature skew is per-container, and 7-8 of
#: 11-13 windows succeed in the same run, so a resubmission almost always lands on a healthy
#: container. More attempts would mostly buy patience for faults that are not transient.
DEFAULT_TRANSIENT_RETRIES = 1

#: Same Models Service alias the whole-asset path uses, so re-pinning the model stays a
#: catalog change and the two paths cannot drift onto different models.
DEFAULT_MODEL = "speech-transcribe-default"

#: m2cv6's own 1..5 bound on ``asr_cfg.beam_size``. Restated so a pipeline author is refused
#: here rather than after a cold start; pinned against the image by
#: ``extensions/nodes/tests/test_beam_size_bounds_agree.py``.
MAX_BEAM_SIZE = 5


def resolve_audio(config: dict[str, Any]) -> tuple[str, str | None]:
    """The 16 kHz mono derivative to decode, from config only.

    Config only, deliberately. A Map iteration's primary input is its CHUNK — a list of
    planned windows — and carries no audio, so there is nothing to fall back to. Reading a
    stale key out of the chunk would be worse than failing: it would decode the wrong asset
    and report success.
    """
    configured = str(config.get("audioS3Uri") or "").strip()
    if not configured:
        raise NodeContractError(
            "audioS3Uri is required. A Map iteration's input is its chunk of planned "
            "windows and carries no audio, so point audioS3Uri at audio-normalize's "
            "asr_derivative (e.g. {{nodes.audio_normalize.output.asr_derivative.uri}})."
        )
    if "{{" in configured:
        raise NodeContractError(
            f"unresolved variable in audioS3Uri {configured!r} — the referenced upstream "
            "output was not present."
        )
    if not configured.startswith("s3://"):
        raise NodeContractError(f"audioS3Uri must be an s3:// URI, got {configured!r}")
    return configured, (str(config.get("audioUrl") or "").strip() or None)


def resolve_windows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The planned windows to decode, read from ``items``.

    ``items`` on purpose, because it is the ONE key that serves both wirings with no
    configuration between them:

    * wired straight after ``plan-time-windows``, ``inputs.data`` IS that node's output and
      ``items`` is its list of windows;
    * wired as a ``map-items`` processor, ``inputs.data`` is the chunk document
      ``{items, chunk_key, chunk_id, chunk_index, item_range, map_run_id}`` and ``items`` is
      that chunk's slice of the same list.

    The direct wiring is the one to reach for. A Map buys per-item retry and isolation, and
    neither is currently reachable for this node: ``map-items``' ``concat`` reduce reads
    ``results``/``items`` off the chunk output ENVELOPE, which the middleware never writes
    (it writes ``{data, source_instance_id, source_handle, artifacts}``), so a concat over
    node outputs combines nothing. Handling every window here needs none of that machinery
    and costs the same wall time, because the jobs are concurrent either way.

    An empty or missing ``items`` is REFUSED rather than treated as "nothing to do".
    Returning an empty transcript would be indistinguishable from an asset with no speech,
    and every stage downstream would report success on a silent hole.
    """
    raw = data.get("items")
    if raw is None:
        raise NodeContractError(
            "no 'items' to transcribe. This node reads its windows from plan-time-windows' "
            f"'items' output (keys present: {sorted(data)}). Wire it downstream of that "
            "node, or as the processor of a Map whose items_path is 'items'."
        )
    if not isinstance(raw, list) or not raw:
        raise NodeContractError(
            f"'items' is {raw!r}; expected a non-empty list of planned windows. An empty "
            "list would transcribe nothing and report success, which is indistinguishable "
            "from an asset with no speech — so it is refused. A genuinely silent asset "
            "produces no speech regions, and the planner emits no windows for it, which is "
            "a condition for the pipeline to branch on rather than for this node to invent."
        )
    return list(raw)


def _beam_size(config: dict[str, Any]) -> int | None:
    configured = config.get("beamSize")
    if configured in (None, ""):
        return None
    try:
        beam = int(configured)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"beamSize must be an integer: {exc}") from exc
    if not 1 <= beam <= MAX_BEAM_SIZE:
        raise NodeContractError(
            f"beamSize must be between 1 and {MAX_BEAM_SIZE} (got {beam}). Each beam is a "
            "forward pass per token, so a wide beam multiplies this window's decode and "
            "brings it back against the wall this node exists to stay under."
        )
    return beam


def _float_config(config: dict[str, Any], key: str, default: float) -> float:
    value = config.get(key)
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"{key} must be a number: {exc}") from exc


def submit_one_window(
    ctx: NodeContext,
    window: dict[str, Any],
    *,
    audio_s3_uri: str,
    audio_url: str | None,
    config: dict[str, Any],
    log: Any,
) -> dict[str, Any]:
    """Check one window against the budget and QUEUE its job. Does not wait.

    Submitting is separated from waiting on purpose, and it is the difference between this
    node working and not: every window is queued first so the jobs decode CONCURRENTLY in
    separate model Lambdas, and the caller then waits on all of them under one budget. Doing
    both per window would serialise the decodes — four windows at ~400 s each is 1600 s
    against an 870 s ceiling.
    """
    regions = window_regions(window)
    content = content_seconds(regions)
    # The beam is resolved BEFORE the budget check, because the budget depends on it: beam
    # search runs a decoder pass per beam per token, so a width of 2 halves what one
    # invocation can finish. Checking against the beam-1 figure would have let a beam-2
    # request through to the very timeout this refusal exists to replace.
    beam = _beam_size(config)
    wall_clock_max = _float_config(config, "maxContentSeconds", max_content_seconds(beam))
    # The model's own INPUT-LENGTH ceiling, which is a different wall from the wall-clock one
    # above and for this deployment's ASR is the lower of the two (300 s against 350 s at beam
    # 2). `onnx-asr` enforces it and refuses with its own number, so leaving this unset is safe
    # — it just means the refusal happens image-side after the job is submitted. Setting it
    # moves the refusal here, where the message can name both walls and the operator learns
    # which one bound before a job is spent. Not defaulted: the value is per model and CDK owns
    # it, so a constant here would drift from the registry.
    model_max = _float_config(config, "modelMaxInputSeconds", 0.0)
    model_binds = 0.0 < model_max <= wall_clock_max
    max_content = model_max if model_binds else wall_clock_max
    if content > max_content:
        if model_binds:
            why = (
                f"the ceiling is {max_content:.0f}s, set by the model's own "
                f"AUDIO_MAX_INPUT_SECONDS — lower than the {wall_clock_max:.0f}s this "
                f"Lambda could decode at beam width {beam or 1}"
            )
        else:
            why = f"the ceiling is {max_content:.0f}s at beam width {beam or 1}"
        raise NodeContractError(
            f"window {window.get('index')} contains {content:.1f}s of speech; {why}. "
            "One model invocation is one Lambda at 900s and this deployment's ASR runs at a "
            "real-time factor of ~1.121 per beam, so a window past whichever ceiling binds is "
            "refused rather than decoded. Lower plan-time-windows' windowSeconds, narrow the "
            "beam, or enable splitOversized if a single region is the cause."
        )

    try:
        decode_windows = plan_windows(
            coerce_regions(regions),
            merge_gap_ms=int(
                _float_config(config, "mergeGapSeconds", DEFAULT_MERGE_GAP_SECONDS) * 1000
            ),
            min_window_ms=int(
                _float_config(config, "minWindowSeconds", DEFAULT_MIN_WINDOW_SECONDS) * 1000
            ),
            pad_ms=int(_float_config(config, "padSeconds", DEFAULT_PAD_SECONDS) * 1000),
        )
    except RegionError as exc:
        raise NodeContractError(str(exc)) from exc

    if not decode_windows:
        raise NodeContractError(
            f"window {window.get('index')} widened to no decode windows from "
            f"{len(regions)} region(s); nothing would be transcribed."
        )

    if ctx.models is None:
        raise RuntimeError(
            "ctx.models is not configured; cannot reach the Models Service "
            "(MODELS_SERVICE_URL missing?)."
        )

    model = str(config.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    language = str(config.get("language") or "").strip() or None
    initial_prompt = str(config.get("initialPrompt") or "").strip() or None
    if initial_prompt and "{{" in initial_prompt:
        raise NodeContractError(
            f"unresolved variable in initialPrompt {initial_prompt!r} — a literal "
            "'{{...}}' would prime the decoder with template syntax."
        )

    response = ctx.models.transcribe(
        model,
        audio_url or audio_s3_uri,
        audio_s3_uri=audio_s3_uri,
        language=language,
        translate=bool(config.get("translate", False)),
        regions=decode_windows,
        beam_size=beam,
        initial_prompt=initial_prompt,
        async_=True,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
            "windowIndex": window.get("index"),
        },
    )
    job_id = response.get("jobId")
    if not job_id:
        raise RuntimeError(
            "the Models Service accepted the request without returning a jobId "
            f"(response keys: {sorted(response)}); there is nothing to wait for. An inline "
            "response here means `async_` did not reach the service."
        )

    log.info(
        JOURNAL_SUBMITTED,
        extra={
            "journal_event": JOURNAL_SUBMITTED,
            "job_id": job_id,
            "window_index": window.get("index"),
            "window_start": window.get("start"),
            "window_end": window.get("end"),
            "content_seconds": content,
            "region_count": len(regions),
            "decode_window_count": len(decode_windows),
            "correlation_id": ctx.correlation_id,
        },
    )

    return {
        "index": int(window.get("index") or 0),
        "start": window.get("start"),
        "end": window.get("end"),
        "content_seconds": content,
        "region_count": len(regions),
        "job_id": str(job_id),
        "requested_language": language,
        # Kept so a transient failure can resubmit THIS window without re-deriving it from
        # the chunk, which would risk the retry decoding a different span than the original.
        "regions": regions,
    }


def _decoded_output(job: dict[str, Any]) -> dict[str, Any]:
    """The ASR's own output block from a succeeded job record."""
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    output = result.get("output") if isinstance(result.get("output"), dict) else {}
    return output


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Decode every planned window and emit their cues, in asset time, as one series.

    Two phases, and the order is load-bearing: queue every window's job, THEN wait on all of
    them together. See ``decode.await_jobs`` for why waiting per window would time out on
    exactly the assets this node exists to handle.
    """
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    audio_s3_uri, audio_url = resolve_audio(config)
    try:
        planned = resolve_windows(data)
    except NodeContractError:
        raise
    except DecodeError as exc:
        raise NodeContractError(str(exc)) from exc

    # ---- queue every window
    submitted: list[dict[str, Any]] = []
    try:
        for window in planned:
            submitted.append(
                submit_one_window(
                    ctx,
                    window,
                    audio_s3_uri=audio_s3_uri,
                    audio_url=audio_url,
                    config=config,
                    log=log,
                )
            )
    except DecodeError as exc:
        raise NodeContractError(str(exc)) from exc

    # ---- wait for all of them, retrying only INFRASTRUCTURE failures
    #
    # Resubmitted inside THIS invocation on purpose. The Models client derives its
    # idempotency key from a per-invocation call index, so a second `transcribe()` here gets a
    # NEW key and therefore a NEW job — which is what a retry after a terminal failure needs.
    # A Step Functions retry of the whole iteration would present the SAME key and be handed
    # the same failed job back forever, so the obvious-looking alternative cannot work.
    attempts = int(_float_config(config, "transientRetries", DEFAULT_TRANSIENT_RETRIES)) + 1
    awaited: dict[str, dict[str, Any]] = {}
    for attempt in range(1, attempts + 1):
        try:
            awaited = await_jobs(
                [entry["job_id"] for entry in submitted],
                ctx.models.get_job,
                sleep=time.sleep,
                now=time.monotonic,
                max_wait_seconds=_float_config(config, "maxWaitSeconds", DEFAULT_MAX_WAIT_SECONDS),
                poll_interval_seconds=_float_config(
                    config, "pollIntervalSeconds", DEFAULT_POLL_INTERVAL_SECONDS
                ),
            )
            break
        except JobFailed as exc:
            failed = next((e for e in submitted if e["job_id"] == exc.job_id), None)
            if failed is None or attempt >= attempts or not is_transient_failure(exc.detail):
                raise NodeContractError(str(exc)) from exc
            log.warning(
                JOURNAL_RETRIED,
                extra={
                    "journal_event": JOURNAL_RETRIED,
                    "job_id": exc.job_id,
                    "window_index": failed["index"],
                    "attempt": attempt,
                    "of": attempts,
                    "detail": exc.detail,
                    "correlation_id": ctx.correlation_id,
                },
            )
            replacement = submit_one_window(
                ctx,
                {
                    "index": failed["index"],
                    "start": failed["start"],
                    "end": failed["end"],
                    "regions": failed["regions"],
                },
                audio_s3_uri=audio_s3_uri,
                audio_url=audio_url,
                config=config,
                log=log,
            )
            submitted[submitted.index(failed)] = replacement
        except DecodeError as exc:
            # An expired wait, or an unreadable job document. Not retried: the budget is
            # already spent, and re-waiting would only spend the next invocation's.
            raise NodeContractError(str(exc)) from exc

    decoded: list[dict[str, Any]] = []
    for entry in submitted:
        result = awaited[entry["job_id"]]
        output = _decoded_output(result["job"])
        segments = output.get("segments")
        segments = segments if isinstance(segments, list) else []
        decoded.append(
            {
                **entry,
                "segments": segments,
                "language": output.get("language") or entry["requested_language"],
                "language_confidence": output.get("languageConfidence")
                or output.get("language_confidence"),
                "waited_seconds": result["waited_seconds"],
                "polls": result["polls"],
            }
        )
        log.info(
            JOURNAL_COMPLETED,
            extra={
                "journal_event": JOURNAL_COMPLETED,
                "job_id": entry["job_id"],
                "window_index": entry["index"],
                "segment_count": len(segments),
                "waited_seconds": result["waited_seconds"],
                "polls": result["polls"],
                "content_seconds": entry["content_seconds"],
                "correlation_id": ctx.correlation_id,
            },
        )

    segments = concat_segments([(entry["index"], entry["segments"]) for entry in decoded])
    languages = [entry["language"] for entry in decoded if entry["language"]]
    confidences = [
        float(entry["language_confidence"])
        for entry in decoded
        if entry["language_confidence"] is not None
    ]

    return NodeOutput(
        data={
            # Shaped exactly like a Models job's own ``result.output`` block, because that is
            # what ``transcribe-speech`` consumes on the windowed path — so the clamping,
            # merge threshold, text join, quality block and transcript summary are the SAME
            # code for a windowed asset as for a short one. Duplicating any of that here
            # would give a long asset a transcript subtly unlike a short one.
            "asr_output": {
                "segments": segments,
                "language": languages[0] if languages else None,
                "languageConfidence": min(confidences) if confidences else None,
            },
            "segments": segments,
            "segment_count": len(segments),
            "window_count": len(decoded),
            "windows": [
                {
                    "index": entry["index"],
                    "start": entry["start"],
                    "end": entry["end"],
                    "content_seconds": entry["content_seconds"],
                    "job_id": entry["job_id"],
                    "segment_count": len(entry["segments"]),
                    "waited_seconds": entry["waited_seconds"],
                    "polls": entry["polls"],
                }
                for entry in decoded
            ],
            "audio_s3_uri": audio_s3_uri,
            # Total regions decoded across every window. `transcribe-speech` reports this as
            # `region_count`, and reads it from config rather than from its input because a
            # value can be dropped in transit — see its own note. So the windowed wiring
            # points `regionCount` at this key.
            "region_count": sum(entry["region_count"] for entry in decoded),
            "model": str((ctx.config or {}).get("model") or DEFAULT_MODEL),
            # One language per window; the whole asset has one, so the first is reported and
            # any disagreement is published rather than hidden — a window that detected a
            # different language is a real signal about the audio, not noise to average out.
            "language": languages[0] if languages else None,
            "languages_detected": sorted(set(languages)),
            # The MINIMUM, not the mean: the weakest window is what a consumer deciding
            # whether to trust the language should see, and a mean would let one confident
            # window mask a doubtful one.
            "language_confidence": min(confidences) if confidences else None,
            "content_seconds": round(sum(entry["content_seconds"] for entry in decoded), 6),
            # The wall this node actually spent waiting, which is the SLOWEST window rather
            # than the sum — published so the concurrency it depends on is observable and a
            # regression to serial waiting would be visible in the output, not just slow.
            "waited_seconds": max((entry["waited_seconds"] for entry in decoded), default=0.0),
        }
    )
