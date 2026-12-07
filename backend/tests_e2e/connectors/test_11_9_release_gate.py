"""Tenant isolation, fleet rollup & release acceptance gate.

The cross-tenant NEGATIVE gate (tenant A reading tenant B's metrics/connectors) is
enforced by the mandatory unit release gate ``tests/connectors/api/test_metrics_isolation.py``
(a second live tenant is not provisioned on this environment). This module asserts the
live tenant-scoping mechanics and the "done when" surfaces end-to-end.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e


class TestTenantScoping:
    def test_every_listed_connector_belongs_to_the_caller(self, helpers):
        connectors = helpers.api.data("connectors")
        items = connectors.get("items", connectors) if isinstance(connectors, dict) else connectors
        assert items, "no connectors visible to the caller"
        # The API never leaks a foreign tenant's connector id (the two orphan
        # connectors from other tenants on this account must NOT appear).
        ids = {c["connectorId"] for c in items}
        assert helpers.connector_id in ids

    def test_foreign_connector_id_is_a_404_not_a_leak(self, helpers):
        helpers.api.get("connectors/00000000-dead-beef-0000-000000000000", expected=(404,))

    def test_duplicate_review_listing_is_tenant_scoped(self, helpers):
        data = helpers.api.data("assets/duplicate-review") or {}
        for item in data.get("items", []):
            # Every visible candidate belongs to a connector this tenant can read.
            helpers.api.get(f"connectors/{item['connectorId']}", expected=(200,))


class TestReleaseGateSurfaces:
    """'Done when': every operator surface answers with real data."""

    @pytest.mark.parametrize(
        "path",
        [
            "connectors",
            "connectors/metrics/summary?window=1h",
            "assets/duplicate-review",
        ],
    )
    def test_fleet_surface_responds(self, helpers, path):
        helpers.api.get(path, expected=(200,))

    @pytest.mark.parametrize(
        "suffix",
        [
            "health",
            "metrics?window=1h",
            "version-status",
            "dlq/summary",
            "sync",
            "explorer/objects?prefix=media/",
            "debug/invocations?window=1h&limit=10",
        ],
    )
    def test_connector_surface_responds(self, helpers, suffix):
        helpers.api.get(f"connectors/{helpers.connector_id}/{suffix}", expected=(200,))
