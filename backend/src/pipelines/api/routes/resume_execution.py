"""POST /pipelines/executions/{executionId}/resume — Resume a failed execution.

Continues the SAME execution from its failed step via native Step Functions
``RedriveExecution`` (no new execution). A redrive restarts at the state that failed
last. The compiler leaves a plain node's failure uncaught, so that state is the failed
node's own task: the node and everything after it run again, and the nodes that passed
keep their results.

Answers (the body's ``message`` says why):

* 202: the redrive was accepted.
* 400: the status is not resumable, the run is past the 14-day redrive window, or it has
  no execution ARN.
* 403: no ``abort_redrive`` grant on the pipeline.
* 404: no such execution, or Step Functions no longer holds it (the state machine was
  deleted or the history expired).
* 409: the run ended in a ``Fail`` state, which a resume would restart and fail at again
  (a wired failure output ran, ``fail-execution`` stopped it, or the pipeline was
  deployed before Resume restarted at the node), or Step Functions refuses the redrive.
  Re-run instead.

Eligibility is decided by ``domain.redrive``.
"""

from __future__ import annotations

import os
import time
from datetime import datetime

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from botocore.exceptions import ClientError
from domain.redrive import RedriveError, RedriveMode, resume_blocker, validate_redrive
from infra.authorization import authorize_pipeline_id
from infra.repositories import ExecutionRepository

from shared_utilities import get_current_context, json_response
from shared_utilities.events import publish_detail
from shared_utilities.exceptions import ConflictError, NotFoundError

logger = Logger(child=True)
tracer = Tracer()

# History is read newest first and stops at the epoch boundary. A run ends within a few
# events of its Fail state; the cap bounds the read when a Map aborts many iterations.
_HISTORY_PAGE_SIZE = 100
_HISTORY_MAX_PAGES = 10

# Step Functions answers these when it no longer holds the execution (its state machine
# was deleted, or the 90-day history expired) or the ARN is not one.
_GONE_CODES = frozenset({"ExecutionDoesNotExist", "InvalidArn", "StateMachineDoesNotExist"})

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
        """Resume the SAME execution at its failed node (native SFN redrive); 409 if it would fail again.

        Unlike Re-run (``/retry``), Resume does not create a new execution — the
        original re-enters ``running``; the failed node's task and the nodes after it
        run again, and the nodes that passed keep their results. A run that ended in
        a ``Fail`` state is refused with 409 and a pointer to Re-run.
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
        # Refuse a resume that cannot restart real work, instead of starting a run that
        # fails again at the same Fail state.
        try:
            blocker = resume_blocker(_current_epoch_events(sfn_client, execution.execution_arn))
            if blocker:
                raise ConflictError(f"Execution {executionId} cannot be resumed. {blocker}")
            response = sfn_client.redrive_execution(executionArn=execution.execution_arn)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in _GONE_CODES:
                raise NotFoundError(
                    f"Execution {executionId} cannot be resumed: Step Functions no longer "
                    "holds it (its state machine was deleted or its history expired). "
                    "Use Re-run instead."
                ) from exc
            if code in {"ExecutionNotRedrivable", "ValidationException"}:
                raise ConflictError(
                    f"Execution {executionId} cannot be resumed: Step Functions refused "
                    f"the redrive ({code}). Use Re-run instead."
                ) from exc
            raise

        # Read as running at once: the row would otherwise keep the failed attempt's
        # status and error until the redriven attempt's own terminal event.
        _mark_running(sfn_client, exec_repo, ctx.tenant_id, executionId, execution.execution_arn)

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


def _mark_running(sfn_client, exec_repo, tenant_id: str, execution_id: str, arn: str) -> None:
    """Move the run's row to ``running`` for the redrive Step Functions just accepted.

    ``RedriveExecution`` answers only a date, so the attempt number comes from
    ``DescribeExecution``. Best-effort: the redrive is already accepted, and the terminal
    event of the redriven attempt sets the final state whether or not this write lands.
    """
    try:
        count = sfn_client.describe_execution(executionArn=arn).get("redriveCount")
        if isinstance(count, int) and count > 0:
            exec_repo.mark_execution_resumed(tenant_id, execution_id, count)
    except Exception:  # noqa: BLE001 — the redrive is accepted; the terminal event settles the row
        logger.exception("Could not mark the resumed execution running")


def _current_epoch_events(sfn_client, execution_arn: str) -> list[dict]:
    """History events of the execution's current attempt, newest first."""
    events: list[dict] = []
    token: str | None = None
    for _ in range(_HISTORY_MAX_PAGES):
        kwargs: dict = {
            "executionArn": execution_arn,
            "reverseOrder": True,
            "maxResults": _HISTORY_PAGE_SIZE,
        }
        if token:
            kwargs["nextToken"] = token
        page = sfn_client.get_execution_history(**kwargs)
        events.extend(page.get("events", []))
        token = page.get("nextToken")
        if not token or any(
            e.get("type") in {"ExecutionStarted", "ExecutionRedriven"}
            for e in page.get("events", [])
        ):
            break
    return events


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
