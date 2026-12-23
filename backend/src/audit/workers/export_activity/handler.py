"""Activity export worker — one async invoke per export job.

Invoked (InvocationType=Event) by ``POST /activity/export``. Pages the
activity-events index with the job's filters, renders CSV or NDJSON, writes the
file to the runtime-data bucket under ``activity-exports/{job_tenant}/`` and
flips the job record to ``complete`` (or ``failed`` with the reason — a job
must never stay ``running`` forever, so every failure path writes a status).
"""

import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

try:
    from . import logic, search_gateway
except ImportError:
    import logic  # type: ignore[no-redef]
    import search_gateway  # type: ignore[no-redef]

logger = Logger()
tracer = Tracer()
metrics = Metrics(namespace="MediaLake/Audit")

EXPORTS_PREFIX = "activity-exports/"


def _table():
    return boto3.resource("dynamodb").Table(os.environ["AUDIT_TABLE_NAME"])


def _set_status(job_tenant: str, job_id: str, **fields: Any) -> None:
    updates = {f":{k}": v for k, v in fields.items()}
    expr = ", ".join(f"#{k} = :{k}" for k in fields)
    _table().update_item(
        Key={"PK": f"TENANT#{job_tenant}", "SK": f"EXPORT#{job_id}"},
        UpdateExpression=f"SET {expr}",
        ExpressionAttributeNames={f"#{k}": k for k in fields},
        ExpressionAttributeValues=updates,
    )


@metrics.log_metrics(capture_cold_start_metric=True)
@tracer.capture_lambda_handler
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    job_tenant = event["job_tenant"]
    job_id = event["job_id"]
    file_format = event.get("format", "csv")
    query = event.get("query") or {}

    logger.info("export started", extra={"job_id": job_id, "format": file_format})
    _set_status(job_tenant, job_id, status="running")
    try:
        renderer = logic.RENDERERS[file_format]
        stats: dict[str, Any] = {"truncated": False}
        rows = logic.iter_rows(
            lambda search_after: search_gateway.fetch_page(query, search_after, logic.PAGE_SIZE),
            stats,
        )
        body, row_count = renderer(rows)
        truncated = stats["truncated"]

        key = f"{EXPORTS_PREFIX}{job_tenant}/{job_id}.{file_format}"
        boto3.client("s3").put_object(
            Bucket=os.environ["ACTIVITY_EXPORTS_BUCKET"],
            Key=key,
            Body=body,
            ContentType=logic.CONTENT_TYPES[file_format],
        )
        _set_status(
            job_tenant,
            job_id,
            status="complete",
            s3_key=key,
            row_count=row_count,
            truncated=truncated,
            completed_at=datetime.now(UTC).isoformat(),
        )
        metrics.add_metric(name="ActivityExportCompleted", unit=MetricUnit.Count, value=1)
        logger.info(
            "export complete",
            extra={"job_id": job_id, "rows": row_count, "truncated": truncated},
        )
        return {"status": "complete", "rows": row_count}
    except Exception as e:
        # The job record is the UI's only window into this async run: a swallowed
        # failure would show "running" forever, so the status carries the reason.
        logger.exception("export failed", extra={"job_id": job_id})
        metrics.add_metric(name="ActivityExportFailed", unit=MetricUnit.Count, value=1)
        _set_status(job_tenant, job_id, status="failed", error=str(e)[:1000])
        return {"status": "failed", "error": str(e)}
