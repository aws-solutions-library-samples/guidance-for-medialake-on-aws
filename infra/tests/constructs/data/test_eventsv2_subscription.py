"""EventsV2 subscriber → SQS consumers (``V2QueueSubscription``, ``BufferedSubscription``)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from aws_cdk import App, Duration, Environment, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sqs as sqs
from aws_cdk.assertions import Template

from constants import EventsV2
from constructs.core import ObservabilityWiring
from constructs.data.buffered_subscription import BufferedSubscription, BufferedSubscriptionProps
from constructs.data.eventsv2_subscription import (
    V2QueueSubscription,
    V2QueueSubscriptionProps,
    pattern_dict,
    rendered_pattern,
    routes_through_v2,
)
from tests._consumer_routes import filter_pattern

V2_REGION = "us-east-1"
CLASSIC_REGION = "af-south-1"
BUS_ARN = (
    "arn:aws:events:us-east-1:123456789012:event-busv2/ml2-dev-events/abcdefghijklmnopqrstuvwxy"
)


def _stack(region: str = V2_REGION) -> Stack:
    return Stack(App(), "TestStack", env=Environment(account="123456789012", region=region))


def _observability(stack: Stack) -> ObservabilityWiring:
    """One alarm topic per stack, however many subscriptions it holds."""
    topic = stack.node.try_find_child("AlarmTopic") or sns.Topic(stack, "AlarmTopic")
    return ObservabilityWiring(
        alarm_topic=topic,
        escalator_function_arn="arn:aws:lambda:us-east-1:123456789012:function:ml2-dev-dlq-escalator",
    )


def _buffered(stack: Stack, construct_id: str = "Sub", **overrides) -> BufferedSubscription:
    fn = lambda_.Function(
        stack,
        f"{construct_id}Consumer",
        runtime=lambda_.Runtime.PYTHON_3_13,
        handler="h.handler",
        code=lambda_.Code.from_inline("def handler(e, c): ..."),
        timeout=Duration.seconds(60),
    )
    kwargs = {
        "name": f"example-{construct_id.lower()}",
        "environment": "dev",
        "resource_prefix": "ml2",
        "domain": "example",
        "event_bus": events.EventBus.from_event_bus_name(
            stack, f"{construct_id}Bus", "ml2-dev-events"
        ),
        "event_pattern": events.EventPattern(
            source=["media-lake.assets"], detail_type=["AssetCreated"]
        ),
        "function": fn,
        "observability": _observability(stack),
    }
    kwargs.update(overrides)
    return BufferedSubscription(stack, construct_id, BufferedSubscriptionProps(**kwargs))


def _subscribers(template: Template) -> list[dict]:
    return [r["Properties"] for r in template.find_resources("AWS::EventsV2::Subscriber").values()]


class TestPattern:
    def test_classic_fields_map_to_envelope_keys(self):
        stack = _stack()
        out = pattern_dict(
            stack,
            events.EventPattern(
                source=["media-lake.assets"], detail_type=["AssetCreated"], detail={"a": ["b"]}
            ),
        )
        assert out == {
            "source": ["media-lake.assets"],
            "detail-type": ["AssetCreated"],
            "detail": {"a": ["b"]},
        }

    def test_match_helpers_render_to_pattern_operators(self):
        stack = _stack()
        out = rendered_pattern(
            stack,
            events.EventPattern(
                source=["media-lake.x"], detail={"key": events.Match.prefix("raw/")}
            ),
        )
        assert out["detail"] == {"key": [{"prefix": "raw/"}]}

    def test_a_resource_reference_is_substituted_not_embedded(self):
        """Regression (test deployment, deploy): a queue ARN token in the pattern was resolved to
        a literal {"Fn::GetAtt": ...} inside the filter string, which the bus rejects
        with "Unrecognized match type Fn::GetAtt"."""
        stack = _stack()
        queue = sqs.Queue(stack, "Q")
        rendered = stack.resolve(
            stack.to_json_string(
                pattern_dict(
                    stack,
                    events.EventPattern(
                        source=["aws.mediaconvert"], detail={"queue": [queue.queue_arn]}
                    ),
                )
            )
        )
        assert "Fn::Join" in rendered  # CloudFormation builds the string at deploy time
        literal = "".join(p for p in rendered["Fn::Join"][1] if isinstance(p, str))
        assert "Fn::GetAtt" not in literal

    def test_an_empty_pattern_is_refused(self):
        with pytest.raises(ValueError, match="non-empty"):
            pattern_dict(_stack(), events.EventPattern())

    @pytest.mark.parametrize(
        ("pattern", "expected"),
        [
            (events.EventPattern(source=["media-lake.assets"]), True),
            # AWS service events on the app bus come only from satellites.
            (events.EventPattern(source=["aws.mediaconvert"]), False),
            # Generated state machines publish it to V2 now.
            (
                events.EventPattern(
                    source=["media-lake.pipelines"], detail_type=["StepFailureHandled"]
                ),
                True,
            ),
            # Satellite connectors forward ObjectIngested to the classic bus.
            (
                events.EventPattern(
                    source=["media-lake.connectors"], detail_type=["ObjectIngested"]
                ),
                False,
            ),
            (
                events.EventPattern(
                    source=["media-lake.connectors"], detail_type=["ConnectorDeleted"]
                ),
                True,
            ),
            (events.EventPattern(source=events.Match.prefix("media-lake.")), False),
        ],
    )
    def test_only_events_published_to_v2_route_through_it(self, pattern, expected):
        assert routes_through_v2(pattern, _stack()) is expected

    def test_a_rendered_pattern_dict_is_accepted(self):
        assert routes_through_v2({"source": ["media-lake.assets"]}) is True


class TestBufferedSubscriptionOnV2:
    def test_a_v2_subscriber_replaces_the_classic_rule(self):
        stack = _stack()
        sub = _buffered(stack)
        template = Template.from_stack(stack)
        assert sub.rule is None and sub.v2_subscription is not None
        assert not template.find_resources("AWS::Events::Rule")
        (props,) = _subscribers(template)
        assert props["Type"] == "UNORDERED"
        assert "SqsParameters" not in props["InvokeConfiguration"]
        (flt,) = props["FilterConfiguration"]["Filters"]
        assert flt["Scope"] == "DATA"
        assert filter_pattern(flt["Pattern"]) == {
            "source": ["media-lake.assets"],
            "detail-type": ["AssetCreated"],
        }
        assert props["RetryPolicy"]["MaxRetryAttempts"] == EventsV2.MAX_RETRY_ATTEMPTS

    def test_fifo_orders_per_event_group_into_a_high_throughput_fifo_queue(self):
        stack = _stack()
        _buffered(stack, fifo=True)
        template = Template.from_stack(stack)
        (props,) = _subscribers(template)
        assert props["Type"] == "FIFO"
        assert props["InvokeConfiguration"]["SqsParameters"] == {
            "MessageGroupId": EventsV2.SQS_GROUP_FROM_EVENT,
            "MessageDeduplicationId": EventsV2.SQS_DEDUP_FROM_EVENT,
        }
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {
                "QueueName": "ml2-dev-example-sub.fifo",
                "FifoQueue": True,
                "DeduplicationScope": "messageGroup",
                "FifoThroughputLimit": "perMessageGroupId",
            },
        )

    def test_a_classic_only_event_keeps_its_classic_rule(self):
        stack = _stack()
        sub = _buffered(
            stack,
            # Satellite connectors forward ObjectIngested to the classic bus.
            event_pattern=events.EventPattern(
                source=["media-lake.connectors"], detail_type=["ObjectIngested"]
            ),
        )
        assert sub.rule is not None and sub.v2_subscription is None
        assert not _subscribers(Template.from_stack(stack))

    def test_opting_out_keeps_the_classic_rule(self):
        stack = _stack()
        sub = _buffered(stack, use_events_v2=False)
        assert sub.rule is not None and sub.v2_subscription is None

    def test_failure_records_go_to_their_own_queue_not_the_replayable_dlq(self):
        stack = _stack()
        sub = _buffered(stack)
        template = Template.from_stack(stack)
        (props,) = _subscribers(template)
        on_failure = json.dumps(props["OnFailureConfiguration"]["Arn"])
        dlq_id = stack.resolve(sub.dlq.queue_arn)["Fn::GetAtt"][0]
        # A failure RECORD replayed into the consumer queue would be fed to the handler.
        assert dlq_id not in on_failure
        template.has_resource_properties(
            "AWS::SQS::Queue", {"QueueName": "ml2-dev-example-sub-v2-delivery-dlq"}
        )


class TestBufferedSubscriptionClassicRegion:
    def test_classic_rule_without_v2(self):
        stack = _stack(CLASSIC_REGION)
        sub = _buffered(stack)
        assert sub.rule is not None and sub.v2_subscription is None
        assert not _subscribers(Template.from_stack(stack))

    def test_fifo_without_v2_uses_one_constant_group(self):
        stack = _stack(CLASSIC_REGION)
        _buffered(stack, fifo=True)
        (rule,) = Template.from_stack(stack).find_resources("AWS::Events::Rule").values()
        (target,) = rule["Properties"]["Targets"]
        assert target["SqsParameters"] == {"MessageGroupId": "example-sub"}


class TestDeliveryRole:
    def test_one_role_per_stack_reaching_only_its_queues(self):
        stack = _stack()
        _buffered(stack, "First")
        _buffered(stack, "Second")
        template = Template.from_stack(stack)
        roles = {
            k: v
            for k, v in template.find_resources("AWS::IAM::Role").items()
            if "events.amazonaws.com" in json.dumps(v["Properties"]["AssumeRolePolicyDocument"])
        }
        assert len(roles) == 1
        (role_id,) = roles
        statements = [
            s
            for p in template.find_resources("AWS::IAM::Policy").values()
            if {"Ref": role_id} in p["Properties"]["Roles"]
            for s in p["Properties"]["PolicyDocument"]["Statement"]
        ]
        resources = json.dumps([s["Resource"] for s in statements])
        actions = {
            a
            for s in statements
            for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
        }
        assert actions <= {"sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"}
        assert '"*"' not in resources
        # Two consumer queues and two transport DLQs; never a consumer's redrive DLQ.
        assert resources.count("Fn::GetAtt") == 4

    def test_trust_is_scoped_to_this_account(self):
        stack = _stack()
        _buffered(stack)
        template = Template.from_stack(stack)
        (role,) = [
            v
            for v in template.find_resources("AWS::IAM::Role").values()
            if "events.amazonaws.com" in json.dumps(v["Properties"]["AssumeRolePolicyDocument"])
        ]
        assert "aws:SourceAccount" in json.dumps(role["Properties"]["AssumeRolePolicyDocument"])


class TestV2QueueSubscription:
    def test_fifo_subscriber_refuses_a_standard_queue(self):
        stack = _stack()
        with pytest.raises(ValueError, match="FIFO subscriber needs a FIFO queue"):
            V2QueueSubscription(
                stack,
                "Bad",
                V2QueueSubscriptionProps(
                    name="bad",
                    environment="dev",
                    resource_prefix="ml2",
                    domain="example",
                    bus_arn=BUS_ARN,
                    event_pattern=events.EventPattern(source=["media-lake.x"]),
                    queue=sqs.Queue(stack, "Std"),
                    fifo=True,
                    observability=_observability(stack),
                ),
            )

    def test_the_transport_dlq_is_tagged_as_holding_delivery_failure_records(self):
        """So the inbox refuses replay with the right reason (no event to re-send)."""
        stack = _stack()
        _buffered(stack)
        (dlq,) = [
            q["Properties"]
            for q in Template.from_stack(stack).find_resources("AWS::SQS::Queue").values()
            if q["Properties"].get("QueueName") == "ml2-dev-example-sub-v2-delivery-dlq"
        ]
        tags = {t["Key"]: t["Value"] for t in dlq["Tags"]}
        assert tags["medialake:dlq-kind"] == "delivery-failure"
        assert "medialake:replay-target" not in tags

    def test_four_subscriber_alarms(self):
        stack = _stack()
        _buffered(stack)
        alarms = [
            a["Properties"]
            for a in Template.from_stack(stack).find_resources("AWS::CloudWatch::Alarm").values()
            if a["Properties"].get("Namespace") == "AWS/EventsV2"
        ]
        assert sorted(a["MetricName"] for a in alarms) == sorted(
            [
                "OnFailureDestinationDelivered",
                "OnFailureDestinationFailed",
                "EventsDropped",
                "ApproximateBacklogAge",
            ]
        )


def test_classic_only_detail_types_match_the_runtime_list():
    """``EventsV2.CLASSIC_ONLY_DETAIL_TYPES`` mirrors the layer's; drift would let a
    V2 subscriber wait for an event that is only ever published to a classic bus."""
    path = (
        Path(__file__).resolve().parents[4]
        / "layers/shared-utilities/python/shared_utilities/event_constants.py"
    )
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.AnnAssign)
            and getattr(node.target, "id", "") == "CLASSIC_ONLY_DETAIL_TYPES"
        ):
            runtime = {
                elt.value
                for elt in ast.walk(node.value)
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
            break
    else:
        pytest.fail("CLASSIC_ONLY_DETAIL_TYPES not found in event_constants.py")
    assert set(EventsV2.CLASSIC_ONLY_DETAIL_TYPES) == runtime


def test_the_infra_event_routing_module_is_the_layer_module():
    """CDK consumers and runtime trigger routes must decide the same way."""
    root = Path(__file__).resolve().parents[4]
    infra = (root / "infra/constants/_event_routing.py").read_text()
    layer = (root / "layers/shared-utilities/python/shared_utilities/event_routing.py").read_text()
    assert infra == layer, "copy layers/shared-utilities/.../event_routing.py over the infra one"
