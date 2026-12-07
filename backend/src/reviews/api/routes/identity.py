"""Identity-review surface: erasure redaction.

``POST /reviews/identity/redact`` — clear a person's evidence from the reviews about
one asset. This is the route the identity **erasure worker** calls, and it is a hard
dependency of the erasure contract: without it the ARTIFACTS and LANES steps can erase
a person from the timeline while their face crops sit in a review payload indefinitely,
because a review's lifetime is its own and outlives every run that fed it.

Three properties make this route the right shape:

**Routed per ASSET, not per entity.** A consequence of the reviews table having exactly
two GSIs — assignee and asset — with a documented prohibition on more. The erasure
worker already enumerates the erased identity's assets from the rollup ledger, so the
asset-scoped index is reachable and the entity-scoped index it would otherwise want does
not need to exist.

**Reviews are redacted, never deleted.** A resolved decision is an audit record, and
erasing the record that somebody decided something is not what a right to erasure asks
for. What goes is the personal data — crop keys, occurrences, ranked matches, any name.
What stays is the decision, the actor and the timestamp. An OPEN review about the erased
person is additionally **cancelled**: leaving it in a queue would ask a reviewer to name
somebody who has exercised their right to be erased.

**Service principals only.** A human has no reason to call this and the blast radius is
every review touching an asset. The capability is service-scoped at the edge; this route
additionally refuses a non-service principal, so a mis-mapped edge cannot be the only
thing standing between a user token and a bulk redaction.

"""

from __future__ import annotations

from typing import Any

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]

import deps
from aws_lambda_powertools import Logger
from domain.errors import ReviewValidationError
from domain.identity import is_identity_purpose
from domain.state_machine import is_terminal
from infra import entities_client

from models import IdentityRedactionRequest, IdentityRedactionResponse
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError, MediaLakeError

logger = Logger(child=True)

#: Why an open review about an erased person is closed rather than left in a queue.
CANCEL_REASON_IDENTITY_ERASED = "identity_erased"

#: The capability an identity decision additionally requires, on top of the
#: ``reviews:decide`` the edge already checked. Split from ``reviews:decide`` because a
#: reviewer may legitimately approve ordinary reviews without gaining the authority to
#: put a person's name onto content — which feeds rollups, search and erasure.
IDENTITY_DECIDE_PERMISSION = "reviews.identity:decide"


@app.post("/reviews/identity/redact")
@tracer.capture_method
def redact_identity_evidence() -> Any:
    """Strip one identity's evidence from every review referencing one asset.

    Returns ``{reviewsRedacted, reviewsCancelled, reviewIds}``. Idempotent by
    construction: a second call finds the payloads already cleared, redacts nothing, and
    reports zero — which is what lets the erasure worker's step checkpointing re-run this
    step after a partial failure without special-casing it.
    """
    ctx = get_current_context()
    if not ctx.is_service:
        # The edge capability is service-scoped, and this is the second lock. A route
        # whose blast radius is every review on an asset should not be one mis-mapped
        # edge entry away from a user token.
        raise ForbiddenError(
            "identity redaction is performed by the erasure worker, not by a user "
            "principal — it is a step of an erasure request, not a review action"
        )

    body = parse_request_body(app, IdentityRedactionRequest)
    repo = deps.get_repository()
    now = deps.clock().now_iso()

    reviews = repo.find_reviews_referencing_asset(body.asset_id)
    identity_reviews = [review for review in reviews if is_identity_purpose(review.purpose)]

    redacted: list[str] = []
    cancelled: list[str] = []

    for review in identity_reviews:
        was_redacted = repo.redact_identity_evidence(
            review,
            entity_id=body.entity_id,
            erasure_id=body.erasure_id,
            now_iso=now,
        )
        if not was_redacted:
            # This review holds nothing about the erased identity. Left completely
            # alone: an erasure that touched unrelated reviews would be a second
            # privacy problem dressed as a fix.
            continue
        redacted.append(review.review_id)

        # An open review whose subject has been erased cannot be decided — there is no
        # longer a person to name, and the evidence a reviewer would need is exactly what
        # was just removed. Cancelling is the honest outcome; a timeout would eventually
        # do it silently and much later.
        if not is_terminal(review.status) and _cancel(repo, review, now):
            cancelled.append(review.review_id)

    logger.info(
        "Redacted identity evidence from reviews",
        extra={
            "asset_id": body.asset_id,
            "erasure_id": body.erasure_id,
            "reviews_examined": len(identity_reviews),
            "reviews_redacted": len(redacted),
            "reviews_cancelled": len(cancelled),
            # The erased entity id is deliberately NOT logged. A log line naming the
            # person an erasure removed would outlive the data it removed.
        },
    )

    return json_response(
        IdentityRedactionResponse(
            reviews_redacted=len(redacted),
            reviews_cancelled=len(cancelled),
            review_ids=redacted,
        )
    )


def _cancel(repo: Any, review: Any, now: str) -> bool:
    """Cancel an open review whose subject was erased. Never raises.

    Best effort per review: a cancel that loses an optimistic-lock race to a concurrent
    decision has still had its evidence redacted, which is the part the erasure is
    accountable for. Raising here would fail the whole erasure step over a review that
    somebody was in the middle of deciding — and the retry would then find nothing left
    to redact and report success anyway.
    """
    from domain.models import ReviewStatus
    from domain.state_machine import TransitionResult

    try:
        # Consistent re-read and bounded retry on a lost race.
        result, _ = repo.transition_with_retry(
            review,
            new_status=ReviewStatus.CANCELLED,
            now_iso=now,
            extra_attrs={"cancel_reason": CANCEL_REASON_IDENTITY_ERASED},
        )
        return result is TransitionResult.APPLIED
    except Exception:  # noqa: BLE001 - the redaction already succeeded
        logger.warning(
            "Could not cancel a review after redacting its identity evidence; the "
            "evidence is gone but the review is still open",
            extra={"review_id": review.review_id},
        )
        return False


def require_identity_decide(ctx: Any, review: Any) -> None:
    """Refine ``reviews:decide`` to ``reviews.identity:decide`` on an identity review.

    Enforced in-handler rather than at the edge because the edge sees only
    (method, path) and the purpose lives on the review row — the same pattern the
    DELETE-cancel refinement already uses.

    The split is the point: a reviewer may legitimately hold ``reviews:decide`` for
    ordinary approvals without gaining the authority to put a person's name onto
    content, which feeds rollups, search and erasure.
    """
    if not is_identity_purpose(getattr(review, "purpose", "")):
        return
    if not ctx.has_permission(IDENTITY_DECIDE_PERMISSION):
        raise ForbiddenError(
            "deciding an identity review requires the 'reviews.identity:decide' "
            "capability: naming a person on content is a separate authority from "
            "approving a review"
        )


def validate_identity_decision(review: Any, raw: dict[str, Any] | None) -> Any:
    """Parse and cross-check an ``identityDecision`` against the review it decides.

    Returns the parsed :class:`~domain.identity.IdentityDecision`, or ``None`` for a
    generic review with no identity decision.

    Raises:
        ReviewValidationError: when an identity review arrives without a decision, when
            a generic review carries one, or when the decision's kind does not fit the
            review's purpose (a ``merge_into`` on a naming review, say). Each is a 400
            rather than a downstream surprise — the same reasoning as the typed callback:
            decision and effect are never allowed to drift.
    """
    from domain.identity import IdentityDecisionKind, ReviewPurpose

    purpose = str(getattr(review, "purpose", ReviewPurpose.GENERIC))
    is_identity = is_identity_purpose(purpose)

    if not is_identity:
        if raw:
            raise ReviewValidationError(
                "identityDecision is not accepted on a review whose purpose is "
                f"{purpose!r}; it would be recorded and never acted on",
                field="identityDecision",
            )
        return None

    if not raw:
        raise ReviewValidationError(
            f"a review with purpose {purpose!r} requires 'identityDecision' — identity "
            "reviews do not resolve through the generic approve/reject vocabulary",
            field="identityDecision",
        )

    if purpose == ReviewPurpose.IDENTITY_PROPOSAL.value:
        return validate_proposal_decision(review, raw)

    from domain.identity import IdentityDecision

    try:
        decision = IdentityDecision.model_validate(snake_case_keys(raw))
    except Exception as exc:  # noqa: BLE001 - surfaced as a 400 with the detail
        raise ReviewValidationError(
            f"identityDecision is not valid: {exc}", field="identityDecision"
        ) from exc

    allowed = {
        ReviewPurpose.IDENTITY_NAMING.value: {
            IdentityDecisionKind.NAME,
            IdentityDecisionKind.REJECT_NOT_PERSON,
            IdentityDecisionKind.DEFER,
            # A naming review CAN conclude "this is actually the same person as that
            # existing identity", which is a merge. Permitted because refusing it would
            # force a reviewer to name a duplicate and then propose a merge separately.
            IdentityDecisionKind.MERGE_INTO,
        },
        ReviewPurpose.IDENTITY_MERGE.value: {
            IdentityDecisionKind.MERGE_INTO,
            # "Keep these distinct" is the merge review's rejection, and it is the
            # decision that writes the negative constraint.
            IdentityDecisionKind.REJECT_NOT_PERSON,
            IdentityDecisionKind.DEFER,
        },
    }[purpose]

    if decision.kind not in allowed:
        raise ReviewValidationError(
            f"decision kind {decision.kind.value!r} is not valid on a {purpose!r} "
            f"review (allowed: {', '.join(sorted(k.value for k in allowed))})",
            field="identityDecision.kind",
        )
    return decision


def validate_proposal_decision(review: Any, raw: dict[str, Any]) -> Any:
    """An ``identity.proposal`` decision, checked against the item's kind and row shape.

    Person-faces every decision the row shape does not allow is a 400 naming the
    kind and the decision (a ``merge`` on a ``voice.bind_conflict``, for example), and the
    same rule computed the item's ``allowed_decisions`` when it was created.
    """
    from domain.identity import IdentityProposalDecision

    payload = getattr(review, "identity_proposal", None)
    if payload is None:
        raise ReviewValidationError(
            "this identity proposal review has no proposal payload", field="identityDecision"
        )
    try:
        decision = IdentityProposalDecision.model_validate(snake_case_keys(raw))
        decision.check_against(payload)
    except Exception as exc:  # noqa: BLE001 - surfaced as a 400 with the detail
        raise ReviewValidationError(
            f"identityDecision is not valid for a {payload.proposal_kind.value!r} proposal: {exc}",
            field="identityDecision",
        ) from exc
    return decision


def proposal_reference(review: Any, decision: Any) -> dict[str, Any] | None:
    """``ReviewDecisionSubmitted.identity_proposal`` for an ``identity.proposal`` decision."""
    from domain.identity import IdentityProposalDecision

    payload = getattr(review, "identity_proposal", None)
    if payload is None or not isinstance(decision, IdentityProposalDecision):
        return None
    reference: dict[str, Any] = {
        "proposalId": payload.proposal_id,
        "proposalKind": payload.proposal_kind.value,
        "decision": decision.decision.value,
    }
    for key, value in (
        ("survivorId", decision.survivor_id),
        ("targetEntityId", decision.target_entity_id),
        ("chosenEntityId", decision.chosen_entity_id),
    ):
        if value:
            reference[key] = value
    return reference


def constraint_endpoints(review: Any, decision: Any) -> tuple[str, str] | None:
    """The two identities a keep-distinct outcome suppresses, or None.

    **Derived from the review, not asked of the reviewer.** On a merge review the pair is
    exactly the two identities being compared, so a form asking "distinct from which
    identity?" would ask somebody to retype what the screen is already showing — and give
    them a way to get it wrong.

    Returns None, meaning "record nothing", in the two cases where there is genuinely no
    pair:

    * **A naming review's ``reject_not_person``.** That decision means "this is not a
      person" — a poster, a reflection, a face on a passing screen. There is no second
      identity to be distinct *from*, and the cluster has no identity of its own because
      naming it is what the reviewer just declined to do. Inventing a constraint here
      would suppress a pairing nobody proposed.
    * **Any other kind.** ``name``, ``merge_into`` and ``defer`` suppress nothing.

    An explicit ``negativeConstraint`` on the decision wins, for the caller who genuinely
    means a different pair than the review's own two.
    """
    from domain.identity import IdentityDecisionKind, ReviewPurpose

    explicit = getattr(decision, "negative_constraint", None)
    if explicit is not None:
        return str(explicit.entity_a), str(explicit.entity_b)

    if decision.kind != IdentityDecisionKind.REJECT_NOT_PERSON:
        return None
    if str(getattr(review, "purpose", "")) != ReviewPurpose.IDENTITY_MERGE.value:
        return None

    merge = getattr(review, "identity_merge", None)
    if merge is None:
        return None
    left = str(getattr(merge, "left_entity_id", "") or "")
    right = str(getattr(merge, "right_entity_id", "") or "")
    if not left or not right or left == right:
        return None
    return left, right


def apply_review_side_effects(ctx: Any, review: Any, decision: Any) -> None:
    """Write the durable state this service — not the pipeline — owns.

    Today that is exactly one thing: the keep-distinct suppression. Naming, merging and
    face attachment travel back to the pipeline on the typed callback and are applied
    under the pipeline's own identity, which is why this service holds one
    Entity Service capability and not four.

    Failures propagate. A reviewer who is told their decision was recorded, while the
    matcher goes on proposing the pairing they rejected, is the failure mode worth being
    noisy about — and the decision route is idempotency-keyed, so a retry converges.
    """
    from domain.identity import ReviewPurpose

    if str(getattr(review, "purpose", "")) == ReviewPurpose.IDENTITY_PROPOSAL.value:
        # person-faces the entities domain applies a proposal decision after a
        # signed re-read of this review; this service makes no entities call for it.
        return
    _apply_unwaited_merge(ctx, review, decision)
    endpoints = constraint_endpoints(review, decision)
    if endpoints is None:
        return
    entity_a, entity_b = endpoints
    explicit = getattr(decision, "negative_constraint", None)
    try:
        entities_client.record_negative_constraint(
            tenant_id=ctx.tenant_id,
            entity_a=entity_a,
            entity_b=entity_b,
            review_id=review.review_id,
            scope=str(explicit.scope) if explicit is not None else None,
            expires_at=explicit.expires_at if explicit is not None else None,
        )
    except entities_client.EntityCallError as exc:
        # A retryable 503 rather than an escaped exception (a 502 with no message) and
        # emphatically rather than a swallow. The review is left undecided, so the
        # reviewer can submit the same decision again and the idempotency key converges.
        raise MediaLakeError(
            "the keep-distinct decision could not be recorded, so the review has not "
            f"been decided — please retry ({exc})",
            error_code="REVIEW_CONSTRAINT_WRITE_FAILED",
            status_code=503,
        ) from exc
    logger.info(
        "Identity review recorded a keep-distinct constraint",
        extra={
            "review_id": review.review_id,
            "entity_a": entity_a,
            "entity_b": entity_b,
            "purpose": str(getattr(review, "purpose", "")),
            "derived": explicit is None,
        },
    )


def snake_case_keys(payload: dict[str, Any]) -> dict[str, Any]:
    """Recursively camelCase → snake_case.

    The domain models are ``InternalModel`` (pure snake_case, no alias translation) and
    the wire is camelCase, so the conversion has to happen somewhere. Doing it here
    keeps the domain free of wire concerns — which matters because these same models are
    what the SFN callback serialises for the pipeline.
    """
    if not isinstance(payload, dict):
        return payload
    converted: dict[str, Any] = {}
    for key, value in payload.items():
        snake = "".join(f"_{char.lower()}" if char.isupper() else char for char in str(key))
        if isinstance(value, dict):
            value = snake_case_keys(value)
        elif isinstance(value, list):
            value = [snake_case_keys(item) if isinstance(item, dict) else item for item in value]
        converted[snake] = value
    return converted


def camel_case_keys(payload: Any) -> Any:
    """Recursively snake_case → camelCase — the inverse of :func:`snake_case_keys`.

    Needed because the typed identity payloads travel to the wire as plain dicts on
    ``ReviewResponse``, and an untyped dict bypasses the response model's alias generator
    (the ``review_to_response`` docstring calls this out: "untyped dicts bypass the alias
    generator and leak snake_case"). The domain models are ``InternalModel``, so without
    this the review workspace receives ``celebrity_vote`` / ``candidate_ref`` /
    ``subject_occurrences`` where ``frontend/src/features/review/types/review.ts`` declares
    ``celebrityVote`` / ``candidateRef`` / ``subjectOccurrences``, and every field of the
    gallery reads as undefined.

    Kept beside its inverse on purpose: these two are one contract, and a change to either
    that is not mirrored in the other is a round-trip that silently loses fields.
    """
    if isinstance(payload, list):
        return [camel_case_keys(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    converted: dict[str, Any] = {}
    for key, value in payload.items():
        head, *rest = str(key).split("_")
        camel = head + "".join(part[:1].upper() + part[1:] for part in rest)
        converted[camel] = camel_case_keys(value)
    return converted


def merge_endpoints(review: Any, decision: Any) -> tuple[str, str] | None:
    """``(loser, survivor)`` for a ``merge_into`` this service applies itself, or None.

    Only a merge review (two identities side by side) that NO pipeline is waiting on: a
    review created with a workflow step token keeps today's path, where the pipeline's
    post-review step applies the decision from the typed callback. The person resolver
    opens such reviews without a token, and before this a
    reviewer's "same person" on one of them changed nothing.

    The survivor is the decision's ``mergeTargetEntityId``, which must be one of the two;
    the loser is the other.
    """
    from domain.identity import IdentityDecisionKind, ReviewPurpose

    if decision.kind != IdentityDecisionKind.MERGE_INTO:
        return None
    if str(getattr(review, "purpose", "")) != ReviewPurpose.IDENTITY_MERGE.value:
        return None
    if getattr(review, "step_token", None):
        return None
    pair = _merge_pair(review)
    if pair is None:
        return None
    survivor = str(decision.merge_target_entity_id or "").strip()
    if survivor not in pair:
        raise ReviewValidationError(
            "mergeTargetEntityId must be one of the two identities under review",
            field="identityDecision.mergeTargetEntityId",
        )
    loser = pair[1] if survivor == pair[0] else pair[0]
    return loser, survivor


def _merge_pair(review: Any) -> tuple[str, str] | None:
    merge = getattr(review, "identity_merge", None)
    if merge is None:
        return None
    left = str(getattr(merge, "left_entity_id", "") or "")
    right = str(getattr(merge, "right_entity_id", "") or "")
    if not left or not right or left == right:
        return None
    return left, right


def _apply_unwaited_merge(ctx: Any, review: Any, decision: Any) -> None:
    endpoints = merge_endpoints(review, decision)
    if endpoints is None:
        return
    loser, survivor = endpoints
    try:
        entities_client.merge_identity(
            tenant_id=ctx.tenant_id,
            loser_entity_id=loser,
            survivor_entity_id=survivor,
            review_id=review.review_id,
        )
    except entities_client.EntityCallError as exc:
        # Same rule as the keep-distinct write: the decision IS the merge, so the review
        # stays undecided and the reviewer retries; the merge route converges.
        raise MediaLakeError(
            "the merge could not be applied, so the review has not been decided — "
            f"please retry ({exc})",
            error_code="REVIEW_MERGE_FAILED",
            status_code=503,
        ) from exc
    logger.info(
        "Identity review applied a merge",
        extra={"review_id": review.review_id, "loser": loser, "survivor": survivor},
    )
