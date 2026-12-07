"""The last-admin rule's reads are wired for every API that can remove admin.

Tenants (role change, suspend, remove), Teams (leave or delete a team) and
Permissions (unassign, archive, edit a set) each build the shared tenant-admin
directory from ``USERS_TABLE_NAME``, ``PERMISSIONS_TABLE_NAME`` and
``TEAMS_TABLE_NAME``. Without one of them the directory is not built and the
rule cannot count admin held through a team or a direct grant. The cross-domain
grants are read-only.
"""

import os
import sys

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from stacks.core_stack import CoreStack, CoreStackProps  # noqa: E402
from stacks.permissions_service_stack import (  # noqa: E402
    PermissionsServiceStack,
    PermissionsServiceStackProps,
)
from stacks.teams_service_stack import TeamsServiceStack, TeamsServiceStackProps  # noqa: E402
from stacks.tenants_service_stack import TenantsServiceStack, TenantsServiceStackProps  # noqa: E402

ENV = Environment(account="123456789012", region="us-east-1")
WRITES = {
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
    "dynamodb:BatchWriteItem",
}


@pytest.fixture(autouse=True)
def _backend_symlink():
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


def _tenants():
    app = App()
    CoreStack(
        app, "Core-dev", props=CoreStackProps(environment="dev", resource_prefix="ml2"), env=ENV
    )
    return TenantsServiceStack(
        app,
        "Tenants-dev",
        props=TenantsServiceStackProps(
            environment="dev", resource_prefix="ml2", event_bus_name="b"
        ),
        env=ENV,
    )


def _teams():
    app = App()
    CoreStack(
        app, "Core-dev", props=CoreStackProps(environment="dev", resource_prefix="ml2"), env=ENV
    )
    return TeamsServiceStack(
        app,
        "Teams-dev",
        props=TeamsServiceStackProps(environment="dev", resource_prefix="ml2", event_bus_name="b"),
        env=ENV,
    )


def _permissions():
    return PermissionsServiceStack(
        App(),
        "Permissions-dev",
        props=PermissionsServiceStackProps(
            environment="dev", resource_prefix="ml2", event_bus_name="b"
        ),
        env=ENV,
    )


def _api_function(template: Template, marker_env: str) -> tuple[str, dict]:
    for logical_id, resource in template.find_resources("AWS::Lambda::Function").items():
        props = resource["Properties"]
        variables = props.get("Environment", {}).get("Variables", {})
        if marker_env in variables and "api" in str(props.get("Handler", "")) + logical_id.lower():
            return logical_id, variables
    for logical_id, resource in template.find_resources("AWS::Lambda::Function").items():
        variables = resource["Properties"].get("Environment", {}).get("Variables", {})
        if marker_env in variables:
            return logical_id, variables
    raise AssertionError(marker_env)


def _role_statements(template: Template, function_id: str) -> list[dict]:
    role = template.find_resources("AWS::Lambda::Function")[function_id]["Properties"]["Role"]
    role_ref = {"Ref": role["Fn::GetAtt"][0]}
    return [
        stmt
        for policy in template.find_resources("AWS::IAM::Policy").values()
        if role_ref in policy["Properties"].get("Roles", [])
        for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
    ]


def _actions(stmt: dict) -> set[str]:
    a = stmt["Action"]
    return {a} if isinstance(a, str) else set(a)


@pytest.mark.parametrize(
    ("build", "marker", "own"),
    [
        (_tenants, "TENANTS_TABLE_NAME", "users"),
        (_teams, "TEAMS_TABLE_NAME", "teams"),
        (_permissions, "PLATFORM_API_BASE_URL", "permissions"),
    ],
    ids=["tenants", "teams", "permissions"],
)
def test_the_api_can_read_all_three_tables(build, marker, own):
    template = Template.from_stack(build())
    function_id, variables = _api_function(template, marker)
    statements = _role_statements(template, function_id)
    for key in ("USERS_TABLE_NAME", "PERMISSIONS_TABLE_NAME", "TEAMS_TABLE_NAME"):
        assert variables.get(key), f"{key} missing"
    for key, table in (
        ("USERS_TABLE_NAME", "users"),
        ("PERMISSIONS_TABLE_NAME", "permissions"),
        ("TEAMS_TABLE_NAME", "teams"),
    ):
        name = variables[key]
        if not isinstance(name, str):
            continue  # a token (own table): granted through grant_read_write_data
        grants = [s for s in statements if f"table/{name}" in str(s["Resource"])]
        assert any("dynamodb:Query" in _actions(s) for s in grants), f"no Query on {key}"
        if table != own:
            # Another domain's table: read-only.
            assert not any(_actions(s) & WRITES for s in grants), f"writes on {key}"
