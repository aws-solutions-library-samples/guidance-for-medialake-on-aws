"""Per-function error and throttle alarms, created where each Lambda is defined.

**Why the alarm lives at the point of definition.** The platform wanted a per-domain
Lambda error alarm and CloudWatch cannot express one: ``SEARCH`` is rejected on alarms,
and Metrics Insights — the supported way for a single alarm to span many series — has no
``LIKE`` or wildcard in its ``WHERE``. Two attempts shipped and two deploys failed. One
alarm per function needs no pattern at all, so the restriction stops applying; the
trade-off is alarm count, not correctness.

What these tests pin is the part that would rot silently. An alarm that is never created
looks identical to one that was never asked for, so the assertions are about *coverage*:
every function the factory makes, through every factory method, including the API path
that copies props field by field and would otherwise drop the topic.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Stack, assertions

from constants import PlatformObservability
from constructs.compute.lambda_factory import LambdaFactory, LambdaFactoryProps

PREFIX = "ml2"
ENV = "dev"
ENTRY = "backend/src/platform_ops/api"


def _stack(**factory_overrides) -> tuple[Stack, LambdaFactory]:
    stack = Stack(App(), "TestStack")
    factory = LambdaFactory(
        stack,
        "LambdaFactory",
        props=LambdaFactoryProps(
            environment=ENV,
            resource_prefix=PREFIX,
            event_bus_name=f"{PREFIX}-{ENV}-events",
            **factory_overrides,
        ),
    )
    return stack, factory


def _alarms(stack: Stack) -> dict[str, dict]:
    template = assertions.Template.from_stack(stack)
    return {
        body["Properties"].get("AlarmName", key): body["Properties"]
        for key, body in template.find_resources("AWS::CloudWatch::Alarm").items()
    }


class TestAWorkerFunctionIsAlarmed:
    @pytest.fixture
    def alarms(self) -> dict[str, dict]:
        stack, factory = _stack()
        factory.worker_function("PurgeFn", entry=ENTRY, function_name="purge")
        return _alarms(stack)

    def test_it_gets_both_an_error_and_a_throttle_alarm(self, alarms):
        assert f"{PREFIX}-{ENV}-purge-errors" in alarms
        assert f"{PREFIX}-{ENV}-purge-throttles" in alarms

    def test_the_alarm_name_mirrors_the_function_name(self, alarms):
        """So an alarm that fires at 03:00 identifies the function without a lookup —
        which is the attribution a domain-level rollup could never give."""
        for name in alarms:
            assert name.startswith(f"{PREFIX}-{ENV}-purge-")

    def test_the_error_alarm_watches_lambda_errors(self, alarms):
        properties = alarms[f"{PREFIX}-{ENV}-purge-errors"]
        assert properties["Namespace"] == "AWS/Lambda"
        assert properties["MetricName"] == "Errors"

    def test_the_throttle_alarm_watches_lambda_throttles(self, alarms):
        properties = alarms[f"{PREFIX}-{ENV}-purge-throttles"]
        assert properties["Namespace"] == "AWS/Lambda"
        assert properties["MetricName"] == "Throttles"

    def test_the_alarm_is_scoped_to_this_one_function(self, alarms):
        """A dimension-less alarm would aggregate every Lambda in the account,
        including other deployments — which is one of the things that made the
        domain-level attempt unattractive even before CloudWatch refused it."""
        dimensions = alarms[f"{PREFIX}-{ENV}-purge-errors"]["Dimensions"]
        assert len(dimensions) == 1
        # CDK renders the dimension as a ``Ref`` to the function it was taken from,
        # rather than the literal name — which is the stronger guarantee: the alarm is
        # bound to this construct's function and cannot drift if the name changes.
        assert dimensions[0]["Name"] == "FunctionName"
        assert "Ref" in dimensions[0]["Value"]
        assert "PurgeFn" in dimensions[0]["Value"]["Ref"]

    def test_every_alarm_notifies_somebody(self, alarms):
        """The repo already contained an alarm with no action wired, which notifies
        nobody and is indistinguishable from having no alarm."""
        for name, properties in alarms.items():
            assert properties.get("AlarmActions"), f"{name} has no alarm action"

    def test_missing_data_is_not_breaching(self, alarms):
        """Lambda publishes no datapoint for a period with no invocations, and a
        deployment has many idle functions. Breaching on missing data would page for
        all of them, continuously."""
        for name, properties in alarms.items():
            assert properties["TreatMissingData"] == "notBreaching", name

    def test_the_thresholds_come_from_the_constants(self, alarms):
        assert (
            alarms[f"{PREFIX}-{ENV}-purge-errors"]["Threshold"]
            == PlatformObservability.LAMBDA_ERROR_THRESHOLD
        )
        assert (
            alarms[f"{PREFIX}-{ENV}-purge-throttles"]["Threshold"]
            == PlatformObservability.LAMBDA_THROTTLE_THRESHOLD
        )

    def test_the_error_threshold_is_not_zero_but_the_throttle_one_is(self, alarms):
        """A single retried invocation failure is normal; any throttle is not. The DLQ
        alarm at zero is the backstop for errors that actually lost work."""
        assert alarms[f"{PREFIX}-{ENV}-purge-errors"]["Threshold"] > 0
        assert alarms[f"{PREFIX}-{ENV}-purge-throttles"]["Threshold"] == 0

    def test_errors_need_two_periods_so_one_bad_deploy_minute_does_not_page(self, alarms):
        assert alarms[f"{PREFIX}-{ENV}-purge-errors"]["EvaluationPeriods"] == (
            PlatformObservability.LAMBDA_ERROR_EVALUATION_PERIODS
        )

    def test_the_period_matches_the_rest_of_the_platform(self, alarms):
        """Five minutes, same as the DLQ alarms and the timeline bucket, so an alarm and
        the timeline segment explaining it cover the same span."""
        assert alarms[f"{PREFIX}-{ENV}-purge-errors"]["Period"] == (
            PlatformObservability.SERVICE_ALARM_PERIOD_SECONDS
        )


class TestEveryFactoryMethodIsCovered:
    """Coverage is the property that matters, so it is asserted per entry point.

    A factory method that builds its props without the topic produces a function with
    no alarms, and nothing else in the system notices. The API path is the real risk:
    ``ApiLambdaConstruct`` mirrors ``BaseLambdaProps`` field by field instead of
    subclassing it, so a new base prop is dropped there by default.
    """

    def test_the_api_function_is_alarmed(self):
        from aws_cdk import aws_apigateway as apigw

        stack, factory = _stack()
        rest_api = apigw.RestApi(stack, "Api")
        factory.api_function(
            "AssetsApiFn",
            entry=ENTRY,
            resource_path="assets",
            rest_api=rest_api,
            authorizer_id="auth-1",
        )
        alarms = _alarms(stack)
        assert f"{PREFIX}-{ENV}-assets-api-errors" in alarms
        assert f"{PREFIX}-{ENV}-assets-api-throttles" in alarms

    def test_the_public_function_is_alarmed(self):
        stack, factory = _stack()
        factory.public_function("TriggerFn", entry=ENTRY, function_name="cognito-trigger")
        alarms = _alarms(stack)
        assert f"{PREFIX}-{ENV}-cognito-trigger-errors" in alarms

    def test_the_custom_function_is_alarmed(self):
        from constructs.compute.lambda_profiles import LambdaProfiles

        stack, factory = _stack()
        factory.custom_function(
            "OddFn", entry=ENTRY, function_name="odd", profile=LambdaProfiles.HEAVY
        )
        alarms = _alarms(stack)
        assert f"{PREFIX}-{ENV}-odd-errors" in alarms

    def test_two_functions_produce_four_alarms(self):
        """No accidental sharing or overwriting between functions in one stack."""
        stack, factory = _stack()
        factory.worker_function("OneFn", entry=ENTRY, function_name="one")
        factory.worker_function("TwoFn", entry=ENTRY, function_name="two")
        assert len(_alarms(stack)) == 4


class TestTheAlarmTopicIsResolvedOncePerStack:
    def test_many_functions_share_a_single_imported_topic(self):
        """Each import creates its own SSM lookup and imported-topic construct, so a
        per-function import would put a dozen redundant dynamic references in every
        template. The factory memoises it."""
        stack, factory = _stack()
        for index in range(3):
            factory.worker_function(f"Fn{index}", entry=ENTRY, function_name=f"fn-{index}")

        template = assertions.Template.from_stack(stack)
        # An imported topic is not a resource, so count the alarm actions' distinct
        # topic references instead: all of them must be the same ARN.
        referenced = {
            str(properties["AlarmActions"])
            for properties in _alarms(stack).values()
            if properties.get("AlarmActions")
        }
        assert len(referenced) == 1
        assert len(template.find_resources("AWS::SNS::Topic")) == 0

    def test_the_topic_comes_from_the_published_ssm_path(self):
        """Pinned against the constant so the factory and CoreStack cannot drift."""
        stack, factory = _stack()
        factory.worker_function("Fn", entry=ENTRY, function_name="fn")
        rendered = str(_alarms(stack)[f"{PREFIX}-{ENV}-fn-errors"]["AlarmActions"])
        # CDK turns an SSM dynamic reference into a template Parameter whose name is
        # the path with the separators stripped, so compare in that form rather than
        # hardcoding the mangled string.
        path = PlatformObservability.SSMPaths.alarm_topic_arn(PREFIX, ENV)
        assert path.replace("/", "").replace("-", "") in rendered.replace("-", "")


class TestOptingOut:
    """Alarms default on, and turning them off is a decision somebody has to write.

    Off is also what every pre-existing unit test gets implicitly when it builds a
    construct directly rather than through the factory — which is why adding this did
    not perturb their template assertions.
    """

    def test_disabling_alarms_produces_none(self):
        stack, factory = _stack(enable_function_alarms=False)
        factory.worker_function("Fn", entry=ENTRY, function_name="fn")
        assert _alarms(stack) == {}

    def test_a_construct_built_without_a_topic_has_no_alarms(self):
        """Rather than an alarm with no action, which notifies nobody while looking
        like coverage."""
        from constructs.compute.python_lambda import PythonLambdaConstruct, PythonLambdaProps

        stack = Stack(App(), "BareStack")
        construct = PythonLambdaConstruct(
            stack,
            "Fn",
            props=PythonLambdaProps(
                function_name="bare",
                entry=ENTRY,
                environment=ENV,
                metrics_namespace="MediaLake",
                resource_prefix=PREFIX,
            ),
        )
        assert construct.alarms == []
        assert _alarms(stack) == {}

    def test_alarms_are_exposed_on_the_construct(self):
        stack, factory = _stack()
        construct = factory.worker_function("Fn", entry=ENTRY, function_name="fn")
        assert len(construct.alarms) == 2
