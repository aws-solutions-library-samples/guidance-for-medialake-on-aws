"""AuthApiServiceStack: the public password-reset routes.

``POST /password-reset/request`` and ``/confirm`` are unauthenticated on purpose (the
caller cannot sign in). The test pins what makes that safe at the infra layer: only
those two methods are public, the Lambda gets the CloudFront origin secret it checks,
and its role can do nothing but read the pool's password policy and that secret.
"""

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.auth_api_service_stack import AuthApiServiceStack, AuthApiServiceStackProps


@pytest.fixture(scope="module")
def template() -> Template:
    stack = AuthApiServiceStack(
        App(),
        "AuthApi-dev",
        props=AuthApiServiceStackProps(
            environment="dev", resource_prefix="mlake", event_bus_name="mlake-dev-events"
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


def _reset_function(template: Template) -> dict:
    (fn,) = [
        res
        for res in template.find_resources("AWS::Lambda::Function").values()
        if "COGNITO_CLIENT_ID" in res["Properties"].get("Environment", {}).get("Variables", {})
    ]
    return fn


def _paths(template: Template) -> dict[str, str]:
    return {
        lid: res["Properties"]["PathPart"]
        for lid, res in template.find_resources("AWS::ApiGateway::Resource").items()
    }


def test_only_the_two_reset_routes_are_public(template):
    paths = _paths(template)
    public = [
        res["Properties"]
        for res in template.find_resources("AWS::ApiGateway::Method").values()
        if res["Properties"]["AuthorizationType"] == "NONE"
        and res["Properties"]["HttpMethod"] != "OPTIONS"
    ]
    assert sorted(paths[m["ResourceId"]["Ref"]] for m in public) == ["confirm", "request"]
    assert all(m["HttpMethod"] == "POST" for m in public)
    assert "password-reset" in paths.values()


def test_lambda_checks_the_cloudfront_origin_secret(template):
    env = _reset_function(template)["Properties"]["Environment"]["Variables"]
    assert {"X_ORIGIN_VERIFY_SECRET_ARN", "COGNITO_CLIENT_ID", "COGNITO_USER_POOL_ID"} <= set(env)


def test_public_api_opens_no_endpoint_door(template):
    env = _reset_function(template)["Properties"]["Environment"]["Variables"]
    assert "ORIGIN_VPC_ENDPOINT_ID" not in env


def test_private_api_names_its_endpoint_as_the_front_door():
    """``network.private_deployment``: no CloudFront adds the header; the execute-api endpoint
    the resource policy admits is the front door the handler accepts."""
    from constructs.core import private_access as pa

    pa.register_private_deployment(resource_prefix="mlakep", environment="dev", enabled=True)
    try:
        stack = AuthApiServiceStack(
            App(),
            "AuthApiPrivate-dev",
            props=AuthApiServiceStackProps(
                environment="dev", resource_prefix="mlakep", event_bus_name="mlakep-dev-events"
            ),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        env = _reset_function(Template.from_stack(stack))["Properties"]["Environment"]["Variables"]
    finally:
        pa._REGISTERED.pop(("mlakep", "dev"), None)
    assert "ORIGIN_VPC_ENDPOINT_ID" in env
    assert "X_ORIGIN_VERIFY_SECRET_ARN" in env


def test_role_reads_only_the_password_policy_and_the_origin_secret(template):
    role_ref = _reset_function(template)["Properties"]["Role"]["Fn::GetAtt"][0]
    actions: set[str] = set()
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if {"Ref": role_ref} not in policy["Properties"]["Roles"]:
            continue
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            listed = statement["Action"]
            actions |= {listed} if isinstance(listed, str) else set(listed)
    cognito = {a for a in actions if a.startswith("cognito-idp:")}
    assert cognito == {"cognito-idp:DescribeUserPool"}
    assert "secretsmanager:GetSecretValue" in actions
    assert not any(a.endswith("*") for a in actions)
