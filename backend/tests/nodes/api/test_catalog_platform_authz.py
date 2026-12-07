"""Node catalog writes are PLATFORM-plane and must not accept a tenant admin.

``RequestContext.is_admin`` is a summary of the tenant ``*:*`` wildcard. The
platform carve-out in ``permission_granted`` denies that wildcard any
``platform.*`` permission, so the four catalog mutation routes must gate on
``platform.nodes:manage`` (like the preset publish routes) rather than on
``is_admin``. Before this fix every tenant super-admin could create, mutate and
delete cross-tenant node definitions.

Each case asserts the 403 is returned BEFORE any repository / search / event
call, so a denied caller leaves no side effects.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from shared_utilities.request_context import RequestContext

_BODY = {
    "node_id": "image-resize",
    "version": "1.0.0",
    "category": "data_transformation",
    "title": "Image Resize",
    "execution_pattern": "lambda",
    "parameters": [],
}


def _event(method: str, path: str, body: dict | None = None, path_params: dict | None = None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": path_params,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
        "requestContext": {"requestId": "req-1"},
        "isBase64Encoded": False,
    }


def _tenant_super_admin() -> RequestContext:
    return RequestContext(
        is_admin=True, tenant_id="t-123", user_id="u-tenant-admin", permissions=["*:*"]
    )


def _platform_node_manager(scope: str) -> RequestContext:
    return RequestContext(
        is_admin=False, tenant_id="t-123", user_id="u-platform", permissions=[scope]
    )


_ROUTES = [
    ("create_node", "POST", "/nodes", _BODY, None),
    ("update_node", "PATCH", "/nodes/image-resize", {"title": "x"}, {"node_id": "image-resize"}),
    (
        "create_node_version",
        "POST",
        "/nodes/image-resize/versions",
        {"version": "1.1.0", "parameters": []},
        {"node_id": "image-resize"},
    ),
    ("delete_node", "DELETE", "/nodes/image-resize", None, {"node_id": "image-resize"}),
]


@pytest.mark.parametrize(("module", "method", "path", "body", "path_params"), _ROUTES)
def test_tenant_super_admin_is_denied_catalog_writes(module, method, path, body, path_params):
    import importlib

    mod = importlib.import_module(f"nodes.api.routes.{module}")
    repo = MagicMock()
    gateway = MagicMock()
    with (
        patch.object(mod, "get_current_context", return_value=_tenant_super_admin()),
        patch.object(mod, "_repo", repo),
        patch.object(mod, "_gateway", gateway),
    ):
        resp = mod.app.resolve(_event(method, path, body, path_params), None)

    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["error"]["code"] == "NODE_009_ADMIN_REQUIRED"
    assert not repo.method_calls
    assert not gateway.method_calls


@pytest.mark.parametrize("scope", ["platform.nodes:manage", "platform.nodes:*", "platform.*:*"])
def test_platform_scope_passes_the_gate(scope):
    """The explicit platform grant (or a platform-prefixed wildcard) is what
    authorises a catalog write — not ``is_admin``. The call reaches the repo."""
    import nodes.api.routes.delete_node as mod

    repo = MagicMock()
    repo.get_node.return_value = None  # → 404 after the authz gate
    with (
        patch.object(mod, "get_current_context", return_value=_platform_node_manager(scope)),
        patch.object(mod, "_repo", repo),
    ):
        resp = mod.app.resolve(
            _event("DELETE", "/nodes/image-resize", None, {"node_id": "image-resize"}), None
        )

    assert resp["statusCode"] == 404, resp["body"]
    repo.get_node.assert_called_once()
