"""Submit/collect helpers for nodes that queue a Models Service job.

A node that runs a long model call as a queued job has the same three-step shape
everywhere::

    <node>[submit] → wait-for-async-job → <node>[collect] → …

The submit instance queues the job and emits a **job handle**; Wait for Async Job
parks the execution until the Models Service publishes ``ModelJobCompleted``; the
collect instance — the same node, placed again after the wait — reads the finished
job. This module is the shared code for the two ends, so a new node version does not
carry its own copy of the handle shape, the terminal-status rules or the large-result
download.

Released node versions keep their own copies: a released version is immutable, and
changing its code would change what an existing pipeline runs. The copies are close but
not identical — ``analyze-video`` 1.x, for one, treats a job with no ``status`` as
finished, where :func:`read_finished_job` requires a terminal success status.

The handle shape matters: Wait for Async Job reads ``event_source`` and ``job_id`` at
the TOP of the upstream ``data`` (the middleware hands the wait the whole dict; an
edge's ``sourceHandle`` is a label, not a projection), and only ``metadata`` survives
the pause.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "MODELS_EVENT_SOURCE",
    "ModelsJobError",
    "incoming_models_job",
    "models_job_handle",
    "read_finished_job",
    "read_job_result",
]

#: The event source of a Models Service job (``ModelJobCompleted``).
MODELS_EVENT_SOURCE = "media-lake.models"

_TERMINAL_OK = frozenset({"completed", "succeeded"})
_TERMINAL_FAILED = frozenset({"failed", "error", "cancelled", "canceled", "timed_out"})


class ModelsJobError(RuntimeError):
    """The queued job failed, is not finished, or its result cannot be read."""


def models_job_handle(
    submission: dict[str, Any],
    *,
    metadata: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """The ``job_handle`` output for a submitted job.

    Args:
        submission: The Models Service's answer to the submit (carries ``jobId``).
        metadata: What the collect step needs; the only part that survives the pause.
            ``job_id`` is added to it.
        **extra: Other top-level output fields the node declares.

    Raises:
        ModelsJobError: The submission carried no job id, so nothing can wait on it.
    """
    job_id = str(submission.get("jobId") or submission.get("job_id") or "").strip()
    if not job_id:
        raise ModelsJobError(
            "the Models Service accepted the request without returning a jobId "
            f"(keys: {sorted(submission)}); nothing can wait on it"
        )
    return {
        "event_source": MODELS_EVENT_SOURCE,
        "job_id": job_id,
        "metadata": {**(metadata or {}), "job_id": job_id},
        "status": str(submission.get("status") or "queued"),
        "async": True,
        "estimated_completion_seconds": submission.get("estimatedCompletionSeconds"),
        **extra,
    }


def incoming_models_job(data: dict[str, Any] | None) -> dict[str, Any] | None:
    """The Models Service job handle a resumed wait forwarded, or ``None``.

    A handle from any other source (a MediaConvert completion, say) is ordinary
    upstream data, not a job for this node to collect.
    """
    handle = (data or {}).get("job_handle")
    if not isinstance(handle, dict) or str(handle.get("event_source") or "") != MODELS_EVENT_SOURCE:
        return None
    return handle


def _job_id(handle: dict[str, Any]) -> str:
    metadata = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
    job_id = str(handle.get("job_id") or metadata.get("job_id") or "").strip()
    if not job_id:
        raise ModelsJobError(
            "the incoming job_handle carries no job_id, so there is nothing to read"
        )
    return job_id


def read_finished_job(models: Any, handle: dict[str, Any]) -> dict[str, Any]:
    """Read the job a handle names, and require it to have succeeded.

    Args:
        models: ``ctx.models``.
        handle: From :func:`incoming_models_job`.

    Raises:
        ModelsJobError: The job failed (with the provider's code and message), or is
            not finished — the execution was resumed before the job completed.
    """
    job_id = _job_id(handle)
    job = models.get_job(job_id)
    status = str(job.get("status") or "").strip().lower()
    if status in _TERMINAL_FAILED:
        error = job.get("error")
        if not isinstance(error, dict):
            result = job.get("result")
            error = result.get("error") if isinstance(result, dict) else None
        error = error if isinstance(error, dict) else {}
        raise ModelsJobError(
            f"job {job_id} finished as {status!r} "
            f"({error.get('code') or 'no code'}: {error.get('message') or 'no message'})"
        )
    if status not in _TERMINAL_OK:
        raise ModelsJobError(
            f"job {job_id} is {status or 'unknown'!r}, not finished; the execution was "
            "resumed before the job completed"
        )
    return job


def read_job_result(http: Any, job: dict[str, Any]) -> dict[str, Any]:
    """A finished job's response body: inline, or downloaded from ``resultRef.url``.

    A result too large for the job record is offloaded to S3 and returned as a
    presigned reference.

    Args:
        http: ``ctx.http`` (needed only for an offloaded result).
        job: From :func:`read_finished_job`.

    Raises:
        ModelsJobError: Neither form is present, or the download failed.
    """
    result = job.get("result")
    if isinstance(result, dict) and result:
        return result
    ref = job.get("resultRef")
    url = str(ref.get("url") or "").strip() if isinstance(ref, dict) else ""
    if not url:
        raise ModelsJobError(
            f"the finished job carried neither 'result' nor 'resultRef.url' (keys: {sorted(job)})"
        )
    if http is None:
        raise ModelsJobError(
            "the job result is too large to return inline and ctx.http is not wired, so "
            "the presigned reference cannot be fetched"
        )
    response = http.get(url)
    if not 200 <= response.status_code < 300:
        raise ModelsJobError(
            "could not download the job result from its presigned reference "
            f"(status {response.status_code}); the link expires, so a long pause between "
            "resume and read can cause this"
        )
    body = response.json()
    if not isinstance(body, dict):
        raise ModelsJobError("the downloaded job result was not a JSON object")
    return body
