"""Property-based tests for Service Principal passthrough.

Property: for any service principal (IAM SigV4), the Custom Authorizer SHALL
stamp ``principalType=service`` and ``authStrategy=iam`` into the downstream
context dict, and carry the service id and tenant id through without
modification — so the downstream ``get_current_context()`` can recognise the
caller as a service. Mirrors the tenant-passthrough property test.

Covers: the service principal reaches the handler as a service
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

service_id_strategy = st.from_regex(r"[a-z][a-z0-9-]{2,32}", fullmatch=True)
tenant_id_strategy = st.one_of(
    st.just("system"),
    st.from_regex(r"t-[a-z0-9]{4,32}", fullmatch=True),
)

METHOD_ARN = "arn:aws:execute-api:us-east-1:123456789012:abc123def4/prod/GET/resource"

#: A Cognito ``sub``, which is what an on-behalf-of header carries.
actor_id_strategy = st.from_regex(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}", fullmatch=True)


def _service_context(service_id: str, tenant_id: str, *, on_behalf_of: object) -> dict:
    """The downstream context for a service principal, with an optional acting user."""
    metadata: dict = {}
    if on_behalf_of is not None:
        metadata["on_behalf_of"] = on_behalf_of
    response = PolicyGenerator.generate(
        principal=Principal(
            principalType=PrincipalType.SERVICE,
            principalId=service_id,
            tenantId=tenant_id,
            groups=[],
            permissions=["users:read"],
            authStrategy=AuthStrategy.IAM,
            metadata=metadata,
        ),
        method_arn=METHOD_ARN,
        decision=Decision.ALLOW,
        correlation_id="test-correlation-id",
    )
    return response.context


class TestAuthorizerServicePassthrough:
    """Service principals round-trip principalType=service / authStrategy=iam."""

    @settings(max_examples=100, deadline=None)
    @given(service_id=service_id_strategy, tenant_id=tenant_id_strategy)
    def test_service_principal_stamps_type_and_strategy(self, service_id: str, tenant_id: str):
        """Covers: the service principal reaches the handler as a service

        A SERVICE principal produces a context dict where principalType=='service',
        authStrategy=='iam', tenantId matches, and userId is empty (services have
        no user id).
        """
        principal = Principal(
            principalType=PrincipalType.SERVICE,
            principalId=service_id,
            tenantId=tenant_id,
            groups=[],
            permissions=["users:read"],
            authStrategy=AuthStrategy.IAM,
        )

        response = PolicyGenerator.generate(
            principal=principal,
            method_arn=METHOD_ARN,
            decision=Decision.ALLOW,
            correlation_id="test-correlation-id",
        )
        context = response.context

        assert context.get("principalType") == "service"
        assert context.get("authStrategy") == "iam"
        assert context.get("tenantId") == tenant_id
        # A service acting as ITSELF carries no user id — there is no human to name.
        # (A service acting on a user's *behalf* does; see TestOnBehalfOfActor.)
        assert context.get("userId") == ""
        # The service id MUST be emitted as ``principalId`` in the downstream
        # context — this is the key the middleware reads to populate
        # ``ctx.principal_id`` for a service (AC #1). Without it, service
        # attribution (``performed_by``, AC #2) silently degrades to empty.
        assert context.get("principalId") == service_id


class TestOnBehalfOfActor:
    """A service acting **on behalf of** a user must carry that user downstream.

    The gap this closes, measured on a real templates→schemas import call: the request
    carried ``X-On-Behalf-Of-User``, the IAM strategy resolved it (proved by the emitted
    ``permissions`` — the actor's own permissions intersected with the service ceiling),
    and the context still went out with ``userId: ""``. The receiving service therefore
    knew exactly what the human was allowed to do and never who they were, so the schema
    it created recorded no ``createdBy`` and every audit record written on a user's behalf
    attributed the action to nobody.

    Three principal cases, not two — a user, a service as itself, a service for a user.
    """

    @settings(max_examples=50, deadline=None)
    @given(service_id=service_id_strategy, tenant_id=tenant_id_strategy, actor=actor_id_strategy)
    def test_the_acting_user_is_carried_downstream(
        self, service_id: str, tenant_id: str, actor: str
    ) -> None:
        context = _service_context(service_id, tenant_id, on_behalf_of={"user_id": actor})

        assert context.get("userId") == actor
        # And the call is still a service call: "who acted" and "what carried it" are
        # separate facts. A guard that needs to refuse end users reads the TYPE.
        assert context.get("principalType") == "service"
        assert context.get("principalId") == service_id

    def test_a_service_acting_as_itself_still_carries_no_user(self) -> None:
        # The invariant the passthrough property asserts, restated here against the
        # on-behalf-of code path so a change to one cannot silently break the other.
        assert _service_context("svc-a", "t-1", on_behalf_of=None).get("userId") == ""
        assert _service_context("svc-a", "t-1", on_behalf_of={}).get("userId") == ""

    def test_a_blank_or_whitespace_actor_is_not_an_actor(self) -> None:
        # An empty header must not become an empty-string "user" that reads as present.
        for blank in ("", "   ", None):
            context = _service_context("svc-a", "t-1", on_behalf_of={"user_id": blank})
            assert context.get("userId") == ""

    def test_a_malformed_on_behalf_of_block_is_ignored(self) -> None:
        # Metadata is a free-form dict; a non-dict value must not raise inside the
        # authorizer, which would fail every request rather than one.
        for junk in ("user-sub-1", ["user-sub-1"], 7):
            assert _service_context("svc-a", "t-1", on_behalf_of=junk).get("userId") == ""

    def test_a_user_principal_is_unaffected_by_the_on_behalf_of_path(self) -> None:
        # A real user is its own actor and never consults metadata.
        response = PolicyGenerator.generate(
            principal=Principal(
                principalType=PrincipalType.USER,
                principalId="user-sub-1",
                tenantId="t-1",
                groups=[],
                permissions=["users:read"],
                authStrategy=AuthStrategy.JWT,
                metadata={"on_behalf_of": {"user_id": "someone-else"}},
            ),
            method_arn=METHOD_ARN,
            decision=Decision.ALLOW,
            correlation_id="c",
        )
        assert response.context.get("userId") == "user-sub-1"
        # A user principal's response principal id is its own sub.
        assert response.principal_id == "user-sub-1"


class TestTheResponsePrincipalId:
    """The authorizer response's own ``principalId`` names the caller, not the actor."""

    @settings(max_examples=25, deadline=None)
    @given(service_id=service_id_strategy, actor=actor_id_strategy)
    def test_a_service_response_is_identified_by_the_service(
        self, service_id: str, actor: str
    ) -> None:
        # API Gateway caches and logs against this value, so an on-behalf-of call must
        # not start identifying itself as the human — that would fragment the cache per
        # user and misattribute the caller in access logs.
        response = PolicyGenerator.generate(
            principal=Principal(
                principalType=PrincipalType.SERVICE,
                principalId=service_id,
                tenantId="t-1",
                groups=[],
                permissions=["users:read"],
                authStrategy=AuthStrategy.IAM,
                metadata={"on_behalf_of": {"user_id": actor}},
            ),
            method_arn=METHOD_ARN,
            decision=Decision.ALLOW,
            correlation_id="c",
        )
        assert response.principal_id == service_id
        assert response.context.get("userId") == actor
