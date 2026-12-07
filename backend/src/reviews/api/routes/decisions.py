"""Decision submission route.

POST /reviews/{id}/decision — Idempotency-Key REQUIRED. The ordering is
load-bearing: authorization + assignment checks run BEFORE the idempotency
lookup, so a cached response can never leak to a caller who is not currently
entitled. Segmented (per-segment) and segmentless paths both flow
through here; finalization runs the four-item decision transaction, notifies the
requester, drives the SFN callback, and publishes ReviewDecisionSubmitted.
"""

from __future__ import annotations

from typing import Any

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]

import deps
import service
from aws_lambda_powertools import Logger
from domain import access
from domain.errors import (
    ChecklistIncompleteError,
    IdempotencyConflictError,
    InvalidDecisionError,
    NotAssignedError,
    ReviewAlreadyDecidedError,
    ReviewClosedError,
    ReviewValidationError,
    SelfReviewForbiddenError,
    TimeoutExpiredError,
)
from domain.events import ReviewSubjectDecided, decision_submitted_event
from domain.models import (
    ACCEPTED_DECISION_VERBS,
    IDEMPOTENCY_TTL_SECONDS,
    AssignmentType,
    ChangeRequestStatus,
    ChecklistItemState,
    Decision,
    DecisionVerb,
    IdempotencyRecord,
    Principal,
    ReviewStatus,
    SubjectDecision,
)
from domain.services import timeout_for
from domain.state_machine import (
    aggregate_subject_status,
    all_subjects_decided,
    is_terminal,
    status_for_verb,
    validate_subject_scope,
)
from infra import sfn_callback
from routes import identity

from models import DecisionRequest
from shared_utilities import get_current_context, get_header, json_response, parse_request_body
from shared_utilities.time_utils import ttl_from_now

logger = Logger(child=True)


def _identity_kind_verbs():
    from domain.identity import IdentityDecisionKind

    # The one non-terminal identity outcome (defer) maps to the one non-terminal verb.
    return {
        IdentityDecisionKind.NAME: DecisionVerb.APPROVE,
        IdentityDecisionKind.MERGE_INTO: DecisionVerb.APPROVE,
        IdentityDecisionKind.REJECT_NOT_PERSON: DecisionVerb.REJECT,
        IdentityDecisionKind.DEFER: DecisionVerb.REQUEST_CHANGES,
    }


#: Identity kind → the generic verb it must travel with. Mirrors the frontend's
#: ``verbForKind``.
_IDENTITY_KIND_VERB = _identity_kind_verbs()

_VERB_TO_SEGMENT = {
    DecisionVerb.APPROVE: SubjectDecision.APPROVED,
    DecisionVerb.REJECT: SubjectDecision.REJECTED,
}

# Finalized STATUS → routed decision: workflows route on the verb
# ("approve"), never the status ("approved"). ``partially_approved`` is the routed
# aggregate itself. The routed decision is ALWAYS derived from the finalized
# status: on a segmented review the last subject's verb says nothing about the
# aggregate, and routing on it sent mixed outcomes down whichever branch the last
# click chose.
_STATUS_TO_VERB: dict[ReviewStatus, str] = {
    ReviewStatus.APPROVED: DecisionVerb.APPROVE.value,
    ReviewStatus.REJECTED: DecisionVerb.REJECT.value,
    ReviewStatus.CHANGES_REQUESTED: DecisionVerb.REQUEST_CHANGES.value,
    ReviewStatus.PARTIALLY_APPROVED: ReviewStatus.PARTIALLY_APPROVED.value,
}


@app.post("/reviews/<review_id>/decision")
@tracer.capture_method
def submit_decision(review_id: str) -> Any:
    try:
        return _submit_decision(review_id)
    except _key_taken_error():
        # A concurrent request with the same key committed first. Answer as its replay
        # would: the stored response for the same caller and body, a conflict otherwise.
        return _replay_or_conflict(review_id)


def _key_taken_error() -> type[Exception]:
    from infra.repositories import ReviewRepository

    return ReviewRepository.IdempotencyKeyTaken


def _replay_or_conflict(review_id: str) -> Any:
    ctx = get_current_context()
    repo = deps.get_repository()
    cached = repo.get_idempotency(review_id, get_header(app, "Idempotency-Key"))
    req_hash = service.request_hash(app.current_event.json_body or {})
    if cached is None or cached.caller_principal != ctx.user_id or cached.request_hash != req_hash:
        raise IdempotencyConflictError()
    # Same recovery as an ordinary cache hit: the winner may have committed and stopped
    # before delivering its callback or creating its ChangeRequest.
    _redrive_callback_if_needed(repo, review_id)
    response = _recover_change_request_if_needed(repo, ctx, cached)
    return json_response(response or {}, convert_case=False)


def _submit_decision(review_id: str) -> Any:
    ctx = get_current_context()

    # Idempotency-Key is REQUIRED.
    idem_key = get_header(app, "Idempotency-Key")
    if not idem_key:
        raise ReviewValidationError("Idempotency-Key header is required", field="Idempotency-Key")

    body = parse_request_body(app, DecisionRequest)
    repo = deps.get_repository()
    review = service.load_review(repo, review_id)

    # --- Service principals can create/read but NEVER decide ---
    if ctx.is_service:
        raise NotAssignedError("Service principals cannot submit decisions")

    # --- 1) authorization + assignment checks BEFORE idempotency ---
    owner_facts = (
        deps.AssetGateway().owner_facts(ctx.tenant_id, review.assets[0].asset_id)
        if review.assets
        else None
    )
    # The asset owner can never decide their own asset's review —
    # a distinct 422 SELF_REVIEW_FORBIDDEN, not the generic 403 NOT_ASSIGNED.
    if owner_facts is not None and owner_facts.effective_owner == ctx.user_id:
        raise SelfReviewForbiddenError("The asset owner cannot decide a review of their own asset")
    if access.is_creator(ctx, review) and not access.is_admin(ctx):
        # Separation of duties: whoever requested the review cannot approve it.
        raise SelfReviewForbiddenError("The creator of a review cannot decide it")
    if not access.can_decide(ctx, review, owner_facts=owner_facts, now_iso=deps.clock().now_iso()):
        raise NotAssignedError()

    # Identity refinement, still inside the pre-idempotency authorization block (the
    # ordering is load-bearing): deciding an identity review additionally requires
    # ``reviews.identity:decide``. It has to be here rather than after the cache lookup,
    # or a cached response could leak to a reviewer who holds ``reviews:decide`` but not
    # the authority to name a person.
    identity.require_identity_decide(ctx, review)

    # --- 2) idempotency lookup (AFTER authz + assignment) ---
    # The cache can never leak a response to a caller not currently entitled
    # (the authz gate above already ran). A cache hit short-circuits all the
    # state/validation checks below — a legitimate replay of a now-finalized
    # decision must return the cached body, not 409 REVIEW_ALREADY_DECIDED.
    caller_principal = ctx.user_id
    req_hash = service.request_hash(app.current_event.json_body or {})
    cached = repo.get_idempotency(review_id, idem_key)
    if cached is not None:
        if cached.caller_principal != caller_principal or cached.request_hash != req_hash:
            raise IdempotencyConflictError()
        # Cache hit — re-drive the callback if it was never delivered
        # and recover a ChangeRequest lost to a post-commit crash.
        _redrive_callback_if_needed(repo, review_id)
        response = _recover_change_request_if_needed(repo, ctx, cached)
        payload = response or {}
        return json_response(payload, convert_case=False)

    # --- 2a) identity payload validation ---
    #
    # AFTER the idempotency lookup, unlike the capability refinement above. A replay of
    # an already-recorded decision must return the cached body; re-validating the payload
    # here would be harmless but pointless, and putting it before the cache would make a
    # legitimate retry pay for validation twice.
    #
    # In-handler rather than at the edge because the edge sees only (method, path) while
    # the purpose lives on the review row.
    identity_decision = identity.validate_identity_decision(review, body.identity_decision)

    # --- verb + type validation ---
    try:
        verb = DecisionVerb(body.decision)
    except ValueError as exc:
        raise InvalidDecisionError(f"Unknown decision verb: {body.decision!r}") from exc
    if verb not in ACCEPTED_DECISION_VERBS:
        # e.g. accepted_with_notes — reserved-but-rejected.
        raise InvalidDecisionError(f"Decision verb {body.decision!r} is not accepted")

    if identity_decision is not None:
        expected = (
            DecisionVerb(identity_decision.verb)
            if hasattr(identity_decision, "verb")
            else _IDENTITY_KIND_VERB[identity_decision.kind]
        )
        if verb != expected:
            # The generic verb drives status, routing and notifications; the identity kind
            # drives what identity-apply does. They must say the same thing: a
            # 'reject' carrying kind=name rejected the review and named the person anyway.
            shown = getattr(identity_decision, "kind", None) or identity_decision.decision
            raise InvalidDecisionError(
                f"decision {verb.value!r} contradicts the identity decision "
                f"{str(shown)!r}; expected {expected.value!r}"
            )

    review_type = repo.get_review_type(ctx.tenant_id, review.type_id)
    if review_type and verb not in review_type.allowed_decisions:
        raise InvalidDecisionError(f"Decision {verb.value!r} is not allowed for this review type")

    # request_changes notes are required. An identity deferral states its reason
    # in ``defer.reason``, which the model already requires, so it needs no second copy.
    is_deferral = identity_decision is not None and identity_decision.defer is not None
    if verb == DecisionVerb.REQUEST_CHANGES and not body.notes.strip() and not is_deferral:
        raise ReviewValidationError("notes are required for request_changes", field="notes")

    # --- timeout vs already-decided distinction ---
    if review.status == ReviewStatus.TIMED_OUT:
        raise TimeoutExpiredError()
    from domain.state_machine import is_terminal

    if is_terminal(review.status):
        raise ReviewAlreadyDecidedError()
    if review.status == ReviewStatus.CHANGES_REQUESTED:
        # The cycle's decision is already made and its callback sent; only a resubmit
        # reopens it.
        raise ReviewClosedError("Changes were requested; the review must be resubmitted first")

    # --- subject-scope validation ---
    is_segment_scoped = review.is_segmented and verb != DecisionVerb.REQUEST_CHANGES
    if is_segment_scoped:
        err = validate_subject_scope(review, body.subject_key)
        if err is not None:
            raise ReviewValidationError(err.message, field=err.field)
        if verb not in _VERB_TO_SEGMENT:
            raise InvalidDecisionError("Only approve/reject are valid per-subject verbs")
    elif not review.is_segmented and body.subject_key is not None:
        raise ReviewValidationError(
            "subjectKey is not allowed on a segmentless review", field="subjectKey"
        )

    # --- checklist completeness — reject may skip ---
    checklist_state = _merge_checklist(repo, ctx, review, body.checklist)
    if verb in (DecisionVerb.APPROVE, DecisionVerb.REQUEST_CHANGES):
        _require_checklist_complete(review_type, checklist_state)

    now = deps.clock().now_iso()
    decider_type, decider_id = _decider_assignment(repo, ctx, review)
    if decider_id is None and not access.is_admin(ctx):
        # The open assignment row is the authority for acting this cycle (I3). A reviewer
        # still listed in ``assignees`` whose row was skipped, reassigned or superseded
        # cannot decide.
        raise NotAssignedError()

    if is_segment_scoped:
        return _handle_subject_decision(
            repo,
            ctx,
            review,
            verb,
            body,
            checklist_state,
            decider_type,
            idem_key,
            req_hash,
            now,
            decider_id=decider_id,
        )
    if identity_decision is not None and not identity_decision.is_terminal:
        # A deferral is the one identity outcome that does NOT resolve the review: it
        # goes back in the queue with a revisit clock. Running it through the generic
        # finalization would close a review nobody actually decided — and the reviewer
        # who deferred it would have no way to get it back.
        return _handle_identity_deferral(
            repo,
            ctx,
            review,
            verb,
            body,
            checklist_state,
            idem_key,
            req_hash,
            now,
            identity_decision=identity_decision,
            decider_type=decider_type,
            decider_id=decider_id,
        )
    if identity_decision is not None:
        # The suppression a keep-distinct outcome produces is written HERE, before the
        # review is finalized — not on the typed callback. Before, because the
        # decision's whole effect IS the suppression: recording the decision and then
        # failing to suppress anything records a lie, and the reviewer sees success. The
        # route is idempotency-keyed, so a failure the reviewer retries converges.
        identity.apply_review_side_effects(ctx, review, identity_decision)
    return _handle_whole_review_decision(
        repo,
        ctx,
        review,
        verb,
        body,
        checklist_state,
        decider_type,
        idem_key,
        req_hash,
        now,
        identity_decision=identity_decision,
        decider_id=decider_id,
    )


def _decider_assignment(repo, ctx, review) -> tuple[AssignmentType, str | None]:
    """The open user row the decider acts through, or ``(USER, None)``.

    Deciders are always user assignees: named by the producer, or the claimant. ``None``
    means the caller holds no open row: only an admin may then decide, and the decision
    transaction has no row to close.
    """
    for row in repo.list_assignment_rows(review.review_id):
        if (
            row.is_open
            and row.assignee_type == AssignmentType.USER
            and row.assignee_id == ctx.user_id
        ):
            return AssignmentType.USER, ctx.user_id
    return AssignmentType.USER, None


# ---------------------------------------------------------------------------
# Whole-review decision path (segmentless + request_changes)
# ---------------------------------------------------------------------------


def _handle_whole_review_decision(
    repo,
    ctx,
    review,
    verb,
    body,
    checklist_state,
    decider_type,
    idem_key,
    req_hash,
    now,
    *,
    identity_decision: Any = None,
    decider_id: str | None = None,
) -> Any:
    new_status = status_for_verb(verb)
    decision = Decision(
        review_id=review.review_id,
        tenant_id=ctx.tenant_id,
        decided_by=ctx.user_id,
        decided_by_principal=Principal(id=ctx.user_id),
        verb=verb,
        notes=body.notes,
        revision_cycle=review.revision_cycle,
        checklist_snapshot=checklist_state,
        decided_at=now,
        # Recorded on the decision, not just sent — the re-drive rebuilds the callback
        # from this row, and an identity review resumed without it tells the pipeline
        # nothing about what the human concluded.
        identity_decision=(
            identity_decision.model_dump(mode="json", exclude_none=True)
            if identity_decision is not None
            else None
        ),
    )
    response_payload = _finalize(
        repo,
        ctx,
        review,
        decision,
        new_status,
        decider_type,
        idem_key,
        req_hash,
        now,
        identity_decision=identity_decision,
        decider_id=decider_id,
    )
    return json_response(response_payload, status_code=201, convert_case=False)


# ---------------------------------------------------------------------------
# Identity deferral — the one non-terminal outcome
# ---------------------------------------------------------------------------


def _handle_identity_deferral(
    repo,
    ctx,
    review,
    verb,
    body,
    checklist_state,
    idem_key,
    req_hash,
    now,
    *,
    identity_decision: Any,
    decider_type: AssignmentType | None = None,
    decider_id: str | None = None,
) -> Any:
    """Record a deferral and put the review back, without finalizing it.

    Three things happen and no more: the decision is written as an audit item, the
    revisit clock is stamped on the review, and the assignment rows are left OPEN so the
    review stays in its queue. Nothing transitions, because a deferral is explicitly not
    a decision about the person.

    No SFN callback is sent. A paused pipeline stays paused — which is correct: the
    reviewer has not told it who this is, and resuming with "deferred" would force every
    post-review step to handle a fourth outcome that means "ask again later". The
    revisit clock is the reviewer's, not the pipeline's.
    """
    deferral = identity_decision.defer
    decision_record = Decision(
        review_id=review.review_id,
        tenant_id=ctx.tenant_id,
        decided_by=ctx.user_id,
        decided_by_principal=Principal(id=ctx.user_id),
        verb=verb,
        notes=body.notes or deferral.reason,
        revision_cycle=review.revision_cycle,
        checklist_snapshot=checklist_state,
        decided_at=now,
    )
    revisit_after = _future_utc(deferral.revisit_after, field="identityDecision.defer.revisitAfter")
    attrs: dict[str, Any] = {
        "identity_deferred_until": revisit_after,
        "identity_deferred_reason": deferral.reason,
        "identity_deferred_by": ctx.user_id,
    }
    # A deferral on a STANDALONE review is not timed out while it is deliberately
    # parked. Its deadline becomes one review window (the review's SLA hours) AFTER the
    # revisit time, for both the timeout and the SLA schedule. Setting the timeout to the
    # revisit time itself timed the review out at the very moment it came back, and an
    # unmoved SLA schedule announced a breach while it was parked. A workflow review keeps
    # its deadline: the pipeline's heartbeat is a hard deadline the review cannot extend.
    if not review.step_token and review.timeout_at:
        from datetime import timedelta

        from domain.models import canonical_utc

        window = timedelta(hours=review.sla_hours or 24.0)
        deadline = canonical_utc(
            (deps.parse_iso(revisit_after) + window).isoformat().replace("+00:00", "Z")
        )
        if deps.parse_iso(review.timeout_at) < deps.parse_iso(deadline):
            try:
                timeout_ref, sla_ref = deps.get_scheduler().replace_both(
                    tenant_id=ctx.tenant_id,
                    review_id=review.review_id,
                    timeout_at=timeout_for(deadline, review.overdue_grace_hours),
                    due_at=deadline,
                )
            except Exception:
                from routes.reviews import _restore_schedules

                _restore_schedules(repo, review.review_id)
                raise
            attrs.update(
                timeout_at=timeout_for(deadline, review.overdue_grace_hours),
                due_at=deadline,
                timeout_schedule_ref=timeout_ref,
                sla_schedule_ref=sla_ref,
                # A new deadline starts a fresh SLA, as on a due-date edit.
                is_overdue=False,
            )
    # The metadata stamp goes FIRST, because it is the one that can fail. It carries the
    # optimistic-version check, so if another decision landed while this deferral was in
    # flight it returns falsy and we raise below. Writing the audit item before that check
    # left a DECISION# row asserting a deferral that never took effect — an audit trail
    # describing something the system did not do, which is the failure mode this codebase
    # treats as worse than an error.
    deadline_moved = "due_at" in attrs
    payload = {
        "reviewId": review.review_id,
        "status": review.status.value,
        "finalized": False,
        "deferredUntil": revisit_after,
        "identityDecision": identity_decision.model_dump(mode="json", exclude_none=True),
    }
    try:
        # Stamp, audit record and idempotency claim commit together.
        applied = repo.commit_deferral(
            review.review_id,
            expected_version=review.version,
            attrs=attrs,
            remove=("sla_breached_at",) if deadline_moved else (),
            decision_record=decision_record,
            idempotency=_idem_record(ctx, review.review_id, idem_key, req_hash, payload),
            decider_assignee_type=decider_type,
            decider_assignee_id=decider_id,
            now_iso=now,
        )
    except repo.DeciderNotAssigned as exc:
        if deadline_moved:
            from routes.reviews import _restore_schedules

            _restore_schedules(repo, review.review_id)
        raise NotAssignedError() from exc
    except Exception:
        if deadline_moved:
            from routes.reviews import _restore_schedules

            _restore_schedules(repo, review.review_id)
        raise
    if not applied:
        # Somebody else moved the review while this deferral was in flight. Their
        # decision wins — a deferral must never overwrite a real one. If this deferral
        # already replaced the timeout schedule, put back the one the winner stored.
        if "timeout_schedule_ref" in attrs:
            from routes.reviews import _restore_schedules

            _restore_schedules(repo, review.review_id)
        raise ReviewAlreadyDecidedError("the review was decided while this deferral was in flight")

    if deadline_moved:
        # Open rows sort by deadline in My Reviews (GSI2SK); re-key them as a due-date
        # edit does, or the deferred review keeps its old place in the queue.
        moved = service.load_review(repo, review.review_id)
        for row in repo.list_assignment_rows(review.review_id):
            if row.is_open:
                repo.rewrite_row_gsi2(moved, row)

    logger.info(
        "Identity review deferred",
        extra={
            "review_id": review.review_id,
            "revisit_after": revisit_after,
            "purpose": str(review.purpose),
        },
    )
    return json_response(payload, status_code=201, convert_case=False)


# ---------------------------------------------------------------------------
# Per-segment decision path
# ---------------------------------------------------------------------------


#: Attempts at a subject decision when only the review version moved (see below).
_SUBJECT_DECISION_ATTEMPTS = 3


def _handle_subject_decision(
    repo,
    ctx,
    review,
    verb,
    body,
    checklist_state,
    decider_type,
    idem_key,
    req_hash,
    now,
    *,
    decider_id: str | None = None,
) -> Any:
    """Decide one subject; the subject that completes the set also finalizes the review.

    The last subject's row, the aggregate status, the decision record and the
    idempotency record commit in ONE transaction (``finalize_decision(last_subject=…)``).
    Previously the subject committed first and finalization ran afterwards, so a crash,
    publish error or failed finalize between them left every subject decided, the review
    open, and every retry refused with 409. Non-final subjects commit their row, audit
    record and idempotency record together for the same reason.

    The write is guarded on the review version. Two reviewers deciding DIFFERENT subjects
    at once race on it; the loser re-reads and retries (bounded) instead of being told its
    subject was already decided. A decided subject or a closed review is still a 409.
    """
    subject_decision = _VERB_TO_SEGMENT[verb]
    subject = review.subject(body.subject_key)
    decision_record = Decision(
        review_id=review.review_id,
        tenant_id=ctx.tenant_id,
        decided_by=ctx.user_id,
        decided_by_principal=Principal(id=ctx.user_id),
        verb=verb,
        notes=body.notes,
        revision_cycle=review.revision_cycle,
        subject_key=body.subject_key,
        checklist_snapshot=checklist_state,
        decided_at=now,
    )

    for attempt in range(_SUBJECT_DECISION_ATTEMPTS):
        last_attempt = attempt == _SUBJECT_DECISION_ATTEMPTS - 1
        projected = _with_subject_decided(review, body.subject_key, subject_decision, ctx, now)
        if all_subjects_decided(projected):
            subject_event = _subject_event(review, subject, body, subject_decision, ctx, True)
            try:
                payload = _finalize(
                    repo,
                    ctx,
                    projected,
                    decision_record,
                    aggregate_subject_status(projected),
                    decider_type,
                    idem_key,
                    req_hash,
                    now,
                    subject_decisions=_subject_decisions(projected),
                    decider_id=decider_id,
                    last_subject=(body.subject_key, subject_decision),
                    pre_publish=[subject_event] if subject_event is not None else [],
                )
            except ReviewAlreadyDecidedError as exc:
                review = _retry_or_raise(repo, review, body.subject_key, exc, last_attempt)
                continue
            return json_response(payload, status_code=201, convert_case=False)

        payload = {
            "reviewId": review.review_id,
            "status": review.status.value,
            "subjectKey": body.subject_key,
            "subjectDecision": subject_decision.value,
            "finalized": False,
        }
        try:
            repo.apply_subject_decision(
                review.review_id,
                subject_key=body.subject_key,
                decision=subject_decision,
                decided_by=ctx.user_id,
                expected_version=review.version,
                now_iso=now,
                decision_record=decision_record,
                idempotency=_idem_record(ctx, review.review_id, idem_key, req_hash, payload),
                decider_assignee_type=decider_type,
                decider_assignee_id=decider_id,
            )
        except repo.DeciderNotAssigned as exc:
            raise NotAssignedError() from exc
        except repo.ReviewVersionMoved as exc:
            review = _retry_or_raise(repo, review, body.subject_key, exc, last_attempt)
            continue
        except repo.SubjectAlreadyDecided as exc:
            # First-decision-wins per subject (409).
            raise ReviewAlreadyDecidedError(
                f"Subject {body.subject_key!r} was already decided"
            ) from exc
        # One event per subject: the ref, its provenance and pinned versions
        # travel so a consumer acts on exactly the segment the reviewer judged.
        subject_event = _subject_event(review, subject, body, subject_decision, ctx, False)
        if subject_event is not None:
            deps.EventPublisher().publish(subject_event)
        return json_response(payload, status_code=201, convert_case=False)

    raise ReviewAlreadyDecidedError(f"Subject {body.subject_key!r} was already decided")


def _with_subject_decided(review, subject_key: str, decision, ctx, now: str):
    """The review as it will be once this subject's decision commits."""
    from domain.models import SubjectDecisionState

    if subject_key in review.subject_states:
        # Already decided: the conditional write refuses it; project nothing new so the
        # non-final path runs and maps the refusal to 409.
        return review
    states = {
        **review.subject_states,
        subject_key: SubjectDecisionState(
            decision=decision, decided_by=ctx.user_id, decided_at=now
        ),
    }
    return review.model_copy(update={"subject_states": states})


def _retry_or_raise(repo, review, subject_key: str, exc: Exception, last_attempt: bool):
    """Re-read after a lost race; 409 unless the subject is still decidable as validated.

    A retry may only re-apply what this request already validated. If the revision cycle
    moved (changes were requested and the review resubmitted meanwhile) the request was
    about a cycle that no longer exists. If the checklist changed, the completeness check
    and the decision's checklist snapshot were computed against state that is gone; a
    concurrent un-tick of a required item must not be approved past.
    """
    from domain.errors import StaleWriteError

    cause = exc.__cause__ or exc
    fresh = service.load_review(repo, review.review_id)
    if (
        last_attempt
        or repo.subject_already_decided(cause)
        or is_terminal(fresh.status)
        or subject_key in fresh.subject_states
        or fresh.revision_cycle != review.revision_cycle
    ):
        raise ReviewAlreadyDecidedError(f"Subject {subject_key!r} was already decided") from exc
    if fresh.checklist != review.checklist:
        raise StaleWriteError("The checklist changed while this decision was in flight") from exc
    return fresh


def _subject_event(review, subject, body, subject_decision, ctx, finalized: bool):
    if subject is None:
        return None
    return ReviewSubjectDecided(
        review_id=review.review_id,
        subject_key=body.subject_key,
        ref=subject.ref.model_dump(mode="json", by_alias=True),
        provenance=[p.model_dump(mode="json", by_alias=True) for p in subject.provenance],
        metadata=(
            subject.metadata.model_dump(mode="json", by_alias=True, exclude_none=True)
            if subject.metadata is not None
            else None
        ),
        decision=subject_decision.value,
        decided_by=ctx.user_id,
        revision_cycle=review.revision_cycle,
        asset_id=subject.ref.asset_id,
        finalized=finalized,
    )


# ---------------------------------------------------------------------------
# Finalization — decision transaction + notify + callback + event
# ---------------------------------------------------------------------------


def _finalize(
    repo,
    ctx,
    review,
    decision,
    new_status,
    decider_type,
    idem_key,
    req_hash,
    now,
    *,
    subject_decisions: list[dict] | None = None,
    identity_decision: Any = None,
    decider_id: str | None = None,
    last_subject: tuple[str, Any] | None = None,
    pre_publish: list[Any] | None = None,
) -> dict[str, Any]:
    routed = _STATUS_TO_VERB[new_status]
    response_payload: dict[str, Any] = {
        "reviewId": review.review_id,
        "status": new_status.value,
        "decision": routed,
        "decidedBy": ctx.user_id,
        "revisionCycle": review.revision_cycle,
        "finalized": True,
    }
    if subject_decisions:
        response_payload["subjectDecisions"] = subject_decisions
    if identity_decision is not None:
        # Echoed so the caller can confirm what was recorded without a second read —
        # and so an integration test can assert the decision the pipeline will act on.
        response_payload["identityDecision"] = identity_decision.model_dump(
            mode="json", exclude_none=True
        )

    idem = _idem_record(ctx, review.review_id, idem_key, req_hash, response_payload)
    try:
        repo.finalize_decision(
            review,
            decision,
            new_status=new_status,
            expected_version=review.version,
            idempotency=idem,
            decider_assignee_type=decider_type,
            decider_assignee_id=decider_id,
            routed_decision=routed,
            now_iso=now,
            last_subject=last_subject,
        )
    except (
        repo.client.exceptions.TransactionCanceledException,
        repo.table.meta.client.exceptions.ConditionalCheckFailedException,
    ) as exc:
        # Version moved / already terminal — another reviewer won.
        raise ReviewAlreadyDecidedError() from exc

    # Events that describe the committed write itself (the last subject's decision) go
    # out first, so consumers see the subject before the review-level outcome.
    for event in pre_publish or []:
        deps.EventPublisher().publish(event)

    # request_changes → create a ChangeRequest and publish the CR event.
    change_request_ids: list[str] = []
    if decision.verb == DecisionVerb.REQUEST_CHANGES:
        change_request_ids = _create_change_request(repo, ctx, review, decision, now)

    # Reload for the callback/event (carries the new status/version).
    finalized = service.load_review(repo, review.review_id)

    # Publish the dedicated changes-requested event so the requester
    # loop (notifications, portals) can react without filtering the
    # consolidated decision event.
    if decision.verb == DecisionVerb.REQUEST_CHANGES:
        from domain.events import ReviewChangesRequested

        deps.EventPublisher().publish(
            ReviewChangesRequested(
                review_id=review.review_id,
                decided_by=ctx.user_id,
                notes=decision.notes,
                revision_cycle=review.revision_cycle,
                title=review.title,
                requested_by=review.created_by,
                change_request_ids=change_request_ids,
            )
        )

    # SFN callback — success for approve/reject/partial, and for
    # changes_requested too (the workflow routes on the decision verb).
    #
    # An identity review carries the FULL typed IdentityDecision as the task result
    # (the typed identity callback). The pipeline's post-review step re-derives nothing:
    # `name` resolves the identity through the governed routes with the decision as its
    # sole input, `merge_into` calls the merge transition, `defer` re-queues with the
    # revisit clock. A callback the resume step cannot parse fails the run loudly, which
    # is what keeps decision and effect from drifting.
    callback_payload: dict[str, Any] = {
        "reviewId": review.review_id,
        "decision": routed,
        "status": new_status.value,
        "decidedBy": ctx.user_id,
        "notes": decision.notes,
        "revisionCycle": review.revision_cycle,
        **({"subjectDecisions": subject_decisions} if subject_decisions else {}),
    }
    if identity_decision is not None:
        callback_payload["purpose"] = str(review.purpose)
        callback_payload["identityDecision"] = identity_decision.model_dump(
            mode="json", exclude_none=True
        )
    sfn_callback.send_success(finalized, callback_payload, stamper=repo)

    # Publish the consolidated decision event.
    deps.EventPublisher().publish(
        decision_submitted_event(
            finalized,
            decision=routed,
            decided_by=ctx.user_id,
            notes=decision.notes,
            subject_decisions=subject_decisions,
            change_request_ids=change_request_ids,
            identity_proposal=identity.proposal_reference(finalized, identity_decision),
        )
    )
    # A finalized review needs neither schedule. Leaving them meant each
    # fired later as a fenced no-op and kept its registry row until then. Best effort: a
    # leftover schedule is still fenced by the status and its ref.
    #
    # Terminal outcomes only. After request_changes the requester may resubmit while
    # this request is still running, and resubmit puts the NEXT cycle's schedules under
    # the same names; a late delete here removed them. A changes_requested review cannot
    # time out, so its old schedules fire as no-ops and resubmit replaces them.
    if is_terminal(new_status):
        _delete_schedules_after_decision(ctx, review)
    if change_request_ids:
        response_payload["changeRequestIds"] = change_request_ids
    return response_payload


def _delete_schedules_after_decision(ctx, review) -> None:
    try:
        deps.get_scheduler().delete_both(review_id=review.review_id, tenant_id=ctx.tenant_id)
    except Exception:  # noqa: BLE001 - the decision is committed and delivered
        logger.warning(
            "Could not delete schedules after a decision", extra={"review_id": review.review_id}
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _future_utc(value: str, *, field: str) -> str:
    """Parse an ISO-8601 instant that must carry a timezone and lie in the future.

    Returns the canonical UTC ``...Z`` form, so stored instants compare correctly as
    strings and schedule expressions are built in UTC.
    """
    from datetime import UTC

    from shared_utilities.time_utils import from_iso, to_iso, utc_now

    try:
        parsed = from_iso(value)
    except (TypeError, ValueError) as exc:
        raise ReviewValidationError(f"{field} is not an ISO-8601 instant", field=field) from exc
    if parsed.tzinfo is None:
        raise ReviewValidationError(f"{field} must include a timezone", field=field)
    if parsed <= utc_now():
        raise ReviewValidationError(f"{field} must be in the future", field=field)
    return to_iso(parsed.astimezone(UTC))


def _redrive_callback_if_needed(repo, review_id: str) -> None:
    """On a cache hit, re-drive the callback if it was never delivered.

    The re-drive must mirror the primary-path payload from :func:`_finalize`
    exactly: workflows route on the decision VERB ("approve"), never the STATUS
    ("approved"). We rebuild the payload from the latest DECISION#
    record when available (carrying the true verb + notes + decider), falling
    back to the ``status → verb`` map when no decision record is recoverable.
    Segmented reviews also carry ``subjectDecisions[]``.

    **Including the typed identity outcome**, which it previously omitted. An identity
    review's callback carries ``purpose`` + ``identityDecision`` and the pipeline's
    post-review step acts on nothing else; a re-drive that dropped them resumed the
    workflow with a decision that said nothing about who the person is. This is exactly
    the path a failed first callback takes — for example, if the Review Service role lacks
    ``states:SendTaskSuccess``, decisions commit with the callback undelivered and the
    re-drive is the only way back. Rebuilt from the decision record, which now
    stores it, rather than re-derived from the review — the human's conclusion is not
    something to recompute.
    """
    review = repo.get_review(review_id)
    if review is None or review.callback_delivered_at:
        return
    if not review.step_token:
        return
    # A callback is owed only once the review REACHED A DECISION. A deferral records an
    # audit row, stamps the revisit clock and deliberately sends nothing — the reviewer
    # has not said who the person is, so the pipeline must stay paused
    # (`_handle_identity_deferral`). But a deferral writes an idempotency record like any
    # other request, so a client retry landed here with `callback_delivered_at` unset and
    # a live `step_token`, and this re-drive resumed the workflow the deferral had just
    # declined to resume — handing the post-review step a "deferred" outcome it has no
    # branch for.
    #
    # Keyed on terminality rather than on "is this a deferral" so it holds for any future
    # verb that records without finalizing: if the review is still open, there is by
    # definition no conclusion to hand back.
    if not is_terminal(review.status):
        return

    latest = repo.latest_decision(review_id)
    verb = _STATUS_TO_VERB.get(review.status, review.status.value)
    payload: dict[str, Any] = {
        "reviewId": review.review_id,
        "decision": verb,
        "status": review.status.value,
        "revisionCycle": review.revision_cycle,
    }
    if latest is not None:
        payload["decidedBy"] = latest.decided_by
        payload["notes"] = latest.notes
        if latest.identity_decision:
            payload["purpose"] = str(review.purpose)
            payload["identityDecision"] = latest.identity_decision
    seg_decisions = _subject_decisions(review) if review.is_segmented else []
    if seg_decisions:
        payload["subjectDecisions"] = seg_decisions
    sfn_callback.send_success(review, payload, stamper=repo)


def _recover_change_request_if_needed(repo, ctx, cached: IdempotencyRecord) -> dict[str, Any]:
    """Close the ChangeRequest replay-loss window on a cache hit.

    ``_create_change_request`` runs AFTER the decision transaction commits (the
    idempotency record — with the cached response — is written INSIDE
    ``finalize_decision``, BEFORE the CR is created). A crash in that gap loses
    the CR forever: a later replay returns the cached response and never
    re-creates it. The CR id is random (not a deterministic idempotency key), so
    we cannot move the write before finalize; instead we mirror the recheck
    pattern — on every replay of a ``request_changes`` decision, verify an OPEN
    CHANGE_REQUEST# exists for the current cycle and re-create it if missing,
    then merge ``changeRequestIds`` back into the returned payload (the cached
    record lacks them precisely when the crash happened before creation).
    """
    response = dict(cached.response or {})
    if response.get("decision") != DecisionVerb.REQUEST_CHANGES.value:
        return response

    review_id = cached.review_id
    review = repo.get_review(review_id)
    if review is None:
        return response

    # An OPEN change request is, by construction, for the current cycle (resubmit
    # resolves prior-cycle CRs and bumps the cycle before re-opening rows).
    open_crs = [
        cr for cr in repo.list_change_requests(review_id) if cr.status == ChangeRequestStatus.OPEN
    ]
    if open_crs:
        response["changeRequestIds"] = [cr.change_request_id for cr in open_crs]
        return response

    # No CR survived — recover it from the latest decision record (the source of
    # the original request_changes notes) so the requester still gets one.
    latest = repo.latest_decision(review_id)
    if latest is None or latest.verb != DecisionVerb.REQUEST_CHANGES:
        return response
    now = deps.clock().now_iso()
    change_request_ids = _create_change_request(repo, ctx, review, latest, now)
    response["changeRequestIds"] = change_request_ids
    return response


def _merge_checklist(repo, ctx, review, submitted: list | None) -> list[ChecklistItemState]:
    """The checklist as of this decision: the stored ticks plus the submitted changes.

    Same rules as ``PUT /checklist``: unknown item ids are refused, unchanged
    ticks keep who made them, and only changed items are attributed to the decider. The
    result becomes the decision's ``checklist_snapshot``, an audit record.
    """
    if submitted is None:
        return list(review.checklist)
    from routes.reviews import _merge_checklist as merge_changes

    merged = merge_changes(repo, ctx, review, submitted, deps.clock().now_iso())
    return [ChecklistItemState.model_validate(entry) for entry in merged]


def _require_checklist_complete(review_type, checklist_state: list[ChecklistItemState]) -> None:
    if review_type is None or not review_type.requires_checklist:
        return
    checked_ids = {c.item_id for c in checklist_state if c.checked}
    missing = [i.id for i in review_type.checklist_items if i.required and i.id not in checked_ids]
    if missing:
        raise ChecklistIncompleteError(f"Required checklist items incomplete: {', '.join(missing)}")


def _idem_record(ctx, review_id, key, req_hash, payload) -> IdempotencyRecord:
    return IdempotencyRecord(
        idempotency_key=key,
        review_id=review_id,
        tenant_id=ctx.tenant_id,
        caller_principal=ctx.user_id,
        request_hash=req_hash,
        response=payload,
        ttl=ttl_from_now(hours=IDEMPOTENCY_TTL_SECONDS // 3600),
        created_at=deps.clock().now_iso(),
    )


def _subject_decisions(review) -> list[dict]:
    """Per-subject outcomes for the consolidated decision event."""
    out: list[dict] = []
    for subject in review.subjects():
        key = subject.subject_key
        state = review.subject_states.get(key)
        if state is not None:
            out.append(
                {
                    "subjectKey": key,
                    "ref": subject.ref.model_dump(mode="json", by_alias=True),
                    "decision": state.decision.value,
                }
            )
    return out


def _create_change_request(repo, ctx, review, decision: Decision, now: str) -> list[str]:
    from domain.models import ChangeRequest

    from shared_utilities import new_prefixed_id

    cr = ChangeRequest(
        change_request_id=new_prefixed_id("cr"),
        review_id=review.review_id,
        tenant_id=ctx.tenant_id,
        instructions=decision.notes,
        created_by=ctx.user_id,
        created_at=now,
        updated_at=now,
    )
    repo.put_change_request(cr)
    return [cr.change_request_id]
