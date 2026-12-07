"""API-boundary Pydantic models for the Reviews service (camelCase aliases).

Requests inherit ``BaseRequest`` (``alias_generator=to_camel``, ``extra=forbid``)
so clients speak camelCase and the handlers work in snake_case. Responses
inherit ``BaseResponse`` and are emitted ``by_alias=True`` by ``json_response``,
so the wire is always camelCase. ``step_token`` is NEVER a response field
 — the review response model simply omits it.

These models translate the wire shape; the domain ``InternalModel`` entities in
``domain/models.py`` remain the storage/domain representation.
"""

from __future__ import annotations

from typing import Any, Literal

from domain.models import (
    BODY_MAX_LENGTH,
    DEFAULT_CLAIM_LEASE_MINUTES,
    DESCRIPTION_MAX_LENGTH,
    INSTRUCTIONS_MAX_LENGTH,
    MAX_ASSIGNEES,
    MAX_CHECKLIST_ITEMS,
    MAX_CLAIM_LEASE_MINUTES,
    MAX_GRACE_HOURS,
    MAX_MENTIONS_PER_COMMENT,
    MAX_QUEUE_TEAM_MEMBERS,
    MAX_QUEUE_USER_MEMBERS,
    MAX_REVISION_CYCLES,
    MAX_SLA_HOURS,
    MIN_CLAIM_LEASE_MINUTES,
    NAME_MAX_LENGTH,
    NOTES_MAX_LENGTH,
    canonical_utc,
)
from pydantic import Field, field_validator

from shared_utilities.models import BaseRequest, BaseResponse


def _dedupe(values: list[str]) -> list[str]:
    """Drop blanks and repeats, keeping first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        value = value.strip()
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


# ---------------------------------------------------------------------------
# Segment / asset sub-models
# ---------------------------------------------------------------------------


class ReviewSubjectModel(BaseRequest):
    """One review subject: an ``asset_segment`` ref plus label, provenance and pins.

    ``ref`` is validated by the shared ref parser in the domain
    model; ``provenance`` names the lane rows it was picked from; ``metadata``
    pins the lane versions the picker saw (``{"versions": {namespace: version}}``).
    """

    ref: dict[str, Any]
    label: str = ""
    provenance: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] | None = None


class ReviewAssetModel(BaseRequest):
    asset_id: str
    role: str = "primary"
    type: str | None = None
    subjects: list[ReviewSubjectModel] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Review CRUD
# ---------------------------------------------------------------------------


class CreateReviewRequest(BaseRequest):
    title: str = Field(..., min_length=1, max_length=255)
    type_id: str
    assets: list[ReviewAssetModel] = Field(default_factory=list)
    #: The queue the work lives in; omitted uses the review type's default, then General.
    queue_id: str | None = Field(default=None, min_length=1, max_length=NAME_MAX_LENGTH)
    #: Users to assign now; empty leaves the review unassigned in its queue.
    assignees: list[str] = Field(default_factory=list, max_length=MAX_ASSIGNEES * 2)
    overdue_grace_hours: float | None = Field(default=None, ge=0, le=MAX_GRACE_HOURS)
    priority: str | None = None
    due_at: str | None = None
    instructions: str = Field(default="", max_length=INSTRUCTIONS_MAX_LENGTH)
    timeout_action: str = "fail"
    allow_duplicate: bool = False

    # Service-principal creation context (workflow/agent — NFR-S4). Users never
    # send these; the authorizer resolves the principal, the route validates.
    workflow_execution_id: str | None = None
    step_token: str | None = None
    pipeline_id: str | None = None
    agent_id: str | None = None
    agent_execution_id: str | None = None
    on_behalf_of: str | None = None

    # Typed identity payloads. `purpose` defaults to "generic",
    # so every existing caller keeps working unchanged. Exactly one payload may be
    # supplied and it must match the purpose — the domain model enforces both.
    #
    # The payload is a SELF-CONTAINED COPY of the candidate artifact record, and the
    # crops it names must already be published to the derived bucket: a review can sit
    # in a queue for weeks, and pointing at the execution prefix would let the 90-day
    # pipeline-data lifecycle silently empty an unresolved review's gallery.
    purpose: str | None = None
    identity_naming: dict[str, Any] | None = None
    identity_merge: dict[str, Any] | None = None
    mode: str | None = None

    @field_validator("due_at")
    @classmethod
    def _utc_due_at(cls, value: str | None) -> str | None:
        return canonical_utc(value) if value is not None else None

    @field_validator("assignees")
    @classmethod
    def _unique_assignees(cls, value: list[str]) -> list[str]:
        """A repeated assignee produced two writes to one item in the create transaction,
        which DynamoDB rejects after the schedules already existed."""
        return _dedupe(value)


class UpdateReviewRequest(BaseRequest):
    title: str | None = Field(default=None, max_length=255)
    instructions: str | None = Field(default=None, max_length=INSTRUCTIONS_MAX_LENGTH)
    priority: str | None = None
    due_at: str | None = None

    @field_validator("due_at")
    @classmethod
    def _utc_due_at(cls, value: str | None) -> str | None:
        return canonical_utc(value) if value is not None else None


class CancelReviewRequest(BaseRequest):
    reason: str = Field(default="", max_length=NOTES_MAX_LENGTH)


class SubjectDecisionStateModel(BaseResponse):
    """Wire shape of a per-subject decision row (camelCase via aliasing).

    Typed — an untyped ``dict[str, Any]`` bypasses the alias generator and
    leaked ``decided_by``/``decided_at`` in snake_case on the detail wire.
    """

    decision: str = "undecided"
    decided_by: str | None = None
    decided_at: str | None = None


class ChecklistItemStateModel(BaseResponse):
    """Wire shape of persisted checklist state (camelCase via aliasing)."""

    item_id: str
    checked: bool = False
    checked_by: str | None = None
    checked_at: str | None = None


class ChangeRequestResponse(BaseResponse):
    """Wire shape of a ChangeRequest on the review detail read."""

    change_request_id: str
    review_id: str
    instructions: str = ""
    due_date: str | None = None
    status: str = "OPEN"
    resolved_by_revision_cycle: int | None = None
    annotation_ids: list[str] = Field(default_factory=list)
    created_by: str = ""
    created_at: str | None = None
    updated_at: str | None = None


class DecisionRecordResponse(BaseResponse):
    """Wire shape of a decision record (revision history)."""

    review_id: str
    decided_by: str
    verb: str
    notes: str = ""
    revision_cycle: int = 0
    subject_key: str | None = None
    decided_at: str | None = None
    #: The typed identity decision recorded with the verb (camelCase keys), so a
    #: consumer such as the entities apply worker can check the stored decision.
    identity_decision: dict[str, Any] | None = None


class ReviewResponse(BaseResponse):
    """Review response — ``step_token`` is intentionally absent."""

    review_id: str
    tenant_id: str
    title: str
    mode: str
    status: str
    priority: str
    type_id: str
    assets: list[ReviewAssetModel] = Field(default_factory=list)
    subject_states: dict[str, SubjectDecisionStateModel] = Field(default_factory=dict)
    subject_counts: dict[str, int] = Field(default_factory=dict)
    queue_id: str
    assignees: list[str] = Field(default_factory=list)
    unassigned: bool = False
    #: ``{userId, expiresAt}`` while a member holds the review through a claim.
    claim: dict[str, Any] | None = None
    overdue_grace_hours: float = 24.0
    completion_requirement: str = "any"
    mentioned_users: list[str] = Field(default_factory=list)
    instructions: str = ""
    due_at: str | None = None
    timeout_at: str | None = None
    timeout_action: str = "fail"
    sla_hours: float | None = None
    revision_cycle: int = 0
    checklist: list[ChecklistItemStateModel] = Field(default_factory=list)
    version: int = 0
    workflow_execution_id: str | None = None
    callback_delivered_at: str | None = None
    pipeline_id: str | None = None
    agent_id: str | None = None
    agent_execution_id: str | None = None
    created_by: str = ""
    created_by_type: str = "user"
    on_behalf_of: str | None = None
    # Decision provenance (stamped by the finalizing transaction / timeout worker).
    decided_by: str | None = None
    decision: str | None = None
    is_overdue: bool = False
    needs_staffing: bool = False
    # Lifecycle and audit state the frontend declares. Without these the
    # response model silently dropped them, so no client could show when a deferred
    # review returns, why one was cancelled, that it timed out, or that it was redacted.
    sla_breached_at: str | None = None
    cancel_reason: str | None = None
    timed_out: bool = False
    timeout_result: str | None = None
    identity_deferred_until: str | None = None
    identity_deferred_reason: str | None = None
    identity_deferred_by: str | None = None
    # identity_redactions stays off the wire: exposing it is an open owner decision (deferred).
    created_at: str | None = None
    updated_at: str | None = None
    # Typed identity payloads. Stored by the create route and
    # carried on the domain model, but they were never PROJECTED here — so
    # `GET /reviews/{id}` returned a review whose `purpose` read as generic and whose
    # `identityNaming` was absent, and the identity review workspace had nothing to
    # render.
    #
    # `frontend/src/features/review/types/review.ts` declares both and documents
    # `identityNaming` as "present iff purpose === 'identity.naming'", which is the
    # contract this restores. `step_token` stays absent — that is the workflow's
    # resume handle, not a reviewer's business.
    purpose: str | None = None
    identity_naming: dict[str, Any] | None = None
    identity_merge: dict[str, Any] | None = None
    #: person-faces present iff ``purpose == "identity.proposal"``.
    identity_proposal: dict[str, Any] | None = None
    # Detail-read includes (PRD API surface: "incl. assignments, checklist state,
    # revision history"). Populated by GET /reviews/{id} only; None on lists.
    change_requests: list[ChangeRequestResponse] | None = None
    decisions: list[DecisionRecordResponse] | None = None
    #: What the CALLER may do on this review (detail read only): ``{decide, skip,
    #: reassign}`` each ``{allowed, reason}``. Drives disabled-with-reason controls;
    #: the routes stay authoritative (domain/capabilities.py).
    viewer: dict[str, dict[str, Any]] | None = None


# ---------------------------------------------------------------------------
# Decision / reassign / skip / resubmit
# ---------------------------------------------------------------------------


class DecisionChecklistItemIn(BaseRequest):
    """Checklist state submitted with a decision (wire: ``itemId``/``checked``).

    Typed (not a bare dict) so BaseRequest's camelCase aliasing applies —
    an untyped ``list[dict]`` left ``itemId`` unmapped and every checklist-
    carrying decision failed 400 ``item_id: Field required``.
    """

    item_id: str
    checked: bool = False


class DecisionRequest(BaseRequest):
    decision: str
    notes: str = Field(default="", max_length=NOTES_MAX_LENGTH)
    subject_key: str | None = None
    checklist: list[DecisionChecklistItemIn] | None = Field(
        default=None, max_length=MAX_CHECKLIST_ITEMS
    )
    #: Structured identity outcome. REQUIRED on a review whose
    #: purpose is an identity purpose, and REFUSED on one whose purpose is not — the
    #: route enforces both. Identity reviews do not resolve through the generic
    #: approve/reject vocabulary, so `decision` still carries a verb (for the status
    #: machine and the queue) while `identityDecision` carries what was actually
    #: concluded and what the pipeline acts on.
    identity_decision: dict[str, Any] | None = None


class IdentityRedactionRequest(BaseRequest):
    """Body for ``POST /reviews/identity/redact`` — the erasure worker's route.

    Routed per ASSET rather than per entity, and that is a consequence of the reviews
    table having exactly two GSIs (assignee and asset) with a documented prohibition on
    more. The erasure worker already enumerates the entity's assets from the rollup
    ledger, so the asset-scoped index is reachable and the entity-scoped one it would
    otherwise want does not need to exist.

    ``erasureId`` is required: a redaction is only ever performed as a step of a
    specific erasure, and the id is what makes the action attributable afterwards to a
    request somebody made rather than to a process nobody can name.
    """

    asset_id: str = Field(..., min_length=1)
    entity_id: str = Field(..., min_length=1)
    erasure_id: str = Field(..., min_length=1)


class IdentityRedactionResponse(BaseResponse):
    """What the redaction did, in the shape the erasure worker's client expects."""

    reviews_redacted: int = 0
    reviews_cancelled: int = 0
    review_ids: list[str] = Field(default_factory=list)


class ReassignRequest(BaseRequest):
    """Replace the assignees in one step; an empty list returns the review to its queue."""

    assignees: list[str] = Field(default_factory=list, max_length=MAX_ASSIGNEES)
    expected_version: int | None = None

    @field_validator("assignees")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        return _dedupe(value)


class MoveRequest(BaseRequest):
    queue_id: str = Field(..., min_length=1, max_length=NAME_MAX_LENGTH)
    expected_version: int | None = None


class SkipRequest(BaseRequest):
    reason: str = Field(..., min_length=1, max_length=NOTES_MAX_LENGTH)


class ResubmitRequest(BaseRequest):
    notes: str = Field(default="", max_length=NOTES_MAX_LENGTH)


class UpdateChecklistRequest(BaseRequest):
    """Persisted checklist ticks — full-state replace per save."""

    checklist: list[DecisionChecklistItemIn] = Field(
        default_factory=list, max_length=MAX_CHECKLIST_ITEMS
    )


# ---------------------------------------------------------------------------
# Annotations / Comments
# ---------------------------------------------------------------------------


class FrameContextModel(BaseRequest):
    frame_rate: float | None = None
    frame_rate_mode: str | None = None
    drop_frame: bool | None = None


class CreateAnnotationRequest(BaseRequest):
    """``POST /reviews/{id}/annotations``.

    ``extent`` is the shared extent — ``{"kind": "time_range", "timeRange": …}``,
    ``time_point``, ``region`` (with ``frameTime`` on video) or ``page_range`` —
    validated by the shared parser. Required for ``TIMECODE`` and ``REGION``
    comment types; refused on ``ASSET``.
    """

    comment_type: str
    body: str = Field(default="", max_length=BODY_MAX_LENGTH)
    subject_key: str | None = None
    extent: dict[str, Any] | None = None
    frame_context: FrameContextModel | None = None


class UpdateAnnotationRequest(BaseRequest):
    body: str | None = Field(default=None, max_length=BODY_MAX_LENGTH)
    status: str | None = None


class CreateCommentRequest(BaseRequest):
    body: str = Field(..., min_length=1, max_length=BODY_MAX_LENGTH)
    parent_comment_id: str | None = None
    mentions: list[str] = Field(default_factory=list)

    @field_validator("mentions")
    @classmethod
    def _bounded_mentions(cls, value: list[str]) -> list[str]:
        """Dedupe, then cap: mentions grow the review item unboundedly."""
        mentions = _dedupe(value)
        if len(mentions) > MAX_MENTIONS_PER_COMMENT:
            raise ValueError(f"at most {MAX_MENTIONS_PER_COMMENT} distinct mentions per comment")
        return mentions


class UpdateCommentRequest(BaseRequest):
    body: str = Field(..., min_length=1, max_length=BODY_MAX_LENGTH)


# ---------------------------------------------------------------------------
# Queues / Types
# ---------------------------------------------------------------------------


class QueueRequest(BaseRequest):
    """Create or replace a queue. ``expectedVersion`` is required on update."""

    queue_id: str | None = Field(default=None, min_length=1, max_length=NAME_MAX_LENGTH)
    name: str = Field(..., min_length=1, max_length=NAME_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)
    claim_lease_minutes: int = Field(
        default=DEFAULT_CLAIM_LEASE_MINUTES, ge=MIN_CLAIM_LEASE_MINUTES, le=MAX_CLAIM_LEASE_MINUTES
    )
    overdue_grace_hours: float | None = Field(default=None, ge=0, le=MAX_GRACE_HOURS)
    expected_version: int | None = None


class QueueMemberModel(BaseRequest):
    kind: Literal["user", "team"]
    id: str = Field(..., min_length=1, max_length=NAME_MAX_LENGTH)


class QueueMembersRequest(BaseRequest):
    """Replace a queue's members as a set, conditional on the queue's version."""

    members: list[QueueMemberModel] = Field(
        default_factory=list, max_length=MAX_QUEUE_USER_MEMBERS + MAX_QUEUE_TEAM_MEMBERS
    )
    expected_version: int


class FilterCriteriaModel(BaseRequest):
    review_types: list[str] = Field(default_factory=list)
    priorities: list[str] = Field(default_factory=list)
    queue_ids: list[str] = Field(default_factory=list)
    statuses: list[str] = Field(default_factory=list)
    assignee: Literal["any", "me", "unassigned"] = "any"


class FilterRequest(BaseRequest):
    name: str = Field(..., min_length=1, max_length=NAME_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)
    criteria: FilterCriteriaModel = Field(default_factory=FilterCriteriaModel)
    visibility: Literal["private", "shared"] = "private"
    expected_version: int | None = None


class ChecklistItemModel(BaseRequest):
    id: str = Field(..., min_length=1, max_length=NAME_MAX_LENGTH)
    label: str = Field(..., min_length=1, max_length=NAME_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)
    required: bool = False


class ReviewTypeRequest(BaseRequest):
    type_id: str | None = None
    name: str = Field(..., min_length=1, max_length=NAME_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)
    # A non-positive SLA put every due date in the past, so creation failed or timed out
    # at once; an empty decision list made the type undecidable.
    default_sla_hours: float = Field(default=24.0, gt=0, le=MAX_SLA_HOURS)
    default_priority: str = "normal"
    allowed_decisions: list[str] = Field(
        default_factory=lambda: ["approve", "reject", "request_changes"], min_length=1
    )
    requires_checklist: bool = False
    checklist_items: list[ChecklistItemModel] = Field(
        default_factory=list, max_length=MAX_CHECKLIST_ITEMS
    )
    max_revision_cycles: int = Field(default=10, ge=1, le=MAX_REVISION_CYCLES)
    default_queue_id: str | None = Field(default=None, min_length=1, max_length=NAME_MAX_LENGTH)
    overdue_grace_hours: float | None = Field(default=None, ge=0, le=MAX_GRACE_HOURS)
    is_active: bool = True
