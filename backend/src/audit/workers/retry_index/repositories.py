"""DynamoDB adapter for audit records."""

import os

import boto3

try:
    from .models import IntegrationAuditRecord
except ImportError:
    from models import IntegrationAuditRecord  # type: ignore[no-redef]

_table_name = os.environ.get("AUDIT_TABLE_NAME", "")
_dynamodb = boto3.resource("dynamodb")


def _table():
    return _dynamodb.Table(_table_name)


def get_audit_record(tenant_id: str, event_id: str) -> IntegrationAuditRecord | None:
    """Fetch a single audit record by tenant and event ID."""
    # ``PK``/``SK`` uppercase, matching the table's key schema. Lowercase here meant
    # this lookup silently returned nothing for every record.
    resp = _table().get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": f"AUDIT#{event_id}"})
    item = resp.get("Item")
    if not item:
        return None
    return IntegrationAuditRecord(
        event_id=item["event_id"],
        tenant_id=item["tenant_id"],
        source=item["source"],
        detail_type=item["detail_type"],
        detail=item["detail"],
        timestamp=item["timestamp"],
        expires_at=int(item["expires_at"]),
    )
