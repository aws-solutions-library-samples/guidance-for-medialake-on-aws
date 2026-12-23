"""POST /pipelines/{pipelineId}/deploy — Redeploy an existing pipeline.

Acquires an optimistic lock on the pipeline, async-invokes the Deploy
Lambda with ``action=deploy``, and returns **202 Accepted** with the
rotated ``version_token``. The existing ``resource_manifest`` is
preserved on the row so the Deploy Lambda can diff against it.

Lock conflicts (``status ∉ {DRAFT, DEPLOYED, FAILED}`` or a lost race on
the conditional write) surface as **409** with the stable error code
``PIPE_LOCK_CONFLICT`` so the frontend can render consistent messaging.

"""

from __future__ import annotations

import json
import os
import uuid

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import InternalServerError
from domain.models import DeploymentStatus
from infra.authorization import authorize

try:
    from routes._run_as import require_run_as_authority
except ImportError:  # pragma: no cover — direct-module import path in tests
    from ._run_as import require_run_as_authority
from infra.repositories import PipelineRepository

from shared_utilities import error_response, get_current_context, json_response
from shared_utilities.activity import user_label
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
tracer = Tracer()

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
    """Return a boto3 Lambda client for async-invoking the Deploy Lambda."""
    global _lambda_client
    if _lambda_client is None:
        _lambda_client = boto3.client("lambda")
    return _lambda_client


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Statuses from which a redeploy is allowed. Any other status
# (INITIALIZING / PROVISIONING / DELETING / sub-stages) means the
# pipeline is mid-transition and the request is rejected with
# PIPE_LOCK_CONFLICT.
_ALLOWED_REDEPLOY_STATUSES: frozenset[DeploymentStatus] = frozenset(
    {
        DeploymentStatus.DRAFT,
        DeploymentStatus.DEPLOYED,
        DeploymentStatus.FAILED,
    }
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _lock_conflict_response(pipeline_id: str, current_status: str):
    """Build the canonical 409 body for a lock conflict."""
    return error_response(
        status_code=409,
        code="PIPE_LOCK_CONFLICT",
        message=(
            f"Pipeline {pipeline_id} is {current_status}; redeploy is only"
            " allowed from DRAFT, DEPLOYED, or FAILED."
        ),
    )


def _async_invoke_deploy_lambda(
    *,
    pipeline_id: str,
    tenant_id: str,
    version_token: str,
    user_id: str | None,
) -> None:
    """Async-invoke the Deploy Lambda with ``action=deploy``."""
    function_arn = os.environ.get("DEPLOY_PIPELINE_FN_ARN", "")
    if not function_arn:
        logger.error(
            "DEPLOY_PIPELINE_FN_ARN not configured",
            extra={"pipeline_id": pipeline_id},
        )
        raise InternalServerError("Deploy Lambda is not configured")

    payload = {
        "action": "deploy",
        "pipeline_id": pipeline_id,
        "tenant_id": tenant_id,
        "version_token": version_token,
        "user_id": user_id or "",
        # Who asked, by name: the worker has no request context to label its events.
        "user_label": user_label(get_current_context()),
    }
    client = _get_lambda_client()
    client.invoke(
        FunctionName=function_arn,
        InvocationType="Event",
        Payload=json.dumps(payload).encode("utf-8"),
    )

    logger.info(
        "Deploy Lambda async-invoked for redeploy",
        extra={
            "pipeline_id": pipeline_id,
            "tenant_id": tenant_id,
            "version_token": version_token,
        },
    )


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_redeploy_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/{pipelineId}/deploy on the given resolver.

    This route MUST be registered **before** the generic
    ``/pipelines/{pipelineId}`` routes so APIGatewayRestResolver's
    longest-match ordering resolves it first.
    """

    @app.post("/pipelines/<pipelineId>/deploy")
    @tracer.capture_method
    def redeploy_pipeline(pipelineId: str):
        ctx = get_current_context()
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if pipeline is None:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: deploying requires a ``deploy`` grant.
        authorize("deploy", pipeline)
        # A deploy puts the saved steps to work with the run-as's access (and writes the
        # run-as onto the node role), so the deployer must be able to lend that access.
        require_run_as_authority(ctx, pipeline, "deploy this pipeline")

        if pipeline.status not in _ALLOWED_REDEPLOY_STATUSES:
            logger.info(
                "Redeploy rejected — pipeline is mid-transition",
                extra={
                    "pipeline_id": pipelineId,
                    "current_status": pipeline.status.value,
                },
            )
            return _lock_conflict_response(pipelineId, pipeline.status.value)

        new_token = uuid.uuid4().hex
        try:
            repo.conditional_update_status(
                tenant_id=ctx.tenant_id,
                pipeline_id=pipelineId,
                expected_token=pipeline.version_token or "",
                expected_status=pipeline.status.value,
                new_status=DeploymentStatus.INITIALIZING.value,
                new_version_token=new_token,
            )
        except repo.ConditionalCheckFailed:
            logger.info(
                "Redeploy rejected — lost lock race",
                extra={"pipeline_id": pipelineId},
            )
            return _lock_conflict_response(pipelineId, pipeline.status.value)

        try:
            _async_invoke_deploy_lambda(
                pipeline_id=pipelineId,
                tenant_id=ctx.tenant_id,
                version_token=new_token,
                user_id=ctx.user_id,
            )
        except InternalServerError:
            # Missing config — flip to FAILED so the operator can retry.
            repo.update_status(ctx.tenant_id, pipelineId, DeploymentStatus.FAILED.value)
            raise
        except Exception:
            logger.exception(
                "Failed to async-invoke Deploy Lambda for redeploy",
                extra={"pipeline_id": pipelineId},
            )
            repo.update_status(ctx.tenant_id, pipelineId, DeploymentStatus.FAILED.value)
            raise InternalServerError("Failed to start pipeline redeployment") from None

        return json_response(
            data={
                "pipeline_id": pipelineId,
                "status": DeploymentStatus.INITIALIZING.value,
                "version_token": new_token,
            },
            status_code=202,
        )
