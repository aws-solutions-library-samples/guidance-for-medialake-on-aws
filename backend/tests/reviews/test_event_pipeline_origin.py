"""Review events name the pipeline that opened the review, and its one asset.

``ReviewCreated``, ``ReviewSubjectDecided``, ``ReviewChangesRequested`` and
``ReviewSlaBreached`` carry ``pipeline_id`` and ``workflow_execution_id`` from the
review (empty for a review a person opened), so the trigger worker can drop a
pipeline's own review events.

``ReviewCreated``, ``ReviewChangesRequested`` and ``ReviewSlaBreached`` carry the
review's subject as ``asset_id`` and ``ref`` ``{"kind": "asset", "assetId": ...}``
when the review has exactly one asset. Zero or two or more assets give both empty,
so the event starts no run.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from domain.events import (
    ReviewSlaBreached,
    changes_requested_event,
    review_created_event,
    review_origin,
    review_subject,
)
from domain.models import Priority, Review, ReviewAsset, ReviewStatus

from tests.reviews._subjects import key, subject
from tests.reviews.conftest import TABLE_NAME

_ORIGIN = {"pipeline_id": "pl-7", "workflow_execution_id": "arn:aws:states:x:exec:run-9"}


def _review(*, assets=None, **kw) -> Review:
    base = {
        "review_id": "rev_1",
        "tenant_id": "tenant-A",
        "title": "t",
        "type_id": "general",
        "queue_id": "general",
        "assignees": ["reviewer-1"],
        "assets": [ReviewAsset(asset_id="a1")] if assets is None else assets,
        "created_by": "creator",
    }
    base.update(kw)
    return Review(**base)


def _builders(review: Review) -> list:
    return [
        review_created_event(review),
        changes_requested_event(review, decided_by="u", notes="n", change_request_ids=[]),
        ReviewSlaBreached(
            review_id=review.review_id, **review_origin(review), **review_subject(review)
        ),
    ]


# ---------------------------------------------------------------------------
# Builders (pure)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("index", [0, 1, 2])
def test_pipeline_review_events_carry_origin(index):
    event = _builders(_review(**_ORIGIN))[index]
    assert event.pipeline_id == "pl-7"
    assert event.workflow_execution_id == "arn:aws:states:x:exec:run-9"


@pytest.mark.parametrize("index", [0, 1, 2])
def test_person_review_events_have_empty_origin(index):
    event = _builders(_review())[index]
    assert event.pipeline_id == ""
    assert event.workflow_execution_id == ""


@pytest.mark.parametrize("index", [0, 1, 2])
def test_one_asset_review_names_the_asset(index):
    event = _builders(_review())[index]
    assert event.asset_id == "a1"
    assert event.ref == {"kind": "asset", "assetId": "a1"}


@pytest.mark.parametrize("index", [0, 1, 2])
def test_one_segmented_asset_still_names_the_whole_asset(index):
    review = _review(assets=[ReviewAsset(asset_id="a1", subjects=[subject("s1"), subject("s2")])])
    event = _builders(review)[index]
    assert event.asset_id == "a1"
    assert event.ref == {"kind": "asset", "assetId": "a1"}


@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize(
    "assets",
    [[], [ReviewAsset(asset_id="a1"), ReviewAsset(asset_id="a2", role="candidate")]],
    ids=["zero-assets", "two-assets"],
)
def test_zero_or_several_assets_name_no_subject(index, assets):
    event = _builders(_review(assets=assets))[index]
    assert event.asset_id == ""
    assert event.ref == {}


def test_keys_are_snake_case_on_the_wire():
    from dataclasses import asdict

    for event in _builders(_review(**_ORIGIN)):
        detail = asdict(event)
        for name in ("pipeline_id", "workflow_execution_id", "asset_id", "ref"):
            assert name in detail


# ---------------------------------------------------------------------------
# Decision route: ReviewSubjectDecided and ReviewChangesRequested
# ---------------------------------------------------------------------------


@pytest.fixture
def route(reviews_table, monkeypatch, lambda_ctx):
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("REVIEWS_INDEX", "reviews-0001")
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "x")
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")

    import deps
    import handler
    from domain.access import AssetOwnerFacts
    from infra import sfn_callback
    from infra.repositories import ReviewRepository

    def _repo(tenant_id=None):
        from shared_utilities.request_context import get_request_context

        ctx = get_request_context()
        return ReviewRepository(
            TABLE_NAME, tenant_id or ctx.tenant_id, dynamodb_resource=reviews_table
        )

    published: list = []
    monkeypatch.setattr(deps, "get_repository", _repo)
    sched = MagicMock()
    sched.create_review_schedules.return_value = ("tref", "sref")
    monkeypatch.setattr(deps, "get_scheduler", lambda: sched)
    monkeypatch.setattr(deps.EventPublisher, "publish", lambda self, e: published.append(e))
    monkeypatch.setattr(deps.AssetGateway, "owner_facts", lambda self, t, a: AssetOwnerFacts())
    monkeypatch.setattr(deps.AssetGateway, "asset_exists", lambda self, t, a: True)
    monkeypatch.setattr(sfn_callback, "send_success", lambda review, payload, stamper=None: True)
    monkeypatch.setattr(sfn_callback, "send_failure", lambda review, **kw: True)

    def seed(*, segments=None, pipeline=False):
        from domain.models import ReviewType

        repo = ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)
        repo.put_review_type(ReviewType(type_id="general", tenant_id="tenant-A", name="General"))
        repo.create_review(
            _review(
                assets=[ReviewAsset(asset_id="a1", subjects=[subject(s) for s in segments or []])],
                priority=Priority.NORMAL,
                status=ReviewStatus.PENDING,
                due_at="2026-09-01T00:00:00Z",
                version=1,
                created_at="2026-07-22T00:00:00Z",
                step_token="tok-123" if pipeline else None,
                **(_ORIGIN if pipeline else {}),
            )
        )

    def decide(body, idem="idem-1"):
        event = {
            "httpMethod": "POST",
            "path": "/reviews/rev_1/decision",
            "resource": "/reviews/rev_1/decision",
            "headers": {"Content-Type": "application/json", "Idempotency-Key": idem},
            "pathParameters": {"review_id": "rev_1"},
            "queryStringParameters": None,
            "requestContext": {
                "authorizer": {
                    "claims": {
                        "custom:tenant_id": "tenant-A",
                        "sub": "reviewer-1",
                        "custom:permissions": "reviews:decide",
                    }
                },
                "requestId": "req-1",
            },
            "body": json.dumps(body),
            "isBase64Encoded": False,
        }
        return handler.handler(event, lambda_ctx)

    return seed, decide, published


def _of(published, detail_type):
    return [e for e in published if getattr(e, "detail_type", "") == detail_type]


@pytest.mark.parametrize("pipeline", [True, False])
def test_changes_requested_from_route_carries_origin_and_subject(route, pipeline):
    seed, decide, published = route
    seed(pipeline=pipeline)
    resp = decide({"decision": "request_changes", "notes": "fix the end"})
    assert resp["statusCode"] == 201, resp["body"]
    (event,) = _of(published, "ReviewChangesRequested")
    assert event.pipeline_id == ("pl-7" if pipeline else "")
    assert event.workflow_execution_id == (_ORIGIN["workflow_execution_id"] if pipeline else "")
    assert event.asset_id == "a1"
    assert event.ref == {"kind": "asset", "assetId": "a1"}


@pytest.mark.parametrize("pipeline", [True, False])
def test_subject_decided_from_route_carries_origin(route, pipeline):
    seed, decide, published = route
    seed(segments=["s1", "s2"], pipeline=pipeline)
    resp = decide({"decision": "approve", "subjectKey": key("s1")}, idem="s1k")
    assert resp["statusCode"] == 201, resp["body"]
    (event,) = _of(published, "ReviewSubjectDecided")
    assert event.pipeline_id == ("pl-7" if pipeline else "")
    assert event.workflow_execution_id == (_ORIGIN["workflow_execution_id"] if pipeline else "")
    # The segment ref is kept: a per-subject decision names the segment.
    assert event.ref["kind"] == "asset_segment"
    assert event.asset_id == "a1"


# ---------------------------------------------------------------------------
# Scheduled worker: ReviewSlaBreached
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pipeline", [True, False])
def test_sla_breach_from_worker_carries_origin_and_subject(
    reviews_table, monkeypatch, lambda_ctx, pipeline
):
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    from infra.repositories import ReviewRepository
    from workers.reviews_scheduled import handler as sc

    published: list = []
    monkeypatch.setattr(sc, "publish_event", lambda e: published.append(e))
    monkeypatch.setattr(
        sc,
        "_repo_for",
        lambda t: ReviewRepository(TABLE_NAME, t, dynamodb_resource=reviews_table),
    )
    monkeypatch.setattr("infra.scheduler.ReviewScheduler", lambda *a, **k: MagicMock())

    review = _review(
        tenant_id="t1",
        assignees=["u1"],
        due_at="2000-01-01T00:00:00Z",
        version=1,
        created_at="2026-07-21T00:00:00Z",
        sla_schedule_ref="sref",
        **(_ORIGIN if pipeline else {}),
    )
    ReviewRepository(TABLE_NAME, "t1", dynamodb_resource=reviews_table).create_review(review)

    sc.handler(
        {"kind": "sla", "tenant_id": "t1", "review_id": "rev_1", "schedule_ref": "sref"},
        lambda_ctx,
    )
    (event,) = _of(published, "ReviewSlaBreached")
    assert event.pipeline_id == ("pl-7" if pipeline else "")
    assert event.workflow_execution_id == (_ORIGIN["workflow_execution_id"] if pipeline else "")
    assert event.asset_id == "a1"
    assert event.ref == {"kind": "asset", "assetId": "a1"}
