"""Viewer capabilities — what the CALLER may do on one review, and why not.

The workspace renders every action for an open review and disables the ones the caller
cannot take, with a reason (UX consistency: the controls never move, the reason explains
the grey). This module answers that question from the SAME predicates the routes enforce,
so the UI and the server cannot disagree about who may act. The routes stay authoritative;
a capability flag never authorizes anything on its own.

Pure: the context arrives with permissions and teams already resolved, and the
asset-owner facts are passed in (no lookups here).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from domain import access
from domain.access import AssetOwnerFacts
from domain.identity import is_identity_purpose
from domain.models import Review
from domain.state_machine import is_terminal

PERM_ASSIGN = "reviews:assign"
PERM_IDENTITY_DECIDE = "reviews.identity:decide"

# Stable reason codes. The UI translates them; keep the set closed.
REVIEW_CLOSED = "review_closed"
SERVICE_PRINCIPAL = "service_principal"
NO_PERMISSION = "no_permission"
ASSET_OWNER = "asset_owner"
REQUESTER = "requester"
NOT_ASSIGNED = "not_assigned"
IDENTITY_PERMISSION = "identity_permission"
CLAIMED_BY_OTHER = "claimed_by_other"
NOT_MEMBER = "not_member"
ASSIGNED = "assigned"


class _Ctx(Protocol):
    user_id: str
    teams: list[str]
    is_service: bool

    def has_permission(self, permission: str) -> bool: ...


@dataclass(frozen=True)
class Capability:
    allowed: bool
    reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {"allowed": self.allowed, "reason": self.reason}


_OK = Capability(True)


def _deny(reason: str) -> Capability:
    return Capability(False, reason)


def decide_capability(
    ctx: _Ctx, review: Review, *, owner_facts: AssetOwnerFacts | None, now_iso: str | None = None
) -> Capability:
    """Mirrors ``POST /reviews/{id}/decision`` (routes/decisions.py), in its order."""
    if is_terminal(review.status):
        return _deny(REVIEW_CLOSED)
    if getattr(ctx, "is_service", False):
        return _deny(SERVICE_PRINCIPAL)
    if not (access.is_admin(ctx) or ctx.has_permission(access.PERM_DECIDE)):
        return _deny(NO_PERMISSION)
    if owner_facts is not None and owner_facts.effective_owner == ctx.user_id:
        return _deny(ASSET_OWNER)
    if access.is_creator(ctx, review) and not access.is_admin(ctx):
        return _deny(REQUESTER)
    if not access.holds_live_claim_or_unclaimed(ctx, review, now_iso) and not access.is_admin(ctx):
        return _deny(CLAIMED_BY_OTHER)
    if not access.can_decide(ctx, review, owner_facts=owner_facts, now_iso=now_iso):
        return _deny(NOT_ASSIGNED)
    if is_identity_purpose(getattr(review, "purpose", "") or "") and not ctx.has_permission(
        PERM_IDENTITY_DECIDE
    ):
        return _deny(IDENTITY_PERMISSION)
    return _OK


def skip_capability(ctx: _Ctx, review: Review) -> Capability:
    """Mirrors ``POST /reviews/{id}/skip``: only a current assignee gives up their row."""
    if is_terminal(review.status):
        return _deny(REVIEW_CLOSED)
    if not ctx.has_permission(access.PERM_DECIDE):
        return _deny(NO_PERMISSION)
    return _OK if ctx.user_id in review.assignees else _deny(NOT_ASSIGNED)


def reassign_capability(ctx: _Ctx, review: Review, *, queue_member: bool = False) -> Capability:
    """Mirrors ``_authorize_reassign`` and move: creator, admin, assignee or queue member."""
    if is_terminal(review.status):
        return _deny(REVIEW_CLOSED)
    if not ctx.has_permission(PERM_ASSIGN):
        return _deny(NO_PERMISSION)
    if (
        access.is_admin(ctx)
        or access.is_creator(ctx, review)
        or ctx.user_id in review.assignees
        or queue_member
    ):
        return _OK
    return _deny(NOT_ASSIGNED)


def annotate_capability(
    ctx: _Ctx, review: Review, *, owner_facts: AssetOwnerFacts | None, now_iso: str | None = None
) -> Capability:
    """Mirrors ``POST /reviews/{id}/annotations``: an acting assignee, never the owner."""
    if is_terminal(review.status):
        return _deny(REVIEW_CLOSED)
    if getattr(ctx, "is_service", False):
        return _deny(SERVICE_PRINCIPAL)
    if not (access.is_admin(ctx) or ctx.has_permission(access.PERM_DECIDE)):
        return _deny(NO_PERMISSION)
    if owner_facts is not None and owner_facts.effective_owner == ctx.user_id:
        return _deny(ASSET_OWNER)
    if not access.can_annotate(ctx, review, owner_facts=owner_facts, now_iso=now_iso):
        return _deny(NOT_ASSIGNED)
    return _OK


def claim_capability(
    ctx: _Ctx,
    review: Review,
    *,
    owner_facts: AssetOwnerFacts | None,
    queue_member: bool,
    now_iso: str,
) -> Capability:
    """Mirrors ``POST /reviews/{id}/claim``."""
    if is_terminal(review.status):
        return _deny(REVIEW_CLOSED)
    if getattr(ctx, "is_service", False):
        return _deny(SERVICE_PRINCIPAL)
    if not ctx.has_permission(access.PERM_DECIDE):
        return _deny(NO_PERMISSION)
    if not (queue_member or access.is_admin(ctx)):
        return _deny(NOT_MEMBER)
    if owner_facts is not None and owner_facts.effective_owner == ctx.user_id:
        return _deny(ASSET_OWNER)
    if access.is_creator(ctx, review) and not access.is_admin(ctx):
        return _deny(REQUESTER)
    if access.can_take(
        ctx, review, queue_member=queue_member, owner_facts=owner_facts, now_iso=now_iso
    ):
        return _OK
    return _deny(CLAIMED_BY_OTHER if review.claim_user_id else ASSIGNED)


def release_capability(ctx: _Ctx, review: Review, *, now_iso: str) -> Capability:
    """Mirrors ``POST /reviews/{id}/release``: the claimant, while the claim lives."""
    if is_terminal(review.status):
        return _deny(REVIEW_CLOSED)
    if review.claim_user_id == ctx.user_id and review.claim_is_live(now_iso):
        return _OK
    return _deny(NOT_ASSIGNED)


def viewer_capabilities(
    ctx: _Ctx,
    review: Review,
    *,
    owner_facts: AssetOwnerFacts | None,
    queue_member: bool = False,
    now_iso: str | None = None,
) -> dict[str, dict[str, object]]:
    """The ``viewer`` block of a review detail response."""
    from shared_utilities.time_utils import utc_iso

    now = now_iso or utc_iso()
    return {
        "decide": decide_capability(ctx, review, owner_facts=owner_facts, now_iso=now).to_dict(),
        "annotate": annotate_capability(
            ctx, review, owner_facts=owner_facts, now_iso=now
        ).to_dict(),
        "skip": skip_capability(ctx, review).to_dict(),
        "reassign": reassign_capability(ctx, review, queue_member=queue_member).to_dict(),
        "claim": claim_capability(
            ctx, review, owner_facts=owner_facts, queue_member=queue_member, now_iso=now
        ).to_dict(),
        "release": release_capability(ctx, review, now_iso=now).to_dict(),
    }
