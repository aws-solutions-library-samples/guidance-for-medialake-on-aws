"""Review Service domain events — pure Python, NO AWS imports.

Each event is a ``@dataclass`` with ``source`` + ``detail_type`` (consumed by
``shared_utilities.events.publish_event``, which injects the envelope:
``event_id``, ``tenant_id``, ``correlation_id``, ``performed_by``, ``timestamp``
from the request context). Detail fields are ``snake_case``.

Invariants baked in here:
- ``step_token`` is **always** ``None`` in payloads — the bearer
  credential never leaves the service. The field is retained for schema
  compatibility.
- Portal-aware fields default null for internal reviews:
  ``portal_id`` is None and principals are bare user IDs.
- ``subject_decisions`` rides on decision events for segmented reviews;
 ``ReviewSubjectDecided`` fires per subject.
- ``schema_version`` is carried on every event (envelope).

The builder helpers translate a ``Review`` (+ decision facts) into the right
event dataclass so no route hand-rolls a payload.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar

from domain.models import Review

SCHEMA_VERSION = "1"
_SOURCE = "media-lake.reviews"


# ---------------------------------------------------------------------------
# Event dataclasses (catalog)
# ---------------------------------------------------------------------------


@dataclass
class ReviewCreated:
    """Published on review creation."""

    review_id: str
    title: str = ""
    type_id: str = ""
    mode: str = "single"
    status: str = "pending"
    priority: str = "normal"
    queue_id: str = ""
    assignees: list[str] = field(default_factory=list)
    due_at: str | None = None
    created_by: str = ""
    created_by_type: str = "user"
    on_behalf_of: str | None = None
    portal_id: str | None = None
    has_subjects: bool = False
    #: The pipeline that opened the review and its run; empty for a person's review.
    pipeline_id: str = ""
    workflow_execution_id: str = ""
    #: The review's one asset (``{"kind": "asset", "assetId": ...}``); both empty
    #: when the review has zero or several assets, so the event starts no run.
    asset_id: str = ""
    ref: dict = field(default_factory=dict)
    step_token: None = None  # Always null in payloads.
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "review",
        "resource_id": "review_id",
        "resource_label": "title",
        "actor_id": "created_by",
    }


@dataclass
class ReviewUpdated:
    """Published on metadata updates (title/instructions/priority/dueAt)."""

    review_id: str
    status: str = ""
    priority: str = "normal"
    due_at: str | None = None
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "review",
        "resource_id": "review_id",
    }


@dataclass
class ReviewCancelled:
    """Published when a review is cancelled."""

    review_id: str
    reason: str = ""
    status: str = "cancelled"
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewCancelled", init=False)
    activity: ClassVar[dict] = {
        "action": "cancelled",
        "resource_type": "review",
        "resource_id": "review_id",
    }


@dataclass
class ReviewAssigned:
    """Published when a review gets assignees: named by its producer, or a claim."""

    review_id: str
    title: str = ""
    queue_id: str = ""
    assignees: list[str] = field(default_factory=list)
    claimed: bool = False
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewAssigned", init=False)
    activity: ClassVar[dict] = {
        "action": "assigned",
        "resource_type": "review",
        "resource_id": "review_id",
        "resource_label": "title",
    }


@dataclass
class ReviewReassigned:
    """Published on reassignment. Reassignment is an audit event."""

    review_id: str
    queue_id: str = ""
    from_assignees: list[str] = field(default_factory=list)
    to_assignees: list[str] = field(default_factory=list)
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewReassigned", init=False)
    activity: ClassVar[dict] = {
        "action": "reassigned",
        "resource_type": "review",
        "resource_id": "review_id",
    }


@dataclass
class ReviewDecisionSubmitted:
    """Published on decision finalization.

     The consolidated decision event — consumers filter on ``detail.decision``.
     ``subject_decisions`` carries per-subject outcomes for segmented reviews.
    Portal-aware ``decided_by`` principal is a bare user id in
     The first release.
    """

    review_id: str
    decision: str = ""
    status: str = ""
    decided_by: str = ""
    notes: str = ""
    revision_cycle: int = 0
    title: str = ""
    requested_by: str = ""
    subject_decisions: list[dict] = field(default_factory=list)
    change_request_ids: list[str] = field(default_factory=list)
    agent_execution_id: str | None = None
    portal_id: str | None = None
    #: person-faces (additive): the review's purpose, and for ``identity.proposal``
    #: ``{proposalId, proposalKind, decision, survivorId?, targetEntityId?,
    #: chosenEntityId?}``, which the entities ``identity_review_apply`` worker applies.
    purpose: str = ""
    identity_proposal: dict | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewDecisionSubmitted", init=False)
    activity: ClassVar[dict] = {
        "action": "decided",
        "resource_type": "review",
        "resource_id": "review_id",
        "resource_label": "title",
        "actor_id": "decided_by",
    }


@dataclass
class ReviewSubjectDecided:
    """Published when ONE subject of a segmented review is decided.

    Carries the subject as a platform ref (plus its provenance and pinned lane
    versions) so a consumer can act on exactly the segment the reviewer judged — a
    pipeline that trims an approved moment, a search projection that marks it —
    without re-deriving the extent from a review-local id.
    """

    review_id: str
    subject_key: str = ""
    ref: dict = field(default_factory=dict)
    provenance: list[dict] = field(default_factory=list)
    metadata: dict | None = None
    decision: str = ""
    decided_by: str = ""
    revision_cycle: int = 0
    asset_id: str = ""
    finalized: bool = False
    #: The pipeline that opened the review and its run; empty for a person's review.
    pipeline_id: str = ""
    workflow_execution_id: str = ""
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewSubjectDecided", init=False)
    activity: ClassVar[None] = (
        None  # per-subject tick consumed by pipelines/projections; ReviewDecisionSubmitted is the activity row
    )


@dataclass
class ReviewChangesRequested:
    """Published when a reviewer requests changes."""

    review_id: str
    decided_by: str = ""
    notes: str = ""
    revision_cycle: int = 0
    title: str = ""
    requested_by: str = ""
    change_request_ids: list[str] = field(default_factory=list)
    portal_id: str | None = None
    #: The pipeline that opened the review and its run; empty for a person's review.
    pipeline_id: str = ""
    workflow_execution_id: str = ""
    #: The review's one asset (``{"kind": "asset", "assetId": ...}``); both empty
    #: when the review has zero or several assets, so the event starts no run.
    asset_id: str = ""
    ref: dict = field(default_factory=dict)
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewChangesRequested", init=False)
    activity: ClassVar[dict] = {
        "action": "changes_requested",
        "resource_type": "review",
        "resource_id": "review_id",
        "resource_label": "title",
        "actor_id": "decided_by",
    }


@dataclass
class ReviewResubmitted:
    """Published on resubmission after changes."""

    review_id: str
    revision_cycle: int = 0
    notes: str = ""
    title: str = ""
    assignees: list[str] = field(default_factory=list)
    queue_id: str = ""
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewResubmitted", init=False)
    activity: ClassVar[dict] = {
        "action": "resubmitted",
        "resource_type": "review",
        "resource_id": "review_id",
        "resource_label": "title",
    }


@dataclass
class AnnotationCreated:
    """Published when an annotation is created."""

    review_id: str
    annotation_id: str = ""
    comment_type: str = ""
    subject_key: str | None = None
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="AnnotationCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "annotation",
        "resource_id": "annotation_id",
    }


@dataclass
class CommentCreated:
    """Published when a comment is added."""

    review_id: str
    annotation_id: str = ""
    comment_id: str = ""
    mentions: list[str] = field(default_factory=list)
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="CommentCreated", init=False)
    activity: ClassVar[dict] = {
        "action": "created",
        "resource_type": "comment",
        "resource_id": "comment_id",
    }


@dataclass
class ReviewSlaBreached:
    """Published once when a review breaches its SLA."""

    review_id: str
    due_at: str | None = None
    queue_id: str = ""
    needs_staffing: bool = False
    title: str = ""
    requested_by: str = ""
    portal_id: str | None = None
    #: The pipeline that opened the review and its run; empty for a person's review.
    pipeline_id: str = ""
    workflow_execution_id: str = ""
    #: The review's one asset (``{"kind": "asset", "assetId": ...}``); both empty
    #: when the review has zero or several assets, so the event starts no run.
    asset_id: str = ""
    ref: dict = field(default_factory=dict)
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewSlaBreached", init=False)
    activity: ClassVar[dict] = {
        "action": "sla_breached",
        "resource_type": "review",
        "resource_id": "review_id",
        "resource_label": "title",
        "severity": "warning",
    }


@dataclass
class ReviewAssetDeleted:
    """Published when a referenced asset is deleted."""

    review_id: str
    asset_id: str = ""
    status: str = "cancelled"
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewAssetDeleted", init=False)
    activity: ClassVar[dict] = {
        "action": "cancelled",
        "resource_type": "review",
        "resource_id": "review_id",
        "severity": "warning",
    }


@dataclass
class ReviewTypeUpdated:
    """Config CRUD event for review types. ``action`` carries the verb."""

    type_id: str
    action: str = "update"  # create | update | deactivate
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewTypeUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "review_type",
        "resource_id": "type_id",
    }


@dataclass
class ReviewQueued:
    """An unassigned review arrived in a queue; the bridge notifies its members."""

    review_id: str
    queue_id: str
    title: str = ""
    priority: str = "normal"
    due_at: str | None = None
    #: The queue's user members when it was published (teams are not expanded).
    notify_user_ids: list[str] = field(default_factory=list)
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewQueued", init=False)
    activity: ClassVar[None] = (
        None  # notification fan-out to queue members; creation/move/claim are the logged acts
    )


@dataclass
class ReviewClaimed:
    """A queue member claimed a review."""

    review_id: str
    queue_id: str
    claimed_by: str
    expires_at: str | None = None
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewClaimed", init=False)
    activity: ClassVar[dict] = {
        "action": "claimed",
        "resource_type": "review",
        "resource_id": "review_id",
        "actor_id": "claimed_by",
    }


@dataclass
class ReviewReleased:
    """A claimant gave a review back to its queue."""

    review_id: str
    queue_id: str
    released_by: str
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewReleased", init=False)
    activity: ClassVar[dict] = {
        "action": "released",
        "resource_type": "review",
        "resource_id": "review_id",
        "actor_id": "released_by",
    }


@dataclass
class ReviewMoved:
    """A review moved to another queue, unassigned."""

    review_id: str
    from_queue_id: str
    to_queue_id: str
    moved_by: str
    portal_id: str | None = None
    step_token: None = None
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewMoved", init=False)
    activity: ClassVar[dict] = {
        "action": "moved",
        "resource_type": "review",
        "resource_id": "review_id",
        "actor_id": "moved_by",
    }


@dataclass
class ReviewQueueUpdated:
    """Config CRUD event for queues. ``action`` carries the verb."""

    queue_id: str
    action: str = "update"  # create | update | delete | members_changed
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewQueueUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "review_queue",
        "resource_id": "queue_id",
    }


@dataclass
class ReviewFilterUpdated:
    """Config CRUD event for shared saved filters."""

    filter_id: str
    action: str = "update"  # create | update | delete
    schema_version: str = SCHEMA_VERSION
    source: str = field(default=_SOURCE, init=False)
    detail_type: str = field(default="ReviewFilterUpdated", init=False)
    activity: ClassVar[dict] = {
        "action": "updated",
        "resource_type": "review_filter",
        "resource_id": "filter_id",
    }


# ---------------------------------------------------------------------------
# Builders — translate a Review into the right event payload
# ---------------------------------------------------------------------------


def review_origin(review: Review) -> dict:
    """``pipeline_id`` and ``workflow_execution_id`` from the review, empty when unset."""
    return {
        "pipeline_id": review.pipeline_id or "",
        "workflow_execution_id": review.workflow_execution_id or "",
    }


def review_subject(review: Review) -> dict:
    """The review's whole asset when it has exactly one; else no subject.

    Zero assets, or two or more (an ``identity.merge`` comparison), name nothing:
    picking one would start a run on an arbitrary asset.
    """
    if len(review.assets) != 1:
        return {"asset_id": "", "ref": {}}
    asset_id = review.assets[0].asset_id
    return {"asset_id": asset_id, "ref": {"kind": "asset", "assetId": asset_id}}


def review_created_event(review: Review) -> ReviewCreated:
    """Build the ``ReviewCreated`` payload from a persisted review."""
    return ReviewCreated(
        review_id=review.review_id,
        title=review.title,
        type_id=review.type_id,
        mode=review.mode.value,
        status=review.status.value,
        priority=review.priority.value,
        queue_id=review.queue_id,
        assignees=list(review.assignees),
        due_at=review.due_at,
        created_by=review.created_by,
        created_by_type=review.created_by_type.value,
        on_behalf_of=review.on_behalf_of,
        has_subjects=review.is_segmented,
        **review_origin(review),
        **review_subject(review),
    )


def changes_requested_event(
    review: Review,
    *,
    decided_by: str,
    notes: str,
    change_request_ids: list[str],
) -> ReviewChangesRequested:
    """Build the ``ReviewChangesRequested`` payload."""
    return ReviewChangesRequested(
        review_id=review.review_id,
        decided_by=decided_by,
        notes=notes,
        revision_cycle=review.revision_cycle,
        title=review.title,
        requested_by=review.created_by,
        change_request_ids=list(change_request_ids),
        **review_origin(review),
        **review_subject(review),
    )


def decision_submitted_event(
    review: Review,
    *,
    decision: str,
    decided_by: str,
    notes: str = "",
    subject_decisions: list[dict] | None = None,
    change_request_ids: list[str] | None = None,
    identity_proposal: dict | None = None,
) -> ReviewDecisionSubmitted:
    """Build the consolidated decision event on finalization."""
    return ReviewDecisionSubmitted(
        purpose=str(review.purpose),
        identity_proposal=identity_proposal,
        review_id=review.review_id,
        decision=decision,
        status=review.status.value,
        decided_by=decided_by,
        notes=notes,
        revision_cycle=review.revision_cycle,
        title=review.title,
        requested_by=review.created_by,
        subject_decisions=list(subject_decisions or []),
        change_request_ids=list(change_request_ids or []),
        agent_execution_id=review.agent_execution_id,
    )
