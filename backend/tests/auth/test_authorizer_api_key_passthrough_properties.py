"""Property-based tests for API-key principal passthrough.

Property: for any API-key principal, the Custom Authorizer SHALL stamp
``principalType=api_key`` and ``authStrategy=api_key`` into the downstream
context dict, carry the key id (as ``principalId``) and tenant id through
without modification, and leave ``userId`` empty — so ``get_current_context()``
recognises the caller as an API key and attribution (``performed_by``) resolves
to ``api_key:{key_id}``. Mirrors the service-passthrough property test.

Covers: the API-key principal reaches the handler as api_key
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

key_id_strategy = st.from_regex(r"[a-f0-9]{8}-[a-f0-9]{4}", fullmatch=True)
tenant_id_strategy = st.one_of(
    st.just("system"),
    st.from_regex(r"t-[a-z0-9]{4,32}", fullmatch=True),
)

METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123def4/prod/GET/assets"


class TestAuthorizerApiKeyPassthrough:
    """API-key principals round-trip principalType=api_key / authStrategy=api_key."""

    @settings(max_examples=100, deadline=None)
    @given(key_id=key_id_strategy, tenant_id=tenant_id_strategy)
    def test_api_key_principal_stamps_type_and_strategy(self, key_id: str, tenant_id: str):
        """Covers: the API-key principal reaches the handler as api_key

        An API_KEY principal produces a context dict where
        principalType=='api_key', authStrategy=='api_key', tenantId matches, and
        userId is empty (keys have no user id). The key id is emitted as
        ``principalId`` so the middleware populates ``ctx.principal_id`` — the
        key ``_resolve_performed_by`` reads to attribute as ``api_key:{id}``.
        """
        principal = Principal(
            principalType=PrincipalType.API_KEY,
            principalId=key_id,
            tenantId=tenant_id,
            groups=[],
            permissions=["assets:read"],
            authStrategy=AuthStrategy.API_KEY,
        )

        response = PolicyGenerator.generate(
            principal=principal,
            method_arn=METHOD_ARN,
            decision=Decision.ALLOW,
            correlation_id="test-correlation-id",
        )
        context = response.context

        assert context.get("principalType") == "api_key"
        assert context.get("authStrategy") == "api_key"
        assert context.get("tenantId") == tenant_id
        # API keys carry no user id.
        assert context.get("userId") == ""
        # The key id MUST be emitted as ``principalId`` (AC #2) — the downstream
        # contract the middleware reads for ``ctx.principal_id``.
        assert context.get("principalId") == key_id
        assert response.principal_id == key_id
