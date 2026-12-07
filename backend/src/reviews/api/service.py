"""Shared route helpers — review loading, access gates, serialization.

Keeps the per-route modules thin: one place resolves a review from DynamoDB and
runs the access predicate, and one place serializes a ``Review`` into the
camelCase ``ReviewResponse`` with ``step_token`` stripped.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from domain import access
from domain.access import AssetOwnerFacts
from domain.errors import ForbiddenReviewError, ReviewNotFoundError
from domain.models import Priority, Review
from routes.identity import camel_case_keys

from models import ChangeRequestResponse, DecisionRecordResponse, ReviewResponse
from shared_utilities.request_context import RequestContext

# Response fields that must NEVER leave the service.
_STRIPPED_FIELDS = frozenset({"step_token", "timeout_schedule_ref", "sla_schedule_ref"})


def load_review(repo: Any, review_id: str) -> Review:
    """Fetch a review or raise 404 ``REVIEW_NOT_FOUND``."""
    review = repo.get_review(review_id)
    if review is None:
        raise ReviewNotFoundError(review_id)
    return review


def queue_member(repo: Any, ctx: RequestContext, queue_id: str) -> bool:
    """Whether the caller is a member of ``queue_id`` (one consistent member-row read)."""
    return access.is_queue_member(ctx, repo.list_queue_members(ctx.tenant_id, queue_id))


def member_queue_ids(repo: Any, ctx: RequestContext) -> list[str]:
    """Every queue the caller is a member of (one query over the queue partition)."""
    by_queue: dict[str, list] = {}
    for member in repo.list_all_queue_members(ctx.tenant_id):
        by_queue.setdefault(member.queue_id, []).append(member)
    return sorted(q for q, members in by_queue.items() if access.is_queue_member(ctx, members))


def require_read(
    ctx: RequestContext,
    review: Review,
    *,
    owner_facts: AssetOwnerFacts | None = None,
    repo: Any = None,
) -> bool:
    """Gate a read/detail route on the participation rule.

    Returns whether the caller is a member of the review's queue (read once, reused by
    the capability block). ``repo`` may be omitted only when membership cannot matter.
    """
    member = queue_member(repo, ctx, review.queue_id) if repo is not None else False
    if not access.can_read(ctx, review, owner_facts=owner_facts, queue_member=member):
        raise ForbiddenReviewError()
    return member


def _decision_wire(decision: Any) -> dict[str, Any]:
    """A decision record for the wire; the untyped identity decision goes camelCase."""
    data = decision.model_dump(mode="json")
    if data.get("identity_decision"):
        data["identity_decision"] = camel_case_keys(data["identity_decision"])
    return data


def require_service_read(ctx: RequestContext) -> None:
    """Gate a service principal's detail read on ``reviews:read`` (person-faces).

    The ceiling comes from the service registry entry of its ``X-Source-Service``; a
    service identity without ``reviews:read`` is refused with 403.
    """
    if not ctx.has_permission(access.PERM_READ):
        raise ForbiddenReviewError("this service identity does not hold reviews:read")


def require_comment(ctx: RequestContext, review: Review, *, repo: Any = None) -> None:
    """Gate a comment route on participant + ``reviews:read``."""
    member = queue_member(repo, ctx, review.queue_id) if repo is not None else False
    if not access.can_comment(ctx, review, queue_member=member):
        raise ForbiddenReviewError()


def with_review_id(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give projection docs the same ``reviewId`` key the DynamoDB paths serve.

    Projection ``_source`` docs carry ``id``; detail/GSI2 responses carry
    ``review_id``→``reviewId``. Without this, list rows from projection-backed
    views have no ``reviewId`` and every 'View details' navigation lands on
    ``/review/undefined`` → "Review not found".
    """
    return [{**item, "review_id": item.get("review_id") or item.get("id")} for item in items]


def review_to_response(
    review: Review,
    *,
    change_requests: list | None = None,
    decisions: list | None = None,
) -> ReviewResponse:
    """Serialize a review to the camelCase response, stripping the token.

    Nested collections (``assets``, ``segmentStates``, ``checklist``) are typed
    response models, so camelCase aliasing applies all the way down — untyped
    dicts bypass the alias generator and leak snake_case (audit M2). Optional
    ``change_requests``/``decisions`` are the detail-read includes.
    """
    data = review.model_dump(mode="json", exclude_none=False)
    for field in _STRIPPED_FIELDS:
        data.pop(field, None)
    data["unassigned"] = review.is_unassigned
    claim_user, claim_expires = data.pop("claim_user_id", None), data.pop("claim_expires_at", None)
    data["claim"] = {"userId": claim_user, "expiresAt": claim_expires} if claim_user else None
    # The typed identity payloads ride as untyped dicts, so the response model's alias
    # generator does not reach inside them (see the note above). Converted explicitly here
    # so the review workspace sees `celebrityVote` / `candidateRef` / `subjectOccurrences`
    # rather than their snake_case originals, which read as undefined in the UI.
    for field in ("identity_naming", "identity_merge", "identity_proposal"):
        if data.get(field):
            data[field] = camel_case_keys(data[field])
    # A subject's ref, provenance and pins are platform refs: their
    # wire shape is the canonical camelCase one (``assetId``, ``timeRange``, ``rowId``),
    # not the model's attribute names, and they ride untyped dicts the response model's
    # alias generator never reaches.
    for asset_data, asset in zip(data.get("assets") or [], review.assets, strict=False):
        asset_data["subjects"] = [
            subject.model_dump(mode="json", by_alias=True, exclude_none=True)
            for subject in asset.subjects
        ]
    response = ReviewResponse.model_validate(data)
    if change_requests is not None:
        response.change_requests = [
            ChangeRequestResponse.model_validate(cr.model_dump(mode="json"))
            for cr in change_requests
        ]
    if decisions is not None:
        response.decisions = [
            DecisionRecordResponse.model_validate(_decision_wire(d)) for d in decisions
        ]
    return response


def parse_priority(value: str | None) -> Priority | None:
    """Parse a priority enum value, or None. Raises ValueError on a bad value."""
    if value is None:
        return None
    return Priority(value)


def request_hash(body: dict[str, Any] | None) -> str:
    """Stable hash of a request body for idempotency binding."""
    return hashlib.sha256(json.dumps(body or {}, sort_keys=True, default=str).encode()).hexdigest()


def renew_claim_if_mine(repo: Any, ctx: RequestContext, review: Review) -> None:
    """Push the caller's claim out after a write they made. Best effort."""
    if review.claim_user_id != ctx.user_id:
        return
    from domain.models import DEFAULT_CLAIM_LEASE_MINUTES

    from shared_utilities.time_utils import utc_iso

    queue = repo.get_queue(ctx.tenant_id, review.queue_id)
    lease = queue.claim_lease_minutes if queue else DEFAULT_CLAIM_LEASE_MINUTES
    repo.renew_claim(review, ctx.user_id, lease_minutes=lease, now_iso=utc_iso())
