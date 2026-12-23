"""DELETE /pipelines/{pipelineId} — Synchronous or async pipeline teardown.

Two flows:

* **No deployed resources** (``state_machine_arn`` is empty AND
  ``lambda_arns`` is empty) — delete the record synchronously and
  return **204 No Content**.
* **Deployed resources present** — conditional-update to
  ``status=DELETING`` with a fresh ``version_token`` and async-invoke
  the Deploy Lambda with ``action=undeploy, final_status=deleted``.
  Return **202 Accepted**.

Already-deleting pipelines return **409** with ``PIPE_LOCK_CONFLICT``.
Lock races on the conditional update also surface as 409.

"""

from __future__ import annotations

import json
import os
import uuid

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import InternalServerError
from domain.events import PipelineDeleted
from domain.models import DeploymentStatus
from infra.authorization import authorize
from infra.repositories import PipelineRepository

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    no_content_response,
)
from shared_utilities.activity import user_label
from shared_utilities.events import publish_event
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
# Helpers
# ---------------------------------------------------------------------------


def _lock_conflict_response(pipeline_id: str, current_status: str):
    """Build the canonical 409 body for a lock conflict."""
    return error_response(
        status_code=409,
        code="PIPE_LOCK_CONFLICT",
        message=(f"Pipeline {pipeline_id} is already {current_status}; a delete is in progress."),
    )


def _async_invoke_undeploy(
    *,
    pipeline_id: str,
    tenant_id: str,
    version_token: str,
    user_id: str | None,
) -> None:
    """Async-invoke the Deploy Lambda with ``action=undeploy``."""
    function_arn = os.environ.get("DEPLOY_PIPELINE_FN_ARN", "")
    if not function_arn:
        logger.error(
            "DEPLOY_PIPELINE_FN_ARN not configured",
            extra={"pipeline_id": pipeline_id},
        )
        raise InternalServerError("Deploy Lambda is not configured")

    payload = {
        "action": "undeploy",
        "pipeline_id": pipeline_id,
        "tenant_id": tenant_id,
        "version_token": version_token,
        "final_status": "deleted",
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
        "Deploy Lambda async-invoked for undeploy",
        extra={
            "pipeline_id": pipeline_id,
            "tenant_id": tenant_id,
            "version_token": version_token,
        },
    )


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_delete_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register DELETE /pipelines/{pipelineId} route on the given resolver."""

    @app.delete("/pipelines/<pipelineId>")
    @tracer.capture_method
    def delete_pipeline(pipelineId: str):
        ctx = get_current_context()
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if pipeline is None:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: deletion requires a ``delete`` grant.
        authorize("delete", pipeline)

        # Already deleting — 409 and bail.
        if pipeline.status == DeploymentStatus.DELETING:
            return _lock_conflict_response(pipelineId, pipeline.status.value)

        has_deployed_resources = bool(pipeline.state_machine_arn) or bool(pipeline.lambda_arns)

        # The delete is accepted from here on: drop the prompt binding rows now, so a
        # template uninstall that deletes the pipeline and then archives its prompt is
        # never refused. Best effort; the event reconciles.
        try:
            from routes._prompt_bindings import remove_bindings as _remove_bindings
        except ImportError:  # pragma: no cover — direct-module test path
            from ._prompt_bindings import remove_bindings as _remove_bindings

        _remove_bindings(
            ctx.tenant_id,
            pipelineId,
            pipeline.configuration.nodes if pipeline.configuration else [],
            None,
            user_id=ctx.user_id,
        )

        # Synchronous delete path — draft-only pipelines with no side-effects.
        if not has_deployed_resources:
            repo.delete(ctx.tenant_id, pipelineId, deleted_by=ctx.user_id)

            logger.info(
                "Pipeline deleted synchronously (no deployed resources)",
                extra={"pipeline_id": pipelineId, "tenant_id": ctx.tenant_id},
            )

            publish_event(
                PipelineDeleted(
                    pipeline_id=pipelineId,
                    tenant_id=ctx.tenant_id,
                    deleted_by=ctx.user_id,
                )
            )
            return no_content_response()

        # Async undeploy path — acquire lock, invoke Deploy Lambda.
        new_token = uuid.uuid4().hex
        try:
            repo.conditional_update_status(
                tenant_id=ctx.tenant_id,
                pipeline_id=pipelineId,
                expected_token=pipeline.version_token or "",
                expected_status=pipeline.status.value,
                new_status=DeploymentStatus.DELETING.value,
                new_version_token=new_token,
            )
        except repo.ConditionalCheckFailed:
            logger.info(
                "Delete rejected — lost lock race",
                extra={"pipeline_id": pipelineId},
            )
            return _lock_conflict_response(pipelineId, pipeline.status.value)

        try:
            _async_invoke_undeploy(
                pipeline_id=pipelineId,
                tenant_id=ctx.tenant_id,
                version_token=new_token,
                user_id=ctx.user_id,
            )
        except InternalServerError:
            # Missing config — flip to FAILED.
            repo.update_status(ctx.tenant_id, pipelineId, DeploymentStatus.FAILED.value)
            raise
        except Exception:
            logger.exception(
                "Failed to async-invoke Deploy Lambda for undeploy",
                extra={"pipeline_id": pipelineId},
            )
            repo.update_status(ctx.tenant_id, pipelineId, DeploymentStatus.FAILED.value)
            raise InternalServerError("Failed to start pipeline deletion") from None

        return json_response(
            data={
                "pipeline_id": pipelineId,
                "status": DeploymentStatus.DELETING.value,
                "version_token": new_token,
            },
            status_code=202,
        )
