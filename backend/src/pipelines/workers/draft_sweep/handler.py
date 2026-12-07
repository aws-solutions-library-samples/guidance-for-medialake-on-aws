"""Draft retention sweep worker.

Runs on an EventBridge schedule. Scans the pipelines table for ``DRAFT#``
snapshot rows whose config-driven retention (``DRAFT_RETENTION_SECONDS``,
counted from ``last_test_run_at`` falling back to ``created_at``) has
elapsed, and deletes them — with one hard invariant:

    A draft referenced by ANY hot-window execution is NEVER deleted.

Hot-window executions carry a sparse ``draft_id`` attribute (written by the
Deploy Lambda's draft-test flow); before deleting anything the sweep collects
the referenced draft ids for the tenant and excludes them. Deleting such a
draft would orphan the manifest the execution's as-ran view depends on.

The expiry + hot-window exclusion decision itself is the pure function
:func:`domain.drafts.select_sweepable_drafts`; this worker only does I/O.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Environment variables
# ---------------------------------------------------------------------------

PIPELINES_TABLE = os.environ.get("PIPELINES_TABLE", "")
EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")

_pipeline_repo = None
_execution_repo = None


def _retention_seconds() -> int:
    """Config-driven retention (seconds after last test run); default 7 days."""
    from domain.drafts import DEFAULT_DRAFT_RETENTION_SECONDS

    raw = os.environ.get("DRAFT_RETENTION_SECONDS", "")
    try:
        return int(raw) if raw else DEFAULT_DRAFT_RETENTION_SECONDS
    except ValueError:
        return DEFAULT_DRAFT_RETENTION_SECONDS


def _get_pipeline_repository(override: Any = None) -> Any:
    global _pipeline_repo  # noqa: PLW0603
    if override is not None:
        return override
    if _pipeline_repo is None:
        from infra.repositories import PipelineRepository

        _pipeline_repo = PipelineRepository(PIPELINES_TABLE)
    return _pipeline_repo


def _get_execution_repository(override: Any = None) -> Any:
    global _execution_repo  # noqa: PLW0603
    if override is not None:
        return override
    if _execution_repo is None:
        from infra.repositories import ExecutionRepository

        _execution_repo = ExecutionRepository(EXECUTIONS_TABLE)
    return _execution_repo


def _scan_draft_rows(table: Any) -> list[dict[str, Any]]:
    """Scan the pipelines table for DRAFT# rows (sparse — drafts are few).

    A filtered scan is acceptable here: drafts are short-lived, low-volume
    rows and the sweep runs on a coarse schedule.
    """
    rows: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "FilterExpression": "#t = :draft",
        "ExpressionAttributeNames": {"#t": "type"},
        "ExpressionAttributeValues": {":draft": "PIPELINE_DRAFT"},
    }
    while True:
        resp = table.scan(**kwargs)
        rows.extend(resp.get("Items", []))
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        kwargs["ExclusiveStartKey"] = last
    return rows


def sweep_drafts(
    *,
    pipeline_repo: Any = None,
    execution_repo: Any = None,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Run one sweep pass; returns counters (testable core).

    Per tenant: collect the draft ids referenced by hot-window executions,
    then delete only the drafts that are BOTH past retention AND unreferenced.
    """
    from domain.drafts import PipelineDraft, select_sweepable_drafts

    pipeline_repo = _get_pipeline_repository(pipeline_repo)
    execution_repo = _get_execution_repository(execution_repo)
    retention = _retention_seconds()
    now = now_iso or datetime.now(UTC).isoformat()

    rows = _scan_draft_rows(pipeline_repo._table)  # noqa: SLF001 — worker-internal scan
    if not rows:
        return {"candidates": 0, "swept": 0, "protected_hot": 0}

    # Group by tenant so the hot-window reference set is fetched once each.
    by_tenant: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_tenant.setdefault(str(row.get("tenant_id", "")), []).append(row)

    swept = 0
    protected = 0
    candidates = 0
    for tenant_id, tenant_rows in by_tenant.items():
        if not tenant_id:
            continue
        hot_draft_ids = execution_repo.list_referenced_draft_ids(tenant_id)

        drafts = [
            PipelineDraft(
                draft_id=str(r.get("draft_id", "")),
                pipeline_id=str(r.get("pipeline_id", "")),
                tenant_id=tenant_id,
                pipeline_digest=str(r.get("pipeline_digest", "")),
                manifest={},  # decision needs timestamps only — skip decode
                created_at=r.get("created_at"),
                last_test_run_at=r.get("last_test_run_at"),
            )
            for r in tenant_rows
            if r.get("draft_id") and r.get("pipeline_id")
        ]
        candidates += len(drafts)

        sweepable = select_sweepable_drafts(
            drafts,
            now_iso=now,
            retention_seconds=retention,
            hot_draft_ids=hot_draft_ids,
        )
        sweepable_ids = {d.draft_id for d in sweepable}
        protected += sum(
            1 for d in drafts if d.draft_id in hot_draft_ids and d.draft_id not in sweepable_ids
        )

        for draft in sweepable:
            try:
                pipeline_repo.delete_draft(tenant_id, draft.pipeline_id, draft.draft_id)
                swept += 1
                logger.info(
                    "Swept expired draft",
                    extra={
                        "tenant_id": tenant_id,
                        "pipeline_id": draft.pipeline_id,
                        "draft_id": draft.draft_id,
                    },
                )
            except Exception:  # noqa: BLE001 — best-effort sweep
                logger.exception(
                    "Failed to sweep draft",
                    extra={"tenant_id": tenant_id, "draft_id": draft.draft_id},
                )

    return {"candidates": candidates, "swept": swept, "protected_hot": protected}


@background_middleware(logger, tracer, metrics)
def handler(
    event: dict[str, Any],  # noqa: ARG001 — scheduled event
    context: LambdaContext,  # noqa: ARG001
) -> dict[str, Any]:
    """Lambda entry point for the draft retention sweep."""
    result = sweep_drafts()
    metrics.add_metric(name="DraftsSwept", unit=MetricUnit.Count, value=result["swept"])
    metrics.add_metric(
        name="DraftsProtectedHotWindow", unit=MetricUnit.Count, value=result["protected_hot"]
    )
    logger.info("Draft sweep complete", extra=result)
    return result
