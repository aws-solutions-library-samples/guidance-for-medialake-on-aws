"""Audit domain models — pure Python, no AWS imports."""

from dataclasses import dataclass


@dataclass
class IntegrationAuditRecord:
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
