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
    # ConsistentRead: the retry message can arrive moments after the ingest
    # worker's Put, and an eventually-consistent miss here acks the message —
    # the document would stay missing from the index forever.
    resp = _table().get_item(
        Key={"PK": f"TENANT#{tenant_id}", "SK": f"AUDIT#{event_id}"}, ConsistentRead=True
    )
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
        # Satellite provenance, when the record carries it — the re-indexed
        # document must match what the first write would have stored.
        source_region=item.get("source_region"),
        source_account_id=item.get("source_account_id"),
    )
