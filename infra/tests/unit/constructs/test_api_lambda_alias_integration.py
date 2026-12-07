"""API Gateway invokes an API Lambda through its ``live`` alias when one exists.

Provisioned concurrency is configured on the ``live`` alias. An integration on the
unqualified function ARN invokes ``$LATEST``, which has no pre-warmed capacity, so the
provisioned concurrency would be billed and never used (as search-api's was on
a test deployment). These tests pin the integration target and the invoke permission.
"""

from __future__ import annotations

from aws_cdk import App, Environment, Stack, assertions
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_lambda as lambda_

from constructs import (
    ApiLambdaConstruct,
    ApiLambdaProps,
    PythonLambdaConstruct,
    PythonLambdaProps,
)

_ENV = Environment(account="123456789012", region="us-east-1")


def _template(provisioned: int | None) -> dict:
    stack = Stack(App(), "Api", env=_ENV)
    api = apigw.RestApi(stack, "Rest")
    fn = PythonLambdaConstruct(
        stack,
        "Fn",
        props=PythonLambdaProps(
            function_name="widgets-api",
            code=lambda_.Code.from_inline("# stub"),
            environment="dev",
            metrics_namespace="MediaLake",
            resource_prefix="ml",
            provisioned_concurrent_executions=provisioned,
        ),
    )
    ApiLambdaConstruct(
        stack,
        "Widgets",
        props=ApiLambdaProps(
            resource_path="widgets",
            rest_api=api,
            authorizer_id="auth123",
            environment="dev",
            metrics_namespace="MediaLake",
            resource_prefix="ml",
        ),
        lambda_construct=fn,
    )
    return assertions.Template.from_stack(stack).to_json()


def _of_type(template: dict, cfn_type: str) -> dict:
    return {k: v for k, v in template["Resources"].items() if v["Type"] == cfn_type}


def _logical_id(template: dict, cfn_type: str) -> str:
    (logical_id,) = _of_type(template, cfn_type)
    return logical_id


def _integration_uris(template: dict) -> list[str]:
    """Every method integration URI, rendered as text for a reference search."""
    return [
        str(m["Properties"]["Integration"]["Uri"])
        for m in _of_type(template, "AWS::ApiGateway::Method").values()
        if m["Properties"].get("Integration", {}).get("Type") == "AWS_PROXY"
    ]


def test_integration_targets_the_live_alias_when_provisioned() -> None:
    template = _template(provisioned=2)
    alias_id = _logical_id(template, "AWS::Lambda::Alias")
    uris = _integration_uris(template)

    assert len(uris) == 10  # five methods on the root, five on {proxy+}
    assert all(alias_id in uri for uri in uris), uris

    # API Gateway is granted invoke on the alias, the target it actually calls.
    perms = _of_type(template, "AWS::Lambda::Permission").values()
    apigw_perms = [p for p in perms if p["Properties"]["Principal"] == "apigateway.amazonaws.com"]
    assert apigw_perms
    assert all(alias_id in str(p["Properties"]["FunctionName"]) for p in apigw_perms)


def test_integration_targets_the_function_without_provisioned_concurrency() -> None:
    template = _template(provisioned=None)
    assert not _of_type(template, "AWS::Lambda::Alias")
    function_id = _logical_id(template, "AWS::Lambda::Function")
    uris = _integration_uris(template)

    assert len(uris) == 10
    assert all(function_id in uri for uri in uris), uris
