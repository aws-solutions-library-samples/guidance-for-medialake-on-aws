"""Submit ONE planned window's transcription and park the Map iteration on its completion.

``plan-time-windows`` → ``map-items`` (processor: this) → ``transcribe-window-collect`` →
``transcribe-speech`` → ``align-words`` / ``split-sentences``.

This is the submit half of ``transcribe-window@1.0.0``, which queued every window's job
and then POLLED for all of them inside one Lambda under an 870 s budget. That budget is a
clock on the wrong thing. It bounds how long a job may *queue*, not how long it takes to
decode: measured on the news bucket, 41 of 42 diarizations failed with
``1 of 1 job(s) still running after ~831s`` while the model Lambdas sat idle, because the
Models Service's async-job worker was admitting twenty jobs at a time and the rest waited in
SQS past the poller's deadline. Nothing was slow. Something was *queued*, and a Lambda was
paying for the wait.

So this node does not wait in-process at all. It is declared ``execution_pattern:
task_token``, which makes the compiler give its Map iteration the
``lambda:invoke.waitForTaskToken`` shape with the ITERATION's token. The handler submits the
window's job, writes its handle as the chunk output, registers a ``pending_jobs`` record
against the job id, and returns. The iteration then sits suspended — no Lambda, no poll, no
budget — until the Models Service's ``ModelJobCompleted`` event reaches the completion
router, which calls ``SendTaskSuccess`` on exactly this iteration's token. ``map-items``'
finalize folds that callback onto the chunk output, and ``transcribe-window-collect`` reads
the job id back off it and fetches the result.

One window per iteration, enforced. An iteration holds ONE token, so it can wait on one job;
a chunk of several windows would have to pick one to wait on and let the others race the
collector. The Map must be authored with ``chunk_size: 1``, and a bigger chunk is refused
with that instruction rather than half-handled.

What it keeps from ``transcribe-window``: the content-ceiling refusal, the region widening,
the audio-from-config rule, and the resubmit-on-infrastructure-failure — reshaped for a
retry that now arrives from Step Functions rather than from an in-process loop (see
``_submit_with_resubmit``).

"""

from __future__ import annotations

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

from decode import (  # noqa: E402
    DecodeError,
    content_seconds,
    is_transient_failure,
    max_content_seconds,
    terminal_status,
    window_regions,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
    register_job_wait,
)
from windows import (  # noqa: E402
    DEFAULT_MERGE_GAP_SECONDS,
    DEFAULT_MIN_WINDOW_SECONDS,
    DEFAULT_PAD_SECONDS,
    RegionError,
    coerce_regions,
    plan_windows,
)

__all__ = ["handler", "resolve_audio", "resolve_window", "submit_window"]

logger = logging.getLogger(__name__)

JOURNAL_SUBMITTED = "WINDOW_TRANSCRIBE_SUBMITTED"
JOURNAL_RESUBMITTED = "WINDOW_TRANSCRIBE_RESUBMITTED"
JOURNAL_PARKED = "WINDOW_TRANSCRIBE_PARKED"

#: The event source the completion router keys Models Service jobs under. Must match
#: ``transcribe-speech-submit.MODELS_EVENT_SOURCE`` and the ``pending_jobs`` SK the router
#: looks up on ``ModelJobCompleted``.
MODELS_EVENT_SOURCE = "media-lake.models"

#: Same alias the whole-asset path uses, so re-pinning the model stays a catalog change.
DEFAULT_MODEL = "speech-transcribe-default"

#: How long an iteration may stay parked before Step Functions fails it. Sized for the
#: BACKLOG, not the decode: a window decodes in minutes, but every window of every asset
#: in a bulk ingest is queued at once.
DEFAULT_TIMEOUT_SECONDS = 10800

#: How many times a job that came back ALREADY FAILED for an infrastructure reason is
#: resubmitted under a fresh idempotency key. See ``_submit_with_resubmit``.
DEFAULT_TRANSIENT_RETRIES = 1

#: m2cv6's own 1..5 bound on ``asr_cfg.beam_size``; pinned against the image by
#: ``extensions/nodes/tests/test_beam_size_bounds_agree.py``.
MAX_BEAM_SIZE = 5


def resolve_audio(config: dict[str, Any]) -> tuple[str, str | None]:
    """The 16 kHz mono derivative to decode, from config only.

    A Map iteration's input is its CHUNK — one planned window — and carries no audio, so
    there is nothing to fall back to, and a stale key read off the chunk would decode the
    wrong asset and report success.
    """
    configured = str(config.get("audioS3Uri") or "").strip()
    if not configured:
        raise NodeContractError(
            "audioS3Uri is required. A Map iteration's input is its planned window and "
            "carries no audio, so point audioS3Uri at audio-normalize's asr_derivative "
            "(e.g. {{nodes.audio_normalize.output.asr_derivative.uri}})."
        )
    if "{{" in configured:
        raise NodeContractError(
            f"unresolved variable in audioS3Uri {configured!r} — the referenced upstream "
            "output was not present."
        )
    if not configured.startswith("s3://"):
        raise NodeContractError(f"audioS3Uri must be an s3:// URI, got {configured!r}")
    return configured, (str(config.get("audioUrl") or "").strip() or None)


def resolve_window(data: dict[str, Any]) -> dict[str, Any]:
    """The ONE planned window this iteration decodes, from the chunk's ``items``.

    Exactly one, because the iteration holds exactly one task token. ``map-items`` with
    ``chunk_size: 1`` produces that; anything else is a wiring fault and is refused with the
    fix named, rather than waiting on the first window and letting the rest race the
    collector.
    """
    raw = data.get("items")
    if raw is None:
        raise NodeContractError(
            "no 'items' to transcribe. This node runs as a map-items processor over "
            f"plan-time-windows' 'items' (keys present: {sorted(data)})."
        )
    if not isinstance(raw, list) or not raw:
        raise NodeContractError(
            f"'items' is {raw!r}; expected a list holding exactly one planned window. An "
            "empty chunk would wait on nothing and report success, which is indistinguishable "
            "from an asset with no speech — so it is refused."
        )
    if len(raw) != 1:
        raise NodeContractError(
            f"this chunk carries {len(raw)} windows but an iteration can park on exactly ONE "
            "job. Author the Map with chunking.strategy 'size' and chunk_size 1 so each "
            "window gets its own iteration and its own task token."
        )
    window = raw[0]
    if not isinstance(window, dict):
        raise NodeContractError(f"planned window must be an object, got {type(window).__name__}")
    return window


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
            "forward pass per token, so a wide beam multiplies this window's decode."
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


def _check_budget_and_widen(
    window: dict[str, Any], config: dict[str, Any]
) -> tuple[list[dict[str, float]], float, list[dict[str, Any]], int | None]:
    """Refuse a window past the decode ceiling; widen its regions into decode spans.

    Returns ``(regions, content_seconds, decode_windows, beam)``. Identical in policy to
    ``transcribe-window``: the beam is resolved BEFORE the budget check because the budget
    depends on it, and the model's own input ceiling (``modelMaxInputSeconds``) binds when it
    is the lower wall.
    """
    regions = window_regions(window)
    content = content_seconds(regions)
    beam = _beam_size(config)
    wall_clock_max = _float_config(config, "maxContentSeconds", max_content_seconds(beam))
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
    return regions, content, decode_windows, beam


def _submit_with_resubmit(
    ctx: NodeContext,
    *,
    model: str,
    audio_s3_uri: str,
    audio_url: str | None,
    language: str | None,
    translate: bool,
    decode_windows: list[dict[str, Any]],
    beam: int | None,
    initial_prompt: str | None,
    window: dict[str, Any],
    attempts: int,
    log: Any,
) -> tuple[str, int]:
    """Queue the job; if the service hands back an already-FAILED job, resubmit.

    The Models client keys each call ``sha256(execution:node:chunk:call_index)``, so when
    Step Functions retries this iteration after its job failed, the first ``transcribe()``
    here presents the SAME key and the service returns the SAME failed job — as a response
    that already carries a terminal status. That is exactly the case ``transcribe-window``
    handled by resubmitting inside its poll loop, and it still has to be handled here: the
    second call in the same invocation increments ``call_index``, gets a fresh key, and
    therefore a fresh job. Only INFRASTRUCTURE failures (``is_transient_failure``) are worth
    that; a job that failed on the work itself would fail again.

    Returns ``(job_id, submissions)``.
    """
    job_id = ""
    for attempt in range(1, attempts + 1):
        response = ctx.models.transcribe(
            model,
            audio_url or audio_s3_uri,
            audio_s3_uri=audio_s3_uri,
            language=language,
            translate=translate,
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
                "chunkIndex": getattr(ctx, "chunk_index", None),
            },
        )
        job_id = str(response.get("jobId") or "")
        if not job_id:
            raise RuntimeError(
                "the Models Service accepted the request without returning a jobId "
                f"(response keys: {sorted(response)}); there is nothing to wait for. An "
                "inline response here means `async_` did not reach the service."
            )
        try:
            _status, succeeded = terminal_status(response)
        except DecodeError:
            # No status on the accept — a freshly queued job. Nothing to resubmit.
            return job_id, attempt
        if succeeded is not False:
            return job_id, attempt
        # The service deduplicated us onto a job that has ALREADY failed.
        detail = _failure_text(response)
        if attempt >= attempts or not is_transient_failure(detail):
            raise NodeContractError(
                f"window {window.get('index')}: the Models Service returned job {job_id}, "
                f"which has already failed ({detail or 'no detail'}). "
                + (
                    "Not an infrastructure fault, so it is not resubmitted — rerunning the "
                    "same work would fail the same way."
                    if attempt < attempts
                    else f"Resubmitted {attempt - 1} time(s) already; giving up."
                )
            )
        log.warning(
            JOURNAL_RESUBMITTED,
            extra={
                "journal_event": JOURNAL_RESUBMITTED,
                "job_id": job_id,
                "window_index": window.get("index"),
                "attempt": attempt,
                "of": attempts,
                "detail": detail,
                "correlation_id": ctx.correlation_id,
            },
        )
    return job_id, attempts  # pragma: no cover - loop always returns or raises


def _failure_text(record: dict[str, Any]) -> str:
    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    error = result.get("error") if isinstance(result, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "")
    if error:
        return str(error)
    for key in ("error", "errorMessage", "error_message", "failureReason", "reason"):
        value = record.get(key)
        if value:
            return str(value)
    return ""


def submit_window(
    ctx: NodeContext,
    window: dict[str, Any],
    *,
    audio_s3_uri: str,
    audio_url: str | None,
    config: dict[str, Any],
    log: Any,
) -> dict[str, Any]:
    """Check one window against the budget and QUEUE its job. Does not wait.

    Returns the handle document that becomes this iteration's chunk output.
    """
    regions, content, decode_windows, beam = _check_budget_and_widen(window, config)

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
    attempts = int(_float_config(config, "transientRetries", DEFAULT_TRANSIENT_RETRIES)) + 1

    job_id, submissions = _submit_with_resubmit(
        ctx,
        model=model,
        audio_s3_uri=audio_s3_uri,
        audio_url=audio_url,
        language=language,
        translate=bool(config.get("translate", False)),
        decode_windows=decode_windows,
        beam=beam,
        initial_prompt=initial_prompt,
        window=window,
        attempts=attempts,
        log=log,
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
            "submissions": submissions,
            "correlation_id": ctx.correlation_id,
        },
    )

    return {
        # Flat `event_source` / `job_id` at the top of `data`, the shape the wait machinery
        # and every collector (`align-words`, `split-sentences`) resolve a job from.
        "event_source": MODELS_EVENT_SOURCE,
        "job_id": job_id,
        "index": int(window.get("index") or 0),
        "start": window.get("start"),
        "end": window.get("end"),
        "content_seconds": content,
        "region_count": len(regions),
        "decode_window_count": len(decode_windows),
        "requested_language": language,
        "model": model,
        "audio_s3_uri": audio_s3_uri,
        "submissions": submissions,
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Queue this window's job, register the wait, and suspend the iteration."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    audio_s3_uri, audio_url = resolve_audio(config)
    window = resolve_window(data)
    try:
        handle = submit_window(
            ctx,
            window,
            audio_s3_uri=audio_s3_uri,
            audio_url=audio_url,
            config=config,
            log=log,
        )
    except DecodeError as exc:
        raise NodeContractError(str(exc)) from exc

    timeout_seconds = int(_float_config(config, "timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    # Register AFTER the submit succeeded and BEFORE returning: the completion router can
    # only resume an iteration whose pending_jobs record exists when the event lands, and
    # the registration checks the completion buffer for a job that beat it there.
    register_job_wait(
        ctx,
        event_source=MODELS_EVENT_SOURCE,
        job_id=handle["job_id"],
        timeout_seconds=timeout_seconds,
        metadata={
            "window_index": handle["index"],
            "window_start": handle["start"],
            "window_end": handle["end"],
            "chunk_index": getattr(ctx, "chunk_index", None),
        },
    )
    log.info(
        JOURNAL_PARKED,
        extra={
            "journal_event": JOURNAL_PARKED,
            "job_id": handle["job_id"],
            "window_index": handle["index"],
            "timeout_seconds": timeout_seconds,
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(data=handle)
