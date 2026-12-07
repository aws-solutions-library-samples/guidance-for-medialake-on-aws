"""Agents stack: AgentCore access is scoped to this installation (spec R20, AWS-003).

The agents API and the sync worker used to hold ``bedrock-agentcore:*`` and
``bedrock-agentcore-control:*`` on ``*``. They now read, list and invoke only this
installation's runtimes, memories and gateways, plus the list actions IAM can
only authorize on ``*``.
"""

from __future__ import annotations

import json
from fnmatch import fnmatchcase

import pytest
from aws_cdk.assertions import Template

from .test_agents_fabric_workers import _actions
from .test_agents_service_hardening import ENVIRONMENT, PREFIX
from .test_agents_service_hardening import template as _stack_template

# The Service Authorization Reference (bedrock-agentcore, read 2026-11-22) lists no
# resource type for these actions, so "*" is the only resource that can authorize them.
_NO_RESOURCE_LEVEL = {
    "bedrock-agentcore:ListAgentRuntimes",
    "bedrock-agentcore:ListAgentRuntimeEndpoints",
    "bedrock-agentcore:ListAgentRuntimeVersions",
    "bedrock-agentcore:ListGateways",
    "bedrock-agentcore:ListMemories",
}


@pytest.fixture(scope="module")
def template() -> Template:
    return _stack_template.__wrapped__()


def _policies(template) -> list[list[dict]]:
    return [
        p["Properties"]["PolicyDocument"]["Statement"]
        for p in template.find_resources("AWS::IAM::Policy").values()
    ]


def _allows(template) -> list[dict]:
    return [s for stmts in _policies(template) for s in stmts if s.get("Effect") == "Allow"]


def _agentcore(stmt: dict) -> list[str]:
    return [a for a in _actions(stmt) if a.startswith("bedrock-agentcore")]


def test_the_control_prefix_is_never_named(template) -> None:
    for stmt in _allows(template):
        assert not [a for a in _actions(stmt) if a.startswith("bedrock-agentcore-control:")]


def test_only_actions_without_a_resource_type_are_on_star(template) -> None:
    for stmt in _allows(template):
        if stmt.get("Resource") == "*" and _agentcore(stmt):
            assert set(_agentcore(stmt)) <= _NO_RESOURCE_LEVEL, stmt


def test_api_and_sync_worker_read_and_invoke_only_this_install(template) -> None:
    found = [s for s in _allows(template) if s.get("Sid") == "AgentCoreInstallReadInvoke"]
    assert len(found) == 2
    for stmt in found:
        assert set(_actions(stmt)) == {
            "bedrock-agentcore:Get*",
            "bedrock-agentcore:List*",
            "bedrock-agentcore:Invoke*",
            "bedrock-agentcore:Retrieve*",
        }
        resources = json.dumps(stmt["Resource"])
        assert f"runtime/{PREFIX}_{ENVIRONMENT}_*" in resources
        assert f"memory/{PREFIX}_{ENVIRONMENT}_*" in resources
        assert f"gateway/{PREFIX}-{ENVIRONMENT}-*" in resources
        assert "token-vault" not in resources
        assert "workload-identity" not in resources

    lists = [s for s in _allows(template) if s.get("Sid") == "AgentCoreListsWithoutResourceLevel"]
    assert len(lists) == 2
    for stmt in lists:
        assert stmt["Resource"] == "*"
        assert set(_actions(stmt)) == _NO_RESOURCE_LEVEL


def test_no_role_can_both_create_and_process_payments(template) -> None:
    # Mirrors Prowler bedrockagentcore_payments_process_payment_role_separation.
    for stmts in _policies(template):
        patterns = [a for s in stmts if s.get("Effect") == "Allow" for a in _actions(s) if a != "*"]
        wildcard = any(a == "*" for s in stmts if s.get("Effect") == "Allow" for a in _actions(s))
        creates = wildcard or any(
            fnmatchcase("bedrock-agentcore:CreatePaymentSession", p) for p in patterns
        )
        processes = wildcard or any(
            fnmatchcase("bedrock-agentcore:ProcessPayment", p) for p in patterns
        )
        assert not (creates and processes), stmts


def test_the_stack_still_grants_agentcore(template) -> None:
    # Non-vacuity: the checks above would pass on a stack with no AgentCore grants.
    assert len([s for s in _allows(template) if _agentcore(s)]) >= 5
