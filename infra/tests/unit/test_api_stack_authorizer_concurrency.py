"""The custom authorizer's concurrency comes from ``ApiStackProps``.

The authorizer is built directly rather than through ``LambdaFactory``, so ``app.py``
resolves its values from the ``authorizer`` category of
``infrastructure.lambda.provisioned_concurrency`` and ``reserved_concurrency`` and
passes them in. These tests pin that both props reach the template.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, assertions

from constants import ApiGateway
from stacks.api_stack import ApiStack, ApiStackProps


def _template(**props) -> assertions.Template:
    stack = ApiStack(
        App(),
        "TestApiStackAuthorizerConcurrency",
        props=ApiStackProps(
            environment="dev",
            resource_prefix="ml2",
            deploy_api=True,
            use_custom_authorizer=True,
            **props,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _authorizer(template: assertions.Template) -> dict:
    for fn in template.find_resources("AWS::Lambda::Function").values():
        variables = fn["Properties"].get("Environment", {}).get("Variables", {})
        if "API_KEY_HMAC_SECRET_ARN" in variables:
            return fn["Properties"]
    raise AssertionError("authorizer Lambda not found in template")


def _provisioned(template: assertions.Template) -> list[int]:
    return [
        alias["Properties"]["ProvisionedConcurrencyConfig"]["ProvisionedConcurrentExecutions"]
        for alias in template.find_resources("AWS::Lambda::Alias").values()
        if "ProvisionedConcurrencyConfig" in alias["Properties"]
    ]


@pytest.fixture(scope="module")
def default_template() -> assertions.Template:
    return _template()


def test_by_default_the_authorizer_is_warm(default_template):
    assert _provisioned(default_template) == [ApiGateway.AUTHORIZER_PROVISIONED_CONCURRENCY]


def test_by_default_the_authorizer_reserves_nothing(default_template):
    assert "ReservedConcurrentExecutions" not in _authorizer(default_template)


def test_a_reservation_reaches_the_authorizer():
    template = _template(authorizer_reserved_concurrency=20)
    assert _authorizer(template)["ReservedConcurrentExecutions"] == 20


def test_zero_provisioned_drops_the_warm_alias():
    template = _template(authorizer_provisioned_concurrency=0)
    assert _provisioned(template) == []


def test_the_warm_authorizer_alias_points_at_the_published_version_resource(default_template):
    # fn.current_version's id moved with unrelated constructs and failed upgrades of
    # an unchanged authorizer; the alias now serves a version published at deploy time.
    default_template.resource_count_is("AWS::Lambda::Version", 0)
    published = default_template.find_resources("Custom::LambdaPublishedVersion")
    (alias,) = [
        a
        for a in default_template.find_resources("AWS::Lambda::Alias").values()
        if "ProvisionedConcurrencyConfig" in a["Properties"]
    ]
    target = alias["Properties"]["FunctionVersion"]["Fn::GetAtt"]
    assert target[1] == "Version"
    assert target[0] in published


def test_the_authorizer_memoises_grants_for_at_most_60_seconds(default_template):
    """Errata B, revised by user ruling: an in-container grants memo of <= 60 s."""
    variables = _authorizer(default_template)["Environment"]["Variables"]
    assert variables["GRANTS_MEMO_TTL_SECONDS"] == "60"
    assert 0 < ApiGateway.AUTHORIZER_GRANTS_MEMO_TTL_SECONDS <= 60
