"""Guardrail: the ``pipeline-node`` service identity can actually reach the routes
``resolve-person-portrait`` calls.

A pipeline node calls internal APIs as the ``pipeline-node`` service caller, and
the custom authorizer resolves that identity against a ``SERVICE#pipeline-node``
registry item whose ``allowedActions`` are declared in ``infra/stacks/api_stack.py``.
Two independent tables therefore have to agree:

* ``route_permissions.py`` maps the route to a capability;
* ``api_stack.py`` grants that capability to the service identity.

**Why this needs a guardrail rather than a code review.** When they disagree the
request is denied AT THE EDGE, so the node's Lambda is never invoked and its log
group is empty. There is no stack trace, no handler log line, and the node's own
unit tests pass — they stub ``ctx.http`` and never meet the authorizer. The
symptom is a pipeline that reports a refused write with a 403 and no explanation
of which side refused it, which is expensive to diagnose from scratch every time.

The capabilities asserted here were already granted when the node was written —
this test did not have to add any — so its job is to stop a future narrowing of
the service identity from silently disabling the node.
"""

from __future__ import annotations

import ast
import importlib.util
import pathlib
import sys
from types import ModuleType

import pytest

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_API_STACK_PY = _REPO_ROOT / "infra" / "stacks" / "api_stack.py"
_ROUTE_PERMISSIONS_PY = (
    _REPO_ROOT / "backend" / "src" / "auth" / "custom_authorizer" / "route_permissions.py"
)

#: The routes ``resolve-person-portrait`` calls, in the order it calls them, and
#: why. Every one goes through ``ctx.http`` (SigV4, service identity), so every one
#: is subject to the service identity's ceiling.
_ROUTES_THE_NODE_CALLS = (
    ("GET", "entities/abc123", "read the entity to find its name and external ids"),
    ("GET", "entities/abc123/key-art", "check whether the slot is already filled"),
    ("PUT", "entities/abc123/key-art/poster", "store the portrait"),
)


def _load_route_permissions() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "portrait_guard_route_permissions", _ROUTE_PERMISSIONS_PY
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _service_allowed_actions(service: str) -> set[str]:
    """``allowedActions`` for one service identity, parsed from ``api_stack.py``.

    Parsed as Python via :mod:`ast` rather than by slicing source text: the block's
    comments contain ``]`` characters, and a text slice ends early and reports a
    capability missing while it sits in the list.
    """
    tree = ast.parse(_API_STACK_PY.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=False):
            if isinstance(key, ast.Constant) and key.value == service:
                assert isinstance(value, ast.List), (
                    f"{service!r} in api_stack.py is not a list literal any more; "
                    "this guardrail needs updating to match its new shape."
                )
                return {
                    element.value
                    for element in value.elts
                    if isinstance(element, ast.Constant) and isinstance(element.value, str)
                }
    raise AssertionError(f"{service!r} service identity block not found in {_API_STACK_PY}")


@pytest.fixture(scope="module")
def granted() -> set[str]:
    return _service_allowed_actions("pipeline-node")


def test_the_service_identity_block_was_actually_parsed(granted):
    """Guard the parse, so the assertions below cannot pass vacuously."""
    assert len(granted) >= 10, f"only parsed {len(granted)} actions — did the block move?"
    assert "assets:create" in granted, "anchor missing; the parse is wrong"


@pytest.mark.parametrize(("method", "path", "why"), _ROUTES_THE_NODE_CALLS)
def test_every_route_the_node_calls_resolves_to_a_capability(method, path, why):
    """No route may resolve to NOT_FOUND, which is a fail-closed 403 for everyone."""
    module = _load_route_permissions()
    capability = module.get_required_permission(method, path)
    assert capability, f"{method} {path} ({why}) resolves to no capability"
    assert capability != "NOT_FOUND", f"{method} {path} ({why}) is unroutable"


@pytest.mark.parametrize(("method", "path", "why"), _ROUTES_THE_NODE_CALLS)
def test_the_service_identity_holds_what_each_route_demands(method, path, why, granted):
    module = _load_route_permissions()
    capability = module.get_required_permission(method, path)
    assert capability in granted, (
        f"{method} {path} demands {capability!r}, which the 'pipeline-node' service "
        f"identity does not hold — resolve-person-portrait would be denied at the "
        f"EDGE with an empty Lambda log group. Needed to {why}."
    )


def test_the_key_art_write_is_on_the_update_tier(granted):
    """The write sits on ``entities:update``, not on something broader.

    Asserted explicitly because the alternative — granting the service identity a
    key-art-specific or a wider capability — would be a quiet expansion of what
    every pipeline node can do, for one node's benefit.
    """
    module = _load_route_permissions()
    assert (
        module.get_required_permission("PUT", "entities/abc123/key-art/poster") == "entities:update"
    )
    assert "entities:update" in granted


def test_the_node_needs_no_platform_capability(granted):
    """The portrait write must not require anything on the platform plane.

    A node reaching for ``platform.*`` would mean it writes outside its tenant,
    which is the opposite of what a tenant-scoped portrait is.
    """
    module = _load_route_permissions()
    for method, path, _ in _ROUTES_THE_NODE_CALLS:
        capability = module.get_required_permission(method, path)
        assert not capability.startswith("platform."), (
            f"{method} {path} resolves to {capability!r}, a platform-plane capability"
        )
