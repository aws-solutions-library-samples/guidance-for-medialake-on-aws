"""POST /pipelines/executions/batch-retry — Batch retry failed executions.

Accepts up to 100 execution IDs, processes retries sequentially,
and returns a summary of results.

Start-path convergence: every bulk re-run is a start —
each entry validates then replays the run's original triggering event through
the pipeline's trigger worker; no API-side ``sfn:StartExecution``.

"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.execution_ids import rerun_execution_id
from domain.redrive import is_redrive_eligible
from infra.authorization import is_authorized
from infra.repositories import ExecutionRepository, PipelineRepository
from infra.trigger_enqueue import (
    TriggerEnqueueError,
    build_rerun_trigger_event,
    enqueue_trigger_event,
)
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.models import BaseRequest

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
# Pydantic request model
# ---------------------------------------------------------------------------


class BatchRetryRequest(BaseRequest):
    """Request body for POST /pipelines/executions/batch-retry."""

    execution_ids: list[str] = Field(..., min_length=1, max_length=100)


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_batch_retry_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/executions/batch-retry route."""

    @app.post("/pipelines/executions/batch-retry")
    @tracer.capture_method
    def batch_retry():
        """Retry up to 100 failed executions.

        Processes retries sequentially and returns a summary with
        total, succeeded, failed counts and per-execution results.
        """
        ctx = get_current_context()
        body = parse_request_body(app, BatchRetryRequest)

        exec_repo = _get_exec_repository()
        pipe_repo = _get_pipe_repository()

        results: list[dict] = []
        succeeded = 0
        failed = 0
        skipped = 0

        # Cache pipeline lookups to avoid repeated reads
        pipeline_cache: dict[str, object] = {}

        for exec_id in body.execution_ids:
            result = _retry_single(ctx.tenant_id, exec_id, exec_repo, pipe_repo, pipeline_cache)
            results.append(result)
            if result["status"] == "succeeded":
                succeeded += 1
            elif result["status"] == "skipped":
                # Ineligible (non-terminal) selections are skipped with a reason,
                # not counted as failures.
                skipped += 1
            else:
                failed += 1

        return json_response(
            data={
                "total": len(body.execution_ids),
                "succeeded": succeeded,
                "failed": failed,
                "skipped": skipped,
                "results": results,
            },
            status_code=200,
        )


def _retry_single(
    tenant_id: str,
    execution_id: str,
    exec_repo: ExecutionRepository,
    pipe_repo: PipelineRepository,
    pipeline_cache: dict,
) -> dict:
    """Attempt to retry a single execution. Returns a result dict."""
    try:
        execution = exec_repo.get_execution(tenant_id, execution_id)
        if not execution:
            return {
                "execution_id": execution_id,
                "status": "failed",
                "error": f"Execution {execution_id} not found",
            }

        # Re-run (bulk) is eligible for ANY terminal status, not
        # just FAILED — a user may re-run succeeded/timed_out/aborted runs too.
        if not is_redrive_eligible(execution.status):
            return {
                "execution_id": execution_id,
                "status": "skipped",
                "error": f"Execution is {execution.status.value} (not terminal); only terminal runs are re-drivable",
            }

        # Look up pipeline (with cache)
        pipeline_id = execution.pipeline_id
        if pipeline_id not in pipeline_cache:
            pipeline_cache[pipeline_id] = pipe_repo.get(tenant_id, pipeline_id)

        pipeline = pipeline_cache[pipeline_id]
        if not pipeline:
            return {
                "execution_id": execution_id,
                "status": "failed",
                "error": f"Pipeline {pipeline_id} not found",
            }

        # One decision point: each batch entry is individually
        # authorized — re-drive requires an ``abort_redrive`` grant on that
        # execution's pipeline. Denied entries fail (not skip) with a reason.
        if not is_authorized("abort_redrive", pipeline):
            return {
                "execution_id": execution_id,
                "status": "failed",
                "error": "Access denied: no grant for pipelines action 'abort_redrive'",
            }

        if not pipeline.state_machine_arn:
            return {
                "execution_id": execution_id,
                "status": "failed",
                "error": f"Pipeline {pipeline_id} has no deployed state machine",
            }

        new_execution_id = rerun_execution_id(pipeline_id)
        # Mirror the single-retry contract: link via re_driven_from and replay the
        # original triggering envelope (falling back to an inline persisted
        # payload) so bulk Re-run reproduces the run — enqueued through the
        # trigger worker, pinning the as-ran version when captured.
        target_arn = execution.sfn_version_arn or pipeline.state_machine_arn
        event, trigger_input_unresolved = build_rerun_trigger_event(
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            execution=execution,
            directives={
                "execution_name": new_execution_id,
                "state_machine_arn_override": target_arn,
                "re_driven_from": execution_id,
            },
        )
        try:
            enqueue_trigger_event(pipeline, event)
        except TriggerEnqueueError as exc:
            return {
                "execution_id": execution_id,
                "status": "failed",
                "error": str(exc),
            }

        logger.info(
            "Batch retry: execution re-run enqueued",
            extra={
                "original_execution_id": execution_id,
                "new_execution_id": new_execution_id,
            },
        )

        return {
            "execution_id": execution_id,
            "status": "succeeded",
            "new_execution_id": new_execution_id,
            # Surfaced per entry (mirrors the single-retry response) so a bulk
            # Re-run reports which entries could not replay their original input.
            "trigger_input_unresolved": trigger_input_unresolved,
        }

    except Exception as exc:
        logger.warning(
            "Batch retry: failed to retry execution",
            extra={"execution_id": execution_id, "error": str(exc)},
        )
        return {
            "execution_id": execution_id,
            "status": "failed",
            "error": str(exc),
        }
