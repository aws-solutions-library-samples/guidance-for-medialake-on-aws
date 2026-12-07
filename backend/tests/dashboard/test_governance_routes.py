"""Governance route tests — tenant-standard, platform-default, and widget definitions.

Tests:
- 403 when platform disallows tenant standard
- 409 on stale governance PUT
- History snapshot + 5-cap pruning
- Restore via PUT of a prior version's content
- Catalog filtering: permission-filtered per caller ctx, availability filter
- Definitions admin PUT validation and platform.dashboards:manage gating
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from .conftest import TEST_TENANT_ID, TEST_USER_ID

_DASHBOARD_SRC = Path(__file__).resolve().parents[2] / "src" / "dashboard"
_API_DIR = _DASHBOARD_SRC / "api"

TABLE = "test-dashboard-table"

_CALLER_PERMISSIONS = frozenset(
    {
        "dashboards:read",
        "dashboards:manage",
        "platform.dashboards:manage",
        "search:read",
        "collections:list",
        "pipelines.executions:list",
    }
)


def _load_handler_module():
    """Import the dashboard handler deterministically.

    Other domain suites also register bare ``handler``/``routes`` modules;
    drop any foreign ones and put the dashboard api dir at the front of
    ``sys.path`` so the bare imports inside handler.py/routes resolve here.
    """
    for mod_name in list(sys.modules):
        if mod_name in ("handler", "routes") or mod_name.startswith("routes."):
            mod_file = getattr(sys.modules[mod_name], "__file__", "") or ""
            if not mod_file.startswith(str(_API_DIR)):
                del sys.modules[mod_name]

    api_path = str(_API_DIR)
    if api_path in sys.path:
        sys.path.remove(api_path)
    sys.path.insert(0, api_path)

    import handler as handler_module  # noqa: PLC0415

    return handler_module


@pytest.fixture
def governance_api(ddb_resource, monkeypatch):
    """Wire governance + definitions routes to a moto-backed repository."""
    handler_module = _load_handler_module()
    from infra.repositories import DashboardRepository
    from routes import dashboards as dashboards_route
    from routes import definitions as definitions_route
    from routes import governance as governance_route

    repo = DashboardRepository(TABLE, dynamodb_resource=ddb_resource)
    ctx = SimpleNamespace(
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        permissions=set(_CALLER_PERMISSIONS),
        is_admin=False,
        has_permission=lambda p: p in _CALLER_PERMISSIONS,
    )
    events: list = []

    monkeypatch.setattr(governance_route, "_repository", repo)
    monkeypatch.setattr(governance_route, "get_current_context", lambda: ctx)
    monkeypatch.setattr(governance_route, "publish_event", lambda event, **kw: events.append(event))

    monkeypatch.setattr(definitions_route, "_repository", repo)
    monkeypatch.setattr(definitions_route, "get_current_context", lambda: ctx)

    # Governance PUTs validate layouts via routes.dashboards._require_valid_layout,
    # which loads widget-definition constraints from dashboards._repository.
    monkeypatch.setattr(dashboards_route, "_repository", repo)

    return SimpleNamespace(
        app=handler_module.app,
        repo=repo,
        ctx=ctx,
        events=events,
        governance_route=governance_route,
        definitions_route=definitions_route,
        ddb=ddb_resource,
    )


def _event(method, path, *, body=None, query=None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json"},
        "multiValueHeaders": {},
        "queryStringParameters": query,
        "multiValueQueryStringParameters": None,
        "pathParameters": None,
        "stageVariables": None,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "resourcePath": path,
            "httpMethod": method,
            "requestId": "test-req",
            "stage": "v1",
            "identity": {"sourceIp": "127.0.0.1"},
        },
    }


_LAMBDA_CTX = SimpleNamespace(
    aws_request_id="test-req",
    function_name="test",
    memory_limit_in_mb=512,
    invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:test",
    get_remaining_time_in_millis=lambda: 30000,
)


def _resolve(app, event):
    resp = app.resolve(event, _LAMBDA_CTX)
    body = json.loads(resp["body"]) if resp.get("body") else {}
    return resp["statusCode"], body


def _standard_body(*, version=0, widgets=None):
    return {
        "widgets": widgets if widgets is not None else [],
        "layouts": {"lg": [], "md": [], "sm": []},
        "enforcement": {"allowUserCustomization": True},
        "version": version,
    }


def _platform_body(*, version=0, allow_ts=True):
    return {
        "widgets": [],
        "layouts": {"lg": [], "md": [], "sm": []},
        "enforcement": {"allowTenantStandard": allow_ts, "allowUserCustomization": True},
        "version": version,
    }


def _seed_platform_default(repo, *, allow_ts=True, allow_uc=True):
    repo.put_platform_default(
        {
            "widgets": [],
            "layouts": {"lg": [], "md": [], "sm": []},
            "enforcement": {
                "allow_tenant_standard": allow_ts,
                "allow_user_customization": allow_uc,
            },
            "last_modified_via": "seed",
        }
    )


def _widget_definition_record(**overrides):
    record = {
        "title": "Widget",
        "description": "A widget",
        "icon": "box",
        "default_size": {"w": 6, "h": 4},
        "min_size": {"w": 3, "h": 2},
        "max_size": {"w": 12, "h": 8},
        "config_schema": {},
        "filter_schema": {},
        "data_source_permission": None,
        "available": True,
        "default_config": {},
        "last_modified_via": "seed",
    }
    record.update(overrides)
    return record


# ---------------------------------------------------------------------------
# Tenant standard tests
# ---------------------------------------------------------------------------


class TestTenantStandardGet:
    def test_get_returns_null_when_not_set(self, governance_api):
        # No tenant standard is the normal state of a new tenant, read on every Home load;
        # a 404 there printed a failed resource in every browser console.
        status, body = _resolve(governance_api.app, _event("GET", "/dashboards/tenant-standard"))
        assert status == 200
        assert body["data"] is None

    def test_get_if_present_answers_204_when_not_set(self, governance_api):
        status, body = _resolve(
            governance_api.app,
            _event("GET", "/dashboards/tenant-standard", query={"ifPresent": "true"}),
        )
        assert status == 204
        assert body == {}

    def test_get_returns_record_after_put(self, governance_api):
        put_body = _standard_body(widgets=[{"id": "w1", "type": "favorites", "config": {}}])
        status, _ = _resolve(
            governance_api.app, _event("PUT", "/dashboards/tenant-standard", body=put_body)
        )
        assert status == 200

        status, body = _resolve(governance_api.app, _event("GET", "/dashboards/tenant-standard"))
        assert status == 200
        assert body["data"]["version"] == 1
        assert [w["id"] for w in body["data"]["widgets"]] == ["w1"]


class TestTenantStandardPut:
    def test_put_creates_new_standard(self, governance_api):
        put_body = _standard_body(widgets=[{"id": "w1", "type": "favorites", "config": {}}])
        status, body = _resolve(
            governance_api.app, _event("PUT", "/dashboards/tenant-standard", body=put_body)
        )
        assert status == 200
        data = body["data"]
        assert data["version"] == 1
        assert data["lastModifiedVia"] == "api"
        assert data["createdBy"] == TEST_USER_ID
        assert [type(e).__name__ for e in governance_api.events] == ["TenantStandardUpdated"]
        assert governance_api.events[0].tenant_id == TEST_TENANT_ID
        assert governance_api.events[0].version == 1

    def test_put_returns_409_on_stale_version(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )

        # Try updating with the wrong version.
        status, body = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body(version=99)),
        )
        assert status == 409
        assert body["error"]["code"] == "VERSION_CONFLICT"

    def test_put_snapshots_history_on_update(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )

        # Update v1 -> v2 snapshots the prior content.
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body(version=1)),
        )

        status, body = _resolve(
            governance_api.app, _event("GET", "/dashboards/tenant-standard/versions")
        )
        assert status == 200
        items = body["data"]["items"]
        assert len(items) == 1
        assert items[0]["snapshotVersion"] == 1

    def test_put_returns_403_when_platform_disallows(self, governance_api):
        _seed_platform_default(governance_api.repo, allow_ts=False)

        status, body = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        assert governance_api.events == []


class TestTenantStandardDelete:
    def test_delete_removes_standard(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )

        status, body = _resolve(governance_api.app, _event("DELETE", "/dashboards/tenant-standard"))
        assert status == 204
        assert body == {}

        status, body = _resolve(governance_api.app, _event("GET", "/dashboards/tenant-standard"))
        assert status == 200
        assert body["data"] is None

    def test_delete_publishes_removed_event(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )
        governance_api.events.clear()

        _resolve(governance_api.app, _event("DELETE", "/dashboards/tenant-standard"))
        assert [type(e).__name__ for e in governance_api.events] == ["TenantStandardRemoved"]
        assert governance_api.events[0].last_version == 1

    def test_delete_snapshots_history(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )

        _resolve(governance_api.app, _event("DELETE", "/dashboards/tenant-standard"))

        status, body = _resolve(
            governance_api.app, _event("GET", "/dashboards/tenant-standard/versions")
        )
        assert status == 200
        assert len(body["data"]["items"]) == 1

    def test_delete_returns_404_when_not_exists(self, governance_api):
        status, body = _resolve(governance_api.app, _event("DELETE", "/dashboards/tenant-standard"))
        assert status == 404
        assert body["error"]["code"] == "NOT_FOUND"

    def test_delete_returns_403_when_platform_disallows(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )
        _seed_platform_default(governance_api.repo, allow_ts=False)

        status, body = _resolve(governance_api.app, _event("DELETE", "/dashboards/tenant-standard"))
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"


class TestHistoryCapping:
    def test_history_capped_at_5(self, governance_api):
        # Create (v1), then update 7 times — snapshots v1..v7, final record v8.
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )
        for i in range(1, 8):
            status, _ = _resolve(
                governance_api.app,
                _event("PUT", "/dashboards/tenant-standard", body=_standard_body(version=i)),
            )
            assert status == 200

        status, body = _resolve(
            governance_api.app, _event("GET", "/dashboards/tenant-standard/versions")
        )
        assert status == 200
        items = body["data"]["items"]
        assert len(items) == 5
        # Newest first; the oldest snapshots (v1, v2) were pruned.
        assert [i["snapshotVersion"] for i in items] == [7, 6, 5, 4, 3]

    def test_history_sorted_numerically_past_ten_versions(self, governance_api):
        """v10+ must not sort lexicographically (v9 > v10 as strings) — the
        listed/retained snapshots are the five highest numeric versions."""
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )
        # Update 11 times — snapshots v1..v11, final record v12.
        for i in range(1, 12):
            status, _ = _resolve(
                governance_api.app,
                _event("PUT", "/dashboards/tenant-standard", body=_standard_body(version=i)),
            )
            assert status == 200

        status, body = _resolve(
            governance_api.app, _event("GET", "/dashboards/tenant-standard/versions")
        )
        assert status == 200
        assert [i["snapshotVersion"] for i in body["data"]["items"]] == [11, 10, 9, 8, 7]


# ---------------------------------------------------------------------------
# Platform default tests
# ---------------------------------------------------------------------------


class TestPlatformDefaultGet:
    def test_get_returns_404_when_not_seeded(self, governance_api):
        status, body = _resolve(governance_api.app, _event("GET", "/dashboards/platform-default"))
        assert status == 404
        assert body["error"]["code"] == "NOT_FOUND"

    def test_get_returns_record(self, governance_api):
        _seed_platform_default(governance_api.repo)
        status, body = _resolve(governance_api.app, _event("GET", "/dashboards/platform-default"))
        assert status == 200
        assert body["data"]["version"] == 1
        assert body["data"]["enforcement"]["allowTenantStandard"] is True


class TestPlatformDefaultPut:
    def test_put_creates_new(self, governance_api):
        status, body = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body()),
        )
        assert status == 200
        data = body["data"]
        assert data["version"] == 1
        assert data["lastModifiedVia"] == "api"
        assert [type(e).__name__ for e in governance_api.events] == ["PlatformDefaultUpdated"]
        assert governance_api.events[0].allow_tenant_standard is True

    def test_put_returns_409_on_stale_version(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body()),
        )

        status, body = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body(version=99)),
        )
        assert status == 409
        assert body["error"]["code"] == "VERSION_CONFLICT"

    def test_put_snapshots_history(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body()),
        )
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body(version=1)),
        )

        status, body = _resolve(
            governance_api.app, _event("GET", "/dashboards/platform-default/versions")
        )
        assert status == 200
        items = body["data"]["items"]
        assert len(items) == 1
        assert items[0]["snapshotVersion"] == 1


class TestStalePutLeavesHistoryUntouched:
    """A stale governance PUT returns 409 WITHOUT creating or
    overwriting any history snapshot — snapshot + version increment are atomic
    under the same expected-version condition."""

    def test_stale_tenant_standard_put_adds_no_history(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body()),
        )
        # v1 -> v2 snapshots v1.
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body(version=1)),
        )

        # A writer still holding version 1 loses — and history is unchanged.
        status, body = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/tenant-standard", body=_standard_body(version=1)),
        )
        assert status == 409
        assert body["error"]["code"] == "VERSION_CONFLICT"

        _, versions = _resolve(
            governance_api.app, _event("GET", "/dashboards/tenant-standard/versions")
        )
        assert [i["snapshotVersion"] for i in versions["data"]["items"]] == [1]

    def test_stale_platform_default_put_adds_no_history(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body()),
        )
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body(version=1)),
        )

        status, body = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body(version=1)),
        )
        assert status == 409
        assert body["error"]["code"] == "VERSION_CONFLICT"

        _, versions = _resolve(
            governance_api.app, _event("GET", "/dashboards/platform-default/versions")
        )
        assert [i["snapshotVersion"] for i in versions["data"]["items"]] == [1]


class TestPlatformDefaultPermission:
    """PUT /dashboards/platform-default requires the
    platform.dashboards:manage permission in-handler."""

    def test_put_without_platform_permission_returns_403(self, governance_api):
        governance_api.ctx.has_permission = lambda p: p != "platform.dashboards:manage"

        status, body = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body()),
        )
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        assert governance_api.repo.get_platform_default() is None
        assert governance_api.events == []

    def test_put_without_platform_permission_leaves_record_unchanged(self, governance_api):
        _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/platform-default", body=_platform_body()),
        )
        governance_api.ctx.has_permission = lambda p: p != "platform.dashboards:manage"

        status, _ = _resolve(
            governance_api.app,
            _event(
                "PUT",
                "/dashboards/platform-default",
                body=_platform_body(version=1, allow_ts=False),
            ),
        )
        assert status == 403
        record = governance_api.repo.get_platform_default()
        assert record["version"] == 1
        assert record["enforcement"]["allow_tenant_standard"] is True


class TestOpaqueWidgetConfigKeys:
    """Widget ``config`` is opaque — camelCase keys PUT via
    governance routes must round-trip unchanged (no snake_case conversion)."""

    _CONFIG = {"maxItems": 10, "statusFilter": "active"}

    def test_tenant_standard_config_keys_roundtrip(self, governance_api):
        put_body = _standard_body(
            widgets=[{"id": "w1", "type": "favorites", "config": dict(self._CONFIG)}]
        )
        status, body = _resolve(
            governance_api.app, _event("PUT", "/dashboards/tenant-standard", body=put_body)
        )
        assert status == 200
        assert body["data"]["widgets"][0]["config"] == self._CONFIG

        status, body = _resolve(governance_api.app, _event("GET", "/dashboards/tenant-standard"))
        assert status == 200
        config = body["data"]["widgets"][0]["config"]
        assert config == self._CONFIG
        assert "max_items" not in config and "status_filter" not in config

    def test_platform_default_config_keys_roundtrip(self, governance_api):
        put_body = _platform_body()
        put_body["widgets"] = [{"id": "w1", "type": "favorites", "config": dict(self._CONFIG)}]
        status, body = _resolve(
            governance_api.app, _event("PUT", "/dashboards/platform-default", body=put_body)
        )
        assert status == 200
        assert body["data"]["widgets"][0]["config"] == self._CONFIG

        status, body = _resolve(governance_api.app, _event("GET", "/dashboards/platform-default"))
        assert status == 200
        config = body["data"]["widgets"][0]["config"]
        assert config == self._CONFIG
        assert "max_items" not in config and "status_filter" not in config


class TestGovernanceLayoutValidation:
    """Governance PUTs run layout validation, driven by the
    widget-definitions catalog when definitions exist."""

    def test_tenant_standard_rejects_unknown_widget_type(self, governance_api):
        put_body = _standard_body(widgets=[{"id": "w1", "type": "no-such-widget", "config": {}}])
        status, body = _resolve(
            governance_api.app, _event("PUT", "/dashboards/tenant-standard", body=put_body)
        )
        assert status == 400
        assert body["error"]["code"] == "INVALID_LAYOUT"
        assert governance_api.repo.get_tenant_standard(TEST_TENANT_ID) is None

    def test_platform_default_rejects_unknown_widget_type(self, governance_api):
        put_body = _platform_body()
        put_body["widgets"] = [{"id": "w1", "type": "no-such-widget", "config": {}}]
        status, body = _resolve(
            governance_api.app, _event("PUT", "/dashboards/platform-default", body=put_body)
        )
        assert status == 400
        assert body["error"]["code"] == "INVALID_LAYOUT"
        assert governance_api.repo.get_platform_default() is None

    def test_definition_constraints_drive_validation(self, governance_api):
        """A seeded definition narrower than the built-in table rejects sizes
        the built-in constraints would allow."""
        governance_api.repo.put_widget_definition(
            "favorites",
            _widget_definition_record(
                title="Favorites",
                default_size={"w": 4, "h": 3},
                min_size={"w": 3, "h": 2},
                max_size={"w": 6, "h": 4},
            ),
        )

        put_body = _standard_body(widgets=[{"id": "w1", "type": "favorites", "config": {}}])
        # Built-in favorites max_w is 12; the definition caps it at 6.
        put_body["layouts"] = {
            "lg": [{"i": "w1", "x": 0, "y": 0, "w": 8, "h": 4}],
            "md": [],
            "sm": [],
        }
        status, body = _resolve(
            governance_api.app, _event("PUT", "/dashboards/tenant-standard", body=put_body)
        )
        assert status == 400
        assert body["error"]["code"] == "INVALID_LAYOUT"

        # Within the definition's bounds, the write succeeds.
        put_body["layouts"]["lg"][0]["w"] = 6
        status, _ = _resolve(
            governance_api.app, _event("PUT", "/dashboards/tenant-standard", body=put_body)
        )
        assert status == 200


class TestRestoreViaPut:
    def test_restore_prior_version_content(self, governance_api):
        # v1 with widget w1.
        _resolve(
            governance_api.app,
            _event(
                "PUT",
                "/dashboards/tenant-standard",
                body=_standard_body(widgets=[{"id": "w1", "type": "favorites", "config": {}}]),
            ),
        )

        # v2 with a different widget.
        _resolve(
            governance_api.app,
            _event(
                "PUT",
                "/dashboards/tenant-standard",
                body=_standard_body(
                    version=1,
                    widgets=[{"id": "w2", "type": "recent-assets", "config": {}}],
                ),
            ),
        )

        # Restore v1 content by PUTting the old widgets against current v2.
        status, body = _resolve(
            governance_api.app,
            _event(
                "PUT",
                "/dashboards/tenant-standard",
                body=_standard_body(
                    version=2,
                    widgets=[{"id": "w1", "type": "favorites", "config": {}}],
                ),
            ),
        )
        assert status == 200
        data = body["data"]
        assert data["version"] == 3
        assert [w["id"] for w in data["widgets"]] == ["w1"]

        # Both prior versions are in history, newest first.
        _, versions = _resolve(
            governance_api.app, _event("GET", "/dashboards/tenant-standard/versions")
        )
        assert [i["snapshotVersion"] for i in versions["data"]["items"]] == [2, 1]


# ---------------------------------------------------------------------------
# Widget definitions tests
# ---------------------------------------------------------------------------


class TestWidgetDefinitionsCatalog:
    def test_returns_empty_when_none_seeded(self, governance_api):
        status, body = _resolve(
            governance_api.app, _event("GET", "/dashboards/widgets/definitions")
        )
        assert status == 200
        assert body["data"]["items"] == []

    def test_filters_by_available_flag(self, governance_api):
        governance_api.repo.put_widget_definition(
            "favorites", _widget_definition_record(title="Favorites", available=True)
        )
        governance_api.repo.put_widget_definition(
            "my-recent-assets",
            _widget_definition_record(title="My Recent Assets", available=False),
        )

        status, body = _resolve(
            governance_api.app, _event("GET", "/dashboards/widgets/definitions")
        )
        assert status == 200
        types = [d["type"] for d in body["data"]["items"]]
        assert "favorites" in types
        assert "my-recent-assets" not in types

    def test_filters_by_permission(self, governance_api):
        governance_api.repo.put_widget_definition(
            "workflow-status",
            _widget_definition_record(
                title="Workflow Status",
                data_source_permission="pipelines.executions:list",
            ),
        )

        # Caller HAS the permission — the definition is listed.
        _, body = _resolve(governance_api.app, _event("GET", "/dashboards/widgets/definitions"))
        assert any(d["type"] == "workflow-status" for d in body["data"]["items"])

        # Remove the permission from the caller context — filtered out.
        governance_api.ctx.has_permission = lambda p: p != "pipelines.executions:list"
        _, body = _resolve(governance_api.app, _event("GET", "/dashboards/widgets/definitions"))
        assert not any(d["type"] == "workflow-status" for d in body["data"]["items"])

    def test_definition_without_permission_visible_to_any_caller(self, governance_api):
        governance_api.repo.put_widget_definition(
            "favorites", _widget_definition_record(data_source_permission=None)
        )
        governance_api.ctx.has_permission = lambda p: False

        _, body = _resolve(governance_api.app, _event("GET", "/dashboards/widgets/definitions"))
        assert [d["type"] for d in body["data"]["items"]] == ["favorites"]


class TestWidgetDefinitionsPut:
    _VALID_BODY = {
        "title": "New Widget",
        "description": "A new one",
        "icon": "plus",
        "defaultSize": {"w": 6, "h": 4},
        "minSize": {"w": 3, "h": 2},
        "maxSize": {"w": 12, "h": 8},
        "configSchema": {},
        "filterSchema": {},
        "dataSourcePermission": None,
        "available": True,
        "defaultConfig": {},
    }

    def test_put_creates_definition(self, governance_api):
        status, body = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/widgets/definitions/new-widget", body=self._VALID_BODY),
        )
        assert status == 200
        data = body["data"]
        assert data["type"] == "new-widget"
        assert data["lastModifiedVia"] == "api"

        # And it shows up in the catalog.
        _, listed = _resolve(governance_api.app, _event("GET", "/dashboards/widgets/definitions"))
        assert any(d["type"] == "new-widget" for d in listed["data"]["items"])

    def test_put_rejects_min_size_larger_than_default(self, governance_api):
        bad = {**self._VALID_BODY, "minSize": {"w": 8, "h": 5}}
        status, _ = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/widgets/definitions/bad-widget", body=bad),
        )
        assert status == 400
        assert governance_api.repo.get_widget_definition("bad-widget") is None

    def test_put_rejects_default_size_larger_than_max(self, governance_api):
        bad = {**self._VALID_BODY, "maxSize": {"w": 4, "h": 2}}
        status, _ = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/widgets/definitions/bad-widget", body=bad),
        )
        assert status == 400

    def test_put_requires_platform_permission(self, governance_api):
        governance_api.ctx.has_permission = lambda p: p != "platform.dashboards:manage"

        status, body = _resolve(
            governance_api.app,
            _event("PUT", "/dashboards/widgets/definitions/blocked", body=self._VALID_BODY),
        )
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        assert governance_api.repo.get_widget_definition("blocked") is None
