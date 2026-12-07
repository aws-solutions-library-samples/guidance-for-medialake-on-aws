"""``app_bus_rule``: V2 subscribers on the app bus, or the unchanged classic rule."""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Duration, Environment, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sqs as sqs
from aws_cdk.assertions import Template

from constants import EventsV2, PlatformObservability
from constructs.data.app_bus import AppBusSubscription, AppBusTarget, app_bus_rule
from tests._consumer_routes import filter_pattern

PREFIX, ENV = "ml2", "dev"


def _stack(region: str = "us-east-1") -> Stack:
    return Stack(
        App(), "ml2-dev-ExampleServiceStack", env=Environment(account="123456789012", region=region)
    )


def _fn(stack: Stack, cid: str = "Fn") -> lambda_.Function:
    return lambda_.Function(
        stack,
        cid,
        runtime=lambda_.Runtime.PYTHON_3_13,
        handler="h.handler",
        code=lambda_.Code.from_inline("def handler(e, c): ..."),
        timeout=Duration.seconds(30),
    )


def _rule(stack: Stack, cid: str = "Rule", **kw):
    kw.setdefault(
        "event_pattern",
        events.EventPattern(source=["media-lake.assets"], detail_type=["AssetCreated"]),
    )
    return app_bus_rule(
        stack,
        cid,
        event_bus=events.EventBus.from_event_bus_name(stack, f"{cid}Bus", "ml2-dev-events"),
        **kw,
    )


def _subs(template: Template) -> list[dict]:
    return [r["Properties"] for r in template.find_resources("AWS::EventsV2::Subscriber").values()]


class TestLambdaTarget:
    def test_one_event_per_async_invocation(self):
        stack = _stack()
        rule = _rule(
            stack, targets=[AppBusTarget.function(_fn(stack))], rule_name="ml2-dev-example-rule"
        )
        assert isinstance(rule, AppBusSubscription)
        t = Template.from_stack(stack)
        assert not t.find_resources("AWS::Events::Rule")
        (sub,) = _subs(t)
        assert sub["Type"] == EventsV2.UNORDERED
        assert sub["Name"] == "ml2-dev-example"
        assert sub["InvokeConfiguration"]["LambdaParameters"] == {"InvocationType": "EVENT"}
        # One classic envelope per invocation: the handler shape does not change.
        assert sub["BatchConfiguration"] == {"MaxBatchSize": 1}
        assert sub["RetryPolicy"]["MaxRetryAttempts"] == EventsV2.MAX_RETRY_ATTEMPTS
        (flt,) = sub["FilterConfiguration"]["Filters"]
        assert filter_pattern(flt["Pattern"]) == {
            "source": ["media-lake.assets"],
            "detail-type": ["AssetCreated"],
        }

    def test_a_chosen_retry_budget_carries_over(self):
        stack = _stack()
        _rule(
            stack,
            targets=[
                AppBusTarget.function(_fn(stack), retry_attempts=2, max_event_age=Duration.hours(1))
            ],
        )
        (sub,) = _subs(Template.from_stack(stack))
        assert sub["RetryPolicy"]["MaxRetryAttempts"] == 2
        assert sub["RetryPolicy"]["MaxEventAgeInSeconds"] == 3600

    def test_no_permission_for_a_rule_that_does_not_exist(self):
        """Binding to read the target must leave no events.amazonaws.com permission."""
        stack = _stack()
        _rule(stack, targets=[AppBusTarget.function(_fn(stack))])
        assert not Template.from_stack(stack).find_resources("AWS::Lambda::Permission")

    def test_the_delivery_role_may_invoke_only_that_function(self):
        stack = _stack()
        _rule(stack, targets=[AppBusTarget.function(_fn(stack))])
        t = Template.from_stack(stack)
        stmts = [
            s
            for p in t.find_resources("AWS::IAM::Policy").values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            if "lambda:InvokeFunction" in json.dumps(s["Action"])
        ]
        assert stmts and all('"*"' not in json.dumps(s["Resource"]) for s in stmts)


class TestQueueTargets:
    def test_standard_queue_is_unordered_with_no_sqs_parameters(self):
        stack = _stack()
        _rule(stack, targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"))])
        (sub,) = _subs(Template.from_stack(stack))
        assert sub["Type"] == EventsV2.UNORDERED
        assert "SqsParameters" not in sub["InvokeConfiguration"]
        assert "BatchConfiguration" not in sub

    def test_fifo_queue_is_ordered_per_event_group(self):
        stack = _stack()
        _rule(
            stack,
            targets=[AppBusTarget.queue(sqs.Queue(stack, "Q", fifo=True), message_group_id="g")],
        )
        (sub,) = _subs(Template.from_stack(stack))
        assert sub["Type"] == EventsV2.FIFO
        assert sub["InvokeConfiguration"]["SqsParameters"] == {
            "MessageGroupId": EventsV2.SQS_GROUP_FROM_EVENT,
            "MessageDeduplicationId": EventsV2.SQS_DEDUP_FROM_EVENT,
        }


class TestAddTargetLater:
    def test_targets_added_after_construction_become_subscribers(self):
        stack = _stack()
        rule = _rule(stack)
        rule.add_target(AppBusTarget.queue(sqs.Queue(stack, "Q1")))
        rule.add_target(AppBusTarget.function(_fn(stack)))
        subs = _subs(Template.from_stack(stack))
        assert len(subs) == 2
        assert len({s["Name"] for s in subs}) == 2

    def test_a_raw_cdk_target_is_refused_rather_than_bound(self):
        """Binding writes resource policies naming the rule; a subscriber has no rule."""
        stack = _stack()
        rule = _rule(stack)
        with pytest.raises(TypeError, match="AppBusTarget"):
            rule.add_target(targets.SqsQueue(sqs.Queue(stack, "Q")))


class TestQueuePoliciesStayValid:
    def test_no_dangling_reference_to_a_rule_that_does_not_exist(self):
        """A DLQ'd Lambda target and a queue target leave no policy naming a rule."""
        import re

        stack = _stack()
        dlq = sqs.Queue(stack, "Dlq")
        _rule(
            stack,
            "A",
            targets=[AppBusTarget.function(_fn(stack), retry_attempts=2, dead_letter_queue=dlq)],
        )
        _rule(stack, "B", targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"))])
        t = Template.from_stack(stack).to_json()
        body = json.dumps(t["Resources"])
        known = set(t["Resources"]) | set(t.get("Parameters", {}))
        refs = set(re.findall(r'"Fn::GetAtt": \["([^"]+)"', body))
        assert refs <= known, refs - known

    def test_classic_targets_keep_their_dlq_and_queue_policies(self):
        stack = _stack("af-south-1")
        dlq = sqs.Queue(stack, "Dlq")
        _rule(
            stack,
            targets=[AppBusTarget.function(_fn(stack), retry_attempts=2, dead_letter_queue=dlq)],
        )
        t = Template.from_stack(stack)
        (rule,) = t.find_resources("AWS::Events::Rule").values()
        (target,) = rule["Properties"]["Targets"]
        assert target["RetryPolicy"]["MaximumRetryAttempts"] == 2
        assert "DeadLetterConfig" in target
        assert t.find_resources("AWS::SQS::QueuePolicy")
        assert t.find_resources("AWS::Lambda::Permission")


class TestStaysClassic:
    @staticmethod
    def _assert_classic(stack: Stack, rule) -> None:
        assert not isinstance(rule, AppBusSubscription)
        assert Template.from_stack(stack).find_resources("AWS::Events::Rule")
        assert not _subs(Template.from_stack(stack))

    def test_a_region_without_eventsv2(self):
        stack = _stack("af-south-1")
        self._assert_classic(stack, _rule(stack, targets=[AppBusTarget.function(_fn(stack))]))

    def test_a_classic_produced_event(self):
        stack = _stack()
        rule = _rule(
            stack,
            event_pattern=events.EventPattern(
                source=["media-lake.connectors"], detail_type=["ObjectIngested"]
            ),
            targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"))],
        )
        self._assert_classic(stack, rule)

    def test_the_classic_rule_keeps_its_logical_id(self):
        """Where nothing moves, the deployed rule must not be replaced."""
        a = _stack("af-south-1")
        _rule(a, targets=[AppBusTarget.queue(sqs.Queue(a, "Q"))])
        b = _stack("af-south-1")
        events.Rule(
            b,
            "Rule",
            event_bus=events.EventBus.from_event_bus_name(b, "RuleBus", "ml2-dev-events"),
            event_pattern=events.EventPattern(
                source=["media-lake.assets"], detail_type=["AssetCreated"]
            ),
            targets=[targets.SqsQueue(sqs.Queue(b, "Q"))],
        )
        ids = [set(Template.from_stack(s).find_resources("AWS::Events::Rule")) for s in (a, b)]
        assert ids[0] == ids[1]


class TestOnlyTheAppBus:
    def test_another_bus_keeps_its_classic_rule(self):
        stack = _stack()
        rule = app_bus_rule(
            stack,
            "Rule",
            event_bus=events.EventBus.from_event_bus_name(stack, "Bus", "ml2-dev-erasure"),
            event_pattern=events.EventPattern(source=["media-lake.assets"]),
            targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"))],
        )
        assert not isinstance(rule, AppBusSubscription)

    def test_the_domain_tag_defaults_from_the_stack_domain_table(self):
        stack = _stack()
        _rule(stack, targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"))])
        t = Template.from_stack(stack)
        (dlq,) = [
            q["Properties"]
            for q in t.find_resources("AWS::SQS::Queue").values()
            if "v2-delivery" in str(q.get("Properties", {}).get("QueueName", ""))
        ]
        tags = {x["Key"]: x["Value"] for x in dlq["Tags"]}
        # A plain Stack is in no domain table entry.
        assert tags["medialake:domain"] == PlatformObservability.DOMAIN_UNATTRIBUTED


class TestStackWide:
    def test_subscribers_in_one_stack_are_created_one_at_a_time(self):
        """The bus accepts one subscriber create at a time."""
        stack = _stack()
        for i in range(3):
            _rule(stack, f"R{i}", targets=[AppBusTarget.queue(sqs.Queue(stack, f"Q{i}"))])
        resources = Template.from_stack(stack).find_resources("AWS::EventsV2::Subscriber")
        ordered = sorted(resources, key=lambda k: len(resources[k].get("DependsOn", [])))
        deps = [{d for d in resources[k].get("DependsOn", []) if d in resources} for k in ordered]
        assert deps[0] == set() and all(len(d) == 1 for d in deps[1:])

    def test_one_delivery_failure_queue_per_stack(self):
        stack = _stack()
        for i in range(2):
            _rule(stack, f"R{i}", targets=[AppBusTarget.queue(sqs.Queue(stack, f"Q{i}"))])
        t = Template.from_stack(stack)
        dlqs = {
            lid: q.get("Properties", {})
            for lid, q in t.find_resources("AWS::SQS::Queue").items()
            if "v2-delivery" in str(q.get("Properties", {}).get("QueueName", ""))
        }
        assert len(dlqs) == 1
        ((dlq_id, dlq),) = dlqs.items()
        tags = {x["Key"]: x["Value"] for x in dlq["Tags"]}
        assert tags["medialake:dlq-kind"] == "delivery-failure"
        assert {s["OnFailureConfiguration"]["Arn"]["Fn::GetAtt"][0] for s in _subs(t)} == {dlq_id}

    def test_a_disabled_rule_is_a_stopped_subscriber(self):
        stack = _stack()
        _rule(stack, enabled=False, targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"))])
        (sub,) = _subs(Template.from_stack(stack))
        assert sub["State"] == "STOPPED"


class TestAwsServiceRule:
    """AWS service events: V2 subscribers fed by the bus's event sources, or a default-bus rule."""

    def _rule(self, stack, **kw):
        from constructs.data.app_bus import aws_service_rule

        kw.setdefault(
            "event_pattern",
            events.EventPattern(
                source=["aws.states"], detail_type=["Step Functions Execution Status Change"]
            ),
        )
        return aws_service_rule(stack, "Svc", resource_prefix=PREFIX, environment=ENV, **kw)

    def test_an_admitted_service_becomes_a_subscriber(self):
        stack = _stack()
        rule = self._rule(stack, targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"))])
        assert isinstance(rule, AppBusSubscription)
        t = Template.from_stack(stack)
        assert not t.find_resources("AWS::Events::Rule")
        (sub,) = _subs(t)
        assert filter_pattern(sub["FilterConfiguration"]["Filters"][0]["Pattern"])["source"] == [
            "aws.states"
        ]
        assert "aws:EventId" in sub["Transformer"]["JsonataConfiguration"]["Expression"]

    def test_an_unadmitted_detail_type_keeps_the_default_bus_rule(self):
        stack = _stack()
        rule = self._rule(
            stack,
            event_pattern=events.EventPattern(
                source=["aws.states"], detail_type=["Something Else"]
            ),
            targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"))],
        )
        assert not isinstance(rule, AppBusSubscription)
        (r,) = Template.from_stack(stack).find_resources("AWS::Events::Rule").values()
        assert "EventBusName" not in r["Properties"]  # the default bus

    def test_a_region_without_eventsv2_keeps_the_default_bus_rule(self):
        stack = _stack("af-south-1")
        rule = self._rule(stack, targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"))])
        assert not isinstance(rule, AppBusSubscription)

    def test_a_custom_input_is_carried_as_jsonata_on_v2_and_as_a_transformer_on_classic(self):
        msg = events.RuleTargetInput.from_object(
            {"type": "x", "id": events.EventField.from_path("$.detail.id")}
        )
        expr = '{% {"type": "x", "id": $events.Data.detail.id} %}'
        stack = _stack()
        self._rule(
            stack, targets=[AppBusTarget.queue(sqs.Queue(stack, "Q"), message=msg, v2_input=expr)]
        )
        (sub,) = _subs(Template.from_stack(stack))
        assert sub["Transformer"]["JsonataConfiguration"]["Expression"] == expr
        classic = _stack("af-south-1")
        self._rule(
            classic,
            targets=[AppBusTarget.queue(sqs.Queue(classic, "Q"), message=msg, v2_input=expr)],
        )
        (r,) = Template.from_stack(classic).find_resources("AWS::Events::Rule").values()
        assert "InputTransformer" in r["Properties"]["Targets"][0]

    def test_message_and_v2_input_go_together(self):
        stack = _stack()
        with pytest.raises(ValueError, match="together"):
            AppBusTarget.queue(sqs.Queue(stack, "Q"), message=events.RuleTargetInput.from_text("x"))
