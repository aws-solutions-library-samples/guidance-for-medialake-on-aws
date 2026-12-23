"""The sync job table rows of a sync the connector's own worker runs (worker engine).

The same ``JOB#{id}`` / ``INFO`` row the batch engine writes, marked ``engine: worker``,
with the worker's ``scope`` (a watched source, or every one), so history, progress, the
failure list and its retry read one shape. Failure rows go through
:mod:`infra.sync_failures` in the batch engine's row shape, written one row at a time
(the API holds no ``BatchWriteItem``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from domain.sync_engine import RUNNING, WORKER, SyncReport

from infra import sync_failures

__all__ = ["apply_report", "create_job"]

_ERRORS = "errors"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def create_job(
    table: Any,
    *,
    job_id: str,
    connector_id: str,
    tenant_id: str,
    scope: str | None,
    mode: str | None = None,
) -> dict[str, Any]:
    """The worker sync's ``JOB#`` row, ``processing`` from the start.

    ``mode`` (``count`` or ``copy``) is kept on the row so history shows what ran."""
    now = _now()
    item: dict[str, Any] = {
        "PK": f"JOB#{job_id}",
        "SK": "INFO",
        "job_id": job_id,
        "connector_id": connector_id,
        "tenant_id": tenant_id,
        "engine": WORKER,
        "status": "processing",
        "metadata": {},
        "stats": {
            "total_objects_scanned": 0,
            "total_objects_to_process": 0,
            "total_objects_processed": 0,
            "objects_created": 0,
            "objects_updated": 0,
            "errors": 0,
        },
        "create_time": now,
        "last_updated": now,
        "GSI1PK": f"CONNECTOR#{connector_id}",
        "GSI1SK": now,
    }
    if scope:
        item["scope"] = scope
    if mode:
        item["mode"] = mode
    table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
    return item


def apply_report(table: Any, job: dict[str, Any], report: SyncReport) -> dict[str, Any]:
    """Fold one report into the job: its stats, failures, retried keys and status.

    A report on a job that is no longer running updates its failure rows only (a retry
    of a failed copy ends after the sync did) and the job's error count to match. Its
    status, other stats, message and completion time are never changed, and the caller
    releases no lock for it. Answers the job row as written.
    """
    job_id = job["job_id"]
    if job.get("status") != "processing":
        return _apply_to_finished(table, job, report)
    # Single-row writes only: the API may update and delete a row, never batch-write.
    if report.failures:
        sync_failures.record_each(table, job_id, report.failures)
    if report.succeeded:
        sync_failures.clear_each(table, job_id, list(report.succeeded))
    now = _now()
    # DynamoDB refuses an attribute name the expressions never use, so ``#st`` is
    # added only with a stat to set.
    names = {"#s": "status"}
    values: dict[str, Any] = {":now": now, ":processing": "processing"}
    sets = ["last_updated = :now"]
    if report.stats:
        names["#st"] = "stats"
    for index, (name, value) in enumerate(report.stats.items()):
        names[f"#k{index}"] = name
        values[f":v{index}"] = value
        sets.append(f"#st.#k{index} = :v{index}")
    if report.status != RUNNING:
        values[":status"] = "completed" if report.status == "completed" else "failed"
        sets.append("#s = :status")
        sets.append("completed_at = :now")
    if report.message:
        values[":msg"] = report.message
        sets.append("status_message = :msg")
    resp = table.update_item(
        Key={"PK": f"JOB#{job_id}", "SK": "INFO"},
        UpdateExpression="SET " + ", ".join(sets),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
        ConditionExpression="#s = :processing",
        ReturnValues="ALL_NEW",
    )
    return resp["Attributes"]


def _apply_to_finished(table: Any, job: dict[str, Any], report: SyncReport) -> dict[str, Any]:
    """A report on a finished job: failure rows, and the error count they change."""
    job_id = job["job_id"]
    delta = 0
    if report.failures:
        delta += sync_failures.record_each(table, job_id, report.failures)
    if report.succeeded:
        delta -= sync_failures.clear_each(table, job_id, list(report.succeeded))
    if not delta:
        return job
    key = {"PK": f"JOB#{job_id}", "SK": "INFO"}
    names = {"#s": "status", "#st": "stats", "#e": _ERRORS}
    base = {
        "Key": key,
        "ExpressionAttributeNames": names,
        "ReturnValues": "ALL_NEW",
    }
    try:
        # Never touches the status: the condition only keeps a job that was started again
        # (it cannot be) from being counted as finished.
        resp = table.update_item(
            **base,
            UpdateExpression="SET #st.#e = if_not_exists(#st.#e, :zero) + :delta",
            ConditionExpression="#s <> :processing AND "
            + (
                "attribute_exists(#st.#e) AND #st.#e >= :need"
                if delta < 0
                else "attribute_exists(#s)"
            ),
            ExpressionAttributeValues={
                ":zero": 0,
                ":delta": delta,
                ":processing": "processing",
                **({":need": -delta} if delta < 0 else {}),
            },
        )
    except Exception as exc:  # noqa: BLE001 — only a failed floor check is handled
        if getattr(exc, "response", {}).get("Error", {}).get("Code") != (
            "ConditionalCheckFailedException"
        ):
            raise
        # The count was already below what the rows say; it never goes negative.
        resp = table.update_item(
            **base,
            UpdateExpression="SET #st.#e = :zero",
            ConditionExpression="#s <> :processing",
            ExpressionAttributeValues={":zero": 0, ":processing": "processing"},
        )
    return resp["Attributes"]
