"""Agents stack: the delegation worker."""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from .test_agents_fabric_workers import _actions, _fn_logical_id, _role_statements
from .test_agents_service_hardening import template as _stack_template

FN = "agents-delegation-worker"


@pytest.fixture(scope="module")
def template() -> Template:
    return _stack_template.__wrapped__()


def _fn(template):
    return template.find_resources("AWS::Lambda::Function")[_fn_logical_id(template, FN)][
        "Properties"
    ]


def test_runs_on_heavy_from_its_queue(template) -> None:
    assert _fn(template)["Timeout"] == 900
    lid = _fn_logical_id(template, FN)
    (mapping,) = [
        m["Properties"]
        for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
        if m["Properties"]["FunctionName"] == {"Ref": lid}
    ]
    assert mapping["BatchSize"] == 1
    assert mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"]


def test_invokes_only_the_workflow_runtime(template) -> None:
    acts = {a for s in _role_statements(template, FN) for a in _actions(s)}
    assert "bedrock-agentcore:InvokeAgentRuntime" in acts
    assert not {a for a in acts if a.startswith("bedrock-agentcore:") and "Invoke" not in a}


def test_the_api_queues_delegations(template) -> None:
    env = [
        f["Properties"]["Environment"]["Variables"]
        for f in template.find_resources("AWS::Lambda::Function").values()
        if "agents-api" in json.dumps(f["Properties"].get("FunctionName"))
    ][0]
    assert "AGENTS_DELEGATION_QUEUE_URL" in env
    sends = [
        st
        for p in template.find_resources("AWS::IAM::Policy").values()
        for st in p["Properties"]["PolicyDocument"]["Statement"]
        if "sqs:SendMessage" in _actions(st) and "Delegation" in json.dumps(st["Resource"])
    ]
    assert sends
