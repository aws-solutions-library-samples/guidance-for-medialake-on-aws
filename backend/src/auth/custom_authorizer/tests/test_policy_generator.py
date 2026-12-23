"""Unit tests for policy generator."""

import pytest

# Bare imports for module-identity consistency with the runtime modules.
from models import AuthStrategy, Decision, Principal, PrincipalType
from policy_generator import PolicyGenerator


@pytest.fixture
def sample_principal():
    """Create a sample principal for testing."""
    return Principal(
        principal_type=PrincipalType.USER,
        principal_id="user-123",
        tenant_id="tenant-456",
        email="user@example.com",
        teams=["team_a", "team_b"],
        permissions=["assets:read", "assets:write"],
        auth_strategy=AuthStrategy.JWT,
        metadata={"effective_role": "editor"},
    )


@pytest.fixture
def method_arn():
    """Create a sample method ARN."""
    return "arn:aws:execute-api:us-east-1:123456789012:api123/prod/GET/assets/123"


class TestPolicyGenerator:
    """Tests for IAM policy generator."""

    def test_generate_allow_policy(self, sample_principal, method_arn):
        """Test generating Allow policy."""
        response = PolicyGenerator.generate(
            principal=sample_principal,
            method_arn=method_arn,
            decision=Decision.ALLOW,
            correlation_id="corr-123",
        )

        assert response.principal_id == "user-123"
        assert response.policy_document.Version == "2012-10-17"
        assert len(response.policy_document.Statement) == 1

        statement = response.policy_document.Statement[0]
        assert statement.Effect == Decision.ALLOW
        assert statement.Action == "execute-api:Invoke"

        # Check context — the downstream contract is camelCase (this is what
        # shared_utilities.middleware._build_request_context reads).
        assert response.context["tenantId"] == "tenant-456"
        assert response.context["principalType"] == "user"
        assert response.context["authStrategy"] == "jwt"
        assert response.context["teams"] == "team_a,team_b"
        assert "groups" not in response.context

    def test_context_forwards_the_display_name(self, sample_principal, method_arn):
        """Downstream activity labels read ``displayName``; empty when the token had none."""
        named = sample_principal.model_copy(update={"display_name": "Ann Smith"})
        response = PolicyGenerator.generate(
            principal=named, method_arn=method_arn, decision=Decision.ALLOW
        )
        assert response.context["displayName"] == "Ann Smith"
        unnamed = PolicyGenerator.generate(
            principal=sample_principal, method_arn=method_arn, decision=Decision.ALLOW
        )
        assert unnamed.context["displayName"] == ""

    def test_generate_deny_policy(self, sample_principal, method_arn):
        """Test generating Deny policy."""
        response = PolicyGenerator.generate(
            principal=sample_principal,
            method_arn=method_arn,
            decision=Decision.DENY,
        )

        statement = response.policy_document.Statement[0]
        assert statement.Effect == Decision.DENY

    def test_generate_deny_static(self, method_arn):
        """Test generating static deny response."""
        response = PolicyGenerator.generate_deny(
            principal_id="unknown",
            method_arn=method_arn,
            reason="Invalid credentials",
        )

        assert response.principal_id == "unknown"
        assert response.policy_document.Statement[0].Effect == Decision.DENY
        assert response.context["reason"] == "Invalid credentials"

    def test_build_resource_arn_allow(self, method_arn):
        """Test resource ARN building for Allow decision."""
        resource = PolicyGenerator._build_resource_arn(method_arn, Decision.ALLOW)

        # Should generate wildcard for all resources under API/stage
        assert "api123/prod/*/*" in resource

    def test_build_resource_arn_deny(self, method_arn):
        """Test resource ARN building for Deny decision."""
        resource = PolicyGenerator._build_resource_arn(method_arn, Decision.DENY)

        # Should return specific method ARN for deny
        assert resource == method_arn

    def test_context_includes_all_fields(self, sample_principal, method_arn):
        """Test that context includes all required fields."""
        response = PolicyGenerator.generate(
            principal=sample_principal,
            method_arn=method_arn,
            decision=Decision.ALLOW,
            correlation_id="corr-123",
        )

        context = response.context
        # Downstream context uses camelCase keys (the middleware read-side contract).
        assert "userId" in context
        assert "tenantId" in context
        assert "email" in context
        assert "teams" in context
        assert "groups" not in context
        assert "permissions" in context
        assert "principalType" in context
        assert "authStrategy" in context
        assert "correlationId" in context

    def test_service_principal_no_user_id(self, method_arn):
        """Test that service principal doesn't include userId in context."""
        service_principal = Principal(
            principal_type=PrincipalType.SERVICE,
            principal_id="groups-service",
            tenant_id="system",
            permissions=["users:read"],
            auth_strategy=AuthStrategy.IAM,
        )

        response = PolicyGenerator.generate(
            principal=service_principal,
            method_arn=method_arn,
            decision=Decision.ALLOW,
        )

        # Service principals should not have userId in context
        assert response.context["userId"] == ""
        assert response.context["principalType"] == "service"
        # But the service id MUST be carried as principalId so the middleware can
        # populate ctx.principal_id for a service (AC #1) — services have no userId.
        assert response.context["principalId"] == "groups-service"


class TestTenantlessRouteFlag:
    """tenantlessRoute is stamped only for a genuinely tenantless principal."""

    ARN = "arn:aws:execute-api:us-east-1:123456789012:api123/prod/POST/invitations/accept"

    def _principal(self, tenant_id: str) -> Principal:
        return Principal(
            principal_type=PrincipalType.USER,
            principal_id="user-123",
            tenant_id=tenant_id,
            email="invitee@example.com",
            permissions=[],
            auth_strategy=AuthStrategy.JWT,
        )

    def test_stamped_for_tenantless_principal_on_tenantless_route(self):
        ctx = PolicyGenerator.generate(
            self._principal(""), self.ARN, Decision.ALLOW, tenantless_route=True
        ).context
        assert ctx["tenantlessRoute"] == "true"

    def test_not_stamped_for_tenanted_principal_even_on_the_route(self):
        ctx = PolicyGenerator.generate(
            self._principal("t-1"), self.ARN, Decision.ALLOW, tenantless_route=True
        ).context
        assert ctx["tenantlessRoute"] == ""

    def test_not_stamped_by_default(self, sample_principal, method_arn):
        ctx = PolicyGenerator.generate(sample_principal, method_arn, Decision.ALLOW).context
        assert ctx["tenantlessRoute"] == ""


def test_decision_actor_label_prefers_the_display_name(sample_principal):
    """AuthorizationDecision rows name the person; the email is the fallback."""
    from handler import _actor_label

    assert _actor_label(sample_principal) == "user@example.com"
    assert (
        _actor_label(sample_principal.model_copy(update={"display_name": "Ann Smith"}))
        == "Ann Smith"
    )
    assert _actor_label(None) == ""
