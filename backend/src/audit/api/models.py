"""Pydantic models for the Activity API layer.

Request/response models for the ``/activity`` endpoints. The domain-layer
AuditRecord dataclass remains in ``audit/domain/models.py``.
"""

from typing import Any, Literal

from pydantic import Field

from shared_utilities.models import BaseRequest, BaseResponse

#: The one event class excluded from the default list view. Authorizer
#: decisions are emitted for EVERY authenticated request, so mixed into the
#: activity stream they bury everything a human came to read. They stay
#: recorded and indexed; the list route excludes them server-side unless the
#: caller asks (``includeAuthDecisions=true`` — the Authorization decisions tab).
AUTH_DECISION_DETAIL_TYPE = "AuthorizationDecision"


class ActivityEventResponse(BaseResponse):
    """One activity event, as the list/get routes return it.

    The flattened semantic fields are optional: an event whose emitter declared
    no ``activity`` block (the shrinking un-annotated set) still lists, with
    only the envelope fields populated. ``expires_at`` is retention
    bookkeeping, not activity, and is deliberately NOT exposed.
    """

    event_id: str = Field(..., description="Unique activity event identifier")
    tenant_id: str = Field(..., description="Tenant that owns this event")
    source: str = Field(..., description="Event source service")
    detail_type: str = Field(..., description="Type of event")
    timestamp: str = Field(..., description="ISO 8601 event timestamp")
    # Emitter-declared semantics, flattened by the index worker.
    actor_id: str | None = Field(default=None, description="Actor id ({type}:{id})")
    actor_type: str | None = Field(default=None, description="user / service / api_key / system")
    actor_label: str | None = Field(default=None, description="Actor display label at emit time")
    action_type: str | None = Field(default=None, description="What the actor did (verb)")
    resource_type: str | None = Field(default=None, description="Kind of resource acted on")
    resource_id: str | None = Field(default=None, description="Id of the resource acted on")
    resource_label: str | None = Field(
        default=None, description="Resource display label at emit time"
    )
    severity: str | None = Field(default=None, description="info / warning / error / critical")
    summary: str | None = Field(default=None, description="One free-text line for search")
    detail: dict[str, Any] = Field(..., description="Raw event payload")


class ActivityQueryRequest(BaseRequest):
    """Query parameters for listing activity events (FGAC-scoped).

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
    detail_type: str | None = Field(default=None, description="Filter by event type")
    source: str | None = Field(default=None, description="Filter by emitting service")
    actor_id: str | None = Field(default=None, description="Filter by actor id ({type}:{id})")
    actor_type: str | None = Field(default=None, description="Filter by actor type")
    action_type: str | None = Field(default=None, description="Filter by action verb")
    resource_type: str | None = Field(default=None, description="Filter by resource kind")
    resource_id: str | None = Field(default=None, description="Filter by resource id")
    severity: str | None = Field(
        default=None, description="Filter by severity (info/warning/error/critical)"
    )
    q: str | None = Field(default=None, description="Free-text match on the summary line")
    include_auth_decisions: bool = Field(
        default=False,
        description="Include AuthorizationDecision events (excluded by default)",
    )
    created_after: str | None = Field(default=None, description="Range filter start (ISO 8601)")
    created_before: str | None = Field(default=None, description="Range filter end (ISO 8601)")
    cursor: str | None = Field(
        default=None, description="Opaque pagination cursor from the previous page"
    )
    page_size: int = Field(default=20, ge=1, le=100, description="Items per page")


class ActivityExportRequest(BaseRequest):
    """POST /activity/export body: a format plus the same filters as the list."""

    format: Literal["csv", "ndjson"] = Field(default="csv", description="Export file format")
    detail_type: str | None = None
    source: str | None = None
    actor_id: str | None = None
    actor_type: str | None = None
    action_type: str | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    severity: str | None = None
    q: str | None = None
    include_auth_decisions: bool = False
    created_after: str | None = None
    created_before: str | None = None
    # Platform lens (validated against platform.activity authority at the route).
    platform_scope: bool = False
    tenant_id: str | None = None


class ActivityExportJobResponse(BaseResponse):
    """Status of one export job.

    ``download_url`` is minted fresh on every read (presigned URLs from a
    Lambda role cannot outlive its session credentials); the JOB is what lives
    for 7 days, after which the record's TTL removes it and the file's
    lifecycle rule deletes it.
    """

    job_id: str = Field(..., description="Export job identifier")
    status: Literal["pending", "running", "complete", "failed"] = Field(
        ..., description="Job state"
    )
    format: str = Field(..., description="csv or ndjson")
    requested_at: str = Field(..., description="ISO 8601 creation time")
    row_count: int | None = Field(default=None, description="Rows written (complete only)")
    truncated: bool | None = Field(
        default=None, description="True when the 50k row ceiling cut the result"
    )
    error: str | None = Field(default=None, description="Failure reason (failed only)")
    download_url: str | None = Field(
        default=None, description="Presigned download URL (complete only)"
    )
