"""Tests for shared_utilities.middleware — _build_request_context.

Verifies that the middleware correctly extracts tenant_id, user_id, email,
groups, and permissions from both Cognito authorizer events (claims nested
under ``authorizer.claims``) and custom Lambda authorizer events (flat
camelCase context dict under ``authorizer``).
"""

from __future__ import annotations

from shared_utilities import middleware as mw

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _cognito_event(
    *,
    sub: str = "user-abc",
    tenant_id: str = "tenant-123",
    email: str = "user@example.com",
    groups: str = "[Admins, Editors]",
    permissions: str = "read,write",
) -> dict:
    """Build a minimal API Gateway event with Cognito authorizer claims."""
    return {
        "requestContext": {
            "authorizer": {
                "claims": {
                    "sub": sub,
                    "custom:tenant_id": tenant_id,
                    "email": email,
                    "cognito:groups": groups,
                    "custom:permissions": permissions,
                },
            },
        },
        "headers": {},
    }


def _custom_authorizer_event(
    *,
    user_id: str = "user-abc",
    tenant_id: str = "tenant-123",
    email: str = "user@example.com",
    groups: str = "Admins,Editors",
    permissions: str = "read,write",
    principal_type: str = "user",
    principal_id: str | None = None,
    auth_strategy: str = "jwt",
    correlation_id: str = "corr-1",
) -> dict:
    """Build a minimal API Gateway event with custom Lambda authorizer context."""
    authorizer = {
        "userId": user_id,
        "tenantId": tenant_id,
        "email": email,
        "groups": groups,
        "permissions": permissions,
        "principalType": principal_type,
        "authStrategy": auth_strategy,
        "correlationId": correlation_id,
    }
    if principal_id is not None:
        authorizer["principalId"] = principal_id
    return {
        "requestContext": {"authorizer": authorizer},
        "headers": {},
    }


def _service_authorizer_event(
    *,
    service_id: str = "groups-service",
    tenant_id: str = "tenant-123",
    permissions: str = "users:read",
) -> dict:
    """Build an event as the custom authorizer emits it for a SERVICE principal.

    Services have no user id; PolicyGenerator sets ``userId`` to empty and
    ``principalId`` to the service id, ``principalType`` to ``service``.
    """
    return {
        "requestContext": {
            "authorizer": {
                "userId": "",
                "principalId": service_id,
                "tenantId": tenant_id,
                "email": "",
                "groups": "",
                "permissions": permissions,
                "principalType": "service",
                "authStrategy": "iam",
                "correlationId": "corr-svc",
            },
        },
        "headers": {},
    }


# ---------------------------------------------------------------------------
# Tests — Cognito authorizer format
# ---------------------------------------------------------------------------


class TestBuildRequestContextCognito:
    """_build_request_context with Cognito authorizer events."""

    def test_extracts_tenant_id(self) -> None:
        ctx = mw._build_request_context(_cognito_event(tenant_id="t-1"))
        assert ctx.tenant_id == "t-1"

    def test_extracts_user_id(self) -> None:
        ctx = mw._build_request_context(_cognito_event(sub="u-42"))
        assert ctx.user_id == "u-42"

    def test_extracts_email(self) -> None:
        ctx = mw._build_request_context(_cognito_event(email="a@b.com"))
        assert ctx.email == "a@b.com"

    def test_cognito_groups_are_not_teams(self) -> None:
        """Groups are pool-wide names shared by every tenant (ML-001)."""
        ctx = mw._build_request_context(_cognito_event(groups="[Admins, Viewers]"))
        assert ctx.teams == []

    def test_extracts_permissions(self) -> None:
        ctx = mw._build_request_context(_cognito_event(permissions="read,write"))
        assert ctx.permissions == ["read", "write"]

    def test_is_admin_from_the_tenant_wildcard(self) -> None:
        ctx = mw._build_request_context(_cognito_event(permissions="*:*"))
        assert ctx.is_admin is True

    def test_admin_sounding_groups_are_not_admin(self) -> None:
        """ML-001: team and group names are not authority."""
        for groups in ("[PlatformAdministrators]", "[Admins]"):
            ctx = mw._build_request_context(_cognito_event(groups=groups))
            assert ctx.is_admin is False

    def test_not_admin_without_group(self) -> None:
        ctx = mw._build_request_context(_cognito_event(groups="[Viewers]"))
        assert ctx.is_admin is False


# ---------------------------------------------------------------------------
# Tests — Custom Lambda authorizer format
# ---------------------------------------------------------------------------


class TestBuildRequestContextCustomAuthorizer:
    """_build_request_context with custom Lambda authorizer events."""

    def test_extracts_tenant_id(self) -> None:
        ctx = mw._build_request_context(_custom_authorizer_event(tenant_id="t-1"))
        assert ctx.tenant_id == "t-1"

    def test_extracts_user_id(self) -> None:
        ctx = mw._build_request_context(_custom_authorizer_event(user_id="u-42"))
        assert ctx.user_id == "u-42"

    def test_extracts_email(self) -> None:
        ctx = mw._build_request_context(_custom_authorizer_event(email="a@b.com"))
        assert ctx.email == "a@b.com"

    def test_the_groups_field_is_not_teams(self) -> None:
        ctx = mw._build_request_context(_custom_authorizer_event(groups="Admins,Editors"))
        assert ctx.teams == []

    def test_extracts_permissions(self) -> None:
        ctx = mw._build_request_context(_custom_authorizer_event(permissions="read,write"))
        assert ctx.permissions == ["read", "write"]

    def test_is_admin_from_the_tenant_wildcard(self) -> None:
        ctx = mw._build_request_context(_custom_authorizer_event(permissions="*:*"))
        assert ctx.is_admin is True

    def test_admin_sounding_groups_are_not_admin(self) -> None:
        """ML-001: team and group names are not authority."""
        for groups in ("PlatformAdministrators", "Admins"):
            ctx = mw._build_request_context(_custom_authorizer_event(groups=groups))
            assert ctx.is_admin is False

    def test_not_admin_without_group(self) -> None:
        ctx = mw._build_request_context(_custom_authorizer_event(groups="Viewers"))
        assert ctx.is_admin is False


# ---------------------------------------------------------------------------
# Tests — Service principal
# ---------------------------------------------------------------------------


class TestBuildRequestContextServicePrincipal:
    """_build_request_context recognises IAM service principals."""

    def test_service_principal_type(self) -> None:
        ctx = mw._build_request_context(_service_authorizer_event())
        assert ctx.principal_type == "service"
        assert ctx.is_service is True

    def test_service_principal_id(self) -> None:
        ctx = mw._build_request_context(_service_authorizer_event(service_id="teams-service"))
        assert ctx.principal_id == "teams-service"

    def test_service_tenant_resolved(self) -> None:
        ctx = mw._build_request_context(_service_authorizer_event(tenant_id="t-xyz"))
        assert ctx.tenant_id == "t-xyz"

    def test_service_system_tenant(self) -> None:
        ctx = mw._build_request_context(_service_authorizer_event(tenant_id="system"))
        assert ctx.tenant_id == "system"

    def test_jwt_event_defaults_to_user(self) -> None:
        """A Cognito/JWT event (no principalType) yields principal_type='user'."""
        ctx = mw._build_request_context(_cognito_event())
        assert ctx.principal_type == "user"
        assert ctx.is_service is False

    def test_custom_user_event_defaults_to_user(self) -> None:
        ctx = mw._build_request_context(_custom_authorizer_event())
        assert ctx.principal_type == "user"
        assert ctx.is_service is False

    def test_user_principal_id_falls_back_to_user_id(self) -> None:
        """When no principalId is emitted, a user's principal_id is their user_id."""
        ctx = mw._build_request_context(_custom_authorizer_event(user_id="u-77"))
        assert ctx.principal_id == "u-77"

    def test_service_context_from_real_policy_generator_reaches_principal_id(self) -> None:
        """Regression lock: the downstream context the REAL
        authorizer emits for a service MUST carry the service id to
        ``ctx.principal_id``.

        The hand-written ``_service_authorizer_event`` helper could drift from
        what ``PolicyGenerator`` actually emits (it once asserted a ``principalId``
        key the generator did not produce). This builds the event from the real
        ``AuthorizerContext``/``PolicyGenerator`` output so the middleware is
        tested against the true contract, not a fabricated one.
        """
        import sys
        from pathlib import Path

        authorizer_root = str(
            Path(__file__).resolve().parents[3] / "backend" / "src" / "auth" / "custom_authorizer"
        )
        if authorizer_root not in sys.path:
            sys.path.insert(0, authorizer_root)

        from models import AuthStrategy, Decision, Principal, PrincipalType
        from policy_generator import PolicyGenerator

        principal = Principal(
            principalType=PrincipalType.SERVICE,
            principalId="groups-service",
            tenantId="tenant-xyz",
            groups=[],
            permissions=["users:read"],
            authStrategy=AuthStrategy.IAM,
        )
        response = PolicyGenerator.generate(
            principal=principal,
            method_arn="arn:aws:execute-api:us-east-1:1:api/prod/GET/users/u-1",
            decision=Decision.ALLOW,
            correlation_id="corr-real",
        )

        event = {
            "requestContext": {"authorizer": response.context},
            "headers": {},
        }
        ctx = mw._build_request_context(event)

        assert ctx.principal_type == "service"
        assert ctx.principal_id == "groups-service"
        assert ctx.is_service is True
        assert ctx.tenant_id == "tenant-xyz"


# ---------------------------------------------------------------------------
# Tests — Empty / missing authorizer
# ---------------------------------------------------------------------------


class TestBuildRequestContextEdgeCases:
    """Edge cases: missing authorizer, empty claims, etc."""

    def test_no_authorizer_returns_empty_context(self) -> None:
        ctx = mw._build_request_context({"requestContext": {}, "headers": {}})
        assert ctx.tenant_id == ""
        assert ctx.user_id == ""

    def test_empty_claims_returns_empty_context(self) -> None:
        event = {"requestContext": {"authorizer": {"claims": {}}}, "headers": {}}
        ctx = mw._build_request_context(event)
        assert ctx.tenant_id == ""
        assert ctx.user_id == ""

    def test_cognito_takes_precedence_when_both_keys_present(self) -> None:
        """If both 'sub' and 'userId' exist in claims, 'sub' wins."""
        event = {
            "requestContext": {
                "authorizer": {
                    "claims": {
                        "sub": "cognito-user",
                        "userId": "custom-user",
                        "custom:tenant_id": "cognito-tenant",
                        "tenantId": "custom-tenant",
                    },
                },
            },
            "headers": {},
        }
        ctx = mw._build_request_context(event)
        assert ctx.user_id == "cognito-user"
        assert ctx.tenant_id == "cognito-tenant"

    def test_correlation_id_from_header(self) -> None:
        event = _custom_authorizer_event()
        event["headers"] = {"X-Correlation-Id": "my-corr-id"}
        ctx = mw._build_request_context(event)
        assert ctx.correlation_id == "my-corr-id"

    def test_source_ip_from_forwarded_header(self) -> None:
        event = _custom_authorizer_event()
        event["headers"] = {"X-Forwarded-For": "1.2.3.4, 5.6.7.8"}
        ctx = mw._build_request_context(event)
        assert ctx.source_ip == "1.2.3.4"
