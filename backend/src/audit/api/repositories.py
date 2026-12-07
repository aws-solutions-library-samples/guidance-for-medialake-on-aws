"""DynamoDB adapter for audit records."""

import os

import boto3

from models import AuditRecordResponse

_table_name = os.environ.get("AUDIT_TABLE_NAME", "")
_dynamodb = boto3.resource("dynamodb")


def _table():
    return _dynamodb.Table(_table_name)


def get_audit_record(tenant_id: str, event_id: str) -> AuditRecordResponse | None:
    """Fetch a single audit record by tenant and event ID."""
    # ``PK``/``SK`` uppercase, matching the table's key schema. Lowercase here returned
    # nothing for every event, so a single-event read was always a 404.
    resp = _table().get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": f"AUDIT#{event_id}"})
    item = resp.get("Item")
    if not item:
        return None
    return AuditRecordResponse(
        event_id=item["event_id"],
        tenant_id=item["tenant_id"],
        source=item["source"],
        detail_type=item["detail_type"],
        detail=item["detail"],
        timestamp=item["timestamp"],
        expires_at=int(item["expires_at"]),
    )
