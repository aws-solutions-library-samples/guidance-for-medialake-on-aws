"""Access-predicate tests — the participation-rule matrix."""

from __future__ import annotations

import pytest
from domain import access
from domain.access import (
    AssetOwnerFacts,
    can_annotate,
    can_comment,
    can_decide,
    can_read,
    is_acting_assignee,
    is_participant,
)
from domain.models import Queue, QueueMember, QueueMemberKind, Review


class _Ctx:
    def __init__(self, user_id="u1", teams=None, perms=None):
        self.user_id = user_id
        self.teams = teams or []
        self._perms = set(perms or [])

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


# --- participation matrix ----------------------------------------------------


def test_direct_assignee_is_participant_and_can_act():
    review = _review()
    ctx = _Ctx(user_id="assignee-1", perms=["reviews:read", "reviews:decide"])
    assert is_participant(ctx, review)
    assert can_read(ctx, review)
    assert can_comment(ctx, review)
    assert can_annotate(ctx, review)
    assert can_decide(ctx, review)


LIVE = "2999-01-01T00:00:00Z"
NOW = "2026-07-21T00:00:00Z"
PAST = "2026-07-20T00:00:00Z"


def _members(*pairs):
    return [
        QueueMember(queue_id="general", tenant_id="t1", member_id=i, kind=QueueMemberKind(k))
        for k, i in pairs
    ]


def test_a_queue_member_is_a_participant_through_a_team_or_by_name():
    review = _review(assignees=[])
    by_team = _Ctx(user_id="u9", teams=["team-a"], perms=["reviews:read"])
    by_name = _Ctx(user_id="u7", perms=["reviews:read"])
    members = _members(("team", "team-a"), ("user", "u7"))
    assert access.is_queue_member(by_team, members)
    assert access.is_queue_member(by_name, members)
    assert can_read(by_team, review, queue_member=True)
    assert can_comment(by_name, review, queue_member=True)


def test_a_queue_member_acts_only_after_claiming():
    """Seeing the queue is not being an assignee: members claim first."""
    unclaimed = _review(assignees=[])
    ctx = _Ctx(user_id="u9", teams=["team-a"], perms=["reviews:read", "reviews:decide"])
    assert not is_acting_assignee(ctx, unclaimed, now_iso=NOW)
    assert not can_decide(ctx, unclaimed, now_iso=NOW)
    claimed = _review(assignees=["u9"], claim_user_id="u9", claim_expires_at=LIVE)
    assert can_decide(ctx, claimed, now_iso=NOW)
    assert can_annotate(ctx, claimed, now_iso=NOW)


def test_a_lapsed_claim_no_longer_lets_its_holder_act():
    review = _review(assignees=["u9"], claim_user_id="u9", claim_expires_at=PAST)
    ctx = _Ctx(user_id="u9", perms=["reviews:read", "reviews:decide"])
    assert not can_decide(ctx, review, now_iso=NOW)


def test_only_the_claimant_acts_on_a_claimed_review():
    review = _review(assignees=["u9"], claim_user_id="u9", claim_expires_at=LIVE)
    other = _Ctx(user_id="u8", perms=["reviews:read", "reviews:decide"])
    assert not can_decide(other, review, now_iso=NOW)


def test_a_non_member_has_no_access():
    review = _review(assignees=[])
    ctx = _Ctx(user_id="stranger", teams=["team-b"], perms=["reviews:read", "reviews:decide"])
    assert not access.is_queue_member(ctx, _members(("team", "team-a")))
    assert not is_participant(ctx, review)
    assert not can_read(ctx, review)


def test_members_and_admins_see_a_queue_nobody_else_does():
    queue = Queue(queue_id="general", tenant_id="t1", name="General")
    members = _members(("team", "team-a"))
    assert access.can_see_queue(_Ctx(user_id="u9", teams=["team-a"]), queue, members)
    assert access.can_see_queue(_Ctx(user_id="a1", perms=["reviews:admin"]), queue, [])
    assert not access.can_see_queue(_Ctx(user_id="u9", teams=["team-b"]), queue, members)


@pytest.mark.parametrize(
    ("review_kw", "ctx_kw", "member", "expected"),
    [
        ({"assignees": []}, {"perms": ["reviews:decide"]}, True, True),
        ({"assignees": []}, {"perms": ["reviews:decide"]}, False, False),
        ({"assignees": []}, {"perms": []}, True, False),
        ({"assignees": [], "created_by": "u1"}, {"perms": ["reviews:decide"]}, True, False),
        ({"assignees": ["u5"]}, {"perms": ["reviews:decide"]}, True, False),
        (
            {"assignees": ["u5"], "claim_user_id": "u5", "claim_expires_at": LIVE},
            {"perms": ["reviews:decide"]},
            True,
            False,
        ),
        (
            {"assignees": ["u5"], "claim_user_id": "u5", "claim_expires_at": PAST},
            {"perms": ["reviews:decide"]},
            True,
            True,
        ),
        (
            {"assignees": ["u1"], "claim_user_id": "u1", "claim_expires_at": LIVE},
            {"perms": ["reviews:decide"]},
            True,
            True,
        ),
    ],
)
def test_can_take(review_kw, ctx_kw, member, expected):
    review = _review(**review_kw)
    ctx = _Ctx(user_id="u1", **ctx_kw)
    assert access.can_take(ctx, review, queue_member=member, now_iso=NOW) is expected


def test_the_asset_owner_cannot_take_a_review():
    review = _review(assignees=[])
    ctx = _Ctx(user_id="owner-1", perms=["reviews:decide"])
    facts = AssetOwnerFacts(assigned_owner="owner-1")
    assert not access.can_take(ctx, review, queue_member=True, owner_facts=facts, now_iso=NOW)


def test_creator_is_participant_can_read_and_comment_but_not_act():
    review = _review()
    ctx = _Ctx(user_id="creator-1", perms=["reviews:read"])
    assert is_participant(ctx, review)
    assert can_read(ctx, review)
    assert can_comment(ctx, review)
    assert not can_annotate(ctx, review)
    assert not can_decide(ctx, review)


def test_mentioned_user_can_read_and_comment_not_act():
    review = _review(mentioned_users=["mentioned-1"])
    ctx = _Ctx(user_id="mentioned-1", perms=["reviews:read"])
    assert is_participant(ctx, review)
    assert can_read(ctx, review)
    assert can_comment(ctx, review)
    assert not can_annotate(ctx, review)
    assert not can_decide(ctx, review)


def test_admin_sees_all_even_without_participation():
    review = _review(assignees=["someone-else"], created_by="other")
    ctx = _Ctx(user_id="admin-1", perms=["reviews:admin"])
    assert is_participant(ctx, review)
    assert can_read(ctx, review)
    assert can_comment(ctx, review)


def test_comment_requires_read_permission_on_top_of_participation():
    review = _review(mentioned_users=["mentioned-1"])
    ctx = _Ctx(user_id="mentioned-1", perms=[])  # participant but no reviews:read
    assert is_participant(ctx, review)
    assert not can_comment(ctx, review)


# --- self-review prevention ----------------------------------------


def test_owner_blocked_from_deciding_even_as_claimant():
    review = _review(assignees=["owner-1"], claim_user_id="owner-1", claim_expires_at=LIVE)
    ctx = _Ctx(user_id="owner-1", teams=["team-a"], perms=["reviews:read", "reviews:decide"])
    facts = AssetOwnerFacts(assigned_owner="owner-1")
    assert not can_decide(ctx, review, owner_facts=facts, now_iso=NOW)
    assert not can_annotate(ctx, review, owner_facts=facts, now_iso=NOW)


def test_owner_retains_read_access():
    review = _review(assignees=["someone-else"], created_by="other")
    ctx = _Ctx(user_id="owner-1", perms=["reviews:read"])
    facts = AssetOwnerFacts(uploader="owner-1")
    assert can_read(ctx, review, owner_facts=facts)


def test_owner_resolution_order_assigned_then_uploader_then_folder():
    facts = AssetOwnerFacts(assigned_owner="a", uploader="u", folder_owner="f")
    assert facts.effective_owner == "a"
    assert AssetOwnerFacts(uploader="u", folder_owner="f").effective_owner == "u"
    assert AssetOwnerFacts(folder_owner="f").effective_owner == "f"
    assert AssetOwnerFacts().effective_owner is None


def test_owner_who_is_admin_still_blocked_from_deciding():
    review = _review(assignees=["owner-1"])
    ctx = _Ctx(user_id="owner-1", perms=["reviews:admin", "reviews:decide"])
    facts = AssetOwnerFacts(assigned_owner="owner-1")
    assert not can_decide(ctx, review, owner_facts=facts)
