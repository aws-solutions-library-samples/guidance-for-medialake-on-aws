"""API tests for the decision route.

Covers: segmentless approve/reject, per-segment decisions + aggregate
finalization, checklist gating, idempotency replay + callback re-drive, and the
load-bearing ordering (authz BEFORE idempotency: an unauthorized caller
with a valid cached key gets 403, never the cached response).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from tests.reviews._subjects import key, subject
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
    sched = MagicMock()
    sched.create_review_schedules.return_value = ("tref", "sref")
    monkeypatch.setattr(deps, "get_scheduler", lambda: sched)
    monkeypatch.setattr(deps.EventPublisher, "publish", lambda self, event: None)

    # Asset gateway resolves no owner (self-review does not fire in these tests).
    from domain.access import AssetOwnerFacts

    monkeypatch.setattr(deps.AssetGateway, "owner_facts", lambda self, t, a: AssetOwnerFacts())
    monkeypatch.setattr(deps.AssetGateway, "asset_exists", lambda self, t, a: True)

    # Capture SFN callbacks.
    from infra import sfn_callback

    calls = {"success": [], "failure": []}
    monkeypatch.setattr(
        sfn_callback,
        "send_success",
        lambda review, payload, stamper=None: (
            calls["success"].append((review.review_id, payload)) or True
        ),
    )
    monkeypatch.setattr(
        sfn_callback,
        "send_failure",
        lambda review, **kw: calls["failure"].append(review.review_id) or True,
    )
    return calls


@pytest.fixture
def handler_fn(env, lambda_ctx):
    import handler

    return handler.handler, lambda_ctx, env


def _repo(reviews_table):
    from infra.repositories import ReviewRepository

    return ReviewRepository(TABLE_NAME, "tenant-A", dynamodb_resource=reviews_table)


def _seed_review(reviews_table, *, segments=None, requires_checklist=False, workflow=False):
    from domain.models import (
        ChecklistItem,
        Priority,
        Review,
        ReviewAsset,
        ReviewStatus,
        ReviewType,
    )

    repo = _repo(reviews_table)
    repo.put_review_type(
        ReviewType(
            type_id="general",
            tenant_id="tenant-A",
            name="General",
            requires_checklist=requires_checklist,
            checklist_items=[ChecklistItem(id="c1", label="Legal ok", required=True)]
            if requires_checklist
            else [],
        )
    )
    seg_objs = [subject(sid) for sid in (segments or [])]
    review = Review(
        review_id="rev_1",
        tenant_id="tenant-A",
        title="t",
        type_id="general",
        priority=Priority.NORMAL,
        status=ReviewStatus.PENDING,
        queue_id="general",
        assignees=["reviewer-1"],
        assets=[ReviewAsset(asset_id="a1", subjects=seg_objs)],
        due_at="2026-09-01T00:00:00Z",
        version=1,
        created_by="creator",
        created_at="2026-07-22T00:00:00Z",
        step_token="tok-123" if workflow else None,
        workflow_execution_id="wf-1" if workflow else None,
    )
    repo.create_review(review)
    return repo


def _event(method, path, *, body=None, claims=None, path_params=None, headers=None):
    base_claims = {
        "custom:tenant_id": "tenant-A",
        "sub": "reviewer-1",
        "custom:permissions": "reviews:decide",
    }
    if claims:
        base_claims.update(claims)
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json", **(headers or {})},
        "pathParameters": path_params or {},
        "queryStringParameters": None,
        "requestContext": {"authorizer": {"claims": base_claims}, "requestId": "req-1"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _decision_event(body, *, idem="idem-1", claims=None):
    return _event(
        "POST",
        "/reviews/rev_1/decision",
        body=body,
        claims=claims,
        path_params={"review_id": "rev_1"},
        headers={"Idempotency-Key": idem} if idem else {},
    )


# ---------------------------------------------------------------------------
# Segmentless decision
# ---------------------------------------------------------------------------


def test_segmentless_approve_finalizes(handler_fn, reviews_table):
    handler, ctx, calls = handler_fn
    _seed_review(reviews_table)
    resp = handler(_decision_event({"decision": "approve"}), ctx)
    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["status"] == "approved"
    assert data["finalized"] is True


def test_decision_requires_idempotency_key(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    resp = handler(_decision_event({"decision": "approve"}, idem=None), ctx)
    assert resp["statusCode"] == 422
    assert json.loads(resp["body"])["error"]["code"] == "VALIDATION_ERROR"


def test_request_changes_requires_notes(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    resp = handler(_decision_event({"decision": "request_changes"}), ctx)
    assert resp["statusCode"] == 422


def test_reserved_verb_rejected(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    resp = handler(_decision_event({"decision": "accepted_with_notes"}), ctx)
    assert resp["statusCode"] == 422
    assert json.loads(resp["body"])["error"]["code"] == "INVALID_DECISION"


def test_checklist_incomplete_blocks_approve(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, requires_checklist=True)
    resp = handler(_decision_event({"decision": "approve"}), ctx)
    assert resp["statusCode"] == 422
    assert json.loads(resp["body"])["error"]["code"] == "CHECKLIST_INCOMPLETE"


def test_checklist_camelcase_wire_payload_accepted(handler_fn, reviews_table):
    """The wire sends ``checklist: [{itemId, checked}]`` (camelCase) — it must
    map onto ``item_id`` and satisfy the checklist gate, not 400 with a field error."""
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, requires_checklist=True)
    resp = handler(
        _decision_event(
            {
                "decision": "approve",
                "checklist": [{"itemId": "c1", "checked": True}],
            }
        ),
        ctx,
    )
    assert resp["statusCode"] < 300, resp["body"]
    assert json.loads(resp["body"])["data"]["status"] == "approved"


def test_not_assigned_caller_403(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    resp = handler(
        _decision_event(
            {"decision": "approve"},
            claims={"sub": "stranger", "custom:permissions": "reviews:decide"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["error"]["code"] == "NOT_ASSIGNED"


def test_service_principal_cannot_decide(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    ev = _decision_event({"decision": "approve"})
    ev["requestContext"]["authorizer"]["claims"]["principalType"] = "service"
    resp = handler(ev, ctx)
    assert resp["statusCode"] == 403


def test_already_decided_returns_409(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    handler(_decision_event({"decision": "approve"}, idem="k1"), ctx)
    # A different key + already-terminal review → 409 REVIEW_ALREADY_DECIDED.
    resp = handler(_decision_event({"decision": "reject"}, idem="k2"), ctx)
    assert resp["statusCode"] == 409
    assert json.loads(resp["body"])["error"]["code"] == "REVIEW_ALREADY_DECIDED"


# ---------------------------------------------------------------------------
# Idempotency replay + authz-first ordering + callback re-drive
# ---------------------------------------------------------------------------


def test_idempotent_replay_returns_same_response(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    first = handler(_decision_event({"decision": "approve"}, idem="rk"), ctx)
    second = handler(_decision_event({"decision": "approve"}, idem="rk"), ctx)
    assert first["statusCode"] == 201
    # A replay echoes the cached body (200 OK on the idempotent replay path).
    assert second["statusCode"] in (200, 201)
    assert json.loads(first["body"])["data"] == json.loads(second["body"])["data"]


def test_idempotency_conflict_different_body(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    handler(_decision_event({"decision": "approve"}, idem="rk"), ctx)
    resp = handler(_decision_event({"decision": "reject"}, idem="rk"), ctx)
    assert resp["statusCode"] == 409
    assert json.loads(resp["body"])["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_fr063_unauthorized_caller_with_cached_key_gets_403_not_cache(handler_fn, reviews_table):
    """Authz runs BEFORE idempotency — the cache never leaks to a
    caller who is not currently entitled."""
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    # Authorized reviewer decides, populating the idempotency cache under "shared".
    handler(_decision_event({"decision": "approve"}, idem="shared"), ctx)
    # A stranger replays the SAME key — must get 403, not the cached 201 body.
    resp = handler(
        _decision_event(
            {"decision": "approve"},
            idem="shared",
            claims={"sub": "stranger", "custom:permissions": "reviews:decide"},
        ),
        ctx,
    )
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["error"]["code"] == "NOT_ASSIGNED"


def test_cache_hit_redrives_callback_when_undelivered(handler_fn, reviews_table, monkeypatch):
    """F3: on a cache hit, re-drive the workflow callback if callbackDeliveredAt
    is unset."""
    handler, ctx, calls = handler_fn
    _seed_review(reviews_table, workflow=True)
    # First decision — our patched send_success does NOT stamp callback_delivered_at.
    handler(_decision_event({"decision": "approve"}, idem="wfk"), ctx)
    calls["success"].clear()
    # Replay — callback_delivered_at is still unset, so the replay re-drives it.
    resp = handler(_decision_event({"decision": "approve"}, idem="wfk"), ctx)
    assert resp["statusCode"] in (200, 201)
    assert calls["success"], "callback was not re-driven on cache hit"


def test_cache_hit_redrive_sends_verb_not_status_with_segments(handler_fn, reviews_table):
    """B2: an undelivered-callback re-drive sends the routed VERB ("approve"),
    never the STATUS ("approved"), and carries subjectDecisions[] for a
    segmented review (matching the primary-path _finalize payload)."""
    handler, ctx, calls = handler_fn
    _seed_review(reviews_table, segments=["s1", "s2"], workflow=True)
    # Finalize the segmented review (mixed → partially_approved).
    handler(_decision_event({"decision": "approve", "subjectKey": key("s1")}, idem="sa"), ctx)
    handler(_decision_event({"decision": "reject", "subjectKey": key("s2")}, idem="sb"), ctx)
    calls["success"].clear()
    # Replay the last (finalizing) call — callback_delivered_at is still unset.
    resp = handler(_decision_event({"decision": "reject", "subjectKey": key("s2")}, idem="sb"), ctx)
    assert resp["statusCode"] in (200, 201)
    assert calls["success"], "callback was not re-driven on cache hit"
    _, payload = calls["success"][-1]
    # The routed decision is the AGGREGATE, never the last subject's verb (RV-038).
    assert payload["decision"] == "partially_approved"
    assert payload["status"] == "partially_approved"
    assert payload["subjectDecisions"], "subjectDecisions omitted on re-drive"
    seg_ids = {d["subjectKey"] for d in payload["subjectDecisions"]}
    assert seg_ids == {key("s1"), key("s2")}


def test_request_changes_replay_recreates_lost_change_request(handler_fn, reviews_table):
    """E1: a request_changes decision whose CHANGE_REQUEST# was lost to a
    post-commit crash is re-created on replay, and changeRequestIds is returned
    (the cached payload was written before the CR existed)."""
    handler, ctx, _ = handler_fn
    repo = _seed_review(reviews_table)

    # First decision creates the CR under key "rc".
    first = handler(
        _decision_event({"decision": "request_changes", "notes": "fix the intro"}, idem="rc"),
        ctx,
    )
    assert first["statusCode"] == 201

    # Simulate the crash window: delete the CHANGE_REQUEST# item that the
    # primary path created AFTER the committed transaction + cached response.
    from infra import keys

    crs = repo.list_change_requests("rev_1")
    assert len(crs) == 1
    repo.table.delete_item(
        Key={
            "PK": keys.review_pk("tenant-A", "rev_1"),
            "SK": keys.change_request_sk(crs[0].change_request_id),
        }
    )
    assert repo.list_change_requests("rev_1") == []

    # Replay the same key — the recovery re-creates the CR and returns its id.
    resp = handler(
        _decision_event({"decision": "request_changes", "notes": "fix the intro"}, idem="rc"),
        ctx,
    )
    assert resp["statusCode"] in (200, 201)
    data = json.loads(resp["body"])["data"]
    assert data.get("changeRequestIds"), "changeRequestIds not returned on replay"
    # The CR now exists again on the current cycle.
    recreated = repo.list_change_requests("rev_1")
    assert len(recreated) == 1
    assert data["changeRequestIds"] == [recreated[0].change_request_id]


# ---------------------------------------------------------------------------
# Per-segment decisions
# ---------------------------------------------------------------------------


def test_segment_decision_stays_in_progress_until_last(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, segments=["s1", "s2"])
    resp = handler(
        _decision_event({"decision": "approve", "subjectKey": key("s1")}, idem="s1k"), ctx
    )
    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["finalized"] is False
    assert data["subjectKey"] == key("s1")


def test_segment_decisions_finalize_partial_approved(handler_fn, reviews_table):
    handler, ctx, calls = handler_fn
    _seed_review(reviews_table, segments=["s1", "s2"])
    handler(_decision_event({"decision": "approve", "subjectKey": key("s1")}, idem="s1k"), ctx)
    resp = handler(
        _decision_event({"decision": "reject", "subjectKey": key("s2")}, idem="s2k"), ctx
    )
    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["finalized"] is True
    # mixed → partially_approved (RV-3 active in P1).
    assert data["status"] == "partially_approved"
    first = next(d for d in data["subjectDecisions"] if d["subjectKey"] == key("s1"))
    assert first["decision"] == "approved"
    assert first["ref"]["kind"] == "asset_segment"


def test_segment_missing_segment_id_422(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, segments=["s1"])
    resp = handler(_decision_event({"decision": "approve"}, idem="x"), ctx)
    assert resp["statusCode"] == 422
    assert json.loads(resp["body"])["error"]["code"] == "VALIDATION_ERROR"


def test_segment_id_on_segmentless_422(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)
    resp = handler(
        _decision_event({"decision": "approve", "subjectKey": key("nope")}, idem="x"), ctx
    )
    assert resp["statusCode"] == 422


def test_unknown_segment_id_422(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, segments=["s1"])
    resp = handler(
        _decision_event({"decision": "approve", "subjectKey": key("ghost")}, idem="x"), ctx
    )
    assert resp["statusCode"] == 422


def test_segment_already_decided_409(handler_fn, reviews_table):
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, segments=["s1", "s2"])
    handler(_decision_event({"decision": "approve", "subjectKey": key("s1")}, idem="a"), ctx)
    resp = handler(_decision_event({"decision": "reject", "subjectKey": key("s1")}, idem="b"), ctx)
    assert resp["statusCode"] == 409
    assert json.loads(resp["body"])["error"]["code"] == "REVIEW_ALREADY_DECIDED"


# ---------------------------------------------------------------------------
# Regression: decidedBy/decision stamping + self-review 422
# ---------------------------------------------------------------------------


def test_finalize_stamps_decided_by_and_decision_on_metadata(handler_fn, reviews_table):
    """The METADATA item carries decided_by + decision after finalize."""
    handler, ctx, _ = handler_fn
    repo = _seed_review(reviews_table)
    resp = handler(_decision_event({"decision": "approve"}), ctx)
    assert resp["statusCode"] == 201
    data = json.loads(resp["body"])["data"]
    assert data["decidedBy"] == "reviewer-1"
    assert data["decision"] == "approve"
    review = repo.get_review("rev_1")
    assert review.decided_by == "reviewer-1"
    assert review.decision == "approve"


def test_asset_owner_decide_is_422_self_review_forbidden(handler_fn, reviews_table, monkeypatch):
    """The asset owner gets the distinct 422, not the generic 403."""
    handler, ctx, _ = handler_fn
    _seed_review(reviews_table)

    import deps
    from domain.access import AssetOwnerFacts

    monkeypatch.setattr(
        deps.AssetGateway,
        "owner_facts",
        lambda self, t, a: AssetOwnerFacts(assigned_owner="reviewer-1"),
    )
    resp = handler(_decision_event({"decision": "approve"}), ctx)
    assert resp["statusCode"] == 422
    assert json.loads(resp["body"])["error"]["code"] == "SELF_REVIEW_FORBIDDEN"


def test_concurrent_decisions_on_different_subjects_both_land(
    handler_fn, reviews_table, monkeypatch
):
    """Two reviewers deciding DIFFERENT subjects at once race on the review version.

    The loser re-reads and retries rather than being told its subject was already
    decided — and because the last one in sees both rows, the review finalizes.
    """
    from domain.models import SubjectDecision
    from infra.repositories import ReviewRepository

    handler, ctx, _ = handler_fn
    _seed_review(reviews_table, segments=["s1", "s2"])
    original = ReviewRepository.apply_subject_decision
    raced = {"done": False}

    def racing(self, review_id, **kw):
        if not raced["done"] and kw["subject_key"] == key("s2"):
            raced["done"] = True
            # Another reviewer's decision on s1 lands between our read and our write.
            original(
                self,
                review_id,
                subject_key=key("s1"),
                decision=SubjectDecision.APPROVED,
                decided_by="other",
                expected_version=kw["expected_version"],
                now_iso=kw["now_iso"],
            )
        return original(self, review_id, **kw)

    monkeypatch.setattr(ReviewRepository, "apply_subject_decision", racing)
    resp = handler(
        _decision_event({"decision": "reject", "subjectKey": key("s2")}, idem="race"), ctx
    )
    assert resp["statusCode"] == 201, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["finalized"] is True
    assert data["status"] == "partially_approved"
