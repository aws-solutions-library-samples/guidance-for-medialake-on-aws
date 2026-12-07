"""Permission-boundary + audit wiring tests.

 (route→permission enforcement), 8.3 (403 /
TEMPLATE-003 when the permission is absent), 8.4 (audit entries emitted for
publish, internal CRUD, and availability changes).
"""

from __future__ import annotations

import base64

import deps
import pytest
import rbac
from domain.models import Package

# (method, path, body) — each route requires a permission the Viewer lacks.
_PROTECTED = [
    ("POST", "/templates", {"name": "X", "domain": "prompt"}),
    ("PUT", "/templates/tmpl-1", {"description": "x"}),
    ("DELETE", "/templates/tmpl-1", None),
    ("POST", "/templates/tmpl-1/versions", {"version": "1.0.0"}),
    ("GET", "/templates/tmpl-1/versions", None),
    ("GET", "/templates", None),
    ("GET", "/templates/packages", None),
    ("GET", "/templates/packages/p1", None),
    (
        "PUT",
        "/templates/packages/p1/availability",
        {"tenant_availability": {"mode": "all_tenants"}},
    ),
    (
        "PUT",
        "/templates/resources/r1/availability",
        {"tenant_availability": {"mode": "all_tenants"}},
    ),
]


@pytest.mark.parametrize(("method", "path", "body"), _PROTECTED)
def test_viewer_without_permission_gets_403(invoke, claims, method, path, body) -> None:
    resp = invoke(method, path, claims=claims(permissions=""), body=body)
    assert resp["statusCode"] == 403
    assert resp["body"]["error"]["code"] == "TEMPLATE-003"


class TestAuditWiring:
    def test_create_emits_audit(self, invoke, templates_backend, claims, monkeypatch) -> None:
        recorded = []
        monkeypatch.setattr(rbac, "audit", lambda action, ctx, **f: recorded.append(action))
        invoke(
            "POST",
            "/templates",
            claims=claims(permissions="templates:create"),
            body={"name": "Audited", "domain": "prompt"},
        )
        assert "internal_template_created" in recorded

    def test_availability_change_emits_audit(
        self, invoke, templates_backend, search_stub, claims, monkeypatch
    ) -> None:
        deps.repo().put_package(Package(package_id="p1", name="Suite"))
        recorded = []
        monkeypatch.setattr(rbac, "audit", lambda action, ctx, **f: recorded.append(action))
        invoke(
            "PUT",
            "/templates/packages/p1/availability",
            claims=claims(permissions="templates:admin"),
            body={"tenant_availability": {"mode": "all_tenants"}},
        )
        assert "package_availability_updated" in recorded

    def test_publish_emits_audit(self, invoke, templates_backend, claims, monkeypatch) -> None:
        recorded = []
        monkeypatch.setattr(rbac, "audit", lambda action, ctx, **f: recorded.append(action))
        manifest = {
            "api_version": "medialake.templates/v1",
            "kind": "StandaloneResource",
            "metadata": {"standalone_resource_id": "r1", "name": "R", "kind": "prompt"},
            "spec": {
                "declared_version": "1.0.0",
                "body": {"content_type": "application/yaml", "path": "body.yaml"},
            },
        }
        invoke(
            "POST",
            "/templates/resources/publish",
            body={
                "manifest": manifest,
                "body_b64": base64.b64encode(b"x: 1\n").decode(),
                "release": {"releasedAt": "2026-09-06", "changeKind": "feature", "notes": "test"},
            },
        )
        assert "standalone_resource_published" in recorded


class TestPartitionWriteCrossTenant:
    """Another tenant's partition is refused for every JWT caller, tenant admins included."""

    def _ctx(self, permissions):
        from shared_utilities.request_context import RequestContext

        return RequestContext(tenant_id="t-a", user_id="u-1", permissions=permissions)

    def test_tenant_admin_cannot_write_another_tenant(self) -> None:
        with pytest.raises(rbac.TemplatePermissionError):
            rbac.require_partition_write("t-b", self._ctx(["*:*"]))

    def test_platform_operator_cannot_write_another_tenant(self) -> None:
        with pytest.raises(rbac.TemplatePermissionError):
            rbac.require_partition_write("t-b", self._ctx(["platform.*:*"]))

    def test_own_partition_is_allowed(self) -> None:
        rbac.require_partition_write("t-a", self._ctx(["templates:update"]))
