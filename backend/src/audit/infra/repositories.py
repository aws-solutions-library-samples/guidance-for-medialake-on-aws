"""DynamoDB adapter for audit records."""

import os
from dataclasses import asdict
from typing import Any

import boto3
from botocore.exceptions import ClientError
from domain.models import AuditQuery, AuditRecord

_table_name = os.environ.get("AUDIT_TABLE_NAME", "")
_dynamodb = boto3.resource("dynamodb")


def _table():
    return _dynamodb.Table(_table_name)


def put_audit_record(record: AuditRecord) -> None:
    """Write an audit record. Silently ignores duplicates (idempotent)."""
    item: dict[str, Any] = {
        "PK": f"TENANT#{record.tenant_id}",
        "SK": f"AUDIT#{record.event_id}",
        **asdict(record),
    }
    try:
        _table().put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(SK)",
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return  # duplicate — idempotent
        raise


def get_audit_record(tenant_id: str, event_id: str) -> AuditRecord | None:
    """Fetch a single audit record by tenant and event ID."""
    resp = _table().get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": f"AUDIT#{event_id}"})
    item = resp.get("Item")
    if not item:
        return None
    return AuditRecord(
        event_id=item["event_id"],
        tenant_id=item["tenant_id"],
        source=item["source"],
        detail_type=item["detail_type"],
        detail=item["detail"],
        timestamp=item["timestamp"],
        expires_at=int(item["expires_at"]),
        source_region=item.get("source_region"),
        source_account_id=item.get("source_account_id"),
    )


def list_audit_records(query: AuditQuery) -> dict[str, Any]:
    """Query audit records for a tenant with optional pagination."""
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk_prefix)",
        "ExpressionAttributeValues": {
            ":pk": f"TENANT#{query.tenant_id}",
            ":sk_prefix": "AUDIT#",
        },
        "Limit": query.page_size,
        "ScanIndexForward": False,
    }
    if query.cursor:
        import base64
        import json

        kwargs["ExclusiveStartKey"] = json.loads(
            base64.urlsafe_b64decode(query.cursor.encode()).decode()
        )

    resp = _table().query(**kwargs)
    items = [
        AuditRecord(
            event_id=i["event_id"],
            tenant_id=i["tenant_id"],
            source=i["source"],
            detail_type=i["detail_type"],
            detail=i["detail"],
            timestamp=i["timestamp"],
            expires_at=int(i["expires_at"]),
            source_region=i.get("source_region"),
            source_account_id=i.get("source_account_id"),
        )
        for i in resp.get("Items", [])
    ]

    next_cursor = None
    last_key = resp.get("LastEvaluatedKey")
    if last_key:
        import base64
        import json

        next_cursor = base64.urlsafe_b64encode(json.dumps(last_key, default=str).encode()).decode()

    return {"items": items, "next_cursor": next_cursor}
