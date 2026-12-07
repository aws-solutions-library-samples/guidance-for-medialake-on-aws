"""Image Generation node handler (1.3.1) — Models Service text-to-image.

Generates an image by delegating to the **Models Service** (``ctx.models``)
rather than calling a provider SDK directly. The node references a model with
a tagged reference taken from its ``model`` config field — an alias
(``{"kind": "alias", "aliasId": "..."}``), a direct provider model
(``{"kind": "providerModel", "providerId": ..., "providerModelId": ...}``), or
a convenience string. The Models Service resolves the reference, applies
tenant policy and cost tracking, and runs the provider.

TWO MODES
---------

**Inline** (``async`` off, the default — what 1.2.x did): submit the job and poll
it inside this step, up to 80 s. Right for models that answer in seconds. The
Models Service already waits up to 60 s for a provider before parking a job, so
most images finish here.

**Asynchronous** (``async`` on): for models that can take longer — queued
providers, high-reasoning image models — where the inline wait would time the
step out. The same three-step shape ``analyze-video`` uses:

    image-generation[submit] → wait-for-async-job → image-generation[collect] → …

A ``job_handle`` for ``media-lake.models`` arriving from the resumed wait makes
this instance read the finished job; anything else makes it submit and emit the
handle. Nothing polls: the Models Service publishes ``ModelJobCompleted`` when
the job finishes and the async-job router resumes the execution (a completion
that lands before the wait registers is buffered and picked up by the wait).

Either way the first image is read (inline base64, or the job's stored S3
artifact via its presigned URL) and saved under the execution prefix at
``nodes/{instance}/artifacts/generated-{short_uuid}.<ext>``.
"""

from __future__ import annotations

import base64
import logging
import re
import time
import urllib.request
from collections.abc import Callable
from typing import Any
from uuid import uuid4

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover - only hits when running outside Lambda
    import sys
    from pathlib import Path

    _LAYER_ROOT = (
        Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    )
    sys.path.insert(0, str(_LAYER_ROOT))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

from medialake_node_core.models_jobs import (  # noqa: E402
    MODELS_EVENT_SOURCE,
    ModelsJobError,
    incoming_models_job,
    models_job_handle,
    read_finished_job,
)

logger = logging.getLogger(__name__)

_VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")

# Poll the async image job to completion within the node timeout. The
# middleware installs a SIGALRM guard ~30s before the Lambda deadline; we
# bound our own wait below that so a timeout surfaces a clean node error
# (rather than the generic guard error) and never outlives the runtime.
_POLL_INTERVAL_SECONDS = 3.0
_MAX_WAIT_SECONDS = 80.0

#: The event source of a Models Service job handle (``ModelJobCompleted``).
EVENT_SOURCE = MODELS_EVENT_SOURCE


def _resolve_path(data: dict[str, Any], path: str) -> Any:
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        else:
            return None
    return current


def _interpolate(value: str, data: dict[str, Any]) -> str:
    if not isinstance(value, str):
        return value

    def _replace(match: re.Match[str]) -> str:
        path = match.group(1)
        resolved = _resolve_path(data, path)
        if resolved is None:
            logger.warning("Template variable %r did not resolve", path)
            return ""
        return str(resolved)

    return _VARIABLE_PATTERN.sub(_replace, value)


def _wait_for_job(
    ctx: NodeContext,
    job_id: str,
    *,
    interval_seconds: float = _POLL_INTERVAL_SECONDS,
    max_wait_seconds: float = _MAX_WAIT_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Poll the Models Service job until it reaches a terminal state.

    Args:
        ctx: The node context (uses ``ctx.models.get_job``).
        job_id: The async job id returned by ``generate_image``.
        interval_seconds: Delay between polls.
        max_wait_seconds: Upper bound on total wait before giving up.
        sleep_fn: Injectable sleep (for tests).
        monotonic_fn: Injectable clock (for tests).

    Returns:
        The succeeded job envelope.

    Raises:
        RuntimeError: If the job reaches ``failed``.
        TimeoutError: If the job does not finish within the budget.
    """
    deadline = monotonic_fn() + max_wait_seconds
    last_status = "queued"
    while True:
        job = ctx.models.get_job(job_id)
        last_status = str(job.get("status") or last_status)
        if last_status == "succeeded":
            return job
        if last_status == "failed":
            result = job.get("result") or {}
            err = result.get("error") or {}
            raise RuntimeError(
                f"image-generation job {job_id} failed: {err.get('message') or 'unknown error'}",
            )
        if monotonic_fn() >= deadline:
            raise TimeoutError(
                f"image-generation job {job_id} did not complete within "
                f"{max_wait_seconds:.0f}s (last status: {last_status}). The job is still "
                "running; for a model this slow, turn on Asynchronous and follow this "
                "node with Wait for Async Job and a second Image Generation.",
            )
        sleep_fn(interval_seconds)


_MEDIA_FETCH_TIMEOUT_SECONDS = 30.0


def _read_media_output(output: dict[str, Any], job_id: str) -> tuple[bytes, str]:
    """Return the bytes and content type of one job media output.

    1.2.0 read only ``base64``. The Models Service job worker stopped inlining
    images (a generated image can exceed DynamoDB's item limit on its own) and now
    stores them in S3, returning ``url`` — a presigned GET — on the rendered job.
    Every image job therefore failed here with "missing base64 image data". Inline
    base64 is still honoured first, so older job shapes keep working.
    """
    content_type = str(output.get("contentType") or "image/png")
    encoded = output.get("base64")
    if encoded:
        return base64.b64decode(encoded), content_type
    url = output.get("url")
    if not url:
        raise RuntimeError(
            f"image-generation job {job_id} result has neither base64 image data nor a url",
        )
    if not str(url).startswith("https://"):
        raise RuntimeError(f"image-generation job {job_id} returned a non-HTTPS media url")
    with urllib.request.urlopen(str(url), timeout=_MEDIA_FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310 - https enforced above
        data = response.read()
        header_type = response.headers.get_content_type() if response.headers else None
    if header_type and header_type.startswith("image/"):
        content_type = header_type
    return data, content_type


def _extension_for(content_type: str) -> str:
    """File extension for an image content type (png when unknown)."""
    return {
        "image/jpeg": "jpg",
        "image/jpg": "jpg",
        "image/webp": "webp",
        "image/gif": "gif",
    }.get(content_type.split(";")[0].strip().lower(), "png")


def _store_image(
    ctx: NodeContext,
    completed: dict[str, Any],
    *,
    job_id: str,
    prompt: str,
    width: int,
    height: int,
    is_async: bool,
) -> NodeOutput:
    """Save the job's first image as an artifact and shape the ``image`` output."""
    media_outputs = completed.get("mediaOutputs") or []
    if not media_outputs:
        raise RuntimeError(f"image-generation job {job_id} returned no images")
    image_bytes, content_type = _read_media_output(media_outputs[0], job_id)

    artifact_name = f"generated-{uuid4().hex[:8]}.{_extension_for(content_type)}"
    artifact_uri = ctx.save_artifact(
        name=artifact_name,
        data=image_bytes,
        content_type=content_type,
    )
    return NodeOutput(
        data={
            "artifact_uri": artifact_uri,
            "job_id": job_id,
            "provider": completed.get("provider"),
            "model": completed.get("providerModelId"),
            "prompt": prompt,
            "width": width,
            "height": height,
            "content_type": content_type,
            "async": is_async,
        },
        artifacts={artifact_name: artifact_uri},
    )


def _collect(ctx: NodeContext, handle: dict[str, Any]) -> NodeOutput:
    """Read the job a resumed wait names, and store its image."""
    metadata = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
    try:
        job = read_finished_job(ctx.models, handle)
    except ModelsJobError as exc:
        raise RuntimeError(f"image-generation: {exc}") from exc
    job_id = str(handle.get("job_id") or metadata.get("job_id"))
    return _store_image(
        ctx,
        job,
        job_id=job_id,
        prompt=str(metadata.get("prompt") or ""),
        width=int(metadata.get("width") or 0),
        height=int(metadata.get("height") or 0),
        is_async=True,
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Generate one image via the Models Service: inline, submit, or collect.

    Role, decided in this order:

    1. A ``job_handle`` for ``media-lake.models`` upstream: read the finished job.
    2. ``async`` on: submit and emit the handle for Wait for Async Job.
    3. Otherwise submit and poll inline (1.2.x behaviour).
    """
    config = dict(ctx.config)
    raw_data = inputs.data or {}

    handle = incoming_models_job(raw_data)
    if handle:
        return _collect(ctx, handle)

    # Template-interpolate the prompt against upstream data.
    prompt = _interpolate(str(config.get("prompt") or ""), raw_data)
    if not prompt:
        raise ValueError("image-generation: 'prompt' config field is required")

    # The selector stores a tagged model reference (alias | providerModel) or
    # a convenience string; the Models Service resolves and governs it.
    model_ref = config.get("model")
    if not model_ref:
        raise ValueError("image-generation: 'model' config field is required")

    width = int(config.get("width") or 1024)
    height = int(config.get("height") or 1024)
    image_config: dict[str, Any] = {"size": f"{width}x{height}"}
    is_async = bool(config.get("async", False))

    # 1.4.0: a source asset makes this an image edit (image-to-image). The Models Service
    # resolves the asset itself and refuses a model that takes no source image.
    source_asset = _interpolate(str(config.get("source_asset_id") or ""), raw_data).strip()
    edit: dict[str, Any] = {}
    if source_asset:
        strength = float(config.get("strength") if config.get("strength") is not None else 0.6)
        if not 0.05 <= strength <= 1.0:
            raise ValueError("image-generation: 'strength' must be between 0.05 and 1")
        edit = {
            "image": {"kind": "asset", "assetId": source_asset},
            "options": {"strength": strength},
        }

    ctx.logger.info(
        "image-generation: submitting job to Models Service",
        extra={"width": width, "height": height, "async": is_async, "edit": bool(edit)},
    )
    submission = ctx.models.generate_image(
        model=model_ref,
        prompt=prompt,
        config=image_config,
        **edit,
    )
    job_id = str(submission.get("jobId") or submission.get("job_id") or "")
    if not job_id:
        raise RuntimeError(
            f"Models Service did not return a job id for image generation: {submission}",
        )

    if is_async:
        ctx.logger.info("image-generation: job queued", extra={"job_id": job_id})
        return NodeOutput(
            data=models_job_handle(
                submission,
                # Only `metadata` survives the pause; the collect step needs these.
                metadata={
                    "prompt": prompt,
                    "width": width,
                    "height": height,
                    **({"source_asset_id": source_asset} if source_asset else {}),
                },
            ),
        )

    completed = _wait_for_job(ctx, job_id)
    return _store_image(
        ctx,
        completed,
        job_id=job_id,
        prompt=prompt,
        width=width,
        height=height,
        is_async=False,
    )


# The Lambda entry point is ``handler.handler`` — the convention every other node
# follows. 1.2.0 named it ``execute``, so the runtime raised
# ``Runtime.HandlerNotFound`` on every step and no image-generation pipeline could
# run (observed live on a test deployment). ``execute`` is kept as an alias for callers and
# tests that imported it.
execute = handler
