"""Submit ONE planned alignment batch and park the Map iteration on its completion.

``align-window-plan`` → ``map-items`` (processor: this) → ``align-window-collect``.

Same shape as ``transcribe-window-submit``: declared ``execution_pattern: task_token``, so the
compiler gives the Map iteration the ``lambda:invoke.waitForTaskToken`` shape with the
iteration's token. The handler submits the batch's alignment job, registers a
``pending_jobs`` record against the job id, and returns. The iteration stays suspended (no
Lambda, no poll) until the Models Service's ``ModelJobCompleted`` event resumes it, and
``align-window-collect`` reads the job id back off the chunk output.

One batch per iteration, enforced, because an iteration holds one token and can wait on one
job. The Map must be authored with ``chunk_size: 1``.

A deduplicated retry that hands back an already-failed job is resubmitted when the failure
names an infrastructure fault (``_submit_with_resubmit``), exactly as the window
transcription does.

"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from typing import Any, Final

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
    node_handler,
    register_job_wait,
)

__all__ = ["handler", "is_transient_failure", "resolve_audio", "resolve_batch", "submit_batch"]

logger = logging.getLogger(__name__)

JOURNAL_SUBMITTED = "WORD_ALIGNMENT_WINDOW_SUBMITTED"
JOURNAL_RESUBMITTED = "WORD_ALIGNMENT_WINDOW_RESUBMITTED"
JOURNAL_PARKED = "WORD_ALIGNMENT_WINDOW_PARKED"

#: The event source the completion router keys Models Service jobs under.
MODELS_EVENT_SOURCE = "media-lake.models"
ALIGN_MODE = "audio-align"
ALIGN_MODEL_ID = "wav2vec2-align-en-onnx"

#: How long an iteration may stay parked before Step Functions fails it. Sized for the
#: backlog, not the alignment.
DEFAULT_TIMEOUT_SECONDS = 10800

#: Resubmits of a job that came back ALREADY FAILED for an infrastructure reason.
DEFAULT_TRANSIENT_RETRIES = 1

#: The service schema's cap on the transcript (same value as align-words-submit).
MAX_TRANSCRIPT_CHARS = 1_000_000

SUCCEEDED_STATUSES: Final = frozenset({"succeeded", "completed", "success"})
FAILED_STATUSES: Final = frozenset({"failed", "error", "cancelled", "canceled", "timed_out"})

#: Substrings that mark a job failure as worth another attempt rather than final. Copied from
#: the window nodes' ``polling.py``; ``extensions/nodes/tests/test_transient_markers_agree.py``
#: keeps every copy the same.
TRANSIENT_FAILURE_MARKERS: Final = (
    "signature not yet current",
    "signature expired",
    "requesttimetooskewed",
    "invalidsignature",
    "rate exceeded",
    "toomanyrequests",
    "throttl",
    "serviceunavailable",
    "service unavailable",
    "connection reset",
    # The Models Service's own deadline: a job it closes as JOB_TIMEOUT "exceeded its deadline
    # without completing. Its worker was lost; resubmit the request." The service says to
    # resubmit, so this is infrastructure. MODEL_TIMEOUT ("did not complete within the function
    # timeout") and a Lambda's "Task timed out" are about the work and stay permanent.
    "job_timeout",
    "worker was lost",
)


def is_transient_failure(detail: str) -> bool:
    """Whether a job's failure reason names an infrastructure fault, not a bad request."""
    folded = str(detail or "").lower()
    return any(marker in folded for marker in TRANSIENT_FAILURE_MARKERS)


def _terminal_status(job: dict[str, Any]) -> bool | None:
    """True succeeded, False failed, None still queued/running or no status on the accept."""
    record = job if isinstance(job, dict) else {}
    inner = record.get("data")
    if isinstance(inner, dict) and ("status" in inner or "state" in inner):
        record = inner
    folded = str(record.get("status") or record.get("state") or "").strip().lower()
    if folded in SUCCEEDED_STATUSES:
        return True
    if folded in FAILED_STATUSES:
        return False
    return None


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


def _float_config(config: dict[str, Any], key: str, default: float) -> float:
    value = config.get(key)
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"{key} must be a number: {exc}") from exc


def resolve_audio(config: dict[str, Any]) -> str:
    """The 16 kHz mono derivative to align against, from config only.

    A Map iteration's input is its chunk, one planned batch, and carries no audio.
    """
    configured = str(config.get("audioUri") or "").strip()
    if not configured:
        raise NodeContractError(
            "audioUri is required. A Map iteration's input is its planned batch and carries "
            "no audio, so point audioUri at audio-normalize's asr_derivative "
            "(e.g. {{nodes.audio_normalize.output.asr_derivative.uri}}). It must be the same "
            "audio the transcript came from."
        )
    if "{{" in configured:
        raise NodeContractError(
            f"unresolved variable in audioUri {configured!r} — the referenced upstream "
            "output was not present."
        )
    if not configured.startswith("s3://"):
        raise NodeContractError(f"audioUri must be an s3:// URI, got {configured!r}")
    return configured


def resolve_batch(data: dict[str, Any]) -> dict[str, Any]:
    """The ONE planned batch this iteration aligns, from the chunk's ``items``."""
    raw = data.get("items")
    if raw is None:
        raise NodeContractError(
            "no 'items' to align. This node runs as a map-items processor over "
            f"align-window-plan's 'items' (keys present: {sorted(data)})."
        )
    if not isinstance(raw, list) or not raw:
        raise NodeContractError(
            f"'items' is {raw!r}; expected a list holding exactly one planned batch. An "
            "empty chunk would wait on nothing and report success, so it is refused."
        )
    if len(raw) != 1:
        raise NodeContractError(
            f"this chunk carries {len(raw)} batches but an iteration can park on exactly ONE "
            "job. Author the Map with chunking.strategy 'size' and chunk_size 1 so each "
            "batch gets its own iteration and its own task token."
        )
    batch = raw[0]
    if not isinstance(batch, dict):
        raise NodeContractError(f"planned batch must be an object, got {type(batch).__name__}")
    transcript = batch.get("transcript")
    if not isinstance(transcript, str) or not transcript.strip():
        raise NodeContractError(
            f"batch {batch.get('index')} carries no transcript; align-window-plan always "
            "writes one, so this chunk did not come from it."
        )
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        raise NodeContractError(
            f"batch {batch.get('index')} transcript is {len(transcript)} characters, over "
            f"the {MAX_TRANSCRIPT_CHARS} cap"
        )
    spans = batch.get("spans")
    if spans is not None and (not isinstance(spans, list) or not spans):
        raise NodeContractError(
            f"batch {batch.get('index')} spans is {spans!r}; expected null (whole-buffer) "
            "or a non-empty list of {start, end, transcript}."
        )
    return batch


def _submit_with_resubmit(
    ctx: NodeContext,
    *,
    payload: dict[str, Any],
    batch: dict[str, Any],
    attempts: int,
    log: Any,
) -> tuple[str, int]:
    """Queue the job; if the service hands back an already-FAILED job, resubmit.

    The Models client keys each call ``sha256(execution:node:chunk:call_index)``, so a Step
    Functions retry of this iteration presents the same key and gets the same failed job
    back. A second call in the same invocation increments ``call_index`` and gets a fresh
    job. Only infrastructure failures are worth that. Returns ``(job_id, submissions)``.
    """
    job_id = ""
    for attempt in range(1, attempts + 1):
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
                "windowIndex": batch.get("index"),
                "chunkIndex": getattr(ctx, "chunk_index", None),
            },
        )
        job_id = str(response.get("jobId") or "")
        if not job_id:
            raise NodeContractError(
                "the Models Service accepted the alignment request without returning a jobId "
                f"(response keys: {sorted(response)}). Nothing can wait on it."
            )
        if _terminal_status(response) is not False:
            return job_id, attempt
        detail = _failure_text(response)
        if attempt >= attempts or not is_transient_failure(detail):
            raise NodeContractError(
                f"batch {batch.get('index')}: the Models Service returned job {job_id}, "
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
                "window_index": batch.get("index"),
                "attempt": attempt,
                "of": attempts,
                "detail": detail,
                "correlation_id": ctx.correlation_id,
            },
        )
    return job_id, attempts  # pragma: no cover - loop always returns or raises


def submit_batch(
    ctx: NodeContext,
    batch: dict[str, Any],
    *,
    audio_uri: str,
    config: dict[str, Any],
    log: Any,
) -> dict[str, Any]:
    """Queue one batch's alignment job. Does not wait. Returns the chunk output."""
    if ctx.models is None:
        raise RuntimeError(
            "ctx.models is not configured; cannot reach the Models Service "
            "(MODELS_SERVICE_URL missing?)."
        )
    transcript = str(batch["transcript"])
    spans = batch.get("spans")
    payload: dict[str, Any] = {"audioUri": audio_uri, "transcript": transcript}
    if spans is not None:
        payload["transcriptSpans"] = spans
    attempts = int(_float_config(config, "transientRetries", DEFAULT_TRANSIENT_RETRIES)) + 1

    job_id, submissions = _submit_with_resubmit(
        ctx, payload=payload, batch=batch, attempts=attempts, log=log
    )
    digest = hashlib.sha256(transcript.encode("utf-8")).hexdigest()
    span_count = len(spans) if isinstance(spans, list) else 0
    log.info(
        JOURNAL_SUBMITTED,
        extra={
            "journal_event": JOURNAL_SUBMITTED,
            "job_id": job_id,
            "window_index": batch.get("index"),
            "window_start": batch.get("start"),
            "window_end": batch.get("end"),
            "span_count": span_count,
            "chars": len(transcript),
            "submissions": submissions,
            "correlation_id": ctx.correlation_id,
        },
    )
    return {
        # FLAT at the top of `data`: the shape the wait machinery and the collector read.
        "event_source": MODELS_EVENT_SOURCE,
        "job_id": job_id,
        "index": int(batch.get("index") or 0),
        "start": batch.get("start"),
        "end": batch.get("end"),
        "submissions": submissions,
        "metadata": {
            "capability": ALIGN_MODE,
            "model": ALIGN_MODEL_ID,
            "audio_uri": audio_uri,
            "window_index": int(batch.get("index") or 0),
            "span_count": span_count,
            "transcript_sha256": digest,
        },
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Queue this batch's alignment job, register the wait, and suspend the iteration."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    audio_uri = resolve_audio(config)
    batch = resolve_batch(data)
    handle = submit_batch(ctx, batch, audio_uri=audio_uri, config=config, log=log)

    timeout_seconds = int(_float_config(config, "timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    # Register AFTER the submit succeeded and BEFORE returning: the completion router can only
    # resume an iteration whose pending_jobs record exists when the event lands.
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
