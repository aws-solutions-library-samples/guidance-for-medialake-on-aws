"""Pydantic models for the Audit API layer.

Provides request/response models for audit endpoints.
Domain-layer AuditRecord dataclass remains in audit/domain/models.py.
"""

from typing import Any

from pydantic import Field

from shared_utilities.models import BaseRequest, BaseResponse


class AuditRecordResponse(BaseResponse):
    """Response model for a single audit event."""

    event_id: str = Field(..., description="Unique audit event identifier")
    tenant_id: str = Field(..., description="Tenant that owns this event")
    source: str = Field(..., description="Event source service")
    detail_type: str = Field(..., description="Type of audit event")
    detail: dict[str, Any] = Field(..., description="Event payload")
    timestamp: str = Field(..., description="ISO 8601 event timestamp")
    expires_at: int = Field(..., description="TTL epoch timestamp")


class AuditQueryRequest(BaseRequest):
    """Query parameters for listing audit events (FGAC-scoped).

    ``tenant_id`` is set programmatically from the request context for a tenant
    admin (never client-supplied) — this is the FGAC scope that prevents seeing
    another tenant's records. A PLATFORM admin may instead query platform scope:
    ``platform_scope=True`` drops the tenant term (cross-tenant), optionally
    narrowed to a single ``tenant_id`` the platform admin explicitly requests.
    """

    tenant_id: str | None = Field(
        default=None, description="Tenant scope (from context for tenant admins)"
    )
    platform_scope: bool = Field(
        default=False, description="Platform-admin cross-tenant query (drops tenant term)"
    )
    event_type: str | None = Field(default=None, description="Filter by event type")
    actor: str | None = Field(
        default=None, description="Filter by actor (performed_by: user_id / service:{id})"
    )
    severity: str | None = Field(
        default=None, description="Filter by severity (info/warning/critical)"
    )
    created_after: str | None = Field(default=None, description="Range filter start (ISO 8601)")
    created_before: str | None = Field(default=None, description="Range filter end (ISO 8601)")
    cursor: str | None = Field(default=None, description="Pagination cursor")
    page_size: int = Field(default=20, ge=1, le=100, description="Items per page")
