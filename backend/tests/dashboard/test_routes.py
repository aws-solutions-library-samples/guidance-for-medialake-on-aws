"""API route tests — exercise the resolver, envelopes, status codes, and auth.

Patches the route module's ``get_current_context``, ``publish_event``, and
``_repository`` so the real ``parse_request_body`` + resolver + response
helpers run against a moto-backed repository.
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
def api(ddb_resource, monkeypatch):
    """Import the handler app and wire routes to a moto-backed repository."""
    handler_module = _load_handler_module()
    from infra.repositories import DashboardRepository
    from routes import dashboards as dashboards_route

    repo = DashboardRepository(TABLE, dynamodb_resource=ddb_resource)
    ctx = SimpleNamespace(
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        permissions={
            "dashboards:read",
            "dashboards:create",
            "dashboards:update",
            "dashboards:delete",
        },
        is_admin=False,
    )
    events: list = []

    monkeypatch.setattr(dashboards_route, "_repository", repo)
    monkeypatch.setattr(dashboards_route, "get_current_context", lambda: ctx)
    monkeypatch.setattr(dashboards_route, "publish_event", lambda event, **kw: events.append(event))

    return SimpleNamespace(
        app=handler_module.app,
        repo=repo,
        ctx=ctx,
        events=events,
        route=dashboards_route,
        ddb=ddb_resource,
    )


def _event(method, path, *, body=None, query=None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {},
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
            "requestId": "req-1",
            "stage": "v1",
            "identity": {"sourceIp": "127.0.0.1"},
        },
    }


_LAMBDA_CTX = SimpleNamespace(
    aws_request_id="req-1",
    function_name="test",
    memory_limit_in_mb=512,
    invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:test",
    get_remaining_time_in_millis=lambda: 30000,
)


def _resolve(app, event):
    resp = app.resolve(event, _LAMBDA_CTX)
    body = json.loads(resp["body"]) if resp.get("body") else {}
    return resp["statusCode"], body


def _seed_tenant_standard(ddb, *, allow_uc=True, version=1, widgets=None):
    ddb.Table(TABLE).put_item(
        Item={
            "PK": f"TENANT#{TEST_TENANT_ID}",
            "SK": "DASHBOARD#standard",
            "tenant_id": TEST_TENANT_ID,
            "version": version,
            "widgets": widgets or [],
            "layouts": {"lg": [], "md": [], "sm": []},
            "enforcement": {"allow_user_customization": allow_uc},
        }
    )


def _seed_platform_default(ddb, *, allow_ts=True, allow_uc=True, version=1):
    ddb.Table(TABLE).put_item(
        Item={
            "PK": "PLATFORM",
            "SK": "DASHBOARD#default",
            "version": version,
            "widgets": [],
            "layouts": {"lg": [], "md": [], "sm": []},
            "enforcement": {
                "allow_tenant_standard": allow_ts,
                "allow_user_customization": allow_uc,
            },
        }
    )


_VALID_BODY = {
    "name": "Test Dashboard",
    "widgets": [{"id": "w-1", "type": "favorites", "config": {"maxItems": 10}}],
    "layouts": {"lg": [{"i": "w-1", "x": 0, "y": 0, "w": 6, "h": 4}]},
}


class TestEnvelopes:
    def test_create_returns_201_with_camelcase_envelope(self, api):
        status, body = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        assert status == 201
        assert "data" in body and "meta" in body
        data = body["data"]
        assert data["name"] == "Test Dashboard"
        assert "dashboardId" in data
        assert data["isDefault"] is False
        # camelCase only — no snake_case or structural leakage.
        assert "dashboard_id" not in data
        assert "is_default" not in data
        assert "PK" not in data and "tenant_id" not in data

    def test_meta_carries_request_metadata(self, api):
        status, body = _resolve(api.app, _event("GET", "/dashboards"))
        assert status == 200
        assert "timestamp" in body["meta"]

    def test_list_returns_paginated_envelope(self, api):
        _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        status, body = _resolve(api.app, _event("GET", "/dashboards", query={"pageSize": "10"}))
        assert status == 200
        assert "items" in body["data"]
        assert "pagination" in body["data"]
        assert body["data"]["pagination"]["pageSize"] == 10
        assert body["data"]["items"][0]["dashboardId"]

    def test_delete_returns_204_no_body(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        status, body = _resolve(api.app, _event("DELETE", f"/dashboards/{dashboard_id}"))
        assert status == 204
        assert body == {}


class TestIsDefaultComputedFromPointer:
    def test_set_default_flips_is_default(self, api):
        _, d1 = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        _, d2 = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        id1 = d1["data"]["dashboardId"]
        id2 = d2["data"]["dashboardId"]

        status, body = _resolve(api.app, _event("POST", f"/dashboards/{id2}/set-default"))
        assert status == 200
        assert body["data"]["isDefault"] is True

        _, got1 = _resolve(api.app, _event("GET", f"/dashboards/{id1}"))
        _, got2 = _resolve(api.app, _event("GET", f"/dashboards/{id2}"))
        assert got1["data"]["isDefault"] is False
        assert got2["data"]["isDefault"] is True

        # And in the list, exactly one item is the default.
        _, listed = _resolve(api.app, _event("GET", "/dashboards"))
        defaults = [i["dashboardId"] for i in listed["data"]["items"] if i["isDefault"]]
        assert defaults == [id2]

    def test_create_with_set_default_writes_pointer(self, api):
        _, created = _resolve(
            api.app,
            _event("POST", "/dashboards", body={**_VALID_BODY, "setDefault": True}),
        )
        dashboard_id = created["data"]["dashboardId"]
        assert created["data"]["isDefault"] is True
        assert api.repo.get_default_pointer(TEST_TENANT_ID, TEST_USER_ID) == dashboard_id

    def test_deleting_default_clears_pointer(self, api):
        _, created = _resolve(
            api.app,
            _event("POST", "/dashboards", body={**_VALID_BODY, "setDefault": True}),
        )
        dashboard_id = created["data"]["dashboardId"]
        status, _ = _resolve(api.app, _event("DELETE", f"/dashboards/{dashboard_id}"))
        assert status == 204
        assert api.repo.get_default_pointer(TEST_TENANT_ID, TEST_USER_ID) is None


class TestActiveResolution:
    def test_empty_state_resolves_platform_default(self, api):
        _seed_platform_default(api.ddb, version=2)
        status, body = _resolve(api.app, _event("GET", "/dashboards/active"))
        assert status == 200
        data = body["data"]
        assert data["source"] == "platform-default"
        assert data["isDefault"] is False
        assert data["enforcement"]["allowUserCustomization"] is True
        assert data["governingUpdate"] is None

    def test_personal_default_resolves_user_tier(self, api):
        _seed_platform_default(api.ddb)
        _, created = _resolve(
            api.app,
            _event("POST", "/dashboards", body={**_VALID_BODY, "setDefault": True}),
        )
        dashboard_id = created["data"]["dashboardId"]

        status, body = _resolve(api.app, _event("GET", "/dashboards/active"))
        assert status == 200
        data = body["data"]
        assert data["source"] == "user"
        assert data["dashboardId"] == dashboard_id
        assert data["isDefault"] is True

    def test_customization_disabled_skips_user_tier(self, api):
        """Retained-inert: the personal dashboard still exists and is listed,
        but resolution falls to the governing tier."""
        _seed_platform_default(api.ddb)
        _, created = _resolve(
            api.app,
            _event("POST", "/dashboards", body={**_VALID_BODY, "setDefault": True}),
        )
        _seed_tenant_standard(api.ddb, allow_uc=False)

        status, body = _resolve(api.app, _event("GET", "/dashboards/active"))
        assert status == 200
        assert body["data"]["source"] == "tenant-standard"
        assert body["data"]["enforcement"]["allowUserCustomization"] is False

        # Personal dashboards remain listable (read-only).
        _, listed = _resolve(api.app, _event("GET", "/dashboards"))
        items = listed["data"]["items"]
        assert len(items) == 1
        assert items[0]["dashboardId"] == created["data"]["dashboardId"]
        assert items[0]["readOnly"] is True


class TestGoverningUpdateBanner:
    def _create_from_tenant_standard(self, api):
        _seed_tenant_standard(api.ddb, version=3)
        _, created = _resolve(
            api.app,
            _event(
                "POST",
                "/dashboards",
                body={"name": "Copy", "copyFrom": "tenant-standard", "setDefault": True},
            ),
        )
        return created["data"]["dashboardId"]

    def test_banner_present_when_source_tier_advances(self, api):
        dashboard_id = self._create_from_tenant_standard(api)
        _seed_tenant_standard(api.ddb, version=5)

        status, body = _resolve(api.app, _event("GET", "/dashboards/active"))
        assert status == 200
        update = body["data"]["governingUpdate"]
        assert update == {
            "tier": "tenant-standard",
            "currentVersion": 5,
            "copiedVersion": 3,
        }
        assert body["data"]["dashboardId"] == dashboard_id

    def test_banner_absent_when_current(self, api):
        self._create_from_tenant_standard(api)
        status, body = _resolve(api.app, _event("GET", "/dashboards/active"))
        assert status == 200
        assert body["data"]["governingUpdate"] is None

    def test_dismiss_hides_banner_without_bumping_version(self, api):
        dashboard_id = self._create_from_tenant_standard(api)
        _seed_tenant_standard(api.ddb, version=5)

        status, _ = _resolve(api.app, _event("POST", f"/dashboards/{dashboard_id}/dismiss-update"))
        assert status == 204

        _, active = _resolve(api.app, _event("GET", "/dashboards/active"))
        assert active["data"]["governingUpdate"] is None

        # Dismissal did not advance the record version (no spurious 409s).
        _, got = _resolve(api.app, _event("GET", f"/dashboards/{dashboard_id}"))
        assert got["data"]["version"] == 1

    def test_dismiss_without_governing_source_is_400(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        status, body = _resolve(
            api.app, _event("POST", f"/dashboards/{dashboard_id}/dismiss-update")
        )
        assert status == 400
        assert body["error"]["code"] == "VALIDATION_ERROR"


class TestEventEmission:
    def test_create_publishes_dashboard_created(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        created_events = [e for e in api.events if type(e).__name__ == "DashboardCreated"]
        assert len(created_events) == 1
        event = created_events[0]
        assert event.dashboard_id == created["data"]["dashboardId"]
        assert event.tenant_id == TEST_TENANT_ID
        assert event.widget_count == 1
        assert event.detail_type == "DashboardCreated"
        assert event.source == "media-lake.dashboard"

    def test_update_publishes_layout_updated_and_widget_diffs(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        api.events.clear()

        status, _ = _resolve(
            api.app,
            _event(
                "PUT",
                f"/dashboards/{dashboard_id}",
                body={
                    "version": 1,
                    "widgets": [
                        {"id": "w-2", "type": "recent-assets", "config": {}},
                    ],
                    "layouts": {"lg": [{"i": "w-2", "x": 0, "y": 0, "w": 12, "h": 4}]},
                },
            ),
        )
        assert status == 200

        names = [type(e).__name__ for e in api.events]
        assert "DashboardLayoutUpdated" in names
        layout_event = next(e for e in api.events if type(e).__name__ == "DashboardLayoutUpdated")
        assert layout_event.action == "save"

        added = next(e for e in api.events if type(e).__name__ == "WidgetAdded")
        assert added.widget_id == "w-2"
        assert added.widget_type == "recent-assets"
        removed = next(e for e in api.events if type(e).__name__ == "WidgetRemoved")
        assert removed.widget_id == "w-1"
        assert removed.widget_type == "favorites"

    def test_delete_publishes_dashboard_deleted(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        api.events.clear()

        _resolve(api.app, _event("DELETE", f"/dashboards/{dashboard_id}"))
        assert [type(e).__name__ for e in api.events] == ["DashboardDeleted"]
        assert api.events[0].dashboard_id == dashboard_id

    def test_set_default_publishes_set_default_action(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        api.events.clear()

        _resolve(api.app, _event("POST", f"/dashboards/{dashboard_id}/set-default"))
        event = next(e for e in api.events if type(e).__name__ == "DashboardLayoutUpdated")
        assert event.action == "set-default"


class TestEnforcement403:
    def test_create_forbidden_when_tenant_disables_customization(self, api):
        _seed_tenant_standard(api.ddb, allow_uc=False)
        status, body = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"

    def test_create_forbidden_when_platform_disables_customization(self, api):
        _seed_platform_default(api.ddb, allow_uc=False)
        status, body = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"

    def test_update_forbidden_when_customization_disabled(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        _seed_tenant_standard(api.ddb, allow_uc=False)

        status, body = _resolve(
            api.app,
            _event("PUT", f"/dashboards/{dashboard_id}", body={"version": 1, "name": "X"}),
        )
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"

    def test_reset_forbidden_when_customization_disabled(self, api):
        _seed_tenant_standard(api.ddb, allow_uc=False)
        status, body = _resolve(api.app, _event("POST", "/dashboards/reset"))
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"


class TestConflict409:
    def test_stale_version_returns_409(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]

        status, _ = _resolve(
            api.app,
            _event("PUT", f"/dashboards/{dashboard_id}", body={"version": 1, "name": "First"}),
        )
        assert status == 200

        status, body = _resolve(
            api.app,
            _event("PUT", f"/dashboards/{dashboard_id}", body={"version": 1, "name": "Stale"}),
        )
        assert status == 409
        assert body["error"]["code"] == "VERSION_CONFLICT"

    def test_successful_update_increments_version(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        status, body = _resolve(
            api.app,
            _event("PUT", f"/dashboards/{dashboard_id}", body={"version": 1, "name": "V2"}),
        )
        assert status == 200
        assert body["data"]["version"] == 2
        assert body["data"]["name"] == "V2"


class TestNotFound404:
    def test_get_missing_returns_404(self, api):
        status, body = _resolve(api.app, _event("GET", "/dashboards/does-not-exist"))
        assert status == 404
        assert body["error"]["code"] == "NOT_FOUND"

    def test_update_missing_returns_404(self, api):
        status, body = _resolve(
            api.app, _event("PUT", "/dashboards/does-not-exist", body={"version": 1})
        )
        assert status == 404
        assert body["error"]["code"] == "NOT_FOUND"

    def test_delete_missing_returns_404(self, api):
        status, body = _resolve(api.app, _event("DELETE", "/dashboards/does-not-exist"))
        assert status == 404
        assert body["error"]["code"] == "NOT_FOUND"

    def test_set_default_missing_returns_404(self, api):
        status, body = _resolve(api.app, _event("POST", "/dashboards/does-not-exist/set-default"))
        assert status == 404
        assert body["error"]["code"] == "NOT_FOUND"

    def test_copy_from_missing_dashboard_returns_404(self, api):
        status, body = _resolve(
            api.app,
            _event("POST", "/dashboards", body={"name": "Copy", "copyFrom": "no-such-id"}),
        )
        assert status == 404
        assert body["error"]["code"] == "NOT_FOUND"


class TestValidation400:
    def test_unknown_widget_type_returns_invalid_layout(self, api):
        body_in = {
            "name": "Bad",
            "widgets": [{"id": "w-1", "type": "bogus-widget", "config": {}}],
            "layouts": {"lg": []},
        }
        status, body = _resolve(api.app, _event("POST", "/dashboards", body=body_in))
        assert status == 400
        assert body["error"]["code"] == "INVALID_LAYOUT"

    def test_too_many_widgets_returns_max_widgets_exceeded(self, api):
        body_in = {
            "name": "Big",
            "widgets": [{"id": f"w-{i}", "type": "favorites", "config": {}} for i in range(21)],
            "layouts": {"lg": []},
        }
        status, body = _resolve(api.app, _event("POST", "/dashboards", body=body_in))
        assert status == 400
        assert body["error"]["code"] == "MAX_WIDGETS_EXCEEDED"

    def test_dashboard_cap_returns_max_dashboards_exceeded(self, api, monkeypatch):
        monkeypatch.setattr(api.repo, "count_dashboards", lambda t, u: 100)
        status, body = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        assert status == 400
        assert body["error"]["code"] == "MAX_DASHBOARDS_EXCEEDED"


class TestCopyFromGoverning:
    def test_copy_from_tenant_standard_stamps_source(self, api):
        widgets = [{"id": "ts-w", "type": "favorites", "config": {}}]
        _seed_tenant_standard(api.ddb, version=3, widgets=widgets)

        status, body = _resolve(
            api.app,
            _event("POST", "/dashboards", body={"name": "Copy", "copyFrom": "tenant-standard"}),
        )
        assert status == 201
        data = body["data"]
        assert data["source"]["type"] == "tenant-standard"
        assert data["source"]["version"] == 3
        assert [w["id"] for w in data["widgets"]] == ["ts-w"]

    def test_copy_from_missing_tenant_standard_returns_404(self, api):
        status, body = _resolve(
            api.app,
            _event("POST", "/dashboards", body={"name": "Copy", "copyFrom": "tenant-standard"}),
        )
        assert status == 404

    def test_reset_restamps_source_version(self, api):
        _seed_tenant_standard(api.ddb, version=3)
        _, created = _resolve(
            api.app,
            _event(
                "POST",
                "/dashboards",
                body={"name": "Copy", "copyFrom": "tenant-standard", "setDefault": True},
            ),
        )
        dashboard_id = created["data"]["dashboardId"]
        _seed_tenant_standard(api.ddb, version=5)

        status, body = _resolve(api.app, _event("POST", "/dashboards/reset"))
        assert status == 200
        assert body["data"]["source"]["version"] == 5
        assert body["data"]["dashboardId"] == dashboard_id

        # Adopt clears the banner.
        _, active = _resolve(api.app, _event("GET", "/dashboards/active"))
        assert active["data"]["governingUpdate"] is None

        layout_event = next(e for e in api.events if type(e).__name__ == "DashboardLayoutUpdated")
        assert layout_event.action == "reset"


class TestDeleteAndSetDefaultEnforcement:
    """F4.7/F4.8: DELETE and set-default are blocked when customization is disabled."""

    def test_delete_forbidden_when_tenant_disables_customization(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        _seed_tenant_standard(api.ddb, allow_uc=False)

        status, body = _resolve(api.app, _event("DELETE", f"/dashboards/{dashboard_id}"))
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"

        # Dashboard is still present (retained-inert).
        get_status, _ = _resolve(api.app, _event("GET", f"/dashboards/{dashboard_id}"))
        assert get_status == 200

    def test_delete_forbidden_when_platform_disables_customization(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        _seed_platform_default(api.ddb, allow_uc=False)

        status, body = _resolve(api.app, _event("DELETE", f"/dashboards/{dashboard_id}"))
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"

    def test_set_default_forbidden_when_tenant_disables_customization(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        _seed_tenant_standard(api.ddb, allow_uc=False)

        status, body = _resolve(api.app, _event("POST", f"/dashboards/{dashboard_id}/set-default"))
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"

    def test_set_default_forbidden_when_platform_disables_customization(self, api):
        _, created = _resolve(api.app, _event("POST", "/dashboards", body=_VALID_BODY))
        dashboard_id = created["data"]["dashboardId"]
        _seed_platform_default(api.ddb, allow_uc=False)

        status, body = _resolve(api.app, _event("POST", f"/dashboards/{dashboard_id}/set-default"))
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"


class TestLayoutValidationDetails:
    """F2.2: INVALID_LAYOUT and MAX_WIDGETS_EXCEEDED responses carry field-level details."""

    def test_invalid_layout_response_includes_details(self, api):
        body_in = {
            "name": "Bad",
            "widgets": [{"id": "w-1", "type": "bogus-widget", "config": {}}],
            "layouts": {"lg": []},
        }
        status, body = _resolve(api.app, _event("POST", "/dashboards", body=body_in))
        assert status == 400
        assert body["error"]["code"] == "INVALID_LAYOUT"
        assert "details" in body["error"]
        details = body["error"]["details"]
        assert isinstance(details, list)
        assert len(details) >= 1
        assert "field" in details[0]
        assert "message" in details[0]

    def test_max_widgets_exceeded_response_includes_details(self, api):
        body_in = {
            "name": "Big",
            "widgets": [{"id": f"w-{i}", "type": "favorites", "config": {}} for i in range(21)],
            "layouts": {"lg": []},
        }
        status, body = _resolve(api.app, _event("POST", "/dashboards", body=body_in))
        assert status == 400
        assert body["error"]["code"] == "MAX_WIDGETS_EXCEEDED"
        assert "details" in body["error"]
        details = body["error"]["details"]
        assert isinstance(details, list)
        assert len(details) >= 1
        assert "field" in details[0]
        assert "message" in details[0]
