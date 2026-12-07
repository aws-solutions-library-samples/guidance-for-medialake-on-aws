"""The agents service routes are authorized by the IAM strategy and the route table.

``POST /agents/runs/{runId}/context|events`` and ``POST /agents/tasks`` were
AWS_IAM methods until 2026-11-12; under ``/agents/{proxy+}`` they are CUSTOM and
the custom authorizer decides. These drive the real ``handler.handler`` with the
real IAM strategy (registry read, rate limit and run lookup stubbed) so the
wiring is pinned: the method ARN reaches the strategy, and the caller's ceiling
must hold the route's service-only capability.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import handler as handler_mod
from strategies.gateway_client_strategy import DependencyError
from strategies.iam_strategy import IAMStrategy

from .test_handler_api_key_resource_scope import _effect, _FakeLambdaContext

_BASE = "arn:aws:execute-api:us-east-1:123456789012:api123/v1"
_CEILINGS = {
    "agents-run-contract": ["agents.runs:write"],
    "pipeline-node": ["assets:read", "agents.tasks:create"],
    "agents-api": ["models:read", "prompts:read", "teams:list", "teams.members:list"],
}


def _strategy() -> IAMStrategy:
    with patch.dict("os.environ", {"AUTH_TABLE_NAME": "auth-table"}, clear=False):
        with patch("strategies.iam_strategy.boto3.resource"):
            strategy = IAMStrategy(
                run_lookup=lambda _r: {"PK": "TENANT#t1#RUN#r1", "tenant_id": "t1"}
            )
    strategy._validate_rate_limit = lambda *_a, **_k: None

    def identity(service_id):
        return MagicMock(
            service_id=service_id,
            allowed_actions=_CEILINGS.get(service_id, []),
            rate_limit={"requestsPerMinute": 1000},
            require_signed_identity=False,
            requires_on_behalf_of=False,
        )

    strategy._get_service_identity = identity
    return strategy


def _invoke(service: str, method_path: str, tenant: str | None = None) -> dict:
    headers = {
        "Authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../..., SignedHeaders=host, Signature=x",
        "X-Source-Service": service,
    }
    if tenant:
        headers["X-Tenant-ID"] = tenant
    event = {
        "type": "REQUEST",
        "methodArn": f"{_BASE}/{method_path}",
        "headers": headers,
        "requestContext": {"identity": {"sourceIp": "10.0.0.1"}},
    }
    with (
        patch.object(handler_mod, "STRATEGIES", [_strategy()]),
        patch.object(handler_mod, "_log_audit_event", lambda **_kwargs: None),
        patch("grants_resolver.resolve_grants_context_field", lambda **_kwargs: "[]"),
    ):
        return handler_mod.handler(event, _FakeLambdaContext())


def test_the_run_contract_may_post_run_events_and_context():
    allowed = _invoke("agents-run-contract", "POST/agents/runs/r1/events")
    assert _effect(allowed) == "Allow"
    assert allowed["context"]["tenantId"] == "t1"
    assert _effect(_invoke("agents-run-contract", "POST/agents/runs/r1/context")) == "Allow"


def test_the_run_contract_is_unauthorized_outside_the_c2_routes():
    # The strategy refuses the identity before any route check: a 401.
    for method_path in ("POST/agents/runs", "POST/agents/tasks", "GET/agents/runs/r1"):
        with pytest.raises(Exception, match="^Unauthorized$"):
            _invoke("agents-run-contract", method_path, tenant="t1")


def test_a_run_lookup_miss_is_a_dependency_failure_not_a_deny():
    with patch.object(IAMStrategy, "_resolve_run_tenant", side_effect=DependencyError("miss")):
        with pytest.raises(Exception, match="^AuthorizerDependencyFailure$"):
            _invoke("agents-run-contract", "POST/agents/runs/r1/events")


def test_the_agents_api_may_not_start_a_task():
    assert _effect(_invoke("agents-api", "POST/agents/tasks", tenant="t1")) == "Deny"


def test_the_pipeline_node_may_start_a_task():
    assert _effect(_invoke("pipeline-node", "POST/agents/tasks", tenant="t1")) == "Allow"


def test_the_agents_api_may_call_the_two_teams_lookups_but_not_admin_check():
    assert _effect(_invoke("agents-api", "POST/teams/keep-existing", tenant="t1")) == "Allow"
    assert _effect(_invoke("agents-api", "GET/teams/tm1/member-ids", tenant="t1")) == "Allow"
    assert _effect(_invoke("agents-api", "GET/teams/tm1/admin-check", tenant="t1")) == "Deny"
