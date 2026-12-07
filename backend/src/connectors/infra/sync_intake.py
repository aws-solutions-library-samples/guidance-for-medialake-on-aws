"""Per-sync intake Lambda: the function S3 Batch calls in generated-manifest mode.

Created when a sync starts, with reserved concurrency, so the rest of the account
filling up can never throttle Batch (a throttled Batch backs off about 6 minutes at
a time). It only puts objects on the sync work queue. Deleted when the sync
succeeds, which gives the reservation back; kept when the sync fails, so the next
sync of the same connector reuses it, until an expiry deletes it.

Every function is created from one code package (``SYNC_INTAKE_CODE_*``), on one
execution role and into one shared log group, so a sync leaves nothing behind but
the function itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

MANAGED_BY = "medialake-connector-sync"

#: Lambda refuses to leave less than this unreserved in an account.
ACCOUNT_MIN_UNRESERVED = 100


class IntakeUnavailable(RuntimeError):
    """The intake Lambda could not be created or given its reservation."""


@dataclass(frozen=True)
class IntakeSettings:
    resource_prefix: str
    environment: str
    role_arn: str
    code_bucket: str
    code_key: str
    log_group: str
    work_queue_url: str
    job_table: str
    reserved_concurrency: int


def function_name_prefix(resource_prefix: str, environment: str) -> str:
    return f"{resource_prefix}-{environment}-sync-intake-"


def function_name(resource_prefix: str, environment: str, job_id: str) -> str:
    """Bounded (Lambda names are at most 64 characters) and unique per sync."""
    return function_name_prefix(resource_prefix, environment) + job_id.replace("-", "")[:16]


def create(
    lambda_client: Any, settings: IntakeSettings, *, job_id: str, connector_id: str, tenant_id: str
) -> str:
    """Create the sync's intake function, reserve its concurrency, wait until Active.

    Returns the function ARN. On any failure the function is deleted again, so a
    failed start never leaves a reservation behind.

    Raises:
        IntakeUnavailable: creation failed, or the account cannot spare the
            reservation (the message says how much can be reserved).
    """
    name = function_name(settings.resource_prefix, settings.environment, job_id)
    try:
        resp = lambda_client.create_function(
            FunctionName=name,
            Runtime="python3.13",
            Architectures=["arm64"],
            Role=settings.role_arn,
            Handler="handler.handler",
            Code={"S3Bucket": settings.code_bucket, "S3Key": settings.code_key},
            Timeout=60,
            MemorySize=256,
            Environment={
                "Variables": {
                    "SYNC_WORK_QUEUE_URL": settings.work_queue_url,
                    "SYNC_JOB_TABLE": settings.job_table,
                }
            },
            LoggingConfig={"LogFormat": "Text", "LogGroup": settings.log_group},
            Description=f"Sync {job_id} intake: S3 Batch target, queues objects",
            Tags={
                "SyncJobId": job_id,
                "ConnectorId": connector_id,
                "TenantId": tenant_id,
                "ManagedBy": MANAGED_BY,
            },
        )
    except ClientError as err:
        raise IntakeUnavailable(f"could not create intake function {name}: {err}") from err
    try:
        lambda_client.put_function_concurrency(
            FunctionName=name, ReservedConcurrentExecutions=settings.reserved_concurrency
        )
        lambda_client.get_waiter("function_active_v2").wait(
            FunctionName=name, WaiterConfig={"Delay": 2, "MaxAttempts": 60}
        )
    except Exception as err:
        delete(lambda_client, name)
        if isinstance(err, ClientError) and "UnreservedConcurrentExecution" in str(err):
            spare = _reservable(lambda_client)
            raise IntakeUnavailable(
                f"the sync needs {settings.reserved_concurrency} reserved concurrency for its "
                f"intake function, but only {spare} can be reserved in this account now. "
                "Wait for other syncs to finish, lower connector_sync.intake_reserved_concurrency, "
                "or raise the account's Lambda concurrency quota."
            ) from err
        raise IntakeUnavailable(f"intake function {name} did not become ready: {err}") from err
    return resp["FunctionArn"]


def _reservable(lambda_client: Any) -> int | str:
    try:
        unreserved = lambda_client.get_account_settings()["AccountLimit"][
            "UnreservedConcurrentExecutions"
        ]
        return max(int(unreserved) - ACCOUNT_MIN_UNRESERVED, 0)
    except Exception:  # noqa: BLE001 — the message is still useful without the number
        return "an unknown amount"


def delete(lambda_client: Any, name: str, *, prefix: str | None = None) -> bool:
    """Delete an intake function (and with it its reservation). True if it existed.

    ``prefix`` guards against deleting anything that is not a sync intake function.
    """
    if prefix is not None and not name.startswith(prefix):
        raise ValueError(f"{name!r} is not a sync-intake function ({prefix!r})")
    try:
        lambda_client.delete_function(FunctionName=name)
        return True
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            return False
        raise


def find_kept(job_table: Any, connector_id: str) -> tuple[str, str] | None:
    """The connector's most recent failed sync that still holds an intake function.

    Returns ``(job_id, function_name)``; the next sync reuses that function (its
    reservation already exists) instead of reserving another.
    """
    resp = job_table.query(
        IndexName="GSI1",
        KeyConditionExpression=Key("GSI1PK").eq(f"CONNECTOR#{connector_id}"),
        ScanIndexForward=False,
        Limit=20,
    )
    for row in resp.get("Items", []):
        name = (row.get("metadata") or {}).get("intake_function")
        if name and row.get("status") in ("failed", "cancelled"):
            return row["job_id"], name
    return None
