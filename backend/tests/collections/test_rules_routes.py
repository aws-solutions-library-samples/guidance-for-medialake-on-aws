"""The rule routes through a resolver: shapes, statuses, errors and the item-release default."""

from __future__ import annotations

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.rules_service import SearchCallError
from routes import _runtime, rules

from shared_utilities import register_exception_handlers
from shared_utilities.request_context import RequestContext

from .items_support import CONTRIBUTOR, OWNER, STRANGER, VIEWER
from .rules_support import DOC, DOC2, C, RulesWorld
from .support import TENANT
from .test_items_routes import call, error_code


@pytest.fixture
def app():
    resolver = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(resolver)
    resolver.include_router(rules.router)
    return resolver


@pytest.fixture
def world(dynamodb, clock, monkeypatch):
    w = RulesWorld(dynamodb, clock)
    monkeypatch.setattr(rules, "service_for", lambda ctx: w.rules)
    return w


@pytest.fixture(autouse=True)
def as_user(monkeypatch):
    def pick(user_id: str, *permissions: str) -> None:
        ctx = RequestContext(tenant_id=TENANT, user_id=user_id, permissions=list(permissions))
        monkeypatch.setattr(rules, "get_current_context", lambda: ctx)
        monkeypatch.setattr(_runtime.container, "team_roles_for", lambda c: {})

    pick(OWNER)
    return pick


BASE = f"/collections/{C}/rules"


class TestRoutes:
    def test_create_answers_201_with_the_rule_in_backfilling(self, app, world):
        status, body = call(app, "POST", BASE, {"name": "Videos", "document": DOC})
        data = body["data"]
        assert status == 201
        assert data["state"] == "backfilling" and data["ruleVersion"] == 1
        assert data["document"] == DOC  # verbatim, keys untouched
        assert data["backfillId"] == "bf1" and data["savedMatchId"].startswith("sm_")
        assert data["collectionId"] == C and data["lastBackfill"] is None

    def test_list_shows_state_and_last_backfill(self, app, world):
        rule = world.new_rule()
        world.consumer().handle(
            "SavedMatchBackfillCompleted",
            {
                "tenant_id": TENANT,
                "owner_ref": world.ref(rule.rule_id),
                "backfillId": rule.backfill_id,
                "savedMatchVersion": 1,
                "hitCount": 0,
            },
        )
        status, body = call(app, "GET", BASE)
        (row,) = body["data"]["items"]
        assert status == 200 and row["state"] == "ready"
        assert row["lastBackfill"]["hitCount"] == 0 and row["lastBackfill"]["completedAt"]
        assert row["lastBackfill"]["inclusionCount"] == 0 and row["lastBackfill"]["drift"] == 0

    def test_list_shows_why_a_rule_failed_and_which_fields(self, app, world):
        rule = world.new_rule()
        world.consumer().handle(
            "SavedMatchFailed",
            {
                "tenant_id": TENANT,
                "owner_ref": world.ref(rule.rule_id),
                "savedMatchVersion": 1,
                "reason": "FIELD_REMOVED",
                "failedFields": ["media_type", "media_format"],
            },
        )
        _, body = call(app, "GET", BASE)
        (row,) = body["data"]["items"]
        assert row["state"] == "failed" and row["failureReason"] == "FIELD_REMOVED"
        assert row["failedFields"] == ["media_format", "media_type"]

    def test_patch_renames_and_changes_the_document(self, app, world):
        rule = world.new_rule()
        status, body = call(app, "PATCH", f"{BASE}/{rule.rule_id}", {"name": "Clips"})
        assert status == 200 and body["data"]["name"] == "Clips"
        status, body = call(
            app, "PATCH", f"{BASE}/{rule.rule_id}", {"document": DOC2, "expectedRuleVersion": 1}
        )
        assert status == 200 and body["data"]["ruleVersion"] == 2
        status, body = call(
            app, "PATCH", f"{BASE}/{rule.rule_id}", {"document": DOC, "expectedRuleVersion": 1}
        )
        assert status == 409 and error_code(body) == "VERSION_CONFLICT"

    def test_delete_defaults_to_keep_and_answers_202(self, app, world):
        rule = world.new_rule()
        status, body = call(app, "DELETE", f"{BASE}/{rule.rule_id}")
        assert status == 202 and body["data"]["state"] == "deleting"
        assert body["data"]["deleteItems"] == "keep"

    def test_delete_with_remove_and_a_bad_value(self, app, world):
        rule = world.new_rule()
        status, body = call(app, "DELETE", f"{BASE}/{rule.rule_id}", query={"items": "all"})
        assert status == 400 and error_code(body) == "VALIDATION_ERROR"
        status, body = call(app, "DELETE", f"{BASE}/{rule.rule_id}", query={"items": "remove"})
        assert status == 202 and body["data"]["deleteItems"] == "remove"

    def test_backfill_is_sync_now(self, app, world):
        rule = world.new_rule()
        status, body = call(app, "POST", f"{BASE}/{rule.rule_id}/backfill")
        assert status == 202 and body["data"]["backfillId"] == "bf2"
        assert body["data"]["state"] == "backfilling"

    def test_preview_forwards_and_stores_nothing(self, app, world):
        status, body = call(app, "POST", f"{BASE}/preview", {"document": DOC})
        assert status == 200 and body["data"] == {"target": "asset", "count": 12}
        assert world.rule_rows.list(C).items == []

    def test_search_validation_errors_are_validation_error_with_the_path(self, app, world):
        world.search.fail(
            "register",
            SearchCallError(
                400, "INVALID_RULE", "bad", [{"field": "match.field", "message": "unknown_field"}]
            ),
        )
        status, body = call(app, "POST", BASE, {"document": DOC})
        assert status == 400 and error_code(body) == "VALIDATION_ERROR"
        assert body["error"]["field"] == "match.field"
        assert body["error"]["details"]["violations"][0]["field"] == "match.field"

    def test_the_tenant_limit_keeps_searchs_code(self, app, world):
        world.search.fail(
            "register", SearchCallError(409, "SAVED_MATCH_LIMIT_EXCEEDED", "limit", {"limit": 500})
        )
        status, body = call(app, "POST", BASE, {"document": DOC})
        assert status == 409 and error_code(body) == "SAVED_MATCH_LIMIT_EXCEEDED"

    def test_a_failed_registration_is_a_201_with_the_reason(self, app, world):
        world.search.fail("register", SearchCallError(0, "UNAVAILABLE", "timed out"))
        status, body = call(app, "POST", BASE, {"document": DOC})
        assert status == 201 and body["data"]["state"] == "failed"
        assert "timed out" in body["data"]["error"]

    def test_the_twenty_first_rule(self, app, world):
        for _ in range(20):
            world.new_rule()
        status, body = call(app, "POST", BASE, {"document": DOC})
        assert status == 409 and error_code(body) == "RULE_LIMIT_EXCEEDED"

    def test_unknown_fields_and_a_missing_document_are_400(self, app, world):
        assert call(app, "POST", BASE, {"document": DOC, "bogus": 1})[0] == 400
        assert call(app, "POST", BASE, {"name": "x"})[0] == 400

    def test_unknown_rule_is_404(self, app, world):
        status, body = call(app, "DELETE", f"{BASE}/nope")
        assert status == 404 and error_code(body) == "RULE_NOT_FOUND"


class TestAccess:
    @pytest.mark.parametrize("user, status", [(CONTRIBUTOR, 403), (VIEWER, 403), (STRANGER, 404)])
    def test_writes_need_editor_access(self, app, world, as_user, user, status):
        as_user(user)
        assert call(app, "POST", BASE, {"document": DOC})[0] == status

    def test_a_viewer_lists(self, app, world, as_user):
        world.new_rule()
        as_user(VIEWER)
        assert call(app, "GET", BASE)[0] == 200
        as_user(STRANGER)
        assert call(app, "GET", BASE)[0] == 404


def test_the_route_permissions_are_declared():
    from auth.custom_authorizer.route_permissions import ROUTE_PERMISSIONS

    expected = {
        ("GET", "collections/*/rules"): "collections.rules:list",
        ("POST", "collections/*/rules"): "collections.rules:write",
        ("POST", "collections/*/rules/preview"): "collections.rules:list",
        ("PATCH", "collections/*/rules/*"): "collections.rules:write",
        ("DELETE", "collections/*/rules/*"): "collections.rules:write",
        ("POST", "collections/*/rules/*/backfill"): "collections.rules:write",
        ("POST", "search/saved-matches/preview"): "search.saved-matches:write",
    }
    for route, permission in expected.items():
        assert ROUTE_PERMISSIONS[route] == permission
