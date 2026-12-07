"""Review Service domain models — pure Python, NO AWS imports.

Entities are ``InternalModel``-based (snake_case, ``extra="ignore"``) so the
infra layer can hydrate them straight from snake_case-keyed DynamoDB items via
``Model.model_validate(item)`` — structural keys (``PK``/``SK``/``GSI*``) are
dropped by the base config. API JSON is camelCase; the API layer (IMPL-3) owns
that translation via response models.

Covers subjects, duplicates, per-segment decisions, statuses, the data
model (key shapes, sparse rows), limits, sparse membership rows, segments,
the canonical annotation schema and the forward-compat reservations.
"""

from __future__ import annotations

import os
from enum import StrEnum
from typing import Any

from domain.identity import (
    IdentityMergePayload,
    IdentityNamingPayload,
    IdentityProposalPayload,
    ReviewPurpose,
    is_identity_purpose,
)
from pydantic import Field, model_validator

from shared_utilities.models import InternalModel
from shared_utilities.refs import (
    AssetSegmentRef,
    Extent,
    MetadataSelection,
    Provenance,
    ref_key,
)

# ---------------------------------------------------------------------------
# Limits (enforced here and at the API edge with 422 LIMIT_EXCEEDED)
# ---------------------------------------------------------------------------

#: Subjects a review may carry across its asset entries. Deploy-config
#: ``max_review_subjects``, read from the Lambda environment.
MAX_REVIEW_SUBJECTS = int(os.environ.get("MAX_REVIEW_SUBJECTS", "500"))
MAX_ASSIGNEES = 50
MAX_ANNOTATIONS_PER_REVIEW = 1000
MAX_COMMENTS_PER_ANNOTATION = 100
MAX_CHECKLIST_ITEMS = 50
MAX_COMMENT_DEPTH = 3
MAX_QUEUES_PER_TENANT = 100
MAX_FILTERS_PER_OWNER = 100
MAX_QUEUE_USER_MEMBERS = 100
MAX_QUEUE_TEAM_MEMBERS = 50
DEFAULT_CLAIM_LEASE_MINUTES = 30
MIN_CLAIM_LEASE_MINUTES = 5
MAX_CLAIM_LEASE_MINUTES = 480
DEFAULT_OVERDUE_GRACE_HOURS = 24.0
MAX_GRACE_HOURS = 720.0
DEFAULT_MAX_REVISION_CYCLES = 10
TITLE_MAX_LENGTH = 255

# Free-text and list limits at the API edge. Counted in characters,
# so a worst-case 4-byte UTF-8 payload still fits DynamoDB's 400 KB item, EventBridge's
# 256 KB entry and the Step Functions callback output.
NOTES_MAX_LENGTH = 16_000  # decision notes, skip / cancel / resubmit reasons
INSTRUCTIONS_MAX_LENGTH = 64_000
BODY_MAX_LENGTH = 32_000  # annotation and comment bodies (each its own item)
DESCRIPTION_MAX_LENGTH = 4_000
NAME_MAX_LENGTH = 255
MAX_MENTIONS_PER_COMMENT = 50
#: The SLA a review type may declare, in hours (one year).
MAX_SLA_HOURS = 8_760
MAX_REVISION_CYCLES = 100


def canonical_utc(value: str) -> str:
    """Normalise an ISO-8601 instant to fixed-width UTC ``YYYY-MM-DDTHH:MM:SSZ``.

    The instant must carry a timezone. Stored instants are compared as strings (GSI2 sort
    keys, projection sort) and turned into Scheduler ``at()`` expressions in UTC, so an
    offset left in place scheduled the wrong wall-clock time and a naive value crashed
    the workers comparing it with an aware clock.
    """
    from datetime import UTC, datetime

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(f"{value!r} is not an ISO-8601 instant") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{value!r} must include a timezone (for example a trailing Z)")
    return parsed.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


# Idempotency record TTL — 24h.
IDEMPOTENCY_TTL_SECONDS = 24 * 60 * 60


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class ReviewMode(StrEnum):
    """Structural shape of a review. the first release ships ``single`` only."""

    SINGLE = "single"
    # comparison/batch reserved for a later release — no schema migration required.
    COMPARISON = "comparison"
    BATCH = "batch"


class Priority(StrEnum):
    """Review priority.

    Priority is stored as an ordinal (``P0``..``P3``) wherever it appears in a
    DynamoDB key, because the priority *words* sort wrong lexically (§Data
    Model). ``urgent`` is the most urgent (``P0``) and sorts first.
    """

    URGENT = "urgent"
    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"

    @property
    def ordinal(self) -> str:
        """The ``P0``..``P3`` sort ordinal used in the GSI2 SK."""
        return {
            Priority.URGENT: "P0",
            Priority.HIGH: "P1",
            Priority.NORMAL: "P2",
            Priority.LOW: "P3",
        }[self]

    @property
    def sla_multiplier(self) -> float:
        """Due-date multiplier applied to ``default_sla_hours``."""
        return {
            Priority.URGENT: 0.25,
            Priority.HIGH: 0.5,
            Priority.NORMAL: 1.0,
            Priority.LOW: 1.5,
        }[self]


class ReviewStatus(StrEnum):
    """Review lifecycle status.

    ``partially_approved`` is the mixed aggregate of per-segment decisions
    (active in P1); segmentless reviews never produce it. Terminal
    states: approved, rejected, partially_approved, timed_out, cancelled.
    ``changes_requested`` is non-terminal (resubmission returns to ``pending``)
    but still *finalizes* the cycle's decision.
    """

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    APPROVED = "approved"
    REJECTED = "rejected"
    PARTIALLY_APPROVED = "partially_approved"
    CHANGES_REQUESTED = "changes_requested"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class DecisionVerb(StrEnum):
    """Decision verbs submitted by a reviewer.

    ``accepted_with_notes`` is a reserved-but-rejected enum value
    (forward-compat): the P1 API rejects it with 422 ``INVALID_DECISION``.
    """

    APPROVE = "approve"
    REJECT = "reject"
    REQUEST_CHANGES = "request_changes"
    # Reserved for a later release — the P1 API rejects this verb.
    ACCEPTED_WITH_NOTES = "accepted_with_notes"


class RowState(StrEnum):
    """Assignment-row lifecycle state.

    A row carries GSI2 keys only while ``active``. On a decision-finalizing
    transition the row's GSI2 keys are dropped and ``row_state`` moves to a
    closed value; the row persists on the base table for audit.
    """

    ACTIVE = "active"
    DONE = "done"
    SKIPPED = "skipped"
    SUPERSEDED = "superseded"
    REASSIGNED = "reassigned"


class AssignmentType(StrEnum):
    """What an assignment row names.

    Every review has one ``QUEUE`` row (the queue its work lives in) and one ``USER``
    row per assignee. Teams are not assignees: they reach work as queue members.
    """

    USER = "user"
    QUEUE = "queue"


class CompletionRequirement(StrEnum):
    """Multi-reviewer completion rule. Fixed to ``any`` in the first release."""

    ANY = "any"
    # all/majority reserved for a later release.
    ALL = "all"
    MAJORITY = "majority"


class CommentType(StrEnum):
    """Annotation comment type (canonical schema)."""

    ASSET = "ASSET"
    TIMECODE = "TIMECODE"
    REGION = "REGION"


class AnnotationStatus(StrEnum):
    """Per-annotation resolution status."""

    OPEN = "OPEN"
    RESOLVED = "RESOLVED"


class ChangeRequestStatus(StrEnum):
    """ChangeRequest status."""

    OPEN = "OPEN"
    RESOLVED = "RESOLVED"


class SubjectDecision(StrEnum):
    """Per-subject decision state (one row per subject)."""

    UNDECIDED = "undecided"
    APPROVED = "approved"
    REJECTED = "rejected"


class CreatedByType(StrEnum):
    """Creator attribution type."""

    USER = "user"
    WORKFLOW = "workflow"
    AGENT = "agent"
    SYSTEM = "system"


class PrincipalKind(StrEnum):
    """Typed principal kind. the first release is ``INTERNAL``; ``EXTERNAL`` is the
    reserved shape for Portals reviewers."""

    INTERNAL = "INTERNAL"
    EXTERNAL = "EXTERNAL"


class TimeoutAction(StrEnum):
    """Timeout action applied when a review times out. ``escalate`` P2."""

    AUTO_APPROVE = "auto_approve"
    AUTO_REJECT = "auto_reject"
    FAIL = "fail"


ACCEPTED_DECISION_VERBS: frozenset[DecisionVerb] = frozenset(
    {DecisionVerb.APPROVE, DecisionVerb.REJECT, DecisionVerb.REQUEST_CHANGES}
)


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


class ReviewSubject(InternalModel):
    """A subject of a review: an asset segment named by a platform ref.

    ``ref`` is an ``asset_segment`` ref — the owning asset plus a shared ``Extent``
    (time range, time point, page range or region-at-frame) — so a review subject,
    a comment subject and a pipeline subject are the same thing. ``subject_key`` is
    its canonical identity: the per-subject decision row is keyed by it, and so are
    annotations that back-reference a subject. ``provenance`` says which lane rows
    the subject was picked from (never identity); ``metadata`` pins the lane
    versions the picker saw, so the reviewer decides on exactly those rows.

    Identity review (PersonaIdentity) stays flat: a subject occurrence is a
    ``time_range`` subject for the track plus ``region`` subjects with ``frameTime``
    for its frames — no composite extent.
    """

    ref: AssetSegmentRef
    label: str = ""
    provenance: list[Provenance] = Field(default_factory=list)
    metadata: MetadataSelection | None = None

    @property
    def subject_key(self) -> str:
        return ref_key(self.ref)

    @property
    def extent(self) -> Extent:
        return self.ref.extent


class ReviewAsset(InternalModel):
    """An asset subject of a review.

    The first release enforces exactly one asset per review; the list shape is structural
    for a later release comparison/batch modes.
    """

    asset_id: str
    role: str = "primary"
    type: str | None = None
    subjects: list[ReviewSubject] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_subjects(self) -> ReviewAsset:
        # The subject COUNT cap is a per-review creation rule (services.
        # check_review_subject_cap), not a model invariant: a stored review must stay
        # loadable if the deploy-time limit is later lowered.
        seen: set[str] = set()
        for subject in self.subjects:
            if subject.ref.asset_id != self.asset_id:
                raise ValueError(
                    f"subject {subject.subject_key!r} names asset {subject.ref.asset_id!r}, "
                    f"not this entry's {self.asset_id!r}"
                )
            key = subject.subject_key
            if key in seen:
                raise ValueError(f"duplicate subject {key!r}")
            seen.add(key)
        return self


class Principal(InternalModel):
    """Typed principal. ``portal_id`` is null for internal principals."""

    kind: PrincipalKind = PrincipalKind.INTERNAL
    id: str
    portal_id: str | None = None


class SubjectDecisionState(InternalModel):
    """One subject's decision — its own ``SUBJECT#{subject_key}`` row.

    Moved OUT of the review item: a review of a long transcript with one subject per
    row would otherwise approach DynamoDB's item-size limit. The row is written once
    (conditional, first-decision-wins) and the review item keeps aggregate counts.
    """

    decision: SubjectDecision = SubjectDecision.UNDECIDED
    decided_by: str | None = None
    decided_at: str | None = None


class SubjectCounts(InternalModel):
    """Aggregate per-subject decision counts kept on the review item."""

    total: int = 0
    decided: int = 0
    approved: int = 0
    rejected: int = 0


class ChecklistItemState(InternalModel):
    """Per-item checklist state persisted on the review."""

    item_id: str
    checked: bool = False
    checked_by: str | None = None
    checked_at: str | None = None


class ChecklistItem(InternalModel):
    """A review-type checklist item definition."""

    id: str
    label: str
    description: str = ""
    required: bool = False


# ---------------------------------------------------------------------------
# Entities
# ---------------------------------------------------------------------------


class Review(InternalModel):
    """The review aggregate (the ``METADATA`` item, §Data Model).

    ``version`` is the optimistic-locking guard used by decision writes
    and the LWW guard for the search projection. ``step_token`` is a
    bearer credential — repositories strip it from every API response and the
    event publisher hard-codes it to ``null``.
    """

    review_id: str
    tenant_id: str
    title: str = Field(..., max_length=TITLE_MAX_LENGTH)
    mode: ReviewMode = ReviewMode.SINGLE
    status: ReviewStatus = ReviewStatus.PENDING
    priority: Priority = Priority.NORMAL
    type_id: str

    # Typed payloads (PersonaIdentity). ``purpose`` is the discriminator and
    # defaults to GENERIC so every review written before this contract keeps hydrating
    # — GENERIC means "no typed payload", not "unknown". At most one payload is
    # populated, and it must match the purpose (validated below): a naming payload on a
    # merge review would render the wrong workspace against real data.
    purpose: ReviewPurpose = ReviewPurpose.GENERIC
    identity_naming: IdentityNamingPayload | None = None
    identity_merge: IdentityMergePayload | None = None
    #: person-faces one entities-domain identity proposal (``identity.proposal``).
    identity_proposal: IdentityProposalPayload | None = None

    assets: list[ReviewAsset] = Field(default_factory=list)
    #: Aggregate counts over the ``SUBJECT#`` rows, kept on the item.
    subject_counts: SubjectCounts = Field(default_factory=SubjectCounts)
    #: Per-subject decisions, HYDRATED from the ``SUBJECT#{key}`` rows by the repository
    #: on read; never written on the review item (``_review_item`` excludes it).
    subject_states: dict[str, SubjectDecisionState] = Field(default_factory=dict)

    #: The queue this review's work lives in. Required.
    queue_id: str
    #: Users the review is assigned to: named by the producer, or the claim holder.
    #: Empty means the review is waiting, unassigned, in its queue.
    assignees: list[str] = Field(default_factory=list)
    #: The member holding the review through a claim, and when the claim lapses. A
    #: claimed review has exactly that one assignee; a producer-assigned review has none.
    claim_user_id: str | None = None
    claim_expires_at: str | None = None
    #: Hours after ``due_at`` before the timeout action applies.
    overdue_grace_hours: float = 24.0
    completion_requirement: CompletionRequirement = CompletionRequirement.ANY

    mentioned_users: list[str] = Field(default_factory=list)
    instructions: str = ""

    due_at: str | None = None
    timeout_at: str | None = None
    timeout_action: TimeoutAction = TimeoutAction.FAIL
    sla_hours: float | None = None

    revision_cycle: int = 0
    checklist: list[ChecklistItemState] = Field(default_factory=list)
    version: int = 0

    # Workflow — token custody.
    workflow_execution_id: str | None = None
    step_token: str | None = None
    callback_delivered_at: str | None = None
    pipeline_id: str | None = None

    # Agent.
    agent_id: str | None = None
    agent_execution_id: str | None = None

    # Attribution.
    created_by: str = ""
    created_by_type: CreatedByType = CreatedByType.USER
    on_behalf_of: str | None = None

    # Decision provenance — stamped onto the METADATA item by the finalizing
    # decision transaction (human path) and the timeout worker (auto path) so
    # detail responses and the projection can render "decided by X"
    # projection contract "decidedBy/decision when terminal").
    decided_by: str | None = None
    decision: str | None = None

    # Worker-written lifecycle flags. These MUST live on the model: they are
    # written directly to the item by the SLA/skip/cancel paths, and a field
    # the model can't carry is silently dropped on every hydration (audit M4)
    # — leaving the wire/projection permanently null.
    is_overdue: bool = False
    #: Unassigned, and its queue has no members: nobody can pick it up.
    needs_staffing: bool = False
    sla_breached_at: str | None = None
    cancel_reason: str | None = None
    # Written by the timeout worker; carried so backend reads keep them.
    timed_out: bool = False
    timeout_result: str | None = None

    # scheduler fencing refs (opaque; no unit may parse them).
    timeout_schedule_ref: str | None = None
    sla_schedule_ref: str | None = None

    # Identity deferral (PersonaIdentity). Written by a `defer` identity decision,
    # which is the one identity outcome that does NOT resolve the review. On the model
    # rather than left to the item because a field the model cannot carry is silently
    # dropped on every hydration — the same audit finding as the worker-written flags
    # above, and here it would mean a deferred review with no visible revisit clock.
    identity_deferred_until: str | None = None
    identity_deferred_reason: str | None = None
    identity_deferred_by: str | None = None

    # Erasure redaction trail. Appended by POST /reviews/identity/redact so an
    # auditor can see that evidence was removed, by which erasure, and when — the
    # counterpart to the payload's cleared fields, which by design say nothing.
    identity_redactions: list[dict[str, Any]] = Field(default_factory=list)

    created_at: str | None = None
    updated_at: str | None = None

    @model_validator(mode="after")
    def _seed_subject_total(self) -> Review:
        """``subject_counts.total`` always equals the declared subjects.

        Seeded here rather than at every construction site so a review built by the
        creation service, a worker or a test carries the right total before its first
        decision; the decided/approved/rejected counters are advanced by the repository.
        """
        total = len(self.subject_keys())
        # Subjects live in their own rows and are attached only by a
        # hydrating read; an item read without them keeps the total it was stored with.
        if total and self.subject_counts.total != total:
            self.subject_counts = self.subject_counts.model_copy(update={"total": total})
        return self

    @property
    def is_unassigned(self) -> bool:
        """Waiting in its queue with nobody on it."""
        return not self.assignees

    def claim_is_live(self, now_iso: str) -> bool:
        """A claim that has not lapsed (ISO-8601 UTC strings compare in time order)."""
        return bool(
            self.claim_user_id and self.claim_expires_at and self.claim_expires_at > now_iso
        )

    @property
    def is_segmented(self) -> bool:
        """A review is segmented when it has subjects.

        Read off the stored total as well as the hydrated subjects, so a review loaded
        without its subject rows (a list or index read) still reports it.
        """
        return self.subject_counts.total > 0 or any(asset.subjects for asset in self.assets)

    @property
    def is_identity_review(self) -> bool:
        """Whether deciding this review additionally requires ``reviews.identity:decide``.

        Derived from ``purpose`` rather than stored, so it cannot drift from the payload
        it gates. A reviewer may legitimately hold ``reviews:decide`` for ordinary
        approvals without gaining the authority to put a person's name onto content
        (PersonaIdentity).
        """
        return is_identity_purpose(self.purpose)

    @property
    def identity_payload(
        self,
    ) -> IdentityNamingPayload | IdentityMergePayload | IdentityProposalPayload | None:
        """Whichever typed payload this review's purpose selects."""
        if self.purpose == ReviewPurpose.IDENTITY_NAMING:
            return self.identity_naming
        if self.purpose == ReviewPurpose.IDENTITY_MERGE:
            return self.identity_merge
        if self.purpose == ReviewPurpose.IDENTITY_PROPOSAL:
            return self.identity_proposal
        return None

    @model_validator(mode="after")
    def _validate_purpose(self) -> Review:
        """The payload must match the purpose, and the mode must match both.

        Three rules, each closing a way the review would render or decide wrongly
        against real data rather than fail:

        1. An identity purpose REQUIRES its payload. A naming review with no payload is
           a workspace with nothing to show and no way to say why.
        2. A payload for the OTHER purpose is refused, not ignored.
        3. ``identity.merge`` requires ``comparison`` mode with exactly two asset
           contexts — it is the first real consumer of the reserved mode, and the
           The first release "exactly one asset" rule becomes per-purpose rather than global.
        """
        expected = {
            ReviewPurpose.IDENTITY_NAMING: self.identity_naming,
            ReviewPurpose.IDENTITY_MERGE: self.identity_merge,
            # Zero or more assets (person-faces): the hour asset of a voice
            # proposal when known; a name.variant may have none.
            ReviewPurpose.IDENTITY_PROPOSAL: self.identity_proposal,
        }
        if self.purpose in expected and expected[self.purpose] is None:
            raise ValueError(
                f"purpose {self.purpose.value!r} requires its typed payload; a review "
                "with no payload is a workspace with nothing to show"
            )
        wrong = [
            name
            for name, payload, owner in (
                ("identityNaming", self.identity_naming, ReviewPurpose.IDENTITY_NAMING),
                ("identityMerge", self.identity_merge, ReviewPurpose.IDENTITY_MERGE),
                ("identityProposal", self.identity_proposal, ReviewPurpose.IDENTITY_PROPOSAL),
            )
            if payload is not None and self.purpose != owner
        ]
        if wrong:
            raise ValueError(
                f"purpose {self.purpose.value!r} does not carry {', '.join(wrong)}; a "
                "mismatched payload would render the wrong workspace against real data"
            )
        if self.purpose == ReviewPurpose.IDENTITY_MERGE and self.mode != ReviewMode.COMPARISON:
            raise ValueError(
                "purpose 'identity.merge' requires mode 'comparison' — the decision "
                "applies to the pair, and single mode has nowhere to put the second side"
            )
        return self

    def subjects(self) -> list[ReviewSubject]:
        """All declared subjects across asset entries (order preserved)."""
        return [subject for asset in self.assets for subject in asset.subjects]

    def subject_keys(self) -> list[str]:
        """All declared subject keys across asset entries (order preserved)."""
        return [subject.subject_key for subject in self.subjects()]

    def subject(self, subject_key: str) -> ReviewSubject | None:
        for candidate in self.subjects():
            if candidate.subject_key == subject_key:
                return candidate
        return None


class AssignmentRow(InternalModel):
    """Sparse membership fact.

    Carries ``gsi2_pk``/``gsi2_sk`` + ``row_state=active`` only while open; on a
    decision-finalizing transition the GSI2 keys are removed (sparse drop-out)
    and ``row_state`` moves to a closed value. The row persists on the base
    table for audit either way.
    """

    review_id: str
    tenant_id: str
    assignee_id: str
    assignee_type: AssignmentType
    row_state: RowState = RowState.ACTIVE
    revision_cycle: int = 0
    assigned_at: str | None = None
    assigned_by: str | None = None
    closed_at: str | None = None
    # Present only while the row is open (sparse GSI2 membership).
    gsi2_pk: str | None = None
    gsi2_sk: str | None = None

    @property
    def is_open(self) -> bool:
        """A row is open iff it is ``active`` AND still carries GSI2 keys."""
        return self.row_state == RowState.ACTIVE and self.gsi2_pk is not None


class Decision(InternalModel):
    """An immutable decision record.

    ``subject_key`` is set when the decision was subject-scoped.
    """

    review_id: str
    tenant_id: str
    decided_by: str
    decided_by_principal: Principal | None = None
    verb: DecisionVerb
    notes: str = ""
    revision_cycle: int = 0
    subject_key: str | None = None
    checklist_snapshot: list[ChecklistItemState] = Field(default_factory=list)
    decided_at: str | None = None
    #: The structured identity outcome, when this decision resolved an identity review
    #: (PersonaIdentity). Stored as the already-serialized payload the workflow
    #: callback carries, because that is the only consumer and re-validating it on read
    #: would let a model change silently alter a decision a human already made.
    #:
    #: Persisted so the callback RE-DRIVE can rebuild the exact payload
    #: ``_finalize`` sent. Without it the re-drive resumed an identity review with a
    #: payload carrying no ``identityDecision`` at all — the pipeline's post-review step
    #: would then act on a decision that says nothing, which is the decision/effect drift
    #: the typed callback exists to prevent.
    identity_decision: dict[str, Any] | None = None


class FrameContext(InternalModel):
    """Frame-accurate positioning context for video annotations."""

    frame_rate: float | None = None
    frame_rate_mode: str | None = None
    drop_frame: bool | None = None


class Annotation(InternalModel):
    """Canonical annotation.

    Review annotations keep their own lifecycle (status, change requests, decision
    semantics) — they are not generic comments. Their POSITION is the shared
    ``Extent``: ``time_range`` for a timecode span, ``time_point`` for a frame,
    ``region`` (with ``frameTime`` on video) for a box, ``page_range`` for a page.
    An ``ASSET`` comment type has no extent. ``subject_key`` is an optional
    back-reference to a review subject; out-of-subject placement warns but never
    blocks (enforced at the route).
    """

    annotation_id: str
    review_id: str
    tenant_id: str
    comment_type: CommentType
    author: Principal
    body: str = ""
    status: AnnotationStatus = AnnotationStatus.OPEN
    revision_cycle: int = 0
    subject_key: str | None = None

    extent: Extent | None = None
    frame_context: FrameContext | None = None

    created_at: str | None = None
    updated_at: str | None = None


class Comment(InternalModel):
    """A threaded comment on an annotation (depth ≤ 3)."""

    comment_id: str
    annotation_id: str
    tenant_id: str
    author: Principal
    body: str = ""
    parent_comment_id: str | None = None
    depth: int = Field(default=0, ge=0, le=MAX_COMMENT_DEPTH)
    mentions: list[str] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class ChangeRequest(InternalModel):
    """A first-class change request created by ``request_changes``."""

    change_request_id: str
    review_id: str
    tenant_id: str
    instructions: str = ""
    due_date: str | None = None
    status: ChangeRequestStatus = ChangeRequestStatus.OPEN
    resolved_by_revision_cycle: int | None = None
    annotation_ids: list[str] = Field(default_factory=list)
    created_by: str = ""
    created_at: str | None = None
    updated_at: str | None = None


class ReviewType(InternalModel):
    """A tenant-scoped review type."""

    type_id: str
    tenant_id: str
    name: str
    description: str = ""
    default_sla_hours: float = 24.0
    default_priority: Priority = Priority.NORMAL
    allowed_decisions: list[DecisionVerb] = Field(
        default_factory=lambda: [
            DecisionVerb.APPROVE,
            DecisionVerb.REJECT,
            DecisionVerb.REQUEST_CHANGES,
        ]
    )
    requires_checklist: bool = False
    checklist_items: list[ChecklistItem] = Field(default_factory=list)
    max_revision_cycles: int = DEFAULT_MAX_REVISION_CYCLES
    #: Queue a review of this type goes to when its producer names none.
    default_queue_id: str | None = None
    #: Overdue grace for this type; None defers to the queue, then 24 h.
    overdue_grace_hours: float | None = Field(default=None, ge=0, le=MAX_GRACE_HOURS)
    is_system: bool = False
    is_active: bool = True
    created_at: str | None = None
    updated_at: str | None = None

    @model_validator(mode="after")
    def _validate_checklist(self) -> ReviewType:
        if len(self.checklist_items) > MAX_CHECKLIST_ITEMS:
            raise ValueError(f"at most {MAX_CHECKLIST_ITEMS} checklist items allowed per type")
        return self


class Queue(InternalModel):
    """Where a review's work lives.

    Members (users and teams) are separate rows (:class:`QueueMember`), so a member change
    is one row and never touches reviews. Members and admins see the queue; deciding a
    review also needs ``reviews:decide``. ``version`` guards every update.
    """

    queue_id: str
    tenant_id: str
    name: str = Field(..., min_length=1, max_length=NAME_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)
    #: Minutes a claim lasts without activity from its holder.
    claim_lease_minutes: int = Field(
        default=DEFAULT_CLAIM_LEASE_MINUTES, ge=MIN_CLAIM_LEASE_MINUTES, le=MAX_CLAIM_LEASE_MINUTES
    )
    #: Overdue grace for reviews in this queue; None defers to the review type, then 24 h.
    overdue_grace_hours: float | None = Field(default=None, ge=0, le=MAX_GRACE_HOURS)
    is_system: bool = False
    version: int = 0
    created_at: str | None = None
    updated_at: str | None = None


class QueueMemberKind(StrEnum):
    """What a queue member row names."""

    USER = "user"
    TEAM = "team"


class QueueMember(InternalModel):
    """One user or team allowed to see and work a queue's reviews."""

    queue_id: str
    tenant_id: str
    member_id: str
    kind: QueueMemberKind
    added_by: str | None = None
    added_at: str | None = None


class FilterAssignee(StrEnum):
    """Which assignment a filter matches."""

    ANY = "any"
    ME = "me"
    UNASSIGNED = "unassigned"


class FilterVisibility(StrEnum):
    """Who sees a saved filter."""

    PRIVATE = "private"
    SHARED = "shared"


class FilterCriteria(InternalModel):
    """What a saved filter matches. Empty lists match everything."""

    review_types: list[str] = Field(default_factory=list)
    priorities: list[Priority] = Field(default_factory=list)
    queue_ids: list[str] = Field(default_factory=list)
    statuses: list[ReviewStatus] = Field(default_factory=list)
    assignee: FilterAssignee = FilterAssignee.ANY


class Filter(InternalModel):
    """A saved search over reviews (replaces the criteria-matched queue).

    A filter owns nothing: it only lists reviews, and only in queues the caller may see.
    """

    filter_id: str
    tenant_id: str
    name: str = Field(..., min_length=1, max_length=NAME_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)
    criteria: FilterCriteria = Field(default_factory=FilterCriteria)
    visibility: FilterVisibility = FilterVisibility.PRIVATE
    owner_id: str = ""
    is_system: bool = False
    version: int = 0
    created_at: str | None = None
    updated_at: str | None = None


class IdempotencyRecord(InternalModel):
    """A caller-bound idempotency record.

    Same key + same caller + same body within 24h replays the cached response;
    a different body or caller for the same key is a 409 ``IDEMPOTENCY_CONFLICT``.
    """

    idempotency_key: str
    review_id: str
    tenant_id: str
    caller_principal: str
    request_hash: str
    response: dict | None = None
    ttl: int = 0
    created_at: str | None = None
