"""Transcribe Submit node handler (1.0.0) — start a batch job, then get out of the way.

Submits an asynchronous speech-to-text job through the Models Service and returns
a job handle. It does **not** wait, and it does not poll. Pair it with
``wait-for-async-job`` downstream: that node parks the execution on a Step
Functions task token, the provider's own completion event resumes it through the
async-job completion router, and only then does ``transcribe-audio`` 1.3.0 read
the transcript. This is the same three-node shape MediaConvert already uses
(``mediaconvert-submit`` → ``wait-for-async-job`` → finalize).

Why not transcribe inline, as ``transcribe-audio`` 1.2.0 does: batch
transcription takes tens of seconds even on a short clip, and minutes on real
material. A node that waited would hold a Lambda open for the duration — billing
for idle time, capped by the Lambda timeout, and losing all progress on a
restart. Parking on a task token costs nothing while it waits and has no ceiling
short of the pipeline's own timeout.

The audio is passed as an ``s3://`` URI, not a presigned URL: batch transcription
reads the object from S3 itself. The ``presign-url`` node emits both, so its
``uri`` output is what this node consumes by default and no extra node is needed
to resolve it.

**This node touches no provider and holds no credential.**
``ctx.models.transcribe(async_=True)`` calls the Models Service, which owns
credential resolution, per-tenant policy and the provider-specific request shape.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

# Add src to path for sibling module imports.
sys.path.insert(0, os.path.dirname(__file__))

# Add the node_middleware layer to path when running outside Lambda (tests).
_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

#: Journal event name for the submission.
JOURNAL_SUBMITTED = "TRANSCRIPTION_SUBMITTED"

#: The EventBridge source whose completion event resumes the wait.
#:
#: Must match the rule in ``infra/constructs/domain/async_job_infra.py`` and the
#: registries in ``backend/src/pipelines/workers/async_job_router/correlation.py``.
#: A value outside those registries parks the execution forever — the router
#: cannot classify an unknown source, so nothing ever resumes it.
#:
#: ``media-lake.models``, not ``aws.transcribe``. The job is now submitted through
#: ``POST /v1/models/invoke`` with ``async=true``, so it is an ordinary Models
#: Service job and its terminal state is announced by ``ModelJobCompleted`` from
#: this service — the same event ``separate-stems-submit`` and
#: ``structure-analyze-submit`` already wait on. Amazon Transcribe's own
#: ``Transcribe Job State Change`` event is no longer the resume channel: the
#: Models Service worker polls the provider and owns the transition, which is what
#: lets one wait contract serve every async model call.
EVENT_SOURCE = "media-lake.models"

#: Default model when none is configured. Kept in step with the manifest.
DEFAULT_MODEL = "aws-transcribe/batch"

#: Default spoken language.
#:
#: Explicit rather than auto-detect on purpose. With automatic language
#: identification Amazon Transcribe emits ``Language Identification State
#: Change`` instead of ``Transcribe Job State Change``, which the pipeline's
#: completion rule does not match — the transcript would succeed and the
#: execution would still sit parked until its deadline.
DEFAULT_LANGUAGE = "en-US"


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the subject asset id from config, then the upstream payload."""
    asset_id = str(config.get("assetId") or "").strip()
    if asset_id:
        return asset_id
    detail = data.get("detail")
    if not isinstance(detail, dict):
        detail = {}
    candidate = (
        data.get("asset_id")
        or data.get("assetId")
        or detail.get("asset_id")
        or detail.get("assetId")
    )
    return str(candidate).strip() if candidate else ""


def _resolve_audio_s3_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the ``s3://`` URI of the audio from config, then upstream.

    ``inputs.data.uri`` is what the ``presign-url`` node emits alongside its
    presigned ``url``, so "presign then submit" needs no configuration.
    """
    configured = str(config.get("audioS3Uri") or "").strip()
    if configured:
        return configured
    candidate = data.get("uri") or data.get("s3_uri") or data.get("audio_s3_uri")
    return str(candidate).strip() if candidate else ""


def _resolve_model(config: dict[str, Any]) -> str:
    """Resolve the model reference — the override wins over the picker."""
    override = str(config.get("modelOverride") or "").strip()
    if override:
        return override
    return str(config.get("model") or "").strip() or DEFAULT_MODEL


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Submit a batch transcription job and emit a job handle.

    Flow:
        1. Resolve the model, the audio ``s3://`` URI (config →
           ``inputs.data.uri``) and the subject asset id.
        2. Call ``ctx.models.transcribe(async_=True)``. The Models Service queues
           the job and returns its id immediately.
        3. Emit ``{event_source, job_id, metadata}`` — the ``async_job_handle``
           contract ``wait-for-async-job`` consumes.

    Everything the downstream reader needs travels in ``metadata``, because that
    is the only part of the handle the completion router carries through to the
    resume payload. The asset id in particular cannot be re-derived after the
    resume: the pipeline's trigger payload is no longer in scope by then.

    Args:
        ctx: Node execution context (``ctx.models``).
        inputs: Upstream payload — supplies the S3 URI and asset id by default.

    Returns:
        A :class:`NodeOutput` whose ``data`` carries ``event_source``, ``job_id``,
        ``metadata``, and — restated at the top level for template references —
        ``asset_id``, ``model_id``, ``language``, ``translate`` and ``status``.

    Raises:
        ValueError: No S3 URI available, or an unresolved template in it.
        RuntimeError: ``ctx.models`` not wired by the middleware.
    """
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    model = _resolve_model(config)
    audio_s3_uri = _resolve_audio_s3_uri(config, data)
    asset_id = _resolve_asset_id(config, data)
    language = str(config.get("language") or "").strip() or DEFAULT_LANGUAGE
    translate = bool(config.get("translate", False))
    # 1.1.0: speaker labels. Amazon Transcribe labels speakers (`spk_N`) when asked,
    # which a transcript-based analysis needs to tell who speaks when. The bound is a
    # hint; a nonsensical one is dropped rather than failing the job.
    diarize = bool(config.get("diarize", False))
    max_speakers: int | None = None
    raw_max = config.get("maxSpeakers")
    if diarize and raw_max not in (None, ""):
        try:
            candidate = int(raw_max)
        except (TypeError, ValueError):
            candidate = 0
        if 1 <= candidate <= 32:
            max_speakers = candidate

    if not audio_s3_uri:
        raise ValueError(
            "transcribe-submit: no audio S3 URI available — set 'audioS3Uri', or "
            "connect an upstream node that emits 'uri' (e.g. presign-url). Batch "
            "transcription reads the object from S3, so a presigned https URL "
            "cannot be used here."
        )
    if "{{" in audio_s3_uri:
        # An unresolved template would be submitted as a literal URI and come
        # back as an opaque provider rejection minutes later.
        raise ValueError(
            f"transcribe-submit: unresolved variable in audioS3Uri {audio_s3_uri!r} — "
            "the referenced upstream output was not present."
        )
    if not audio_s3_uri.startswith("s3://"):
        raise ValueError(
            f"transcribe-submit: audioS3Uri must be an s3:// URI, got {audio_s3_uri!r}. "
            "Use the upstream presign node's 'uri' output, not its 'url'."
        )
    if ctx.models is None:
        raise RuntimeError(
            "transcribe-submit: ctx.models is not configured; cannot reach the "
            "Models Service (MODELS_SERVICE_URL missing?)."
        )

    log.info(
        "transcribe-submit: submitting transcription job",
        extra={
            "model": model,
            "asset_id": asset_id,
            "language": language,
            "translate": translate,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    result = ctx.models.transcribe(
        model,
        audio_s3_uri=audio_s3_uri,
        language=language,
        translate=translate,
        diarize=diarize,
        max_speakers=max_speakers,
        async_=True,
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
        },
    )

    job_id = str(result.get("jobId") or "").strip()
    if not job_id:
        # Without an id there is nothing to wait on, and the wait node would
        # otherwise register an empty job and park until its deadline.
        raise RuntimeError(
            "transcribe-submit: the Models Service accepted the request but "
            f"returned no jobId (response keys: {sorted(result)})."
        )

    provider = result.get("provider") if isinstance(result.get("provider"), dict) else {}
    provider_id = str(provider.get("id") or "").strip()
    provider_model_id = str(provider.get("modelId") or "").strip()
    model_id = (
        f"{provider_id}/{provider_model_id}" if provider_id and provider_model_id else model
    )

    log.info(
        JOURNAL_SUBMITTED,
        extra={
            "journal_event": JOURNAL_SUBMITTED,
            "job_id": job_id,
            "model_id": model_id,
            "asset_id": asset_id,
            "language": language,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    return NodeOutput(
        data={
            # The async_job_handle contract wait-for-async-job reads.
            "event_source": EVENT_SOURCE,
            "job_id": job_id,
            # Persisted with the task token and handed back on resume — the only
            # channel that survives the pause.
            "metadata": {
                "asset_id": asset_id,
                "model_id": model_id,
                "language": language,
                "translate": translate,
                "audio_s3_uri": audio_s3_uri,
            },
            # Restated at the top level so a template can reference them without
            # reaching through `metadata`.
            "asset_id": asset_id,
            "model_id": model_id,
            "language": language,
            "translate": translate,
            "skipped": False,
            "status": "submitted",
        }
    )
