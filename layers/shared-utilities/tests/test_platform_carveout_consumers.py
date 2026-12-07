"""The platform carve-out holds at the shared-utilities
consumer sites, not just in the matcher.

These tests drive the REAL consumer objects (``RequestContext``, ``JWTClaims``,
``auth_utils``) — not a re-implementation (retro: "derive test inputs
from the real upstream component"; the lesson: verify the carve-out DENY
through the real path, and prove legitimate tenant access still ALLOWs so a
mistaken carve-out hasn't over-denied every tenant flow).

Each site previously bypassed the matcher and would have granted a tenant
``*:*`` / ``is_admin`` principal platform authority:
  * ``RequestContext`` short-circuited on ``is_admin``;
  * ``JWTClaims.has_permission`` had a literal ``if "*:*": return True``;
  * ``auth_utils.has_permission`` did a bare membership test.
All now route through ``permission_granted``.

Uses the real route-table capabilities (``platform.tenants:create``,
``platform.members:write``) rather than invented ones.
"""

from shared_utilities.auth_utils import has_any_permission as au_has_any
from shared_utilities.auth_utils import has_permission as au_has_permission
from shared_utilities.jwt_claims import JWTClaims
from shared_utilities.request_context import RequestContext

# Real platform-plane capabilities from route_permissions.py.
_PLATFORM_CAP = "platform.tenants:create"
_PLATFORM_MEMBERS = "platform.members:write"
# A representative tenant-plane capability a super-admin legitimately holds.
_TENANT_CAP = "assets:read"


def _jwt_claims(permissions: str) -> JWTClaims:
    """Build real JWTClaims from a REST-API-shaped event."""
    event = {
        "requestContext": {
            "authorizer": {
                "claims": {
                    "sub": "user-1",
                    "email": "u@example.com",
                    "custom:permissions": permissions,
                }
            }
        }
    }
    return JWTClaims.from_event(event)


class TestRequestContextCarveOut:
    """AC #1: a tenant ``*:*`` (``is_admin=True``) is DENIED ``platform.*``
    through the real ``RequestContext`` methods, but still granted tenant scopes."""

    def test_star_admin_denied_platform_capability(self):
        ctx = RequestContext(permissions=["*:*"], is_admin=True)
        assert ctx.has_permission(_PLATFORM_CAP) is False
        assert ctx.has_any_permission(_PLATFORM_CAP, _PLATFORM_MEMBERS) is False
        assert ctx.has_all_permissions(_PLATFORM_CAP) is False

    def test_star_admin_still_granted_tenant_scope(self):
        """The carve-out must NOT over-deny: a tenant wildcard still grants
        tenant scopes (proves routing through the matcher is safe)."""
        ctx = RequestContext(permissions=["*:*"], is_admin=True)
        assert ctx.has_permission(_TENANT_CAP) is True
        assert ctx.has_permission("users:create") is True

    def test_explicit_platform_grant_permits(self):
        ctx = RequestContext(permissions=["*:*", "platform.*:*"], is_admin=True)
        assert ctx.has_permission(_PLATFORM_CAP) is True
        assert ctx.has_any_permission(_PLATFORM_MEMBERS) is True

    def test_is_admin_alone_grants_nothing(self):
        """``is_admin`` with no scopes grants nothing (flag retired as authority)."""
        ctx = RequestContext(permissions=[], is_admin=True)
        assert ctx.has_permission(_TENANT_CAP) is False
        assert ctx.has_permission(_PLATFORM_CAP) is False


class TestJWTClaimsCarveOut:
    """AC #1: ``JWTClaims.has_permission`` denies ``platform.*`` for a ``*:*``
    claim (the literal shortcut is gone), permits with an explicit grant."""

    def test_star_claim_denied_platform(self):
        claims = _jwt_claims("*:*")
        assert claims.has_permission(_PLATFORM_MEMBERS) is False
        assert claims.has_permission(_PLATFORM_CAP) is False

    def test_star_claim_still_grants_tenant(self):
        claims = _jwt_claims("*:*")
        assert claims.has_permission(_TENANT_CAP) is True

    def test_explicit_platform_claim_permits(self):
        claims = _jwt_claims("*:*,platform.*:*")
        assert claims.has_permission(_PLATFORM_MEMBERS) is True


class TestAuthUtilsCarveOut:
    """AC #1: ``auth_utils.has_permission`` denies ``platform.*`` for a ``*:*``
    claims dict (was a bare membership test with neither wildcard nor carve-out)."""

    def test_star_claims_denied_platform(self):
        claims = {"custom:permissions": "*:*"}
        assert au_has_permission(claims, _PLATFORM_CAP) is False
        assert au_has_any(claims, _PLATFORM_MEMBERS) is False

    def test_star_claims_grant_tenant(self):
        claims = {"custom:permissions": "*:*"}
        assert au_has_permission(claims, _TENANT_CAP) is True

    def test_explicit_platform_claims_permit(self):
        claims = {"custom:permissions": "*:*,platform.*:*"}
        assert au_has_permission(claims, _PLATFORM_CAP) is True
