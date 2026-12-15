"""Business logic for audit event processing."""

import json
import os
import time

import boto3

try:
    from . import repositories, search_gateway
    from .models import IntegrationAuditRecord
except ImportError:
    import repositories  # type: ignore[no-redef]
    import search_gateway  # type: ignore[no-redef]

    from models import IntegrationAuditRecord  # type: ignore[no-redef]

from domain.events import FgacDenial
from domain.exceptions import FgacDenialError, OpenSearchError

from shared_utilities.events import publish_event

_sqs = boto3.client("sqs")


def begin_batch() -> None:
    """Start an SQS batch: the erasure marker is read again, once per tenant."""
    repositories.begin_batch()


def process_event(
    event_id: str,
    tenant_id: str,
    source: str,
    detail_type: str,
    detail: dict,
    timestamp: str,
) -> None:
    """Process a single audit event: persist to DynamoDB, index to OpenSearch."""
    retention_days = int(os.environ.get("AUDIT_DYNAMO_RETENTION_DAYS", "90"))
    expires_at = int(time.time()) + retention_days * 86400

    record = IntegrationAuditRecord(
        event_id=event_id,
        tenant_id=tenant_id,
        source=source,
        detail_type=detail_type,
        detail=detail,
        timestamp=timestamp,
        expires_at=expires_at,
        source_region=detail.get("sourceRegion"),
        source_account_id=detail.get("sourceAccountId"),
    )

    # DynamoDB write (idempotent)
    if repositories.put_audit_record(record) is False:
        return  # the tenant's erasure has started: nothing else is kept or indexed

    # Audit-logs write (raw compliance record)
    try:
        search_gateway.index_audit_event(record)
    except FgacDenialError:
        _publish_fgac_denial(tenant_id, "index", "audit-event")
        return  # Skip activity-logs write
    except OpenSearchError:
        # Enqueue for retry — DynamoDB is source of truth
        _sqs.send_message(
            QueueUrl=os.environ["AUDIT_INDEX_RETRY_QUEUE_URL"],
            MessageBody=json.dumps({"event_id": event_id, "tenant_id": tenant_id}),
        )

    # Activity-logs write (structured activity record)
    try:
        search_gateway.index_activity_event(record)
    except FgacDenialError:
        _publish_fgac_denial(tenant_id, "index", "activity-event")
    except OpenSearchError:
        _sqs.send_message(
            QueueUrl=os.environ["AUDIT_INDEX_RETRY_QUEUE_URL"],
            MessageBody=json.dumps(
                {
                    "event_id": event_id,
                    "tenant_id": tenant_id,
                    "stream": "activity",
                }
            ),
        )


def _publish_fgac_denial(tenant_id: str, action: str, resource_scope: str) -> None:
    """Publish an FgacDenial event to EventBridge."""
    denial = FgacDenial(
        tenant_id=tenant_id,
        domain="audit",
        action=action,
        resource_scope=resource_scope,
    )
    publish_event(denial)
