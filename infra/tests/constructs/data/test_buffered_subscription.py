"""Template assertions for ``BufferedSubscription``.

The rule→queue→Lambda wiring is pinned by the notifications stack tests and the
platform ratchet. This file pins the one thing those cannot see: the backlog
alarm on the MAIN queue. The two ``ManagedQueue`` alarms start from a dead
letter, and the dev drill (runbook step 6) showed a downstream outage produces
none — 20 events held for over three minutes with every alarm OK. A stalled
consumer must be alarmed from the main queue's own age.

"""

from __future__ import annotations

from aws_cdk import App, Duration, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sns as sns
from aws_cdk.assertions import Template

from constants import PlatformObservability
from constructs.core import ObservabilityWiring
from constructs.data.buffered_subscription import BufferedSubscription, BufferedSubscriptionProps

PREFIX = "ml2"
ENV = "dev"


def _subscription(**overrides) -> tuple[Template, BufferedSubscription]:
    app = App()
    stack = Stack(app, "TestStack")
    topic = sns.Topic(stack, "AlarmTopic")
    bus = events.EventBus(stack, "Bus")
    fn = lambda_.Function(
        stack,
        "Consumer",
        runtime=lambda_.Runtime.PYTHON_3_13,
        handler="h.handler",
        code=lambda_.Code.from_inline("def handler(e, c): ..."),
        timeout=Duration.seconds(60),
    )
    kwargs = {
        "name": "notification-example-bridge",
        "environment": ENV,
        "resource_prefix": PREFIX,
        "domain": "notifications",
        "event_bus": bus,
        "event_pattern": events.EventPattern(source=["media-lake.example"]),
        "function": fn,
        "observability": ObservabilityWiring(
            alarm_topic=topic,
            escalator_function_arn=f"arn:aws:lambda:us-east-1:123456789012:function:{PREFIX}-{ENV}-dlq-escalator",
        ),
    }
    kwargs.update(overrides)
    sub = BufferedSubscription(stack, "Sub", BufferedSubscriptionProps(**kwargs))
    return Template.from_stack(stack), sub


def _backlog_alarm(template: Template) -> dict:
    alarms = template.find_resources(
        "AWS::CloudWatch::Alarm",
        {"Properties": {"AlarmName": f"{PREFIX}-{ENV}-notification-example-bridge-backlog-age"}},
    )
    assert len(alarms) == 1, alarms
    return next(iter(alarms.values()))["Properties"]


class TestBacklogAlarm:
    def test_three_alarms_exist_two_for_the_dlq_one_for_the_main_queue(self):
        template, _ = _subscription()
        template.resource_count_is("AWS::CloudWatch::Alarm", 3)

    def test_it_watches_age_of_oldest_message_on_the_main_queue(self):
        """Age rises through an outage whether records are visible or in flight;
        depth does not distinguish a healthy busy queue from a stalled one."""
        template, sub = _subscription()
        props = _backlog_alarm(template)
        assert props["Namespace"] == "AWS/SQS"
        assert props["MetricName"] == "ApproximateAgeOfOldestMessage"
        assert props["Statistic"] == "Maximum"
        main_queue_id = template.find_resources(
            "AWS::SQS::Queue",
            {"Properties": {"QueueName": f"{PREFIX}-{ENV}-notification-example-bridge"}},
        )
        assert len(main_queue_id) == 1
        logical_id = next(iter(main_queue_id))
        assert props["Dimensions"] == [
            {"Name": "QueueName", "Value": {"Fn::GetAtt": [logical_id, "QueueName"]}}
        ]

    def test_threshold_is_the_platform_backlog_age(self):
        props = _backlog_alarm(_subscription()[0])
        assert props["Threshold"] == PlatformObservability.BACKLOG_AGE_ALARM_SECONDS
        assert props["ComparisonOperator"] == "GreaterThanThreshold"
        assert props["EvaluationPeriods"] == PlatformObservability.BACKLOG_AGE_EVALUATION_PERIODS
        assert props["Period"] == 60

    def test_an_empty_queue_is_not_a_backlog(self):
        """SQS publishes no age datapoint for an empty queue."""
        assert _backlog_alarm(_subscription()[0])["TreatMissingData"] == "notBreaching"

    def test_it_publishes_to_the_platform_topic(self):
        template, _ = _subscription()
        props = _backlog_alarm(template)
        topic_ids = list(template.find_resources("AWS::SNS::Topic"))
        assert props["AlarmActions"] == [{"Ref": topic_ids[0]}]

    def test_the_description_says_records_are_held_not_lost(self):
        """An operator reading only the alarm must not reach for a replay: nothing
        is in the DLQ. The fix is the consumer or its dependency."""
        description = _backlog_alarm(_subscription()[0])["AlarmDescription"]
        assert "not lost" in description
        assert f"{PREFIX}-{ENV}-notification-example-bridge" in description

    def test_the_alarm_is_exposed_for_dashboards(self):
        _, sub = _subscription()
        assert sub.backlog_alarm.alarm_name is not None
