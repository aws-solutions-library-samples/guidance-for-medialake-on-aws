"""POST /activity/export + GET /activity/export/<job_id> — async activity export.

The POST creates a job record and asynchronously invokes the export worker
(``backend/src/audit/workers/export_activity``); the worker pages the index,
writes the file to the runtime-data bucket under ``activity-exports/`` and
flips the job to ``complete``. The GET answers the job's status and — once
complete — a presigned download URL minted fresh on every read: a presigned
URL from a Lambda role dies with the role's session credentials, so the
seven-day download window is the JOB's lifetime (record TTL + the prefix's S3
lifecycle rule), not one long-lived URL.
"""

import json
import os
import uuid
from datetime import UTC, datetime

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]
import repositories
import scope as scope_module
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from scope import fgac_denied_response

from models import ActivityExportJobResponse, ActivityExportRequest
from shared_utilities import get_current_context, json_response

logger = Logger(child=True)

#: Seconds a minted download URL stays valid. Short on purpose: the UI fetches
#: a fresh one per click; the durable handle is the job, not the URL.
_DOWNLOAD_URL_TTL_SECONDS = 900

#: A pending/running job older than this is reported failed — the worker died
#: in a way its own except could not record (timeout, OOM).
_STALE_JOB_SECONDS = 3600


def _is_stale(requested_at: str | None) -> bool:
    if not requested_at:
        return True
    try:
        started = datetime.fromisoformat(requested_at)
    except ValueError:
        return True
    if started.tzinfo is None:
        # A timestamp of unknown origin; treat it as stale rather than raise
        # on the aware/naive subtraction below.
        return True
    return (datetime.now(UTC) - started).total_seconds() > _STALE_JOB_SECONDS


def _lambda_client():
    import boto3

    return boto3.client("lambda")


def _s3_client():
    import boto3
    from botocore.config import Config

    # SigV4, always: the export files are SSE-KMS, and S3 refuses a SigV2 presigned URL
    # for an SSE-KMS object (400 "...require AWS Signature Version 4"). boto3 presigns
    # with SigV2 on a client built without this.
    return boto3.client("s3", config=Config(signature_version="s3v4"))


@app.post("/activity/export")
@tracer.capture_method
def start_export():
    """Start an export of up to 50k filtered rows (CSV or NDJSON)."""
    ctx = get_current_context()
    body = app.current_event.json_body or {}
    request = ActivityExportRequest(**body)

    # Same scope rule as the list: the body's platform fields are honoured only
    # for a platform.activity holder; everyone else exports their own tenant.
    scope_tenant, platform_scope = scope_module.resolve_scope(
        {"tenant_id": request.tenant_id, "platform_scope": request.platform_scope}
    )
    if scope_tenant is None and not platform_scope:
        return fgac_denied_response(scope_tenant, "export")

    job_id = uuid.uuid4().hex
    requested_at = datetime.now(UTC).isoformat()
    query = request.model_dump(exclude={"format"})
    query["tenant_id"] = scope_tenant
    query["platform_scope"] = platform_scope

    # The job lives in the REQUESTER's tenant partition — it is their job to
    # poll — while `query` carries the (possibly platform) search scope.
    job_tenant = ctx.tenant_id
    repositories.put_export_job(
        job_tenant,
        {
            "job_id": job_id,
            "status": "pending",
            "format": request.format,
            "requested_at": requested_at,
            "requested_by": ctx.user_id or "",
            "query": query,
        },
    )
    _lambda_client().invoke(
        FunctionName=os.environ["ACTIVITY_EXPORT_FUNCTION_NAME"],
        InvocationType="Event",
        Payload=json.dumps(
            {
                "job_tenant": job_tenant,
                "job_id": job_id,
                "format": request.format,
                "query": query,
            }
        ).encode(),
    )
    return json_response({"job_id": job_id, "status": "pending"}, status_code=202)


@app.get("/activity/export/<job_id>")
@tracer.capture_method
def get_export(job_id: str):
    """Status of one export job; a complete job carries a fresh download URL."""
    ctx = get_current_context()
    job = repositories.get_export_job(ctx.tenant_id, job_id)
    # The job is the REQUESTER's: a platform-scoped export file holds other
    # tenants' data, and the tenant partition alone would let any tenant
    # member holding activity:export download it by job id. 404, not 403 —
    # another user's job id should not even confirm existence.
    if not job or job.get("requested_by") != (ctx.user_id or ""):
        raise NotFoundError(f"Export job {job_id} not found")

    status = job.get("status", "pending")
    # A Lambda timeout or OOM escapes the worker's try/except and would leave
    # the job "running" forever; report such a job as failed once it is older
    # than any possible worker lifetime (the export profile's timeout is
    # minutes, this margin is an hour).
    if status in ("pending", "running") and _is_stale(job.get("requested_at")):
        status = "failed"
        job = {**job, "error": "The export did not finish (worker timed out)."}

    download_url = None
    if job.get("status") == "complete" and job.get("s3_key"):
        download_url = _s3_client().generate_presigned_url(
            "get_object",
            Params={"Bucket": os.environ["ACTIVITY_EXPORTS_BUCKET"], "Key": job["s3_key"]},
            ExpiresIn=_DOWNLOAD_URL_TTL_SECONDS,
        )
    response = ActivityExportJobResponse(
        job_id=job["job_id"],
        status=status,
        format=job.get("format", "csv"),
        requested_at=job.get("requested_at", ""),
        row_count=int(job["row_count"]) if job.get("row_count") is not None else None,
        truncated=job.get("truncated"),
        error=job.get("error"),
        download_url=download_url,
    )
    return json_response(response)
