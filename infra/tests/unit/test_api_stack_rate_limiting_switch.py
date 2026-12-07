"""The per-environment rate-limiting switch (``api.rate_limiting_enabled``).

Metering is a capacity backstop against runaway callers rather than part of the
security boundary, so it is **off by default** and opted into per environment
once expected traffic is understood.

What these tests pin is that the switch is real at BOTH layers: while off the
authorizer has no counter-table name AND no write grant, so it cannot write
counters even if the handler were changed to try. They also pin that the counter
table itself is unconditional, so flipping the switch never creates or destroys a
resource, and that the switch variable is always emitted explicitly.

"""

import json

import pytest
from aws_cdk import App, Environment, assertions

from stacks.api_stack import ApiStack, ApiStackProps

TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"


def _template(*, rate_limiting_enabled: bool) -> assertions.Template:
    app = App()
    stack = ApiStack(
        app,
        "TestApiStackRateLimit",
        props=ApiStackProps(
            environment=TEST_ENVIRONMENT,
            resource_prefix=TEST_RESOURCE_PREFIX,
            deploy_api=True,
            use_custom_authorizer=True,
            rate_limiting_enabled=rate_limiting_enabled,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _authorizer_env(template: assertions.Template) -> dict:
    """Environment of the one Lambda carrying the authorizer's own variables."""
    for fn in template.find_resources("AWS::Lambda::Function").values():
        env = fn.get("Properties", {}).get("Environment", {}).get("Variables", {})
        if "API_KEY_HMAC_SECRET_ARN" in env:
            return env
    raise AssertionError("authorizer Lambda not found in template")


def _rate_table_statements(template: assertions.Template) -> list[dict]:
    return [
        statement
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        if "RateLimitTable" in json.dumps(statement.get("Resource", ""))
    ]


class TestEnabled:
    @pytest.fixture(scope="class")
    def template(self):
        return _template(rate_limiting_enabled=True)

    def test_the_counter_table_name_is_wired(self, template):
        env = _authorizer_env(template)
        assert env["RATE_LIMITING_ENABLED"] == "true"
        assert "RATE_LIMIT_TABLE_NAME" in env

    def test_the_authorizer_may_only_increment_counters(self, template):
        statements = _rate_table_statements(template)
        assert statements, "expected a scoped grant on the rate-limit table"
        for statement in statements:
            action = statement["Action"]
            actions = {action} if isinstance(action, str) else set(action)
            assert actions == {"dynamodb:UpdateItem"}


class TestDisabled:
    @pytest.fixture(scope="class")
    def template(self):
        return _template(rate_limiting_enabled=False)

    def test_the_switch_is_stated_explicitly(self, template):
        """Distinguishable in the console from an accidentally missing table name."""
        assert _authorizer_env(template)["RATE_LIMITING_ENABLED"] == "false"

    def test_no_counter_table_name_is_wired(self, template):
        assert "RATE_LIMIT_TABLE_NAME" not in _authorizer_env(template)

    def test_the_write_grant_is_withdrawn(self, template):
        """IAM enforces the switch, not just the handler's own check."""
        assert _rate_table_statements(template) == []

    def test_other_authorizer_wiring_is_untouched(self, template):
        """Only metering stops: the authorizer still authenticates and authorizes."""
        env = _authorizer_env(template)
        for required in (
            "API_KEYS_TABLE_NAME",
            "API_KEY_HMAC_SECRET_ARN",
            "AUTH_TABLE_NAME",
            "COGNITO_USER_POOL_ID",
        ):
            assert required in env

    def test_authorizer_caching_stays_disabled(self, template):
        """Zero TTL is an invariant, independent of the metering switch."""
        for authorizer in template.find_resources("AWS::ApiGateway::Authorizer").values():
            assert authorizer["Properties"]["AuthorizerResultTtlInSeconds"] == 0


class TestTableLifecycleIsIndependentOfTheSwitch:
    def test_the_counter_table_exists_either_way(self):
        """Toggling the switch must not create or destroy a table."""
        for enabled in (True, False):
            template = _template(rate_limiting_enabled=enabled)
            tables = [
                name
                for name, resource in template.find_resources("AWS::DynamoDB::GlobalTable").items()
                if "RateLimitTable" in name
            ]
            assert tables, f"rate-limit table missing when enabled={enabled}"


class TestTheDefault:
    """Metering is opt-in: the stack default must match the config default."""

    def test_omitting_the_prop_leaves_metering_off(self):
        app = App()
        stack = ApiStack(
            app,
            "TestApiStackRateLimitDefault",
            props=ApiStackProps(
                environment=TEST_ENVIRONMENT,
                resource_prefix=TEST_RESOURCE_PREFIX,
                deploy_api=True,
                use_custom_authorizer=True,
            ),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        template = assertions.Template.from_stack(stack)
        assert _authorizer_env(template)["RATE_LIMITING_ENABLED"] == "false"
        assert "RATE_LIMIT_TABLE_NAME" not in _authorizer_env(template)
        assert _rate_table_statements(template) == []

    @pytest.mark.parametrize("enabled", [True, False])
    def test_the_switch_is_always_stated_explicitly(self, enabled):
        """The runtime treats an absent value as off; CDK must never leave it absent.

        Both defaults agree, so an omission would be harmless today — but pinning
        that the variable is always emitted keeps the runtime fallback from ever
        becoming the thing that decides behaviour in a deployed environment.
        """
        env = _authorizer_env(_template(rate_limiting_enabled=enabled))
        assert env["RATE_LIMITING_ENABLED"] == str(enabled).lower()
