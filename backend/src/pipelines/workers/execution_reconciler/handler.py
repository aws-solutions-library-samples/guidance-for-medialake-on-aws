"""Execution reconciler — repair incomplete step timelines against SFN.

The advance guard prevents duplication/clobber but NOT loss: a dropped
CloudWatch-Logs or EventBridge delivery can leave a terminal execution with a
step set that silently diverges from actual Step Functions history. This bounded
sweep is what makes the paradigm's "SFN-reconciled" claim real (SM-fidelity).

For a terminal execution whose persisted step set looks incomplete, it fetches
the authoritative SFN execution history (``GetExecutionHistory`` — used ONLY
here, on demand, never on the hot ingest path) and fills the gaps via the same
guarded lifecycle write, so the reconciliation is itself idempotent and
order-safe. In-flight executions started before step-ingest was wired are either
reconciled or accepted as legacy (no step timeline), never left ambiguous.

The SFN history source and the step repo are injected for testing.
"""

from __future__ import annotations

from typing import Any, Protocol

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.models import ExecutionStatus, NodeStatus, normalize_node_status

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Terminal execution statuses eligible for reconciliation.
_TERMINAL = {
    ExecutionStatus.SUCCEEDED.value,
    ExecutionStatus.FAILED.value,
    ExecutionStatus.TIMED_OUT.value,
    ExecutionStatus.ABORTED.value,
}


class SfnHistorySource(Protocol):
    """Fetches normalized step lifecycle entries from SFN execution history."""

    def get_step_states(self, execution_arn: str) -> list[dict[str, Any]]: ...


def looks_incomplete(
    execution: dict[str, Any],
    persisted_steps: set[tuple[str, int]],
) -> bool:
    """Heuristic: a terminal execution with no/too-few step rows looks incomplete.

    ``persisted_steps`` holds one ``(step_name, attempt)`` key per persisted row;
    ``attempt`` is the redrive epoch the row is keyed by.

    A terminal execution should have at least one step row; a failed one should
    have a record for its ``failed_state_name``. When the caller knows the
    execution's ``redrive_count`` (``DescribeExecution``'s ``redriveCount``), a
    table with no row for that epoch is incomplete too: after a Resume every
    step already has an epoch-0 row, so a missing epoch-1 row is otherwise
    invisible. Returns False for non-terminal executions (they are still
    legitimately populating).
    """
    if execution.get("status") not in _TERMINAL:
        return False
    if not persisted_steps:
        return True
    persisted_names = {name for name, _ in persisted_steps}
    failed_state = execution.get("failed_state_name")
    if failed_state and failed_state not in persisted_names:
        return True
    try:
        redrive_count = int(execution.get("redrive_count") or 0)
    except (TypeError, ValueError):
        redrive_count = 0
    return redrive_count > max(attempt for _, attempt in persisted_steps)


def reconcile_execution(
    execution: dict[str, Any],
    *,
    persisted_steps: set[tuple[str, int]],
    history_source: SfnHistorySource,
    apply_lifecycle,
) -> int:
    """Fill missing step rows for one execution from SFN history (idempotent).

    ``apply_lifecycle(step_name, status, epoch, attrs)`` is the guarded write
    (ExecutionRepository.advance_step_lifecycle bound to this execution). Only
    ``(state, redrive epoch)`` pairs absent from ``persisted_steps`` are written,
    so a redriven attempt whose row is missing is backfilled even when the step
    has a row for an earlier epoch. The guard makes even a redundant write safe.
    Returns the number of steps repaired.
    """
    execution_arn = execution.get("execution_arn", "")
    if not execution_arn:
        return 0
    repaired = 0
    for entry in history_source.get_step_states(execution_arn):
        step_name = entry.get("step_name")
        epoch = int(entry.get("epoch", 0) or 0)
        if not step_name or (step_name, epoch) in persisted_steps:
            continue
        try:
            status = normalize_node_status(entry.get("status", ""))
        except ValueError:
            continue
        attrs = {
            k: entry[k]
            for k in (
                "error_type",
                "error_message",
                "branch_taken",
                "item_count",
                # Ordering evidence — see execution_event_processor:
                # history-filled rows must be chain-verifiable.
                "source_event_id",
                "previous_source_event_id",
            )
            if k in entry
        }
        applied = apply_lifecycle(step_name, status, epoch, attrs)
        if applied:
            repaired += 1
    return repaired


def reconcile_terminal_execution(
    execution: dict[str, Any],
    *,
    repo,
    history_source: SfnHistorySource,
) -> int:
    """Reconcile a single terminal execution using the repo + SFN history."""
    tenant_id = execution["tenant_id"]
    execution_id = execution["execution_id"]
    existing = repo.list_step_executions(tenant_id, execution_id)
    persisted = {(s.step_name, int(s.attempt)) for s in existing}
    if not looks_incomplete(execution, persisted):
        return 0

    def _apply(step_name: str, status: NodeStatus, epoch: int, attrs: dict) -> bool:
        return repo.advance_step_lifecycle(
            tenant_id, execution_id, step_name, epoch, status=status, lifecycle_attrs=attrs
        )

    repaired = reconcile_execution(
        execution,
        persisted_steps=persisted,
        history_source=history_source,
        apply_lifecycle=_apply,
    )
    if repaired:
        logger.info(
            "Reconciled incomplete execution timeline",
            extra={"execution_id": execution_id, "repaired": repaired},
        )
    return repaired


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Entry point — reconcile a bounded batch of candidate executions.

    Event carries ``{"executions": [<execution dict>, ...]}`` (the bounded
    candidate set selected upstream). Production wiring resolves the repo + an
    SFN-backed history source; both are omitted here to keep the sweep's
    selection/scheduling (cron or targeted) a deployment concern.
    """
    import os  # noqa: PLC0415

    from infra.repositories import ExecutionRepository  # noqa: PLC0415
    from infra.sfn_history import SfnGetHistorySource  # production wiring  # noqa: PLC0415

    repo = ExecutionRepository(os.environ.get("EXECUTIONS_TABLE", ""))
    source = SfnGetHistorySource()
    total = 0
    for execution in event.get("executions", []):
        try:
            total += reconcile_terminal_execution(execution, repo=repo, history_source=source)
        except Exception:  # noqa: BLE001
            logger.exception("Reconcile failed for one execution")
    return {"repaired": total}
