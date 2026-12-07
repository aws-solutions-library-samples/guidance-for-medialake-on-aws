"""CDK assertions for the DLQ escalator.

Three things about this function are load-bearing, and each is invisible in the
happy path:

1. **Its IAM is wildcarded across the deployment's queues.** That is unusual enough
   to be worth pinning, because the reason is non-obvious: the event source mappings
   are declared in ~20 other stacks where this function is only an ARN, so CDK's
   per-queue ``grantConsumeMessages`` cannot reach it.
2. **Its concurrency is capped.** A dead-letter storm is exactly when an unbounded
   consumer would starve the services that are already failing.
3. **Its ARN is published to SSM.** That parameter is the whole cross-stack contract;
   without it every service stack fails at deploy time, a long way from the cause.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk.assertions import Match, Template

from constants import PlatformObservability
from constructs.domain.dlq_escalator import DlqEscalator, DlqEscalatorProps

PREFIX = "ml2"
ENV = "dev"
ACCOUNT = "123456789012"
REGION = "us-east-1"


def _build() -> tuple[Template, DlqEscalator]:
    from aws_cdk import Environment

    app = App()
    stack = Stack(app, "TestStack", env=Environment(account=ACCOUNT, region=REGION))
    table = dynamodb.TableV2(
        stack,
        "DlqEvents",
        table_name=f"{PREFIX}-{ENV}-platform-dlq-events",
        partition_key=dynamodb.Attribute(name="PK", type=dynamodb.AttributeType.STRING),
        sort_key=dynamodb.Attribute(name="SK", type=dynamodb.AttributeType.STRING),
    )
    bus = events.EventBus(stack, "Bus", event_bus_name=f"{PREFIX}-{ENV}-events")

    escalator = DlqEscalator(
        stack,
        "DlqEscalator",
        props=DlqEscalatorProps(
            environment=ENV,
            resource_prefix=PREFIX,
            dlq_events_table=table,
            event_bus=bus,
        ),
    )
    return Template.from_stack(stack), escalator


@pytest.fixture(scope="module")
def built():
    return _build()


@pytest.fixture(scope="module")
def template(built) -> Template:
    return built[0]


def _function(template: Template) -> dict:
    functions = template.find_resources("AWS::Lambda::Function")
    escalators = [
        body["Properties"]
        for body in functions.values()
        if "dlq-escalator" in str(body["Properties"].get("FunctionName", ""))
    ]
    assert len(escalators) == 1, f"expected one escalator function, got {len(escalators)}"
    return escalators[0]


def _policy_statements(template: Template) -> list[dict]:
    statements: list[dict] = []
    for body in template.find_resources("AWS::IAM::Policy").values():
        statements.extend(body["Properties"]["PolicyDocument"]["Statement"])
    return statements


class TestFunction:
    def test_the_function_exists_with_a_deterministic_name(self, template):
        assert "dlq-escalator" in _function(template)["FunctionName"]

    def test_it_knows_which_table_to_write_to(self, template):
        variables = _function(template)["Environment"]["Variables"]
        assert "DLQ_EVENTS_TABLE" in variables

    def test_concurrency_is_capped(self, template):
        """A downstream outage can fill 27 queues at once. An unbounded escalator
        would scale out to consume the account's concurrency and starve the services
        already struggling — and nothing is waiting on a record of work that has
        already failed, so bounding it costs nothing."""
        assert _function(template)["ReservedConcurrentExecutions"] == 10

    def test_it_runs_on_the_background_profile_not_the_api_one(self, template):
        """The connectors redrive worker it replaces ran on the API profile: 256 MB
        and 35 seconds for a batch job."""
        properties = _function(template)
        assert properties["MemorySize"] >= 1024
        assert properties["Timeout"] >= 60


class TestPermissions:
    def test_it_can_write_the_failed_message_store(self, template):
        writes = [
            statement
            for statement in _policy_statements(template)
            if "dynamodb:PutItem" in str(statement.get("Action", ""))
            or "dynamodb:UpdateItem" in str(statement.get("Action", ""))
        ]
        assert writes

    def test_it_can_consume_every_managed_dead_letter_queue(self, template):
        """Wildcarded on purpose — see the module docstring. Pinned because a
        reviewer should have to justify narrowing or widening it deliberately."""
        consume = [
            statement
            for statement in _policy_statements(template)
            if statement.get("Sid") == "ConsumeManagedDeadLetterQueues"
        ]
        assert len(consume) == 1
        statement = consume[0]
        assert "sqs:ReceiveMessage" in statement["Action"]
        assert "sqs:DeleteMessage" in statement["Action"]

    def test_it_can_read_queue_tags(self, template):
        """Tags are how one function serving every queue knows which domain and
        replay target a record belongs to."""
        consume = next(
            statement
            for statement in _policy_statements(template)
            if statement.get("Sid") == "ConsumeManagedDeadLetterQueues"
        )
        assert "sqs:ListQueueTags" in consume["Action"]

    def test_it_cannot_call_get_queue_url(self, template):
        """Not an oversight. Queue URLs are derived from the ARN arithmetically, so
        there is no lookup to permit — and an unnecessary permission on a function
        that reads customer payloads is worth not having."""
        assert "sqs:GetQueueUrl" not in str(_policy_statements(template))

    def test_the_queue_wildcard_is_scoped_to_this_deployment(self, template):
        """A bare ``*`` would let it read queues belonging to anything else in the
        account."""
        consume = next(
            statement
            for statement in _policy_statements(template)
            if statement.get("Sid") == "ConsumeManagedDeadLetterQueues"
        )
        assert consume["Resource"] == f"arn:aws:sqs:{REGION}:{ACCOUNT}:{PREFIX}-{ENV}-*"

    def test_it_can_publish_the_escalated_event(self, template):
        puts = [
            statement
            for statement in _policy_statements(template)
            if "events:PutEvents" in str(statement.get("Action", ""))
        ]
        assert puts


class TestCrossStackContract:
    def test_the_arn_is_published_to_ssm(self, template):
        """The entire contract with ~20 service stacks. A missing parameter surfaces
        as a deploy failure in a different stack, which is a long way from here."""
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            Match.object_like(
                {"Name": PlatformObservability.SSMPaths.escalator_function_arn(PREFIX, ENV)}
            ),
        )

    def test_the_construct_exposes_the_arn_for_same_stack_queues(self, built):
        """DataPlaneStack's own Neptune queues take a direct reference rather than a
        needless round trip through SSM for a value it already holds."""
        _, escalator = built
        assert escalator.function_arn
        assert escalator.function is not None
