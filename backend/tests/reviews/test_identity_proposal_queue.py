"""The identity.proposal review queue.

Covers each kind's allowed decisions against its row shape, the idempotent item
create, unassigned creation, the ``proposalKind`` filter, the close and
``proposal_gone`` paths, and the service-principal detail read.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from domain.identity import (
    IdentityProposalDecision,
    IdentityProposalPayload,
    ProposalDecision,
    ProposalKind,
    allowed_proposal_decisions,
)
from domain.models import ReviewStatus

from tests.reviews.conftest import TABLE_NAME

# ---------------------------------------------------------------------------
# Decisions per kind
# ---------------------------------------------------------------------------


def _subjects(a=None, b=None, *, clusters=(True, True)):
    found = []
    for role, value, is_cluster in (("a", a, clusters[0]), ("b", b, clusters[1])):
        if value:
            key = "cluster_id" if is_cluster else "entity_id"
            found.append({"role": role, key: value})
    return found


def _payload(kind, subjects, **kw):
    return IdentityProposalPayload(proposal_id="p1", proposal_kind=kind, subjects=subjects, **kw)


def test_bind_conflict_never_offers_merge():
    with_b = _payload("voice.bind_conflict", _subjects("vs_a", "vs_b"))
    without_b = _payload("voice.bind_conflict", _subjects("vs_a"))
    assert ProposalDecision.MERGE not in with_b.allowed_decisions
    assert ProposalDecision.KEEP_DISTINCT in with_b.allowed_decisions
    assert ProposalDecision.KEEP_DISTINCT not in without_b.allowed_decisions
    with pytest.raises(ValueError, match="not allowed"):
        IdentityProposalDecision(decision="merge").check_against(with_b)


def test_same_voice_needs_two_clusters_to_merge():
    both = _payload("voice.same_voice", _subjects("vs_a", "vs_b"))
    one = _payload("voice.same_voice", _subjects("vs_a"))
    assert ProposalDecision.MERGE in both.allowed_decisions
    assert one.allowed_decisions == [ProposalDecision.DISMISS]


def test_name_variant_merge_needs_a_listed_survivor():
    payload = _payload("name.variant", _subjects("ent_a", "ent_b", clusters=(False, False)))
    IdentityProposalDecision(decision="merge", survivor_id="ent_a").check_against(payload)
    with pytest.raises(ValueError, match="survivorId"):
        IdentityProposalDecision(decision="merge", survivor_id="ent_x").check_against(payload)
    with pytest.raises(ValueError, match="survivorId"):
        IdentityProposalDecision(decision="merge").check_against(payload)


def test_voice_tag_conflict_choose_must_pick_a_listed_person():
    payload = _payload(
        "voice.voice_tag_conflict", _subjects("ent_a", "ent_b", clusters=(False, False))
    )
    IdentityProposalDecision(decision="choose", chosen_entity_id="ent_b").check_against(payload)
    with pytest.raises(ValueError, match="chosenEntityId"):
        IdentityProposalDecision(decision="choose", chosen_entity_id="ent_z").check_against(payload)


def test_every_kind_has_a_rule():
    for kind in ProposalKind:
        assert ProposalDecision.DISMISS in allowed_proposal_decisions(kind, [])


def test_decision_verbs_agree_with_effects():
    assert IdentityProposalDecision(decision="dismiss").verb == "reject"
    assert IdentityProposalDecision(decision="bind_to", target_entity_id="e").verb == "approve"


# ---------------------------------------------------------------------------
# reviews-events branches
# ---------------------------------------------------------------------------


def _record(detail_type: str, detail: dict, message_id: str = "m1") -> dict:
    envelope = {"detail-type": detail_type, "source": "media-lake.entities", "detail": detail}
    return {"messageId": message_id, "body": json.dumps(envelope)}


@pytest.fixture
def wired(monkeypatch, reviews_table):
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    from infra.repositories import ReviewRepository
    from workers.reviews_events import handler as ev

    published: list = []
    monkeypatch.setattr(ev, "publish_event", lambda e: published.append(e))
    monkeypatch.setattr(
        ev,
        "_repo_for",
        lambda tenant_id: ReviewRepository(TABLE_NAME, tenant_id, dynamodb_resource=reviews_table),
    )
    monkeypatch.setattr("infra.scheduler.ReviewScheduler", lambda *a, **k: MagicMock())
    ev._published = published  # type: ignore[attr-defined]
    return ev


def _repo(reviews_table, tenant_id="t1"):
    from infra.repositories import ReviewRepository

    return ReviewRepository(TABLE_NAME, tenant_id, dynamodb_resource=reviews_table)


def _opened(**over):
    detail = {
        "tenant_id": "t1",
        "proposal_kind": "voice.same_voice",
        "proposal_id": "vp_1",
        "subjects": [{"role": "a", "cluster_id": "vs_a"}, {"role": "b", "cluster_id": "vs_b"}],
        "score": 91.5,
        "evidence": [{"asset_id": "hour-1", "text": "S2"}],
    }
    detail.update(over)
    return detail


def test_opened_creates_one_item_and_a_redelivery_is_a_no_op(wired, reviews_table, lambda_ctx):
    event = {"Records": [_record("IdentityProposalOpened", _opened())]}
    assert wired.handler(event, lambda_ctx) == {"batchItemFailures": []}
    assert wired.handler(event, lambda_ctx) == {"batchItemFailures": []}

    review_id = wired.proposal_review_id("t1", "voice.same_voice", "vp_1")
    review = _repo(reviews_table).get_review(review_id)
    assert review is not None
    assert review.type_id == "identity"
    assert str(review.purpose) == "identity.proposal"
    assert review.identity_proposal.allowed_decisions[0] == ProposalDecision.MERGE
    assert [a.asset_id for a in review.assets] == ["hour-1"]
    assert review.queue_id == "identity"
    assert review.assignees == []
    created = [e for e in wired._published if getattr(e, "detail_type", "") == "ReviewCreated"]
    assert len(created) == 1


def test_a_newer_agreement_revision_refreshes_the_open_items_evidence(
    wired, reviews_table, lambda_ctx
):
    def variant(rev, hours):
        return _opened(
            proposal_kind="name.variant",
            proposal_id="p-a~p-b",
            subjects=[{"role": "a", "entity_id": "p-a"}, {"role": "b", "entity_id": "p-b"}],
            evidence=[{"asset_id": h, "text": "S1: voice_card"} for h in hours],
            context={"agreement_rev": rev, "agreements": hours} if rev else {},
        )

    review_id = wired.proposal_review_id("t1", "name.variant", "p-a~p-b")
    for detail in (variant(0, []), variant(2, ["h1", "h2"]), variant(1, ["h1"])):
        wired.handler({"Records": [_record("IdentityProposalOpened", detail)]}, lambda_ctx)
    payload = _repo(reviews_table).get_review(review_id).identity_proposal
    # The older revision delivered last changed nothing.
    assert [e.asset_id for e in payload.evidence] == ["h1", "h2"]
    assert int(payload.context["agreement_rev"]) == 2


def test_an_item_waits_unassigned_in_the_identity_queue(wired, reviews_table, lambda_ctx):
    detail = _opened(proposal_id="vp_2", evidence=[])
    wired.handler({"Records": [_record("IdentityProposalOpened", detail)]}, lambda_ctx)
    review = _repo(reviews_table).get_review(
        wired.proposal_review_id("t1", "voice.same_voice", "vp_2")
    )
    assert review.queue_id == "identity"
    assert review.assignees == []
    assert review.assets == []


def test_closed_cancels_an_open_item(wired, reviews_table, lambda_ctx):
    wired.handler({"Records": [_record("IdentityProposalOpened", _opened())]}, lambda_ctx)
    closed = {
        "tenant_id": "t1",
        "proposal_kind": "voice.same_voice",
        "proposal_id": "vp_1",
        "outcome": "purged",
    }
    wired.handler({"Records": [_record("IdentityProposalClosed", closed)]}, lambda_ctx)
    review = _repo(reviews_table).get_review(
        wired.proposal_review_id("t1", "voice.same_voice", "vp_1")
    )
    assert review.status == ReviewStatus.CANCELLED
    assert review.identity_proposal.outcome == "purged"


def test_apply_failed_proposal_gone_closes_the_item(wired, reviews_table, lambda_ctx):
    wired.handler({"Records": [_record("IdentityProposalOpened", _opened())]}, lambda_ctx)
    review_id = wired.proposal_review_id("t1", "voice.same_voice", "vp_1")
    failed = {"tenant_id": "t1", "review_id": review_id, "reason": "proposal_gone"}
    wired.handler({"Records": [_record("IdentityProposalApplyFailed", failed)]}, lambda_ctx)
    review = _repo(reviews_table).get_review(review_id)
    assert review.status == ReviewStatus.CANCELLED
    assert review.identity_proposal.apply_error == "proposal_gone"


def test_apply_failed_refusal_opens_a_retry_item(wired, reviews_table, lambda_ctx):
    wired.handler({"Records": [_record("IdentityProposalOpened", _opened())]}, lambda_ctx)
    review_id = wired.proposal_review_id("t1", "voice.same_voice", "vp_1")
    failed = {"tenant_id": "t1", "review_id": review_id, "reason": "co_occurring_voices"}
    wired.handler({"Records": [_record("IdentityProposalApplyFailed", failed)]}, lambda_ctx)
    retry = _repo(reviews_table).get_review(wired._retry_review_id(review_id))
    assert retry is not None
    assert retry.status == ReviewStatus.PENDING
    assert retry.identity_proposal.apply_error == "co_occurring_voices"
    assert retry.identity_proposal.retry_of == review_id


def test_a_retry_created_after_a_refresh_of_a_decided_root_takes_the_newest_evidence(
    wired, reviews_table, lambda_ctx
):
    def variant(rev, hours):
        return _opened(
            proposal_kind="name.variant",
            proposal_id="p-a~p-b",
            subjects=[{"role": "a", "entity_id": "p-a"}, {"role": "b", "entity_id": "p-b"}],
            evidence=[{"asset_id": h, "text": "S1: voice_card"} for h in hours],
            context={"agreement_rev": rev, "agreements": hours},
        )

    repo = _repo(reviews_table)
    review_id = wired.proposal_review_id("t1", "name.variant", "p-a~p-b")
    wired.handler({"Records": [_record("IdentityProposalOpened", variant(1, ["h1"]))]}, lambda_ctx)
    repo.transition_with_retry(
        repo.get_review(review_id),
        new_status=ReviewStatus.APPROVED,
        now_iso="2026-01-01T00:00:00+00:00",
    )
    # Revision 2 arrives while the root is decided and before any retry exists.
    wired.handler(
        {"Records": [_record("IdentityProposalOpened", variant(2, ["h1", "h2"]))]}, lambda_ctx
    )
    assert [e.asset_id for e in repo.get_review(review_id).identity_proposal.evidence] == ["h1"]
    failed = {"tenant_id": "t1", "review_id": review_id, "reason": "face_index_mismatch"}
    wired.handler({"Records": [_record("IdentityProposalApplyFailed", failed)]}, lambda_ctx)
    retry = repo.get_review(wired._retry_review_id(review_id))
    assert [e.asset_id for e in retry.identity_proposal.evidence] == ["h1", "h2"]
    assert int(retry.identity_proposal.context["agreement_rev"]) == 2


def test_closed_cancels_the_open_retry_item_and_keeps_the_decided_root(
    wired, reviews_table, lambda_ctx
):
    wired.handler({"Records": [_record("IdentityProposalOpened", _opened())]}, lambda_ctx)
    repo = _repo(reviews_table)
    review_id = wired.proposal_review_id("t1", "voice.same_voice", "vp_1")
    root = repo.get_review(review_id)
    repo.transition_with_retry(
        root, new_status=ReviewStatus.APPROVED, now_iso="2026-01-01T00:00:00+00:00"
    )
    failed = {"tenant_id": "t1", "review_id": review_id, "reason": "co_occurring_voices"}
    wired.handler({"Records": [_record("IdentityProposalApplyFailed", failed)]}, lambda_ctx)
    retry_id = wired._retry_review_id(review_id)
    assert repo.get_review(retry_id).status == ReviewStatus.PENDING

    closed = {
        "tenant_id": "t1",
        "proposal_kind": "voice.same_voice",
        "proposal_id": "vp_1",
        "outcome": "expired",
    }
    wired.handler({"Records": [_record("IdentityProposalClosed", closed)]}, lambda_ctx)

    assert repo.get_review(review_id).status == ReviewStatus.APPROVED
    retry = repo.get_review(retry_id)
    assert retry.status == ReviewStatus.CANCELLED
    assert retry.identity_proposal.outcome == "expired"
    cancelled = [e for e in wired._published if getattr(e, "detail_type", "") == "ReviewCancelled"]
    assert [e.review_id for e in cancelled] == [retry_id]


def test_a_close_before_the_open_keeps_the_proposal_closed(wired, reviews_table, lambda_ctx):
    closed = {
        "tenant_id": "t1",
        "proposal_kind": "voice.same_voice",
        "proposal_id": "vp_1",
        "outcome": "expired",
    }
    wired.handler({"Records": [_record("IdentityProposalClosed", closed)]}, lambda_ctx)
    wired.handler({"Records": [_record("IdentityProposalOpened", _opened())]}, lambda_ctx)

    review = _repo(reviews_table).get_review(
        wired.proposal_review_id("t1", "voice.same_voice", "vp_1")
    )
    assert review.status == ReviewStatus.CANCELLED
    created = [e for e in wired._published if getattr(e, "detail_type", "") == "ReviewCreated"]
    assert created == []


def test_an_apply_failure_after_the_close_opens_no_retry(wired, reviews_table, lambda_ctx):
    wired.handler({"Records": [_record("IdentityProposalOpened", _opened())]}, lambda_ctx)
    repo = _repo(reviews_table)
    review_id = wired.proposal_review_id("t1", "voice.same_voice", "vp_1")
    repo.transition_with_retry(
        repo.get_review(review_id),
        new_status=ReviewStatus.APPROVED,
        now_iso="2026-01-01T00:00:00+00:00",
    )
    closed = {
        "tenant_id": "t1",
        "proposal_kind": "voice.same_voice",
        "proposal_id": "vp_1",
        "outcome": "expired",
    }
    wired.handler({"Records": [_record("IdentityProposalClosed", closed)]}, lambda_ctx)
    failed = {"tenant_id": "t1", "review_id": review_id, "reason": "co_occurring_voices"}
    wired.handler({"Records": [_record("IdentityProposalApplyFailed", failed)]}, lambda_ctx)

    assert repo.get_review(review_id).identity_proposal.outcome == "expired"
    assert repo.get_review(wired._retry_review_id(review_id)) is None


# ---------------------------------------------------------------------------
# Listing filter and projection
# ---------------------------------------------------------------------------


def test_proposal_kind_compiles_to_a_term_filter():
    from infra import search_gateway

    compiled = search_gateway._request_filters({"proposal_kind": "name.variant"})
    assert {"term": {"proposal_kind": "name.variant"}} in compiled


def test_proposal_groups_are_the_kind_families_in_order():
    from domain.identity import PROPOSAL_GROUPS, proposal_group, proposal_kinds_in_group

    assert PROPOSAL_GROUPS == ("voice", "face", "name", "evidence")
    assert proposal_group(ProposalKind.FACE_SAME_FACE) == "face"
    assert proposal_group("name.variant") == "name"
    # Every kind belongs to exactly one family.
    grouped = [k for g in PROPOSAL_GROUPS for k in proposal_kinds_in_group(g)]
    assert sorted(grouped) == sorted(k.value for k in ProposalKind)
    assert proposal_kinds_in_group("nope") == []


def test_proposal_group_compiles_to_the_familys_kinds():
    from infra import search_gateway

    compiled = search_gateway._request_filters({"proposal_group": "name"})
    assert {"terms": {"proposal_kind": ["name.variant"]}} in compiled
    voice = search_gateway._request_filters({"proposal_group": "voice"})[0]["terms"]
    assert all(kind.startswith("voice.") for kind in voice["proposal_kind"])
    assert len(voice["proposal_kind"]) == 5


def test_statuses_compile_to_one_term_or_a_terms_filter():
    from infra import search_gateway

    assert search_gateway._request_filters({"statuses": ["pending"]}) == [
        {"term": {"status": "pending"}}
    ]
    assert search_gateway._request_filters({"statuses": ["approved", "rejected"]}) == [
        {"terms": {"status": ["approved", "rejected"]}}
    ]
    assert search_gateway._request_filters({"statuses": []}) == []


def test_assignee_filters_match_the_saved_filter_rules():
    from infra import search_gateway

    mine = search_gateway._request_filters({"assignee_user": "u1"})
    assert {"term": {"assignees": "u1"}} in mine
    assert {"terms": {"status": ["pending", "in_progress"]}} in mine

    nobody = search_gateway._request_filters({"unassigned": True})
    assert {"term": {"unassigned": True}} in nobody
    assert {"terms": {"status": ["pending", "in_progress"]}} in nobody

    assert search_gateway._request_filters({"assignee_user": None, "unassigned": False}) == []


class _CountsClient:
    def __init__(self, buckets):
        self.bodies = []
        self._buckets = buckets

    def search(self, *, index, body):
        self.bodies.append(body)
        return {"hits": {"hits": []}, "aggregations": {"kinds": {"buckets": self._buckets}}}


def _list_ctx():
    from shared_utilities.request_context import RequestContext

    return RequestContext(tenant_id="tenant-A", user_id="u1", teams=[], permissions=[])


def test_group_counts_fold_kinds_and_keep_every_family(monkeypatch):
    from infra import search_gateway

    client = _CountsClient(
        [
            {"key": "voice.same_voice", "doc_count": 9},
            {"key": "voice.merge_refused", "doc_count": 3},
            {"key": "name.variant", "doc_count": 5},
            {"key": "unknown.kind", "doc_count": 7},
        ]
    )
    monkeypatch.setattr(search_gateway, "_get_client", lambda: client)
    counts = search_gateway.proposal_group_counts(_list_ctx())
    assert counts == {"voice": 12, "face": 0, "name": 5, "evidence": 0}


def test_group_counts_keep_the_listing_scope_but_not_its_kind_filters(monkeypatch):
    from infra import search_gateway

    client = _CountsClient([])
    monkeypatch.setattr(search_gateway, "_get_client", lambda: client)
    search_gateway.proposal_group_counts(
        _list_ctx(),
        request_filters={
            "statuses": ["pending"],
            "unassigned": True,
            "type_id": "identity",
            "proposal_kind": "name.variant",
            "proposal_group": "name",
        },
    )
    body = client.bodies[-1]
    filters = body["query"]["bool"]["filter"]
    assert body["size"] == 0
    assert {"term": {"tenant_id": "tenant-A"}} in filters
    assert {"term": {"status": "pending"}} in filters
    assert {"term": {"type_id": "identity"}} in filters
    # The assignee tab is part of the scope: the counts follow the tab.
    assert {"term": {"unassigned": True}} in filters
    # The counts say what else is here, so the picked kind and family do not narrow them.
    assert not any("proposal_kind" in (f.get("term") or {}) for f in filters)
    assert not any("proposal_kind" in (f.get("terms") or {}) for f in filters)


def test_indexer_projects_the_proposal_kind():
    from workers.reviews_indexer import handler as indexer

    item = {
        "review_id": "rev_1",
        "tenant_id": "t1",
        "title": "x",
        "type_id": "identity",
        "queue_id": "identity",
        "purpose": "identity.proposal",
        "identity_proposal": {"proposal_id": "p", "proposal_kind": "name.variant"},
        "version": 1,
    }
    assert indexer._to_projection_document(item)["proposal_kind"] == "name.variant"


# ---------------------------------------------------------------------------
# Service-principal detail read
# ---------------------------------------------------------------------------


@pytest.fixture
def api(reviews_table, monkeypatch, lambda_ctx):
    monkeypatch.setenv("REVIEWS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("REVIEWS_INDEX", "reviews-0001")
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "x")
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    import deps
    import handler

    monkeypatch.setattr(
        deps, "get_repository", lambda tenant_id=None: _repo(reviews_table, tenant_id or _tenant())
    )
    monkeypatch.setattr(deps.EventPublisher, "publish", lambda self, event: None)
    return handler.handler, lambda_ctx


def _tenant():
    from shared_utilities.request_context import get_request_context

    return get_request_context().tenant_id


def _service_get(review_id, *, tenant="t1", perms="reviews:read"):
    return {
        "httpMethod": "GET",
        "path": f"/reviews/{review_id}",
        "resource": "/reviews/{review_id}",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"review_id": review_id},
        "queryStringParameters": None,
        "requestContext": {
            # The custom Lambda authorizer's flat context for a SigV4 service principal.
            "authorizer": {
                "principalType": "service",
                "principalId": "entities-identity-review-apply",
                "tenantId": tenant,
                "permissions": perms,
            },
            "requestId": "req-1",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _seed_item(wired, lambda_ctx):
    wired.handler({"Records": [_record("IdentityProposalOpened", _opened())]}, lambda_ctx)
    return wired.proposal_review_id("t1", "voice.same_voice", "vp_1")


def test_service_with_reviews_read_reads_the_item(api, wired, lambda_ctx):
    handler, ctx = api
    review_id = _seed_item(wired, lambda_ctx)
    resp = handler(_service_get(review_id), ctx)
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["identityProposal"]["proposalKind"] == "voice.same_voice"


def test_service_of_another_tenant_gets_404(api, wired, lambda_ctx):
    handler, ctx = api
    review_id = _seed_item(wired, lambda_ctx)
    assert handler(_service_get(review_id, tenant="t2"), ctx)["statusCode"] == 404


def test_service_without_reviews_read_gets_403(api, wired, lambda_ctx):
    handler, ctx = api
    review_id = _seed_item(wired, lambda_ctx)
    assert handler(_service_get(review_id, perms="reviews:list"), ctx)["statusCode"] == 403
