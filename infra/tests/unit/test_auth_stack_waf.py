"""The Cognito user pool gets a REGIONAL WAF WebACL (rate limit + IP reputation).

Synthesizes the real AuthStack, like test_auth_stack_invite_only.py.
"""

import json
import os
import sys

import aws_cdk as cdk
import pytest
from aws_cdk import assertions

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from stacks.auth_stack import AuthStack, AuthStackProps


@pytest.fixture(autouse=True)
def _backend_symlink():
    """Make 'backend/src/...' Lambda asset paths resolve from infra/ (see sibling tests)."""
    symlink_path = os.path.join(os.getcwd(), "backend")
    created = False
    if not os.path.exists(symlink_path):
        os.makedirs(symlink_path, exist_ok=True)
        src = os.path.join(symlink_path, "src")
        if not os.path.exists(src):
            os.symlink(os.path.join("..", "..", "backend", "src"), src)
            created = True
    yield
    if created:
        src = os.path.join(symlink_path, "src")
        if os.path.islink(src):
            os.unlink(src)
        if os.path.isdir(symlink_path) and not os.listdir(symlink_path):
            os.rmdir(symlink_path)


def _template(**props) -> assertions.Template:
    stack = AuthStack(
        cdk.App(),
        "TestAuthWaf",
        props=AuthStackProps(environment="dev", resource_prefix="ml2", **props),
        env=cdk.Environment(account="123456789012", region="eu-west-1"),
    )
    return assertions.Template.from_stack(stack)


def test_user_pool_acl_associated():
    template = _template(waf_rate_limit_per_5min=1500)
    template.has_resource_properties(
        "AWS::WAFv2::WebACL", {"Scope": "REGIONAL", "Name": "ml2-dev-cognito-waf"}
    )
    template.resource_count_is("AWS::WAFv2::WebACLAssociation", 1)
    acl = next(iter(template.find_resources("AWS::WAFv2::WebACL").values()))["Properties"]
    names = {r["Name"]: r for r in acl["Rules"]}
    assert "AWSManagedRulesAmazonIpReputationList" in names
    assert names["CognitoRateLimit"]["Statement"]["RateBasedStatement"]["Limit"] == 1500
    # A general throttle answers like Cognito does, so the app says "too many attempts".
    assert names["CognitoRateLimit"]["Action"]["Block"]["CustomResponse"]["ResponseCode"] == 429
    template.has_resource_properties(
        "AWS::Logs::LogGroup", {"LogGroupName": "aws-waf-logs-ml2-dev-cognito"}
    )


def test_user_pool_acl_opt_out():
    template = _template(waf_enabled=False)
    template.resource_count_is("AWS::WAFv2::WebACL", 0)
    template.resource_count_is("AWS::WAFv2::WebACLAssociation", 0)


def test_password_operations_are_not_limited_per_ip_at_the_user_pool():
    """They reach Cognito from the API's Lambdas, so every user shares a few source IPs.

    Their per-client limit is the CloudFront ACL's PasswordResetRateLimit.
    """
    acl = next(iter(_template().find_resources("AWS::WAFv2::WebACL").values()))["Properties"]
    assert {r["Name"] for r in acl["Rules"]} == {
        "AWSManagedRulesAmazonIpReputationList",
        "CognitoRateLimit",
    }


def test_throttle_answers_with_a_cognito_error():
    acl = next(iter(_template().find_resources("AWS::WAFv2::WebACL").values()))["Properties"]
    rule = next(r for r in acl["Rules"] if r["Name"] == "CognitoRateLimit")
    response = rule["Action"]["Block"]["CustomResponse"]
    # The user-pools API passes a custom status through only in 400-499.
    assert response["ResponseCode"] == 429
    body = acl["CustomResponseBodies"][response["CustomResponseBodyKey"]]
    assert body["ContentType"] == "APPLICATION_JSON"
    assert json.loads(body["Content"])["__type"] == "TooManyRequestsException"
