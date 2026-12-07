"""Object-level access predicate — the single point of truth.

Pure functions over ``RequestContext`` + ``Review``. The context arrives with
permissions and teams **already resolved** — this module never touches
AWS or a permission resolver, it only *evaluates* against pre-resolved facts.

Participation rule: a *participant* is an assignee, a
member of the review's queue, the creator, or a mentioned user; ``reviews:admin`` sees
all. Queue membership arrives pre-resolved (``queue_member``), like the owner facts: the
route reads the member rows and the caller's teams, the domain only evaluates.

- ``can_read``     — any participant (+ owner retains read).
- ``can_comment``  — any participant (mentioned users may reply in threads).
- ``can_annotate`` — an *acting assignee* only (assignee with ``reviews:decide``,
  holding a live claim when the review is claimed).
- ``can_decide``   — an *acting assignee* only, and never the asset owner
  (self-review prevention).

Self-review prevention resolves the effective asset owner in order
assigned_owner → uploader → folder_owner, taking pre-fetched owner
facts — the adapter passes the facts in, the domain does no lookups.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from domain.models import Queue, QueueMember, QueueMemberKind, Review

# Permission actions.
PERM_DECIDE = "reviews:decide"
PERM_READ = "reviews:read"
PERM_ADMIN = "reviews:admin"


class _Ctx(Protocol):
    """The subset of ``RequestContext`` the predicate reads (pre-resolved)."""

    user_id: str
    teams: list[str]

    def has_permission(self, permission: str) -> bool: ...


@dataclass(frozen=True)
class AssetOwnerFacts:
    """Pre-fetched asset-owner facts for self-review resolution.

    The adapter resolves these from the Assets service; the domain only reads
    them. ``effective_owner`` follows the resolution order
    assigned_owner → uploader → folder_owner.
    """

    assigned_owner: str | None = None
    uploader: str | None = None
    folder_owner: str | None = None

    @property
    def effective_owner(self) -> str | None:
        """The single owner excluded from acting (resolution order)."""
        return self.assigned_owner or self.uploader or self.folder_owner


def is_admin(ctx: _Ctx) -> bool:
    """Whether the caller holds ``reviews:admin`` (sees/acts on all reviews)."""
    return ctx.has_permission(PERM_ADMIN)


def _is_direct_assignee(ctx: _Ctx, review: Review) -> bool:
    return ctx.user_id in review.assignees


def is_queue_member(ctx: _Ctx, members: list[QueueMember]) -> bool:
    """Whether a user row names the caller, or a team row names one of their teams.

    Teams come from the ``custom:teams`` token claim, so a team roster
    change applies when the caller's token refreshes.
    """
    teams = set(ctx.teams or [])
    return any(
        (m.kind == QueueMemberKind.USER and m.member_id == ctx.user_id)
        or (m.kind == QueueMemberKind.TEAM and m.member_id in teams)
        for m in members
    )


def holds_live_claim_or_unclaimed(ctx: _Ctx, review: Review, now_iso: str | None) -> bool:
    """A claimed review is acted on only by its claimant, and only while the claim lives."""
    if not review.claim_user_id:
        return True
    if review.claim_user_id != ctx.user_id:
        return False
    return now_iso is None or review.claim_is_live(now_iso)


def is_acting_assignee(ctx: _Ctx, review: Review, *, now_iso: str | None = None) -> bool:
    """An *acting assignee* may annotate/decide.

    An assignee holding ``reviews:decide``; for a claimed review, its claimant while the
    claim is live. ``reviews:admin`` also acts (decide authority over all reviews).
    Queue members are not acting assignees: they claim first.
    """
    if is_admin(ctx):
        return True
    if not ctx.has_permission(PERM_DECIDE):
        return False
    return _is_direct_assignee(ctx, review) and holds_live_claim_or_unclaimed(ctx, review, now_iso)


def is_creator(ctx: _Ctx, review: Review) -> bool:
    """Whether the caller created this review.

    For workflow/agent/system reviews the ``created_by`` is a service principal,
    never a human user, so this is naturally false for those.
    """
    return bool(review.created_by) and review.created_by == ctx.user_id


def is_mentioned(ctx: _Ctx, review: Review) -> bool:
    """Whether the caller is a mentioned user (mention grant)."""
    return ctx.user_id in review.mentioned_users


def is_participant(ctx: _Ctx, review: Review, *, queue_member: bool = False) -> bool:
    """The participation rule: assignee, queue member, creator, or mentioned.

    ``reviews:admin`` short-circuits to True (sees all).
    """
    if is_admin(ctx):
        return True
    return (
        queue_member
        or _is_direct_assignee(ctx, review)
        or is_creator(ctx, review)
        or is_mentioned(ctx, review)
    )


def can_read(
    ctx: _Ctx,
    review: Review,
    *,
    owner_facts: AssetOwnerFacts | None = None,
    queue_member: bool = False,
) -> bool:
    """Any participant may read; the asset owner retains read too."""
    if is_participant(ctx, review, queue_member=queue_member):
        return True
    if owner_facts is not None and owner_facts.effective_owner == ctx.user_id:
        # Owner retains read access with reviews:read.
        return ctx.has_permission(PERM_READ)
    return False


def can_comment(ctx: _Ctx, review: Review, *, queue_member: bool = False) -> bool:
    """Comment endpoints require participant + ``reviews:read`` (PRD).

    Admins short-circuit via ``is_participant``; everyone else needs the read
    permission on top of participation.
    """
    if is_admin(ctx):
        return True
    return is_participant(ctx, review, queue_member=queue_member) and ctx.has_permission(PERM_READ)


def can_annotate(
    ctx: _Ctx,
    review: Review,
    *,
    owner_facts: AssetOwnerFacts | None = None,
    now_iso: str | None = None,
) -> bool:
    """Annotation authoring requires being an acting assignee (PRD).

    The asset owner is blocked from acting even as a team member.
    """
    if _is_owner_blocked(ctx, owner_facts):
        return False
    return is_acting_assignee(ctx, review, now_iso=now_iso)


def can_decide(
    ctx: _Ctx,
    review: Review,
    *,
    owner_facts: AssetOwnerFacts | None = None,
    now_iso: str | None = None,
) -> bool:
    """Decision submission requires being an acting assignee and not the owner.

    Self-review prevention: the effective asset owner can never
    decide, even as a team member or admin acting inside the team.

    Separation of duties: the review's creator cannot decide their own request
    either, unless they hold ``reviews:admin``.
    """
    if _is_owner_blocked(ctx, owner_facts):
        return False
    if is_creator(ctx, review) and not is_admin(ctx):
        return False
    return is_acting_assignee(ctx, review, now_iso=now_iso)


def can_take(
    ctx: _Ctx,
    review: Review,
    *,
    queue_member: bool,
    owner_facts: AssetOwnerFacts | None = None,
    now_iso: str,
) -> bool:
    """Whether the caller may claim this review from its queue.

    A member (or admin) with ``reviews:decide``, who is neither its creator nor the asset
    owner, and the review is unassigned or held by a lapsed claim (or already theirs).
    """
    if not (queue_member or is_admin(ctx)) or not ctx.has_permission(PERM_DECIDE):
        return False
    if _is_owner_blocked(ctx, owner_facts) or (is_creator(ctx, review) and not is_admin(ctx)):
        return False
    if review.claim_user_id:
        return review.claim_user_id == ctx.user_id or not review.claim_is_live(now_iso)
    return review.is_unassigned


def can_see_queue(ctx: _Ctx, queue: Queue, members: list[QueueMember]) -> bool:
    """Members and admins see a queue and its reviews."""
    del queue  # the queue itself carries no visibility; kept for call-site clarity
    return is_admin(ctx) or is_queue_member(ctx, members)


def _is_owner_blocked(ctx: _Ctx, owner_facts: AssetOwnerFacts | None) -> bool:
    """Whether the caller is the effective asset owner (blocked from acting)."""
    if owner_facts is None:
        return False
    return owner_facts.effective_owner is not None and owner_facts.effective_owner == ctx.user_id
