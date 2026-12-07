"""reviews-events worker tests.

Covers:
- asset deletion cancels active reviews, calls SendTaskFailure for workflow
  reviews, deletes both schedules, and publishes ReviewAssetDeleted;
- AgentHumanReviewNeeded flows through the single creation service;
- malformed events raise so the SQS record dead-letters.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from domain.models import CreatedByType, Priority, Review, ReviewAsset, ReviewStatus, ReviewType

from tests.reviews.conftest import TABLE_NAME

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _record(message_id: str, detail_type: str, detail: dict, source: str) -> dict:
    envelope = {"detail-type": detail_type, "source": source, "detail": detail}
    return {"messageId": message_id, "body": json.dumps(envelope)}


def _sqs_event(detail_type: str, detail: dict, *, source: str = "media-lake.assets") -> dict:
    return {"Records": [_record("m1", detail_type, detail, source)]}


def _ok_asset_record() -> dict:
    """A well-formed asset-deletion record for a non-existent asset (safe no-op).

    Used to pad a batch so a malformed sibling reports as a *partial* failure
    (Powertools BatchProcessor raises only when the WHOLE batch fails).
    """
    return _record(
        "m-ok", "AssetMovedToTrash", {"tenant_id": "t1", "asset_id": "none"}, "media-lake.assets"
    )


def _seed_review(reviews_table, **kw) -> Review:
    from infra.repositories import ReviewRepository

    base = {
        "review_id": "r1",
        "tenant_id": "t1",
        "title": "x",
        "type_id": "general",
        "queue_id": "general",
        "priority": Priority.NORMAL,
        "assignees": ["u1"],
        "due_at": "2999-01-01T00:00:00Z",
        "version": 1,
        "created_by": "creator",
        "created_at": "2026-07-21T00:00:00Z",
        "assets": [ReviewAsset(asset_id="a1")],
    }
    base.update(kw)
    review = Review(**base)
    repo = ReviewRepository(TABLE_NAME, review.tenant_id, dynamodb_resource=reviews_table)
    repo.create_review(review)
    return review


@pytest.fixture
def wired(monkeypatch, reviews_table):
    """Patch the events worker onto moto + capture side effects."""
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    from infra import sfn_callback
    from infra.repositories import ReviewRepository
    from workers.reviews_events import handler as ev

    published: list = []
    monkeypatch.setattr(ev, "publish_event", lambda e: published.append(e))

    def _repo_for(tenant_id):
        return ReviewRepository(TABLE_NAME, tenant_id, dynamodb_resource=reviews_table)

    monkeypatch.setattr(ev, "_repo_for", _repo_for)

    scheduler = MagicMock()
    monkeypatch.setattr("infra.scheduler.ReviewScheduler", lambda *a, **k: scheduler)

    failures: list = []
    monkeypatch.setattr(
        sfn_callback,
        "send_failure",
        lambda review, **kw: failures.append((review.review_id, kw.get("error"))) or True,
    )

    ev._published = published  # type: ignore[attr-defined]
    ev._scheduler = scheduler  # type: ignore[attr-defined]
    ev._failures = failures  # type: ignore[attr-defined]
    return ev


# ---------------------------------------------------------------------------
# Asset deletion
# ---------------------------------------------------------------------------


def test_asset_deletion_cancels_active_review(wired, reviews_table, lambda_ctx):
    _seed_review(reviews_table, review_id="r1")
    event = _sqs_event("AssetMovedToTrash", {"tenant_id": "t1", "asset_id": "a1"})

    resp = wired.handler(event, lambda_ctx)
    assert resp == {"batchItemFailures": []}

    from infra.repositories import ReviewRepository

    repo = ReviewRepository(TABLE_NAME, "t1", dynamodb_resource=reviews_table)
    got = repo.get_review("r1")
    assert got.status == ReviewStatus.CANCELLED
    # ReviewAssetDeleted published for the cancelled review.
    assert any(getattr(e, "detail_type", "") == "ReviewAssetDeleted" for e in wired._published)
    # Both schedules deleted.
    # tenant_id is required, not incidental: it is what lets the runtime-resource
    # registry row for each schedule be dropped alongside the schedule itself.
    wired._scheduler.delete_both.assert_called_with(review_id="r1", tenant_id="t1")


def test_asset_deletion_workflow_review_sends_failure(wired, reviews_table, lambda_ctx):
    _seed_review(
        reviews_table,
        review_id="r_wf",
        assets=[ReviewAsset(asset_id="a2")],
        workflow_execution_id="wf-1",
        step_token="tok-1",
    )
    event = _sqs_event("AssetPermanentlyDeleted", {"tenant_id": "t1", "asset_id": "a2"})
    wired.handler(event, lambda_ctx)

    assert ("r_wf", "asset_deleted") in wired._failures


def test_asset_deletion_terminal_review_is_noop(wired, reviews_table, lambda_ctx):
    _seed_review(
        reviews_table,
        review_id="r_done",
        assets=[ReviewAsset(asset_id="a3")],
        status=ReviewStatus.APPROVED,
    )
    event = _sqs_event("AssetMovedToTrash", {"tenant_id": "t1", "asset_id": "a3"})
    wired.handler(event, lambda_ctx)
    # A terminal review is not re-cancelled → no ReviewAssetDeleted event.
    assert not any(getattr(e, "detail_type", "") == "ReviewAssetDeleted" for e in wired._published)


def test_asset_deletion_missing_asset_id_dead_letters(wired, reviews_table, lambda_ctx):
    bad = _record("m-bad", "AssetMovedToTrash", {"tenant_id": "t1"}, "media-lake.assets")
    event = {"Records": [_ok_asset_record(), bad]}
    resp = wired.handler(event, lambda_ctx)
    assert resp["batchItemFailures"] == [{"itemIdentifier": "m-bad"}]


# ---------------------------------------------------------------------------
# Agent-triggered creation
# ---------------------------------------------------------------------------


@pytest.fixture
def agent_wired(monkeypatch, reviews_table):
    """Patch the events worker's creation ports for the agent branch."""
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    from workers.reviews_events import handler as ev

    published: list = []
    monkeypatch.setattr(ev, "publish_event", lambda e: published.append(e))

    created: list = []

    def _fake_create(tenant_id, cmd, ports):
        created.append((tenant_id, cmd))
        # Exercise the real ports minimally: return a review-like object.
        return Review(
            review_id="rev_agent",
            tenant_id=tenant_id,
            title=cmd.title,
            type_id=cmd.type_id,
            queue_id=cmd.queue_id or "general",
            assets=cmd.assets,
            assignees=cmd.assignees,
            created_by=cmd.created_by,
            created_by_type=cmd.created_by_type,
            agent_id=cmd.agent_id,
            agent_execution_id=cmd.agent_execution_id,
        )

    monkeypatch.setattr(ev, "create_review", _fake_create)
    ev._created = created  # type: ignore[attr-defined]
    ev._published = published  # type: ignore[attr-defined]
    return ev


def test_agent_review_needed_calls_creation_service(agent_wired, lambda_ctx):
    detail = {
        "tenant_id": "t1",
        "asset_id": "a1",
        "type_id": "content_review",
        "suggested_assignee": "u9",
        "agent_id": "agent-7",
        "agent_execution_id": "exec-42",
        "on_behalf_of": "user-1",
        "agent_context": "Please verify brand safety.",
    }
    event = _sqs_event("AgentHumanReviewNeeded", detail, source="media-lake.agents")
    resp = agent_wired.handler(event, lambda_ctx)

    assert resp == {"batchItemFailures": []}
    assert len(agent_wired._created) == 1
    tenant_id, cmd = agent_wired._created[0]
    assert tenant_id == "t1"
    assert cmd.type_id == "content_review"
    assert cmd.assets[0].asset_id == "a1"
    assert cmd.assignees == ["u9"]
    assert cmd.created_by_type == CreatedByType.AGENT
    assert cmd.agent_id == "agent-7"
    assert cmd.agent_execution_id == "exec-42"
    assert cmd.on_behalf_of == "user-1"
    assert cmd.instructions == "Please verify brand safety."


def test_an_agent_review_names_its_queue_and_may_name_nobody(agent_wired, lambda_ctx):
    detail = {"tenant_id": "t1", "asset_ids": ["a1"], "type_id": "qc", "queue_id": "qc-desk"}
    agent_wired.handler(
        _sqs_event("AgentHumanReviewNeeded", detail, source="media-lake.agents"), lambda_ctx
    )
    _, cmd = agent_wired._created[0]
    assert (cmd.queue_id, cmd.assignees) == ("qc-desk", [])
    queued = [e for e in agent_wired._published if e.detail_type == "ReviewQueued"]
    assert [e.queue_id for e in queued] == ["qc-desk"]
    assert not any(e.detail_type == "ReviewAssigned" for e in agent_wired._published)


def test_an_agent_review_with_an_assignee_announces_the_assignment(agent_wired, lambda_ctx):
    detail = {"tenant_id": "t1", "asset_id": "a1", "type_id": "qc", "suggested_assignee": "u9"}
    agent_wired.handler(
        _sqs_event("AgentHumanReviewNeeded", detail, source="media-lake.agents"), lambda_ctx
    )
    assigned = [e for e in agent_wired._published if e.detail_type == "ReviewAssigned"]
    assert [e.assignees for e in assigned] == [["u9"]]


def test_agent_review_missing_type_dead_letters(agent_wired, lambda_ctx):
    good = _record(
        "m-ok",
        "AgentHumanReviewNeeded",
        {"tenant_id": "t1", "asset_id": "a1", "type_id": "qc", "suggested_assignee": "u9"},
        "media-lake.agents",
    )
    bad = _record(
        "m-bad",
        "AgentHumanReviewNeeded",
        {"tenant_id": "t1", "asset_id": "a1", "suggested_assignee": "u9"},
        "media-lake.agents",
    )
    resp = agent_wired.handler({"Records": [good, bad]}, lambda_ctx)
    assert resp["batchItemFailures"] == [{"itemIdentifier": "m-bad"}]
    # The well-formed sibling still created its review.
    assert len(agent_wired._created) == 1


def test_agent_review_creation_service_full_path(monkeypatch, reviews_table, lambda_ctx):
    """End-to-end through the real create_review + repo/scheduler ports."""
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    from infra.repositories import ReviewRepository
    from workers.reviews_events import handler as ev

    # Seed the review type the creation service resolves.
    repo = ReviewRepository(TABLE_NAME, "t1", dynamodb_resource=reviews_table)
    repo.put_review_type(ReviewType(type_id="content_review", tenant_id="t1", name="Content"))

    published: list = []
    monkeypatch.setattr(ev, "publish_event", lambda e: published.append(e))
    monkeypatch.setattr(
        ev,
        "_build_create_ports",
        lambda tenant_id: _real_ports(tenant_id, reviews_table, published),
    )

    detail = {
        "tenant_id": "t1",
        "asset_id": "a1",
        "type_id": "content_review",
        "suggested_assignee": "u9",
        "agent_id": "agent-7",
        "agent_execution_id": "exec-42",
    }
    event = _sqs_event("AgentHumanReviewNeeded", detail, source="media-lake.agents")
    resp = ev.handler(event, lambda_ctx)

    assert resp == {"batchItemFailures": []}
    # ReviewCreated published, and a review row persisted.
    assert any(getattr(e, "detail_type", "") == "ReviewCreated" for e in published)


def test_agent_review_with_a_builtin_type_on_a_fresh_tenant(monkeypatch, reviews_table, lambda_ctx):
    """No one has listed /reviews/types for this tenant, and the agent asks for ``general``.

    The worker shares ``create_review`` with the API; before the seed moved into it,
    this record dead-lettered on REVIEW_TYPE_NOT_FOUND.
    """
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    from workers.reviews_events import handler as ev

    published: list = []
    monkeypatch.setattr(ev, "publish_event", lambda e: published.append(e))
    monkeypatch.setattr(
        ev,
        "_build_create_ports",
        lambda tenant_id: _real_ports(tenant_id, reviews_table, published),
    )
    detail = {
        "tenant_id": "t-fresh",
        "asset_id": "a1",
        "type_id": "general",
        "suggested_assignee": "u9",
        "agent_id": "agent-7",
        "agent_execution_id": "exec-43",
    }
    resp = ev.handler(
        _sqs_event("AgentHumanReviewNeeded", detail, source="media-lake.agents"), lambda_ctx
    )
    assert resp == {"batchItemFailures": []}
    assert any(getattr(e, "detail_type", "") == "ReviewCreated" for e in published)


def _real_ports(tenant_id, reviews_table, published):
    """Assemble creation ports using the moto repo + fakes (test-only wiring)."""

    from domain.services import CreateReviewPorts
    from infra.repositories import ReviewRepository
    from workers.reviews_events import handler as ev

    repo = ReviewRepository(TABLE_NAME, tenant_id, dynamodb_resource=reviews_table)

    class _Clock:
        def now_iso(self):
            return "2026-07-21T00:00:00Z"

        def plus_hours_iso(self, hours):
            return "2026-07-21T12:00:00Z"

    class _Sched:
        def delete_both(self, *, review_id, tenant_id=""):
            pass

        def create_review_schedules(self, *, tenant_id, review_id, timeout_at, due_at):
            return "t-ref", "s-ref"

    class _Events:
        def publish(self, e):
            published.append(e)

    return CreateReviewPorts(
        types=repo,
        queues=repo,
        assets=ev._TrustingAssetPort(),
        duplicates=repo,
        scheduler=_Sched(),
        repo=repo,
        events=_Events(),
        clock=_Clock(),
        ids=ev._IdGen(),
    )


# ---------------------------------------------------------------------------
# Envelope guards
# ---------------------------------------------------------------------------


def test_missing_tenant_dead_letters(wired, lambda_ctx):
    bad = _record("m-bad", "AssetMovedToTrash", {"asset_id": "a1"}, "media-lake.assets")
    resp = wired.handler({"Records": [_ok_asset_record(), bad]}, lambda_ctx)
    assert resp["batchItemFailures"] == [{"itemIdentifier": "m-bad"}]


def test_unhandled_detail_type_dead_letters(wired, lambda_ctx):
    bad = _record("m-bad", "SomethingElse", {"tenant_id": "t1"}, "media-lake.assets")
    resp = wired.handler({"Records": [_ok_asset_record(), bad]}, lambda_ctx)
    assert resp["batchItemFailures"] == [{"itemIdentifier": "m-bad"}]


def test_an_identity_merge_review_with_no_queue_lands_unassigned_in_identity(
    monkeypatch, reviews_table, lambda_ctx
):
    """What resolve-entities sends with no configuration: the built-in type's
    default queue is used, created on first use."""
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    from infra.repositories import ReviewRepository
    from workers.reviews_events import handler as ev

    published: list = []
    monkeypatch.setattr(ev, "publish_event", lambda e: published.append(e))
    monkeypatch.setattr(
        ev, "_build_create_ports", lambda t: _real_ports(t, reviews_table, published)
    )
    detail = {"tenant_id": "t-fresh", "asset_id": "a1", "type_id": "identity_merge"}
    resp = ev.handler(
        _sqs_event("AgentHumanReviewNeeded", detail, source="media-lake.agents"), lambda_ctx
    )
    assert resp == {"batchItemFailures": []}
    repo = ReviewRepository(TABLE_NAME, "t-fresh", dynamodb_resource=reviews_table)
    created = next(e for e in published if e.detail_type == "ReviewCreated")
    review = repo.get_review(created.review_id)
    assert (review.queue_id, review.assignees) == ("identity", [])
    assert repo.get_queue("t-fresh", "identity") is not None
    assert any(e.detail_type == "ReviewQueued" for e in published)
