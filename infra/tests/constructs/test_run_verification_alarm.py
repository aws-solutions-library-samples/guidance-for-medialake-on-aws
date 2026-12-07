"""The run-verification failure alarm on a scope owner's API Lambda.

A refused run verification still lets the write land, stamped unverified and without
its contributions; the verifier's WARNING was the only trace. These tests pin that the
metric filter counts exactly the verifier's failure lines, that the alarm reads the
series the filter writes, and that it notifies the platform topic.
"""

from __future__ import annotations

import json

from aws_cdk import App, Environment, Stack
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns
from aws_cdk.assertions import Template

from constants import PlatformObservability
from constructs.core.run_verification_alarm import RunVerificationAlarm


def _template() -> Template:
    app = App()
    stack = Stack(app, "T", env=Environment(account="123456789012", region="us-east-1"))
    RunVerificationAlarm(
        stack,
        "RunVerificationAlarm",
        log_group=logs.LogGroup(stack, "Logs", log_group_name="/aws/lambda/ml2-dev-entities-api"),
        service="entities-api",
        resource_prefix="ml2",
        environment="dev",
        alarm_topic=sns.Topic(stack, "AlarmTopic"),
    )
    return Template.from_stack(stack)


def test_the_filter_counts_the_verifier_failure_lines_and_nothing_else():
    (body,) = _template().find_resources("AWS::Logs::MetricFilter").values()
    props = body["Properties"]
    pattern = props["FilterPattern"]
    for message in PlatformObservability.RUN_VERIFICATION_FAILURE_MESSAGES:
        assert f'$.message = "{message}*"' in pattern
    # "run not resolved" is the verifier's real answer for an unknown run, not a failure.
    assert "not resolved" not in pattern
    (transform,) = props["MetricTransformations"]
    assert transform["MetricName"] == PlatformObservability.RUN_VERIFICATION_FAILED_METRIC
    assert transform["MetricNamespace"] == "MediaLake/Provenance/ml2-dev/entities-api"
    assert transform["MetricValue"] == "1"


def test_the_alarm_reads_the_filter_series_and_notifies_the_topic():
    template = _template()
    (alarm,) = template.find_resources("AWS::CloudWatch::Alarm").values()
    props = alarm["Properties"]
    assert props["AlarmName"] == "ml2-dev-entities-api-run-verification-failed"
    assert props["Namespace"] == "MediaLake/Provenance/ml2-dev/entities-api"
    assert props["MetricName"] == PlatformObservability.RUN_VERIFICATION_FAILED_METRIC
    assert props["Statistic"] == "Sum"
    assert props["Threshold"] == 0
    assert props["ComparisonOperator"] == "GreaterThanThreshold"
    assert props["TreatMissingData"] == "notBreaching"
    assert "AlarmTopic" in json.dumps(props["AlarmActions"])
