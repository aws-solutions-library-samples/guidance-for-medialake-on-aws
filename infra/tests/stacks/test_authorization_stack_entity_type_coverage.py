"""Every Cedar entity type the authorizer can send is accounted for.

``avp_client._resolve_resource_entity_type`` maps the first path segment of a
request (the route noun) to a ``MediaLake::<Type>``. Nouns missing from
``_RESOURCE_ENTITY_TYPES`` fall back to a PascalCased type (``templates`` ->
``MediaLake::Templates``) that the policy store schema built by
``authorization_stack.py`` does not declare.

Declaring those types (and which actions apply to them) is a policy-store change
that needs a design decision and a deploy, so it is NOT done here. This test pins
the current state so it cannot grow silently:

1. every type in ``_RESOURCE_ENTITY_TYPES`` is declared in the schema;
2. the route nouns that fall back to an undeclared type are exactly
   ``KNOWN_UNDECLARED_NOUNS``. A new route noun fails (map it and declare its
   type, or add it here on purpose); a noun that gets mapped makes its entry stale.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from aws_cdk import App, Environment, assertions

from stacks.authorization_stack import AuthorizationStack, AuthorizationStackProps

_AUTHORIZER = Path(__file__).resolve().parents[3] / "backend" / "src" / "auth" / "custom_authorizer"

# shortcut: pinned gap, not a fix. Remove entries as each noun gets a declared type.
KNOWN_UNDECLARED_NOUNS = frozenset(
    {
        "activity", "agents", "auth", "collection-types", "config", "connectors",
        "dashboards", "downloads", "entities", "indexes", "integrations",
        "invitations", "me", "media", "models", "nodes", "notifications",
        "permissions", "platform", "prompts", "schemas", "search", "teams", "templates",
        "tenants", "uploads", "users", "webhooks",
    }
)  # fmt: skip


@pytest.fixture(autouse=True)
def _symlink_backend():
    """Override the conftest backend-symlink fixture; not needed here."""
    yield


@pytest.fixture(scope="module")
def declared_types() -> set[str]:
    stack = AuthorizationStack(
        App(),
        "TestAuthorizationStackTypeCoverage",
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
    (store,) = template.find_resources("AWS::VerifiedPermissions::PolicyStore").values()
    schema = json.loads(store["Properties"]["Schema"]["CedarJson"])["MediaLake"]
    return {f"MediaLake::{name}" for name in schema["entityTypes"]}


def _mapped_types() -> dict[str, str]:
    """Read ``_RESOURCE_ENTITY_TYPES`` without importing avp_client (boto3, caches)."""
    tree = ast.parse((_AUTHORIZER / "avp_client.py").read_text())
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "_RESOURCE_ENTITY_TYPES"
        ):
            return ast.literal_eval(node.value)
    raise AssertionError("_RESOURCE_ENTITY_TYPES not found in avp_client.py")


def _route_nouns() -> set[str]:
    spec = importlib.util.spec_from_file_location(
        "_route_permissions_cov", _AUTHORIZER / "route_permissions.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    nouns = {path.strip("/").split("/")[0] for _method, path in module.ROUTE_PERMISSIONS}
    nouns |= {spec_.resource_entity.lower() for spec_ in module.ROUTE_AUTH_SPECS.values()}
    return nouns


def test_every_mapped_type_is_declared_in_the_schema(declared_types):
    undeclared = {n: t for n, t in _mapped_types().items() if t not in declared_types}
    assert not undeclared, f"mapped to types the Cedar schema does not declare: {undeclared}"


def test_route_nouns_falling_back_to_an_undeclared_type_are_the_known_set():
    mapped = {noun.lower() for noun in _mapped_types()}
    unmapped = {noun for noun in _route_nouns() if noun not in mapped}
    new = sorted(unmapped - KNOWN_UNDECLARED_NOUNS)
    stale = sorted(KNOWN_UNDECLARED_NOUNS - unmapped)
    assert not new, (
        f"route nouns with no declared Cedar type: {new}. Map them in "
        "avp_client._RESOURCE_ENTITY_TYPES and declare the type in authorization_stack.py."
    )
    assert not stale, f"now mapped or gone, remove from KNOWN_UNDECLARED_NOUNS: {stale}"
