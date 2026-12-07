"""Tests for per-tenant availability administration routes.

 (templates:admin mutation + re-projection + audit),
10.5 (availability indexed into the read model), 8.3 (403 for non-admin).
"""

from __future__ import annotations

import deps
from domain.models import Package, StandaloneResourceRoot

ADMIN = "templates:admin"


class TestPackageAvailability:
    def test_admin_updates_targeting_and_reprojects(
        self, invoke, templates_backend, search_stub, claims
    ) -> None:
        deps.repo().put_package(Package(package_id="p1", name="Suite"))
        resp = invoke(
            "PUT",
            "/templates/packages/p1/availability",
            claims=claims(permissions=ADMIN),
            body={"tenant_availability": {"mode": "allow_tenants", "tenant_ids": ["t-5"]}},
        )
        assert resp["statusCode"] == 200, resp["body"]
        assert resp["body"]["data"]["tenantAvailability"]["mode"] == "allow_tenants"
        # persisted
        stored = deps.repo().get_package("p1")
        assert stored.tenant_availability.mode == "allow_tenants"
        assert stored.tenant_availability.tenant_ids == ["t-5"]
        # re-projected to OpenSearch
        assert search_stub.indexed
        _, doc_id, doc = search_stub.indexed[-1]
        assert doc_id == "package:p1"
        assert doc["tenant_availability_mode"] == "allow_tenants"
        assert doc["allow_tenant_ids"] == ["t-5"]

    def test_non_admin_denied(self, invoke, templates_backend, claims) -> None:
        deps.repo().put_package(Package(package_id="p1", name="Suite"))
        resp = invoke(
            "PUT",
            "/templates/packages/p1/availability",
            claims=claims(permissions="templates:read"),
            body={"tenant_availability": {"mode": "all_tenants"}},
        )
        assert resp["statusCode"] == 403
        assert resp["body"]["error"]["code"] == "TEMPLATE-003"

    def test_missing_package_404(self, invoke, templates_backend, claims) -> None:
        resp = invoke(
            "PUT",
            "/templates/packages/ghost/availability",
            claims=claims(permissions=ADMIN),
            body={"tenant_availability": {"mode": "all_tenants"}},
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"


class TestResourceAvailability:
    def test_admin_updates_resource_targeting(
        self, invoke, templates_backend, search_stub, claims
    ) -> None:
        deps.repo().put_standalone_root(
            StandaloneResourceRoot(standalone_resource_id="r1", name="Prompt", kind="prompt")
        )
        resp = invoke(
            "PUT",
            "/templates/resources/r1/availability",
            claims=claims(permissions=ADMIN),
            body={"tenant_availability": {"mode": "deny_tenants", "tenant_ids": ["t-2"]}},
        )
        assert resp["statusCode"] == 200, resp["body"]
        stored = deps.repo().get_standalone_root("r1")
        assert stored.tenant_availability.mode == "deny_tenants"
        _, doc_id, doc = search_stub.indexed[-1]
        assert doc_id == "resource:r1"
        assert doc["deny_tenant_ids"] == ["t-2"]
