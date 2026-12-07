"""POST /pipelines/{pipelineId}/test — Synchronously invoke the Deploy Lambda.

The Deploy Lambda handles the full ephemeral-test flow (graph-subset
extraction, ephemeral SFN creation, reuse of deployed Lambdas where
possible). The API route is intentionally thin — it forwards the
validated request payload to the Deploy Lambda via
``InvocationType='RequestResponse'`` and hands the decoded response
back to the caller. The synchronous invoke gives the UI the test
execution ARN immediately.

"""

from __future__ import annotations

import json
import os

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import InternalServerError
from infra.authorization import authorize
from infra.repositories import PipelineRepository
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import NotFoundError
from shared_utilities.models import BaseRequest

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
    """Return a boto3 Lambda client for synchronously invoking the Deploy Lambda."""
    global _lambda_client
    if _lambda_client is None:
        _lambda_client = boto3.client("lambda")
    return _lambda_client


# ---------------------------------------------------------------------------
# Pydantic request model
# ---------------------------------------------------------------------------


class TestPipelineRequest(BaseRequest):
    """Request body for POST /pipelines/{pipelineId}/test.

    ``start_from`` / ``stop_at`` allow partial-pipeline testing — the
    Deploy Lambda builds a BFS-forward subgraph from ``start_from`` and
    optionally terminates at ``stop_at``. When both are omitted the full
    pipeline is executed end-to-end. ``timeout_seconds`` caps the
    ephemeral state machine wall-clock.
    """

    test_payload: dict = Field(default_factory=dict)
    start_from: str | None = None
    stop_at: str | None = None
    timeout_seconds: int = Field(default=600, ge=30, le=900)


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_test_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/{pipelineId}/test on the given resolver."""

    @app.post("/pipelines/<pipelineId>/test")
    @tracer.capture_method
    def test_pipeline(pipelineId: str):
        ctx = get_current_context()
        body = parse_request_body(app, TestPipelineRequest)

        repo = _get_repository()
        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if pipeline is None:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: testing requires a ``test`` grant.
        authorize("test", pipeline)

        function_arn = os.environ.get("DEPLOY_PIPELINE_FN_ARN", "")
        if not function_arn:
            logger.error(
                "DEPLOY_PIPELINE_FN_ARN not configured",
                extra={"pipeline_id": pipelineId},
            )
            raise InternalServerError("Deploy Lambda is not configured")

        payload = {
            "action": "test",
            "pipeline_id": pipelineId,
            "tenant_id": ctx.tenant_id,
            "test_payload": body.test_payload,
            "start_from": body.start_from,
            "stop_at": body.stop_at,
            "timeout_seconds": body.timeout_seconds,
            "user_id": ctx.user_id or "",
        }

        client = _get_lambda_client()
        response = client.invoke(
            FunctionName=function_arn,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload).encode("utf-8"),
        )

        raw_payload = response.get("Payload")
        body_bytes = raw_payload.read() if hasattr(raw_payload, "read") else raw_payload or b""

        try:
            decoded = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        except json.JSONDecodeError:
            logger.exception(
                "Deploy Lambda returned non-JSON payload",
                extra={"pipeline_id": pipelineId},
            )
            raise InternalServerError("Deploy Lambda returned invalid payload") from None

        if response.get("FunctionError"):
            logger.error(
                "Deploy Lambda returned FunctionError",
                extra={
                    "pipeline_id": pipelineId,
                    "function_error": response.get("FunctionError"),
                    "deploy_response": decoded,
                },
            )
            raise InternalServerError(json.dumps({"deploy_error": decoded}, default=str))

        logger.info(
            "Pipeline test started",
            extra={
                "pipeline_id": pipelineId,
                "tenant_id": ctx.tenant_id,
                "execution_arn": decoded.get("execution_arn"),
            },
        )

        return json_response(data=decoded, status_code=202)
