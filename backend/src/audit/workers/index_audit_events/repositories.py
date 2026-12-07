"""DynamoDB adapter for audit records."""

import json
import os
from dataclasses import asdict
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

try:
    from .models import IntegrationAuditRecord
except ImportError:
    from models import IntegrationAuditRecord  # type: ignore[no-redef]

_table_name = os.environ.get("AUDIT_TABLE_NAME", "")
_dynamodb = boto3.resource("dynamodb")


def _table():
    return _dynamodb.Table(_table_name)


def _dynamo_safe(value: Any) -> Any:
    """``value`` with every float as a ``Decimal`` — the only number type boto3 writes.

    The detail is a parsed EventBridge payload, so any fractional number arrives as a
    Python ``float``, and the resource layer refuses the WHOLE item with ``TypeError:
    Float types are not supported``. That is every ``NodeRunCompleted``
    (``duration_ms``) and every event carrying a score or a
    cost, so those events failed, dead-lettered and never reached the audit table.
    Round-tripped through ``json`` with ``parse_float=Decimal``
    so a float's exact decimal rendering is kept (``Decimal(0.1)`` would store the
    binary expansion) and nested lists/dicts are converted in one pass.
    """
    return json.loads(json.dumps(value), parse_float=Decimal)


def put_audit_record(record: IntegrationAuditRecord) -> None:
    """Write an audit record. Silently ignores duplicates (idempotent).

    ``PK``/``SK`` uppercase, matching the table's key schema and the platform
    convention; any other spelling fails every write with
    ``ValidationException: Missing the key PK``.
    """
    item: dict[str, Any] = _dynamo_safe(
        {
            "PK": f"TENANT#{record.tenant_id}",
            "SK": f"AUDIT#{record.event_id}",
            **asdict(record),
        }
    )
    try:
        _table().put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(SK)",
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return  # duplicate — idempotent
        raise


def get_audit_record(tenant_id: str, event_id: str) -> IntegrationAuditRecord | None:
    """Fetch a single audit record by tenant and event ID."""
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
        source_region=item.get("source_region"),
        source_account_id=item.get("source_account_id"),
    )
