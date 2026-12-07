"""Agent-launch filter — ``can_launch_via_agent(pipeline)`` (golden path).

Covers the four decision branches of the agent-trigger allowlist + fallback:

* no agent-trigger node → deny (not agent-launchable);
* explicit allowlist, caller matches by user → allow;
* explicit allowlist, caller matches by team → allow;
* explicit allowlist, caller matches neither → deny;
* no allowlist → tenant-level ``pipelines:execute`` permission is the gate;
* cross-tenant → deny (absolute), even with a matching allowlist.
"""

from __future__ import annotations

import pytest
from infra.authorization import can_launch_via_agent

from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

TENANT_ID = "tenant-a"
OTHER_TENANT_ID = "tenant-b"
USER_ID = "user-1"


class _FakeNode:
    def __init__(self, node_type, category="trigger", configuration=None):
        self.node_type = node_type
        self.category = category
        self.configuration = configuration or {}


class _FakeConfig:
    def __init__(self, nodes):
        self.nodes = nodes


class _FakePipeline:
    def __init__(self, nodes, tenant_id=TENANT_ID, pipeline_id="pipe-1"):
        self.pipeline_id = pipeline_id
        self.tenant_id = tenant_id
        self.configuration = _FakeConfig(nodes)


def _agent_trigger(allowed_teams=None, allowed_users=None):
    return _FakeNode(
        "agent-trigger",
        configuration={
            "allowedTeams": allowed_teams or [],
            "allowedUsers": allowed_users or [],
        },
    )


def _set_ctx(*, teams=None, permissions=None, tenant_id=TENANT_ID, user_id=USER_ID):
    set_request_context(
        RequestContext(
            tenant_id=tenant_id,
            user_id=user_id,
            teams=teams or [],
            permissions=permissions or [],
        )
    )


@pytest.fixture(autouse=True)
def _clear():
    yield
    clear_request_context()


def test_no_agent_trigger_denies():
    _set_ctx(permissions=["pipelines:execute"])
    pipeline = _FakePipeline([_FakeNode("manual-trigger")])
    assert can_launch_via_agent(pipeline) is False


def test_allowlist_user_match_allows():
    _set_ctx(teams=["other"], permissions=[])
    pipeline = _FakePipeline([_agent_trigger(allowed_users=[USER_ID])])
    assert can_launch_via_agent(pipeline) is True


def test_allowlist_team_match_allows():
    _set_ctx(teams=["editors"], permissions=[])
    pipeline = _FakePipeline([_agent_trigger(allowed_teams=["editors"])])
    assert can_launch_via_agent(pipeline) is True


def test_allowlist_no_match_denies_even_with_tenant_permission():
    # An explicit allowlist is authoritative — the tenant-level permission
    # fallback does NOT apply once an allowlist is declared.
    _set_ctx(teams=["viewers"], permissions=["pipelines:execute"])
    pipeline = _FakePipeline([_agent_trigger(allowed_users=["someone-else"])])
    assert can_launch_via_agent(pipeline) is False


def test_no_allowlist_falls_back_to_tenant_permission_allow():
    _set_ctx(teams=[], permissions=["pipelines:execute"])
    pipeline = _FakePipeline([_agent_trigger()])
    assert can_launch_via_agent(pipeline) is True


def test_no_allowlist_without_permission_denies():
    _set_ctx(teams=[], permissions=["assets:read"])
    pipeline = _FakePipeline([_agent_trigger()])
    assert can_launch_via_agent(pipeline) is False


def test_no_allowlist_wildcard_permission_allows():
    _set_ctx(teams=[], permissions=["*:*"])
    pipeline = _FakePipeline([_agent_trigger()])
    assert can_launch_via_agent(pipeline) is True


def test_cross_tenant_denied_even_with_matching_allowlist():
    _set_ctx(teams=["editors"], permissions=["*:*"])
    pipeline = _FakePipeline(
        [_agent_trigger(allowed_users=[USER_ID])],
        tenant_id=OTHER_TENANT_ID,
    )
    assert can_launch_via_agent(pipeline) is False


# --- Service-principal path: explicit user-scope overrides (gateway) ---------


def test_explicit_user_scope_overrides_service_ctx_allowlist():
    # ctx is the service principal (no matching teams/permissions); the real
    # user's scope is passed explicitly and must be what's evaluated.
    _set_ctx(user_id="agents-runtime", teams=[], permissions=[])
    pipeline = _FakePipeline([_agent_trigger(allowed_teams=["editors"])])
    # Service ctx alone would deny; the user's teams grant it.
    assert can_launch_via_agent(pipeline) is False
    assert can_launch_via_agent(pipeline, user_id="u-42", teams=["editors"]) is True


def test_explicit_user_scope_fallback_permission():
    _set_ctx(user_id="agents-runtime", teams=[], permissions=[])
    pipeline = _FakePipeline([_agent_trigger()])  # no allowlist → fallback
    assert can_launch_via_agent(pipeline, permissions=["pipelines:execute"]) is True
    assert can_launch_via_agent(pipeline, permissions=["assets:read"]) is False


def test_explicit_scope_still_bound_by_request_context_tenant():
    # Tenant isolation always uses the request context's tenant — a passed-in
    # user scope cannot cross tenants.
    _set_ctx(user_id="agents-runtime", teams=[], permissions=[])
    pipeline = _FakePipeline([_agent_trigger(allowed_users=["u-42"])], tenant_id=OTHER_TENANT_ID)
    assert can_launch_via_agent(pipeline, user_id="u-42") is False
