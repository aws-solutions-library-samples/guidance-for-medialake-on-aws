"""Request-scoped context for Media Lake Lambda functions.

Provides a contextvars-based request context that is populated once by
middleware and available anywhere during request processing — handlers,
repositories, event publishers, error formatters.

Usage:
    from shared_utilities.request_context import get_request_context

    def my_handler():
        ctx = get_request_context()
        logger.info("Processing", extra={
            "tenant_id": ctx.tenant_id,
            "user_id": ctx.user_id,
        })
"""

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from shared_utilities.permissions import permission_granted


@dataclass
class RequestContext:
    """Request-scoped context populated by middleware.

    Attributes:
        tenant_id: Tenant ID from JWT custom:tenant_id claim.
        user_id: User ID from JWT sub claim.
        email: User email from JWT email claim.
        correlation_id: Request correlation ID for distributed tracing.
        request_id: Unique ID for this specific request.
        teams: The user's team ids in the active tenant, from the custom:teams claim.
        permissions: User permissions from JWT custom:permissions claim.
        is_admin: Whether the user has admin privileges.
        source_ip: Client IP from X-Forwarded-For.
        user_agent: Client user agent string.
        environment: Deployment environment (dev, staging, prod).
        raw_claims: Full JWT claims dict for custom access.
        principal_type: Kind of caller — ``"user"`` (default, JWT/Cognito),
            ``"service"`` (IAM SigV4 service-to-service), or ``"api_key"``
            (programmatic access via ``Authorization: ApiKey``). Defaults to
            ``"user"`` so every existing JWT caller is unchanged when the authorizer emits no
            ``principalType``.
        principal_id: Stable principal identifier — the user ``sub`` for users,
            the resolved service id (e.g. ``groups-service``) for services, the
            key id for API keys.
        metadata_grants_json: The VERBATIM serialized ``metadataGrants``
            authorizer-context field (Schema Service) — a JSON-array
            string of the principal's effective metadata grants, injected by the
            custom authorizer. Kept as the raw string so the effective-
            capabilities ETag can hash it byte-exact (no re-serialization).
            ``""`` when absent (Cognito authorizer / no grants field) OR when the
            authorizer's 4 KB budget guard truncated it — in the truncated case
            scope owners fall back to a permissions-store read. Use the
            :attr:`metadata_grants` property for the parsed ``list[MetadataGrant]``.
    """

    tenant_id: str = ""
    user_id: str = ""
    email: str = ""
    correlation_id: str = ""
    request_id: str = ""
    teams: list[str] = field(default_factory=list)
    #: The member's role in the active tenant (authorizer context ``memberRole``):
    #: ``viewer``, ``editor``, ``admin`` or "". Grant filters add the role's
    #: permission set (a ROLE assignment) alongside the user's and teams' sets.
    member_role: str = ""
    permissions: list[str] = field(default_factory=list)
    is_admin: bool = False
    source_ip: str = ""
    user_agent: str = ""
    environment: str = ""
    raw_claims: dict[str, Any] = field(default_factory=dict)
    principal_type: str = "user"
    principal_id: str = ""
    metadata_grants_json: str = ""
    #: The gateway delegated path: the run the custom
    #: authorizer bound the call to, and the agent facts the gateway interceptor
    #: named for it. Read with :func:`shared_utilities.agent_runs.verified_agent_run_for`.
    #: Empty on every other path.
    agent_invocation_id: str = ""
    acting_service: str = ""
    agent_id: str = ""
    agent_version: str = ""
    agent_session_id: str = ""
    agent_run_kind: str = ""
    #: Who a pipeline node's call acts as on a collections route, as the custom authorizer
    #: resolved it (design: pipeline-run-as): ``user`` (the person who started the run, or
    #: the pipeline's run-as user; ``user_id`` names them), ``team`` (the run-as team;
    #: ``teams`` holds exactly that team) or ``service`` (the pipeline itself). Empty on
    #: every other call.
    actor_kind: str = ""

    def __init__(self, **kwargs: Any) -> None:
        """Build a context from keyword arguments (all optional)."""
        # Set defaults for all fields
        self.tenant_id = kwargs.get("tenant_id", "")
        self.user_id = kwargs.get("user_id", "")
        self.email = kwargs.get("email", "")
        self.correlation_id = kwargs.get("correlation_id", "")
        self.request_id = kwargs.get("request_id", "")
        self.teams = kwargs.get("teams", [])
        self.member_role = kwargs.get("member_role", "") or ""
        self.permissions = kwargs.get("permissions", [])
        self.is_admin = kwargs.get("is_admin", False)
        self.source_ip = kwargs.get("source_ip", "")
        self.user_agent = kwargs.get("user_agent", "")
        self.environment = kwargs.get("environment", "")
        self.raw_claims = kwargs.get("raw_claims", {})
        # Principal identity — default to the human/user path so callers that
        # never set these (every JWT/Cognito request) behave exactly as before.
        self.principal_type = kwargs.get("principal_type", "user")
        self.principal_id = kwargs.get("principal_id", "")
        # Serialized effective metadata_grants. Raw string kept
        # verbatim for byte-exact ETag hashing; parsed lazily via the
        # ``metadata_grants`` property. Defaults to "" (absent) so every legacy
        # caller is unchanged.
        self.metadata_grants_json = kwargs.get("metadata_grants_json", "")
        # The gateway delegated run (B). Before this, agent_invocation_id was
        # accepted but never set, so no write was ever attributed to an agent.
        self.agent_invocation_id = kwargs.get("agent_invocation_id", "")
        self.acting_service = kwargs.get("acting_service", "")
        self.agent_id = kwargs.get("agent_id", "")
        self.agent_version = kwargs.get("agent_version", "")
        self.agent_session_id = kwargs.get("agent_session_id", "")
        self.agent_run_kind = kwargs.get("agent_run_kind", "")
        self.actor_kind = kwargs.get("actor_kind", "") or ""
        # Lazy parse cache for ``metadata_grants`` (keyed on the raw string so a
        # mutated json invalidates it).
        self._metadata_grants_cache: tuple[str, list[Any]] | None = None

    @property
    def is_service(self) -> bool:
        """Whether this request is a non-human service principal (IAM SigV4)."""
        return self.principal_type == "service"

    @property
    def is_api_key(self) -> bool:
        """Whether this request is authenticated via a programmatic API key."""
        return self.principal_type == "api_key"

    @property
    def metadata_grants(self) -> list[Any]:
        """The principal's effective metadata grants (Schema Service).

        Lazily parses :attr:`metadata_grants_json` (the verbatim ``metadataGrants``
        authorizer-context field) into a ``list[MetadataGrant]`` via
        :mod:`shared_utilities.metadata_grants`. Tolerant of absence and
        malformation:

        - ``""`` / missing field → ``[]`` (Cognito authorizer, or the authorizer's
          budget guard truncated the field — scope owners then fall back to a
          permissions-store read).
        - non-JSON / non-list / malformed entries → ``[]`` (fail-closed; a broken
          field never confers authority).

        Deny-by-default is preserved: an empty result means the shared matcher
        allows nothing. The parse is cached against the raw string so repeated
        reads in one request don't re-parse.
        """
        raw = self.metadata_grants_json or ""
        if self._metadata_grants_cache is not None and self._metadata_grants_cache[0] == raw:
            return self._metadata_grants_cache[1]

        grants: list[Any] = []
        if raw:
            try:
                import json

                from shared_utilities.metadata_grants import MetadataGrant

                data = json.loads(raw)
                if isinstance(data, list):
                    for entry in data:
                        if isinstance(entry, dict):
                            try:
                                grants.append(MetadataGrant.model_validate(entry))
                            except Exception:
                                # A single malformed grant is dropped, not fatal.
                                continue
            except Exception:
                grants = []

        self._metadata_grants_cache = (raw, grants)
        return grants

    def has_permission(self, permission: str) -> bool:
        """Check if the user has a specific permission.

        Delegates to the single ``permission_granted`` matcher so wildcard
        grants (``*:*``, ``{resource}:*``, ``*:{action}``) and the **platform
        carve-out** are honored consistently. ``is_admin`` deliberately does
        NOT participate: a tenant super-admin (``*:*`` → ``is_admin=True``) is
        correctly denied ``platform.*`` here, because the carve-out lives in
        the matcher (the ``is_admin`` flag is retired as an authority source).

        Args:
            permission: Permission string to check.

        Returns:
            True if the user's scopes grant the permission per the matcher.
        """
        return permission_granted(self.permissions, permission)

    def has_any_permission(self, *permissions: str) -> bool:
        """Check if the user has any of the specified permissions.

        Delegates each check to the ``permission_granted`` matcher (see
        :meth:`has_permission`); ``is_admin`` never grants platform authority.

        Args:
            *permissions: Permission strings to check.

        Returns:
            True if the user's scopes grant at least one permission.
        """
        return any(permission_granted(self.permissions, p) for p in permissions)

    def has_all_permissions(self, *permissions: str) -> bool:
        """Check if the user has all of the specified permissions.

        Delegates each check to the ``permission_granted`` matcher (see
        :meth:`has_permission`); ``is_admin`` never grants platform authority.
        With no permissions requested this returns True (``all([]) is True``),
        preserving prior behavior.

        Args:
            *permissions: Permission strings to check.

        Returns:
            True if the user's scopes grant all permissions.
        """
        return all(permission_granted(self.permissions, p) for p in permissions)

    def is_in_team(self, team: str) -> bool:
        """Check if the user belongs to a specific team.

        Args:
            team: Team name to check.

        Returns:
            True if the user is in the team.
        """
        return team in self.teams

    def can_access_user(self, target_user_id: str) -> bool:
        """Check if the current user can access another user's resources.

        Admins can access any user. Regular users can only access their own.

        Args:
            target_user_id: User ID of the resource owner.

        Returns:
            True if access is allowed.
        """
        return self.is_admin or self.user_id == target_user_id

    def can_access_tenant(self, target_tenant_id: str) -> bool:
        """Check if the current user belongs to the target tenant.

        Args:
            target_tenant_id: Tenant ID to check against.

        Returns:
            True if the user's tenant matches.
        """
        return self.tenant_id == target_tenant_id


# Context variable for storing the current request context
_request_context: ContextVar[RequestContext | None] = ContextVar("request_context", default=None)


def get_request_context() -> RequestContext:
    """Get the current request context.

    Returns:
        The current RequestContext, or an empty one if not set.
    """
    ctx = _request_context.get()
    if ctx is None:
        return RequestContext()
    return ctx


def set_request_context(ctx: RequestContext) -> None:
    """Set the current request context. Called by middleware.

    Args:
        ctx: RequestContext to set.
    """
    _request_context.set(ctx)


def clear_request_context() -> None:
    """Clear the current request context. Useful for testing."""
    _request_context.set(None)


def require_tenant_id(ctx: RequestContext | None = None) -> str:
    """Return the caller's tenant id, or raise 401 when the context has none.

    Replaces the ``ctx.tenant_id or "default"`` fallback: ``default`` is
    not a registered tenant anywhere, so an empty context must fail closed
    instead of silently reading from or writing to a shared ``TENANT#default``
    partition. The auth strategies already reject tokens without a tenant, so
    this branch should be unreachable today; it is defence in depth for a
    future permissionless route or a context regression.

    Raises:
        UnauthorizedError: when the context carries no tenant id.
    """
    from shared_utilities.exceptions import UnauthorizedError

    resolved = ctx if ctx is not None else get_request_context()
    tenant_id = (resolved.tenant_id or "").strip()
    if not tenant_id:
        raise UnauthorizedError("Authenticated tenant context required")
    return tenant_id
