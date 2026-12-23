"""CDK tests for NotificationsApiServiceStack.

POST /notifications/send accepts a recipient only when they are an active member
of the caller's tenant, so the API Lambda must be able to read membership rows
from the Users table, and nothing more. It also expands teams, so it knows the platform API
and may invoke GET /teams/* on it, and no other route.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.notifications_api_service_stack import (
    NotificationsApiServiceStack,
    NotificationsApiServiceStackProps,
)


@pytest.fixture(scope="module")
def template() -> Template:
    app = App()
    stack = NotificationsApiServiceStack(
        app,
        "NotificationsApi-dev",
        props=NotificationsApiServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


def test_api_lambda_knows_the_users_table(template):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Environment": {
                "Variables": Match.object_like({"USERS_TABLE_NAME": "mlake-dev-users"}),
            }
        },
    )


def test_api_lambda_reads_membership_rows_only(template):
    users_arn = "arn:aws:dynamodb:us-east-1:123456789012:table/mlake-dev-users"
    statements = [
        statement
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        if users_arn in str(statement.get("Resource"))
    ]
    assert statements, "no statement grants access to the Users table"
    for statement in statements:
        assert statement["Action"] == ["dynamodb:GetItem", "dynamodb:BatchGetItem"], statement
        assert statement["Resource"] == users_arn, statement


def test_api_lambda_knows_the_platform_api_for_team_expansion(template):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Environment": {
                "Variables": Match.object_like({"PLATFORM_API_BASE_URL": Match.any_value()}),
            }
        },
    )


def test_api_lambda_may_invoke_only_the_teams_read_route(template):
    statements = [
        statement
        for policy in template.find_resources("AWS::IAM::Policy").values()
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        if "execute-api:Invoke" in str(statement.get("Action"))
    ]
    assert len(statements) == 1, statements
    assert statements[0]["Action"] == "execute-api:Invoke"
    assert statements[0]["Resource"] == "arn:aws:execute-api:us-east-1:123456789012:*/*/GET/teams/*"
