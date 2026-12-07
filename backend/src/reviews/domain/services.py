"""Review creation service — the single creation path, pure Python (no AWS).

``create_review`` executes the full sequence exactly once, for all three
adapters (POST /reviews as user, POST /reviews under a node service principal,
the ``reviews-events`` ``AgentHumanReviewNeeded`` branch):

    validate (assets and subjects)
      → duplicate check via port (GSI4; workflowExecutionId block)
      → self-review resolution
      → SLA/due-date calc
      → schedule-first via scheduler port
      → persist via repo port
      → publish ReviewCreated via events port

The ports are ``Protocol``s / abstract callables the adapter layer implements,
so the domain stays free of boto3. The service never imports ``infra``.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Protocol

from domain.access import AssetOwnerFacts
from domain.errors import (
    DuplicateReviewError,
    LimitExceededError,
    NoValidReviewersError,
    QueueNotFoundError,
    ReviewTypeNotFoundError,
    ReviewValidationError,
    SelfReviewForbiddenError,
)
from domain.events import review_created_event
from domain.identity import (
    IdentityMergePayload,
    IdentityNamingPayload,
    ReviewPurpose,
)
from domain.models import (
    DEFAULT_OVERDUE_GRACE_HOURS,
    MAX_ASSIGNEES,
    MAX_GRACE_HOURS,
    MAX_REVIEW_SUBJECTS,
    CreatedByType,
    Priority,
    Queue,
    Review,
    ReviewAsset,
    ReviewMode,
    ReviewStatus,
    ReviewType,
    TimeoutAction,
)
from domain.system_queues import GENERAL_QUEUE_ID, ensure_system_queue
from domain.system_types import SYSTEM_TYPE_IDS, ensure_system_types

# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------


@dataclass
class CreateReviewCommand:
    """Normalized creation input (adapters build this from the request/event)."""

    title: str
    type_id: str
    assets: list[ReviewAsset]
    #: The queue the work lives in; None uses the review type's default, then General.
    queue_id: str | None = None
    #: Users to assign at creation. Empty leaves the review unassigned in its queue.
    assignees: list[str] = field(default_factory=list)
    #: Overdue grace override; None defers to the queue, the review type, then 24 h.
    overdue_grace_hours: float | None = None
    priority: Priority | None = None
    due_at: str | None = None
    instructions: str = ""
    timeout_action: TimeoutAction = TimeoutAction.FAIL
    allow_duplicate: bool = False

    # Attribution.
    created_by: str = ""
    created_by_type: CreatedByType = CreatedByType.USER
    on_behalf_of: str | None = None

    # Workflow — token custody enters here exactly once.
    workflow_execution_id: str | None = None
    step_token: str | None = None
    pipeline_id: str | None = None

    # Agent.
    agent_id: str | None = None
    agent_execution_id: str | None = None

    # Typed identity payloads. At most one is populated and it
    # must match `purpose`; the Review model validates the pairing, so an inconsistent
    # command fails at construction rather than producing a review whose workspace
    # cannot render. `mode` is overridable only because identity.merge REQUIRES
    # comparison mode — every other purpose keeps the SINGLE default.
    purpose: ReviewPurpose = ReviewPurpose.GENERIC
    identity_naming: IdentityNamingPayload | None = None
    identity_merge: IdentityMergePayload | None = None
    mode: ReviewMode | None = None


# ---------------------------------------------------------------------------
# Ports (adapter-implemented — the domain calls these, never boto3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DuplicateMatch:
    """An existing active review discovered by the GSI4 duplicate check."""

    review_id: str
    status: str
    workflow_execution_id: str | None = None
    step_token: str | None = None
    subjects: list[dict] = field(default_factory=list)
    #: What the review is ABOUT within the asset, when that is finer than the asset.
    #: ``None`` for an asset-grain review, which is every review that predates typed
    #: identity payloads.
    #:
    #: A workflow execution may legitimately open MANY reviews on one asset when the grain
    #: is a subject rather than the asset — an identity run opens one naming review per
    #: candidate cluster. Without this, the workflow-execution duplicate block treated the
    #: 2nd..Nth as duplicates of the 1st, so the execution failed on ``DUPLICATE_REVIEW``.
    subject_id: str | None = None


class ReviewTypePort(Protocol):
    """Resolves the review type (base-table collection partition read).

    ``list_review_types`` / ``put_review_type`` let creation materialize a missing
    built-in type (see ``domain.system_types``) instead of failing on a fresh tenant.
    """

    def get_review_type(self, tenant_id: str, type_id: str) -> ReviewType | None: ...

    def list_review_types(self, tenant_id: str) -> list[ReviewType]: ...

    def put_review_type(self, review_type: ReviewType) -> ReviewType: ...


class QueuePort(Protocol):
    """Reads (and materializes system) queues for creation."""

    def get_queue(self, tenant_id: str, queue_id: str) -> Queue | None: ...

    def create_queue(self, queue: Queue) -> bool: ...


class AssetPort(Protocol):
    """Validates asset existence and resolves owner facts inside the tenant scope
    (runs in the *claimed* tenant so a forged tenant fails)."""

    def asset_exists(self, tenant_id: str, asset_id: str) -> bool: ...

    def owner_facts(self, tenant_id: str, asset_id: str) -> AssetOwnerFacts: ...


class DuplicatePort(Protocol):
    """GSI4 active-review lookup for duplicate detection."""

    def find_active_reviews_for_asset(
        self, tenant_id: str, asset_id: str, type_id: str
    ) -> list[DuplicateMatch]: ...


class SchedulerPort(Protocol):
    """Schedule-first minting of the timeout + SLA schedules.

    Returns ``(timeout_schedule_ref, sla_schedule_ref)`` opaque fencing refs.
    """

    def create_review_schedules(
        self, *, tenant_id: str, review_id: str, timeout_at: str | None, due_at: str | None
    ) -> tuple[str | None, str | None]: ...

    def delete_both(self, *, review_id: str, tenant_id: str = "") -> None: ...


class ReviewRepoPort(Protocol):
    """Persists the review + its open assignment rows conditionally (not-exists)."""

    def create_review(self, review: Review) -> Review: ...

    def get_review(self, review_id: str) -> Review | None: ...


class EventPort(Protocol):
    """Publishes a domain event dataclass (``publish_event`` under the hood)."""

    def publish(self, event: object) -> None: ...


class Clock(Protocol):
    """Injected clock so the pure service stays deterministic in tests."""

    def now_iso(self) -> str: ...

    def plus_hours_iso(self, hours: float) -> str: ...


class IdGen(Protocol):
    """Injected id generator (``rev_...`` prefixed ids)."""

    def new_review_id(self) -> str: ...


@dataclass(frozen=True)
class CreateReviewPorts:
    """The adapter-provided ports the creation service depends on."""

    types: ReviewTypePort
    queues: QueuePort
    assets: AssetPort
    duplicates: DuplicatePort
    scheduler: SchedulerPort
    repo: ReviewRepoPort
    events: EventPort
    clock: Clock
    ids: IdGen


# ---------------------------------------------------------------------------
# create_review — the single creation path
# ---------------------------------------------------------------------------


def create_review(tenant_id: str, cmd: CreateReviewCommand, ports: CreateReviewPorts) -> Review:
    """Create a review following the single creation sequence. Raises typed errors."""
    _validate_command(cmd)
    review_type = _resolve_type(tenant_id, cmd, ports)

    # Asset existence — inside the claimed tenant scope.
    for asset in cmd.assets:
        if not ports.assets.asset_exists(tenant_id, asset.asset_id):
            from domain.errors import AssetNotFoundError

            raise AssetNotFoundError(asset.asset_id)

    _duplicate_check(tenant_id, cmd, ports)
    _self_review_check(tenant_id, cmd, ports)

    queue = _resolve_queue(tenant_id, cmd, review_type, ports)
    grace = _resolve_grace(cmd, queue, review_type)

    priority = cmd.priority or review_type.default_priority
    due_at, timeout_at, sla_hours = _resolve_due_and_timeout(
        cmd, review_type, priority, ports, grace_hours=grace
    )

    review_id = ports.ids.new_review_id()
    timeout_ref, sla_ref = ports.scheduler.create_review_schedules(
        tenant_id=tenant_id,
        review_id=review_id,
        timeout_at=timeout_at,
        due_at=due_at,
    )

    now = ports.clock.now_iso()
    review = Review(
        review_id=review_id,
        tenant_id=tenant_id,
        title=cmd.title,
        mode=cmd.mode or ReviewMode.SINGLE,
        status=ReviewStatus.PENDING,
        purpose=cmd.purpose,
        identity_naming=cmd.identity_naming,
        identity_merge=cmd.identity_merge,
        priority=priority,
        type_id=cmd.type_id,
        assets=cmd.assets,
        queue_id=queue.queue_id,
        assignees=list(dict.fromkeys(cmd.assignees)),
        overdue_grace_hours=grace,
        instructions=cmd.instructions,
        due_at=due_at,
        timeout_at=timeout_at,
        timeout_action=cmd.timeout_action,
        sla_hours=sla_hours,
        version=1,
        workflow_execution_id=cmd.workflow_execution_id,
        step_token=cmd.step_token,
        pipeline_id=cmd.pipeline_id,
        agent_id=cmd.agent_id,
        agent_execution_id=cmd.agent_execution_id,
        created_by=cmd.created_by,
        created_by_type=cmd.created_by_type,
        on_behalf_of=cmd.on_behalf_of,
        timeout_schedule_ref=timeout_ref,
        sla_schedule_ref=sla_ref,
        created_at=now,
        updated_at=now,
    )
    # Every declared subject starts undecided: no SUBJECT# rows yet, counts seeded.
    if review.is_segmented:
        from domain.models import SubjectCounts

        review.subject_counts = SubjectCounts(total=len(review.subject_keys()))

    try:
        persisted = ports.repo.create_review(review)
    except Exception:
        # The schedules were created first. A review that was never written must
        # not leave them behind: they would fire against nothing and keep their teardown
        # registry rows until then. A write error does not always mean nothing
        # committed (a lost response), so delete only once a consistent read confirms
        # the review is absent; if that cannot be confirmed, keep them (a schedule for a
        # missing review is a fenced no-op; deleting a live review's is not).
        # Compensation is best-effort; the original error is what the caller needs.
        with contextlib.suppress(Exception):  # never mask the create failure
            if ports.repo.get_review(review_id) is None:
                ports.scheduler.delete_both(review_id=review_id, tenant_id=tenant_id)
        raise
    ports.events.publish(review_created_event(persisted))
    return persisted


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


def check_review_subject_cap(assets: list[ReviewAsset]) -> None:
    """At most ``MAX_REVIEW_SUBJECTS`` subjects per REVIEW, summed over every asset entry
    (comparison/batch reviews carry several entries)."""
    count = sum(len(asset.subjects) for asset in assets)
    if count > MAX_REVIEW_SUBJECTS:
        raise LimitExceededError(
            f"at most {MAX_REVIEW_SUBJECTS} subjects per review",
            details={"limit": MAX_REVIEW_SUBJECTS, "count": count},
        )


def _validate_command(cmd: CreateReviewCommand) -> None:
    """Structural validation of assets and subjects (segment anchors already validated
    by the Pydantic models on ``ReviewAsset``)."""
    title = (cmd.title or "").strip()
    if not title:
        raise ReviewValidationError("title is required", field="title")
    if len(title) > 255:
        raise ReviewValidationError("title must be <= 255 characters", field="title")

    if not cmd.assets:
        raise ReviewValidationError("at least one asset is required", field="assets")
    # Exactly one asset.
    if len(cmd.assets) != 1:
        raise ReviewValidationError("exactly one asset is supported", field="assets")
    check_review_subject_cap(cmd.assets)

    # Assignees are optional: a review with none waits, unassigned, in its queue.
    if len(cmd.assignees) > MAX_ASSIGNEES:
        raise LimitExceededError(
            f"at most {MAX_ASSIGNEES} reviewers per review",
            details={"limit": MAX_ASSIGNEES},
        )
    if cmd.overdue_grace_hours is not None and not 0 <= cmd.overdue_grace_hours <= MAX_GRACE_HOURS:
        raise ReviewValidationError(
            f"overdueGraceHours must be between 0 and {MAX_GRACE_HOURS:g}",
            field="overdueGraceHours",
        )

    _validate_timeout_action(cmd)


def _validate_timeout_action(cmd: CreateReviewCommand) -> None:
    """Automatic timeout outcomes only where a consumer can act on them.

    A segmented review's outcome is one decision per subject; ``auto_*`` marked the whole
    review decided while subjects nobody judged stayed undecided, so it must time out
    with ``fail``. The identity half (``auto_*`` on identity reviews) is an open owner
    decision, which is deferred, so identity reviews are not restricted here.
    """
    if cmd.timeout_action == TimeoutAction.FAIL:
        return
    if any(asset.subjects for asset in cmd.assets):
        raise ReviewValidationError(
            "segmented reviews must use timeoutAction 'fail'; a timeout cannot decide "
            "subjects nobody reviewed",
            field="timeoutAction",
        )


def _resolve_type(tenant_id: str, cmd: CreateReviewCommand, ports: CreateReviewPorts) -> ReviewType:
    review_type = ports.types.get_review_type(tenant_id, cmd.type_id)
    if review_type is None and cmd.type_id in SYSTEM_TYPE_IDS:
        # A built-in type the tenant does not have yet: nothing else writes them
        # before the first GET /reviews/types, and every adapter (POST /reviews, a
        # node, the agent event) comes through here. Materialize, then re-read.
        ensure_system_types(ports.types, tenant_id, ports.clock.now_iso())
        review_type = ports.types.get_review_type(tenant_id, cmd.type_id)
    if review_type is None:
        raise ReviewTypeNotFoundError(cmd.type_id)
    if not review_type.is_active:
        raise ReviewValidationError(f"review type {cmd.type_id} is not active", field="typeId")
    return review_type


def _resolve_queue(
    tenant_id: str, cmd: CreateReviewCommand, review_type: ReviewType, ports: CreateReviewPorts
) -> Queue:
    """The queue the review goes to: named, else the type's default, else General."""
    queue_id = cmd.queue_id or review_type.default_queue_id or GENERAL_QUEUE_ID
    queue = ensure_system_queue(ports.queues, tenant_id, queue_id, ports.clock.now_iso())
    if queue is None:
        raise QueueNotFoundError(queue_id)
    return queue


def _resolve_grace(cmd: CreateReviewCommand, queue: Queue, review_type: ReviewType) -> float:
    """Overdue grace: the request's, else the queue's, else the type's, else 24 h."""
    for candidate in (
        cmd.overdue_grace_hours,
        queue.overdue_grace_hours,
        review_type.overdue_grace_hours,
    ):
        if candidate is not None:
            return float(candidate)
    return DEFAULT_OVERDUE_GRACE_HOURS


def subject_id_for(
    *,
    run_id: str | None = None,
    cluster_id: str | None = None,
    left_entity_id: str | None = None,
    right_entity_id: str | None = None,
) -> str | None:
    """What a review is ABOUT within the asset, when finer than the asset itself.

    For an identity naming review that is the candidate cluster; for a merge review it is
    the pair of entities being compared. ``None`` for an asset-grain review.

    This is the grain the workflow-execution duplicate block has to compare on. One identity
    run opens one review per candidate cluster — same asset, same type, same execution —
    so comparing on the asset alone declares every review after the first a duplicate of
    it.

    **The merge pair is SORTED.** "Is A the same person as B" and "is B the same person as
    A" are one question, so they must produce one subject; without canonicalizing, the two
    orderings hash to different subjects and the duplicate check waves the second through.

    Takes the PARTS rather than a command or a stored item, because both the write path
    (from the incoming command) and the read path (from the persisted payload) have to
    derive the identical string. They used to be two functions whose own docstrings
    admitted a disagreement would "silently either block a legitimate review or let a real
    duplicate through" — a correctness-critical invariant is not something to maintain by
    hand in two places.
    """
    if cluster_id:
        # Cluster ids are positional WITHIN a run (``cl-0000``...), so the run is part of
        # the identity: run B's ``cl-0000`` is not run A's.
        return f"cluster:{run_id}:{cluster_id}" if run_id else f"cluster:{cluster_id}"
    if left_entity_id and right_entity_id:
        left, right = sorted((left_entity_id, right_entity_id))
        return f"merge:{left}:{right}"
    return None


def _subject_id(cmd: CreateReviewCommand) -> str | None:
    """:func:`subject_id_for` applied to an incoming command."""
    naming = cmd.identity_naming
    merge = cmd.identity_merge
    return subject_id_for(
        run_id=naming.candidate_ref.run_id if naming is not None else None,
        cluster_id=naming.candidate_ref.cluster_id if naming is not None else None,
        left_entity_id=merge.left_entity_id if merge is not None else None,
        right_entity_id=merge.right_entity_id if merge is not None else None,
    )


def _duplicate_check(tenant_id: str, cmd: CreateReviewCommand, ports: CreateReviewPorts) -> None:
    """Duplicate detection at write time (GSI4, asset-grain).

    A ``workflowExecutionId`` collision is blocked *unconditionally* (no
    ``allowDuplicate`` override). The token-comparison success signal for
    the node retry lives in the API route: it re-reads the surfaced review IDs
    and compares tokens server-side — tokens never ride in details.

    **The collision is per (execution, SUBJECT)**, not per (execution, asset). A subject
    is a cluster or an entity pair (:func:`_subject_id`); it is ``None`` for an asset-grain
    review, and two ``None`` subjects compare equal, which is the original behaviour. What
    changes is only the case the original could not express: one execution opening several
    reviews on one asset because each is about a different person in it.

    The node retry signal is unaffected — a retried map iteration re-posts the SAME
    cluster, so it still collides and the route still compares tokens.
    """
    subject = _subject_id(cmd)
    for asset in cmd.assets:
        matches = ports.duplicates.find_active_reviews_for_asset(
            tenant_id, asset.asset_id, cmd.type_id
        )
        if not matches:
            continue

        # workflowExecutionId is an unconditional block, even with
        # allowDuplicate. The node-retry token comparison happens in the
        # route by re-reading the existing review — the bearer token itself
        # NEVER rides in error details (it is stripped from every response).
        if cmd.workflow_execution_id is not None:
            wf_matches = [
                m
                for m in matches
                if m.workflow_execution_id == cmd.workflow_execution_id and m.subject_id == subject
            ]
            if wf_matches:
                raise DuplicateReviewError(
                    "A review already exists for this workflow execution",
                    details={
                        "reviewIds": [m.review_id for m in wf_matches],
                        "workflowExecutionId": cmd.workflow_execution_id,
                    },
                )
            # Only the SAME execution is a duplicate of a workflow review.
            # Another execution on the same asset and type legitimately opens its own
            # review; blocking it failed every re-run's review gate while an older review
            # was still open.
            continue

        if cmd.allow_duplicate:
            continue

        # Same-subject only, for the same reason: a naming review for one person is not a
        # duplicate of a naming review for a different person in the same asset. An
        # asset-grain review keeps its original behaviour, since its subject is None and
        # so are the subjects of the reviews it is compared against.
        rival = [m for m in matches if m.subject_id == subject]
        if not rival:
            continue

        raise DuplicateReviewError(
            "An active review of this type already exists for the asset",
            details={
                "reviewIds": [m.review_id for m in rival],
                "existing": [
                    {"reviewId": m.review_id, "status": m.status, "subjects": m.subjects}
                    for m in rival
                ],
            },
        )


def _self_review_check(tenant_id: str, cmd: CreateReviewCommand, ports: CreateReviewPorts) -> None:
    """Self-review prevention at assignment time.

    Resolves the effective asset owner (assigned_owner → uploader → folder_owner)
    and blocks assigning them. Queue members are gated per-user when they claim and at
    decision time; a named assignee list that is only the owner is NO_VALID_REVIEWERS.
    """
    owners: set[str] = set()
    for asset in cmd.assets:
        facts = ports.assets.owner_facts(tenant_id, asset.asset_id)
        if facts.effective_owner:
            owners.add(facts.effective_owner)

    if not owners:
        return

    remaining = [a for a in cmd.assignees if a not in owners]
    if any(a in owners for a in cmd.assignees):
        if not remaining:
            raise NoValidReviewersError("The only assignee is the asset owner and cannot review it")
        raise SelfReviewForbiddenError("The asset owner cannot be assigned as a reviewer")


def _resolve_due_and_timeout(
    cmd: CreateReviewCommand,
    review_type: ReviewType,
    priority: Priority,
    ports: CreateReviewPorts,
    *,
    grace_hours: float,
) -> tuple[str | None, str | None, float]:
    """Due-date resolution: manual wins, else default × priority multiplier.

    ``timeout_at`` is ``due_at`` plus the overdue grace: a review first
    becomes overdue, and its timeout action applies only after the grace. Before, the two
    were equal, so a ``fail`` review failed its pipeline the moment it was overdue.
    """
    sla_hours = review_type.default_sla_hours * priority.sla_multiplier
    if cmd.due_at is not None:
        # An explicit due date must be in the future. Both sides are
        # fixed-width UTC ISO-8601, so lexicographic comparison is temporal.
        if _instant(cmd.due_at) <= _instant(ports.clock.now_iso()):
            raise ReviewValidationError("dueAt must be in the future", field="dueAt")
        due_at = cmd.due_at
    else:
        due_at = ports.clock.plus_hours_iso(sla_hours)
    return due_at, timeout_for(due_at, grace_hours), sla_hours


def timeout_for(due_at: str, grace_hours: float) -> str:
    """When the timeout action applies: ``due_at`` plus the overdue grace."""
    return _plus_hours(due_at, grace_hours)


def _plus_hours(instant: str, hours: float) -> str:
    """``instant`` plus ``hours``, in the canonical stored form."""
    from domain.models import canonical_utc

    return canonical_utc((_instant(instant) + timedelta(hours=hours)).isoformat())


def _instant(value: str):
    """Parse a stored UTC instant for comparison; never compare ISO strings."""
    from datetime import datetime

    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def hours_to_delta(hours: float) -> timedelta:
    """Convenience for adapters that need a ``timedelta`` from SLA hours."""
    return timedelta(hours=hours)
