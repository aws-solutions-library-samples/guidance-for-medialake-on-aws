"""Property-based tests for Authorizer Tenant Passthrough.

Authorizer Tenant Passthrough — for any valid access token containing
a ``custom:tenant_id`` claim, the Custom_Authorizer SHALL extract and pass that
exact tenant_id value to the downstream Lambda context without modification.


We test the PolicyGenerator directly: for any random tenant_id, create a Principal
with that tenant_id, call ``PolicyGenerator.generate()``, and verify the context
dict contains ``tenantId`` equal to the original value.
"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure the custom_authorizer source is importable (bare imports like `from models import ...`)
_AUTHORIZER_ROOT = str(Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer")
if _AUTHORIZER_ROOT not in sys.path:
    sys.path.insert(0, _AUTHORIZER_ROOT)

from policy_generator import PolicyGenerator  # noqa: E402

from models import AuthStrategy, Decision, Principal, PrincipalType  # noqa: E402

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Tenant IDs: realistic tenant identifiers (non-empty alphanumeric with prefix)
tenant_id_strategy = st.from_regex(r"t-[a-z0-9]{4,32}", fullmatch=True)

# User sub: UUID-like strings
user_sub_strategy = st.from_regex(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    fullmatch=True,
)

# Method ARN: realistic API Gateway method ARN
METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123def4/prod/GET/resource"


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestAuthorizerTenantPassthrough:
    """Authorizer Tenant Passthrough.

    For any valid access token containing a ``custom:tenant_id`` claim, the
    Custom_Authorizer SHALL extract and pass that exact tenant_id value to
    the downstream Lambda context without modification.

    """

    @settings(max_examples=100, deadline=None)
    @given(
        tenant_id=tenant_id_strategy,
        user_sub=user_sub_strategy,
    )
    def test_tenant_id_passed_through_to_context_without_modification(
        self, tenant_id: str, user_sub: str
    ):
        """

        For any random tenant_id set on a Principal, PolicyGenerator.generate()
        produces an authorizer response whose context contains ``tenantId``
        equal to the original tenant_id — no mutation, no truncation, no default.
        """
        # Build a Principal with the given tenant_id (as JWT strategy would)
        principal = Principal(
            principalType=PrincipalType.USER,
            principalId=user_sub,
            tenantId=tenant_id,
            email="user@example.com",
            groups=["Viewers"],
            permissions=[],
            authStrategy=AuthStrategy.JWT,
        )

        # Generate the authorizer response
        response = PolicyGenerator.generate(
            principal=principal,
            method_arn=METHOD_ARN,
            decision=Decision.ALLOW,
            correlation_id="test-correlation-id",
        )

        # The context dict is what API Gateway passes to downstream Lambdas
        context = response.context

        # The tenantId in context must exactly match the original tenant_id
        assert context.get("tenantId") == tenant_id, (
            f"Authorizer context tenantId mismatch: "
            f"expected={tenant_id!r}, got={context.get('tenantId')!r}"
        )
