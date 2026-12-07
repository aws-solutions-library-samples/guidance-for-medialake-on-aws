"""POST /pipelines/executions/{executionId}/retry — Retry a failed execution.

Start-path convergence: a re-run **is a start** — this
route validates eligibility and replays the run's original triggering event
through the pipeline's trigger worker, pinning the as-ran version ARN when
requested. It never calls ``sfn:StartExecution`` itself.

The replayed event comes from the trigger payload the trigger worker persisted
for the original run (``Execution.trigger_input_uri`` → S3 ``_raw``), falling
back to an inline ``trigger_input`` and finally to a flagged minimal event.
See ``infra.trigger_enqueue.build_rerun_trigger_event``.

"""

from __future__ import annotations

import os
import time
from datetime import datetime

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.execution_ids import rerun_execution_id
from domain.redrive import (
    DefinitionChoice,
    RedriveError,
    RedriveMode,
    validate_redrive,
)
from infra.authorization import authorize_pipeline_id
from infra.repositories import ExecutionRepository, PipelineRepository
from infra.trigger_enqueue import (
    TriggerEnqueueError,
    build_rerun_trigger_event,
    enqueue_trigger_event,
)

from shared_utilities import get_current_context, json_response
from shared_utilities.events import publish_detail
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
tracer = Tracer()

# ---------------------------------------------------------------------------
# Lazy initialization
# ---------------------------------------------------------------------------

_exec_repository: ExecutionRepository | None = None
_pipe_repository: PipelineRepository | None = None


def _get_exec_repository() -> ExecutionRepository:
    global _exec_repository
    if _exec_repository is None:
        _exec_repository = ExecutionRepository(os.environ["EXECUTIONS_TABLE_NAME"])
    return _exec_repository


def _get_pipe_repository() -> PipelineRepository:
    global _pipe_repository
    if _pipe_repository is None:
        _pipe_repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _pipe_repository


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_retry_execution_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/executions/{executionId}/retry route."""

    @app.post("/pipelines/executions/<executionId>/retry")
    @tracer.capture_method
    def retry_execution(executionId: str):
        """Retry a failed execution.

        Fetches the original execution, verifies it is in FAILED state,
        retrieves the pipeline's state machine ARN, starts a new SFN
        execution with the original input, and returns the new execution
        details.
        """
        ctx = get_current_context()
        exec_repo = _get_exec_repository()

        # Fetch original execution
        execution = exec_repo.get_execution(ctx.tenant_id, executionId)
        if not execution:
            raise NotFoundError(f"Execution {executionId} not found")

        # One decision point: re-drive requires an
        # ``abort_redrive`` grant on the execution's pipeline.
        authorize_pipeline_id("abort_redrive", ctx.tenant_id, execution.pipeline_id)

        # Re-run (new linked execution) is valid for ANY terminal status;
        # eligibility is enforced by the domain rules (Resume mode is handled by
        # the dedicated resume path — see domain.redrive.offered_modes).
        age_seconds = _execution_age_seconds(execution.start_time)
        try:
            validate_redrive(execution.status, RedriveMode.RERUN, age_seconds)
        except RedriveError as exc:
            raise BadRequestError(str(exc)) from exc

        # Definition choice: re-run against the AS-RAN snapshot (the exact
        # pinned version that executed) or the CURRENT pipeline definition. Default
        # to as-ran so a re-run faithfully reproduces the original unless the user
        # explicitly opts into the current (possibly edited) definition.
        definition_choice = _read_definition_choice()

        # Fetch pipeline to get the current state machine ARN.
        pipe_repo = _get_pipe_repository()
        pipeline = pipe_repo.get(ctx.tenant_id, execution.pipeline_id)
        if not pipeline:
            raise NotFoundError(f"Pipeline {execution.pipeline_id} not found")

        # Select the target: the pinned as-ran version ARN, or the current ARN.
        if definition_choice == DefinitionChoice.AS_RAN and execution.sfn_version_arn:
            target_arn = execution.sfn_version_arn
        else:
            # Fall back to current when as-ran was requested but no version was
            # pinned (pre-snapshot runs) — reproducing the original graph is then
            # best-effort; the UI's diff warning covers the visible difference.
            definition_choice = DefinitionChoice.CURRENT
            target_arn = pipeline.state_machine_arn

        if not target_arn:
            raise BadRequestError(f"Pipeline {execution.pipeline_id} has no deployed state machine")

        # A re-run is a start: re-enqueue the persisted (secret-free)
        # trigger input through the trigger worker, pinning the chosen
        # definition via state_machine_arn_override so Re-run reproduces the
        # original without any API-side StartExecution.
        new_execution_id = rerun_execution_id(execution.pipeline_id)
        # Replay the ORIGINAL triggering envelope when the run's persisted
        # trigger payload is still resolvable, so the trigger worker rebuilds the
        # first node's input.json from the same fields the original run used.
        #
        # Unresolved-referent note: when neither the original envelope nor
        # an inline payload resolves, the run still starts (the trigger worker
        # reconstructs what it can from input_subjects) and we surface a flag rather
        # than hard-blocking. The flag is NOT gated on input_subjects — a lossy
        # replay is worth warning about whether or not assets were recorded.
        event, trigger_input_unresolved = build_rerun_trigger_event(
            tenant_id=ctx.tenant_id,
            pipeline_id=execution.pipeline_id,
            execution=execution,
            directives={
                "execution_name": new_execution_id,
                "state_machine_arn_override": target_arn,
                "re_driven_from": executionId,
                "triggered_by": ctx.user_id,
            },
        )
        try:
            enqueue_trigger_event(pipeline, event)
        except TriggerEnqueueError as exc:
            raise BadRequestError(str(exc)) from exc

        logger.info(
            "Execution re-run enqueued through trigger worker",
            extra={
                "re_driven_from": executionId,
                "new_execution_id": new_execution_id,
                "pipeline_id": execution.pipeline_id,
                "definition_choice": definition_choice.value,
            },
        )

        # Every re-drive/resume/abort is auditable.
        _emit_redrive_audit("rerun", executionId, ctx.tenant_id, ctx.user_id, new_execution_id)

        return json_response(
            data={
                "execution_id": new_execution_id,
                "re_driven_from": executionId,
                "pipeline_id": execution.pipeline_id,
                "definition_choice": definition_choice.value,
                "queued": True,
                # Flag when the original trigger input could not be
                # replayed (the pipeline trigger reconstructs it) so the UI can
                # note the run may differ from the original.
                "trigger_input_unresolved": trigger_input_unresolved,
            },
            status_code=202,
        )

    def _read_definition_choice() -> DefinitionChoice:
        """Read the optional ``definition_choice`` from the request body.

        Body is optional; defaults to AS_RAN. Any unrecognized value falls back
        to AS_RAN rather than erroring (the caller can only pick between the two).
        """
        try:
            body = app.current_event.json_body or {}
        except Exception:  # noqa: BLE001 — empty/no body is valid
            return DefinitionChoice.AS_RAN
        raw = str(body.get("definition_choice", "")).lower()
        return (
            DefinitionChoice.CURRENT
            if raw == DefinitionChoice.CURRENT.value
            else DefinitionChoice.AS_RAN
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


def _emit_redrive_audit(
    action: str, execution_id: str, tenant_id: str, user_id: str, new_execution_id: str
) -> None:
    """Emit an audit event for a re-drive/resume/abort action (best-effort)."""
    try:
        from domain.authorization import redrive_audit_event

        detail = redrive_audit_event(
            action=action, execution_id=execution_id, tenant_id=tenant_id, user_id=user_id
        )
        detail["newExecutionId"] = new_execution_id
        publish_detail("media-lake.pipelines", "ExecutionRedriven", detail, tenant_id=tenant_id)
    except Exception:  # noqa: BLE001 — audit must not fail the action
        logger.exception("Failed to emit re-drive audit event")
