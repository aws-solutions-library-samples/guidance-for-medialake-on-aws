"""Read-side gateway for the connector sync ``JOB#`` rows (sync monitoring).

The sync workers (engine / relay / processor / completion) own ``SYNC_JOB_TABLE``; the API only
*reads* it to surface the S3 Batch Operations job-monitoring card in the Sync & Jobs tab. Gated
on ``SYNC_JOB_TABLE`` — when unset (or on any read error) it returns ``None`` so the sync read
degrades to the connector-table sync-history view instead of failing the request.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)


class SyncJobGateway:
    """Fetch a single sync ``JOB#`` row from the sync job table (read-only, best-effort)."""

    def __init__(self, table_name: str | None = None, dynamodb_resource: Any = None) -> None:
        self._table_name = (
            table_name if table_name is not None else os.environ.get("SYNC_JOB_TABLE", "")
        )
        self._resource = dynamodb_resource
        self._table: Any = None

    @property
    def enabled(self) -> bool:
        return bool(self._table_name)

    @property
    def table(self) -> Any:
        if self._table is None:
            resource = self._resource or boto3.resource("dynamodb")
            self._table = resource.Table(self._table_name)
        return self._table

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        """Return the ``JOB#{job_id}`` row, or ``None`` when disabled / missing / on error."""
        if not self.enabled or not job_id:
            return None
        try:
            resp = self.table.get_item(Key={"PK": f"JOB#{job_id}", "SK": "INFO"})
        except Exception as exc:  # noqa: BLE001 — a monitoring read must never 500
            logger.warning(
                "Failed to read sync job row",
                extra={"error": str(exc), "job_id": job_id},
            )
            return None
        return resp.get("Item")

    def get_jobs(self, job_ids: list[str]) -> dict[str, dict[str, Any]]:
        """``JOB#`` rows for many syncs in one read (best-effort: ``{}`` on error)."""
        ids = [j for j in dict.fromkeys(job_ids) if j][:100]
        if not self.enabled or not ids:
            return {}
        resource = self._resource or boto3.resource("dynamodb")
        try:
            resp = resource.batch_get_item(
                RequestItems={
                    self._table_name: {"Keys": [{"PK": f"JOB#{j}", "SK": "INFO"} for j in ids]}
                }
            )
        except Exception as exc:  # noqa: BLE001 — the list still renders from history
            logger.warning("Failed to read sync job rows", extra={"error": str(exc)})
            return {}
        rows = resp.get("Responses", {}).get(self._table_name, [])
        return {r["job_id"]: r for r in rows if r.get("job_id")}
