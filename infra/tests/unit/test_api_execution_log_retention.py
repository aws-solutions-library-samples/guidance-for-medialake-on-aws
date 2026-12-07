"""The stage's execution log group keeps 90 days.

API Gateway data trace writes bodies to ``API-Gateway-Execution-Logs_{restApiId}/v1``,
which API Gateway creates and which had no retention. A ``Custom::LogRetention``
gives it ``ApiGateway.EXECUTION_LOG_RETENTION_DAYS`` and removal policy destroy,
and its singleton role may delete that one group only.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, Stack, assertions

from constants import ApiGateway
from constructs.edge.rest_api import BaseApiGateway, BaseApiGatewayProps


@pytest.fixture(scope="module")
def template() -> assertions.Template:
    app = App()
    stack = Stack(app, "TestStack", env=Environment(account="123456789012", region="us-east-1"))
    BaseApiGateway(
        stack,
        "Api",
        BaseApiGatewayProps(
            resource_prefix="m2",
            app_name="medialake",
            environment="dev",
            enable_waf=False,
            deploy_api=True,
        ),
    )
    return assertions.Template.from_stack(stack)


def _rest_api_logical_id(template: assertions.Template) -> str:
    (logical_id,) = template.find_resources("AWS::ApiGateway::RestApi")
    return logical_id


def _join(value) -> list:
    return value["Fn::Join"][1]


def test_the_constant_is_90() -> None:
    assert ApiGateway.EXECUTION_LOG_RETENTION_DAYS == 90


def test_one_log_retention_on_the_execution_log_group(template: assertions.Template) -> None:
    retentions = template.find_resources("Custom::LogRetention")
    api_id = _rest_api_logical_id(template)
    matching = [
        r["Properties"]
        for r in retentions.values()
        if _join(r["Properties"]["LogGroupName"])
        == ["API-Gateway-Execution-Logs_", {"Ref": api_id}, "/v1"]
    ]
    assert len(matching) == 1
    props = matching[0]
    assert props["RetentionInDays"] == 90
    assert props["RemovalPolicy"] == "destroy"


def test_the_singleton_role_deletes_only_that_group(template: assertions.Template) -> None:
    api_id = _rest_api_logical_id(template)
    deletes = [
        s
        for p in template.find_resources("AWS::IAM::Policy").values()
        for s in p["Properties"]["PolicyDocument"]["Statement"]
        if "logs:DeleteLogGroup"
        in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
    ]
    assert len(deletes) == 1
    resource = deletes[0]["Resource"]
    parts = _join(resource)
    assert {"Ref": api_id} in parts
    assert parts[-1].endswith("/v1:*")
