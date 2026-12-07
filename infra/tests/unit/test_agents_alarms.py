"""Agent Fabric alarms, dashboard and the alarm e-mail subscription.

MON "Alerts" and "Dashboards": names, the platform topic, NOT_BREACHING, the
ratio guard, the FILL on sparse sums (A3 and the run-start SLI), and the
optional e-mail subscription in CoreStack (Q10 A).
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.core_stack import CoreStack, CoreStackProps

from ..stacks.test_agents_service_hardening import ENVIRONMENT, PREFIX
from ..stacks.test_agents_service_hardening import template as _stack_template

PHASE_1 = {
    "run-start-failures",
    "runtime-not-started",
    "fail-closed",
    "interrupts-expired",
    "quota-cognito-client-auth",
    "quota-cognito-list-groups",
    "quota-runtime-sessions",
    "outcome-unknown-actions",
    "price-unavailable-facts",
}


@pytest.fixture(scope="module")
def template() -> Template:
    return _stack_template.__wrapped__()


def _alarms(template: Template) -> dict[str, dict]:
    base = f"{PREFIX}-{ENVIRONMENT}-agents-"
    return {
        r["Properties"]["AlarmName"].removeprefix(base): r["Properties"]
        for r in template.find_resources("AWS::CloudWatch::Alarm").values()
        if isinstance(r["Properties"].get("AlarmName"), str)
        and r["Properties"]["AlarmName"].startswith(base)
    }


def _expression(alarm: dict) -> str:
    (returned,) = [m for m in alarm["Metrics"] if m.get("ReturnData", True)]
    return returned["Expression"]


def test_every_phase_1_alarm_exists(template) -> None:
    assert set(_alarms(template)) >= PHASE_1


def test_alarms_go_to_the_topic_and_ignore_missing_data(template) -> None:
    alarms = _alarms(template)
    for signal in PHASE_1:
        props = alarms[signal]
        assert props["TreatMissingData"] == "notBreaching", signal
        assert props["AlarmActions"], signal


def test_a1_guards_the_denominator_and_counts_failures(template) -> None:
    alarm = _alarms(template)["run-start-failures"]
    expression = _expression(alarm)
    assert "IF(FILL(fails, 0) >= 10" in expression
    assert "> 0, IF(100 * FILL(fails, 0)" in expression
    assert alarm["EvaluationPeriods"] == 3 and alarm["DatapointsToAlarm"] == 3
    queries = [m for m in alarm["Metrics"] if m.get("Expression", "").startswith("SELECT")]
    assert len(queries) == 1  # an alarm may hold one Metrics Insights query


def test_a3_fills_each_sparse_term(template) -> None:
    alarm = _alarms(template)["fail-closed"]
    expression = _expression(alarm)
    assert expression == "FILL(fc_interceptor, 0) + FILL(fc_authorizer, 0) + FILL(throttles, 0)"
    throttles = next(m for m in alarm["Metrics"] if m["Id"] == "throttles")
    assert throttles["MetricStat"]["Metric"]["Namespace"] == "AWS/Lambda"
    assert throttles["MetricStat"]["Metric"]["MetricName"] == "Throttles"


def test_a2_sums_both_signals_over_every_kind(template) -> None:
    alarm = _alarms(template)["runtime-not-started"]
    plain = [m for m in alarm["Metrics"] if "MetricStat" in m]
    names = {
        (
            m["MetricStat"]["Metric"]["MetricName"],
            m["MetricStat"]["Metric"]["Dimensions"][0]["Value"],
        )
        for m in plain
    }
    assert names == {
        (name, kind)
        for name in ("RuntimeNotStarted", "RuntimeNotResumed")
        for kind in ("chat", "task", "child", "external")
    }
    assert alarm["Threshold"] == 3


def test_the_cognito_quota_alarms_read_aws_usage(template) -> None:
    alarms = _alarms(template)
    for signal, resource in (
        ("quota-cognito-client-auth", "ClientAuthentication"),
        ("quota-cognito-list-groups", "UserResourceRead"),
    ):
        props = alarms[signal]
        assert props["Namespace"] == "AWS/Usage"
        dims = {d["Name"]: d["Value"] for d in props["Dimensions"]}
        assert dims["Service"] == "Cognito User Pool"
        assert dims["Resource"] == resource


def test_the_dashboard_has_the_ten_groups(template) -> None:
    (dashboard,) = [
        r["Properties"]
        for r in template.find_resources("AWS::CloudWatch::Dashboard").values()
        if r["Properties"].get("DashboardName") == f"{PREFIX}-{ENVIRONMENT}-agents-fabric"
    ]
    body = json.dumps(dashboard["DashboardBody"])
    for n in range(1, 11):
        assert f'\\"title\\":\\"{n}. ' in body, n
    assert "RunContentWriteRefused" in body
    assert "TenantId ORDER BY SUM() DESC LIMIT 10" in body


def _core(alarm_email: str | None) -> Template:
    app = App()
    stack = CoreStack(
        app,
        "Core",
        props=CoreStackProps(environment="dev", resource_prefix="m2", alarm_email=alarm_email),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


def test_the_alarm_email_subscribes_when_set() -> None:
    subs = _core("ops@example.com").find_resources("AWS::SNS::Subscription")
    emails = [s["Properties"] for s in subs.values() if s["Properties"].get("Protocol") == "email"]
    assert [s["Endpoint"] for s in emails] == ["ops@example.com"]


def test_no_subscription_without_the_key() -> None:
    subs = _core(None).find_resources("AWS::SNS::Subscription")
    assert not [s for s in subs.values() if s["Properties"].get("Protocol") == "email"]


def test_a18_missing_terminal_records_sums_runs_and_actions_hourly(template) -> None:
    """A18: MissingTerminalRecords >= 1 over 1 hour, 1 of 1, both Targets."""
    alarm = _alarms(template)["missing-terminal-records"]
    assert alarm["Threshold"] == 1
    assert alarm["EvaluationPeriods"] == 1
    assert alarm["TreatMissingData"] == "notBreaching"
    expression = _expression(alarm)
    assert "FILL(" in expression
    targets = sorted(
        d["Value"]
        for m in alarm["Metrics"]
        if "MetricStat" in m
        for d in m["MetricStat"]["Metric"].get("Dimensions", [])
        if d["Name"] == "Target"
    )
    assert targets == ["action", "run"]
    assert {m["MetricStat"]["Period"] for m in alarm["Metrics"] if "MetricStat" in m} == {3600}
