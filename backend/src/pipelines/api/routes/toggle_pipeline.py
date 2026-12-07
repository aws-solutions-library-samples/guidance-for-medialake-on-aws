"""POST /pipelines/{pipelineId}/disable and /enable — Buffer-based pipeline pause/resume.

**Disable** pauses event processing by disabling the SQS→Lambda event-source
mapping (ESM) on the pipeline's trigger queue. The EventBridge rule continues
to deliver events to the queue (14-day retention), so ingest is *buffered*, not
lost. Re-enabling the ESM drains the backlog in order.

A pipeline with an ordered trigger has a second ESM, the gate, on its FIFO
queue (live-source). Both endpoints switch both
mappings, as the deploy aligns both to the stored ``active`` flag, so a
disabled pipeline buffers on both queues.

**Enable** re-activates the ESM so queued events are processed and new events
are consumed in real-time.

The ``active`` flag on the pipeline row records the *intended* state even when
no ESM exists yet (e.g. a DRAFT pipeline). The deploy step creates the ESM
honoring the stored flag.

If either ESM is mid-transition (``PENDING``), both endpoints return **409** with
``PIPE_TRIGGER_PENDING`` so the caller can retry once the transition completes.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.events import PipelineToggled
from infra.authorization import authorize
from infra.event_source_toggle import ToggleStatus, set_event_source_enabled
from infra.repositories import PipelineRepository

from shared_utilities import error_response, get_current_context, json_response, publish_event
from shared_utilities.config_utils import get_env
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
tracer = Tracer()

#: Conditional writes of the ``active`` flag before giving up. Each conflict
#: means the row really changed, so a couple of re-reads is plenty.
_TOGGLE_WRITE_ATTEMPTS = 3

# ---------------------------------------------------------------------------
# Lazy singletons
# ---------------------------------------------------------------------------

_repository: PipelineRepository | None = None
_lambda_client = None


def _get_repository() -> PipelineRepository:
    global _repository
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


def _get_lambda_client():
    """Return a boto3 Lambda client for ESM toggle calls."""
    global _lambda_client
    if _lambda_client is None:
        _lambda_client = boto3.client("lambda")
    return _lambda_client


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_trigger_target(pipeline: Any) -> tuple[str, str]:
    """Return the (queue_arn, function_name) for this pipeline's trigger resources.

    Prefer the AUTHORITATIVE names recorded in the pipeline's resource manifest
    at deploy time — that is exactly what the provisioner created, so it is
    immune to any change in the naming scheme (the friendly-name refactor made
    per-pipeline names ``{prefix}-{env}-pipe-{friendly}-{uid}-trigger`` rather
    than the old ``…-pipe-{id[:8]}-trigger``, so reconstructing from the id
    alone would address a queue that does not exist).

    Fall back to reconstruction only when the manifest lacks the ARNs (legacy
    rows deployed before the manifest carried them). The fallback routes through
    the SAME shared builder the provisioner uses, with the pipeline's friendly
    name, so it matches the live names.
    """
    prefix = get_env("RESOURCE_PREFIX", required=True)
    env = get_env("ENVIRONMENT", required=True)
    region = os.environ.get("AWS_REGION", "us-east-1")
    account = os.environ.get("ACCOUNT_ID", "")

    manifest_dict = getattr(pipeline, "resource_manifest", None)
    if manifest_dict:
        from domain.resource_manifest import ResourceManifest

        manifest = ResourceManifest.from_dict(manifest_dict)
        if manifest.sqs_queue_arn and manifest.trigger_lambda_arn:
            fn_name = manifest.trigger_lambda_arn.rsplit(":", 1)[-1]
            return manifest.sqs_queue_arn, fn_name

    # Fallback: reconstruct the name the same way the provisioner does, using
    # the friendly name so create/toggle address the same resource.
    from shared_utilities.resource_naming import (
        LAMBDA_FUNCTION_NAME_MAX_LENGTH,
        SQS_QUEUE_NAME_MAX_LENGTH,
        build_pipeline_resource_name,
    )

    pipeline_id = pipeline.pipeline_id
    pipeline_name = getattr(pipeline, "name", "") or ""
    queue_name = build_pipeline_resource_name(
        prefix,
        env,
        "pipe",
        pipeline_id,
        pipeline_name,
        "trigger",
        max_length=SQS_QUEUE_NAME_MAX_LENGTH,
    )
    fn_name = build_pipeline_resource_name(
        prefix,
        env,
        "pipe",
        pipeline_id,
        pipeline_name,
        "trigger",
        max_length=LAMBDA_FUNCTION_NAME_MAX_LENGTH,
    )
    queue_arn = f"arn:aws:sqs:{region}:{account}:{queue_name}"
    return queue_arn, fn_name


def _resolve_ordered_queue_arn(pipeline: Any) -> str:
    """Return the FIFO queue ARN of the pipeline's ordered stage, or ``""``.

    A pipeline with an ordered trigger has a second mapping on the same trigger
    Lambda, reading its FIFO queue. Only the manifest records that
    queue; a pipeline without one has no ordered stage to switch.
    """
    manifest_dict = getattr(pipeline, "resource_manifest", None)
    if not manifest_dict:
        return ""
    from domain.resource_manifest import ResourceManifest

    return ResourceManifest.from_dict(manifest_dict).fifo_queue_arn or ""


def _toggle(pipeline_id: str, *, enabled: bool):
    """Core enable/disable logic shared by both endpoints.

    1. Fetch the pipeline; 404 if missing.
    2. Toggle the live ESM first (the operation that actually matters).
    3. If the ESM is PENDING, return 409 without touching the stored flag.
    4. Otherwise persist the intent (``active`` flag + rotated ``version_token``).
    5. Return 200 with the new state and ESM metadata.
    """
    ctx = get_current_context()
    repo = _get_repository()

    pipeline = repo.get(ctx.tenant_id, pipeline_id)
    if pipeline is None:
        raise NotFoundError(f"Pipeline {pipeline_id} not found")

    # One decision point: enable/disable requires an ``edit`` grant.
    authorize("edit", pipeline)

    queue_arn, fn_name = _resolve_trigger_target(pipeline)
    result = set_event_source_enabled(
        _get_lambda_client(),
        queue_arn=queue_arn,
        function_name=fn_name,
        enabled=enabled,
    )
    # The ordered stage's gate mapping follows the same switch, so a disabled
    # pipeline buffers on both queues and an enabled one drains both. The deploy
    # aligns both mappings to the stored flag; switching only the standard one
    # here would leave the gate disabled after an enable, and ordered records
    # would wait on a queue nothing reads until its retention expired.
    ordered_queue_arn = _resolve_ordered_queue_arn(pipeline)
    ordered_result = (
        set_event_source_enabled(
            _get_lambda_client(),
            queue_arn=ordered_queue_arn,
            function_name=fn_name,
            enabled=enabled,
        )
        if ordered_queue_arn
        else None
    )

    logger.info(
        "ESM toggle attempted",
        extra={
            "pipeline_id": pipeline_id,
            "enabled": enabled,
            "esm_status": result.status.value,
            "ordered_esm_status": ordered_result.status.value if ordered_result else None,
        },
    )

    # Either mapping mid-transition: report it without touching the stored flag.
    # A retry is safe because a mapping already in the desired state is a no-op.
    if result.status is ToggleStatus.PENDING or (
        ordered_result is not None and ordered_result.status is ToggleStatus.PENDING
    ):
        return error_response(
            status_code=409,
            code="PIPE_TRIGGER_PENDING",
            message=(
                f"Pipeline {pipeline_id} trigger ESM is mid-transition; "
                "retry once the transition completes."
            ),
        )

    # Persist the intent flag (even when NOT_FOUND — DRAFT pipelines record
    # desired state so the deploy step can create the ESM correctly).
    # The ESM has ALREADY been switched, so the flag must follow it: a conflict
    # (a deploy finished, or another edit landed, since the read above) is
    # resolved by re-reading and re-applying the one field this route owns rather
    # than failing and leaving the flag disagreeing with the live ESM.
    for attempt in range(_TOGGLE_WRITE_ATTEMPTS):
        pipeline.active = enabled
        try:
            # Rotates the token in the same conditional write (compare-and-swap),
            # which also invalidates any in-flight deploy.
            repo.update(ctx.tenant_id, pipeline, new_version_token=uuid.uuid4().hex)
            break
        except repo.ConditionalCheckFailed:
            fresh = repo.get(ctx.tenant_id, pipeline_id)
            if fresh is None:
                raise NotFoundError(f"Pipeline {pipeline_id} not found") from None
            if attempt == _TOGGLE_WRITE_ATTEMPTS - 1:
                return error_response(
                    status_code=409,
                    code="PIPE_022",
                    message=(
                        f"Pipeline {pipeline_id} kept changing while its active flag was "
                        "being saved; retry."
                    ),
                )
            pipeline = fresh
    publish_event(
        PipelineToggled(
            pipeline_id=pipeline_id,
            tenant_id=ctx.tenant_id,
            active=enabled,
            toggled_by=ctx.user_id,
        )
    )

    trigger: dict[str, Any] = {
        "esm_status": result.status.value,
        "esm_uuid": result.uuid,
    }
    if ordered_result is not None:
        trigger["ordered"] = {
            "esm_status": ordered_result.status.value,
            "esm_uuid": ordered_result.uuid,
        }

    return json_response(
        data={
            "pipeline_id": pipeline_id,
            "active": enabled,
            "trigger": trigger,
        },
        status_code=200,
    )


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_toggle_pipeline_routes(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/{pipelineId}/disable and /enable routes.

    Both routes must be registered **before** the generic
    ``/pipelines/{pipelineId}`` routes so APIGatewayRestResolver resolves
    the more specific sub-paths first.
    """

    @app.post("/pipelines/<pipelineId>/disable")
    @tracer.capture_method
    def disable_pipeline(pipelineId: str):
        """Disable the pipeline by pausing its SQS→Lambda ESMs (standard and ordered).

        Events accumulate on the queue (buffered) while the ESM is disabled.
        """
        return _toggle(pipelineId, enabled=False)

    @app.post("/pipelines/<pipelineId>/enable")
    @tracer.capture_method
    def enable_pipeline(pipelineId: str):
        """Enable the pipeline by resuming its SQS→Lambda ESMs (standard and ordered).

        Any messages buffered on the queue drain in order.
        """
        return _toggle(pipelineId, enabled=True)
