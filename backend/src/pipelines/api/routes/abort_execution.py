"""POST /pipelines/executions/{executionId}/abort — Abort a running execution.

Stops a ``running`` execution via native Step Functions ``StopExecution``; it
transitions to ``aborted`` and becomes re-drive-eligible (terminal). Only a
running execution can be aborted — eligibility is decided by ``domain.redrive``.

"""

from __future__ import annotations

import os

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.redrive import is_abort_eligible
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


def register_abort_execution_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/executions/{executionId}/abort route."""

    @app.post("/pipelines/executions/<executionId>/abort")
    @tracer.capture_method
    def abort_execution(executionId: str):
        """Abort a running execution (native SFN StopExecution → aborted)."""
        ctx = get_current_context()
        exec_repo = _get_exec_repository()

        execution = exec_repo.get_execution(ctx.tenant_id, executionId)
        if not execution:
            raise NotFoundError(f"Execution {executionId} not found")

        # One decision point: aborting requires an
        # ``abort_redrive`` grant on the execution's pipeline.
        authorize_pipeline_id("abort_redrive", ctx.tenant_id, execution.pipeline_id)

        # Abort applies ONLY to running executions; re-drive is the
        # complement (terminal only).
        if not is_abort_eligible(execution.status):
            raise BadRequestError(
                f"{execution.status.value} is not abortable (only running executions can be aborted)"
            )

        if not execution.execution_arn:
            raise BadRequestError(f"Execution {executionId} has no execution ARN; cannot abort")

        sfn_client = _get_sfn_client()
        sfn_client.stop_execution(
            executionArn=execution.execution_arn,
            cause=f"Aborted by user {ctx.user_id}",
        )

        logger.info(
            "Execution aborted",
            extra={"execution_id": executionId, "execution_arn": execution.execution_arn},
        )

        # Abort cascade: stop in-flight child executions
        # spawned by this execution's invoke-pipeline steps. Best-effort and
        # idempotent — a child already terminal is a no-op; nested children
        # cascade recursively when THEIR terminal (aborted) event bridges
        # through the same path. Every attempt is logged.
        _cascade_abort_children(ctx.tenant_id, executionId, sfn_client, exec_repo)

        # The execution transitions to `aborted` via the SFN status event path
        # (the event processor writes the terminal status); the WebSocket fan-out
        # then updates the list/canvas live. Emit the audit for the user action.
        _emit_audit("abort", executionId, ctx.tenant_id, ctx.user_id)

        return json_response(
            data={"execution_id": executionId, "status": "aborting"},
            status_code=202,
        )


def _cascade_abort_children(
    tenant_id: str,
    execution_id: str,
    sfn_client,
    exec_repo: ExecutionRepository,
) -> None:
    """Abort in-flight child executions spawned by this execution.

    Looks up pending sub-pipeline jobs (the invoke-pipeline node registers a
    ``media-lake.nodes`` pending job whose metadata carries
    ``parent_execution_id``/``child_execution_id``) and issues StopExecution
    on each child. Best-effort: a failure to stop one child never aborts the
    cascade for the rest; every attempt is logged. Idempotent: an
    already-terminal child's StopExecution is a no-op on our side.

    Recursion: each aborted child's own terminal event re-enters this route's
    machinery via the abort semantics (its own pending sub-pipeline jobs are
    swept when ITS abort is processed), so nested composition drains fully.
    """
    import json

    pending_jobs_table = os.environ.get("PENDING_JOBS_TABLE", "")
    if not pending_jobs_table:
        logger.info("PENDING_JOBS_TABLE not configured; skipping child abort cascade")
        return

    try:
        table = boto3.resource("dynamodb").Table(pending_jobs_table)
        resp = table.query(
            KeyConditionExpression=("PK = :pk AND begins_with(SK, :sk_prefix)"),
            ExpressionAttributeValues={
                ":pk": f"TENANT#{tenant_id}",
                ":sk_prefix": "JOB#media-lake.nodes#",
            },
        )
        jobs = resp.get("Items", [])
    except Exception:  # noqa: BLE001 — cascade is best-effort
        logger.exception("Failed to query pending sub-pipeline jobs for abort cascade")
        return

    for job in jobs:
        metadata = job.get("metadata", "{}")
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except (json.JSONDecodeError, TypeError):
                metadata = {}
        if not isinstance(metadata, dict):
            continue
        if metadata.get("node") != "invoke-pipeline":
            continue
        if metadata.get("parent_execution_id") != execution_id:
            continue
        if not metadata.get("propagate_abort", True):
            continue

        child_execution_id = str(metadata.get("child_execution_id") or "")
        if not child_execution_id:
            continue

        try:
            child = exec_repo.get_execution(tenant_id, child_execution_id)
            if child is None or not child.execution_arn:
                logger.info(
                    "Abort cascade: child execution not found or not started yet",
                    extra={"child_execution_id": child_execution_id},
                )
                continue
            if not is_abort_eligible(child.status):
                # Already terminal — idempotent no-op.
                continue
            sfn_client.stop_execution(
                executionArn=child.execution_arn,
                cause=f"Aborted by parent execution {execution_id} (cascade)",
            )
            logger.info(
                "Abort cascade: child execution stopped",
                extra={
                    "parent_execution_id": execution_id,
                    "child_execution_id": child_execution_id,
                },
            )
        except Exception:  # noqa: BLE001 — one child never aborts the rest
            logger.exception(
                "Abort cascade: failed to stop child execution (continuing)",
                extra={"child_execution_id": child_execution_id},
            )


def _emit_audit(action: str, execution_id: str, tenant_id: str, user_id: str) -> None:
    """Emit an audit event for an abort action (best-effort)."""
    try:
        from domain.authorization import redrive_audit_event

        detail = redrive_audit_event(
            action=action, execution_id=execution_id, tenant_id=tenant_id, user_id=user_id
        )
        publish_detail("media-lake.pipelines", "ExecutionAborted", detail, tenant_id=tenant_id)
    except Exception:  # noqa: BLE001 — audit must not fail the action
        logger.exception("Failed to emit abort audit event")
