"""Audit domain models — pure Python, no AWS imports."""

from dataclasses import dataclass


@dataclass
class AuditRecord:
    """A single audit event persisted to DynamoDB and OpenSearch."""

    event_id: str
    tenant_id: str
    source: str
    detail_type: str
    detail: dict
    timestamp: str
    expires_at: int
    source_region: str | None = None
    source_account_id: str | None = None


@dataclass
class AuditQuery:
    """Query parameters for listing audit events."""

    tenant_id: str
    event_type: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    cursor: str | None = None
    page_size: int = 20
