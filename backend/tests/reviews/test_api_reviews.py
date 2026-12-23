"""API tests for the review CRUD + lifecycle routes (F1/F3/F8).

Drives the real ``APIGatewayRestResolver`` handler end-to-end against a moto
table. Cross-domain/async collaborators (scheduler, SFN callback, event
publisher, search gateway, asset gateway) are patched so the tests exercise the
route logic + DynamoDB writes deterministically.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from tests.reviews.conftest import TABLE_NAME


@pytest.fixture
def api(reviews_table, monkeypatch, lambda_ctx):
    """Import the handler with env + collaborators wired to the moto table."""
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("REVIEWS_INDEX", "reviews-0001")
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "x")
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")

    import deps
    import handler
    from infra.repositories import ReviewRepository

    # Bind the repository to the moto resource for every request.
    def _repo(tenant_id=None):
        from shared_utilities.request_context import get_request_context

        ctx = get_request_context()
        return ReviewRepository(
            TABLE_NAME, tenant_id or ctx.tenant_id, dynamodb_resource=reviews_table
        )

    monkeypatch.setattr(deps, "get_repository", _repo)

    # Scheduler / SFN callback / event publisher are side-effect stubs.
    sched = MagicMock()
    sched.create_review_schedules.return_value = ("tref", "sref")
    sched.replace_both.return_value = ("tref2", "sref2")
    monkeypatch.setattr(deps, "get_scheduler", lambda: sched)

    monkeypatch.setattr(deps.EventPublisher, "publish", lambda self, event: None)

    import service  # noqa: F401  (ensure module cached under same name)

    return handler.handler, lambda_ctx, sched


def _event(method, path, *, body=None, claims=None, path_params=None, query=None, headers=None):
    base_claims = {"custom:tenant_id": "tenant-A", "sub": "creator", "custom:permissions": ""}
    if claims:
        base_claims.update(claims)
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json", **(headers or {})},
        "pathParameters": path_params or {},
        "queryStringParameters": query,
        "requestContext": {"authorizer": {"claims": base_claims}, "requestId": "req-1"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _perms(*perms) -> dict:
    return {"custom:permissions": ",".join(perms)}


def _seed_type(reviews_table, type_id="general"):
    from domain.models import ChecklistItem, ReviewType
    from infra.repositories import ReviewRepository

    repo = ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)
    repo.put_review_type(
        ReviewType(
            type_id=type_id,
            tenant_id="tenant-A",
            name="General",
            default_sla_hours=24.0,
            checklist_items=[
                ChecklistItem(id="c1", label="Colour"),
                ChecklistItem(id="c2", label="Audio"),
            ],
        )
    )
    return repo


#: A dueAt the API will accept, computed rather than written down.
#:
#: A literal future date is a time bomb: this file asserted against
#: ``2026-09-01T00:00:00Z``, which passed until that instant arrived and then failed on
#: every run afterwards with "dueAt must be in the future" — red CI caused by the clock,
#: not by a change. Note the asymmetry: the negative case in
#: ``test_update_review_rejects_past_due_at`` can safely hardcode ``2020-01-01`` because
#: a past date stays past. Only future ones have to be derived from now.
#:
#: Matches the convention already used in ``tests/auth/test_api_keys_api.py``.
FUTURE_DUE_AT = (datetime.now(UTC) + timedelta(days=180)).isoformat().replace("+00:00", "Z")


def _create_body(**over):
    body = {
        "title": "Review the cut",
        "typeId": "general",
        "assets": [{"assetId": "a1"}],
        "assignees": ["reviewer-1"],
        "priority": "normal",
    }
    body.update(over)
    return body


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_review_returns_201_and_strips_step_token(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    event = _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create"))
    resp = handler(event, ctx)
    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["reviewId"].startswith("rev_")
    assert data["status"] == "pending"
    # The bearer token is never in a response.
    assert "stepToken" not in data
    assert "timeoutScheduleRef" not in data


def test_create_with_a_builtin_type_on_a_fresh_tenant(api, reviews_table):
    """No one has listed /reviews/types yet, so the built-ins are not materialized.

    Creating a review with ``general`` used to fail REVIEW_TYPE_NOT_FOUND until
    someone opened the review-types page.
    """
    handler, ctx, _ = api
    event = _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create"))
    resp = handler(event, ctx)
    assert resp["statusCode"] == 201, resp["body"]


def test_create_missing_permission_forbidden(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    event = _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:read"))
    resp = handler(event, ctx)
    assert resp["statusCode"] == 403


def test_create_duplicate_returns_409_with_existing_ids(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    body = _create_body()
    first = handler(_event("POST", "/reviews", body=body, claims=_perms("reviews:create")), ctx)
    assert first["statusCode"] == 201
    # Second identical create (no allowDuplicate) → 409 DUPLICATE_REVIEW.
    second = handler(_event("POST", "/reviews", body=body, claims=_perms("reviews:create")), ctx)
    assert second["statusCode"] == 409
    err = json.loads(second["body"])["error"]
    assert err["code"] == "DUPLICATE_REVIEW"


def test_create_allow_duplicate_succeeds(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    body = _create_body()
    handler(_event("POST", "/reviews", body=body, claims=_perms("reviews:create")), ctx)
    retry = handler(
        _event(
            "POST",
            "/reviews",
            body=_create_body(allowDuplicate=True),
            claims=_perms("reviews:create"),
        ),
        ctx,
    )
    assert retry["statusCode"] == 201


# ---------------------------------------------------------------------------
# Get / participation-rule access
# ---------------------------------------------------------------------------


def test_get_review_creator_can_read(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    created = handler(
        _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
    )
    review_id = json.loads(created["body"])["data"]["reviewId"]

    resp = handler(
        _event(
            "GET",
            f"/reviews/{review_id}",
            claims=_perms("reviews:read"),
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["reviewId"] == review_id
    # Wire contract: assets are camelCase all the way down — the workspace
    # viewer reads `assets[0].assetId`, so a snake_case leak breaks playback.
    assert data["assets"], "assets missing from the detail payload"
    assert "assetId" in data["assets"][0]
    assert "asset_id" not in data["assets"][0]


def test_get_review_non_participant_forbidden(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    created = handler(
        _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
    )
    review_id = json.loads(created["body"])["data"]["reviewId"]

    resp = handler(
        _event(
            "GET",
            f"/reviews/{review_id}",
            claims={"sub": "stranger", **_perms("reviews:read")},
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 403


def test_get_missing_review_404(api, reviews_table):
    handler, ctx, _ = api
    resp = handler(
        _event(
            "GET",
            "/reviews/rev_missing",
            claims=_perms("reviews:read"),
            path_params={"review_id": "rev_missing"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 404
    assert json.loads(resp["body"])["error"]["code"] == "REVIEW_NOT_FOUND"


# ---------------------------------------------------------------------------
# Update / cancel
# ---------------------------------------------------------------------------


def test_update_metadata_bumps_and_returns(api, reviews_table):
    handler, ctx, sched = api
    _seed_type(reviews_table)
    created = handler(
        _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
    )
    review_id = json.loads(created["body"])["data"]["reviewId"]

    resp = handler(
        _event(
            "PUT",
            f"/reviews/{review_id}",
            body={"priority": "urgent", "dueAt": FUTURE_DUE_AT},
            claims=_perms("reviews:update"),
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["priority"] == "urgent"
    # due-date change replaces both schedules.
    sched.replace_both.assert_called_once()


def test_cancel_by_creator_204(api, reviews_table):
    handler, ctx, sched = api
    _seed_type(reviews_table)
    created = handler(
        _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
    )
    review_id = json.loads(created["body"])["data"]["reviewId"]

    resp = handler(
        _event(
            "DELETE",
            f"/reviews/{review_id}",
            body={"reason": "no longer needed"},
            claims=_perms("reviews:create"),
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 204
    sched.delete_both.assert_called_once()


def test_cancel_non_creator_without_delete_forbidden(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    created = handler(
        _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
    )
    review_id = json.loads(created["body"])["data"]["reviewId"]

    resp = handler(
        _event(
            "DELETE",
            f"/reviews/{review_id}",
            claims={"sub": "stranger", **_perms("reviews:read")},
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 403


# ---------------------------------------------------------------------------
# List (projection-backed) — search gateway patched
# ---------------------------------------------------------------------------


def test_list_reviews_requested_by_me(api, reviews_table, monkeypatch):
    handler, ctx, _ = api
    from infra import search_gateway

    captured = {}

    def _fake_search(ctx_arg, *, request_filters, page_size, cursor=None, free_text=None, **_):
        captured["filters"] = request_filters
        return {"items": [{"review_id": "rev_1", "tenant_id": "tenant-A"}], "next_cursor": None}

    monkeypatch.setattr(search_gateway, "search_reviews", _fake_search)
    resp = handler(
        _event("GET", "/reviews", claims=_perms("reviews:list"), query={"requestedBy": "me"}),
        ctx,
    )
    assert resp["statusCode"] == 200
    assert captured["filters"]["requested_by"] == "creator"


def test_identity_list_carries_group_counts_and_passes_the_group_filter(
    api, reviews_table, monkeypatch
):
    handler, ctx, _ = api
    from infra import search_gateway

    captured = {}

    def _fake_search(ctx_arg, *, request_filters, **_):
        captured["filters"] = request_filters
        return {"items": [], "next_cursor": None}

    monkeypatch.setattr(search_gateway, "search_reviews", _fake_search)
    monkeypatch.setattr(
        search_gateway,
        "proposal_group_counts",
        lambda *a, **k: {"voice": 12, "face": 8, "name": 5, "evidence": 0},
    )
    resp = handler(
        _event(
            "GET",
            "/reviews",
            claims=_perms("reviews:list"),
            query={
                "type": "identity",
                "status": "pending",
                "proposalGroup": "voice",
                "include": "proposalGroups",
            },
        ),
        ctx,
    )
    assert resp["statusCode"] == 200
    assert captured["filters"]["proposal_group"] == "voice"
    meta = json.loads(resp["body"])["meta"]
    assert meta["proposalGroups"] == {"voice": 12, "face": 8, "name": 5, "evidence": 0}


def test_identity_list_computes_no_group_counts_unless_asked(api, reviews_table, monkeypatch):
    handler, ctx, _ = api
    from infra import search_gateway

    monkeypatch.setattr(
        search_gateway, "search_reviews", lambda *a, **k: {"items": [], "next_cursor": None}
    )

    def _must_not_run(*a, **k):
        raise AssertionError("a plain page of the list must not pay for the counts")

    monkeypatch.setattr(search_gateway, "proposal_group_counts", _must_not_run)
    resp = handler(
        _event(
            "GET",
            "/reviews",
            claims=_perms("reviews:list"),
            query={"type": "identity", "status": "pending"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200
    assert "proposalGroups" not in json.loads(resp["body"])["meta"]


def test_list_of_another_type_carries_no_group_counts(api, reviews_table, monkeypatch):
    handler, ctx, _ = api
    from infra import search_gateway

    monkeypatch.setattr(
        search_gateway, "search_reviews", lambda *a, **k: {"items": [], "next_cursor": None}
    )

    def _must_not_run(*a, **k):
        raise AssertionError("group counts are for the identity listing only")

    monkeypatch.setattr(search_gateway, "proposal_group_counts", _must_not_run)
    resp = handler(
        _event(
            "GET",
            "/reviews",
            claims=_perms("reviews:list"),
            query={"type": "editorial", "include": "proposalGroups"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200
    assert "proposalGroups" not in json.loads(resp["body"])["meta"]


def test_identity_list_survives_a_counts_outage(api, reviews_table, monkeypatch):
    handler, ctx, _ = api
    from domain.errors import SearchUnavailableError
    from infra import search_gateway

    monkeypatch.setattr(
        search_gateway, "search_reviews", lambda *a, **k: {"items": [], "next_cursor": None}
    )

    def _down(*a, **k):
        raise SearchUnavailableError("down")

    monkeypatch.setattr(search_gateway, "proposal_group_counts", _down)
    resp = handler(
        _event(
            "GET",
            "/reviews",
            claims=_perms("reviews:list"),
            query={"type": "identity", "include": "proposalGroups"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200
    assert "proposalGroups" not in json.loads(resp["body"])["meta"]


def _captured_list_filters(api, monkeypatch, query):
    handler, ctx, _ = api
    from infra import search_gateway

    captured = {}

    def _fake_search(ctx_arg, *, request_filters, **_):
        captured["filters"] = request_filters
        return {"items": [], "next_cursor": None}

    monkeypatch.setattr(search_gateway, "search_reviews", _fake_search)
    resp = handler(_event("GET", "/reviews", claims=_perms("reviews:list"), query=query), ctx)
    return resp, captured.get("filters")


def test_list_status_takes_one_status_or_a_list(api, reviews_table, monkeypatch):
    resp, filters = _captured_list_filters(api, monkeypatch, {"status": "pending"})
    assert resp["statusCode"] == 200
    assert filters["statuses"] == ["pending"]

    resp, filters = _captured_list_filters(
        api, monkeypatch, {"status": "approved, rejected,cancelled"}
    )
    assert resp["statusCode"] == 200
    assert filters["statuses"] == ["approved", "rejected", "cancelled"]

    resp, filters = _captured_list_filters(api, monkeypatch, {})
    assert filters["statuses"] == []


def test_an_unknown_list_status_is_refused(api, reviews_table, monkeypatch):
    resp, _ = _captured_list_filters(api, monkeypatch, {"status": "pending,finished"})
    assert resp["statusCode"] == 422
    assert "finished" in json.loads(resp["body"])["error"]["message"]


def test_list_assignee_me_is_the_caller(api, reviews_table, monkeypatch):
    resp, filters = _captured_list_filters(api, monkeypatch, {"assignee": "me"})
    assert resp["statusCode"] == 200
    assert filters["assignee_user"] == "creator"
    assert filters["unassigned"] is False


def test_list_assignee_unassigned(api, reviews_table, monkeypatch):
    resp, filters = _captured_list_filters(api, monkeypatch, {"assignee": "unassigned"})
    assert resp["statusCode"] == 200
    assert filters["assignee_user"] is None
    assert filters["unassigned"] is True


def test_an_unknown_list_assignee_is_refused(api, reviews_table, monkeypatch):
    resp, _ = _captured_list_filters(api, monkeypatch, {"assignee": "someone-else"})
    assert resp["statusCode"] == 422


def test_an_unknown_proposal_group_is_refused(api, reviews_table, monkeypatch):
    handler, ctx, _ = api
    resp = handler(
        _event(
            "GET",
            "/reviews",
            claims=_perms("reviews:list"),
            query={"type": "identity", "proposalGroup": "nope"},
        ),
        ctx,
    )
    # A closed set, so a typo is a validation error rather than an empty page.
    assert resp["statusCode"] == 422


def test_list_requested_by_other_requires_admin(api, reviews_table, monkeypatch):
    handler, ctx, _ = api
    from infra import search_gateway

    monkeypatch.setattr(
        search_gateway, "search_reviews", lambda *a, **k: {"items": [], "next_cursor": None}
    )
    resp = handler(
        _event(
            "GET",
            "/reviews",
            claims=_perms("reviews:list"),
            query={"requestedBy": "someone-else"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 403


# ---------------------------------------------------------------------------
# Resubmit
# ---------------------------------------------------------------------------


def test_resubmit_increments_cycle(api, reviews_table, monkeypatch):
    handler, ctx, sched = api
    repo = _seed_type(reviews_table)

    created = handler(
        _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
    )
    review_id = json.loads(created["body"])["data"]["reviewId"]

    # Move to changes_requested so a resubmit is meaningful.
    from domain.models import ReviewStatus

    review = repo.get_review(review_id)
    repo.transition_status(
        review, new_status=ReviewStatus.CHANGES_REQUESTED, now_iso="2026-07-22T00:00:00Z"
    )

    resp = handler(
        _event(
            "POST",
            f"/reviews/{review_id}/resubmit",
            body={"notes": "fixed it"},
            claims=_perms("reviews:create"),
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["revisionCycle"] == 1
    assert data["status"] == "pending"


# ---------------------------------------------------------------------------
# Regression: checklist persistence + due-date-future validation
# ---------------------------------------------------------------------------


def _create_assigned_review(handler, ctx, reviews_table):
    _seed_type(reviews_table)
    resp = handler(
        _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")),
        ctx,
    )
    assert resp["statusCode"] == 201
    return json.loads(resp["body"])["data"]["reviewId"]


def test_put_checklist_persists_state_on_review(api, reviews_table):
    """Checklist ticks persist with the review record across reads."""
    handler, ctx, _ = api
    review_id = _create_assigned_review(handler, ctx, reviews_table)

    put = _event(
        "PUT",
        f"/reviews/{review_id}/checklist",
        body={"checklist": [{"itemId": "c1", "checked": True}]},
        claims={"sub": "reviewer-1", **_perms("reviews:decide")},
        path_params={"review_id": review_id},
    )
    resp = handler(put, ctx)
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["checklist"][0]["itemId"] == "c1"
    assert data["checklist"][0]["checked"] is True
    assert data["checklist"][0]["checkedBy"] == "reviewer-1"

    # Survives an independent read (persisted, not client-state).
    get = _event(
        "GET",
        f"/reviews/{review_id}",
        claims={"sub": "reviewer-1", **_perms("reviews:read")},
        path_params={"review_id": review_id},
    )
    got = json.loads(handler(get, ctx)["body"])["data"]
    assert got["checklist"][0]["checked"] is True


def test_put_checklist_requires_assignee(api, reviews_table):
    handler, ctx, _ = api
    review_id = _create_assigned_review(handler, ctx, reviews_table)
    put = _event(
        "PUT",
        f"/reviews/{review_id}/checklist",
        body={"checklist": [{"itemId": "c1", "checked": True}]},
        claims={"sub": "bystander", **_perms("reviews:decide")},
        path_params={"review_id": review_id},
    )
    resp = handler(put, ctx)
    assert resp["statusCode"] == 403


def test_update_review_rejects_past_due_at(api, reviews_table):
    """A dueAt in the past is a 422, not a silently-armed schedule."""
    handler, ctx, _ = api
    review_id = _create_assigned_review(handler, ctx, reviews_table)
    put = _event(
        "PUT",
        f"/reviews/{review_id}",
        body={"dueAt": "2020-01-01T00:00:00Z"},
        claims=_perms("reviews:update"),
        path_params={"review_id": review_id},
    )
    resp = handler(put, ctx)
    assert resp["statusCode"] == 422
    assert json.loads(resp["body"])["error"]["code"] == "VALIDATION_ERROR"


def test_detail_includes_decisions_and_change_requests(api, reviews_table):
    """The detail read carries decisions[] + changeRequests[]."""
    handler, ctx, _ = api
    review_id = _create_assigned_review(handler, ctx, reviews_table)
    get = _event(
        "GET",
        f"/reviews/{review_id}",
        claims=_perms("reviews:read"),
        path_params={"review_id": review_id},
    )
    data = json.loads(handler(get, ctx)["body"])["data"]
    assert data["decisions"] == []
    assert data["changeRequests"] == []


def test_subject_refs_ride_the_canonical_wire_shape(api, reviews_table):
    """A subject's ref, provenance and pins are platform refs: create and detail both
    answer ``assetId`` / ``timeRange`` / ``rowId``, never the model's attribute names
    (the workspace keys subjects by ``refKey(ref)``)."""
    handler, ctx, _ = api
    _seed_type(reviews_table)
    ref = {
        "kind": "asset_segment",
        "assetId": "a1",
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 7340, "rate": 1000},
                "duration": {"value": 3109, "rate": 1000},
            },
        },
    }
    subject = {
        "ref": ref,
        "label": "Fishing boats",
        "provenance": [{"namespace": "audio.transcript", "version": 1, "rowId": "row-2"}],
        "metadata": {"include": "all", "versions": {"audio.transcript": 1}},
    }
    created = handler(
        _event(
            "POST",
            "/reviews",
            body=_create_body(assets=[{"assetId": "a1", "subjects": [subject]}]),
            claims=_perms("reviews:create"),
        ),
        ctx,
    )
    assert created["statusCode"] == 201, created["body"]
    review_id = json.loads(created["body"])["data"]["reviewId"]
    got = handler(
        _event(
            "GET",
            f"/reviews/{review_id}",
            claims=_perms("reviews:read"),
            path_params={"review_id": review_id},
        ),
        ctx,
    )
    for resp in (created, got):
        wire = json.loads(resp["body"])["data"]["assets"][0]["subjects"][0]
        assert wire["ref"]["assetId"] == "a1" and "asset_id" not in wire["ref"]
        assert set(wire["ref"]["extent"]["timeRange"]) == {"start_time", "duration"}
        assert wire["provenance"] == [
            {"namespace": "audio.transcript", "version": 1, "rowId": "row-2"}
        ]
        assert wire["metadata"]["versions"] == {"audio.transcript": 1}


# ---------------------------------------------------------------------------
# Viewer capabilities on the detail read (UX: disabled controls with a reason)
# ---------------------------------------------------------------------------


def test_detail_reports_the_callers_capabilities(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    created = handler(
        _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
    )
    review_id = json.loads(created["body"])["data"]["reviewId"]

    def viewer(sub, *perms):
        resp = handler(
            _event(
                "GET",
                f"/reviews/{review_id}",
                claims={"sub": sub, **_perms(*perms)},
                path_params={"review_id": review_id},
            ),
            ctx,
        )
        assert resp["statusCode"] == 200
        return json.loads(resp["body"])["data"]["viewer"]

    # The requester sees why they cannot decide; the assignee may.
    requester = viewer("creator", "reviews:read", "reviews:decide", "reviews:assign")
    assert requester["decide"] == {"allowed": False, "reason": "requester"}
    assert requester["reassign"] == {"allowed": True, "reason": None}
    assignee = viewer("reviewer-1", "reviews:read", "reviews:decide")
    assert assignee["decide"] == {"allowed": True, "reason": None}
    assert assignee["skip"] == {"allowed": True, "reason": None}
    assert assignee["reassign"] == {"allowed": False, "reason": "no_permission"}


# ---------------------------------------------------------------------------
# GET /reviews/directory — people + teams for non-admin pickers
# ---------------------------------------------------------------------------


def test_directory_returns_names_without_user_admin(api, monkeypatch):
    handler, ctx, _ = api
    from routes import directory as route

    route._cache.clear()
    calls = []

    def users(tenant_id, *, source_service):
        calls.append((tenant_id, source_service))
        return [
            {"userId": "u2", "givenName": "Zed", "familyName": "Z", "email": "z@x", "role": "x"},
            {"userId": "u1", "email": "ada@x"},
        ]

    monkeypatch.setattr(route, "list_tenant_users", users)
    monkeypatch.setattr(
        route, "list_tenant_teams", lambda t, *, source_service: [{"teamId": "t1", "name": "Ed"}]
    )
    resp = handler(_event("GET", "/reviews/directory", claims=_perms("reviews:read")), ctx)
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    # Name only (no role or other user fields), sorted, email fallback for a nameless user.
    assert data["users"] == [
        {"id": "u1", "displayName": "ada@x", "email": "ada@x"},
        {"id": "u2", "displayName": "Zed Z", "email": "z@x"},
    ]
    assert data["teams"] == [{"id": "t1", "name": "Ed"}]
    # Read on the service's own identity, scoped to the caller's tenant.
    assert calls == [("tenant-A", "reviews-service")]

    # Cached per tenant: a second read makes no directory call.
    handler(_event("GET", "/reviews/directory", claims=_perms("reviews:read")), ctx)
    assert len(calls) == 1


def test_directory_failure_is_503_not_an_empty_list(api, monkeypatch):
    handler, ctx, _ = api
    from routes import directory as route

    route._cache.clear()
    monkeypatch.setattr(route, "list_tenant_users", lambda t, *, source_service: [])
    monkeypatch.setattr(route, "list_tenant_teams", lambda t, *, source_service: [])
    resp = handler(_event("GET", "/reviews/directory", claims=_perms("reviews:read")), ctx)
    assert resp["statusCode"] == 503
    # And the failure is not cached.
    assert "tenant-A" not in route._cache


# ---------------------------------------------------------------------------
# Queue work: create into a queue, claim, release, skip, reassign, move
# ---------------------------------------------------------------------------


@pytest.fixture
def published(api, monkeypatch):
    import deps

    events: list = []
    monkeypatch.setattr(deps.EventPublisher, "publish", lambda self, event: events.append(event))
    return events


def _kinds(events) -> list[str]:
    return [type(e).__name__ for e in events]


def _staff(reviews_table, queue_id="general", *, users=(), teams=()):
    from domain.models import Queue, QueueMember, QueueMemberKind
    from infra.repositories import ReviewRepository

    repo = ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)
    if repo.get_queue("tenant-A", queue_id) is None:
        repo.create_queue(Queue(queue_id=queue_id, tenant_id="tenant-A", name=queue_id))
    queue = repo.get_queue("tenant-A", queue_id)
    members = [
        QueueMember(queue_id=queue_id, tenant_id="tenant-A", member_id=m, kind=QueueMemberKind.USER)
        for m in users
    ] + [
        QueueMember(queue_id=queue_id, tenant_id="tenant-A", member_id=t, kind=QueueMemberKind.TEAM)
        for t in teams
    ]
    repo.replace_queue_members(
        queue, members, expected_version=queue.version, now_iso="2026-07-21T00:00:00Z"
    )
    return repo


def _create_queued(handler, ctx, **over) -> dict:
    body = _create_body(assignees=[], **over)
    resp = handler(_event("POST", "/reviews", body=body, claims=_perms("reviews:create")), ctx)
    assert resp["statusCode"] == 201, resp["body"]
    return json.loads(resp["body"])["data"]


_MEMBER = {"sub": "m1", "custom:permissions": "reviews:read,reviews:decide"}


def _post(handler, ctx, path, review_id, *, claims, body=None):
    path = path.format(review_id=review_id)
    return handler(
        _event("POST", path, body=body, claims=claims, path_params={"review_id": review_id}), ctx
    )


def test_create_with_only_a_queue_waits_unassigned_and_tells_its_members(
    api, reviews_table, published
):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, "legal", users=["m1", "m2"], teams=["qc"])
    data = _create_queued(handler, ctx, queueId="legal")
    assert (data["queueId"], data["assignees"], data["unassigned"]) == ("legal", [], True)
    queued = next(e for e in published if type(e).__name__ == "ReviewQueued")
    assert queued.queue_id == "legal" and sorted(queued.notify_user_ids) == ["m1", "m2"]
    assert "ReviewAssigned" not in _kinds(published)


def test_create_without_a_queue_uses_the_types_default(api, reviews_table):
    handler, ctx, _ = api
    data = _create_queued(handler, ctx, typeId="identity_merge")
    assert data["queueId"] == "identity"


def test_create_into_an_unknown_queue_is_refused(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    body = _create_body(assignees=[], queueId="nope")
    resp = handler(_event("POST", "/reviews", body=body, claims=_perms("reviews:create")), ctx)
    assert resp["statusCode"] == 404


def test_a_member_claims_then_releases(api, reviews_table, published):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, users=["m1"])
    review_id = _create_queued(handler, ctx)["reviewId"]

    resp = _post(handler, ctx, "/reviews/{review_id}/claim", review_id, claims=_MEMBER)
    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["assignees"] == ["m1"] and data["claim"]["userId"] == "m1"
    assert data["status"] == "in_progress"
    assert "ReviewClaimed" in _kinds(published)

    resp = _post(handler, ctx, "/reviews/{review_id}/release", review_id, claims=_MEMBER)
    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["assignees"] == [] and data.get("claim") is None and data["unassigned"] is True
    assert _kinds(published)[-2:] == ["ReviewReleased", "ReviewQueued"]


def test_a_team_member_can_claim(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, teams=["qc"])
    review_id = _create_queued(handler, ctx)["reviewId"]
    claims = {"sub": "t9", "custom:teams": "qc", "custom:permissions": "reviews:decide"}
    resp = _post(handler, ctx, "/reviews/{review_id}/claim", review_id, claims=claims)
    assert resp["statusCode"] == 200, resp["body"]


def test_a_second_claimant_gets_409_claim_taken(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, users=["m1", "m2"])
    review_id = _create_queued(handler, ctx)["reviewId"]
    assert (
        _post(handler, ctx, "/reviews/{review_id}/claim", review_id, claims=_MEMBER)["statusCode"]
        == 200
    )
    other = {**_MEMBER, "sub": "m2"}
    resp = _post(handler, ctx, "/reviews/{review_id}/claim", review_id, claims=other)
    assert resp["statusCode"] == 409
    assert json.loads(resp["body"])["error"]["code"] == "CLAIM_TAKEN"


def test_claiming_again_renews_the_holders_lease(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, users=["m1"])
    review_id = _create_queued(handler, ctx)["reviewId"]
    first = _post(handler, ctx, "/reviews/{review_id}/claim", review_id, claims=_MEMBER)
    again = _post(handler, ctx, "/reviews/{review_id}/claim", review_id, claims=_MEMBER)
    assert again["statusCode"] == 200, again["body"]
    before = json.loads(first["body"])["data"]["claim"]["expiresAt"]
    after = json.loads(again["body"])["data"]["claim"]["expiresAt"]
    assert after >= before


def test_a_non_member_cannot_claim(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, users=["m1"])
    review_id = _create_queued(handler, ctx)["reviewId"]
    stranger = {**_MEMBER, "sub": "x1"}
    resp = _post(handler, ctx, "/reviews/{review_id}/claim", review_id, claims=stranger)
    assert resp["statusCode"] == 403


def test_the_requester_cannot_claim_their_own_request(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, users=["creator"])
    review_id = _create_queued(handler, ctx)["reviewId"]
    me = {"sub": "creator", "custom:permissions": "reviews:decide"}
    resp = _post(handler, ctx, "/reviews/{review_id}/claim", review_id, claims=me)
    assert resp["statusCode"] == 403


def test_releasing_without_a_claim_is_refused(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, users=["m1"])
    review_id = _create_queued(handler, ctx)["reviewId"]
    resp = _post(handler, ctx, "/reviews/{review_id}/release", review_id, claims=_MEMBER)
    assert resp["statusCode"] == 403


def test_a_claimant_who_skips_returns_the_review_to_its_queue(api, reviews_table, published):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    repo = _staff(reviews_table, users=["m1"])
    review_id = _create_queued(handler, ctx)["reviewId"]
    _post(handler, ctx, "/reviews/{review_id}/claim", review_id, claims=_MEMBER)
    resp = _post(
        handler,
        ctx,
        "/reviews/{review_id}/skip",
        review_id,
        claims=_MEMBER,
        body={"reason": "busy"},
    )
    assert resp["statusCode"] == 204, resp["body"]
    after = repo.get_review(review_id)
    assert after.is_unassigned and after.claim_user_id is None
    assert _kinds(published)[-1] == "ReviewQueued"


def test_skip_by_one_of_two_assignees_leaves_the_other(api, reviews_table, published):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    body = _create_body(assignees=["r1", "r2"])
    resp = handler(_event("POST", "/reviews", body=body, claims=_perms("reviews:create")), ctx)
    review_id = json.loads(resp["body"])["data"]["reviewId"]
    published.clear()
    r1 = {"sub": "r1", "custom:permissions": "reviews:decide"}
    resp = _post(
        handler, ctx, "/reviews/{review_id}/skip", review_id, claims=r1, body={"reason": "conflict"}
    )
    assert resp["statusCode"] == 204, resp["body"]
    from infra.repositories import ReviewRepository

    repo = ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)
    assert repo.get_review(review_id).assignees == ["r2"]
    assert "ReviewQueued" not in _kinds(published)


def test_reassign_is_atomic_and_refuses_a_stale_version(api, reviews_table, published):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    created = json.loads(
        handler(
            _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
        )["body"]
    )["data"]
    review_id, version = created["reviewId"], created["version"]
    assigner = {"sub": "creator", "custom:permissions": "reviews:assign"}
    resp = _post(
        handler,
        ctx,
        "/reviews/{review_id}/reassign",
        review_id,
        claims=assigner,
        body={"assignees": ["reviewer-2"], "expectedVersion": version},
    )
    assert resp["statusCode"] == 200, resp["body"]
    assert json.loads(resp["body"])["data"]["assignees"] == ["reviewer-2"]
    reassigned = next(e for e in published if type(e).__name__ == "ReviewReassigned")
    assert (reassigned.from_assignees, reassigned.to_assignees) == (["reviewer-1"], ["reviewer-2"])

    stale = _post(
        handler,
        ctx,
        "/reviews/{review_id}/reassign",
        review_id,
        claims=assigner,
        body={"assignees": ["reviewer-3"], "expectedVersion": version},
    )
    assert stale["statusCode"] == 409


def test_a_member_cannot_reassign_to_themselves(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, users=["m1"])
    review_id = _create_queued(handler, ctx)["reviewId"]
    claims = {"sub": "m1", "custom:permissions": "reviews:assign,reviews:decide"}
    resp = _post(
        handler,
        ctx,
        "/reviews/{review_id}/reassign",
        review_id,
        claims=claims,
        body={"assignees": ["m1"]},
    )
    assert resp["statusCode"] == 403


def test_move_sends_the_review_unassigned_to_another_queue(api, reviews_table, published):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    _staff(reviews_table, "legal", users=["m2"])
    created = json.loads(
        handler(
            _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
        )["body"]
    )["data"]
    mover = {"sub": "creator", "custom:permissions": "reviews:assign"}
    resp = _post(
        handler,
        ctx,
        "/reviews/{review_id}/move",
        created["reviewId"],
        claims=mover,
        body={"queueId": "legal"},
    )
    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert (data["queueId"], data["assignees"]) == ("legal", [])
    assert _kinds(published)[-2:] == ["ReviewMoved", "ReviewQueued"]
    assert published[-1].notify_user_ids == ["m2"]


def test_move_to_an_unknown_queue_is_404(api, reviews_table):
    handler, ctx, _ = api
    _seed_type(reviews_table)
    created = json.loads(
        handler(
            _event("POST", "/reviews", body=_create_body(), claims=_perms("reviews:create")), ctx
        )["body"]
    )["data"]
    mover = {"sub": "creator", "custom:permissions": "reviews:assign"}
    resp = _post(
        handler,
        ctx,
        "/reviews/{review_id}/move",
        created["reviewId"],
        claims=mover,
        body={"queueId": "nope"},
    )
    assert resp["statusCode"] == 404
