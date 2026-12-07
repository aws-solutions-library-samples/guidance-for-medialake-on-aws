"""Integration Service domain models — pure Python, no AWS imports."""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from shared_utilities.health import HealthBand
from shared_utilities.models import BaseRequest, BaseResponse, InternalModel

# --- Enums ---


class IntegrationType(StrEnum):
    """What an integration connects to (its purpose axis).

    ``ai_provider`` was removed: it and ``inference_provider`` were value-identical
    aliases, and the two spellings had already drifted apart between the backend
    and the UI tab filter. ``inference_provider`` is the single canonical name.

    ``secure_value`` is the odd one out — it connects to nothing. It stores a
    sensitive value that is not an external-system credential (a salt, a signing
    key, a private webhook URL), so it has no endpoint and no connection test.
    """

    INFERENCE_PROVIDER = "inference_provider"
    SEARCH_PROVIDER = "search_provider"
    STORAGE_CONNECTOR = "storage_connector"
    PIPELINE_NODE = "pipeline_node"
    SECURE_VALUE = "secure_value"
    NOTIFICATION_CHANNEL = "notification_channel"
    CUSTOM = "custom"


class IntegrationScope(StrEnum):
    """Who may see and use an integration.

    Only ``TENANT`` is enforced today — every integration is visible to its whole
    tenant, which is the behaviour the platform shipped with. The narrower values
    exist now so the field, its GSI-able shape and the API contract are in place
    before enforcement is switched on (ABAC, AVP-gated), rather than requiring a
    data migration later. Platform/tenant admins always see everything regardless
    of scope; that is a policy, not a schema exception.
    """

    TENANT = "tenant"
    TEAM = "team"
    OWNER = "owner"


class ShareAccess(StrEnum):
    """What a share grants on an integration."""

    USE = "use"
    MANAGE = "manage"


class AuthMethod(StrEnum):
    """Supported authentication methods."""

    BASIC_AUTH = "basic_auth"
    API_KEY = "api_key"
    OAUTH2_CLIENT_CREDENTIALS = "oauth2_client_credentials"
    OAUTH2_AUTHORIZATION_CODE = "oauth2_authorization_code"
    AWS_IAM_ROLE = "aws_iam_role"
    #: A stored secret with no external-auth semantics — the single ``value`` field
    #: of a ``secure_value`` integration. Nothing is authenticated with it here; the
    #: consumer decides what it means.
    OPAQUE = "opaque"


class IntegrationStatus(StrEnum):
    """Integration lifecycle statuses."""

    PENDING = "pending"
    ACTIVE = "active"
    INACTIVE = "inactive"
    EXPIRED = "expired"
    ROTATING = "rotating"
    FAILED = "failed"
    REVOKED = "revoked"
    DELETED = "deleted"


#: Integration health levels are the canonical health bands, not a local copy.
#: The four-value enum this replaces was value-identical apart from spelling
#: ``error`` as ``unhealthy``, which was enough to stop an integration's health
#: being compared with, or rolled up alongside, anything else on the platform.
HealthStatusLevel = HealthBand


class AuditAction(StrEnum):
    """Audit log action types."""

    INTEGRATION_CREATED = "integration_created"
    INTEGRATION_UPDATED = "integration_updated"
    INTEGRATION_DELETED = "integration_deleted"
    CREDENTIAL_ACCESSED = "credential_accessed"
    CREDENTIAL_ROTATED = "credential_rotated"
    CONNECTION_TESTED = "connection_tested"
    ROTATION_REMINDER_SENT = "rotation_reminder_sent"


# --- Value Objects ---


class HealthStatus(BaseModel):
    """Health status computed from credential access audit data."""

    status: HealthStatusLevel = HealthStatusLevel.UNKNOWN
    last_checked_at: datetime | None = None
    last_successful_use_at: datetime | None = None
    last_failure_at: datetime | None = None
    success_count_24h: int = 0
    failure_count_24h: int = 0
    error_rate_24h: float = 0.0
    avg_latency_ms_24h: float | None = None


class IntegrationShare(BaseModel):
    """An explicit grant to a principal outside the integration's scope."""

    principal: str = Field(min_length=1, max_length=256)
    access: ShareAccess = ShareAccess.USE


class RotationConfig(BaseModel):
    """Credential rotation configuration.

    Accepts camelCase AND snake_case keys. It arrives from the API nested inside a
    camelCase request (``rotationConfig: {"intervalDays": 30}``), and it comes back
    from DynamoDB in snake_case. It used to accept snake_case only, and pydantic's
    default ``extra="ignore"`` then dropped the UI's ``intervalDays`` without a word:
    measured on a test deployment, a schedule saved as 30 days was stored as the 90-day default.
    Serialisation stays snake_case (``by_alias`` is off by default), which is what
    the stored record and the reminder worker read.

    ``last_rotated_at`` and ``next_rotation_at`` are SERVER-OWNED — see
    :func:`schedule_rotation`. A client may send them, and they are recomputed.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    enabled: bool = False
    rotation_type: str = "manual"
    interval_days: int = Field(ge=1, le=365, default=90)
    last_rotated_at: datetime | None = None
    next_rotation_at: datetime | None = None
    reminder_days_before: list[int] = Field(default_factory=lambda: [14, 7, 3, 1], max_length=10)
    auto_rotate: bool = False


def schedule_rotation(
    config: "RotationConfig | dict | None",
    *,
    last_rotated_at: datetime | None,
    anchor: datetime,
) -> "RotationConfig | None":
    """The rotation config with its server-owned dates filled in.

    ``next_rotation_at`` is the due date the rotation-reminder worker and the
    console's rotation badge read. Nothing used to set it: rotation computed a due
    date for its own response and never stored it, so reminders never fired and the
    badge never showed. This is the one place that decides it.

    Args:
        config: The schedule as sent or as stored. ``None`` stays ``None``.
        last_rotated_at: When the credential last changed, if known.
        anchor: What "last changed" means when it is not known — the
            integration's creation time.
    """
    if config is None:
        return None
    parsed = config if isinstance(config, RotationConfig) else RotationConfig.model_validate(config)
    next_due = (
        (last_rotated_at or anchor) + timedelta(days=parsed.interval_days)
        if parsed.enabled
        else None
    )
    return parsed.model_copy(
        update={"last_rotated_at": last_rotated_at, "next_rotation_at": next_due}
    )


# --- Core Entities ---


class Integration(InternalModel):
    """Core integration entity — references credentials via secret_arn only.

    Internal storage/domain model with pure snake_case fields. The wire-format
    response model is `IntegrationResponse` in `api/models.py`.
    """

    tenant_id: str
    integration_id: str
    name: str = Field(min_length=1, max_length=100)
    display_name: str = Field(max_length=255, default="")
    description: str = Field(max_length=500, default="")
    type: IntegrationType
    provider: str | None = None
    auth_method: AuthMethod
    secret_arn: str
    secret_version: str = Field(default="v1")
    tags: list[str] = Field(default_factory=list, max_length=20)
    #: Node types (pipeline ``node_id``s) allowed to use this credential. A node whose
    #: credential field is scoped by node type (``credential_scope: node_type``, e.g.
    #: ``http-request``) may bind only integrations that list its type; for any other
    #: node a non-empty list still restricts who may bind it. Empty: no node-type rule.
    node_types: list[str] = Field(default_factory=list, max_length=20)
    #: Optional URL permission: hosts this credential may be sent to (``api.example.com``
    #: or ``*.example.com``). Empty: no host rule of its own; a node-type-scoped field
    #: then sends it to whatever host the pipeline calls, and a manifest that declares
    #: hosts still limits it to those.
    allowed_hosts: list[str] = Field(default_factory=list, max_length=20)
    status: IntegrationStatus = IntegrationStatus.ACTIVE
    health: HealthStatus = Field(default_factory=HealthStatus)
    rotation_config: RotationConfig | None = Field(default=None)
    # OAuth configuration and token state
    oauth_config: dict | None = Field(default=None)
    oauth_state: dict | None = Field(default=None)
    owner: str
    created_by: str
    # Visibility (see IntegrationScope). Defaults to tenant-wide, which is the
    # enforced behaviour today.
    scope: IntegrationScope = IntegrationScope.TENANT
    team_id: str | None = None
    shares: list[IntegrationShare] = Field(default_factory=list, max_length=50)
    version: int = 1
    created_at: datetime
    updated_at: datetime


class IntegrationAuditRecord(BaseModel):
    """Audit log entry for credential access and integration lifecycle events."""

    tenant_id: str
    audit_id: str
    integration_id: str
    action: AuditAction
    performed_by: str
    performed_by_service: str | None = None
    pipeline_execution_id: str | None = None
    node_id: str | None = None
    result: str  # "success" | "failure"
    ip_address: str | None = None
    user_agent: str | None = None
    timestamp: datetime
    metadata: dict | None = None
    ttl: int  # epoch seconds, 180-day retention


# --- Request Models ---


class CreateIntegrationRequest(BaseRequest):
    """Request body for POST /integrations.

    ``name`` is the technical key the service resolves credentials by. It is
    optional: the UI sends only ``display_name`` and the service derives a unique
    ``name`` from it (see ``integration_name``). Callers that already hold a key —
    scripts, templates — may still send ``name`` explicitly. One of the two must be
    present, or there is nothing to call the integration.
    """

    name: str = Field(default="", max_length=100)
    display_name: str = Field(max_length=255, default="")
    description: str = Field(max_length=500, default="")
    type: IntegrationType
    provider: str | None = None
    auth_method: AuthMethod
    credentials: dict
    tags: list[str] = Field(default_factory=list, max_length=20)
    node_types: list[str] = Field(default_factory=list, max_length=20)
    allowed_hosts: list[str] = Field(default_factory=list, max_length=20)
    rotation_config: RotationConfig | None = Field(default=None)

    @model_validator(mode="after")
    def _require_a_name(self) -> "CreateIntegrationRequest":
        if not self.name.strip() and not self.display_name.strip():
            raise ValueError("displayName is required")
        return self


class UpdateIntegrationRequest(BaseRequest):
    """Request body for PUT /integrations/<id>."""

    display_name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=500)
    tags: list[str] | None = Field(default=None, max_length=20)
    node_types: list[str] | None = Field(default=None, max_length=20)
    allowed_hosts: list[str] | None = Field(default=None, max_length=20)
    credentials: dict | None = None
    rotation_config: RotationConfig | None = Field(default=None)
    version: int  # Required for optimistic locking


class RotateCredentialsRequest(BaseRequest):
    """Request body for POST /integrations/<id>/rotate."""

    credentials: dict


# --- Response Models ---


class ConnectionTestResult(BaseResponse):
    """Result of a connection test.

    The first four fields are the original shape. ``probe``, ``reason``, ``checks``
    and ``facts`` say which provider probe ran, why it passed or failed, every check it
    made, and what non-secret facts it learned (``domain/probes.py``).
    """

    status: str  # "success" | "failure"
    latency_ms: float
    message: str
    tested_at: datetime
    probe: str = "default"
    reason: str = "OK"
    checks: list[dict[str, str]] = Field(default_factory=list)
    facts: dict[str, Any] = Field(default_factory=dict)


class RotationResult(BaseResponse):
    """Result of a credential rotation."""

    integration_id: str
    secret_version: str
    rotated_at: datetime
    next_rotation_at: datetime | None = None
    version_stage: str


class ResolvedCredential(BaseResponse):
    """Credential resolution result for internal API consumers."""

    integration_id: str
    secret_arn: str
    auth_method: AuthMethod
    status: IntegrationStatus
    version_stage: str = "AWSCURRENT"
    provider: str | None = None
    #: The integration's purpose axis, so a consumer whose declaration narrows the
    #: integrations it accepts (a connector's ``integration_reference`` parameter)
    #: can check the fit without reading the integration. Metadata, never a value.
    type: str | None = None
    node_types: list[str] = Field(default_factory=list)
    allowed_hosts: list[str] = Field(default_factory=list)
