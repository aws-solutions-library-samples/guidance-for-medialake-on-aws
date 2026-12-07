# ruff: noqa: F811 — `env` and `handler_fn` are fixtures imported from the identity suite
"""Regression tests for identity-review findings.

- A deferral on a standalone review moves its timeout to the revisit time; a
  workflow review keeps its timeout (the pipeline heartbeat is a hard deadline).
- RV-020: ``revisitAfter`` must be a future instant with a timezone.
"""

from __future__ import annotations

import pytest

from tests.reviews.test_api_identity import (  # noqa: F401
    FUTURE_REVISIT,
    _decision_event,
    _repo,
    _seed_identity_review,
    env,
    handler_fn,
)


def _defer(revisit_after):
    return {
        "decision": "request_changes",
        "notes": "need more frames",
        "identityDecision": {
            "kind": "defer",
            "defer": {"reason": "need more frames", "revisitAfter": revisit_after},
        },
    }


def test_a_standalone_deferral_moves_the_timeout(handler_fn, reviews_table, monkeypatch):
    """The deadline moves one review window PAST the revisit time, so the review is
    neither timed out nor flagged overdue at the moment it comes back."""
    from datetime import timedelta

    import deps

    from shared_utilities.time_utils import from_iso

    handler, ctx, _ = handler_fn
    replaced = []

    class _Sched:
        def replace_both(self, **kw):
            replaced.append(kw)
            return "tref-deferred", "sref-deferred"

    monkeypatch.setattr(deps, "get_scheduler", lambda: _Sched())
    repo = _seed_identity_review(reviews_table)
    # A review created through the API always has a deadline; the fixture does not.
    review = repo.get_review("rev_id_1")
    repo.update_review_metadata(
        "rev_id_1",
        expected_version=review.version,
        attrs={"timeout_at": "2026-11-12T00:00:00Z", "due_at": "2026-11-12T00:00:00Z"},
        now_iso="2026-11-11T00:00:00Z",
    )
    window = timedelta(hours=review.sla_hours or 24.0)
    resp = handler(_decision_event("rev_id_1", _defer(FUTURE_REVISIT)), ctx)
    assert resp["statusCode"] == 201, resp["body"]
    review = _repo(reviews_table).get_review("rev_id_1")
    # The deadline is one window past the revisit; the timeout adds the overdue grace.
    assert from_iso(review.due_at) == from_iso(FUTURE_REVISIT) + window
    assert from_iso(review.timeout_at) == from_iso(review.due_at) + timedelta(
        hours=review.overdue_grace_hours
    )
    assert (review.timeout_schedule_ref, review.sla_schedule_ref) == (
        "tref-deferred",
        "sref-deferred",
    )
    assert replaced == [
        {
            "tenant_id": "tenant-A",
            "review_id": "rev_id_1",
            "timeout_at": review.timeout_at,
            "due_at": review.due_at,
        }
    ]


def test_a_deferral_resorts_the_queue_and_clears_an_old_breach(
    handler_fn, reviews_table, monkeypatch
):
    """A deferral re-sorts the queue and clears an old breach."""
    import deps

    handler, ctx, _ = handler_fn

    class _Sched:
        def replace_both(self, **kw):
            return "t", "s"

    monkeypatch.setattr(deps, "get_scheduler", lambda: _Sched())
    repo = _seed_identity_review(reviews_table)
    review = repo.get_review("rev_id_1")
    repo.update_review_metadata(
        "rev_id_1",
        expected_version=review.version,
        attrs={"timeout_at": "2026-11-12T00:00:00Z", "due_at": "2026-11-12T00:00:00Z"},
        now_iso="2026-11-11T00:00:00Z",
    )
    assert repo.mark_sla_breached(
        repo.get_review("rev_id_1"), breached_at="2026-11-12T00:00:00Z", needs_staffing=False
    )
    resp = handler(_decision_event("rev_id_1", _defer(FUTURE_REVISIT)), ctx)
    assert resp["statusCode"] == 201, resp["body"]
    after = repo.get_review("rev_id_1")
    assert after.sla_breached_at is None and after.is_overdue is False
    open_rows = [r for r in repo.list_assignment_rows("rev_id_1") if r.is_open]
    assert open_rows and all(after.due_at in (r.gsi2_sk or "") for r in open_rows)


def test_a_workflow_deferral_keeps_the_timeout(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_identity_review(reviews_table, workflow=True)
    before = _repo(reviews_table).get_review("rev_id_1").timeout_at
    resp = handler(_decision_event("rev_id_1", _defer(FUTURE_REVISIT)), ctx)
    assert resp["statusCode"] == 201, resp["body"]
    assert _repo(reviews_table).get_review("rev_id_1").timeout_at == before


@pytest.mark.parametrize("bad", ["2020-01-01T00:00:00Z", "2099-01-01T00:00:00", "whenever"])
def test_a_revisit_time_must_be_a_future_instant_with_a_timezone(handler_fn, reviews_table, bad):
    handler, ctx, _ = handler_fn
    _seed_identity_review(reviews_table)
    resp = handler(_decision_event("rev_id_1", _defer(bad)), ctx)
    assert resp["statusCode"] == 422, resp["body"]


def _create_identity_review(handler, ctx, reviews_table, permissions):
    import json

    from domain.models import ReviewType

    from tests.reviews.test_api_identity import _event

    _repo(reviews_table).put_review_type(
        ReviewType(type_id="identity", tenant_id="tenant-A", name="Identity")
    )
    body = {
        "title": "Who is this?",
        "typeId": "identity",
        "assets": [{"assetId": "a1"}],
        "assignees": ["reviewer-1"],
        "purpose": "identity.merge",
        "identityMerge": {"leftEntityId": "e-1", "rightEntityId": "e-2"},
    }
    resp = handler(
        _event("POST", "/reviews", body=body, claims={"custom:permissions": permissions}), ctx
    )
    return resp["statusCode"], json.loads(resp["body"])


def test_a_user_without_entity_edit_cannot_open_an_identity_review(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    status, _ = _create_identity_review(handler, ctx, reviews_table, "reviews:create")
    assert status == 403


def test_a_user_with_entity_edit_can_open_an_identity_review(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    status, body = _create_identity_review(
        handler, ctx, reviews_table, "reviews:create,entities:update"
    )
    assert status == 201, body


# --- RV-048: the generic verb must match the identity kind ----------------------------


@pytest.mark.parametrize(
    ("verb", "outcome"),
    [
        ("reject", {"kind": "name", "target": {"entityId": "e-1"}}),
        ("approve", {"kind": "reject_not_person"}),
        ("approve", _defer(FUTURE_REVISIT)["identityDecision"]),
    ],
)
def test_a_verb_that_contradicts_the_identity_kind_is_refused(
    handler_fn, reviews_table, verb, outcome
):
    handler, ctx, _ = handler_fn
    _seed_identity_review(reviews_table)
    resp = handler(
        _decision_event("rev_id_1", {"decision": verb, "identityDecision": outcome}), ctx
    )
    assert resp["statusCode"] in (400, 422), resp["body"]
    assert "contradicts" in resp["body"]
    assert _repo(reviews_table).get_review("rev_id_1").status.value == "pending"


# --- The deferral commits as one transaction ---


def test_a_reviewer_skipped_mid_request_cannot_defer(handler_fn, reviews_table, monkeypatch):
    from domain.models import AssignmentType, RowState
    from infra.repositories import ReviewRepository

    handler, ctx, _ = handler_fn
    repo = _seed_identity_review(reviews_table)
    real = ReviewRepository.commit_deferral

    def skipped_meanwhile(self, review_id, **kwargs):
        self.close_row(
            review_id, "reviewer-1", AssignmentType.USER, RowState.SKIPPED, closed_at="x"
        )
        return real(self, review_id, **kwargs)

    monkeypatch.setattr(ReviewRepository, "commit_deferral", skipped_meanwhile)
    resp = handler(_decision_event("rev_id_1", _defer(FUTURE_REVISIT)), ctx)
    assert resp["statusCode"] == 403, resp["body"]
    assert repo.get_review("rev_id_1").identity_deferred_until is None


def test_a_reused_key_cannot_overwrite_a_deferral(handler_fn, reviews_table, monkeypatch):
    from infra.repositories import ReviewRepository

    handler, ctx, _ = handler_fn
    repo = _seed_identity_review(reviews_table)
    first = handler(_decision_event("rev_id_1", _defer(FUTURE_REVISIT), idem="k"), ctx)
    assert first["statusCode"] == 201, first["body"]
    stored = repo.get_idempotency("rev_id_1", "k").response

    real = ReviewRepository.get_idempotency
    misses = {"left": 1}

    def stale_once(self, review_id, idem_key):
        if misses["left"]:
            misses["left"] -= 1
            return None
        return real(self, review_id, idem_key)

    monkeypatch.setattr(ReviewRepository, "get_idempotency", stale_once)
    other = _defer("2099-06-01T00:00:00Z")
    second = handler(_decision_event("rev_id_1", other, idem="k"), ctx)
    assert second["statusCode"] == 409, second["body"]
    assert real(repo, "rev_id_1", "k").response == stored
    assert repo.get_review("rev_id_1").identity_deferred_until == FUTURE_REVISIT
