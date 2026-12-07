"""The Cedar schema admits the TAMS store preview's ``create`` on ``Connector::"*"``.

Live-source the six ``media/tams/preview/...`` routes declare
``RouteAuthSpec("Connector", resource_param=None, cedar_action="create")``. Under STRICT
validation AVP rejects an action whose ``appliesTo`` lacks the resource type (a
fail-closed 403), so ``create`` must apply to ``MediaLake::Connector``. Adding the type
permits nothing by itself: ``TenantMemberGeneralAccessPolicy`` (same tenant) decides, and
it must still carve out only ``upload``, so per-connector upload grants stay enforced.
"""

from __future__ import annotations

import json
import re

import pytest
from aws_cdk import App, Environment, assertions

from stacks.authorization_stack import AuthorizationStack, AuthorizationStackProps


@pytest.fixture(autouse=True)
def _symlink_backend():
    """Override the conftest backend-symlink fixture — not needed here."""
    yield


@pytest.fixture(scope="module")
def template() -> assertions.Template:
    app = App()
    stack = AuthorizationStack(
        app,
        "TestAuthorizationStackPreview",
        props=AuthorizationStackProps(
            environment="dev",
            resource_prefix="ml2",
            cognito_user_pool_id="us-east-1_TESTPOOL",
            cognito_user_pool_client_id="test-client-id",
            enable_avp=True,
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return assertions.Template.from_stack(stack)


def _schema(template: assertions.Template) -> dict:
    (store,) = template.find_resources("AWS::VerifiedPermissions::PolicyStore").values()
    return json.loads(store["Properties"]["Schema"]["CedarJson"])["MediaLake"]


def _statements(template: assertions.Template) -> list[str]:
    policies = template.find_resources("AWS::VerifiedPermissions::Policy")
    return [p["Properties"]["Definition"]["Static"]["Statement"] for p in policies.values()]


def test_create_applies_to_connector(template):
    applies = _schema(template)["actions"]["create"]["appliesTo"]["resourceTypes"]
    assert "MediaLake::Connector" in applies
    # The types it applied to before are all still there.
    for entity in ("Asset", "Collection", "Pipeline", "Review", "EntityView"):
        assert f"MediaLake::{entity}" in applies


def test_the_in_tenant_permit_still_carves_out_only_upload(template):
    (statement,) = [
        s
        for s in _statements(template)
        if s.startswith("permit(principal, action, resource)")
        and "principal.tenant_id == resource.tenant_id" in s
        and "unless" in s
        and "platform_operator" not in s
    ]
    unless = re.search(r"unless\s*\{(?P<body>.*?)\}", statement, re.S)
    assert unless is not None
    assert unless.group("body").strip() == 'action == MediaLake::Action::"upload"'
