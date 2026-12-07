"""The agents stack ensures CloudWatch Transaction Search before trace delivery.

A traced AgentCore runtime's ``AWS::Logs::Delivery`` fails unless the account's
X-Ray trace segment destination is CloudWatch Logs (test deployment,
``SpecialistRuntimeTracesDelivery``). When ``runtime_tracing_enabled`` is on, a
nested stack holds ``Custom::AgentsTransactionSearch``; every trace delivery of
the three runtimes waits for it, it is retained on delete, and its handler can do
nothing beyond the two enabling steps. With tracing off nothing is created.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import aws_cdk as cdk
import pytest
from aws_cdk import App, Environment
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Template

from .test_agents_service_hardening import (
    _REPO_ROOT,
    ENVIRONMENT,
    PREFIX,
    _absolute_from_asset,
)

RESOURCE_TYPE = "Custom::AgentsTransactionSearch"


def _build(*, tracing: bool):
    from stacks.agents_service_stack import AgentsServiceStack, AgentsServiceStackProps
    from stacks.core_stack import CoreStack, CoreStackProps

    previous = os.getcwd()
    os.chdir(_REPO_ROOT)
    try:
        with patch.object(lambda_.Code, "from_asset", side_effect=_absolute_from_asset):
            app = App()
            env = Environment(account="123456789012", region="us-east-1")
            CoreStack(
                app,
                f"Core-{ENVIRONMENT}",
                props=CoreStackProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
                env=env,
            )
            stack = AgentsServiceStack(
                app,
                f"Agents-{ENVIRONMENT}",
                props=AgentsServiceStackProps(
                    environment=ENVIRONMENT,
                    resource_prefix=PREFIX,
                    event_bus_name=f"{PREFIX}-{ENVIRONMENT}-events",
                    runtime_tracing_enabled=tracing,
                ),
                env=env,
            )
            nested = [c for c in stack.node.find_all() if isinstance(c, cdk.NestedStack)]
            return stack, nested
    finally:
        os.chdir(previous)


@pytest.fixture(scope="module")
def on() -> tuple[Template, Template, Template]:
    from constructs.domain.agents_langgraph_runtime import AgentsLangGraphRuntimeStack
    from constructs.domain.agents_transaction_search import AgentsTransactionSearchStack

    stack, nested = _build(tracing=True)
    (ts,) = [n for n in nested if isinstance(n, AgentsTransactionSearchStack)]
    (langgraph,) = [n for n in nested if isinstance(n, AgentsLangGraphRuntimeStack)]
    return Template.from_stack(stack), Template.from_stack(ts), Template.from_stack(langgraph)


@pytest.fixture(scope="module")
def off() -> list[Template]:
    stack, nested = _build(tracing=False)
    return [Template.from_stack(stack), *(Template.from_stack(n) for n in nested)]


def _depends_on(resource: dict) -> list[str]:
    deps = resource.get("DependsOn", [])
    return deps if isinstance(deps, list) else [deps]


def _ts_stack_id(parent: Template) -> str:
    (logical_id,) = [
        lid
        for lid in parent.find_resources("AWS::CloudFormation::Stack")
        if "TransactionSearch" in lid
    ]
    return logical_id


def _actions(stmt: dict) -> set[str]:
    a = stmt["Action"]
    return set(a if isinstance(a, list) else [a])


def test_one_retained_transaction_search_resource(on) -> None:
    _, ts, _ = on
    (resource,) = ts.find_resources(RESOURCE_TYPE).values()
    assert resource["DeletionPolicy"] == "Retain"
    assert resource["UpdateReplacePolicy"] == "Retain"
    props = resource["Properties"]
    assert props["PolicyName"] == "TransactionSearchXRayAccess"
    assert props["SpansLogGroup"] == "aws/spans"
    assert props["ApplicationSignalsLogGroup"] == "/aws/application-signals/data"
    assert props["Revision"]
    assert "IndexingPercentage" not in props


def test_every_parent_trace_delivery_waits_for_it(on) -> None:
    parent, _, _ = on
    ts_id = _ts_stack_id(parent)
    deliveries = parent.find_resources("AWS::Logs::Delivery")
    destinations = {
        lid: r
        for lid, r in parent.find_resources("AWS::Logs::DeliveryDestination").items()
        if r["Properties"].get("DeliveryDestinationType") == "XRAY"
    }
    assert len(deliveries) == 2
    assert len(destinations) == 2
    for logical_id, resource in {**deliveries, **destinations}.items():
        assert ts_id in _depends_on(resource), logical_id


def test_the_specialist_stack_waits_for_it(on) -> None:
    parent, _, langgraph = on
    ts_id = _ts_stack_id(parent)
    (lg_stack,) = [
        r
        for lid, r in parent.find_resources("AWS::CloudFormation::Stack").items()
        if "LangGraphRuntime" in lid
    ]
    assert ts_id in _depends_on(lg_stack)
    assert len(langgraph.find_resources("AWS::Logs::Delivery")) == 1


def test_the_handler_role_is_least_privilege(on) -> None:
    _, ts, _ = on
    statements = [
        s
        for policy in ts.find_resources("AWS::IAM::Policy").values()
        for s in policy["Properties"]["PolicyDocument"]["Statement"]
    ]
    by_sid = {s["Sid"]: s for s in statements if "Sid" in s}
    assert _actions(by_sid["ReadAndSetTraceSegmentDestination"]) == {
        "xray:GetTraceSegmentDestination",
        "xray:UpdateTraceSegmentDestination",
    }
    assert _actions(by_sid["ReadAndPutAccountLogsResourcePolicy"]) == {
        "logs:DescribeResourcePolicies",
        "logs:PutResourcePolicy",
    }
    log_groups = by_sid["TransactionSearchLogGroups"]
    assert _actions(log_groups) == {
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutRetentionPolicy",
    }
    rendered = str(log_groups["Resource"])
    assert "log-group:aws/spans:*" in rendered
    assert "log-group:/aws/application-signals/data:*" in rendered
    assert len(log_groups["Resource"]) == 2
    # Switching the destination calls StartDiscovery as the caller, which needs
    # the Application Signals service-linked role and CloudTrail channel.
    discovery = by_sid["ApplicationSignalsStartDiscovery"]
    assert _actions(discovery) == {"application-signals:StartDiscovery"}
    assert discovery["Resource"] == "*"
    slr = "aws-service-role/application-signals.cloudwatch.amazonaws.com/"
    slr += "AWSServiceRoleForCloudWatchApplicationSignals"
    create_slr = by_sid["ApplicationSignalsCreateServiceLinkedRole"]
    assert _actions(create_slr) == {"iam:CreateServiceLinkedRole"}
    assert slr in str(create_slr["Resource"])
    assert create_slr["Condition"] == {
        "StringEquals": {"iam:AWSServiceName": "application-signals.cloudwatch.amazonaws.com"}
    }
    get_slr = by_sid["ApplicationSignalsGetServiceLinkedRole"]
    assert _actions(get_slr) == {"iam:GetRole"}
    assert slr in str(get_slr["Resource"])
    channel = by_sid["ApplicationSignalsCloudTrailChannel"]
    assert _actions(channel) == {"cloudtrail:CreateServiceLinkedChannel"}
    assert "channel/aws-service-channel/application-signals/*" in str(channel["Resource"])
    every_action = set().union(*(_actions(s) for s in statements))
    assert "xray:UpdateIndexingRule" not in every_action
    assert "logs:DeleteResourcePolicy" not in every_action


def test_the_provider_waits_for_active_across_polls(on) -> None:
    _, ts, _ = on
    functions = ts.find_resources("AWS::Lambda::Function")
    (poller,) = [
        f for f in functions.values() if f["Properties"]["Handler"] == "handler.is_complete"
    ]
    props = poller["Properties"]
    assert props["Timeout"] == 60
    # 25 minutes, inside the framework's 30-minute backstop.
    assert props["Environment"]["Variables"]["ACTIVE_WAIT_SECONDS"] == "1500"
    (machine,) = ts.find_resources("AWS::StepFunctions::StateMachine").values()
    definition = str(machine["Properties"]["DefinitionString"])
    assert '"IntervalSeconds":30' in definition
    assert '"MaxAttempts":60' in definition
    statements = [
        s
        for policy in ts.find_resources("AWS::IAM::Policy").values()
        for s in policy["Properties"]["PolicyDocument"]["Statement"]
    ]
    (read,) = [s for s in statements if s.get("Sid") == "ReadTraceSegmentDestination"]
    assert _actions(read) == {"xray:GetTraceSegmentDestination"}


def test_tracing_off_creates_nothing(off) -> None:
    parent = off[0]
    for template in off:
        assert template.find_resources("AWS::Logs::Delivery") == {}
        assert template.find_resources(RESOURCE_TYPE) == {}
    assert not [
        lid
        for lid in parent.find_resources("AWS::CloudFormation::Stack")
        if "TransactionSearch" in lid
    ]


def test_the_parent_stays_under_the_resource_limit(on) -> None:
    parent, _, _ = on
    assert len(parent.to_json()["Resources"]) < 490


def test_the_nested_stack_is_in_the_agents_domain() -> None:
    from constants._services.observability import PlatformObservability

    assert PlatformObservability.STACK_DOMAINS["AgentsTransactionSearchStack"] == "agents"
