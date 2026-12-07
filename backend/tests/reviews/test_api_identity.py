"""API tests for the identity-review surface.

Two routes' worth of behaviour, and the tests concentrate on the parts an erasure or a
mis-scoped capability would get wrong:

**``POST /reviews/identity/redact``** — the identity erasure worker's route, and a hard
dependency of the erasure contract. Reviews are redacted, never deleted (a resolved
decision is an audit record); an OPEN review about an erased person is additionally
cancelled (leaving it in a queue asks a reviewer to name somebody who exercised a right
to erasure); a review holding nothing about the erased identity is left completely alone
(an erasure that touched unrelated reviews would be a second privacy problem dressed as
a fix); and it is service-principals-only, checked in-handler as well as at the edge.

**``POST /reviews/{id}/decision`` on an identity review** — the capability refinement
runs BEFORE the idempotency lookup (authz-first ordering, so a cached response cannot leak to
a reviewer who lacks the authority to name a person), an identity review requires an
``identityDecision``, a generic review refuses one, and the full typed decision rides the
SFN callback so the pipeline's post-review step re-derives nothing.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from tests.reviews.conftest import TABLE_NAME

#: A revisit time the API accepts. Computed, not written down: a deferral must point at
#: the future, and a literal date turns this suite red the day it passes.
FUTURE_REVISIT = (
    __import__("datetime").datetime.now(__import__("datetime").UTC)
    + __import__("datetime").timedelta(days=30)
).strftime("%Y-%m-%dT%H:%M:%SZ")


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

    from domain.access import AssetOwnerFacts

    monkeypatch.setattr(deps.AssetGateway, "owner_facts", lambda self, t, a: AssetOwnerFacts())
    monkeypatch.setattr(deps.AssetGateway, "asset_exists", lambda self, t, a: True)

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

    # The keep-distinct write is a real cross-service call. Recorded rather than
    # allowed out: what the tests care about is WHICH decisions produce a suppression and
    # what pair it names, not urllib.
    from infra import entities_client

    calls["constraints"] = []

    def _record(**kwargs):
        calls["constraints"].append(kwargs)
        return {"data": {}}

    monkeypatch.setattr(entities_client, "record_negative_constraint", _record)
    calls["merges"] = []

    def _merge(**kwargs):
        calls["merges"].append(kwargs)
        return {"data": {}}

    monkeypatch.setattr(entities_client, "merge_identity", _merge)
    return calls


@pytest.fixture
def handler_fn(env, lambda_ctx):
    import handler

    return handler.handler, lambda_ctx, env


def _repo(reviews_table, tenant="tenant-A"):
    from infra.repositories import ReviewRepository

    return ReviewRepository(TABLE_NAME, tenant, dynamodb_resource=reviews_table)


def _naming_payload(*, match_entity="e-erased", with_prefill=False):
    return {
        "candidate_ref": {
            "run_id": "nr-1",
            "cluster_id": "cl-0000",
            "artifact_uri": "s3://a/m.json",
        },
        "asset_id": "a1",
        "subject_occurrences": [
            {
                "track_id": "t1",
                "time_start_ms": 0,
                "time_end_ms": 4000,
                "crop_keys": ["tenants/tenant-A/faces/cl-0000/crop-0.jpg"],
            }
        ],
        "celebrity_vote": {"name": "Jane Doe", "score": 96.2, "datapoints": 14},
        "ranked_matches": [
            {
                "entity_id": match_entity,
                "similarity": 91.4,
                "face_model_version": "7.0",
                "matched_face_id": "face-abc",
                "thumbnail_crop_key": "tenants/tenant-A/faces/e-erased/thumb.jpg",
            }
        ],
        "prefill": (
            {"source": "collection_match", "entity_id": match_entity, "name": "Jane Doe"}
            if with_prefill
            else None
        ),
    }


def _seed_identity_review(
    reviews_table,
    *,
    review_id="rev_id_1",
    purpose="identity.naming",
    status="pending",
    match_entity="e-erased",
    workflow=False,
):
    from domain.identity import IdentityMergePayload, IdentityNamingPayload, ReviewPurpose
    from domain.models import (
        Priority,
        Review,
        ReviewAsset,
        ReviewMode,
        ReviewStatus,
        ReviewType,
    )

    repo = _repo(reviews_table)
    repo.put_review_type(ReviewType(type_id="identity", tenant_id="tenant-A", name="Identity"))

    kwargs: dict = {"purpose": ReviewPurpose(purpose)}
    if purpose == "identity.naming":
        kwargs["identity_naming"] = IdentityNamingPayload.model_validate(
            _naming_payload(match_entity=match_entity)
        )
    elif purpose == "identity.merge":
        kwargs["identity_merge"] = IdentityMergePayload(
            left_entity_id=match_entity, right_entity_id="e-other"
        )
        kwargs["mode"] = ReviewMode.COMPARISON

    review = Review(
        review_id=review_id,
        tenant_id="tenant-A",
        title="Who is this?",
        type_id="identity",
        priority=Priority.NORMAL,
        status=ReviewStatus(status),
        queue_id="general",
        assignees=["reviewer-1"],
        assets=[ReviewAsset(asset_id="a1")],
        due_at="2026-09-01T00:00:00Z",
        version=1,
        created_by="creator",
        created_at="2026-07-22T00:00:00Z",
        step_token="tok-123" if workflow else None,
        workflow_execution_id="wf-1" if workflow else None,
        **kwargs,
    )
    repo.create_review(review)
    return repo


def _seed_generic_review(reviews_table, *, review_id="rev_gen_1"):
    from domain.models import (
        Priority,
        Review,
        ReviewAsset,
        ReviewStatus,
        ReviewType,
    )

    repo = _repo(reviews_table)
    repo.put_review_type(ReviewType(type_id="general", tenant_id="tenant-A", name="General"))
    repo.create_review(
        Review(
            review_id=review_id,
            tenant_id="tenant-A",
            title="t",
            type_id="general",
            priority=Priority.NORMAL,
            status=ReviewStatus.PENDING,
            queue_id="general",
            assignees=["reviewer-1"],
            assets=[ReviewAsset(asset_id="a1")],
            due_at="2026-09-01T00:00:00Z",
            version=1,
            created_by="creator",
            created_at="2026-07-22T00:00:00Z",
        )
    )
    return repo


def _event(method, path, *, body=None, claims=None, path_params=None, headers=None, service=False):
    base_claims = {
        "custom:tenant_id": "tenant-A",
        "sub": "reviewer-1",
        "custom:permissions": "reviews:decide,reviews.identity:decide",
    }
    if claims:
        base_claims.update(claims)
    request_context: dict = {"authorizer": {"claims": base_claims}, "requestId": "req-1"}
    if service:
        # A SigV4 service principal: the authorizer resolves principalType, and the
        # redaction route refuses anything else.
        request_context["authorizer"] = {
            "principalType": "service",
            "principalId": "entities-erasure-worker",
            "tenantId": "tenant-A",
            "permissions": "reviews.identity:redact",
        }
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json", **(headers or {})},
        "pathParameters": path_params or {},
        "queryStringParameters": None,
        "requestContext": request_context,
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _redact_event(*, asset_id="a1", entity_id="e-erased", erasure_id="er-1", service=True):
    return _event(
        "POST",
        "/reviews/identity/redact",
        body={"assetId": asset_id, "entityId": entity_id, "erasureId": erasure_id},
        service=service,
    )


def _decision_event(review_id, body, *, idem="idem-1", claims=None):
    return _event(
        "POST",
        f"/reviews/{review_id}/decision",
        body=body,
        claims=claims,
        path_params={"review_id": review_id},
        headers={"Idempotency-Key": idem},
    )


# ---------------------------------------------------------------------------
# POST /reviews/identity/redact
# ---------------------------------------------------------------------------


class TestIdentityRedaction:
    def test_it_clears_the_personal_data_and_keeps_the_review(self, handler_fn, reviews_table):
        """A resolved decision is an audit record — erasing the record that somebody
        decided something is not what a right to erasure asks for."""
        handler, ctx, _ = handler_fn
        repo = _seed_identity_review(reviews_table)

        resp = handler(_redact_event(), ctx)

        assert resp["statusCode"] == 200
        data = json.loads(resp["body"])["data"]
        assert data["reviewsRedacted"] == 1

        review = repo.get_review("rev_id_1")
        assert review is not None  # not deleted
        payload = review.identity_naming
        assert payload.subject_occurrences == []
        assert payload.ranked_matches == []
        assert payload.celebrity_vote is None
        assert payload.prefill is None
        # The decision skeleton survives.
        assert payload.candidate_ref.run_id == "nr-1"
        assert payload.asset_id == "a1"

    def test_it_records_which_erasure_did_it(self, handler_fn, reviews_table):
        """The counterpart to the cleared fields, which by design say nothing."""
        handler, ctx, _ = handler_fn
        repo = _seed_identity_review(reviews_table)
        handler(_redact_event(erasure_id="er-42"), ctx)
        review = repo.get_review("rev_id_1")
        assert review.identity_redactions
        assert review.identity_redactions[0]["erasure_id"] == "er-42"

    def test_an_open_review_is_also_cancelled(self, handler_fn, reviews_table):
        """Leaving it in a queue would ask a reviewer to name somebody who has exercised
        their right to be erased — and the evidence they would need is what was just
        removed."""
        handler, ctx, _ = handler_fn
        repo = _seed_identity_review(reviews_table, status="pending")
        resp = handler(_redact_event(), ctx)
        assert json.loads(resp["body"])["data"]["reviewsCancelled"] == 1
        review = repo.get_review("rev_id_1")
        assert review.status.value == "cancelled"
        assert review.cancel_reason == "identity_erased"

    def test_a_decided_review_is_redacted_but_not_re_transitioned(self, handler_fn, reviews_table):
        handler, ctx, _ = handler_fn
        repo = _seed_identity_review(reviews_table, status="approved")
        resp = handler(_redact_event(), ctx)
        data = json.loads(resp["body"])["data"]
        assert data["reviewsRedacted"] == 1
        assert data["reviewsCancelled"] == 0
        assert repo.get_review("rev_id_1").status.value == "approved"

    def test_a_review_about_somebody_else_is_left_completely_alone(self, handler_fn, reviews_table):
        """An erasure that touched unrelated reviews would be a second privacy problem
        dressed as a fix."""
        handler, ctx, _ = handler_fn
        repo = _seed_identity_review(reviews_table, match_entity="e-someone-else")
        resp = handler(_redact_event(entity_id="e-erased"), ctx)
        assert json.loads(resp["body"])["data"]["reviewsRedacted"] == 0
        review = repo.get_review("rev_id_1")
        assert review.identity_naming.ranked_matches  # untouched
        assert review.status.value == "pending"

    def test_a_generic_review_on_the_same_asset_is_untouched(self, handler_fn, reviews_table):
        handler, ctx, _ = handler_fn
        repo = _seed_generic_review(reviews_table)
        resp = handler(_redact_event(), ctx)
        assert json.loads(resp["body"])["data"]["reviewsRedacted"] == 0
        assert repo.get_review("rev_gen_1").status.value == "pending"

    def test_a_merge_review_is_redacted_when_either_side_is_the_erased_identity(
        self, handler_fn, reviews_table
    ):
        """Both sides' evidence is about the pair, so leaving one side's crops would
        leave the erased person's face in place."""
        handler, ctx, _ = handler_fn
        repo = _seed_identity_review(
            reviews_table, review_id="rev_merge_1", purpose="identity.merge"
        )
        resp = handler(_redact_event(), ctx)
        assert json.loads(resp["body"])["data"]["reviewsRedacted"] == 1
        payload = repo.get_review("rev_merge_1").identity_merge
        assert payload.evidence.left_occurrences == []
        # The erased side is marked; the surviving side still names a real identity.
        assert payload.left_entity_id == "[redacted]"
        assert payload.right_entity_id == "e-other"

    def test_it_is_idempotent(self, handler_fn, reviews_table):
        """Which is what lets the erasure worker's step checkpointing re-run this step
        after a partial failure without special-casing it."""
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table)
        first = json.loads(handler(_redact_event(), ctx)["body"])["data"]
        second = json.loads(handler(_redact_event(), ctx)["body"])["data"]
        assert first["reviewsRedacted"] == 1
        assert second["reviewsRedacted"] == 0

    def test_a_user_principal_is_refused(self, handler_fn, reviews_table):
        """A human has no reason to call this, and the blast radius is every review on
        an asset. The edge capability is service-scoped; this is the second lock."""
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table)
        resp = handler(_redact_event(service=False), ctx)
        assert resp["statusCode"] == 403

    @pytest.mark.parametrize("missing", ["assetId", "entityId", "erasureId"])
    def test_every_field_is_required(self, handler_fn, reviews_table, missing):
        """erasureId in particular: a redaction is a step of a specific erasure, and the
        id is what makes it attributable to a request somebody made."""
        handler, ctx, _ = handler_fn
        body = {"assetId": "a1", "entityId": "e-erased", "erasureId": "er-1"}
        body.pop(missing)
        resp = handler(_event("POST", "/reviews/identity/redact", body=body, service=True), ctx)
        assert resp["statusCode"] in (400, 422)

    def test_no_reviews_for_the_asset_is_a_success_with_zero(self, handler_fn, reviews_table):
        """The erasure worker enumerates assets from the rollup ledger; an asset with no
        identity reviews is normal, not an error."""
        handler, ctx, _ = handler_fn
        resp = handler(_redact_event(asset_id="a-unknown"), ctx)
        assert resp["statusCode"] == 200
        assert json.loads(resp["body"])["data"]["reviewsRedacted"] == 0


# ---------------------------------------------------------------------------
# POST /reviews/{id}/decision on an identity review
# ---------------------------------------------------------------------------


class TestIdentityDecisionRoute:
    def _name_decision(self, **overrides):
        body = {
            "decision": "approve",
            "identityDecision": {
                "kind": "name",
                "target": {"entityId": "e-1"},
                "decidedBy": {"id": "reviewer-1"},
            },
        }
        body.update(overrides)
        return body

    def test_an_identity_review_requires_an_identity_decision(self, handler_fn, reviews_table):
        """Identity reviews do not resolve through the generic approve/reject
        vocabulary."""
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table)
        resp = handler(_decision_event("rev_id_1", {"decision": "approve"}), ctx)
        assert resp["statusCode"] == 422
        assert "identityDecision" in resp["body"]

    def test_a_valid_name_decision_finalizes(self, handler_fn, reviews_table):
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table)
        resp = handler(_decision_event("rev_id_1", self._name_decision()), ctx)
        assert resp["statusCode"] == 201
        data = json.loads(resp["body"])["data"]
        assert data["finalized"] is True
        assert data["identityDecision"]["kind"] == "name"

    def test_the_full_typed_decision_rides_the_callback(self, handler_fn, reviews_table):
        """The pipeline's post-review step re-derives nothing: `name` resolves the
        identity through the governed routes with the decision as its sole input."""
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, workflow=True)
        handler(_decision_event("rev_id_1", self._name_decision()), ctx)
        assert calls["success"], "no callback was sent"
        _review_id, payload = calls["success"][-1]
        assert payload["purpose"] == "identity.naming"
        assert payload["identityDecision"]["kind"] == "name"
        assert payload["identityDecision"]["target"]["entity_id"] == "e-1"

    def test_the_callback_names_the_review_it_answers(self, handler_fn, reviews_table):
        """A fanned-out review resumes ONE Map iteration, and the iteration's result
        is paired back to its chunk by position. `reviewId` is what makes that
        pairing checkable instead of assumed — without it a mis-paired callback
        would attach one reviewer's name to a different person's face, silently."""
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, workflow=True)
        handler(_decision_event("rev_id_1", self._name_decision()), ctx)
        _review_id, payload = calls["success"][-1]
        assert payload["reviewId"] == "rev_id_1"

    def test_the_identity_capability_is_required(self, handler_fn, reviews_table):
        """A reviewer may legitimately hold reviews:decide for ordinary approvals without
        gaining the authority to put a person's name onto content."""
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table)
        resp = handler(
            _decision_event(
                "rev_id_1",
                self._name_decision(),
                claims={"custom:permissions": "reviews:decide"},
            ),
            ctx,
        )
        assert resp["statusCode"] == 403

    def test_the_capability_check_runs_before_the_idempotency_lookup(
        self, handler_fn, reviews_table
    ):
        """Authz-first ordering. A cached response must never leak to a caller who lacks the
        authority — so an under-privileged replay is 403, not the cached body."""
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table)
        first = handler(_decision_event("rev_id_1", self._name_decision(), idem="k1"), ctx)
        assert first["statusCode"] == 201
        replay = handler(
            _decision_event(
                "rev_id_1",
                self._name_decision(),
                idem="k1",
                claims={"custom:permissions": "reviews:decide"},
            ),
            ctx,
        )
        assert replay["statusCode"] == 403

    def test_a_generic_review_refuses_an_identity_decision(self, handler_fn, reviews_table):
        """It would be recorded and never acted on."""
        handler, ctx, _ = handler_fn
        _seed_generic_review(reviews_table)
        resp = handler(_decision_event("rev_gen_1", self._name_decision()), ctx)
        assert resp["statusCode"] == 422

    def test_a_merge_kind_is_refused_on_a_merge_review_without_a_target(
        self, handler_fn, reviews_table
    ):
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table, review_id="rev_merge_2", purpose="identity.merge")
        resp = handler(
            _decision_event(
                "rev_merge_2",
                {"decision": "approve", "identityDecision": {"kind": "merge_into"}},
            ),
            ctx,
        )
        assert resp["statusCode"] == 422

    def test_a_name_kind_is_refused_on_a_merge_review(self, handler_fn, reviews_table):
        """The kinds valid on a merge review are merge_into, reject_not_person and
        defer — naming one side of a comparison is not a merge outcome."""
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table, review_id="rev_merge_3", purpose="identity.merge")
        resp = handler(_decision_event("rev_merge_3", self._name_decision()), ctx)
        assert resp["statusCode"] == 422
        assert "not valid on a" in resp["body"]

    def test_a_deferral_does_not_finalize_and_sends_no_callback(self, handler_fn, reviews_table):
        """A paused pipeline stays paused: the reviewer has not said who this is, and
        resuming with "deferred" would force every post-review step to handle a fourth
        outcome meaning "ask again later"."""
        handler, ctx, calls = handler_fn
        repo = _seed_identity_review(reviews_table, workflow=True)
        resp = handler(
            _decision_event(
                "rev_id_1",
                {
                    "decision": "request_changes",
                    "identityDecision": {
                        "kind": "defer",
                        "defer": {
                            "reason": "need the producer's confirmation",
                            "revisitAfter": FUTURE_REVISIT,
                        },
                    },
                },
            ),
            ctx,
        )
        assert resp["statusCode"] == 201
        data = json.loads(resp["body"])["data"]
        assert data["finalized"] is False
        assert data["deferredUntil"] == FUTURE_REVISIT
        assert calls["success"] == []

        review = repo.get_review("rev_id_1")
        assert review.status.value == "pending"
        assert review.identity_deferred_until == FUTURE_REVISIT
        assert review.identity_deferred_by == "reviewer-1"

    def test_REPLAYING_a_deferral_still_sends_no_callback(self, handler_fn, reviews_table):
        """The replay is where this broke.

        A deferral writes an idempotency record like any other request, so a client retry
        lands on the cache-hit branch — which calls `_redrive_callback_if_needed`. That
        re-drive saw `callback_delivered_at` unset and a live `step_token` and resumed the
        workflow the deferral had just declined to resume, handing the post-review step a
        "deferred" outcome it has no branch for. The first deferral was covered; the retry
        of it was not.
        """
        handler, ctx, calls = handler_fn
        repo = _seed_identity_review(reviews_table, workflow=True)
        body = {
            "decision": "request_changes",
            "identityDecision": {
                "kind": "defer",
                "defer": {
                    "reason": "need the producer's confirmation",
                    "revisitAfter": FUTURE_REVISIT,
                },
            },
        }

        first = handler(_decision_event("rev_id_1", body, idem="idem-defer"), ctx)
        assert first["statusCode"] == 201
        assert calls["success"] == []

        replay = handler(_decision_event("rev_id_1", body, idem="idem-defer"), ctx)
        assert replay["statusCode"] == 200, replay["body"]
        assert calls["success"] == [], (
            "replaying a deferral resumed the paused workflow — the re-drive must skip a "
            "review that never reached a decision"
        )
        assert repo.get_review("rev_id_1").status.value == "pending"

    def test_a_replayed_deferral_returns_the_cached_non_final_body(self, handler_fn, reviews_table):
        handler, ctx, _calls = handler_fn
        _seed_identity_review(reviews_table, workflow=True)
        body = {
            "decision": "request_changes",
            "identityDecision": {
                "kind": "defer",
                "defer": {"reason": "later", "revisitAfter": FUTURE_REVISIT},
            },
        }
        handler(_decision_event("rev_id_1", body, idem="idem-defer-2"), ctx)
        replay = handler(_decision_event("rev_id_1", body, idem="idem-defer-2"), ctx)
        data = json.loads(replay["body"])["data"]
        assert data["finalized"] is False
        assert data["deferredUntil"] == FUTURE_REVISIT

    def test_a_rejection_may_carry_a_keep_distinct_constraint(self, handler_fn, reviews_table):
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table)
        resp = handler(
            _decision_event(
                "rev_id_1",
                {
                    "decision": "reject",
                    "identityDecision": {
                        "kind": "reject_not_person",
                        "negativeConstraint": {"entityA": "e-1", "entityB": "e-2"},
                    },
                },
            ),
            ctx,
        )
        assert resp["statusCode"] == 201
        constraint = json.loads(resp["body"])["data"]["identityDecision"]["negative_constraint"]
        # Scoped and expiring by default — a permanent suppression would silently block
        # future CORRECT matches after an appearance change.
        assert constraint["scope"] == "tenant"
        assert constraint["expires_at"]
        # And it is actually WRITTEN, not merely echoed. A decision that reports success
        # while suppressing nothing is the failure this route exists to prevent.
        assert [(c["entity_a"], c["entity_b"]) for c in calls["constraints"]] == [("e-1", "e-2")]
        assert calls["constraints"][0]["review_id"] == "rev_id_1"

    def test_a_merge_rejection_derives_the_pair_from_the_review(self, handler_fn, reviews_table):
        """ "Keep these distinct" names the two identities on screen — nobody retypes them."""
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, purpose="identity.merge")
        resp = handler(
            _decision_event(
                "rev_id_1",
                {"decision": "reject", "identityDecision": {"kind": "reject_not_person"}},
            ),
            ctx,
        )
        assert resp["statusCode"] == 201
        assert [(c["entity_a"], c["entity_b"]) for c in calls["constraints"]] == [
            ("e-erased", "e-other")
        ]
        # Derived, so the policy defaults apply — this service does not hold a second
        # copy of the scope/expiry rule.
        assert calls["constraints"][0]["scope"] is None
        assert calls["constraints"][0]["expires_at"] is None

    def test_a_naming_rejection_suppresses_nothing(self, handler_fn, reviews_table):
        """ "This is not a person" is a poster or a reflection — there is no second party."""
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, purpose="identity.naming")
        resp = handler(
            _decision_event(
                "rev_id_1",
                {"decision": "reject", "identityDecision": {"kind": "reject_not_person"}},
            ),
            ctx,
        )
        assert resp["statusCode"] == 201
        # Inventing a pair here would suppress a match nobody proposed.
        assert calls["constraints"] == []

    def test_naming_and_merging_suppress_nothing(self, handler_fn, reviews_table):
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table)
        resp = handler(
            _decision_event(
                "rev_id_1",
                {
                    "decision": "approve",
                    "identityDecision": {"kind": "name", "target": {"entityId": "e-9"}},
                },
            ),
            ctx,
        )
        assert resp["statusCode"] == 201
        assert calls["constraints"] == []

    def _merge_into(self, survivor: str) -> dict:
        return {
            "decision": "approve",
            "identityDecision": {"kind": "merge_into", "mergeTargetEntityId": survivor},
        }

    def test_a_merge_no_pipeline_waits_on_is_applied_by_this_service(
        self, handler_fn, reviews_table
    ):
        """The resolver opens merge reviews with no workflow. Before,
        a reviewer's "same person" on one of them changed nothing."""
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, purpose="identity.merge", workflow=False)
        resp = handler(_decision_event("rev_id_1", self._merge_into("e-other")), ctx)
        assert resp["statusCode"] == 201, resp["body"]
        assert [(c["loser_entity_id"], c["survivor_entity_id"]) for c in calls["merges"]] == [
            ("e-erased", "e-other")
        ]
        assert calls["merges"][0]["review_id"] == "rev_id_1"

    def test_a_merge_a_pipeline_waits_on_is_left_to_the_pipeline(self, handler_fn, reviews_table):
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, purpose="identity.merge", workflow=True)
        resp = handler(_decision_event("rev_id_1", self._merge_into("e-other")), ctx)
        assert resp["statusCode"] == 201
        assert calls["merges"] == []

    def test_a_merge_target_outside_the_pair_is_refused(self, handler_fn, reviews_table):
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, purpose="identity.merge", workflow=False)
        resp = handler(_decision_event("rev_id_1", self._merge_into("e-stranger")), ctx)
        assert resp["statusCode"] == 422
        assert calls["merges"] == []

    def test_a_failed_merge_fails_the_decision(self, handler_fn, reviews_table, monkeypatch):
        from infra import entities_client

        handler, ctx, _calls = handler_fn
        _seed_identity_review(reviews_table, purpose="identity.merge", workflow=False)

        def _boom(**_kwargs):
            raise entities_client.EntityCallError("503 from entities")

        monkeypatch.setattr(entities_client, "merge_identity", _boom)
        resp = handler(_decision_event("rev_id_1", self._merge_into("e-other")), ctx)
        assert resp["statusCode"] == 503

    def test_a_failed_constraint_write_fails_the_decision(
        self, handler_fn, reviews_table, monkeypatch
    ):
        """The reviewer must not be told "recorded" when nothing was suppressed."""
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table, purpose="identity.merge")

        from infra import entities_client

        def _boom(**kwargs):
            raise entities_client.EntityCallError("entity service unreachable")

        monkeypatch.setattr(entities_client, "record_negative_constraint", _boom)

        resp = handler(
            _decision_event(
                "rev_id_1",
                {"decision": "reject", "identityDecision": {"kind": "reject_not_person"}},
            ),
            ctx,
        )
        # A 5xx the reviewer can retry — the route is idempotency-keyed, so the retry
        # converges rather than double-recording.
        assert resp["statusCode"] >= 500
        # And the review is NOT finalized, so the decision is genuinely retryable.
        assert _repo(reviews_table).get_review("rev_id_1").status.value == "pending"

    def test_an_under_specified_decision_is_a_400_not_a_downstream_surprise(
        self, handler_fn, reviews_table
    ):
        handler, ctx, _ = handler_fn
        _seed_identity_review(reviews_table)
        resp = handler(
            _decision_event(
                "rev_id_1", {"decision": "approve", "identityDecision": {"kind": "name"}}
            ),
            ctx,
        )
        assert resp["statusCode"] == 422


# ---------------------------------------------------------------------------
# POST /reviews with a typed payload
# ---------------------------------------------------------------------------


class TestIdentityReviewCreation:
    def _create_body(self, **overrides):
        body = {
            "title": "Who is this?",
            "typeId": "identity",
            "assets": [{"assetId": "a1"}],
            "assignees": ["reviewer-1"],
            "purpose": "identity.naming",
            "identityNaming": {
                "candidateRef": {"runId": "nr-1", "clusterId": "cl-0000"},
                "assetId": "a1",
                "subjectOccurrences": [
                    {"trackId": "t1", "timeStartMs": 0, "timeEndMs": 4000, "cropKeys": ["k"]}
                ],
                "rankedMatches": [
                    {"entityId": "e-1", "similarity": 91.4, "faceModelVersion": "7.0"}
                ],
            },
        }
        body.update(overrides)
        return body

    def _create_event(self, body):
        return _event(
            "POST",
            "/reviews",
            body=body,
            # Identity reviews are opened by pipelines or by people who may edit entities.
            claims={"custom:permissions": "reviews:create,reviews:read,entities:update"},
        )

    def test_a_naming_review_is_created_with_its_payload(self, handler_fn, reviews_table):
        handler, ctx, _ = handler_fn
        _repo(reviews_table).put_review_type(
            __import__("domain.models", fromlist=["ReviewType"]).ReviewType(
                type_id="identity", tenant_id="tenant-A", name="Identity"
            )
        )
        resp = handler(self._create_event(self._create_body()), ctx)
        assert resp["statusCode"] == 201, resp["body"]
        review_id = json.loads(resp["body"])["data"]["reviewId"]
        review = _repo(reviews_table).get_review(review_id)
        assert review.purpose.value == "identity.naming"
        assert review.identity_naming.candidate_ref.cluster_id == "cl-0000"
        assert review.identity_naming.ranked_matches[0].face_model_version == "7.0"

    def test_a_merge_review_gets_comparison_mode_without_being_asked(
        self, handler_fn, reviews_table
    ):
        """It is the first real consumer of the reserved mode, so it supplies the mode
        rather than leaving the caller to remember."""
        handler, ctx, _ = handler_fn
        _repo(reviews_table).put_review_type(
            __import__("domain.models", fromlist=["ReviewType"]).ReviewType(
                type_id="identity", tenant_id="tenant-A", name="Identity"
            )
        )
        body = self._create_body(
            purpose="identity.merge",
            identityNaming=None,
            identityMerge={"leftEntityId": "e-1", "rightEntityId": "e-2"},
        )
        body.pop("identityNaming")
        resp = handler(self._create_event(body), ctx)
        assert resp["statusCode"] == 201, resp["body"]
        review_id = json.loads(resp["body"])["data"]["reviewId"]
        review = _repo(reviews_table).get_review(review_id)
        assert review.mode.value == "comparison"
        assert review.identity_merge.left_entity_id == "e-1"

    def test_a_generic_review_still_needs_no_purpose(self, handler_fn, reviews_table):
        handler, ctx, _ = handler_fn
        _repo(reviews_table).put_review_type(
            __import__("domain.models", fromlist=["ReviewType"]).ReviewType(
                type_id="general", tenant_id="tenant-A", name="General"
            )
        )
        body = {
            "title": "t",
            "typeId": "general",
            "assets": [{"assetId": "a1"}],
            "assignees": ["reviewer-1"],
        }
        resp = handler(self._create_event(body), ctx)
        assert resp["statusCode"] == 201, resp["body"]
        review_id = json.loads(resp["body"])["data"]["reviewId"]
        assert _repo(reviews_table).get_review(review_id).purpose.value == "generic"


class TestTheRedriveCarriesTheTypedDecision:
    """A re-driven callback must be indistinguishable from the primary one.

    ``_finalize`` sends ``purpose`` + ``identityDecision``; the F3/B2 re-drive rebuilt the
    payload from the stored decision and sent neither. So a re-drive resumed an identity
    review with a decision that said nothing about who the person is — and the pipeline's
    post-review step acts on that payload and nothing else, which is precisely the
    decision/effect drift the typed callback exists to prevent.

    This is not a rare path. It is the path taken whenever the FIRST callback fails: for
    example, when the Review Service role lacks ``states:SendTaskSuccess``, decisions commit
    with the callback undelivered and the re-drive is the only route back.

    The decision record now stores the outcome, so the re-drive rebuilds it rather than
    re-deriving it — a human's conclusion is not something to recompute.
    """

    @staticmethod
    def _name_decision() -> dict:
        return {
            "decision": "approve",
            "identityDecision": {
                "kind": "name",
                "target": {"entityId": "e-1"},
            },
        }

    def test_the_redrive_sends_the_identity_decision(self, handler_fn, reviews_table):
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, workflow=True)
        handler(_decision_event("rev_id_1", self._name_decision(), idem="idk"), ctx)
        calls["success"].clear()
        # Replay: callback_delivered_at is still unset (the fake never stamps), so the
        # cache hit re-drives — the same shape as recovering from a failed first send.
        resp = handler(_decision_event("rev_id_1", self._name_decision(), idem="idk"), ctx)
        assert resp["statusCode"] in (200, 201)
        assert calls["success"], "callback was not re-driven on cache hit"
        _review_id, payload = calls["success"][-1]
        assert payload["identityDecision"]["kind"] == "name"

    def test_the_redrive_sends_the_purpose(self, handler_fn, reviews_table):
        """The resume step branches on it: an identity payload under a generic purpose is a
        payload it will not look at."""
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, workflow=True)
        handler(_decision_event("rev_id_1", self._name_decision(), idem="idk"), ctx)
        calls["success"].clear()
        handler(_decision_event("rev_id_1", self._name_decision(), idem="idk"), ctx)
        _review_id, payload = calls["success"][-1]
        assert payload["purpose"] == "identity.naming"

    def test_the_redriven_payload_matches_the_primary_one(self, handler_fn, reviews_table):
        """The docstring's promise, asserted: "mirror the primary-path payload exactly"."""
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, workflow=True)
        handler(_decision_event("rev_id_1", self._name_decision(), idem="idk"), ctx)
        _review_id, primary = calls["success"][-1]
        calls["success"].clear()
        handler(_decision_event("rev_id_1", self._name_decision(), idem="idk"), ctx)
        _review_id, redriven = calls["success"][-1]
        assert redriven["decision"] == primary["decision"]
        assert redriven["purpose"] == primary["purpose"]
        assert redriven["identityDecision"] == primary["identityDecision"]

    def test_the_target_survives_the_round_trip(self, handler_fn, reviews_table):
        """`target` is who the person IS. A re-drive that lost it would resume the workflow
        with `kind=name` and nobody named."""
        handler, ctx, calls = handler_fn
        _seed_identity_review(reviews_table, workflow=True)
        handler(_decision_event("rev_id_1", self._name_decision(), idem="idk"), ctx)
        calls["success"].clear()
        handler(_decision_event("rev_id_1", self._name_decision(), idem="idk"), ctx)
        _review_id, payload = calls["success"][-1]
        assert payload["identityDecision"]["target"]["entity_id"] == "e-1"

    def test_a_generic_review_redrive_carries_no_identity_fields(self, handler_fn, reviews_table):
        """Absence is meaningful: an identity payload on a generic review would send the
        resume step down a branch that does not apply to it."""
        handler, ctx, calls = handler_fn
        _seed_identity_review(
            reviews_table, review_id="rev_generic_1", purpose="generic", workflow=True
        )
        handler(_decision_event("rev_generic_1", {"decision": "approve"}, idem="gk"), ctx)
        calls["success"].clear()
        handler(_decision_event("rev_generic_1", {"decision": "approve"}, idem="gk"), ctx)
        assert calls["success"]
        _review_id, payload = calls["success"][-1]
        assert "identityDecision" not in payload
        assert "purpose" not in payload
