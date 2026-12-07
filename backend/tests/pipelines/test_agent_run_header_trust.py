"""ML-022 — agent-run trusts injected identity headers ONLY on the gateway path.

The AgentCore Gateway calls POST /pipelines/{id}/agent-run as the
``agents-runtime`` service principal and passes the launching human's identity
in ``X-User-ID`` / ``X-User-Groups`` / ``X-User-Permissions`` interceptor
headers. For any OTHER caller those headers are attacker-controlled, so the
route must ignore them and use the request context's own identity.

These tests drive the real ``agent_run`` route (registered on a throwaway
resolver) with a fake repository + captured ``publish_event``, and assert:

* a DIRECT user caller whose own context is NOT allowlisted cannot escalate by
  sending X-User-* headers naming an allowlisted user/team -> 403;
* no caller has those headers honored, the retired ``agents-runtime`` service
  principal included: on the gateway path the custom authorizer puts the run's
  user in the request context itself (GatewayClientStrategy), so a
  header naming a user is never read -> 403 for a non-allowlisted context;
* a direct user who is legitimately allowlisted by their OWN context launches,
  and the forged headers do not change the recorded initiator.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import api.routes.agent_run as agent_run_module
import pytest
from api.routes.agent_run import register_agent_run_route
from aws_lambda_powertools.event_handler import APIGatewayRestResolver

from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

TENANT = "tenant-a"
ALLOWED_USER = "real-user"
ALLOWED_TEAM = "team-x"
ATTACKER = "attacker-user"


class _FakeNode:
    def __init__(self, node_type, category="trigger", configuration=None):
        self.node_type = node_type
        self.category = category
        self.configuration = configuration or {}


class _FakeConfig:
    def __init__(self, nodes):
        self.nodes = nodes


class _FakePipeline:
    def __init__(self, nodes, tenant_id=TENANT, pipeline_id="pipe-1"):
        self.pipeline_id = pipeline_id
        self.tenant_id = tenant_id
        self.configuration = _FakeConfig(nodes)


class _FakeRepo:
    def __init__(self, pipeline):
        self._pipeline = pipeline

    def get(self, tenant_id, pipeline_id):
        return self._pipeline


def _pipeline_with_allowlist():
    node = _FakeNode(
        "agent-trigger",
        configuration={"allowedTeams": [ALLOWED_TEAM], "allowedUsers": [ALLOWED_USER]},
    )
    return _FakePipeline([node])


@pytest.fixture(autouse=True)
def _wiring(monkeypatch):
    # Real route, fake repo, captured publisher.
    published = []
    monkeypatch.setattr(
        agent_run_module, "_get_repository", lambda: _FakeRepo(_pipeline_with_allowlist())
    )
    monkeypatch.setattr(agent_run_module, "publish_event", lambda evt: published.append(evt))
    app = APIGatewayRestResolver(enable_validation=True)
    register_agent_run_route(app)
    yield app, published
    clear_request_context()


def _event(headers):
    path = "/pipelines/pipe-1/agent-run"
    return {
        "httpMethod": "POST",
        "path": path,
        "resource": "/pipelines/<pipelineId>/agent-run",
        "pathParameters": {"pipelineId": "pipe-1"},
        "headers": headers or {},
        "multiValueHeaders": {},
        "queryStringParameters": None,
        "requestContext": {"requestId": "t", "httpMethod": "POST", "path": path},
        "body": json.dumps({"assetId": "a1"}),
        "isBase64Encoded": False,
    }


def _run(app, headers):
    return app.resolve(_event(headers), MagicMock())


def test_direct_user_cannot_escalate_via_forged_headers(_wiring):
    app, published = _wiring
    # Caller's OWN context is the attacker (not allowlisted); headers name an
    # allowlisted user + team. A direct (non-gateway) principal must IGNORE them.
    set_request_context(
        RequestContext(
            tenant_id=TENANT, user_id=ATTACKER, principal_type="user", principal_id=ATTACKER
        )
    )
    resp = _run(app, {"X-User-ID": ALLOWED_USER, "X-User-Groups": ALLOWED_TEAM})
    assert resp["statusCode"] == 403, resp
    assert published == [], "no launch may be published for a denied caller"


def test_the_retired_runtime_principal_does_not_honor_headers(_wiring):
    app, published = _wiring
    # The agents-runtime identity is retired (the branch's): even a
    # context claiming it gets no header trust.
    set_request_context(
        RequestContext(
            tenant_id=TENANT,
            user_id="agents-runtime",
            principal_type="service",
            principal_id="agents-runtime",
        )
    )
    resp = _run(app, {"X-User-ID": ALLOWED_USER, "X-User-Groups": ALLOWED_TEAM})
    assert resp["statusCode"] == 403, resp
    assert published == []


def test_non_runtime_service_principal_does_not_honor_headers(_wiring):
    app, published = _wiring
    # A service principal that is NOT agents-runtime is not the gateway; headers
    # must be ignored, and its own (non-allowlisted) identity denied.
    set_request_context(
        RequestContext(
            tenant_id=TENANT,
            user_id="some-other-svc",
            principal_type="service",
            principal_id="some-other-svc",
        )
    )
    resp = _run(app, {"X-User-ID": ALLOWED_USER, "X-User-Groups": ALLOWED_TEAM})
    assert resp["statusCode"] == 403, resp
    assert published == []


def test_direct_user_allowlisted_by_own_context_launches(_wiring):
    app, published = _wiring
    # Legitimate direct user, allowlisted by their OWN context. Forged headers
    # naming someone else must not change the recorded initiator.
    set_request_context(
        RequestContext(
            tenant_id=TENANT, user_id=ALLOWED_USER, principal_type="user", principal_id=ALLOWED_USER
        )
    )
    resp = _run(app, {"X-User-ID": ATTACKER})
    assert resp["statusCode"] == 202, resp
    assert published[0].initiator_user_id == ALLOWED_USER
