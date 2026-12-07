"""The Cedar schema declares what the authorizer asks it about for ``/entity-views``.

The custom authorizer maps the ``entity-views`` route noun to
``MediaLake::EntityView`` and derives the AVP action id from the capability
suffix (``entity-views:publish`` -> ``publish``). The policy store runs STRICT
validation, which rejects an undeclared ACTION, and ``_call_avp`` turns that
ClientError into a fail-closed DENY. So an entity-view capability in the route
table whose action is not declared against ``MediaLake::EntityView`` would 403
for every caller the day ``ENABLE_AVP_AUTHORIZATION`` is turned on — exactly
how the earlier hyphenated-noun defect surfaced on a real deployment.

This test synthesizes the stack and checks the schema against the route table,
so the gap is a one-second unit failure instead of a deploy-time outage.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from aws_cdk import App, Environment, assertions

from stacks.authorization_stack import AuthorizationStack, AuthorizationStackProps

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ROUTE_PERMISSIONS = (
    _REPO_ROOT / "backend" / "src" / "auth" / "custom_authorizer" / "route_permissions.py"
)

ENTITY_VIEW = "MediaLake::EntityView"


@pytest.fixture(autouse=True)
def _symlink_backend():
    """Override the conftest backend-symlink fixture — not needed here."""
    yield


@pytest.fixture(scope="module")
def schema() -> dict:
    app = App()
    stack = AuthorizationStack(
        app,
        "TestAuthorizationStackSchema",
        props=AuthorizationStackProps(
            environment="dev",
            resource_prefix="ml2",
            cognito_user_pool_id="us-east-1_TESTPOOL",
            cognito_user_pool_client_id="test-client-id",
            enable_avp=True,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    template = assertions.Template.from_stack(stack)
    stores = template.find_resources("AWS::VerifiedPermissions::PolicyStore")
    assert len(stores) == 1
    (store,) = stores.values()
    assert store["Properties"]["ValidationSettings"]["Mode"] == "STRICT"
    return json.loads(store["Properties"]["Schema"]["CedarJson"])["MediaLake"]


def _route_table() -> dict:
    """Load ROUTE_PERMISSIONS without dragging the authorizer package onto sys.path."""
    spec = importlib.util.spec_from_file_location("_route_permissions", _ROUTE_PERMISSIONS)
    module = importlib.util.module_from_spec(spec)
    saved = sys.modules.get(spec.name)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        if saved is None:
            sys.modules.pop(spec.name, None)
        else:
            sys.modules[spec.name] = saved
    return module.ROUTE_PERMISSIONS


def _actions_applying_to(schema: dict, entity_type: str) -> set[str]:
    return {
        name
        for name, body in schema["actions"].items()
        if entity_type in body.get("appliesTo", {}).get("resourceTypes", [])
    }


def test_entity_view_entity_type_is_declared(schema):
    assert "EntityView" in schema["entityTypes"]
    attrs = schema["entityTypes"]["EntityView"]["shape"]["attributes"]
    assert attrs["tenant_id"] == {"type": "String", "required": True}


@pytest.mark.parametrize("action", ["publish", "archive", "rollback"])
def test_lifecycle_action_is_declared_for_entity_view(schema, action):
    assert action in schema["actions"], f"{action} missing from the Cedar schema"
    assert ENTITY_VIEW in schema["actions"][action]["appliesTo"]["resourceTypes"]


def test_every_entity_views_route_capability_has_a_declared_action(schema):
    """The route table is the contract: every ``entity-views:<action>`` it maps
    must be an action the schema declares against MediaLake::EntityView."""
    routes = _route_table()
    route_actions = {
        cap.split(":", 1)[1]
        for cap in routes.values()
        if isinstance(cap, str) and cap.startswith("entity-views:")
    }
    assert route_actions, "route table no longer maps any entity-views capability"
    declared = _actions_applying_to(schema, ENTITY_VIEW)
    missing = sorted(route_actions - declared)
    assert not missing, (
        f"entity-views capabilities with no Cedar action for {ENTITY_VIEW}: {missing} "
        "— under STRICT validation the authorizer would fail closed on these."
    )
