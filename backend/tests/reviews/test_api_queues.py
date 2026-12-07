"""API tests for the queue routes.

Queues hold work: a review's queue row is read authoritatively from GSI2 (moto). These
tests cover visibility (admins and members only), Next (claims the first takeable
review, skipping the caller's own requests and claimed reviews; ``{}`` when there is
nothing), queue CRUD with system guards and version checks, and member replacement
checked against the directory.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from tests.reviews.conftest import TABLE_NAME


@pytest.fixture
def env(reviews_table, monkeypatch):
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("REVIEWS_INDEX", "reviews-0001")
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "x")
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")

    import deps
    from infra.repositories import ReviewRepository

    def _repo(tenant_id=None):
        from shared_utilities.request_context import get_request_context

        ctx = get_request_context()
        return ReviewRepository(
            TABLE_NAME, tenant_id or ctx.tenant_id, dynamodb_resource=reviews_table
        )

    monkeypatch.setattr(deps, "get_repository", _repo)
    monkeypatch.setattr(deps, "get_scheduler", lambda: MagicMock())
    monkeypatch.setattr(deps.EventPublisher, "publish", lambda self, event: None)

    from infra import search_gateway

    # Counts and summaries are advisory; keep the tests off OpenSearch.
    monkeypatch.setattr(
        search_gateway,
        "badge_counts",
        lambda ctx, *, queue_ids, filters, member_queue_ids=None: {
            "queues": {q: {"open": 0, "unassigned": 0, "overdue": 0} for q in queue_ids},
            "filters": {},
        },
    )
    monkeypatch.setattr(search_gateway, "summary", lambda *a, **k: None)

    from routes import queues as queue_routes

    monkeypatch.setattr(
        queue_routes,
        "build_directory",
        lambda tenant_id: {
            "users": [{"id": u} for u in ("m1", "m2", "reviewer-1")],
            "teams": [{"id": "qc"}],
        },
    )
    return reviews_table


@pytest.fixture
def handler_fn(env, lambda_ctx):
    import handler

    return handler.handler, lambda_ctx


def _repo(reviews_table):
    from infra.repositories import ReviewRepository

    return ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)


def _repo(reviews_table):
    from infra.repositories import ReviewRepository

    return ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)


def _seed(
    reviews_table,
    review_id,
    *,
    queue="general",
    assignees=(),
    priority="normal",
    due_at="2999-01-01T00:00:00Z",
    created_by="creator",
):
    from domain.models import Priority, Review, ReviewAsset

    _repo(reviews_table).create_review(
        Review(
            review_id=review_id,
            tenant_id="tenant-A",
            title=review_id,
            type_id="general",
            queue_id=queue,
            priority=Priority(priority),
            assignees=list(assignees),
            assets=[ReviewAsset(asset_id="a1")],
            due_at=due_at,
            version=1,
            created_by=created_by,
            created_at="2026-07-22T00:00:00Z",
        )
    )


def _staff(reviews_table, queue_id="general", *, users=(), teams=()):
    from domain.models import Queue, QueueMember, QueueMemberKind

    repo = _repo(reviews_table)
    if repo.get_queue("tenant-A", queue_id) is None:
        repo.create_queue(Queue(queue_id=queue_id, tenant_id="tenant-A", name=queue_id.title()))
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


def _event(method, path, *, claims=None, query=None, path_params=None, body=None):
    base_claims = {
        "custom:tenant_id": "tenant-A",
        "sub": "reviewer-1",
        "custom:permissions": "reviews:read",
    }
    if claims:
        base_claims.update(claims)
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": query,
        "requestContext": {"authorizer": {"claims": base_claims}, "requestId": "req-1"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _data(resp):
    return json.loads(resp["body"])["data"]


_ADMIN = {"custom:permissions": "reviews:read,reviews:admin,reviews:decide"}
_MEMBER = {"sub": "m1", "custom:permissions": "reviews:read,reviews:decide"}


# ---------------------------------------------------------------------------
# Listing and visibility
# ---------------------------------------------------------------------------


def test_admins_see_the_seeded_queues_unstaffed(handler_fn):
    handler, ctx = handler_fn
    resp = handler(_event("GET", "/reviews/queues", claims=_ADMIN), ctx)
    assert resp["statusCode"] == 200
    items = _data(resp)["items"]
    assert [q["queueId"] for q in items] == ["general", "identity"]
    assert all(q["isSystem"] and q["members"] == [] for q in items)
    assert items[0]["counts"] == {"open": 0, "unassigned": 0, "overdue": 0}


def test_a_non_member_sees_no_queues_and_a_member_sees_theirs(handler_fn, env):
    handler, ctx = handler_fn
    assert _data(handler(_event("GET", "/reviews/queues"), ctx))["items"] == []
    _staff(env, "identity", teams=["qc"])
    claims = {"custom:teams": "qc"}
    items = _data(handler(_event("GET", "/reviews/queues", claims=claims), ctx))["items"]
    assert [(q["queueId"], q["isMember"]) for q in items] == [("identity", True)]


def test_a_queue_the_caller_cannot_see_is_404(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, "legal", users=["m2"])
    resp = handler(_event("GET", "/reviews/queues/legal", path_params={"queue_id": "legal"}), ctx)
    assert resp["statusCode"] == 404
    assert json.loads(resp["body"])["error"]["code"] == "QUEUE_NOT_FOUND"


def test_queue_reviews_lists_its_reviews_and_filters_unassigned(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, users=["m1"])
    _seed(env, "r1", assignees=["reviewer-1"])
    _seed(env, "r2")
    path = "/reviews/queues/general/reviews"
    every = handler(_event("GET", path, claims=_MEMBER, path_params={"queue_id": "general"}), ctx)
    assert every["statusCode"] == 200, every["body"]
    assert {r["reviewId"] for r in _data(every)["items"]} == {"r1", "r2"}
    waiting = handler(
        _event(
            "GET",
            path,
            claims=_MEMBER,
            path_params={"queue_id": "general"},
            query={"assigned": "false"},
        ),
        ctx,
    )
    assert [r["reviewId"] for r in _data(waiting)["items"]] == ["r2"]


# ---------------------------------------------------------------------------
# Next: claim the first takeable review
# ---------------------------------------------------------------------------


def _next(handler, ctx, queue_id="general", claims=_MEMBER):
    path = f"/reviews/queues/{queue_id}/next"
    return handler(_event("POST", path, claims=claims, path_params={"queue_id": queue_id}), ctx)


def test_next_on_an_empty_queue_returns_an_empty_object_not_404(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, users=["m1"])
    resp = _next(handler, ctx)
    assert resp["statusCode"] == 200
    assert _data(resp) == {}


def test_next_claims_the_most_urgent_takeable_review(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, users=["m1"])
    _seed(env, "r_low", priority="low")
    _seed(env, "r_urgent", priority="urgent")
    _seed(env, "r_assigned", priority="urgent", assignees=["reviewer-1"])
    _seed(env, "r_mine", priority="urgent", created_by="m1")
    resp = _next(handler, ctx)
    assert resp["statusCode"] == 200, resp["body"]
    data = _data(resp)
    assert data["reviewId"] == "r_urgent"
    assert data["claim"]["userId"] == "m1" and data["assignees"] == ["m1"]
    # The next call skips the review just claimed.
    assert _data(_next(handler, ctx))["reviewId"] == "r_low"
    assert _data(_next(handler, ctx)) == {}


def test_next_skips_a_review_someone_else_claimed(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, users=["m1", "m2"])
    _seed(env, "r1")
    assert _data(_next(handler, ctx, claims={**_MEMBER, "sub": "m2"}))["reviewId"] == "r1"
    assert _data(_next(handler, ctx)) == {}


def test_next_is_refused_to_a_non_member(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, users=["m2"])
    _seed(env, "r1")
    # Not a member and not an admin: the queue is invisible.
    assert _next(handler, ctx)["statusCode"] == 404


# ---------------------------------------------------------------------------
# Queue CRUD (reviews:admin)
# ---------------------------------------------------------------------------


def _write(handler, ctx, method, path, body, queue_id=None, claims=_ADMIN):
    params = {"queue_id": queue_id} if queue_id else None
    return handler(_event(method, path, claims=claims, body=body, path_params=params), ctx)


def test_an_admin_creates_updates_and_deletes_a_queue(handler_fn):
    handler, ctx = handler_fn
    created = _write(
        handler,
        ctx,
        "POST",
        "/reviews/queues",
        {"queueId": "legal", "name": "Legal", "claimLeaseMinutes": 60, "overdueGraceHours": 4},
    )
    assert created["statusCode"] == 201, created["body"]
    data = _data(created)
    assert (data["claimLeaseMinutes"], data["overdueGraceHours"], data["version"]) == (60, 4, 0)

    updated = _write(
        handler,
        ctx,
        "PUT",
        "/reviews/queues/legal",
        {"name": "Legal desk", "expectedVersion": 0},
        queue_id="legal",
    )
    assert updated["statusCode"] == 200, updated["body"]
    assert _data(updated)["name"] == "Legal desk"

    stale = _write(
        handler,
        ctx,
        "PUT",
        "/reviews/queues/legal",
        {"name": "Lost", "expectedVersion": 0},
        queue_id="legal",
    )
    assert stale["statusCode"] == 409

    deleted = handler(
        _event(
            "DELETE",
            "/reviews/queues/legal",
            claims=_ADMIN,
            path_params={"queue_id": "legal"},
            query={"expectedVersion": "1"},
        ),
        ctx,
    )
    assert deleted["statusCode"] == 204, deleted["body"]


def test_queue_settings_are_bounded(handler_fn):
    handler, ctx = handler_fn
    resp = _write(handler, ctx, "POST", "/reviews/queues", {"name": "Q", "claimLeaseMinutes": 2})
    assert resp["statusCode"] == 400


def test_creating_a_queue_needs_admin(handler_fn):
    handler, ctx = handler_fn
    resp = _write(handler, ctx, "POST", "/reviews/queues", {"name": "Q"}, claims=_MEMBER)
    assert resp["statusCode"] == 403


def test_a_system_queue_cannot_be_taken_renamed_or_deleted(handler_fn):
    handler, ctx = handler_fn
    handler(_event("GET", "/reviews/queues", claims=_ADMIN), ctx)  # seeds
    assert (
        _write(handler, ctx, "POST", "/reviews/queues", {"queueId": "general", "name": "Mine"})[
            "statusCode"
        ]
        == 409
    )
    renamed = _write(
        handler,
        ctx,
        "PUT",
        "/reviews/queues/identity",
        {"name": "People", "expectedVersion": 0},
        queue_id="identity",
    )
    assert renamed["statusCode"] == 409
    deleted = handler(
        _event(
            "DELETE",
            "/reviews/queues/general",
            claims=_ADMIN,
            path_params={"queue_id": "general"},
            query={"expectedVersion": "0"},
        ),
        ctx,
    )
    assert deleted["statusCode"] == 409
    assert json.loads(deleted["body"])["error"]["code"] == "SYSTEM_RESOURCE"


def test_a_system_queues_lease_and_grace_can_be_changed(handler_fn):
    handler, ctx = handler_fn
    handler(_event("GET", "/reviews/queues", claims=_ADMIN), ctx)
    resp = _write(
        handler,
        ctx,
        "PUT",
        "/reviews/queues/identity",
        {
            "name": "Identity",
            "claimLeaseMinutes": 90,
            "overdueGraceHours": 48,
            "expectedVersion": 0,
        },
        queue_id="identity",
    )
    assert resp["statusCode"] == 200, resp["body"]
    assert (_data(resp)["claimLeaseMinutes"], _data(resp)["overdueGraceHours"]) == (90, 48)


def test_a_queue_with_open_reviews_cannot_be_deleted(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, "legal")
    _seed(env, "r1", queue="legal")
    resp = handler(
        _event(
            "DELETE",
            "/reviews/queues/legal",
            claims=_ADMIN,
            path_params={"queue_id": "legal"},
            query={"expectedVersion": "1"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 409
    assert json.loads(resp["body"])["error"]["code"] == "QUEUE_NOT_EMPTY"


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------


def _members(handler, ctx, queue_id, members, version, claims=_ADMIN):
    return _write(
        handler,
        ctx,
        "PUT",
        f"/reviews/queues/{queue_id}/members",
        {"members": members, "expectedVersion": version},
        queue_id=queue_id,
        claims=claims,
    )


def test_an_admin_staffs_a_seeded_queue(handler_fn):
    handler, ctx = handler_fn
    handler(_event("GET", "/reviews/queues", claims=_ADMIN), ctx)
    resp = _members(
        handler, ctx, "identity", [{"kind": "user", "id": "m1"}, {"kind": "team", "id": "qc"}], 0
    )
    assert resp["statusCode"] == 200, resp["body"]
    assert sorted((m["kind"], m["id"]) for m in _data(resp)["members"]) == [
        ("team", "qc"),
        ("user", "m1"),
    ]
    # The member now sees it.
    items = _data(handler(_event("GET", "/reviews/queues", claims=_MEMBER), ctx))["items"]
    assert [q["queueId"] for q in items] == ["identity"]


def test_members_must_exist_in_the_directory(handler_fn):
    handler, ctx = handler_fn
    handler(_event("GET", "/reviews/queues", claims=_ADMIN), ctx)
    resp = _members(handler, ctx, "general", [{"kind": "user", "id": "ghost"}], 0)
    assert resp["statusCode"] == 422
    assert "ghost" in json.loads(resp["body"])["error"]["message"]


def test_a_stale_member_edit_is_409(handler_fn):
    handler, ctx = handler_fn
    handler(_event("GET", "/reviews/queues", claims=_ADMIN), ctx)
    assert _members(handler, ctx, "general", [{"kind": "user", "id": "m1"}], 0)["statusCode"] == 200
    assert _members(handler, ctx, "general", [{"kind": "user", "id": "m2"}], 0)["statusCode"] == 409


def test_editing_members_needs_admin(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, users=["m1"])
    claims = {**_MEMBER, "custom:permissions": "reviews:read,reviews:assign"}
    resp = _members(handler, ctx, "general", [{"kind": "user", "id": "m2"}], 1, claims=claims)
    assert resp["statusCode"] == 403


def test_a_service_principal_lists_every_queue_by_name_only(handler_fn, env):
    """The nodes service's Queue picker: every queue, names only, no members or counts."""
    handler, ctx = handler_fn
    _staff(env, "legal", users=["m1"])
    event = _event("GET", "/reviews/queues")
    event["requestContext"]["authorizer"] = {
        "tenantId": "tenant-A",
        "userId": "SERVICE#nodes-api",
        "principalType": "service",
        "permissions": "reviews:read",
    }
    resp = handler(event, ctx)
    assert resp["statusCode"] == 200, resp["body"]
    items = _data(resp)["items"]
    assert [q["queueId"] for q in items] == ["general", "identity", "legal"]
    assert all(set(q) == {"queueId", "name", "isSystem"} for q in items)


def test_a_user_who_is_in_no_queue_still_sees_none(handler_fn, env):
    handler, ctx = handler_fn
    _staff(env, "legal", users=["m1"])
    assert _data(handler(_event("GET", "/reviews/queues"), ctx))["items"] == []
