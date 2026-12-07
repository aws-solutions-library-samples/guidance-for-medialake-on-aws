"""Agents stack: the gateway interceptor worker.

The interceptor is the agents worker built by LambdaFactory on the agents
domain layer, named ``{prefix}-{env}-agents-gateway-interceptor``, with no
reserved concurrency. It reads the agents table (and its run index), and both
gateway interception points call it. Its throttles feed the fail-closed alarm.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from .test_agents_fabric_workers import _actions, _fn_logical_id, _role_statements
from .test_agents_service_hardening import template as _stack_template

FN = "agents-gateway-interceptor"


@pytest.fixture(scope="module")
def template() -> Template:
    return _stack_template.__wrapped__()


def _fn(template):
    return template.find_resources("AWS::Lambda::Function")[_fn_logical_id(template, FN)]


def test_no_reservation(template) -> None:
    props = _fn(template)["Properties"]
    assert "ReservedConcurrentExecutions" not in props
    assert props["Handler"] == "handler.handler"
    env = props["Environment"]["Variables"]
    assert env["INTERCEPTOR_ENFORCE_APPROVALS"] == "false"
    assert {"AGENTS_TABLE_NAME", "AGENTS_RUNTIME_CLIENT_ID"} <= set(env)
    # The old interceptor is gone.
    names = {
        json.dumps(r["Properties"].get("FunctionName"))
        for r in template.find_resources("AWS::Lambda::Function").values()
    }
    assert not any("agents-gw-interceptor" in n for n in names)


def test_both_interception_points_call_it(template) -> None:
    (gw,) = [
        g
        for lid, g in template.find_resources("AWS::BedrockAgentCore::Gateway").items()
        if "External" not in lid
    ]
    (config,) = gw["Properties"]["InterceptorConfigurations"]
    assert sorted(config["InterceptionPoints"]) == ["REQUEST", "RESPONSE"]
    assert config["InputConfiguration"]["PassRequestHeaders"] is True
    assert _fn_logical_id(template, FN) in json.dumps(config["Interceptor"])


def test_reads_the_agents_table_and_writes_only_external_runs(template) -> None:
    statements = _role_statements(template, FN)
    dynamo = {a for s in statements for a in _actions(s) if a.startswith("dynamodb:")}
    assert "dynamodb:GetItem" in dynamo and "dynamodb:Query" in dynamo
    # External runs and their pointer are written; nothing is deleted.
    (writes,) = [s for s in statements if s.get("Sid") == "WriteExternalRuns"]
    assert set(_actions(writes)) == {
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:BatchWriteItem",
    }
    assert "dynamodb:DeleteItem" not in dynamo


def test_throttle_alarm(template) -> None:
    """A3 (P2): interceptor throttles count as fail-closed refusals."""
    alarms = [
        r["Properties"]
        for r in template.find_resources("AWS::CloudWatch::Alarm").values()
        if "Throttles" in json.dumps(r["Properties"])
        and _fn_logical_id(template, FN) in json.dumps(r["Properties"])
    ]
    assert alarms
