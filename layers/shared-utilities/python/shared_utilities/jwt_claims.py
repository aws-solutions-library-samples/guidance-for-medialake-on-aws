"""JWT Claims parsing and validation for API Gateway events.

This module provides the JWTClaims dataclass for extracting and validating
JWT claims from API Gateway events (both REST and HTTP API formats).

Usage:
    from shared_utilities.jwt_claims import JWTClaims

    claims = JWTClaims.from_event(event)
    user_id = claims.user_id
    can_access = claims.can_access_user(target_user_id)
"""

from dataclasses import dataclass
from functools import cached_property
from typing import Any

from shared_utilities.permissions import permission_granted


@dataclass(frozen=True)
class JWTClaims:
    """Parsed and validated JWT claims from API Gateway authorizer.

    Extracts JWT claims from API Gateway events and provides convenient
    access to common claim fields. Supports both REST API (v1) and
    HTTP API (v2) event formats.

    Attributes:
        sub: User ID (Cognito sub claim) - unique identifier
        email: User email address
        email_verified: Whether the email has been verified
        given_name: User's first name (optional)
        family_name: User's last name (optional)
        teams: The user's team ids in the active tenant (custom:teams)
        tenant_id: Tenant ID from custom claim (optional)
        iat: Issued at timestamp (Unix epoch)
        exp: Expiration timestamp (Unix epoch)
        iss: Token issuer (Cognito User Pool URL)
    """

    sub: str
    email: str
    email_verified: bool
    given_name: str | None
    family_name: str | None
    teams: list[str]
    tenant_id: str | None
    permissions: list[str]
    iat: int
    exp: int
    iss: str

    @classmethod
    def from_event(cls, event: dict[str, Any]) -> "JWTClaims":
        """Extract JWT claims from API Gateway event.

        Supports both REST API (v1) and HTTP API (v2) event formats:
        - REST API: event['requestContext']['authorizer']['claims']
        - HTTP API: event['requestContext']['authorizer']['jwt']['claims']

        Args:
            event: API Gateway event dictionary

        Returns:
            JWTClaims instance with parsed claims

        Raises:
            ValueError: If no JWT claims found in event
            KeyError: If required 'sub' claim is missing
        """
        claims = cls._extract_claims(event)

        if not claims:
            raise ValueError("No JWT claims found in event")

        if "sub" not in claims:
            raise KeyError("Required 'sub' claim is missing from JWT")

        return cls(
            sub=claims["sub"],
            email=claims.get("email", ""),
            email_verified=cls._parse_bool(claims.get("email_verified", "false")),
            given_name=claims.get("given_name"),
            family_name=claims.get("family_name"),
            teams=cls._parse_list(claims.get("custom:teams")),
            tenant_id=claims.get("custom:tenant_id"),
            permissions=cls._parse_permissions(claims.get("custom:permissions")),
            iat=cls._parse_int(claims.get("iat", 0)),
            exp=cls._parse_int(claims.get("exp", 0)),
            iss=claims.get("iss", ""),
        )

    @staticmethod
    def _extract_claims(event: dict[str, Any]) -> dict[str, Any] | None:
        """Extract claims from event, supporting multiple API Gateway formats."""
        if "requestContext" not in event:
            return None

        authorizer = event["requestContext"].get("authorizer", {})

        # REST API format (v1): authorizer.claims
        if "claims" in authorizer:
            return authorizer["claims"]

        # HTTP API format (v2): authorizer.jwt.claims
        if "jwt" in authorizer:
            return authorizer["jwt"].get("claims", {})

        # Lambda authorizer format: authorizer directly contains claims
        if "sub" in authorizer:
            return authorizer

        # Custom Lambda authorizer format: authorizer contains userId, tenantId, etc.
        if "userId" in authorizer:
            # Team ids arrive in the authorizer's ``teams`` field (custom:teams).
            teams_field = authorizer.get("teams", "") or ""
            return {
                "sub": authorizer.get("userId", ""),
                "email": authorizer.get("email", ""),
                "email_verified": "true",
                "custom:teams": teams_field,
                "custom:tenant_id": authorizer.get("tenantId"),
                "custom:permissions": authorizer.get("permissions", ""),
                "iat": 0,
                "exp": 0,
                "iss": "",
            }

        return None

    @staticmethod
    def _parse_list(value: Any) -> list[str]:
        """Parse a list claim (a list, or a comma-separated string)."""
        if value is None:
            return []
        if isinstance(value, list):
            return [str(v) for v in value if v]
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return []

    @staticmethod
    def _parse_permissions(permissions: Any) -> list[str]:
        """Parse permissions from comma-separated custom:permissions claim."""
        if permissions is None:
            return []
        if isinstance(permissions, list):
            return [str(p).strip() for p in permissions if str(p).strip()]
        if isinstance(permissions, str):
            return [p.strip() for p in permissions.split(",") if p.strip()]
        return []

    @staticmethod
    def _parse_bool(value: Any) -> bool:
        """Parse boolean from various formats."""
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.lower() in ("true", "1", "yes")
        return bool(value)

    @staticmethod
    def _parse_int(value: Any) -> int:
        """Parse integer from various formats."""
        if isinstance(value, int):
            return value
        try:
            return int(value)
        except (ValueError, TypeError):
            return 0

    @cached_property
    def user_id(self) -> str:
        """Alias for sub claim - the unique user identifier."""
        return self.sub

    @cached_property
    def full_name(self) -> str | None:
        """Construct full name from given_name and family_name."""
        parts = [p for p in [self.given_name, self.family_name] if p]
        return " ".join(parts) if parts else None

    def can_access_user(self, target_user_id: str) -> bool:
        """Check if this token holder can access target user's resources."""
        return self.sub == target_user_id

    def has_permission(self, permission: str) -> bool:
        """Check if this token holder has a specific permission.

        Delegates to the single ``permission_granted`` matcher, the sole
        authority for scope satisfaction. This honors every wildcard
        (``*:*``, ``{resource}:*``, ``*:{action}``, ``resource.*`` hierarchy)
        AND enforces the **platform carve-out**: a tenant ``*:*`` never grants
        a ``platform.*`` capability. There is intentionally NO
        ``if "*:*": return True`` shortcut — that would bypass the carve-out.
        """
        return permission_granted(self.permissions, permission)

    def is_in_team(self, team_name: str) -> bool:
        """Check if user is a member of a specific team."""
        return team_name in self.teams

    def has_tenant(self) -> bool:
        """Check if user has a tenant ID assigned."""
        return bool(self.tenant_id)

    def to_dict(self) -> dict[str, Any]:
        """Convert claims to dictionary format."""
        return {
            "sub": self.sub,
            "email": self.email,
            "email_verified": self.email_verified,
            "given_name": self.given_name,
            "family_name": self.family_name,
            "teams": self.teams,
            "tenant_id": self.tenant_id,
            "permissions": self.permissions,
            "iat": self.iat,
            "exp": self.exp,
            "iss": self.iss,
        }
