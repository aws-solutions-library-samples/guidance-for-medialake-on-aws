"""Batch settlement consumer — the last run of a bin action finishes, once.

Consumes the pipelines domain's own ``ExecutionCompleted`` / ``ExecutionFailed``
events (central bus → SQS). For a run that belongs to a run group it records the
member's outcome (first writer wins), and when every member has one it claims
settlement (also once) and publishes ``BatchSettled`` with everything the
downstream needs: outcomes, what the runs produced, the creator and their
permission snapshot, and a canonical trigger envelope.

Members that never started (``failed_start``) have no terminal event. They are
counted at evaluation time: a subject in ``failed_start`` with no outcome is given
one here, so a group with one failed start and nine finished runs still settles
on the ninth run's event. A group where EVERY start failed never receives an event;
the settlement sweeper (``batch_settlement_sweeper``) closes those.

Produced assets are eventually consistent (``produced_asset_ingest`` merges them
from assets-domain events after the run finishes). Once every member is terminal
the consumer waits a short grace period in-process — a few seconds, once per
batch, well inside the function timeout — before it reads them, so the zip a
downstream builds is of what the runs actually made.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.batch_settlement import (
    BATCH_KIND_RUN_GROUP,
    MemberOutcome,
    build_batch_settled_detail,
    outcome_from_event,
    settlement_state,
)
from domain.events import BatchSettled
from domain.run_group import RunGroup, RunGroupAssetStatus

from shared_utilities import background_middleware
from shared_utilities.events import publish_event
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_PIPELINES_TABLE = os.environ.get("PIPELINES_TABLE_NAME", "")
_EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")
#: Seconds after the LAST terminal event before produced assets are read. The
#: produced-asset ingest is a separate consumer of assets-domain events; this is
#: how long it is given to land them. Waited in-process (``_sleep``), once per
#: batch, by whichever delivery finds every member terminal.
PRODUCED_GRACE_SECONDS = int(os.environ.get("BATCH_SETTLEMENT_GRACE_SECONDS", "20"))
#: Never wait longer than this in one invocation, whatever the configuration says.
MAX_GRACE_WAIT_SECONDS = 60

_run_groups = None
_executions = None
_sleep = time.sleep


def _get_run_group_repository():
    global _run_groups  # noqa: PLW0603
    if _run_groups is None:
        from infra.run_group_repository import RunGroupRepository

        _run_groups = RunGroupRepository(_PIPELINES_TABLE)
    return _run_groups


def _get_execution_repository():
    global _executions  # noqa: PLW0603
    if _executions is None:
        from infra.repositories import ExecutionRepository

        _executions = ExecutionRepository(_EXECUTIONS_TABLE)
    return _executions


# ---------------------------------------------------------------------------
# Settlement evaluation
# ---------------------------------------------------------------------------


def _close_failed_starts(repo, run_group: RunGroup) -> RunGroup:
    """Give every ``failed_start`` member without an outcome its outcome, once."""
    changed = False
    for subject in run_group.subjects:
        if subject.outcome or subject.status is not RunGroupAssetStatus.FAILED_START:
            continue
        repo.record_outcome(
            run_group.tenant_id,
            run_group.run_group_id,
            ref_key=subject.ref_key,
            outcome=str(MemberOutcome.FAILED_START),
        )
        changed = True
    return repo.get(run_group.tenant_id, run_group.run_group_id) if changed else run_group


def _all_members_terminal(run_group: RunGroup) -> bool:
    return bool(run_group.subjects) and all(s.outcome for s in run_group.subjects)


def _produced_by_members(run_group: RunGroup) -> list[dict[str, Any]]:
    """Union of the member executions' ``produced_assets``, tagged with the execution."""
    repo = _get_execution_repository()
    produced: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None, str | None]] = set()
    for subject in run_group.subjects:
        if not subject.execution_id or subject.outcome != MemberOutcome.SUCCEEDED:
            continue
        execution = repo.get_execution(run_group.tenant_id, subject.execution_id)
        if execution is None:
            continue
        for ref in execution.produced_assets or []:
            key = ref.identity()
            if key in seen:
                continue
            seen.add(key)
            produced.append(
                {
                    "asset_id": ref.asset_id,
                    "representation_id": ref.representation_id,
                    "version_id": ref.version_id,
                    "kind": str(ref.kind),
                    "purposes": list(ref.purposes or []),
                    "execution_id": subject.execution_id,
                    "subject_ref_key": subject.ref_key,
                }
            )
    return produced


def _members(run_group: RunGroup) -> list[dict[str, Any]]:
    return [
        {
            "ref": dict(s.ref),
            "ref_key": s.ref_key,
            "asset_type": s.asset_type,
            "outcome": s.outcome,
            "execution_id": s.execution_id,
            "error_class": s.error_class,
        }
        for s in run_group.subjects
    ]


def settle_if_complete(tenant_id: str, run_group_id: str, *, finished_at_epoch: float) -> bool:
    """Settle the group when every member is terminal. Returns ``True`` when it published.

    Waits out whatever remains of the produced-asset grace since
    ``finished_at_epoch`` before reading what the runs produced.
    """
    repo = _get_run_group_repository()
    run_group = repo.get(tenant_id, run_group_id)
    if run_group is None:
        logger.warning("Run group vanished before settlement", extra={"run_group_id": run_group_id})
        return False
    if run_group.is_settled:
        return False
    run_group = _close_failed_starts(repo, run_group)
    if not _all_members_terminal(run_group):
        return False

    remaining = PRODUCED_GRACE_SECONDS - (time.time() - finished_at_epoch)
    if remaining > 0:
        metrics.add_metric(name="BatchSettlementGraceWaited", unit="Count", value=1)
        _sleep(min(remaining, MAX_GRACE_WAIT_SECONDS))

    outcomes = [s.outcome or "" for s in run_group.subjects]
    state = settlement_state(outcomes)
    if not repo.claim_settlement(tenant_id, run_group_id, state=str(state)):
        return False

    produced = _produced_by_members(run_group)
    detail = build_batch_settled_detail(
        tenant_id=tenant_id,
        batch_id=run_group_id,
        kind=BATCH_KIND_RUN_GROUP,
        created_by=run_group.created_by,
        permissions_snapshot=run_group.permissions_snapshot,
        source={
            "pipeline_id": run_group.pipeline_id,
            "pipeline_name": run_group.pipeline_name,
            "pipeline_version_id": run_group.pipeline_version_id,
            "environment_id": run_group.environment_id,
        },
        members=_members(run_group),
        produced=produced,
        settled_at=utc_iso(),
        trigger_form_values=run_group.trigger_form_values,
    )
    publish_event(BatchSettled(**{k: v for k, v in detail.items() if k in _EVENT_FIELDS}))
    metrics.add_metric(name="BatchSettled", unit="Count", value=1)
    logger.info(
        "Batch settled",
        extra={
            "run_group_id": run_group_id,
            "state": str(state),
            "members": len(run_group.subjects),
            "produced": len(produced),
            "created_by": run_group.created_by,
        },
    )
    return True


_EVENT_FIELDS = frozenset(
    {
        "tenant_id",
        "batch_id",
        "kind",
        "state",
        "created_by",
        "permissions_snapshot",
        "batch_source",
        "counts",
        "members",
        "produced",
        "settled_at",
        "initiator_user_id",
        "triggered_by",
        "envelope",
    }
)


# ---------------------------------------------------------------------------
# SQS entry
# ---------------------------------------------------------------------------


def _event_epoch(body: dict[str, Any]) -> float:
    """The event's own time, so a redelivered message measures grace from the run's end."""
    raw = body.get("time")
    if isinstance(raw, str) and raw:
        try:
            from datetime import datetime

            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return time.time()


def process_record(record: dict[str, Any]) -> bool:
    """Handle one SQS-wrapped EventBridge record. Returns ``True`` when a batch settled."""
    body = json.loads(record.get("body") or "{}")
    parsed = outcome_from_event(body)
    if parsed is None:
        return False
    tenant_id, run_group_id, execution_id, outcome = parsed
    repo = _get_run_group_repository()
    count = repo.record_outcome(
        tenant_id, run_group_id, execution_id=execution_id, outcome=str(outcome)
    )
    if count is None:
        metrics.add_metric(name="BatchOutcomeRedelivered", unit="Count", value=1)
    return settle_if_complete(tenant_id, run_group_id, finished_at_epoch=_event_epoch(body))


def process_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    settled = 0
    failures: list[dict[str, str]] = []
    for record in records:
        try:
            if process_record(record):
                settled += 1
        except Exception:  # noqa: BLE001 — one bad record must not lose the batch
            logger.exception("Failed to process terminal execution event")
            failures.append({"itemIdentifier": record.get("messageId", "")})
    return {"settled": settled, "batchItemFailures": failures}


#: Groups younger than this are left to the event path; the sweep only closes
#: groups whose starts have had time to fail or run.
SWEEP_MIN_AGE_SECONDS = int(os.environ.get("BATCH_SETTLEMENT_SWEEP_MIN_AGE_SECONDS", "120"))


def sweep_open_batches() -> dict[str, Any]:
    """Repair path: settle open groups whose every member is terminal.

    Covers the group that never gets a terminal execution event because every
    start failed, and a settlement that was deferred past the queue's retries.
    """
    from datetime import UTC, datetime, timedelta

    cutoff = (datetime.now(UTC) - timedelta(seconds=SWEEP_MIN_AGE_SECONDS)).isoformat()
    repo = _get_run_group_repository()
    settled = 0
    examined = 0
    for tenant_id, run_group_id in repo.list_open(older_than=cutoff):
        examined += 1
        try:
            # The event path already waited its grace; a swept group is old enough.
            if settle_if_complete(tenant_id, run_group_id, finished_at_epoch=0.0):
                settled += 1
        except Exception:  # noqa: BLE001 — keep sweeping
            logger.exception("Sweep failed for a run group", extra={"run_group_id": run_group_id})
    return {"examined": examined, "settled": settled}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    records = event.get("Records")
    if not records:
        # A scheduled invocation (EventBridge rule, no SQS records): the repair sweep.
        result = sweep_open_batches()
        logger.info("Swept open batches", extra=result)
        return result
    result = process_records(records)
    logger.info(
        "Processed terminal execution events",
        extra={
            "settled": result["settled"],
            "deferred_or_failed": len(result["batchItemFailures"]),
        },
    )
    return result
