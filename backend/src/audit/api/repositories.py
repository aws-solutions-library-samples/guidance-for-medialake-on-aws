"""DynamoDB adapter for the Activity API: record fallback reads + export jobs."""

import os
import time
from typing import Any

import boto3

_table_name = os.environ.get("AUDIT_TABLE_NAME", "")
_dynamodb = boto3.resource("dynamodb")

#: Export jobs live 7 days: the job record's TTL and the S3 object's lifecycle
#: rule are aligned, so a job the table still answers for always has its file.
EXPORT_JOB_TTL_SECONDS = 7 * 24 * 3600


def _table():
    return _dynamodb.Table(_table_name)


def _flatten(detail: Any) -> dict[str, Any]:
    """The same flattening the index worker applies, for a DDB-served record.

    The fallback read must answer in the index document's shape or the UI
    renders an index-served and a DDB-served event differently.
    """
    fields: dict[str, Any] = {}
    activity = detail.get("activity") if isinstance(detail, dict) else None
    if not isinstance(activity, dict):
        # Same deprecation fallback as the index worker: an un-annotated event
        # still answers with an actor (when the envelope names one) and the
        # default severity, so the two stores render identically.
        performed_by = detail.get("performed_by") if isinstance(detail, dict) else None
        if performed_by:
            fields["actor_id"] = str(performed_by)
        fields["severity"] = "info"
        return fields
    if isinstance(activity, dict):
        actor = activity.get("actor")
        if isinstance(actor, dict) and actor.get("id"):
            fields["actor_id"] = str(actor["id"])
            fields["actor_type"] = str(actor.get("type") or "user")
            if actor.get("label"):
                fields["actor_label"] = str(actor["label"])
        if activity.get("action"):
            fields["action_type"] = str(activity["action"])
        resource = activity.get("resource")
        if isinstance(resource, dict):
            if resource.get("type"):
                fields["resource_type"] = str(resource["type"])
            if resource.get("id"):
                fields["resource_id"] = str(resource["id"])
            if resource.get("label"):
                fields["resource_label"] = str(resource["label"])
        # Clamped to the four levels exactly as the index worker clamps it.
        severity = str(activity.get("severity") or "")
        fields["severity"] = (
            severity if severity in ("info", "warning", "error", "critical") else "info"
        )
    return fields


def get_audit_record(tenant_id: str, event_id: str) -> dict[str, Any] | None:
    """Fetch a single activity record by tenant and event ID.

    Shaped like the index document (minus ``summary``/``ingested_at``, which the
    index worker derives); ``expires_at`` is retention bookkeeping and is not
    returned.
    """
    # ``PK``/``SK`` uppercase, matching the table's key schema. Lowercase here returned
    # nothing for every event, so a single-event read was always a 404.
    resp = _table().get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": f"AUDIT#{event_id}"})
    item = resp.get("Item")
    if not item:
        return None
    detail = item.get("detail") or {}
    return {
        "event_id": item["event_id"],
        "tenant_id": item["tenant_id"],
        "source": item["source"],
        "detail_type": item["detail_type"],
        **_flatten(detail),
        "detail": detail,
        "timestamp": item["timestamp"],
        "source_region": item.get("source_region"),
        "source_account_id": item.get("source_account_id"),
    }


# ---------------------------------------------------------------------------
# Export jobs — `PK=TENANT#{tenant}`, `SK=EXPORT#{job_id}`. The job is the
# durable handle the UI polls; the worker owns the status transitions.
# ---------------------------------------------------------------------------


def put_export_job(tenant_id: str, job: dict[str, Any]) -> None:
    """Create the pending job record (API side, before the async invoke)."""
    _table().put_item(
        Item={
            "PK": f"TENANT#{tenant_id}",
            "SK": f"EXPORT#{job['job_id']}",
            "expires_at": int(time.time()) + EXPORT_JOB_TTL_SECONDS,
            **job,
        }
    )


def get_export_job(tenant_id: str, job_id: str) -> dict[str, Any] | None:
    resp = _table().get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXPORT#{job_id}"})
    item = resp.get("Item")
    if not item:
        return None
    return {k: v for k, v in item.items() if k not in ("PK", "SK", "expires_at")}
