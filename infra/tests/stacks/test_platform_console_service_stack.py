"""CDK assertions for the Platform Console stack, focused on the inbox additions.

This stack had no tests, and the change that added the failed-message inbox to it is
the one part worth not getting wrong quietly: it widens a role that was deliberately
provisioned read-only, and it grants the ability to put messages onto live queues.

So these assertions are about the permissions and the packaging, not the console
routes that were already there.

"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk.assertions import Template

from constants import LambdaLayers, PlatformObservability
from stacks.platform_console_service_stack import (
    PlatformConsoleServiceStack,
    PlatformConsoleServiceStackProps,
)

PREFIX = "ml2"
ENV = "dev"
ACCOUNT = "123456789012"
REGION = "us-east-1"


def _create_stack() -> Stack:
    app = App()
    return PlatformConsoleServiceStack(
        app,
        "TestPlatformConsole",
        props=PlatformConsoleServiceStackProps(
            environment=ENV,
            resource_prefix=PREFIX,
            event_bus_name=f"{PREFIX}-{ENV}-events",
            removal_policy=RemovalPolicy.DESTROY,
        ),
        env=Environment(account=ACCOUNT, region=REGION),
    )


@pytest.fixture(scope="module")
def template() -> Template:
    return Template.from_stack(_create_stack())


def _api_function(template: Template) -> dict:
    functions = template.find_resources("AWS::Lambda::Function")
    assert functions, "expected the platform console API function"
    # One Lambda in this stack, plus whatever the API-deployment custom resource
    # brings; the console function is the one carrying the console env vars.
    matches = [
        body["Properties"]
        for body in functions.values()
        if "OPENSEARCH_ENDPOINT"
        in (body["Properties"].get("Environment") or {}).get("Variables", {})
    ]
    assert len(matches) == 1, f"expected exactly one console function, got {len(matches)}"
    return matches[0]


def _statements(template: Template) -> list[dict]:
    statements: list[dict] = []
    for body in template.find_resources("AWS::IAM::Policy").values():
        statements.extend(body["Properties"]["PolicyDocument"]["Statement"])
    return statements


class TestInboxWiring:
    def test_the_function_knows_which_store_to_read(self, template):
        variables = _api_function(template)["Environment"]["Variables"]
        assert variables["DLQ_EVENTS_TABLE"] == (
            f"{PREFIX}-{ENV}-{PlatformObservability.DLQ_EVENTS_TABLE}"
        )

    def test_the_domain_layer_is_attached(self, template):
        """The inbox imports ``domain.inbox`` and ``infra.dlq_events_repository``,
        which only exist at ``/opt/python`` — this stack previously attached no domain
        layer at all, so without it the function fails at import time."""
        assert _api_function(template).get("Layers")


class TestReplayPermissions:
    def test_it_can_send_to_this_deployments_queues(self, template):
        """Replay targets a queue recorded on the item, learned at request time — so
        there is no synth-time set of queues to enumerate and the grant is a
        prefix-scoped wildcard."""
        replay = [
            statement
            for statement in _statements(template)
            if statement.get("Sid") == "ReplayToManagedQueues"
        ]
        assert len(replay) == 1
        assert "sqs:SendMessage" in replay[0]["Action"]

    def test_the_queue_wildcard_is_scoped_to_this_deployment(self, template):
        """A bare ``*`` would let the inbox put messages onto any queue in the
        account — including ones belonging to something else entirely."""
        replay = next(
            statement
            for statement in _statements(template)
            if statement.get("Sid") == "ReplayToManagedQueues"
        )
        assert replay["Resource"] == (f"arn:aws:sqs:{REGION}:{ACCOUNT}:{PREFIX}-{ENV}-*")

    def test_it_cannot_receive_or_delete_from_queues(self, template):
        """Replay only ever sends. Consuming is the escalator's job, and granting it
        here would let the inbox silently drain a queue it is meant to observe."""
        replay = next(
            statement
            for statement in _statements(template)
            if statement.get("Sid") == "ReplayToManagedQueues"
        )
        actions = replay["Action"]
        assert "sqs:ReceiveMessage" not in actions
        assert "sqs:DeleteMessage" not in actions

    def test_it_can_transition_stored_items(self, template):
        """The inbox mutates the store — claim, release, resolve, discard — so read
        alone is not enough."""
        serialized = str(_statements(template))
        assert "dynamodb:UpdateItem" in serialized


class TestObservabilityReadConfiguration:
    """The health composer is configured entirely through the environment."""

    def test_the_domain_list_travels_as_configuration(self, template):
        """So the backend never holds a second copy of the domain list. A second copy
        would drift the first time a domain was added, and the symptom would be a
        service silently missing from the platform view."""
        variables = _api_function(template)["Environment"]["Variables"]
        domains = variables[PlatformObservability.ENV_DOMAINS].split(",")

        assert len(domains) == len(LambdaLayers.OBSERVABLE_DOMAIN_NAMES)
        assert "assets" in domains
        assert "platform_ops" in domains

    def test_a_domain_without_a_python_layer_is_still_observed(self, template):
        """The exact drift the list above exists to prevent, which had already happened.

        ``OBSERVABILITY_DOMAINS`` was derived from ``DOMAIN_LAYER_NAMES`` — Python
        layers — so the Node.js ``models`` domain was absent from the health page along
        with everything it owns, including its async-jobs dead-letter queue. It read as
        healthy because nothing reported on it, which is the failure the ``unknown``
        band exists to prevent.
        """
        variables = _api_function(template)["Environment"]["Variables"]
        domains = variables[PlatformObservability.ENV_DOMAINS].split(",")
        assert "models" in domains

    def test_the_domain_prefix_is_stripped(self, template):
        """These are domain names, not layer names — ``lambda_prefix`` builds
        ``{prefix}-{env}-lambda-{domain}`` from them, so a stray ``domain-`` would
        match no function and score every domain unknown."""
        variables = _api_function(template)["Environment"]["Variables"]
        domains = variables[PlatformObservability.ENV_DOMAINS].split(",")
        assert not any(name.startswith("domain-") for name in domains)

    def test_the_resource_prefix_is_supplied(self, template):
        """LambdaFactory injects ENVIRONMENT but not this, and the composer needs both
        to build the filter that ignores another deployment's queues."""
        variables = _api_function(template)["Environment"]["Variables"]
        assert variables[PlatformObservability.ENV_RESOURCE_PREFIX] == PREFIX

    def test_no_function_name_alias_list_is_shipped(self, template):
        """Attribution is by the ``medialake:domain`` tag now; a hand-kept list of
        name fragments was the thing that drifted."""
        variables = _api_function(template)["Environment"]["Variables"]
        assert "OBSERVABILITY_DOMAIN_FUNCTION_ALIASES" not in variables

    def test_build_plumbing_is_excluded_from_the_timeline(self, template):
        """Every function is tagged, including CodeBuild triggers; the composer must
        be told which tag value is not a service."""
        variables = _api_function(template)["Environment"]["Variables"]
        assert (
            variables["OBSERVABILITY_EXCLUDED_DOMAINS"] == PlatformObservability.DOMAIN_UNATTRIBUTED
        )

    def test_tag_discovery_is_permitted(self, template):
        """Function and alarm discovery use tag:GetResources, which the queue
        inventory already needed; a missing grant would silently fall back to the
        partial name search."""
        statements = [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        ]
        assert any(
            "tag:GetResources" in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
            for s in statements
        )

    def test_the_rest_api_name_matches_the_metric_dimension(self, template):
        """``AWS/ApiGateway`` keys on the REST API's name; anything else silently
        returns no datapoints."""
        variables = _api_function(template)["Environment"]["Variables"]
        assert variables[PlatformObservability.ENV_REST_API_NAME] == f"{PREFIX}-{ENV}-api"

    def test_the_self_test_knows_its_own_api_base_url(self, template):
        variables = _api_function(template)["Environment"]["Variables"]
        assert PlatformObservability.ENV_API_BASE_URL in variables


class TestObservabilityReadPermissions:
    """Every grant here is read-only, and everything that can be scoped is."""

    def _statement(self, template: Template, sid: str) -> dict:
        matches = [s for s in _statements(template) if s.get("Sid") == sid]
        assert len(matches) == 1, f"expected exactly one {sid} statement, got {len(matches)}"
        return matches[0]

    def test_it_can_read_metrics_and_alarm_history(self, template):
        statement = self._statement(template, "ReadPlatformMetrics")
        for action in (
            "cloudwatch:GetMetricData",
            "cloudwatch:DescribeAlarms",
            "cloudwatch:DescribeAlarmHistory",
        ):
            assert action in statement["Action"]

    def test_the_metric_grant_cannot_mutate_anything(self, template):
        """It is wildcarded on resource because GetMetricData has no resource-level
        permission in IAM, so the action list is the only thing bounding it."""
        statement = self._statement(template, "ReadPlatformMetrics")
        serialized = str(statement["Action"])
        assert "PutMetric" not in serialized
        assert "DeleteAlarms" not in serialized
        assert "SetAlarmState" not in serialized

    def test_it_can_discover_managed_queues_by_tag(self, template):
        statement = self._statement(template, "DiscoverManagedQueues")
        assert statement["Action"] == "tag:GetResources"

    def test_queue_reads_are_scoped_to_this_deployment(self, template):
        # The ARN is an Fn::Join because the partition is a Ref (so this also works
        # in the GovCloud and China partitions), hence the substring assertion.
        statement = self._statement(template, "ReadManagedQueueDepths")
        assert f":sqs:{REGION}:{ACCOUNT}:{PREFIX}-{ENV}-*" in str(statement["Resource"])
        assert statement["Resource"] != "*"

    def test_queue_reads_cannot_send_or_consume(self, template):
        """Depth reads are observation. Sending lives in ReplayToManagedQueues, and
        consuming belongs to the escalator alone."""
        actions = str(self._statement(template, "ReadManagedQueueDepths")["Action"])
        assert "sqs:SendMessage" not in actions
        assert "sqs:ReceiveMessage" not in actions
        assert "sqs:DeleteMessage" not in actions

    def test_deployment_history_is_scoped_to_this_deployments_stacks(self, template):
        """Stack events name every resource in a template, so an account-wide grant
        would expose another deployment's topology."""
        statement = self._statement(template, "ReadDeploymentHistory")
        assert statement["Action"] == "cloudformation:DescribeStackEvents"
        assert f"stack/{PREFIX}-{ENV}-*" in str(statement["Resource"])

    def test_stack_discovery_is_separated_from_the_scoped_read(self, template):
        """ListStacks cannot be resource-scoped — it is the call that discovers which
        stacks exist — so it is its own statement rather than dragging
        DescribeStackEvents to ``*``."""
        statement = self._statement(template, "ListDeploymentStacks")
        assert statement["Action"] == "cloudformation:ListStacks"
        assert statement["Resource"] == "*"

    def test_it_cannot_change_infrastructure(self, template):
        serialized = str(_statements(template))
        for forbidden in (
            "cloudformation:UpdateStack",
            "cloudformation:DeleteStack",
            "cloudformation:CreateStack",
        ):
            assert forbidden not in serialized

    def test_the_self_test_grant_is_scoped_to_health_paths_only(self, template):
        """Otherwise this role becomes a signed proxy for the whole API — every
        tenant's data included — by changing one path string in the self-test."""
        statement = self._statement(template, "InvokeDomainSelfTests")
        assert statement["Action"] == "execute-api:Invoke"
        resource = str(statement["Resource"])
        assert "/GET/*/health" in resource
        # The method is pinned too: a POST or DELETE to a health path is not a
        # self-test, and this grant must not become a way to reach one.
        assert "/POST/" not in resource


class TestPostDeployCheckRole:
    def test_it_is_tagged_as_the_observability_service_for_the_check_tenant(self, template):
        roles = [
            body["Properties"]
            for body in template.find_resources("AWS::IAM::Role").values()
            if body["Properties"].get("RoleName") == f"{PREFIX}-{ENV}-post-deploy-check"
        ]
        assert len(roles) == 1
        tags = {t["Key"]: t["Value"] for t in roles[0]["Tags"]}
        assert tags["MediaLakeServiceCaller"] == "platform-observability"
        assert tags["TenantId"] == "deploy-health-check"
