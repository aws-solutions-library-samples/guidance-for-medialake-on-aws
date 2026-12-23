"""Import job state vocabulary and read-model projections — pure Python, no AWS.

Three things live here and nowhere else:

1. **The closed vocabularies.** Ten job states, and the *two orthogonal*
   per-resource axes — ``create_status``, written only by the import
   machine, and ``rollback_status``, written only by the rollback machine. Two
   axes rather than one scalar because a single ``status`` cannot carry both a
   creation outcome and a rollback outcome: the rollback write would destroy the
   creation record the rollback report itself has to show.

2. **One pure projection to the presentation vocabulary.** The ten resource
   statuses the UI names are *derived*, never stored. :func:`resource_status`
   is the only place that derivation exists, and the API response model is its
   only consumer.

3. **The derived count block.** Counts are never persisted — a stored
   count is a number that can disagree with the rows it counts. At the 100-resource
   ceiling recomputing them per read is free.

The string values here are a **cross-boundary contract** with
``frontend/src/features/templates/config/statusTiers.ts``, which maps each one to
a status tier. They must stay byte-identical: a renamed member does not fail a
type check on either side, it silently falls through to the ``neutral`` tier and
a failure renders as calm.

Enum members are compared **by value** throughout. These modules are importable
two ways — bare (``domain.import_state``, as the Lambda runtime does) and packaged
(``templates.domain.import_state``, as the tests do) — which produces two distinct
enum objects for the same member, so ``is`` comparisons fail silently across that
boundary.

"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

__all__ = [
    "ALLOWED_TRANSITIONS",
    "NON_TERMINAL_JOB_STATES",
    "SATISFIED_UPDATE_STATUSES",
    "TERMINAL_JOB_STATES",
    "UNSATISFIED_UPDATE_STATUSES",
    "ActiveAction",
    "CreateStatus",
    "JobAction",
    "JobKind",
    "JobState",
    "ResourceStatus",
    "RollbackStatus",
    "UpdateStatus",
    "assert_transition",
    "available_actions",
    "is_terminal",
    "job_envelope",
    "recorded_destination_scope",
    "resource_counts",
    "park_terminal_state",
    "reactivate_candidates",
    "resource_status",
    "retry_candidates",
    "rollback_candidates",
    "terminal_state_for",
    "update_retry_candidates",
    "update_terminal_state_for",
]


class JobState(StrEnum):
    """The closed set of eleven job states."""

    PENDING = "pending"
    VALIDATING = "validating"
    AWAITING_BINDINGS = "awaiting_bindings"
    #: An **update** job parked on conflicts a person has to adjudicate.
    #: A separate state rather than a reuse of ``awaiting_bindings``
    #: because the two park for different reasons and are resumed through different
    #: routes with different payloads — and a surface that could not tell them apart
    #: would ask a user for integration credentials when what is wanted is a decision
    #: about their own edit. Same callback-token mechanics, same "a parked job waits
    #: for a person" contract.
    AWAITING_CONFLICT_RESOLUTION = "awaiting_conflict_resolution"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    PARTIAL_FAILED = "partial_failed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    ROLLED_BACK = "rolled_back"
    PARTIAL_ROLLED_BACK = "partial_rolled_back"


#: A job in one of these states has finished a run. Terminal is **not** settled —
#: ``settled`` additionally requires ``in_flight_tasks == 0``, because a
#: task already dispatched can still land a resource-created write after the
#: terminal transition. The import job owns ``settled``; this set is only the state half.
TERMINAL_JOB_STATES: frozenset[str] = frozenset(
    {
        JobState.COMPLETED.value,
        JobState.PARTIAL_FAILED.value,
        JobState.FAILED.value,
        JobState.CANCELLED.value,
        JobState.ROLLED_BACK.value,
        JobState.PARTIAL_ROLLED_BACK.value,
    }
)

NON_TERMINAL_JOB_STATES: frozenset[str] = frozenset(
    s.value for s in JobState if s.value not in TERMINAL_JOB_STATES
)


class ActiveAction(StrEnum):
    """The single-flight action lock.

    Item ``version`` cannot arbitrate between a retry and a rollback: both are
    individually valid CAS transitions, and rollback deliberately leaves the job
    *state* unchanged while its rows tick, so a retry's own state guard passes.
    Interleaving them either orphans a resource the rollback report calls
    ``deleted`` or deletes one the rollback plan never enumerated. Hence a named
    lock, claimed in the same conditional write as the transition that starts work.
    """

    NONE = "none"
    IMPORT = "import"
    RETRY = "retry"
    ROLLBACK = "rollback"
    REACTIVATE = "reactivate"
    #: An update run. Shares the lock with the others because a job may only be
    #: doing one thing, and an update interleaved with a retry would have the two
    #: writing different axes of the same rows from different plans.
    UPDATE = "update"
    #: An uninstall run.
    UNINSTALL = "uninstall"


#: Legal job-state transitions. The **expected prior value** of every conditional
#: write comes from here, so "a transition nobody declared" is unwritable rather
#: than merely unexpected.
#:
#: ``failed → in_progress`` is present although the architecture spine's state
#: diagram omits it. The retry rule says a user may retry "a failed or partially failed"
#: job, and the rollback design states that a ``failed`` job has no rollback candidates by
#: construction so **retry is its only recovery path** — an omitted edge here
#: would make retry unimplementable. Recorded as a diagram gap rather than a
#: silent addition.
#:
#: Rollback does **not** appear as a transition out of ``partial_failed`` into an
#: intermediate state: the action-lock design is explicit that rollback leaves the job state
#: unchanged while its per-resource rows tick, so its only state write is the
#: terminal one.
ALLOWED_TRANSITIONS: Mapping[str, frozenset[str]] = {
    JobState.PENDING.value: frozenset({JobState.VALIDATING.value, JobState.FAILED.value}),
    JobState.VALIDATING.value: frozenset(
        {
            JobState.AWAITING_BINDINGS.value,
            JobState.AWAITING_CONFLICT_RESOLUTION.value,
            JobState.IN_PROGRESS.value,
            JobState.FAILED.value,
        }
    ),
    JobState.AWAITING_BINDINGS.value: frozenset(
        {
            JobState.IN_PROGRESS.value,
            JobState.CANCELLED.value,
            # Park expiry derives its terminal state rather than assuming one
            #: `failed` if nothing landed, `partial_failed` if a retry had
            # already created something before it parked again.
            JobState.FAILED.value,
            JobState.PARTIAL_FAILED.value,
        }
    ),
    # An update park resumes and expires exactly like a bindings park — same
    # callback token, same deadline, same derived terminal state. Deliberately NOT
    # reachable from `in_progress`: a precondition failure discovered mid-run means the
    # plan is stale, and re-parking to ask about a diff computed against a base that no
    # longer describes the resource would invite a decision on stale information. Such a
    # row is recorded `conflict` and the job finalizes.
    JobState.AWAITING_CONFLICT_RESOLUTION.value: frozenset(
        {
            JobState.IN_PROGRESS.value,
            JobState.CANCELLED.value,
            JobState.FAILED.value,
            JobState.PARTIAL_FAILED.value,
        }
    ),
    JobState.IN_PROGRESS.value: frozenset(
        {
            JobState.COMPLETED.value,
            JobState.PARTIAL_FAILED.value,
            JobState.FAILED.value,
            JobState.CANCELLED.value,
        }
    ),
    JobState.PARTIAL_FAILED.value: frozenset(
        {
            JobState.IN_PROGRESS.value,
            JobState.ROLLED_BACK.value,
            JobState.PARTIAL_ROLLED_BACK.value,
        }
    ),
    JobState.FAILED.value: frozenset({JobState.IN_PROGRESS.value}),
    JobState.CANCELLED.value: frozenset(
        {
            JobState.IN_PROGRESS.value,
            JobState.ROLLED_BACK.value,
            JobState.PARTIAL_ROLLED_BACK.value,
        }
    ),
    # A rolled-back job is terminal — recovery afterward is a fresh import.
    JobState.ROLLED_BACK.value: frozenset(),
    JobState.PARTIAL_ROLLED_BACK.value: frozenset(),
    # No uninstall in V1 — a completed job has no path to *removal*. It does have one
    # path back to work: `reactivate` (activation recovery). A completed job can carry
    # `created_inactive` rows — an activation the destination refused for a reason the
    # user has since fixed — and with no edge here those resources exist, are not live,
    # and have no rendered path to becoming live: retry is not offered on `completed`,
    # and rollback is excluded by policy. The alternative was a fresh import, which
    # creates *second* copies of everything that did activate.
    #
    # Safe because `terminal_state_for` is a **fixpoint** on this state under an
    # activation-only run: reactivation can only move a row from `created_inactive` to
    # `created`, both of which count as landed, so the job re-derives `completed`. The
    # reactivate action is deliberately withheld from `cancelled` for the opposite
    # reason — see `available_actions`.
    JobState.COMPLETED.value: frozenset({JobState.IN_PROGRESS.value}),
}


def assert_transition(from_state: str, to_state: str) -> None:
    """Raise ``ValueError`` unless ``from_state → to_state`` is declared.

    A pure guard, so a caller building a conditional write cannot invent an
    expected prior value the state model does not have. Compared by value: these
    modules import two ways in this repo and enum identity is unreliable across
    that boundary.
    """
    origin = str(from_state)
    target = str(to_state)
    allowed = ALLOWED_TRANSITIONS.get(origin)
    if allowed is None:
        raise ValueError(f"unknown job state {origin!r}")
    if target not in allowed:
        raise ValueError(
            f"transition {origin!r} -> {target!r} is not declared; "
            f"allowed from {origin!r}: {sorted(allowed) or 'none (terminal)'}"
        )


class CreateStatus(StrEnum):
    """Per-resource creation outcome — written **only** by the import machine."""

    PENDING = "pending"
    CREATED = "created"
    CREATED_INACTIVE = "created_inactive"
    #: The tenant already ran this slot of this entry, so the import adopted the existing
    #: resource instead of making a second one. Distinct from ``created`` because the
    #: difference is load-bearing for cleanup: a rollback must not delete a resource this
    #: job merely found. See ``ImportClaim``.
    REUSED = "reused"
    FAILED = "failed"
    SKIPPED = "skipped"


#: Statuses where a runtime resource exists because of, or is in use by, this job.
#:
#: ``created_inactive`` counts: a resource created and then refused activation is
#: every bit as much "already imported" as an active one. ``reused`` counts for *success* —
#: an import that adopted everything it needed did its job — but is excluded from cleanup,
#: which is why that decision lives in ``rollback_candidates`` rather than here.
SATISFIED_CREATE_STATUSES: frozenset[str] = frozenset(
    {CreateStatus.CREATED.value, CreateStatus.CREATED_INACTIVE.value, CreateStatus.REUSED.value}
)


#: Statuses that mean a planned resource never became addressable. A consumer whose
#: reference points at one of these had nothing to substitute, and that is a *cascade*
#: rather than a manifest fault — see ``DependencyNotCreatedError``.
#:
#: ``pending`` is deliberately absent. A dependency still pending when its consumer runs
#: means the planner ordered them wrongly, which *is* a manifest fault — the dependency
#: was never declared — and must keep ``TEMPLATE-004`` and its instruction.
UNATTEMPTED_CREATE_STATUSES: frozenset[str] = frozenset(
    {CreateStatus.FAILED.value, CreateStatus.SKIPPED.value}
)


class RollbackStatus(StrEnum):
    """Per-resource removal outcome — written by the rollback machine, plus one value.

    ``SUPERSEDED`` is the exception to "rollback machine only", and it is a
    different *operation*, not a different caller of the same one: a declared
    supersede (deploy-time reconciliation replacing a stale hydrated
    resource) deletes a previous job's resource, which the rollback blast-radius
    rule does not cover. It shares this axis because it answers the same question
    — "why is this created resource gone?" — and because any row with a non-none
    value here is correctly excluded from ``rollback_candidates``: marking a
    superseded row is exactly what stops a later user rollback from collecting a
    refusal over a resource the deploy already removed.
    """

    NONE = "none"
    DELETED = "deleted"
    RETAINED_MODIFIED_SINCE_IMPORT = "retained_modified_since_import"
    REFUSED = "refused"
    NOT_DELETED_NEVER_CREATED = "not_deleted_never_created"
    NOT_DELETED_NEVER_ATTEMPTED = "not_deleted_never_attempted"
    SUPERSEDED = "superseded"
    #: Created by this job, but another installation now uses it too: this
    #: installation's use is removed and the resource keeps running.
    RETAINED_SHARED = "retained_shared"


class UpdateStatus(StrEnum):
    """Per-resource update outcome — a **third axis**, written only by the update machine.

    Not a reuse of ``create_status``, and that is the load-bearing decision.
    ``create_status`` is frozen once the job is terminal precisely so the
    creation record stays true; writing an update outcome into it would mean an update
    **overwrites the record of the creation**, which is the exact bug that freeze was tightened
    to prevent. The three axes answer three different questions about one resource:

    * ``create_status`` — how did it come into existence?
    * ``rollback_status`` — why is it gone?
    * ``update_status`` — what did the update do to it?

    ``ADDED`` is separate from ``UPDATED`` because an added resource went through the
    *create* path and has a creation record of its own; reporting it as updated would
    claim an existing resource had changed. ``ORPHANED`` is separate from ``SKIPPED``
    because "the template stopped shipping this" and "you chose to stay on the old
    version" have nothing in common except that neither made a call.
    """

    PENDING = "pending"
    #: The existing resource was updated in place; the runtime id is unchanged, which
    #: is the entire point.
    UPDATED = "updated"
    #: New in the target version and created by this job.
    ADDED = "added"
    #: The target version changes nothing here.
    UNCHANGED = "unchanged"
    #: The user chose ``keep_mine``: this resource stays on the old template version.
    SKIPPED_KEPT_MINE = "skipped_kept_mine"
    #: In the source, absent from the target: this installation stopped consuming it,
    #: and it keeps running because another installation still uses it or the tenant
    #: modified it.
    ORPHANED = "orphaned"
    #: Absent from the target and this installation was its last consumer, so it was
    #: removed from its destination.
    REMOVED = "removed"
    #: New to this installation and already installed by another entry: adopted as a
    #: shared resource, with no destination call.
    ADOPTED = "adopted"
    #: Both sides changed the same field differently, and it was not resolved — either
    #: the park expired, or the destination reported a precondition failure at execution
    #: time, which means the plan is stale and re-previewing is the only correct answer.
    CONFLICT = "conflict"
    #: Could not be reasoned about: unverifiable base, no update route, or the resource
    #: is no longer in the tenant.
    REFUSED = "refused"
    #: The destination refused or errored on the update itself.
    FAILED = "failed"


#: Update outcomes where the resource ended up in a state the plan intended.
#:
#: ``ORPHANED`` and ``SKIPPED_KEPT_MINE`` count. Neither made a destination call and
#: both are *correct* outcomes — a job that reported failure because the user chose to
#: keep their own version would make the safe choice look like a broken one.
SATISFIED_UPDATE_STATUSES: frozenset[str] = frozenset(
    {
        UpdateStatus.UPDATED.value,
        UpdateStatus.ADDED.value,
        UpdateStatus.UNCHANGED.value,
        UpdateStatus.SKIPPED_KEPT_MINE.value,
        UpdateStatus.ORPHANED.value,
        UpdateStatus.REMOVED.value,
        UpdateStatus.ADOPTED.value,
    }
)

#: Update outcomes where the intended work did not happen.
#:
#: ``CONFLICT`` and ``REFUSED`` are in here rather than being neutral: a plan can only
#: be submitted once its conflicts are resolved and its refusals cleared, so a row still
#: carrying one at finalize means something changed under the run. That is a failure to
#: do what was approved, and calling it success would hide it.
#:
#: ``PENDING`` is in here too. It is not an outcome at all — it is the *absence* of one —
#: and at finalize that means a row the run never reached. Leaving it out of both sets
#: made it invisible to ``update_terminal_state_for``, so a job with outstanding work
#: reported ``completed`` and the retry ``update_retry_candidates`` offers for exactly
#: this row could never be reached.
UNSATISFIED_UPDATE_STATUSES: frozenset[str] = frozenset(
    {
        UpdateStatus.FAILED.value,
        UpdateStatus.CONFLICT.value,
        UpdateStatus.REFUSED.value,
        UpdateStatus.PENDING.value,
    }
)


class ResourceStatus(StrEnum):
    """The eighteen **presentation** statuses. Derived on read, never stored.

    Six come from the creation axis, six from the removal axis and six from the update
    axis; the union is what the job detail surface renders per row. Kept as one
    vocabulary rather than three, because a row has exactly one status a reader cares
    about at a time and ``resource_status`` below owns which one that is.
    """

    PENDING = "pending"
    CREATED = "created"
    CREATED_INACTIVE = "created_inactive"
    REUSED = "reused"
    FAILED = "failed"
    SKIPPED = "skipped"
    DELETED = "deleted"
    RETAINED_MODIFIED_SINCE_IMPORT = "retained_modified_since_import"
    REFUSED = "refused"
    NOT_DELETED_NEVER_CREATED = "not_deleted_never_created"
    NOT_DELETED_NEVER_ATTEMPTED = "not_deleted_never_attempted"
    SUPERSEDED = "superseded"
    RETAINED_SHARED = "retained_shared"
    #: The update axis, projected onto the same presentation vocabulary.
    UPDATED = "updated"
    ADDED = "added"
    UNCHANGED = "unchanged"
    SKIPPED_KEPT_MINE = "skipped_kept_mine"
    ORPHANED = "orphaned"
    CONFLICT = "conflict"
    #: Shared installations: released as the last consumer and removed, and adopted
    #: from another installation without a destination call.
    REMOVED = "removed"
    ADOPTED = "adopted"


def is_terminal(state: str) -> bool:
    """Whether ``state`` is a terminal job state. Compared by value, not identity."""
    return str(state) in TERMINAL_JOB_STATES


def resource_status(
    create_status: str,
    rollback_status: str = RollbackStatus.NONE.value,
    update_status: str = "",
) -> str:
    """Project the persisted axes onto one presentation status.

    Precedence is **rollback, then update, then creation**, and each step is a claim
    about which fact the reader is actually after:

    * the rollback axis wins whenever it is not ``none`` — once a resource has been
      rolled back, that is the fact, and showing the creation outcome would describe a
      state that no longer holds;
    * the update axis wins next, on an update job's rows: the row exists to report
      what the update did. It cannot mislead on an import job, because an import never
      writes this axis and an absent value falls straight through;
    * the creation outcome is the base case, and it is never *lost* — it is still on the
      item, which is the whole reason the axes are separate.

    An unrecognised value falls through rather than raising: this is a read-model
    projection over persisted data, and a job item written by a newer deployment must
    still be *readable* by an older one. It is the tier mapping's job to render an
    unknown value neutrally.
    """
    rollback = str(rollback_status or RollbackStatus.NONE.value)
    if rollback != RollbackStatus.NONE.value:
        return rollback
    update = str(update_status or "")
    if update and update != UpdateStatus.PENDING.value:
        return update
    return str(create_status)


class JobAction(StrEnum):
    """Actions a caller may take on a job. Rendered verbatim by the client."""

    CANCEL = "cancel"
    RETRY = "retry"
    ROLLBACK = "rollback"
    REACTIVATE = "reactivate"
    #: Adjudicate an update's conflicts and resume it. Offered only on a parked
    #: update, and it is the only way out of that park other than cancelling.
    RESOLVE_CONFLICTS = "resolve_conflicts"


#: Job kinds. ``import`` is the default so every existing reader and every persisted
#: item without the field keeps its meaning.
class JobKind(StrEnum):
    #: Installs an entry: creates or adopts its resources, upgrading shared ones whose
    #: installed version is below the entry's range.
    IMPORT = "import"
    #: Upgrades an installed entry to a newer release.
    UPDATE = "update"
    #: Uninstalls an entry: releases every resource it consumes, deleting those it was
    #: the last consumer of.
    UNINSTALL = "uninstall"


def update_retry_candidates(
    resource_states: Mapping[str, Mapping[str, Any]],
) -> tuple[str, ...]:
    """Resources a retry of an **update** would attempt.

    Reads the update axis only, and admits exactly two statuses: ``failed`` and
    ``pending``. The other two unsatisfied values are deliberately excluded, and for
    opposite reasons:

    * ``conflict`` — retrying applies a diff computed against a base that no longer
      describes the resource, silently discarding the edit that arrived during the run.
      The update design is explicit: a precondition failure is not a transient, and the remedy
      is to re-preview. Admitting it here would make the most destructive action in the
      update path one click away.
    * ``refused`` — the resource is gone, or its destination has no update route.
      Neither changes on a retry, so offering one would just fail again.

    ``pending`` is admitted because a row the run never reached is work still owed —
    which is also why :func:`update_terminal_state_for` must not let a job carrying one
    report ``completed``. The two functions agree or the retry offered here is
    unreachable.
    """
    return tuple(
        sorted(
            logical_id
            for logical_id, entry in resource_states.items()
            if str(entry.get("update_status", ""))
            in {UpdateStatus.FAILED.value, UpdateStatus.PENDING.value}
        )
    )


def update_terminal_state_for(
    resource_states: Mapping[str, Mapping[str, Any]],
    *,
    model_states: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    """Derive an update job's outcome from the update axis alone.

    Deliberately **not** ``terminal_state_for``. That function reads
    ``create_status``, and an update job's ``UPDATE`` rows have no creation of their
    own — every one of them would read as unsatisfied and the job would report
    ``failed`` having succeeded completely.

    ``unchanged``, ``skipped_kept_mine`` and ``orphaned`` all count as satisfied: none
    made a destination call, and all three are correct outcomes. A job that reported
    failure because the user chose to keep their own version would make the safe choice
    look like breakage — which is the same mistake ``reused`` corrected on the import
    side.

    ``pending`` counts as **unsatisfied**, and that is the one non-obvious clause.
    A row the run never reached is work still owed, and
    :func:`update_retry_candidates` already admits it as retryable — so treating it as
    neither satisfied nor failed let a job with outstanding work report ``completed``,
    at which point ``available_actions`` offers no retry and the row can never be
    driven. The two functions have to agree, or the retry candidate is unreachable by
    construction.
    """
    statuses = [str(entry.get("update_status", "")) for entry in resource_states.values()]
    satisfied = [s for s in statuses if s in SATISFIED_UPDATE_STATUSES]
    failed = [s for s in statuses if s in UNSATISFIED_UPDATE_STATUSES]
    if _any_model_failed(model_states):
        failed.append("model_failed")

    if failed and satisfied:
        return JobState.PARTIAL_FAILED.value
    if failed or not satisfied:
        return JobState.FAILED.value
    return JobState.COMPLETED.value


def rollback_candidates(resource_states: Mapping[str, Mapping[str, Any]]) -> tuple[str, ...]:
    """Resources a rollback would attempt to remove.

    **A predicate over the rows, never a job-state name.** A `failed` job has no
    candidates by construction and `completed` is excluded by policy, so the state
    names are *consequences* of this set rather than the test — gating on the name
    instead would strand live resources whenever a state and its contents disagree,
    which park-expiry and a resource-creating `cancelled` both produce.

    ``possibly_created`` rows are **included**: something may exist under the job's
    idempotency key, and excluding it is how a lost create response becomes a
    permanent orphan.

    ``reused`` rows are **excluded**, and this is the clause that makes idempotent import
    safe. A reused resource was already running before this job touched it — the job
    adopted it, it did not create it. Deleting it because a later import was rolled back
    would destroy something the tenant had and the job never made, which is strictly worse
    than the orphan this function exists to prevent. It is also why ``reused`` is its own
    status rather than a flag on ``created``: a predicate reading ``created`` would have
    swept these up silently.
    """
    landed = {CreateStatus.CREATED.value, CreateStatus.CREATED_INACTIVE.value}
    candidates = []
    for logical_id, entry in resource_states.items():
        already_rolled_back = str(entry.get("rollback_status", RollbackStatus.NONE.value))
        if already_rolled_back != RollbackStatus.NONE.value:
            continue
        addressable = str(entry.get("create_status", "")) in landed and entry.get(
            "runtime_resource_id"
        )
        if addressable or entry.get("possibly_created") is True:
            candidates.append(logical_id)
    return tuple(sorted(candidates))


def retry_candidates(resource_states: Mapping[str, Mapping[str, Any]]) -> tuple[str, ...]:
    """Resources a retry would attempt.

    Reads ``create_status`` **only** — never lineage liveness. A resource the tenant
    deliberately deleted after import must not be re-created by a retry.

    ``possibly_created`` rows are **excluded**: re-creating one could produce a second
    copy, and it is left for reconciliation. Note the deliberate asymmetry with
    :func:`rollback_candidates`, which includes them — the two answer opposite
    questions about the same uncertainty, and the safe answer differs.

    ``reused`` rows are excluded too, for the plainer reason that there is nothing to
    retry: the resource exists and this job already points at it.
    """
    landed = SATISFIED_CREATE_STATUSES
    return tuple(
        sorted(
            logical_id
            for logical_id, entry in resource_states.items()
            if (
                str(entry.get("create_status", "")) not in landed
                and entry.get("possibly_created") is not True
            )
            or _held_for_a_model(entry)
        )
    )


def _held_for_a_model(entry: Mapping[str, Any]) -> bool:
    """A created resource kept off for a self-hosted model: a retry asks for the model
    again and turns it on once it is ready."""
    return (
        str(entry.get("create_status", "")) == CreateStatus.CREATED_INACTIVE.value
        and entry.get("activated") is not True
        and (entry.get("error_code") == "TEMPLATE-037" or bool(entry.get("waiting_for_models")))
    )


def reactivate_candidates(resource_states: Mapping[str, Mapping[str, Any]]) -> tuple[str, ...]:
    """Resources a reactivation would attempt (activation recovery).

    A row qualifies when it **exists but is not live**: created_inactive, still addressable,
    never activated, and not since removed. Each clause excludes a different way of
    getting this wrong:

    * ``create_status == created_inactive`` — the only status that means "the resource is
      there and activation was refused". A `failed` row has nothing to activate and is
      retry's business; a `created` row is already live.
    * ``activated is not True`` — the third phase's own axis. A row that activated and was
      *then* marked inactive by something else must not be re-published: at a schema
      destination that is a 422 immutable refusal, and at a prompt destination it mints
      another version. Same guard the activate task holds, asserted here so the action is
      not even offered.
    * ``runtime_resource_id`` present — activation addresses the runtime resource. Without
      an id there is nothing to call, and ``possibly_created`` is deliberately **not**
      admitted: activating a resource that may not exist is a create by another name.
    * ``rollback_status == none`` — a resource the cleanup removed must never be revived.

    Note this reads the record only, never the destination: a resource the tenant
    deactivated by hand after import is indistinguishable here from one that never
    activated, and re-activating it is the honest reading of a row that says the import
    never got it live.
    """
    candidates = []
    for logical_id, entry in resource_states.items():
        if str(entry.get("create_status", "")) != CreateStatus.CREATED_INACTIVE.value:
            continue
        if entry.get("activated") is True:
            continue
        if not entry.get("runtime_resource_id"):
            continue
        if (
            str(entry.get("rollback_status", RollbackStatus.NONE.value))
            != RollbackStatus.NONE.value
        ):
            continue
        candidates.append(logical_id)
    return tuple(sorted(candidates))


def available_actions(
    *,
    state: str,
    resource_states: Mapping[str, Mapping[str, Any]],
    active_action: str = ActiveAction.NONE.value,
    in_flight_tasks: int = 0,
    kind: str = JobKind.IMPORT.value,
) -> list[str]:
    """Which actions this job can take right now. **The** answer.

    Computed here and rendered verbatim, because a client-side copy of this predicate
    is a second implementation of the transition table whose failure mode is a *silent
    false negative*: a predicate of "has a row with `created`" withholds Roll back from
    a job whose only landed resource is `created_inactive`, leaving live tenant
    resources with no rendered cleanup path.

    A terminal job simply *lacks* the actions it cannot take — nothing is returned
    disabled, so there is no state for the UI to reason about.

    ``kind`` splits the two job kinds where their actions genuinely differ, rather than
    letting the import predicates run over an update's rows and answer from an axis
    they do not understand. The differences are stated at their branch below.
    """
    terminal = is_terminal(state)
    settled = terminal and in_flight_tasks == 0
    locked = str(active_action or ActiveAction.NONE.value) != ActiveAction.NONE.value

    actions: list[str] = []

    # Cancel is the one action that operates *while* work is in flight, so it cannot
    # require the lock to be free — requiring it would make cancel unavailable exactly
    # when it is needed. Cancel is scoped to the states where scheduling continues; a
    # parked update is one of them for the same reason a parked import is.
    if state in {
        JobState.AWAITING_BINDINGS.value,
        JobState.AWAITING_CONFLICT_RESOLUTION.value,
        JobState.IN_PROGRESS.value,
    }:
        actions.append(JobAction.CANCEL.value)

    if str(kind) in {JobKind.UPDATE.value, JobKind.UNINSTALL.value}:
        # An update (and an uninstall, which runs on the same update axis) offers a
        # **strict subset**, and the two omissions are the point.
        #
        # *No rollback.* An update changes resources; it never created most of them, and
        # `rollback_candidates` reads the creation axis — pointed at an update's rows it
        # would offer to delete whatever the update happened to ADD while leaving
        # everything it updated untouched. That is not a rollback of anything a user
        # asked about. Reverting an update is per-resource and per-destination,
        # and the product rules out removal outright.
        #
        # *No reactivate.* An update's activation is part of its own verb
        # (`post_update_activate`), so an inactive row after an update means the
        # update failed, and the answer is retry.
        if state == JobState.AWAITING_CONFLICT_RESOLUTION.value and not locked:
            actions.append(JobAction.RESOLVE_CONFLICTS.value)
        if (
            settled
            and not locked
            and state in {JobState.PARTIAL_FAILED.value, JobState.FAILED.value}
            and update_retry_candidates(resource_states)
        ):
            actions.append(JobAction.RETRY.value)
        return actions

    # Retry and rollback require **settled**, not merely terminal: a task
    # already dispatched can still land a resource-created write, and starting either
    # against a moving record races that write.
    if settled and not locked:
        if state in {
            JobState.PARTIAL_FAILED.value,
            JobState.FAILED.value,
            JobState.CANCELLED.value,
        } and retry_candidates(resource_states):
            actions.append(JobAction.RETRY.value)

        if state in {
            JobState.PARTIAL_FAILED.value,
            JobState.CANCELLED.value,
        } and rollback_candidates(resource_states):
            actions.append(JobAction.ROLLBACK.value)

        # Reactivate is offered on exactly the two states where `terminal_state_for` is a
        # fixpoint, because an activation-only run still ends in `finalize` and finalize
        # re-derives the outcome:
        #
        # * `completed` — landed rows only, so it re-derives `completed`.
        # * `partial_failed` — a failed row and a landed row, both untouched by
        #   activation, so it re-derives `partial_failed`.
        #
        # `cancelled` is excluded even though it can carry an inactive row, and that is
        # the whole reason this list is not "every terminal state": its rows are landed
        # plus never-attempted, which `terminal_state_for` reads as `completed` — so
        # reactivating a cancelled job would quietly relabel it as one that finished,
        # erasing the fact a user stopped it. Recovery there is retry (which genuinely
        # finishes the work) or rollback.
        if state in {
            JobState.COMPLETED.value,
            JobState.PARTIAL_FAILED.value,
        } and reactivate_candidates(resource_states):
            actions.append(JobAction.REACTIVATE.value)

    return actions


def job_envelope(
    *,
    plan: Mapping[str, Any],
    resource_states: Mapping[str, Mapping[str, Any]],
    state: str = JobState.PENDING.value,
    job_id: str | None = None,
    eligibility: Mapping[str, Any] | None = None,
    available_actions: Sequence[str] = (),
    settled: bool = False,
    binding_requirements: Sequence[Mapping[str, Any]] = (),
    model_states: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the job read model — the **one** shape three surfaces render.

    The frozen-plan rule requires a preview to return a job-shaped envelope so that one renderer
    serves the preview, the running job and the rollback confirmation. That only
    holds if the shape has a single constructor: two builders producing
    "compatible" documents is how a preview comes to promise a creation order the
    job then contradicts, which UJ-1 step 4 makes a commitment.

    A preview passes ``job_id=None`` and nothing else: it is not a job, it has no
    actions, and it is not settled. The job detail read passes the
    persisted values through the same call and adds only its own persisted fields
    (``version``, ``active_action``, ``in_flight_tasks``, timestamps) — it does not
    rebuild this.

    ``resource_status`` is projected here rather than left to the client, and the
    counts are derived in the same pass as the rows they summarize.
    """
    rows = [
        {
            "resource_logical_id": logical_id,
            "status": resource_status(
                str(entry.get("create_status", CreateStatus.PENDING.value)),
                str(entry.get("rollback_status", RollbackStatus.NONE.value)),
                str(entry.get("update_status", "")),
            ),
            **dict(entry),
        }
        for logical_id, entry in resource_states.items()
    ]

    return {
        # Present and null on a preview rather than absent: a client branching on
        # key presence and a client branching on null are different clients, and
        # the renderer has to be one.
        "job_id": job_id,
        "state": str(state),
        "settled": settled,
        "plan": dict(plan),
        "resource_states": rows,
        "counts": resource_counts(resource_states),
        "eligibility": dict(eligibility) if eligibility is not None else None,
        # The server decides what is actionable. A preview offers nothing,
        # because there is no job to act on.
        "available_actions": list(available_actions),
        # Exactly what a rollback would delete. Server-computed for the same reason the
        # actions are: the confirmation dialog has to list the *real* blast radius, and a
        # client-side "rows that look created" predicate would omit `possibly_created` —
        # the one row class whose omission turns a lost create response into a permanent
        # orphan. Empty on a preview and on any job with nothing to remove.
        "rollback_candidates": list(rollback_candidates(resource_states)),
        # One row per (node, requirement) — the *resolution*, not the declaration.
        # Separate from `plan["bindings"]` because the plan is frozen at submission
        # and the answers arrive later: folding them into the plan would rewrite
        # an immutable record, and keeping a second `resolved` flag on it would be two
        # answers to "is this settled". A parked job names each unresolved requirement
        # against its node from here.
        "binding_requirements": [dict(row) for row in binding_requirements],
        # One row per self-hosted model the plan needs, as the job last heard from the
        # Models Service: waiting, ready or failed. Empty on a preview, whose plan
        # carries what the import *would* do about each.
        "models": [
            {"model_id": model_id, **{k: v for k, v in dict(row).items() if k != "model_id"}}
            for model_id, row in sorted((model_states or {}).items())
        ],
    }


def resource_counts(resource_states: Mapping[str, Mapping[str, object]]) -> dict[str, int]:
    """Derive the count block for both stat strips.

    Never stored. Keyed by the *presentation* status so the strip and the rows it
    summarizes are computed from one function — a separately-summed strip is how
    "3 created, 1 not attempted" comes to appear beside four created rows.

    ``total`` is included because the strip's denominator has to come from the same
    pass as its numerators.
    """
    counts: dict[str, int] = {status.value: 0 for status in ResourceStatus}
    for entry in resource_states.values():
        status = resource_status(
            str(entry.get("create_status", CreateStatus.PENDING.value)),
            str(entry.get("rollback_status", RollbackStatus.NONE.value)),
            str(entry.get("update_status", "")),
        )
        counts[status] = counts.get(status, 0) + 1
    counts["total"] = len(resource_states)
    return counts


def park_terminal_state(resource_states: dict[str, dict[str, Any]]) -> str:
    """Terminal state for an **expired park** — a different question from a finished run.

    ``terminal_state_for`` answers "the run is over, how did it go", and for
    created-with-nothing-failed the answer is ``completed``. That is the wrong answer
    here: a park that expired having created two of four resources did not *complete* —
    the other two were never attempted, and calling it completed would deny the user the
    rollback that two orphans call for.

    So: nothing created is ``failed``, anything created is ``partial_failed``.
    Asserted beside ``terminal_state_for`` in one test so the divergence reads as
    intentional rather than as one of them being wrong.
    """
    landed = [
        str(entry.get("create_status", ""))
        for entry in resource_states.values()
        if str(entry.get("create_status", ""))
        in {CreateStatus.CREATED.value, CreateStatus.CREATED_INACTIVE.value}
    ]
    return JobState.PARTIAL_FAILED.value if landed else JobState.FAILED.value


def _any_model_failed(model_states: Mapping[str, Mapping[str, Any]] | None) -> bool:
    return any(str(row.get("state")) == "failed" for row in (model_states or {}).values())


def terminal_state_for(
    resource_states: dict[str, dict[str, Any]],
    *,
    model_states: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    """Derive the job outcome from the creation axis alone.

    * ``partial_failed`` requires **≥1** row whose creation *failed*.
    * ``failed`` requires **zero** rows satisfied.
    * everything else is ``completed`` — including a job carrying
      ``created_inactive`` rows.

    That last clause is the one that gets implemented wrongly. Reading "all
    activated" as the completion condition would make an ordinary
    scope-insufficient binding produce a rollback-eligible job and report "2 of 4
    created" when 4 of 4 were. ``created_inactive`` is a **resource** status and
    never a job outcome.

    ``reused`` counts as satisfied: an import that found everything it needed already
    running has *succeeded*, and reporting it failed because it created nothing would make
    idempotence look like breakage — which is the whole point of the claim record.

    A self-hosted model that did not become ready counts as a failure (``model_states``):
    the resources that need it exist but stay off, so the import did not do what it was
    asked, and Retry and Rollback are offered.
    """
    statuses = [str(entry.get("create_status", "")) for entry in resource_states.values()]
    satisfied = [s for s in statuses if s in SATISFIED_CREATE_STATUSES]
    failed = [s for s in statuses if s == CreateStatus.FAILED.value]
    if _any_model_failed(model_states):
        failed.append("model_failed")

    if failed and satisfied:
        return JobState.PARTIAL_FAILED.value
    if failed and not satisfied:
        return JobState.FAILED.value
    if not satisfied:
        # Nothing failed and nothing satisfied — an empty or wholly skipped plan.
        return JobState.FAILED.value
    return JobState.COMPLETED.value


def recorded_destination_scope(resource_state: Any) -> str | None:
    """The partition selector the create phase recorded on one resource's row.

    ``None`` for every destination with a single partition, and for a row written
    before the axis existed — both resolve to the caller's own tenant, which is the
    safe default (see ``import_task.authored_scope``).

    **Lives here, in the domain, because two workers read it and neither owns it.**
    The create phase writes ``destination_scope`` from the authored body's own
    ``scope``; the rollback phase has to address the resource at the partition it was
    actually created in, and a *removal* aimed at the wrong partition archives the
    platform default that every tenant on the deployment resolves — so a tenant
    undoing their own import would remove everybody's. That makes this reader's
    agreement between the two phases load-bearing rather than incidental, and a
    private copy in each worker is precisely how the two come to disagree.
    """
    if not isinstance(resource_state, dict):
        return None
    value = resource_state.get("destination_scope")
    return str(value).strip() or None if isinstance(value, str) else None
