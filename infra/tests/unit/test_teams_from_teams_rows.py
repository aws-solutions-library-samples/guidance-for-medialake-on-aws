"""Teams reach the token from Teams' rows, not Cognito groups (step B2).

Pre-token reads the per-member teams row from the Teams table, so it needs the
table name and BatchGetItem on that table. The Teams API reads the tenant
membership store before adding someone to a team, so it needs the Users table
name and GetItem on it. Synthesizes the real stacks.
"""

import os
import sys

import aws_cdk as cdk
import pytest
from aws_cdk import assertions

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from stacks.auth_stack import AuthStack, AuthStackProps  # noqa: E402
from stacks.core_stack import CoreStack, CoreStackProps  # noqa: E402
from stacks.teams_service_stack import TeamsServiceStack, TeamsServiceStackProps  # noqa: E402

ENV = cdk.Environment(account="123456789012", region="us-east-1")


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


def _function(template: assertions.Template, env_key: str) -> dict:
    for resource in template.find_resources("AWS::Lambda::Function").values():
        variables = resource["Properties"].get("Environment", {}).get("Variables", {})
        if env_key in variables:
            return resource
    raise AssertionError(f"no function with {env_key}")


def _statements(template: assertions.Template) -> list[dict]:
    out = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        out.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return out


def _actions(statement: dict) -> set[str]:
    actions = statement["Action"]
    return {actions} if isinstance(actions, str) else set(actions)


def _resources(statement: dict) -> str:
    return str(statement["Resource"])


def test_pre_token_reads_the_teams_table():
    template = assertions.Template.from_stack(
        AuthStack(
            cdk.App(),
            "TestAuthTeams",
            props=AuthStackProps(environment="dev", resource_prefix="ml2"),
            env=ENV,
        )
    )
    fn = _function(template, "PERMISSIONS_TABLE_NAME")
    teams_table = fn["Properties"]["Environment"]["Variables"]["TEAMS_TABLE_NAME"]
    assert "teams" in teams_table
    assert any(
        "dynamodb:BatchGetItem" in _actions(s) and f"table/{teams_table}" in _resources(s)
        for s in _statements(template)
    )


def test_teams_api_reads_the_membership_store():
    app = cdk.App()
    CoreStack(
        app, "Core-dev", props=CoreStackProps(environment="dev", resource_prefix="ml2"), env=ENV
    )
    template = assertions.Template.from_stack(
        TeamsServiceStack(
            app,
            "Teams-dev",
            props=TeamsServiceStackProps(
                environment="dev", resource_prefix="ml2", event_bus_name="ml2-dev-events"
            ),
            env=ENV,
        )
    )
    fn = _function(template, "TEAMS_TABLE_NAME")
    users_table = fn["Properties"]["Environment"]["Variables"]["USERS_TABLE_NAME"]
    assert "users" in users_table
    grants = [s for s in _statements(template) if f"table/{users_table}" in _resources(s)]
    # Read-only: Teams never writes membership rows.
    assert grants and all(_actions(s) <= {"dynamodb:GetItem", "dynamodb:Query"} for s in grants)
