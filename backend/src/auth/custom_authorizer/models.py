"""Pydantic models for the custom authorizer."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class AuthStrategy(StrEnum):
    """Authentication strategy types."""

    JWT = "jwt"
    IAM = "iam"
    API_KEY = "api_key"
    #: A gateway's Media Lake target with its OAuth token.
    GATEWAY = "gateway"


class PrincipalType(StrEnum):
    """Principal types."""

    USER = "user"
    SERVICE = "service"
    API_KEY = "api_key"


class Decision(StrEnum):
    """Authorization decision."""

    ALLOW = "Allow"
    DENY = "Deny"


# ============================================================================
# Request Models
# ============================================================================


class AuthorizerEvent(BaseModel):
    """API Gateway authorizer event."""

    type: str
    method_arn: str = Field(alias="methodArn")
    authorization_token: str | None = Field(default=None, alias="authorizationToken")
    headers: dict[str, str] | None = Field(default_factory=dict)
    multi_value_headers: dict[str, list[str]] | None = Field(
        default=None, alias="multiValueHeaders"
    )
    query_string_parameters: dict[str, str] | None = Field(
        default=None, alias="queryStringParameters"
    )
    request_context: dict[str, Any] = Field(default_factory=dict, alias="requestContext")
    identity_source: str | None = Field(default=None, alias="identitySource")

    model_config = {"populate_by_name": True}


# ============================================================================
# Authentication Models
# ============================================================================


class JWTClaims(BaseModel):
    """JWT token claims."""

    sub: str
    email: str | None = None
    #: ``given family`` from the pre-token trigger: the activity log's actor label.
    name: str | None = None
    username: str | None = None
    # tenant_id from custom:tenant_id claim — required for tenant isolation
    tenant_id: str | None = Field(None, alias="custom:tenant_id")
    permissions: str | None = Field(None, alias="custom:permissions")
    # custom:teams — comma-separated, sorted union of the user's team names
    # (the token claim contract; access token only). These are authority
    # inputs to the AVP decision — surfaced as principal
    # parent groups so tenant/team-scoped Cedar policies can match.
    teams: str | None = Field(None, alias="custom:teams")
    # cognito:groups is deliberately not modelled: groups are pool-wide names
    # shared by every tenant and are never an authorization input.
    exp: int
    iat: int
    iss: str
    token_use: str = "access"
    client_id: str | None = None
    scope: str | None = None

    class Config:
        populate_by_name = True


class APIKeyRecord(BaseModel):
    """API Key record from DynamoDB.

    Authority is modelled as the ``allowed_actions`` capability array (resolved
    into ``Principal.permissions``); a permission-set-backed model is a separate
    concern. Only the ``key_hash``
    (HMAC-SHA256 hex using the platform's API_KEY_HMAC_SECRET) is ever
    persisted — never the plaintext. HMAC prevents offline brute-force if the
    table is compromised (attacker also needs the secret from Secrets Manager).

    Hash-index convention (wired to the provisioned ``HashIndex`` GSI so lookup
    is O(1) with no table scan and is tenant-independent for the first hop):
        ``GSI1PK = "HASH#{keyHash}"``, ``GSI1SK = "APIKEY"``.
    """

    key_id: str = Field(alias="keyId")
    key_hash: str = Field(alias="keyHash")
    key_prefix: str = Field(alias="keyPrefix")
    tenant_id: str = Field(alias="tenantId")
    name: str
    status: str
    expires_at: str = Field(alias="expiresAt")
    #: Only ``requestsPerMinute`` is enforced. Seeded records also carry
    #: ``burstLimit``, which nothing reads — the limiter is a fixed 60s window with
    #: no separate burst allowance, so tuning that key has no effect.
    rate_limit: dict[str, int] = Field(alias="rateLimit")
    allowed_ips: list[str] = Field(default_factory=list, alias="allowedIPs")
    allowed_actions: list[str] = Field(default_factory=list, alias="allowedActions")
    allowed_resources: list[str] = Field(default_factory=list, alias="allowedResources")
    created_by: str = Field(alias="createdBy")
    created_at: str = Field(alias="createdAt")
    last_used_at: str | None = Field(default=None, alias="lastUsedAt")
    usage_count: int = Field(default=0, alias="usageCount")
    # Hash-index GSI attributes — populated at issuance so the authorizer can
    # resolve a presented key via ``table.query(IndexName="HashIndex", ...)``.
    gsi1_pk: str = Field(default="", alias="GSI1PK")
    gsi1_sk: str = Field(default="", alias="GSI1SK")
    # Set on the OLD key when it is rotated: the moment after which this key is
    # no longer valid (the rotation grace window elapsed). The authorizer denies
    # a presented key past this instant so the old secret auto-revokes on read,
    # even though its stored ``status`` may still read ``active`` until a
    # background sweep flips it (AC #3 — rotate auto-revokes after grace).
    grace_expires_at: str | None = Field(default=None, alias="graceExpiresAt")

    model_config = {"populate_by_name": True}


class ServiceIdentity(BaseModel):
    """Service identity record (``SERVICE#{id}`` / ``IDENTITY`` in the auth table).

    WHO may act as a service is not on this record: it is the ``medialake:service-ids``
    tag on the caller's IAM role, read by the authorizer after STS verifies the
    caller's identity proof (signed service identity). The record holds
    WHAT the service may do — its capability ceiling.
    """

    service_id: str = Field(alias="serviceId")
    #: Informational. Binding is by role tag, not by comparing this ARN.
    role_arn: str = Field(default="", alias="roleArn")
    allowed_actions: list[str] = Field(default_factory=list, alias="allowedActions")
    #: Only ``requestsPerMinute`` is enforced. Seeded records also carry
    #: ``burstLimit``, which nothing reads — the limiter is a fixed 60s window with
    #: no separate burst allowance, so tuning that key has no effect.
    rate_limit: dict[str, int] = Field(alias="rateLimit")
    # Always true: a service call without a verified signed identity is refused
    # whatever this field says. The seeder writes it so the record states the rule,
    # and a guardrail fails the build on a record without it.
    require_signed_identity: bool = Field(default=True, alias="requireSignedIdentity")
    # Actions this service may exercise ONLY while acting on behalf of a user
    # whose own permissions also allow them. Purely documentary on the record —
    # enforcement is the ceiling-intersect-actor rule in the IAM strategy.
    requires_on_behalf_of: bool = Field(default=False, alias="requiresOnBehalfOf")
    #: Whether this service may name a human actor at all (``X-On-Behalf-Of-User``,
    #: or the AgentCore Gateway's ``X-User-*`` headers). Off unless the seeder sets
    #: it: a service acting for a person it never authenticated must be one that is
    #: trusted to (``constants.ServiceIdentity.ON_BEHALF_OF_SERVICES``). A
    #: tenant-scoped runtime role never may, whatever this says.
    allow_on_behalf_of: bool = Field(default=False, alias="allowOnBehalfOf")

    model_config = {"populate_by_name": True}


# ============================================================================
# Principal Models
# ============================================================================


class Principal(BaseModel):
    """Standardized principal object."""

    principal_type: PrincipalType = Field(alias="principalType")
    principal_id: str = Field(alias="principalId")
    tenant_id: str = Field(alias="tenantId")
    email: str | None = None
    #: The person's display name (the token's ``name`` claim); None for non-users.
    display_name: str | None = Field(default=None, alias="displayName")
    # teams — the user's team ids in the active tenant, from custom:teams. Fed
    # as AVP principal parents.
    teams: list[str] = Field(default_factory=list)
    # member_role — the member's role in the active tenant, read fresh from the
    # membership row by the authorizer (never a token claim: Req 6.7). Lets grant
    # filters include the role's permission set (a ROLE assignment).
    member_role: str | None = Field(default=None, alias="memberRole")
    permissions: list[str] = Field(default_factory=list)
    auth_strategy: AuthStrategy = Field(alias="authStrategy")
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


# ============================================================================
# Authorization Models
# ============================================================================


class AVPEntity(BaseModel):
    """Amazon Verified Permissions entity."""

    entity_type: str = Field(alias="entityType")
    entity_id: str = Field(alias="entityId")
    attributes: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class AVPRequest(BaseModel):
    """AVP IsAuthorized request."""

    principal: AVPEntity
    action: AVPEntity
    resource: AVPEntity
    context: dict[str, Any] = Field(default_factory=dict)


class AVPDecision(BaseModel):
    """AVP authorization decision."""

    decision: Decision
    reasons: list[str] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class CacheEntry(BaseModel):
    """Authorization cache entry."""

    decision: Decision
    reasons: list[str] = Field(default_factory=list)
    policy_ids: list[str] = Field(default_factory=list)
    created_at: str
    ttl: int

    model_config = {"populate_by_name": True}


# ============================================================================
# IAM Policy Models
# ============================================================================


class Statement(BaseModel):
    """IAM policy statement."""

    Action: str = "execute-api:Invoke"
    Effect: Decision
    Resource: str | list[str]


class PolicyDocument(BaseModel):
    """IAM policy document."""

    Version: str = "2012-10-17"
    Statement: list[Statement]


class AuthorizerContext(BaseModel):
    """Context to pass to downstream services."""

    user_id: str | None = Field(default=None, alias="userId")
    principal_id: str = Field(default="", alias="principalId")
    tenant_id: str = Field(alias="tenantId")
    email: str | None = None
    #: Display name for attribution (activity actor labels); "" when unknown.
    display_name: str = Field(default="", alias="displayName")
    # Comma-separated team ids in the active tenant, from the custom:teams
    # claim. Forwarded so downstream services (e.g. the pipelines
    # authorize()/visibility filter) can resolve team-scoped grants.
    teams: str = ""  # Comma-separated
    # The member's role in the active tenant, read fresh from the membership
    # row, forwarded so grant filters downstream include the role's permission set.
    member_role: str = Field(default="", alias="memberRole")
    permissions: str = ""  # Comma-separated
    # Serialized effective metadata_grants. ONE
    # JSON-string field carrying the principal's merged, deduplicated grants so
    # every scope owner runs the shared matcher locally without a permissions-
    # service round-trip (Tech Plan decision 3, Errata A). Read FRESH from
    # DynamoDB per authorization — never cached (Errata B). Bounded by a 4 KB
    # budget; on overflow this is the EMPTY string and scope owners fall back to
    # a permissions-store read (B3.4's wiring concern). Serialized as a compact
    # JSON array (``"[]"`` when the principal holds no grants).
    metadata_grants: str = Field(default="[]", alias="metadataGrants")
    principal_type: str = Field(alias="principalType")
    auth_strategy: str = Field(alias="authStrategy")
    correlation_id: str | None = Field(default=None, alias="correlationId")
    #: Gateway delegated calls: the run the call belongs to and the
    #: gateway client that carried it. Empty for every other caller.
    run_id: str | None = Field(default=None, alias="runId")
    acting_service: str | None = Field(default=None, alias="actingService")
    #: The gateway path's run agent, so an owner stamps
    #: a write ``origin: agent`` from this context alone.
    agent_id: str | None = Field(default=None, alias="agentId")
    agent_version: str | None = Field(default=None, alias="agentVersion")
    agent_session_id: str | None = Field(default=None, alias="agentSessionId")
    run_kind: str | None = Field(default=None, alias="runKind")

    # "true" only when this authorizer admitted a token with NO tenant claim on a
    # route in route_permissions.TENANTLESS_ROUTES. It is the single source of
    # that decision: api_middleware honours an empty tenant only when this flag is
    # set, so the sanctioned set lives in exactly one place. A string because the
    # API Gateway context only carries strings; "" everywhere else.
    tenantless_route: str = Field(default="", alias="tenantlessRoute")
    # The pipeline a signed pipeline-role caller belongs to (from the role's
    # ``PipelineId`` tag); "" for every other principal. Read by the pipelines
    # state route, which refuses a node writing another pipeline's state.
    caller_pipeline_id: str = Field(default="", alias="callerPipelineId")
    # The connector a signed connector-Worker role belongs to (from the role's
    # ``ConnectorId`` tag); "" for every other principal. Read by the assets
    # service, which lets a Worker register and write the media timeline only
    # of its own connector's assets.
    caller_connector_id: str = Field(default="", alias="callerConnectorId")
    # That connector's type (the role's ``ConnectorType`` tag, e.g. ``tams``); ""
    # for every other principal. The assets service stamps it on the cores the
    # Worker registers, so a purge event can name the connector type.
    caller_connector_type: str = Field(default="", alias="callerConnectorType")
    # Who a pipeline node's collections call acts as (``pipeline_actor``): ``user`` (the
    # person who started the run, or the run-as user; ``userId`` names them), ``team`` (the
    # run-as team; ``teams`` is exactly that team) or ``service`` (the pipeline itself).
    # "" for every other call. Collections builds its caller from it.
    actor_kind: str = Field(default="", alias="actorKind")

    model_config = {"populate_by_name": True}

    def to_dict(self) -> dict[str, str]:
        """Convert to string dict for API Gateway context."""
        return {
            k: str(v) if v is not None else "" for k, v in self.model_dump(by_alias=True).items()
        }


class AuthorizerResponse(BaseModel):
    """API Gateway authorizer response."""

    principal_id: str = Field(alias="principalId")
    policy_document: PolicyDocument = Field(alias="policyDocument")
    context: dict[str, str] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


# ============================================================================
# Audit Models
# ============================================================================


class AuditEvent(BaseModel):
    """Audit log event."""

    event_id: str = Field(alias="eventId")
    event_type: str = Field(alias="eventType")
    timestamp: str
    tenant_id: str = Field(alias="tenantId")
    correlation_id: str | None = Field(default=None, alias="correlationId")
    request_id: str | None = Field(default=None, alias="requestId")
    principal: dict[str, Any]
    action: str
    resource: dict[str, Any]
    decision: Decision
    reasons: list[str] = Field(default_factory=list)
    policy_ids: list[str] = Field(default_factory=list, alias="policyIds")
    context: dict[str, Any] = Field(default_factory=dict)
    duration_ms: int | None = None

    model_config = {"populate_by_name": True}


# ============================================================================
# Error Models
# ============================================================================


class AuthError(Exception):
    """Base authentication error."""

    def __init__(self, message: str, code: str = "UNAUTHORIZED"):
        self.message = message
        self.code = code
        super().__init__(message)


class InvalidTokenError(AuthError):
    """Invalid JWT token."""

    def __init__(self, message: str = "Invalid or expired token"):
        super().__init__(message, "INVALID_TOKEN")


class InvalidAPIKeyError(AuthError):
    """Invalid API key."""

    def __init__(self, message: str = "Invalid or expired API key"):
        super().__init__(message, "INVALID_API_KEY")


class InvalidSignatureError(AuthError):
    """Invalid IAM signature."""

    def __init__(self, message: str = "Invalid AWS signature"):
        super().__init__(message, "INVALID_SIGNATURE")


class ForbiddenError(AuthError):
    """Authorization forbidden."""

    def __init__(self, message: str = "Insufficient permissions"):
        super().__init__(message, "FORBIDDEN")


class TenantMismatchError(AuthError):
    """Tenant mismatch error."""

    def __init__(self, message: str = "Resource belongs to different tenant"):
        super().__init__(message, "TENANT_MISMATCH")


class RateLimitError(AuthError):
    """Rate limit exceeded."""

    def __init__(self, message: str = "Rate limit exceeded", retry_after: int = 60):
        super().__init__(message, "RATE_LIMITED")
        self.retry_after = retry_after
