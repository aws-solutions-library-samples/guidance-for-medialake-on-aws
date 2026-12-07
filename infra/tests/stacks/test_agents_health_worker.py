"""Agents stack: the 5-minute deployment health worker.

The worker runs every 5 minutes with retries and a DLQ, reads and writes the
agents table and its indexes, reads AgentCore runtime status only for this
deployment's runtimes, and the unhealthy-deployments alarm reads its metric.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from .test_agents_fabric_workers import _actions, _fn_logical_id, _role_statements
from .test_agents_service_hardening import ENVIRONMENT, PREFIX
from .test_agents_service_hardening import template as _stack_template

FN = "agents-deployment-health"


@pytest.fixture(scope="module")
def template() -> Template:
    return _stack_template.__wrapped__()


def test_runs_every_five_minutes_with_a_dlq(template) -> None:
    lid = _fn_logical_id(template, FN)
    (rule,) = [
        r["Properties"]
        for r in template.find_resources("AWS::Events::Rule").values()
        if lid in json.dumps(r["Properties"].get("Targets", []))
    ]
    assert rule["ScheduleExpression"] == "rate(5 minutes)"
    (target,) = rule["Targets"]
    assert target["RetryPolicy"]["MaximumRetryAttempts"] == 2
    assert "DeadLetterConfig" in target


def test_reads_runtime_status_for_this_deployment_only(template) -> None:
    stmts = [
        s
        for s in _role_statements(template, FN)
        if "bedrock-agentcore:GetAgentRuntime" in _actions(s)
    ]
    (stmt,) = stmts
    assert _actions(stmt) == ["bedrock-agentcore:GetAgentRuntime"]
    resource = json.dumps(stmt["Resource"])
    assert f":runtime/{PREFIX.replace('-', '_')}_{ENVIRONMENT}_*" in resource
    # No invoke and no create on AgentCore: runtime status, the MCP server
    # targets' status for validation, and the deletes that retry a
    # retired server's unfinished teardown (phase-3 finding).
    every = {a for s in _role_statements(template, FN) for a in _actions(s)}
    assert {a for a in every if a.startswith("bedrock-agentcore:")} == {
        "bedrock-agentcore:GetAgentRuntime",
        "bedrock-agentcore:GetGatewayTarget",
        "bedrock-agentcore:ListGatewayTargets",
        "bedrock-agentcore:DeleteGatewayTarget",
        "bedrock-agentcore:DeleteApiKeyCredentialProvider",
        "bedrock-agentcore:DeleteOauth2CredentialProvider",
    }


def test_unhealthy_deployments_alarm(template) -> None:
    name = f"{PREFIX}-{ENVIRONMENT}-agents-unhealthy-deployments"
    (alarm,) = [
        r["Properties"]
        for r in template.find_resources("AWS::CloudWatch::Alarm").values()
        if r["Properties"].get("AlarmName") == name
    ]
    assert (alarm["MetricName"], alarm["Statistic"], alarm["Period"]) == (
        "UnhealthyDeployments",
        "Maximum",
        300,
    )
    assert (alarm["Threshold"], alarm["EvaluationPeriods"], alarm["DatapointsToAlarm"]) == (1, 2, 2)
    assert alarm["TreatMissingData"] == "notBreaching"
    assert alarm["AlarmActions"]
