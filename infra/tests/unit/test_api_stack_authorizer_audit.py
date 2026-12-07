"""CDK tests for the custom authorizer's audit-emission wiring.

The edge authorizer is the single, audited authorization decision
point. For it to emit authorization-decision audit events onto the shared
EventBridge bus it needs:

- ``EVENT_BUS_NAME`` in its Lambda environment, and
- an ``events:PutEvents`` grant scoped to that specific bus ARN (least privilege).

These tests build the ApiStack with the custom authorizer enabled and a bus name
wired, then assert both the env var and the scoped grant are present on the
authorizer's role.

"""

import pytest
from aws_cdk import App, Environment, assertions

from stacks.api_stack import ApiStack, ApiStackProps

TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"
TEST_BUS_NAME = "ml2-dev-events"


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


def _authorizer_stack(app, env, *, event_bus_name=TEST_BUS_NAME):
    return ApiStack(
        app,
        "TestApiStackAuthorizer",
        props=ApiStackProps(
            environment=TEST_ENVIRONMENT,
            resource_prefix=TEST_RESOURCE_PREFIX,
            deploy_api=True,
            use_custom_authorizer=True,
            event_bus_name=event_bus_name,
        ),
        env=env,
    )


class TestAuthorizerAuditWiring:
    """The custom authorizer SHALL be wired to emit audit events (AC #3)."""

    def test_authorizer_has_event_bus_name_env(self, app, env):
        stack = _authorizer_stack(app, env)
        template = assertions.Template.from_stack(stack)
        # The authorizer Lambda must carry EVENT_BUS_NAME in its environment.
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": assertions.Match.object_like({"EVENT_BUS_NAME": TEST_BUS_NAME})
                }
            },
        )

    def test_authorizer_has_scoped_put_events_grant(self, app, env):
        stack = _authorizer_stack(app, env)
        template = assertions.Template.from_stack(stack)
        # An IAM policy statement granting events:PutEvents scoped to the bus ARN
        # (least privilege — not "*"). The ARN is composed with the bus name.
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": "events:PutEvents",
                                    "Effect": "Allow",
                                    # Least privilege: scoped to the specific bus
                                    # ARN, not "*". Account/region are known at
                                    # synth so this resolves to a literal string.
                                    "Resource": assertions.Match.string_like_regexp(
                                        r"arn:aws:events:.*:event-bus/" + TEST_BUS_NAME + "$"
                                    ),
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_authorizer_has_kms_decrypt_grant_for_resource_attr_fetch(self, app, env):
        """Regression: the authorizer can decrypt the CMK-encrypted assets/pipelines
        tables it point-reads for the resource-attribute fetch.

        The assets + pipelines tables are encrypted with the shared core CMK, so
        ``dynamodb:GetItem`` alone is insufficient — without ``kms:Decrypt`` the
        fetch fails with AccessDeniedException, the resolver fails CLOSED, and
        every resource-scoped read (GET /assets/{id}, ...) is denied 403. This
        pins the decrypt grant so that regression cannot silently return.
        """
        stack = _authorizer_stack(app, env)
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": assertions.Match.array_with(["kms:Decrypt"]),
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_no_put_events_grant_without_bus(self, app, env):
        """When no bus name is wired, no PutEvents grant is added (degrades to
        log-only audit)."""
        stack = _authorizer_stack(app, env, event_bus_name=None)
        template = assertions.Template.from_stack(stack)
        # No IAM statement should grant events:PutEvents.
        policies = template.find_resources("AWS::IAM::Policy")
        for policy in policies.values():
            statements = policy["Properties"]["PolicyDocument"]["Statement"]
            actions = []
            for s in statements:
                act = s.get("Action")
                if isinstance(act, str):
                    actions.append(act)
                elif isinstance(act, list):
                    actions.extend(act)
            assert "events:PutEvents" not in actions


class TestAuthorizerMetadataGrantsWiring:
    """Schema Service B3.2 — the authorizer resolves the principal's effective
    ``metadata_grants`` with a scoped, uncached read of the permissions table.

    These tests pin the two wiring halves: the ``PERMISSIONS_TABLE_NAME`` env var
    and the least-privilege ``dynamodb:GetItem``/``Query`` grant scoped to the
    permissions table ARN (never "*", never the L4 cache table).
    """

    def test_authorizer_has_permissions_table_name_env(self, app, env):
        stack = _authorizer_stack(app, env)
        template = assertions.Template.from_stack(stack)
        # The authorizer Lambda must carry PERMISSIONS_TABLE_NAME so the
        # grants_resolver can read the principal's permission sets.
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": assertions.Match.object_like(
                        {"PERMISSIONS_TABLE_NAME": assertions.Match.any_value()}
                    )
                }
            },
        )

    def test_authorizer_has_scoped_permissions_table_read_grant(self, app, env):
        stack = _authorizer_stack(app, env)
        template = assertions.Template.from_stack(stack)
        # A least-privilege GetItem/Query grant scoped to the permissions table
        # ARN. The name is deterministic (<prefix>-dev-permissions), so the ARN
        # resolves to a literal ending in that table name.
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": ["dynamodb:GetItem", "dynamodb:Query"],
                                    "Effect": "Allow",
                                    "Resource": assertions.Match.string_like_regexp(
                                        r"arn:aws:dynamodb:.*:table/.*permissions$"
                                    ),
                                }
                            )
                        ]
                    )
                }
            },
        )
