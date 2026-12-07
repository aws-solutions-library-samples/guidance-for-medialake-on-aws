"""Template assertions for the EventsV2 fabric constructs (``constructs.data.eventsv2``).

Pins what a later refactor could quietly break:

* the bus retains events and publishes its ARN to SSM;
* the classic bridge is UNORDERED, retries for a day (not the V2 default of five
  minutes), has a dead-letter queue the delivery role can write to, and alarms on
  the two loss metrics;
* the publish-grant mirror gives V2 publish to exactly the principals that could
  publish classic, keeps their conditions, and ignores other buses and ``Deny``;
* ``LambdaFactory`` injects ``EVENT_BUS_ARN`` where EventsV2 exists and not
  elsewhere — that variable is the switch every publisher reads.

"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, AspectPriority, Aspects, Environment, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_sns as sns
from aws_cdk.assertions import Match, Template

from constants import EventsV2
from constructs.compute import LambdaFactory, LambdaFactoryProps
from constructs.data.eventsv2 import (
    APP_BUS_V2_ID,
    AppEventBusV2,
    AppEventBusV2Props,
    EventsV2PublishGrantMirror,
    event_bus_env,
    v2_bus_arn_for,
)

PREFIX = "ml2"
ENV = "dev"
BUS = f"{PREFIX}-{ENV}-events"
ACCOUNT = "123456789012"


def _stack(region: str = "us-east-1") -> tuple[App, Stack]:
    app = App()
    return app, Stack(app, "S", env=Environment(account=ACCOUNT, region=region))


def _bus(stack: Stack, *, bridge: bool = True) -> AppEventBusV2:
    bus = AppEventBusV2(
        stack, APP_BUS_V2_ID, AppEventBusV2Props(environment=ENV, resource_prefix=PREFIX)
    )
    if bridge:
        bus.add_classic_bridge(
            classic_bus_name=BUS,
            alarm_topic=sns.Topic(stack, "Topic"),
            escalator_function_arn=f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:esc",
        )
    return bus


class TestAppEventBusV2:
    def test_bus_retains_events_and_publishes_its_arn(self):
        _, stack = _stack()
        _bus(stack)
        t = Template.from_stack(stack)
        t.has_resource_properties(
            "AWS::EventsV2::EventBus",
            {"Name": BUS, "StorageConfiguration": {"RetentionPeriodInDays": 7}},
        )
        t.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": EventsV2.SSMPaths.bus_arn(PREFIX, ENV)},
        )

    def test_bridge_is_unordered_retries_a_day_and_has_a_dlq(self):
        _, stack = _stack()
        _bus(stack)
        t = Template.from_stack(stack)
        t.has_resource_properties(
            "AWS::EventsV2::Subscriber",
            {
                "Type": "UNORDERED",
                "RetryPolicy": {
                    "MaxRetryAttempts": 185,
                    "MaxEventAgeInSeconds": 86400,
                    "RetryStrategy": "ALL",
                },
                "OnFailureConfiguration": {"Arn": Match.any_value()},
                "LogConfiguration": {"Level": "ERROR", "IncludePayload": "ON_ERROR_ONLY"},
            },
        )
        (bridge,) = t.find_resources("AWS::EventsV2::Subscriber").values()
        assert json.dumps(bridge["Properties"]["InvokeConfiguration"]["TargetArn"]).endswith(
            f':event-bus/{BUS}"]]}}'
        )

    def test_bridge_role_can_write_both_the_target_and_the_dlq(self):
        """Without the DLQ grant a failed delivery is lost with no record."""
        _, stack = _stack()
        _bus(stack)
        policies = Template.from_stack(stack).find_resources("AWS::IAM::Policy")
        actions = {
            a
            for p in policies.values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
        }
        assert "events:PutEvents" in actions
        assert "sqs:SendMessage" in actions

    def test_bridge_alarms_on_loss(self):
        _, stack = _stack()
        _bus(stack)
        names = {
            a["Properties"]["MetricName"]
            for a in Template.from_stack(stack).find_resources("AWS::CloudWatch::Alarm").values()
            if a["Properties"].get("Namespace") == "AWS/EventsV2"
        }
        assert {
            "OnFailureDestinationFailed",
            "EventsDropped",
            "OnFailureDestinationDelivered",
            "ApproximateBacklogAge",
            "PublishEventsFailedEntriesCount",
        } <= names


class TestBusArnResolution:
    def test_inside_the_owning_stack_uses_the_bus_attribute(self):
        _, stack = _stack()
        bus = _bus(stack, bridge=False)
        assert v2_bus_arn_for(stack, resource_prefix=PREFIX, environment=ENV) == bus.bus_arn

    def test_elsewhere_reads_ssm(self):
        _, stack = _stack()
        v2_bus_arn_for(stack, resource_prefix=PREFIX, environment=ENV)
        params = Template.from_stack(stack).to_json().get("Parameters", {})
        assert any(EventsV2.SSMPaths.bus_arn(PREFIX, ENV) in json.dumps(p) for p in params.values())

    def test_unsupported_region_has_no_v2(self):
        _, stack = _stack("eu-west-2")
        assert v2_bus_arn_for(stack, resource_prefix=PREFIX, environment=ENV) is None
        assert event_bus_env(
            stack, resource_prefix=PREFIX, environment=ENV, event_bus_name=BUS
        ) == {"EVENT_BUS_NAME": BUS}


def _mirrored(region: str, statement: iam.PolicyStatement) -> list[dict]:
    app, stack = _stack(region)
    role = iam.Role(stack, "R", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
    role.add_to_policy(statement)
    Aspects.of(app).add(EventsV2PublishGrantMirror({BUS}), priority=AspectPriority.MUTATING)
    policies = Template.from_stack(stack).find_resources("AWS::IAM::Policy")
    return [s for p in policies.values() for s in p["Properties"]["PolicyDocument"]["Statement"]]


class TestPublishGrantMirror:
    CLASSIC = f"arn:aws:events:us-east-1:{ACCOUNT}:event-bus/{BUS}"
    V2 = f"arn:aws:events:us-east-1:{ACCOUNT}:event-busv2/{BUS}/*"

    def _v2(self, statements: list[dict]) -> list[dict]:
        return [s for s in statements if json.dumps(s.get("Resource")).find("event-busv2") >= 0]

    def test_classic_grant_gains_v2(self):
        stmts = _mirrored(
            "us-east-1",
            iam.PolicyStatement(actions=["events:PutEvents"], resources=[self.CLASSIC]),
        )
        v2 = self._v2(stmts)
        assert len(v2) == 1 and f'event-busv2/{BUS}/*"' in json.dumps(v2[0]["Resource"])

    def test_conditions_are_kept(self):
        cond = {"StringEquals": {"events:source": "media-lake.assets"}}
        stmts = _mirrored(
            "us-east-1",
            iam.PolicyStatement(
                actions=["events:PutEvents"], resources=[self.CLASSIC], conditions=cond
            ),
        )
        assert self._v2(stmts)[0]["Condition"] == cond

    @pytest.mark.parametrize(
        "statement",
        [
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[f"arn:aws:events:us-east-1:{ACCOUNT}:event-bus/other-bus"],
            ),
            iam.PolicyStatement(actions=["events:PutEvents"], resources=["*"]),
            iam.PolicyStatement(
                effect=iam.Effect.DENY, actions=["events:PutEvents"], resources=[CLASSIC]
            ),
            iam.PolicyStatement(actions=["events:DescribeRule"], resources=[CLASSIC]),
        ],
        ids=["other-bus", "star", "deny", "other-action"],
    )
    def test_unrelated_statements_are_untouched(self, statement):
        assert self._v2(_mirrored("us-east-1", statement)) == []

    def test_no_mirror_without_eventsv2(self):
        stmts = _mirrored(
            "eu-west-2",
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[f"arn:aws:events:eu-west-2:{ACCOUNT}:event-bus/{BUS}"],
            ),
        )
        assert self._v2(stmts) == []

    def test_a_grant_on_the_bus_attribute_in_its_own_stack_gains_v2(self):
        """``bus.grant_put_events_to`` inside the bus's stack renders ``Fn::GetAtt``.

        Observed live: the DataPlaneStack DLQ escalator (and NeptuneReadRole) kept a
        classic-only grant, and every ``DlqEventEscalated`` failed on EventsV2.
        """
        app, stack = _stack()
        bus = events.EventBus(stack, "AppBus", event_bus_name=BUS)
        role = iam.Role(stack, "R", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
        bus.grant_put_events_to(role)
        Aspects.of(app).add(EventsV2PublishGrantMirror({BUS}), priority=AspectPriority.MUTATING)
        policies = Template.from_stack(stack).find_resources("AWS::IAM::Policy")
        stmts = [
            s for p in policies.values() for s in p["Properties"]["PolicyDocument"]["Statement"]
        ]
        v2 = self._v2(stmts)
        assert len(v2) == 1 and f'event-busv2/{BUS}/*"' in json.dumps(v2[0]["Resource"])

    def test_a_grant_on_another_bus_attribute_is_untouched(self):
        app, stack = _stack()
        bus = events.EventBus(stack, "Other", event_bus_name="other-bus")
        role = iam.Role(stack, "R", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
        bus.grant_put_events_to(role)
        Aspects.of(app).add(EventsV2PublishGrantMirror({BUS}), priority=AspectPriority.MUTATING)
        policies = Template.from_stack(stack).find_resources("AWS::IAM::Policy")
        stmts = [
            s for p in policies.values() for s in p["Properties"]["PolicyDocument"]["Statement"]
        ]
        assert self._v2(stmts) == []


def _factory_env(region: str, **props) -> dict:
    _, stack = _stack(region)
    factory = LambdaFactory(
        stack,
        "F",
        LambdaFactoryProps(
            environment=ENV,
            resource_prefix=PREFIX,
            event_bus_name=BUS,
            enable_function_alarms=False,
            **props,
        ),
    )
    return factory._inject_env({})  # noqa: SLF001 — the injection is the contract


class TestLambdaFactoryInjection:
    def test_v2_region_injects_the_bus_arn(self):
        env = _factory_env("us-east-1")
        assert env["EVENT_BUS_NAME"] == BUS
        assert EventsV2.ENV_BUS_ARN in env

    def test_non_v2_region_stays_classic(self):
        assert EventsV2.ENV_BUS_ARN not in _factory_env("eu-west-2")

    def test_opt_out(self):
        assert EventsV2.ENV_BUS_ARN not in _factory_env("us-east-1", events_v2=False)

    def test_callers_cannot_set_it(self):
        _, stack = _stack()
        factory = LambdaFactory(
            stack,
            "F",
            LambdaFactoryProps(environment=ENV, resource_prefix=PREFIX, event_bus_name=BUS),
        )
        with pytest.raises(ValueError, match=EventsV2.ENV_BUS_ARN):
            factory._inject_env({EventsV2.ENV_BUS_ARN: "x"})  # noqa: SLF001
