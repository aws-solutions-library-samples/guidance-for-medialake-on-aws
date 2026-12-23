"""generate-audio 1.0.0: make audio from a prompt through the Models Service.

``POST /models/generate/audio`` through ``ctx.models.generate_audio``. The node calls as
the ``pipeline-node`` service identity, so every job it submits is counted against the
run's ``pipelines.maxGenerationsPerRun`` by the Models Service (audio and video together).

Guards, before any Models call:

* ``count`` (generations in this step) over the tenant's ``maxGenerationsPerRun`` fails the
  step with ``GENERATION_COUNT_OVER_CAP``. The server's per-run cap is the real bound: it
  counts every step of the run, so a step under the cap can still be refused there.
* ``dry_run`` reads the cap and reports the estimate. It submits nothing.

Every job is submitted before any is waited on. The Models client keys each call by its
order in the step, so a retried step presents the same keys in the same order and gets its
first jobs back, uncounted. A 429 ``RUN_GENERATION_LIMIT`` mid-step fails the step and names
the jobs already submitted; they keep running.

Two modes, as ``image-generation``:

* **Inline** (default): wait for each job in this step and save its audio as an artifact.
* **Asynchronous**: submit one job and emit ``job_handle`` for Wait for Async Job; place this
  node again after the wait to collect the audio. Asynchronous takes ``count`` 1.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import sys
import time
import urllib.request
from collections.abc import Callable
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.models import (  # noqa: E402
    GenerationLimitReached,
    ModelInvocationError,
)
from medialake_node_core.models_jobs import (  # noqa: E402
    ModelsJobError,
    incoming_models_job,
    models_job_handle,
    read_finished_job,
)
from medialake_node_core.tenant_settings import read_pipeline_guards  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

OVER_CAP = "GENERATION_COUNT_OVER_CAP"
RUN_LIMIT = "RUN_GENERATION_LIMIT"
ASYNC_COUNT = "ASYNC_TAKES_ONE"
JOURNAL = "AUDIO_GENERATED"

DURATION_MIN, DURATION_MAX = 1, 60
# An empty length would leave the cost to the model's own default, so the node sets one.
DURATION_DEFAULT = 10
COUNT_MAX = 50  # the tenant setting's own ceiling (1 to 50)

_POLL_INTERVAL_SECONDS = 3.0
#: Inline wait for all jobs together. The compute timeout is 300 s and the middleware's
#: guard fires about 30 s before it, so this leaves time to save the files.
_MAX_WAIT_SECONDS = 220.0
_FETCH_TIMEOUT_SECONDS = 30.0
_VARIABLE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")
_SAFE = re.compile(r"[^A-Za-z0-9_-]")


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def _interpolate(value: str, data: dict[str, Any]) -> str:
    def _replace(match: re.Match[str]) -> str:
        current: Any = data
        for part in match.group(1).split("."):
            current = current.get(part) if isinstance(current, dict) else None
        return "" if current is None else str(current)

    return _VARIABLE.sub(_replace, value)


def _whole(value: Any, name: str, low: int, high: int, default: int | None) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if isinstance(value, bool):
        raise NodePermanentError(f"'{name}' must be a whole number from {low} to {high}.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError(f"'{name}' must be a whole number from {low} to {high}.") from exc
    if number != int(number) or not low <= number <= high:
        raise NodePermanentError(
            f"'{name}' must be a whole number from {low} to {high}; got {value!r}."
        )
    return int(number)


def _plan(config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Every setting, checked before any call."""
    prompt = _interpolate(str(config.get("prompt") or ""), data).strip()
    if not prompt:
        raise NodePermanentError("'prompt' is required.")
    model = config.get("model")
    if not model:
        raise NodePermanentError("'model' is required: pick an audio model or alias.")
    count = _whole(config.get("count"), "count", 1, COUNT_MAX, 1)
    is_async = read_flag(config, "async")
    if is_async and count != 1:
        raise NodePermanentError(
            f"{ASYNC_COUNT}: asynchronous mode submits one job; set count to 1 or turn "
            "Asynchronous off. Nothing was submitted."
        )
    return {
        "prompt": prompt,
        "model": model,
        "count": count,
        "duration_seconds": _whole(
            config.get("duration_seconds"), "duration_seconds", DURATION_MIN, DURATION_MAX, DURATION_DEFAULT
        ),
        "voice_id": str(config.get("voice_id") or "").strip() or None,
        "async": is_async,
        "dry_run": read_flag(config, "dry_run"),
    }


def _estimate(plan: dict[str, Any], cap: int) -> dict[str, Any]:
    seconds = plan["duration_seconds"]
    return {
        "generations": plan["count"],
        "audio_seconds": None if seconds is None else seconds * plan["count"],
        "max_generations_per_run": cap,
    }


# ---------------------------------------------------------------------------
# Submit, wait, store
# ---------------------------------------------------------------------------


def _submitted_text(job_ids: list[str]) -> str:
    if not job_ids:
        return "Nothing was submitted."
    return (
        f"Submitted before this: {len(job_ids)} job(s) ({', '.join(job_ids)}); they keep running."
    )


def _submit_all(ctx: NodeContext, plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Submit ``count`` jobs, all before any wait, so a retry replays the same keys."""
    submissions: list[dict[str, Any]] = []
    job_ids: list[str] = []
    for _ in range(plan["count"]):
        try:
            submission = ctx.models.generate_audio(
                plan["model"],
                plan["prompt"],
                duration_seconds=plan["duration_seconds"],
                voice_id=plan["voice_id"],
            )
        except GenerationLimitReached as exc:
            used = "?" if exc.used is None else exc.used
            limit = "?" if exc.limit is None else exc.limit
            raise NodePermanentError(
                f"{RUN_LIMIT}: this run has used {used} of {limit} generations "
                f"(pipelines.maxGenerationsPerRun). {_submitted_text(job_ids)}"
            ) from exc
        except ModelInvocationError as exc:
            detail = (
                f"Models Service refused audio generation ({exc.code or exc.status_code}): {exc}. "
            )
            status = exc.status_code or 0
            if 400 <= status < 500:
                raise NodePermanentError(detail + _submitted_text(job_ids)) from exc
            raise RuntimeError(detail + _submitted_text(job_ids)) from exc
        job_id = str(submission.get("jobId") or "")
        if not job_id:
            raise RuntimeError(f"Models Service returned no job id. {_submitted_text(job_ids)}")
        submissions.append(submission)
        job_ids.append(job_id)
    return submissions


def _wait(
    ctx: NodeContext,
    job_ids: list[str],
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> list[dict[str, Any]]:
    """Poll every job to an end state within one shared budget."""
    deadline = monotonic_fn() + _MAX_WAIT_SECONDS
    done: dict[str, dict[str, Any]] = {}
    while True:
        for job_id in job_ids:
            if job_id in done:
                continue
            job = ctx.models.get_job(job_id)
            status = str(job.get("status") or "").lower()
            if status in ("succeeded", "completed"):
                done[job_id] = job
            elif status in ("failed", "error", "cancelled", "canceled", "timed_out"):
                err = job.get("error") or (job.get("result") or {}).get("error") or {}
                message = err.get("message") if isinstance(err, dict) else str(err)
                raise RuntimeError(f"audio job {job_id} failed: {message or 'unknown error'}")
        if len(done) == len(job_ids):
            return [done[j] for j in job_ids]
        if monotonic_fn() >= deadline:
            waiting = [j for j in job_ids if j not in done]
            raise TimeoutError(
                f"{len(waiting)} audio job(s) not done after {_MAX_WAIT_SECONDS:.0f}s "
                f"({', '.join(waiting)}); they keep running. For a slow model turn on "
                "Asynchronous and follow this node with Wait for Async Job."
            )
        sleep_fn(_POLL_INTERVAL_SECONDS)


def _read_media(output: dict[str, Any], job_id: str) -> tuple[bytes, str]:
    content_type = str(output.get("contentType") or "audio/mpeg")
    encoded = output.get("base64")
    if encoded:
        return base64.b64decode(encoded), content_type
    url = str(output.get("url") or "")
    if not url.startswith("https://"):
        raise RuntimeError(f"audio job {job_id} result has no base64 data and no https url")
    with urllib.request.urlopen(url, timeout=_FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310 - https checked
        data = response.read()
        header = response.headers.get_content_type() if response.headers else None
    if header and header.startswith("audio/"):
        content_type = header
    return data, content_type


def _extension(content_type: str) -> str:
    return {
        "audio/wav": "wav",
        "audio/x-wav": "wav",
        "audio/wave": "wav",
        "audio/ogg": "ogg",
        "audio/flac": "flac",
        "audio/aac": "aac",
        "audio/mp4": "m4a",
    }.get(content_type.split(";")[0].strip().lower(), "mp3")


def _store(
    ctx: NodeContext, job: dict[str, Any], job_id: str, seconds: int | None
) -> dict[str, Any]:
    """Save a finished job's first audio file under the execution prefix."""
    outputs = job.get("mediaOutputs") or []
    if not outputs:
        raise RuntimeError(f"audio job {job_id} returned no audio")
    data, content_type = _read_media(outputs[0], job_id)
    # Named by the job, so a retried step overwrites its own file instead of adding one.
    name = f"audio-{_SAFE.sub('', job_id)[:64] or 'job'}.{_extension(content_type)}"
    uri = ctx.save_artifact(name=name, data=data, content_type=content_type)
    return {
        "artifact_uri": uri,
        "job_id": job_id,
        "content_type": content_type,
        "duration_seconds": seconds,
        "provider": job.get("provider"),
        "model": job.get("providerModelId"),
    }


def _audio_output(
    plan: dict[str, Any], files: list[dict[str, Any]], estimate: dict[str, Any], *, is_async: bool
) -> NodeOutput:
    first = files[0] if files else {}
    data = {
        "artifact_uri": first.get("artifact_uri"),
        "job_id": first.get("job_id"),
        "files": files,
        "job_ids": [f["job_id"] for f in files],
        "count": len(files),
        "duration_seconds": plan["duration_seconds"],
        "prompt": plan["prompt"],
        "provider": first.get("provider"),
        "model": first.get("model"),
        "async": is_async,
        "dry_run": plan["dry_run"],
        "estimate": estimate,
    }
    return NodeOutput(
        data=data,
        artifacts={f["artifact_uri"].rsplit("/", 1)[-1]: f["artifact_uri"] for f in files},
    )


def _collect(ctx: NodeContext, handle: dict[str, Any]) -> NodeOutput:
    """The step after Wait for Async Job: read the finished job and save its audio."""
    metadata = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
    try:
        job = read_finished_job(ctx.models, handle)
    except ModelsJobError as exc:
        raise RuntimeError(f"generate-audio: {exc}") from exc
    job_id = str(handle.get("job_id") or metadata.get("job_id") or "")
    seconds = metadata.get("duration_seconds")
    seconds = seconds if isinstance(seconds, int) and not isinstance(seconds, bool) else None
    plan = {
        "duration_seconds": seconds,
        "prompt": str(metadata.get("prompt") or ""),
        "dry_run": False,
    }
    estimate = metadata.get("estimate") if isinstance(metadata.get("estimate"), dict) else {}
    return _audio_output(plan, [_store(ctx, job, job_id, seconds)], estimate, is_async=True)


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Collect a finished job, or check the guards and submit ``count`` audio jobs."""
    log = ctx.logger if ctx.logger else logger
    data = inputs.data or {}
    handle = incoming_models_job(data)
    if handle:
        return _collect(ctx, handle)

    plan = _plan(dict(ctx.config or {}), data)
    if ctx.models is None:
        raise NodePermanentError("Models client is not configured on the node context.")

    cap = read_pipeline_guards(ctx.http, ctx.tenant_id).max_generations_per_run
    if plan["count"] > cap:
        raise NodePermanentError(
            f"{OVER_CAP}: count {plan['count']} is over the tenant limit of {cap} generations "
            "per run (pipelines.maxGenerationsPerRun). Nothing was submitted."
        )
    estimate = _estimate(plan, cap)
    if plan["dry_run"]:
        return _audio_output(plan, [], estimate, is_async=plan["async"])

    submissions = _submit_all(ctx, plan)
    job_ids = [str(s["jobId"]) for s in submissions]
    log.info(
        JOURNAL,
        extra={
            "journal_event": JOURNAL,
            "job_ids": job_ids,
            "count": len(job_ids),
            "async": plan["async"],
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    if plan["async"]:
        return NodeOutput(
            data=models_job_handle(
                submissions[0],
                # Only `metadata` survives the pause; the collect step needs these.
                metadata={
                    "prompt": plan["prompt"],
                    "duration_seconds": plan["duration_seconds"],
                    "estimate": estimate,
                },
            )
        )
    jobs = _wait(ctx, job_ids)
    files = [
        _store(ctx, job, jid, plan["duration_seconds"])
        for job, jid in zip(jobs, job_ids, strict=True)
    ]
    return _audio_output(plan, files, estimate, is_async=False)
