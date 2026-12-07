"""POST /pipelines/executions/{executionId}/resume — Resume a failed execution.

Continues the SAME execution from its failed step via native Step Functions
``RedriveExecution`` (no new execution). Eligible only for a resume-eligible
terminal status (failed/timed_out/aborted) still within the 14-day SFN redrive
window; eligibility is decided by ``domain.redrive``.

"""

from __future__ import annotations

import os
import time
from datetime import datetime

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.redrive import RedriveError, RedriveMode, validate_redrive
from infra.authorization import authorize_pipeline_id
from infra.repositories import ExecutionRepository

from shared_utilities import get_current_context, json_response
from shared_utilities.events import publish_detail
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
tracer = Tracer()

_exec_repository: ExecutionRepository | None = None
_sfn_client = None


def _get_exec_repository() -> ExecutionRepository:
    global _exec_repository
    if _exec_repository is None:
        _exec_repository = ExecutionRepository(os.environ["EXECUTIONS_TABLE_NAME"])
    return _exec_repository


def _get_sfn_client():
    global _sfn_client
    if _sfn_client is None:
        _sfn_client = boto3.client("stepfunctions")
    return _sfn_client


def register_resume_execution_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/executions/{executionId}/resume route."""

    @app.post("/pipelines/executions/<executionId>/resume")
    @tracer.capture_method
    def resume_execution(executionId: str):
        """Resume the SAME execution from its failed step (native SFN redrive).

        Unlike Re-run (``/retry``), Resume does not create a new execution — the
        original re-enters ``running`` and only its unsuccessful states re-run.
        """
        ctx = get_current_context()
        exec_repo = _get_exec_repository()

        execution = exec_repo.get_execution(ctx.tenant_id, executionId)
        if not execution:
            raise NotFoundError(f"Execution {executionId} not found")

        # One decision point: resume (re-drive) requires an
        # ``abort_redrive`` grant on the execution's pipeline.
        authorize_pipeline_id("abort_redrive", ctx.tenant_id, execution.pipeline_id)

        # Domain decides eligibility: resume-eligible terminal status AND within
        # the 14-day SFN redrive window.
        age_seconds = _execution_age_seconds(execution.start_time)
        try:
            validate_redrive(execution.status, RedriveMode.RESUME, age_seconds)
        except RedriveError as exc:
            raise BadRequestError(str(exc)) from exc

        if not execution.execution_arn:
            raise BadRequestError(f"Execution {executionId} has no execution ARN; cannot resume")

        sfn_client = _get_sfn_client()
        response = sfn_client.redrive_execution(executionArn=execution.execution_arn)

        logger.info(
            "Execution resumed (native redrive)",
            extra={
                "execution_id": executionId,
                "execution_arn": execution.execution_arn,
                "redrive_count": response.get("redriveCount"),
            },
        )

        # Every re-drive/resume/abort is auditable.
        _emit_audit("resume", executionId, ctx.tenant_id, ctx.user_id)

        return json_response(
            data={
                "execution_id": executionId,
                "execution_arn": execution.execution_arn,
                "mode": "resume",
            },
            status_code=202,
        )


def _execution_age_seconds(start_time: str) -> float:
    """Age of an execution from its ISO start_time (best-effort; 0 if unparseable)."""
    if not start_time:
        return 0.0
    try:
        started = datetime.fromisoformat(start_time.replace("Z", "+00:00"))
        return max(0.0, time.time() - started.timestamp())
    except (ValueError, TypeError):
        return 0.0


def _emit_audit(action: str, execution_id: str, tenant_id: str, user_id: str) -> None:
    """Emit an audit event for a resume action (best-effort)."""
    try:
        from domain.authorization import redrive_audit_event

        detail = redrive_audit_event(
            action=action, execution_id=execution_id, tenant_id=tenant_id, user_id=user_id
        )
        publish_detail("media-lake.pipelines", "ExecutionRedriven", detail, tenant_id=tenant_id)
    except Exception:  # noqa: BLE001 — audit must not fail the action
        logger.exception("Failed to emit resume audit event")
