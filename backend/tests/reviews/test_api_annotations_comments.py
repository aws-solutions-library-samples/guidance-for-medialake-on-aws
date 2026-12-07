"""API tests for annotations, comments, and types."""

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
    from domain.access import AssetOwnerFacts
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
    monkeypatch.setattr(deps.AssetGateway, "owner_facts", lambda self, t, a: AssetOwnerFacts())
    return reviews_table


@pytest.fixture
def handler_fn(env, lambda_ctx):
    import handler

    return handler.handler, lambda_ctx


def _repo(reviews_table):
    from infra.repositories import ReviewRepository

    return ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)


def _seed_review(reviews_table, review_id="rev_1", *, assignees=("reviewer-1",)):
    from domain.models import Priority, Review, ReviewAsset

    repo = _repo(reviews_table)
    repo.create_review(
        Review(
            review_id=review_id,
            tenant_id="tenant-A",
            title="t",
            type_id="general",
            priority=Priority.NORMAL,
            queue_id="general",
            assignees=list(assignees),
            assets=[ReviewAsset(asset_id="a1")],
            due_at="2026-09-01T00:00:00Z",
            version=1,
            created_by="creator",
            created_at="2026-07-22T00:00:00Z",
        )
    )
    return repo


def _event(method, path, *, claims=None, body=None, path_params=None, query=None):
    base_claims = {
        "custom:tenant_id": "tenant-A",
        "sub": "reviewer-1",
        "custom:permissions": "reviews:decide,reviews:read",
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


# --- annotations -----------------------------------------------------------


def test_create_annotation_transitions_to_in_progress(handler_fn, env):
    handler, ctx = handler_fn
    repo = _seed_review(env)
    resp = handler(
        _event(
            "POST",
            "/reviews/rev_1/annotations",
            body={"commentType": "ASSET", "body": "looks off"},
            path_params={"review_id": "rev_1"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 201
    ann = json.loads(resp["body"])["data"]
    assert ann["annotationId"].startswith("ann_")
    # The first assignee write bumps pending → in_progress.
    assert repo.get_review("rev_1").status.value == "in_progress"


def test_non_assignee_cannot_annotate(handler_fn, env):
    handler, ctx = handler_fn
    _seed_review(env)
    resp = handler(
        _event(
            "POST",
            "/reviews/rev_1/annotations",
            body={"commentType": "ASSET", "body": "x"},
            claims={"sub": "stranger", "custom:permissions": "reviews:decide,reviews:read"},
            path_params={"review_id": "rev_1"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 403


def test_list_annotations_participant(handler_fn, env):
    handler, ctx = handler_fn
    _seed_review(env)
    handler(
        _event(
            "POST",
            "/reviews/rev_1/annotations",
            body={"commentType": "ASSET", "body": "n1"},
            path_params={"review_id": "rev_1"},
        ),
        ctx,
    )
    resp = handler(
        _event("GET", "/reviews/rev_1/annotations", path_params={"review_id": "rev_1"}), ctx
    )
    assert resp["statusCode"] == 200
    assert len(json.loads(resp["body"])["data"]["items"]) == 1


def test_update_annotation_status_resolved(handler_fn, env):
    handler, ctx = handler_fn
    _seed_review(env)
    created = handler(
        _event(
            "POST",
            "/reviews/rev_1/annotations",
            body={"commentType": "ASSET", "body": "n1"},
            path_params={"review_id": "rev_1"},
        ),
        ctx,
    )
    ann_id = json.loads(created["body"])["data"]["annotationId"]
    resp = handler(
        _event(
            "PUT",
            f"/reviews/rev_1/annotations/{ann_id}",
            body={"status": "RESOLVED"},
            path_params={"review_id": "rev_1", "annotation_id": ann_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["data"]["status"] == "RESOLVED"


# --- comments --------------------------------------------------------------


def test_comment_by_participant(handler_fn, env):
    handler, ctx = handler_fn
    _seed_review(env)
    created = handler(
        _event(
            "POST",
            "/reviews/rev_1/annotations",
            body={"commentType": "ASSET", "body": "n1"},
            path_params={"review_id": "rev_1"},
        ),
        ctx,
    )
    ann_id = json.loads(created["body"])["data"]["annotationId"]
    resp = handler(
        _event(
            "POST",
            f"/reviews/rev_1/annotations/{ann_id}/comments",
            body={"body": "agreed", "mentions": ["watcher-1"]},
            path_params={"review_id": "rev_1", "annotation_id": ann_id},
        ),
        ctx,
    )
    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["commentId"].startswith("cmt_")
    # Mention grant unions mentioned_users on the review.
    assert "watcher-1" in _repo(env).get_review("rev_1").mentioned_users


# --- types -----------------------------------------------------------------


def test_list_types_seeds_five_builtins(handler_fn, env):
    handler, ctx = handler_fn
    resp = handler(
        _event("GET", "/reviews/types", claims={"custom:permissions": "reviews:read"}), ctx
    )
    assert resp["statusCode"] == 200
    ids = {t["typeId"] for t in json.loads(resp["body"])["data"]["items"]}
    assert {"general", "editorial", "technical_qc", "legal_compliance", "creative_feedback"} <= ids


def test_delete_system_type_forbidden(handler_fn, env):
    handler, ctx = handler_fn
    # Seed built-ins.
    handler(_event("GET", "/reviews/types", claims={"custom:permissions": "reviews:read"}), ctx)
    resp = handler(
        _event(
            "DELETE",
            "/reviews/types/general",
            claims={"custom:permissions": "reviews:admin"},
            path_params={"type_id": "general"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 403


def test_deactivate_a_builtin_type_before_anyone_listed_them(handler_fn, env):
    """PUT /reviews/types/general on a fresh tenant 404'd: the row is written by GET."""
    handler, ctx = handler_fn
    resp = handler(
        _event(
            "PUT",
            "/reviews/types/general",
            claims={"custom:permissions": "reviews:admin"},
            path_params={"type_id": "general"},
            body={"name": "General", "isActive": False},
        ),
        ctx,
    )
    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["isSystem"] is True and data["isActive"] is False


def test_a_deactivated_builtin_stays_deactivated_after_listing(handler_fn, env):
    handler, ctx = handler_fn
    handler(
        _event(
            "PUT",
            "/reviews/types/general",
            claims={"custom:permissions": "reviews:admin"},
            path_params={"type_id": "general"},
            body={"name": "General", "isActive": False},
        ),
        ctx,
    )
    resp = handler(
        _event("GET", "/reviews/types", claims={"custom:permissions": "reviews:read"}), ctx
    )
    items = {t["typeId"]: t for t in json.loads(resp["body"])["data"]["items"]}
    assert items["general"]["isActive"] is False


def test_create_type_requires_admin(handler_fn, env):
    handler, ctx = handler_fn
    resp = handler(
        _event(
            "POST",
            "/reviews/types",
            claims={"custom:permissions": "reviews:read"},
            body={"name": "Custom"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 403
