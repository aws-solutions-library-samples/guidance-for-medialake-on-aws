"""The import job item — the sole authority on what an import did. Pure Python.

One item per job, and **every observable fact about an import is read from
it**, never from Step Functions. Step Functions is the executor; this record is the
truth. That is what lets the API and the UI never disagree, and it is why no read
path is permitted to call ``DescribeExecution``.

**The full shape ships at creation.** Bindings and rollback
*extend* this item rather than reshape it, so every field they need exists from the
first write even when its value is trivially empty: both per-resource axes, the
``active_action`` lock, ``active_execution_arn``, ``in_flight_tasks``, ``version``,
``ttl``. A field added later would mean a migration on live jobs, and a job whose
shape depends on when it was created is a read path with two branches forever.

**What is deliberately absent:**

* **Counts.** Derived on read from ``resource_states`` (``import_state.resource_counts``).
  A stored count is a number that can disagree with the rows it counts.
* **``settled``.** Derived: terminal **and** ``in_flight_tasks == 0``.
  Storing it would let it be written while a task is still in flight, which is the
  exact window that makes a late resource-created write unobservable.
* **``scope``-style duplicated facts.** ``tenant_id`` is a projection of ``PK``,
  stamped on read, never persisted independently — the same rule the catalog's
  ``owner_tenant_id`` follows.

"""

from __future__ import annotations

from typing import Any

from domain.import_state import ActiveAction, JobKind, JobState, is_terminal
from pydantic import Field, computed_field

from shared_utilities.models import InternalModel

__all__ = [
    "IMPORT_CONTROL_SK",
    "IMPORT_JOB_SK_PREFIX",
    "ImportJob",
    "RunParameters",
    "UpdateParameters",
    "job_sk",
]

#: Sort keys on the imports table. ``IMPORTJOB#{sortableId}`` orders newest-first
#: natively under ``ScanIndexForward=False`` because the id is time-sortable.
IMPORT_JOB_SK_PREFIX = "IMPORTJOB#"

#: The per-tenant concurrency control item. One row, not a scan.
IMPORT_CONTROL_SK = "IMPORTCONTROL"


def job_sk(job_id: str) -> str:
    """Sort key for a job id."""
    return f"{IMPORT_JOB_SK_PREFIX}{job_id}"


class RunParameters(InternalModel):
    """What the job was asked to do. **Written once at creation, never rewritten.**

    This is the audit answer to "what did this import actually run with", and it is
    only trustworthy if nothing can revise it after the fact. The API is the sole
    writer, and no state machine, event consumer or recovery path touches it.

    It carries the **plan** as well as the inputs, because the frozen-plan rule requires the plan to
    be computed once and re-read by every task: a task that re-planned could pick a
    different creation order than the one the user was shown and agreed to.
    """

    #: The entry reference, exactly as ``import_plan.EntryRef`` serializes it.
    entry: dict[str, Any] = Field(default_factory=dict)
    #: Values supplied at submission, keyed **verbatim** by variable name.
    #: Never credentials — publish-time validation forbids secret-shaped variable
    #: declarations and submission re-checks the values.
    variables: dict[str, Any] = Field(default_factory=dict)
    #: Binding selections, keyed verbatim by binding ref. Empty until bindings are chosen.
    bindings: dict[str, Any] = Field(default_factory=dict)
    #: The plan document (``import_plan.ImportPlan.to_api_response()``).
    plan: dict[str, Any] = Field(default_factory=dict)
    #: The submitting caller's permissions, frozen at submission so the destination
    #: seam can re-authorize as that actor. Recorded here rather than
    #: re-resolved at create time because a job parked in ``awaiting_bindings`` can
    #: outlive the resolution, and because the *ceiling* is the service identity —
    #: the intersection is what keeps this safe even though it is caller-supplied.
    #:
    #: Note the deliberate limit: the owner **rejected** treating a job as
    #: pre-authorized, so a revoked user's parked job still cannot exceed the
    #: authorizer's live view of the service ceiling.
    actor_permissions: list[str] = Field(default_factory=list)
    #: Present only on an ``update`` job. Absent (``None``) on an import rather than
    #: an empty object, so "is this an update" has one answer and not two that can
    #: disagree with ``kind``.
    update: UpdateParameters | None = None


class UpdateParameters(InternalModel):
    """What an update job was asked to do. Written once, like everything here.

    **A new job, never a mutation of the old one**. A
    terminal job is closed to everything except ``ttl`` and ``create_status`` is frozen, so an
    update that wrote into the originating job would change an audit record and a
    rollback report after the fact. Making it a first-class job also means the whole
    import machine applies unchanged: a free audit trail, a free progress surface, free
    recovery.

    ``source_job_id`` is therefore a **read-only reference**. Nothing on this side ever
    writes to that job.
    """

    #: The import this updates. Read-only.
    source_job_id: str = ""
    #: The version the tenant is on now, and the pinned target. ``to_version`` is
    #: never ``"latest"``: a plan that resolved "latest" at execution time would act on
    #: a release published after the user approved it.
    from_version: str = ""
    to_version: str = ""
    #: ``resource_logical_id`` → ``keep_mine`` | ``take_theirs`` | ``merge``. Supplied
    #: at submission for resources the preview reported as conflicted, or later through
    #: the conflicts route while the job is parked.
    choices: dict[str, str] = Field(default_factory=dict)
    #: The frozen update plan (``update_plan.UpdatePlan.to_api_response()``).
    #:
    #: Separate from ``RunParameters.plan`` rather than overloading it: the two are
    #: different documents with different fields, and a single key holding either shape
    #: would make every reader test which it had. The import plan stays on the base
    #: field because the update's ``ADD`` path reuses the import create machinery
    #: verbatim and reads variables, bindings and levels from exactly where it always
    #: has.
    plan: dict[str, Any] = Field(default_factory=dict)
    #: Pre-update snapshots of the fields an irreversible update will overwrite,
    #: keyed by ``resource_logical_id``.
    #:
    #: Only for destinations with no version axis — agents, in practice. Bounded to the
    #: fields the update touches rather than the whole resource, because this is tenant
    #: content living in a job record and the smallest sufficient copy is the only
    #: defensible amount. It exists because "we changed your agent and cannot undo it"
    #: is not an acceptable outcome of clicking a chip.
    pre_update_snapshots: dict[str, Any] = Field(default_factory=dict)


class ImportJob(InternalModel):
    """One import job. The item, minus the structural keys the repository adds."""

    job_id: str
    #: Projection of ``PK``, stamped on read. Never written independently.
    tenant_id: str = ""
    state: str = JobState.PENDING.value
    #: ``import`` or ``update``. Defaulted so every persisted item written before the
    #: update planner existed reads as the import it is, with no migration.
    #:
    #: Read by ``available_actions``, which offers an update a strict subset: no
    #: rollback (an update did not create most of what it touched, and the product rules out
    #: removal) and no reactivate (activation is part of the update's own verb).
    kind: str = JobKind.IMPORT.value

    #: Written once. The repository refuses to include it in any update.
    run_parameters: RunParameters = Field(default_factory=RunParameters)

    #: ``resource_logical_id`` → the two axes plus lineage and error detail. Built
    #: by ``import_plan.initial_resource_states`` so the preview envelope and a
    #: freshly created job are the same document.
    resource_states: dict[str, dict[str, Any]] = Field(default_factory=dict)

    #: The single-flight lock. Claimed in the write that starts work.
    active_action: str = ActiveAction.NONE.value
    #: Operational handle for cancel only. **No read path may call Step Functions
    #: with it** — it exists so ``StopExecution`` has an argument.
    active_execution_arn: str | None = None
    #: Resume bearer credential. Stripped from every response model, null in
    #: every event, and only ``infra/sfn_callback.py`` may consume it.
    task_token: str | None = None

    #: Incremented on dispatch, decremented by the task's own conditional write
    #: ``settled`` is derived from it, never stored.
    in_flight_tasks: int = 0

    #: Monotonic; every conditional write asserts it. This is what makes a late
    #: resource-created write after a cancel safe rather than a race.
    version: int = 1

    #: Written **only** at the terminal transition, so a job
    #: parked in ``awaiting_bindings`` — which may wait on a human indefinitely —
    #: never expires out from under the person it is waiting for.
    ttl: int | None = None

    #: Non-fatal facts about how this run was allowed to start — a ``warning_only``
    #: environment gap, a content conflict the planner found. Written once at
    #: creation beside ``run_parameters``: they describe the *submission*, so a later
    #: write would mean the record of how the job started had changed.
    warnings: list[str] = Field(default_factory=list)

    performed_by: str = ""
    #: True when the initiating actor was the deploy-time system installer. Retry
    #: and rollback on such a job require ``templates:admin`` rather than
    #: ``templates:import``, or an Editor could delete the tenant's
    #: default pipelines.
    system_actor: bool = False

    #: ``model id -> state`` for every self-hosted model the plan needs, as the Models
    #: Service last answered (``domain.model_wait``). Written by the job's own
    #: ``ensure_models`` and ``check_models`` steps; empty when the plan needs none.
    model_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    #: When the job started waiting for a model; the wait limit runs from here.
    models_wait_started_at: str | None = None

    created_at: str = ""
    updated_at: str = ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def terminal(self) -> bool:
        """Whether this job's run has ended. Not the same as settled."""
        return is_terminal(self.state)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def settled(self) -> bool:
        """Terminal **and** nothing still in flight.

        The distinction is load-bearing: cancel stops *scheduling*, so a task
        already dispatched can still land a resource-created write after the
        terminal transition. A client that stopped polling at terminal would
        permanently render "stopped clean" over a live tenant resource.
        """
        return self.terminal and self.in_flight_tasks == 0

    def to_api_response(self) -> dict[str, Any]:
        """Serialize for the wire, **without** the task token."""
        return self.model_dump(mode="json", exclude={"task_token"}, exclude_none=True)
