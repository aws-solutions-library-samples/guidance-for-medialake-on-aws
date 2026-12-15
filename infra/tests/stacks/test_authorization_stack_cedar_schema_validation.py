"""Every synthesized Cedar policy must pass strict validation against the policy store schema.

Amazon Verified Permissions validates a static policy against the store's schema when the
policy is created, and a failure rolls the whole ``AuthorizationStack`` back. The
other Cedar tests only check policy text, so a policy that reads an optional attribute
without a ``has`` guard Cedar can follow (for example ``!(resource has x) || resource.x``)
passed them and failed only at deploy time. This test runs the same check offline with
``cedarpy``, the Rust Cedar engine's Python binding.
"""

import json

import pytest
from aws_cdk import App, Environment, assertions

from stacks.authorization_stack import AuthorizationStack, AuthorizationStackProps

cedarpy = pytest.importorskip("cedarpy")

_POLICY_TYPE = "AWS::VerifiedPermissions::Policy"
_STORE_TYPE = "AWS::VerifiedPermissions::PolicyStore"


@pytest.fixture(autouse=True)
def _symlink_backend():
    """Override the conftest backend-symlink fixture: not needed here."""
    yield


@pytest.fixture(scope="module")
def template() -> assertions.Template:
    stack = AuthorizationStack(
        App(),
        "TestAuthorizationStackSchemaValidation",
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


def _schema(template: assertions.Template) -> str:
    stores = template.find_resources(_STORE_TYPE)
    assert len(stores) == 1, "expected exactly one policy store"
    store = next(iter(stores.values()))
    return store["Properties"]["Schema"]["CedarJson"]


def _statements(template: assertions.Template) -> dict[str, str]:
    out = {}
    for logical_id, res in template.find_resources(_POLICY_TYPE).items():
        definition = res["Properties"]["Definition"]
        static = definition.get("Static")
        if static:
            out[logical_id] = static["Statement"]
    return out


def test_every_static_policy_validates_against_the_schema(template):
    schema = _schema(template)
    statements = _statements(template)
    assert statements, "no static policies synthesized"
    failures = {}
    for logical_id, statement in statements.items():
        result = cedarpy.validate_policies(statement, schema)
        if not result.validation_passed:
            failures[logical_id] = [str(e) for e in result.errors]
    assert not failures, json.dumps(failures, indent=2)


def test_an_unguarded_optional_attribute_read_is_caught(template):
    """The check itself must reject the shape that failed to deploy."""
    bad = """forbid(principal, action, resource is MediaLake::Collection)
when { !(resource has access_level) || resource.access_level == "none" };"""
    result = cedarpy.validate_policies(bad, _schema(template))
    assert not result.validation_passed
