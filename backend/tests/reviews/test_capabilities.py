"""Viewer capabilities mirror the routes' authorization (domain/capabilities.py).

Each case pins one refusal reason the workspace shows on a disabled control. The order
matters: the reason shown is the first rule that blocks, the same order the decision
route raises in.
"""

from __future__ import annotations

import pytest
from domain.access import AssetOwnerFacts
from domain.capabilities import (
    ASSET_OWNER,
    IDENTITY_PERMISSION,
    NO_PERMISSION,
    NOT_ASSIGNED,
    REQUESTER,
    REVIEW_CLOSED,
    SERVICE_PRINCIPAL,
    annotate_capability,
    claim_capability,
    decide_capability,
    reassign_capability,
    release_capability,
    skip_capability,
    viewer_capabilities,
)
from domain.models import Review, ReviewStatus


class _Ctx:
    def __init__(
        self,
        user_id="assignee-1",
        teams=None,
        perms=("reviews:read", "reviews:decide"),
        service=False,
    ):
        self.user_id = user_id
        self.teams = list(teams or [])
        self._perms = set(perms)
        self.is_service = service

    def has_permission(self, permission: str) -> bool:
        return permission in self._perms


def _review(**kw) -> Review:
    base = {
        "review_id": "r1",
        "tenant_id": "t1",
        "title": "x",
        "type_id": "general",
        "queue_id": "general",
        "assignees": ["assignee-1"],
        "created_by": "creator-1",
    }
    base.update(kw)
    return Review(**base)


def test_assignee_may_decide_skip_and_reassign():
    ctx = _Ctx(perms=("reviews:read", "reviews:decide", "reviews:assign"))
    caps = viewer_capabilities(ctx, _review(), owner_facts=None)
    assert caps == {
        "decide": {"allowed": True, "reason": None},
        "annotate": {"allowed": True, "reason": None},
        "skip": {"allowed": True, "reason": None},
        "reassign": {"allowed": True, "reason": None},
        # A producer-assigned review: nothing to claim, and no claim to release.
        "claim": {"allowed": False, "reason": "not_member"},
        "release": {"allowed": False, "reason": "not_assigned"},
    }


@pytest.mark.parametrize(
    ("ctx", "review", "owner", "reason"),
    [
        (_Ctx(), _review(status=ReviewStatus.APPROVED), None, REVIEW_CLOSED),
        (_Ctx(service=True), _review(), None, SERVICE_PRINCIPAL),
        (_Ctx(perms=("reviews:read",)), _review(), None, NO_PERMISSION),
        (_Ctx(), _review(), AssetOwnerFacts(assigned_owner="assignee-1"), ASSET_OWNER),
        (_Ctx(user_id="creator-1"), _review(assignees=["creator-1"]), None, REQUESTER),
        (_Ctx(user_id="someone-else"), _review(), None, NOT_ASSIGNED),
    ],
)
def test_decide_reasons(ctx, review, owner, reason):
    cap = decide_capability(ctx, review, owner_facts=owner)
    assert (cap.allowed, cap.reason) == (False, reason)


def test_a_review_admin_who_requested_may_still_decide():
    ctx = _Ctx(user_id="creator-1", perms=("reviews:admin",))
    assert decide_capability(ctx, _review(), owner_facts=None).allowed


NOW = "2026-07-21T00:00:00Z"


def test_a_claimant_may_decide_skip_and_release():
    review = _review(assignees=["u9"], claim_user_id="u9", claim_expires_at="2999-01-01T00:00:00Z")
    ctx = _Ctx(user_id="u9", teams=["team-a"])
    assert decide_capability(ctx, review, owner_facts=None, now_iso=NOW).allowed
    assert skip_capability(ctx, review).allowed
    assert release_capability(ctx, review, now_iso=NOW).allowed


def test_another_member_sees_the_claim_as_taken():
    review = _review(assignees=["u9"], claim_user_id="u9", claim_expires_at="2999-01-01T00:00:00Z")
    ctx = _Ctx(user_id="u8", teams=["team-a"])
    cap = decide_capability(ctx, review, owner_facts=None, now_iso=NOW)
    assert (cap.allowed, cap.reason) == (False, "claimed_by_other")
    take = claim_capability(ctx, review, owner_facts=None, queue_member=True, now_iso=NOW)
    assert (take.allowed, take.reason) == (False, "claimed_by_other")


@pytest.mark.parametrize(
    ("review_kw", "member", "reason"),
    [
        ({"assignees": []}, True, None),
        ({"assignees": []}, False, "not_member"),
        ({"assignees": ["u5"]}, True, "assigned"),
        ({"assignees": [], "status": ReviewStatus.APPROVED}, True, "review_closed"),
        ({"assignees": [], "created_by": "u9"}, True, "requester"),
    ],
)
def test_claim_reasons(review_kw, member, reason):
    review = _review(**review_kw)
    cap = claim_capability(
        _Ctx(user_id="u9"), review, owner_facts=None, queue_member=member, now_iso=NOW
    )
    assert (cap.allowed, cap.reason) == (reason is None, reason)


def test_a_lapsed_claim_cannot_be_released_but_can_be_taken():
    review = _review(assignees=["u5"], claim_user_id="u5", claim_expires_at="2026-07-20T00:00:00Z")
    assert not release_capability(_Ctx(user_id="u5"), review, now_iso=NOW).allowed
    cap = claim_capability(
        _Ctx(user_id="u9"), review, owner_facts=None, queue_member=True, now_iso=NOW
    )
    assert cap.allowed


def test_identity_review_needs_the_identity_permission():
    from domain.identity import CandidateRef, IdentityNamingPayload

    review = _review(
        purpose="identity.naming",
        identity_naming=IdentityNamingPayload(
            candidate_ref=CandidateRef(run_id="nr-1", cluster_id="c1"), asset_id="a1"
        ),
    )
    cap = decide_capability(_Ctx(), review, owner_facts=None)
    assert (cap.allowed, cap.reason) == (False, IDENTITY_PERMISSION)


def test_skip_is_for_current_assignees_only():
    cap = skip_capability(_Ctx(user_id="creator-1"), _review())
    assert (cap.allowed, cap.reason) == (False, NOT_ASSIGNED)


def test_reassign_needs_the_assign_permission_and_a_stake():
    assert reassign_capability(_Ctx(), _review()).reason == NO_PERMISSION
    outsider = _Ctx(user_id="stranger", perms=("reviews:assign",))
    assert reassign_capability(outsider, _review()).reason == NOT_ASSIGNED
    creator = _Ctx(user_id="creator-1", perms=("reviews:assign",))
    assert reassign_capability(creator, _review()).allowed


def test_annotate_follows_the_annotation_route_rules():
    assert annotate_capability(_Ctx(), _review(), owner_facts=None).allowed
    # The requester is not an assignee here, so may not annotate (but may comment).
    cap = annotate_capability(_Ctx(user_id="creator-1"), _review(), owner_facts=None)
    assert (cap.allowed, cap.reason) == (False, NOT_ASSIGNED)
    owner = AssetOwnerFacts(uploader="assignee-1")
    assert annotate_capability(_Ctx(), _review(), owner_facts=owner).reason == ASSET_OWNER
    closed = _review(status=ReviewStatus.REJECTED)
    assert annotate_capability(_Ctx(), closed, owner_facts=None).reason == REVIEW_CLOSED
