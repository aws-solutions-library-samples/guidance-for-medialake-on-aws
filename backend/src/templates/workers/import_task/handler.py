"""Import state machine task handler — plan · create · activate · finalize.

One Lambda, dispatched by ``action``, because the four phases share the same job
read, the same actor derivation and the same conditional-write discipline; four
Lambdas would be four copies of that.

**State I/O carries references only**. Step Functions caps task and state
payloads at 256 KiB — tighter than the job item's own budget — so an event carries
``job_id``, ``tenant_id``, a level index and a ``resource_logical_id``, never the
plan, the variables or a resource body. Every phase re-reads the plan from the job
item, which is also what makes "no secrets in execution history" structurally true
rather than merely intended.

Actions:

``plan``      Resolve the release, substitute and validate, decide whether the job
              parks, and move ``pending → validating → in_progress`` (or
              ``awaiting_bindings``). Returns the level structure the machine
              iterates.
``create``    Create ONE resource through the signed destination seam and record the outcome on
              that resource's ``create_status`` axis.
``activate``  Activate one created resource. A refusal is ``created_inactive``, not
              a creation failure.
``finalize``  Derive and write the terminal job state. **The last write of a run**,
              so it runs only after every per-resource write has landed.

"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.bindings import (
    binding_key,
    resolve_requirements,
    split_logical_node_ref,
    unresolved_required_refs,
    unsatisfied_activation_refs,
)
from domain.body_render import ChecksumMismatchError, RenderInputs, render_destination_body
from domain.errors import (
    ArtifactIntegrityError,
    DependencyNotCreatedError,
    InstallBlockedError,
    ResourceBusyError,
)
from domain.import_job import ImportJob
from domain.import_plan import ImportPlan, PlannedResource, build_plan
from domain.import_state import (
    UNATTEMPTED_CREATE_STATUSES,
    ActiveAction,
    CreateStatus,
    JobKind,
    JobState,
    UpdateStatus,
    park_terminal_state,
    recorded_destination_scope,
    terminal_state_for,
    update_terminal_state_for,
)
from domain.lineage import LandedResource, landed_resources
from domain.model_wait import (
    WAITING,
    any_waiting,
    checked_states,
    failed_models,
    gate_for,
    model_failure_message,
    requested_states,
    wanted_models,
)
from domain.resolution import Action
from domain.resource_refs import (
    UnresolvedResourceReferenceError,
    blocking_dependencies,
)
from domain.rollback import (
    destination_revision,
    destination_updated_at,
    upgrade_baseline_may_advance,
)
from domain.update_plan import Disposition
from infra.artifact_store import S3ArtifactStore
from infra.destinations import (
    DESTINATION_SPECS,
    WORKER_TIMEOUT_SECONDS,
    Actor,
    DestinationClient,
    OutcomeKind,
)
from infra.imports_repository import ImportsRepository
from infra.installation_effects import (
    TransientReleaseError,
    adopt_resource,
    installation_key_of,
    installation_models,
    land_created,
    land_upgraded,
    plan_row,
    release_leases,
    release_resource,
    write_installation,
)
from infra.installations_repository import InstallationsRepository
from infra.orchestrator import RunMode
from infra.plan_loader import load_plan_source
from infra.repositories import TemplatesRepository

try:
    # Lambda packaging puts this directory at the root, so `update` is top-level.
    from update import update_plan_doc, update_resource, update_row
except ImportError:  # pragma: no cover — package-relative import path in tests
    from .update import update_plan_doc, update_resource, update_row

logger = Logger()
tracer = Tracer()

__all__ = ["handler"]


# ---------------------------------------------------------------------------
# Adapters — built per invocation so tests can swap one seam
# ---------------------------------------------------------------------------


def _imports_repo() -> ImportsRepository:
    return ImportsRepository(os.environ["TEMPLATE_IMPORTS_TABLE_NAME"])


def _installations() -> InstallationsRepository:
    return InstallationsRepository(os.environ["TEMPLATE_IMPORTS_TABLE_NAME"])


def _catalog_repo() -> TemplatesRepository:
    return TemplatesRepository(os.environ["TEMPLATES_TABLE_NAME"])


def _artifacts() -> S3ArtifactStore:
    return S3ArtifactStore(os.environ["TEMPLATES_ARTIFACTS_BUCKET"])


def _destinations() -> DestinationClient:
    return DestinationClient(timeout_seconds=WORKER_TIMEOUT_SECONDS)


#: The partition selector the create phase recorded on a resource's row, aliased under
#: this module's historical local name so its several call sites read unchanged.
#:
#: The definition lives in ``domain.import_state`` because the ROLLBACK worker needs the
#: identical reader: a resource must be removed from the partition it was created in,
#: and a removal aimed at the wrong one archives the platform default that every tenant
#: on the deployment resolves. Two private copies of that agreement is exactly how the
#: two phases come to disagree.
_recorded_scope = recorded_destination_scope


def _activation_version(planned: PlannedResource, entry: dict[str, Any]) -> str:
    """The version an activation names: the publish's minted version, or — for a
    destination that publishes the TEMPLATE's version (prompts) — the planned
    resource's own resolved version."""
    spec = _destinations().spec_for(planned.destination)
    if spec is not None and spec.activate_version_source == "template":
        return planned.resolved_version
    return str(entry.get("seed_version") or "")


def _actor_for(job: ImportJob) -> Actor:
    """Derive the acting identity from the job's recorded initiator.

    A *creation* legitimately acts as the user who submitted the import. Retry and
    rollback derive their own actor from the initiating action instead —
    never from here — which is why this function is only reached by the create and
    activate phases.
    """
    return Actor.for_user(
        tenant_id=job.tenant_id,
        user_id=job.performed_by,
        permissions=job.run_parameters.actor_permissions,
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


@tracer.capture_lambda_handler
def handler(event: dict[str, Any], _context: LambdaContext) -> dict[str, Any]:
    """Dispatch one state-machine task."""
    action = str(event.get("action", "")).strip()
    tenant_id = str(event.get("tenant_id", ""))
    job_id = str(event.get("job_id", ""))
    logger.append_keys(job_id=job_id, tenant_id=tenant_id, action=action)

    if action == "plan":
        return _plan(tenant_id, job_id)
    if action == "park":
        return _park(tenant_id, job_id, str(event.get("task_token", "")))
    if action == "park_expired":
        return _park_expired(tenant_id, job_id)
    if action == "create":
        return _create(
            tenant_id,
            job_id,
            str(event.get("resource_logical_id", "")),
            mode=str(event.get("mode") or RunMode.IMPORT.value),
        )
    if action == "activate":
        return _activate(
            tenant_id,
            job_id,
            str(event.get("resource_logical_id", "")),
            # Which phases this execution is running. The activate task needs it because
            # a reactivation must touch ONLY the rows the action was offered for — see
            # `_activate`.
            mode=str(event.get("mode", RunMode.IMPORT.value)),
        )
    if action == "ensure_models":
        return _ensure_models(tenant_id, job_id)
    if action == "ensure_models_failed":
        return _ensure_models_failed(tenant_id, job_id)
    if action == "check_models":
        return _check_models(tenant_id, job_id)
    if action == "finalize":
        return _finalize(tenant_id, job_id)
    raise ValueError(f"unknown import task action {action!r}")


# ---------------------------------------------------------------------------
# ensure_models / check_models — the self-hosted models the plan needs
# ---------------------------------------------------------------------------

#: The ``mode`` of the pass that runs after the model wait: it touches only the rows
#: held back for a model (``waiting_for_models``), creating deferred upgrades and
#: activating held-back resources. A cross-boundary contract with the state machine.
MODELS_PASS = "models"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def _models_result(job: ImportJob, states: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "job_id": job.job_id,
        "tenant_id": job.tenant_id,
        "has_models": bool(states),
        "waiting": any_waiting(states),
        "failed": failed_models(states),
    }


def _wanted(job: ImportJob) -> list[tuple[str, str, tuple[str, ...]]]:
    if str(job.kind) == JobKind.UNINSTALL.value:
        # An uninstall leaves the models: they are deployment-wide, and another package
        # or another tenant may run them.
        return []
    return wanted_models(job.run_parameters.plan or {})


def _ensure_models(tenant_id: str, job_id: str) -> dict[str, Any]:
    """Ask the Models Service for every model the frozen plan needs. Runs before creation.

    One call for all of them, as the importing user, so the Models Service decides what
    this user's import may install. A model that is already ready is ``ready``; one being
    installed is ``waiting``; one that waiting cannot fix has ``failed``, and the
    resources that need it will not be turned on. Resets the wait clock, so a retry or a
    reactivation waits afresh.

    An unreachable Models Service raises ``TransientDestinationError`` for the machine's
    retrier; when the retries run out, ``ensure_models_failed`` records every model failed.
    """
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    wanted = _wanted(job)
    if not wanted:
        return _models_result(job, {})
    outcomes = _destinations().ensure_runtime_models(
        actor=_actor_for(job),
        requirements=[(model_id, version_range) for model_id, version_range, _ in wanted],
    )
    if outcomes is None:
        raise TransientDestinationError("the Models Service could not be asked for the models")
    states = requested_states(wanted, outcomes, now=_iso(_utc_now()))
    repo.set_model_states(tenant_id=tenant_id, job_id=job_id, model_states=states, reset_wait=True)
    logger.info(
        "Asked for the models the plan needs",
        extra={"models": {m: s["state"] for m, s in states.items()}},
    )
    return _models_result(job, states)


def _ensure_models_failed(tenant_id: str, job_id: str) -> dict[str, Any]:
    """The Models Service could not be reached after every retry: each model failed."""
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    wanted = _wanted(job)
    states = requested_states(wanted, None, now=_iso(_utc_now()))
    if states:
        repo.set_model_states(
            tenant_id=tenant_id, job_id=job_id, model_states=states, reset_wait=True
        )
    logger.error("Could not ask for the models the plan needs", extra={"models": sorted(states)})
    return _models_result(job, states)


def _check_models(tenant_id: str, job_id: str) -> dict[str, Any]:
    """Ask again, with a dry run, about the models still being installed.

    The machine calls this every ``CHECK_INTERVAL_SECONDS`` while it returns
    ``waiting``. A failed read keeps a model waiting; only ``WAIT_LIMIT_SECONDS`` from
    the first check ends the wait for it.
    """
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    states = dict(job.model_states or {})
    if _cancelled(job):
        # Cancel stops the wait. The model keeps installing; the job page shows it as
        # still installing, and Retry turns the pipeline on once it is ready.
        return {**_models_result(job, states), "waiting": False}
    if not any_waiting(states):
        return _models_result(job, states)
    now = _utc_now()
    started = job.models_wait_started_at or _iso(now)
    try:
        waited = (now - datetime.fromisoformat(started.replace("Z", "+00:00"))).total_seconds()
    except ValueError:
        waited = 0.0
    asks = [
        (model_id, str(row.get("version_range") or ""))
        for model_id, row in sorted(states.items())
        if row.get("state") == WAITING
    ]
    outcomes = _destinations().ensure_runtime_models(
        actor=_actor_for(job), requirements=asks, dry_run=True
    )
    checked = checked_states(states, outcomes, now=_iso(now), waited_seconds=waited)
    repo.set_model_states(
        tenant_id=tenant_id, job_id=job_id, model_states=checked, wait_started_at=started
    )
    return _models_result(job, checked)


# ---------------------------------------------------------------------------
# park / park_expired
# ---------------------------------------------------------------------------


def _park(tenant_id: str, job_id: str, task_token: str) -> dict[str, Any]:
    """Store the resume credential and return **without completing the task**.

    The waiting state hands its callback token to this invocation; persisting it on the
    job item is the only way the bindings route can later resume *this* execution. The
    task deliberately does not finish — Step Functions keeps the state open until
    something calls back with the token, which is what makes the resume the *same*
    execution rather than a second one.

    The token is written and never returned. It is a bearer credential: whoever
    holds it can advance somebody else's import, so it goes on the item, is stripped from
    every response, is null in every event, and is consumable from exactly one module.
    """
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    # Either park is a park: an import waiting for bindings, or an update waiting for
    # conflict decisions. Same callback token, same custody, same contract — a parked job
    # waits for a person.
    if job.state not in {
        JobState.AWAITING_BINDINGS.value,
        JobState.AWAITING_CONFLICT_RESOLUTION.value,
    }:
        # The plan phase parks; this state only records the credential. A job that is
        # not parked has nothing to wait for, and storing a token on it would leave a
        # live callback against a job nobody will resume.
        logger.warning("Park token offered to a job that is not parked", extra={"state": job.state})
        return {"job_id": job_id, "parked": False, "state": job.state}

    repo.set_task_token(tenant_id=tenant_id, job_id=job_id, task_token=task_token)
    logger.info("Park credential stored; waiting for bindings")
    return {"job_id": job_id, "tenant_id": tenant_id, "parked": True, "state": job.state}


def _park_expired(tenant_id: str, job_id: str) -> dict[str, Any]:
    """End a park that outlived its deadline.

    The terminal state is **derived from what was created**, never assumed: a park that
    expired having created nothing is ``failed``, while one that had already created
    something before parking again is ``partial_failed`` — and the difference decides
    whether the user is offered a rollback. Assuming ``failed`` would deny cleanup for
    real debris.

    The credential is discarded and the concurrency slot released on the same write: the
    terminal transition already does both (it clears ``active_action``, stamps ``ttl`` and
    decrements the counter when it settles), so this needs no second write to get right.
    """
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    if job.terminal:
        # A cancel got here first. Nothing to do, and re-transitioning would fail the CAS.
        return {"job_id": job_id, "state": job.state, "already_terminal": True}

    final = repo.transition(
        tenant_id=tenant_id,
        job_id=job_id,
        from_state=job.state,
        # An update park derives from the update axis: `park_terminal_state` reads
        # `create_status`, which an update's rows do not set, so it would report every
        # expired update park as `failed` even when resources had already been updated
        # — and `failed` denies the rollback that real debris calls for.
        to_state=(
            update_terminal_state_for(job.resource_states)
            if str(job.kind) == JobKind.UPDATE.value
            else park_terminal_state(job.resource_states)
        ),
        expected_version=job.version,
        clear_task_token=True,
    )
    logger.info("Park expired", extra={"state": final.state, "settled": final.settled})
    return {"job_id": job_id, "tenant_id": tenant_id, "state": final.state}


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


def _plan(tenant_id: str, job_id: str) -> dict[str, Any]:
    """Validate inputs and settle whether the job can run.

    The plan itself was computed and frozen at submission (written once,
    immutably), so this phase does **not** recompute it — it validates that the plan
    is still executable and reports the level structure the machine iterates. That
    ordering is deliberate: a re-plan here could pick a different creation order
    than the one the user was shown and agreed to.

    An **update** takes the same path with a different frozen document and a different
    park condition; see :func:`_plan_update`.
    """
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    if str(job.kind) in _UPDATE_PLAN_KINDS:
        return _plan_update(repo, job)

    if job.state == JobState.IN_PROGRESS.value:
        # A **retry**: the route already claimed the lock and moved the job to
        # `in_progress` in one conditional write, so re-walking
        # `pending → validating → in_progress` here would be an undeclared transition
        # and would fail the CAS. The plan is unchanged — that is the point of a retry
        # being a new execution over the *same* record — so this phase only reports it.
        logger.info("Planning a retry over an existing record")
        validating = job
    else:
        validating = repo.transition(
            tenant_id=tenant_id,
            job_id=job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )

    plan_doc = validating.run_parameters.plan or {}
    levels = [list(level) for level in plan_doc.get("levels") or []]

    missing_variables = list(plan_doc.get("missing_variables") or [])
    # **Not** `plan_doc["unresolved_bindings"]`. That list was computed when the plan was
    # frozen, before anything had been supplied, so every binding in it reads unresolved
    # forever — a job whose bindings arrived *with* the submission would park anyway, and
    # a resumed job would park again on the way back through. The plan carries the
    # requirements; `run_parameters.bindings` carries the answers.
    unresolved_bindings = list(
        unresolved_required_refs(
            resolve_requirements(plan_doc.get("bindings") or (), validating.run_parameters.bindings)
        )
    )

    if validating.state == JobState.IN_PROGRESS.value:
        # Already running (a retry). No park branch: a retry may not re-park,
        # and the route refused it at submission if anything was unresolved.
        return {
            "job_id": job_id,
            "tenant_id": tenant_id,
            "state": validating.state,
            "parked": False,
            "levels": levels,
            "resource_ids": _plan_resource_ids(plan_doc),
            "level_count": len(levels),
        }

    if missing_variables or unresolved_bindings:
        # An unresolved required variable OR binding parks the job. Parking
        # rather than failing is what makes "collect later" possible at all.
        parked = repo.transition(
            tenant_id=tenant_id,
            job_id=job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.AWAITING_BINDINGS.value,
            expected_version=validating.version,
        )
        logger.info(
            "Job parked awaiting input",
            extra={
                "missing_variables": missing_variables,
                "unresolved_bindings": unresolved_bindings,
            },
        )
        return {
            "job_id": job_id,
            "tenant_id": tenant_id,
            "state": parked.state,
            "parked": True,
            "levels": levels,
            # The **same keys** the running branch returns. A parked job resumes into
            # the very same `$.plan`-scoped states, so a branch that omitted
            # `resource_ids` would synthesize perfectly and then die on `States.Runtime`
            # at the activation Map — the exact class of bug already hit once.
            "resource_ids": _plan_resource_ids(plan_doc),
            "level_count": len(levels),
            "missing_variables": missing_variables,
            "unresolved_bindings": unresolved_bindings,
        }

    running = repo.transition(
        tenant_id=tenant_id,
        job_id=job_id,
        from_state=JobState.VALIDATING.value,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=validating.version,
    )
    return {
        "job_id": job_id,
        "tenant_id": tenant_id,
        "state": running.state,
        "parked": False,
        "levels": levels,
        # The activation phase iterates these. Derived here from the **frozen plan**
        # rather than passed in with the execution input: the plan is the authority
        # and taking the id list from the start input would be a second
        # source of truth for the same fact — one the submitting route could get
        # wrong without anything noticing.
        "resource_ids": _plan_resource_ids(plan_doc),
        "level_count": len(levels),
    }


def _plan_resource_ids(plan_doc: dict[str, Any]) -> list[str]:
    """The plan's resource ids, in plan order. The activation phase iterates these."""
    return [
        str(row.get("resource_logical_id"))
        for row in plan_doc.get("resources") or []
        if row.get("resource_logical_id")
    ]


def _plan_update(repo: ImportsRepository, job: ImportJob) -> dict[str, Any]:
    """The plan phase for an update job (``PlanUpdate`` + ``ConflictGate``).

    Structurally identical to the import's: transition to ``validating``, report the
    frozen levels, park if anything is unanswered. Two differences, both about *which*
    document and *which* question:

    * the levels come from the frozen **update** plan, because an update's resource set
      is not the import's — it can add resources the import never had and skip ones the
      target dropped;
    * the park condition is an unresolved **conflict**, not an unresolved binding. The
      variables and bindings were settled by the original import and are carried forward
      verbatim, so there is nothing left to ask about them.

    The submit route already refuses a plan with unresolved conflicts, so a park here is
    the rare-but-real case of a conflict that appeared between the submit and the run.
    Parking rather than failing is what lets the user answer it without redoing the whole
    update.
    """
    tenant_id, job_id = job.tenant_id, job.job_id
    if job.state == JobState.IN_PROGRESS.value:
        # A retry, or a resume from the conflict park — the route already claimed the
        # lock and moved the job in one conditional write.
        validating = job
    else:
        validating = repo.transition(
            tenant_id=tenant_id,
            job_id=job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )

    plan_doc = update_plan_doc(validating)
    levels = [list(level) for level in plan_doc.get("levels") or []]
    choices = dict(
        validating.run_parameters.update.choices if validating.run_parameters.update else {}
    )
    unresolved = sorted(
        logical_id for logical_id in (plan_doc.get("conflicted") or ()) if logical_id not in choices
    )

    if unresolved and validating.state != JobState.IN_PROGRESS.value:
        parked = repo.transition(
            tenant_id=tenant_id,
            job_id=job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.AWAITING_CONFLICT_RESOLUTION.value,
            expected_version=validating.version,
            # The lock is RELEASED by parking. A parked job is not doing anything — it is
            # waiting for a person — and the lock's whole meaning is "an action is in
            # flight". Held here it made `resolve_conflicts` unavailable, because
            # `available_actions` correctly reads a held lock as work in progress: the park
            # became a dead end whose only exit was `cancel`. Nothing else releases it,
            # since release otherwise happens only on a terminal transition.
            active_action=ActiveAction.NONE.value,
        )
        logger.info("Update parked awaiting conflict decisions", extra={"unresolved": unresolved})
        return {
            "job_id": job_id,
            "tenant_id": tenant_id,
            "state": parked.state,
            "parked": True,
            "unresolved_conflicts": unresolved,
            "levels": levels,
            "resource_ids": _plan_resource_ids(plan_doc),
            "level_count": len(levels),
        }

    running = (
        validating
        if validating.state == JobState.IN_PROGRESS.value
        else repo.transition(
            tenant_id=tenant_id,
            job_id=job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.IN_PROGRESS.value,
            expected_version=validating.version,
        )
    )
    return {
        "job_id": job_id,
        "tenant_id": tenant_id,
        "state": running.state,
        "parked": False,
        "levels": levels,
        "resource_ids": _plan_resource_ids(plan_doc),
        "level_count": len(levels),
    }


# ---------------------------------------------------------------------------
# create
# ---------------------------------------------------------------------------


def _build_update_body(job: ImportJob, plan_row: dict[str, Any]) -> dict[str, Any]:
    """Render the **target** version's payload for one resource being updated.

    The same renderer the create path uses, against the target release and with the
    originating import's variables (:mod:`domain.body_render`). Rendering with anything
    else would send the destination a body that differs from the one the plan's diff was
    computed over — so the user would approve one change and the tenant would receive
    another.

    ``to_version`` comes off the frozen plan row, never from the catalog's current
    latest: the plan is the contract, and a release published between approval and
    execution must not be what lands.
    """
    resource_id = str(plan_row.get("source_resource_id", ""))
    version = str(plan_row.get("to_version", ""))
    record = _catalog_repo().get_standalone_release(resource_id, version)
    if record is None:
        raise ValueError(f"{resource_id}@{version} is no longer in the catalog")

    destination = str(plan_row.get("destination", ""))
    plan_doc = dict(job.run_parameters.plan or {})
    return render_destination_body(
        _artifacts().get_bytes(record.snapshot_s3_key),
        RenderInputs(
            content_type=getattr(record, "content_type", "") or "",
            resource_logical_id=str(plan_row.get("resource_logical_id", "")),
            destination=destination,
            source_resource_id=resource_id,
            resolved_version=version,
            resource_name=record.name or "",
            name_field=DESTINATION_SPECS[destination].name_field,
            name_slug=DESTINATION_SPECS[destination].name_slug,
            variables=job.run_parameters.variables or {},
            declared_variables=plan_doc.get("variables") or (),
            plan_bindings=plan_doc.get("bindings") or (),
            binding_choices=job.run_parameters.bindings,
            sibling_runtime_ids=_created_runtime_ids(job),
        ),
        expected_checksum=record.checksum_sha256,
    )


def _create(
    tenant_id: str, job_id: str, resource_logical_id: str, *, mode: str = RunMode.IMPORT.value
) -> dict[str, Any]:
    """Create one planned resource through the destination seam.

    On an **update** job this is the per-resource action state, and what it does is
    dispatched on the frozen plan's disposition: an ``ADD`` falls through to the ordinary
    create path below (unchanged — that is the point), and everything else goes to
    :func:`update.update_resource`.

    An upgrade of a resource the tenant already runs waits for the models the new release
    needs (:func:`_defer_for_models`), so the running version stays until they are ready.
    The pass after the model wait (``mode == MODELS_PASS``) runs only those deferred rows.
    """
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    if _cancelled(job):
        return {"resource_logical_id": resource_logical_id, "skipped_because": "cancelled"}

    if mode == MODELS_PASS:
        entry = job.resource_states.get(resource_logical_id) or {}
        if not entry.get("waiting_for_models") or not _upgrades_in_place(job, resource_logical_id):
            return {"resource_logical_id": resource_logical_id, "skipped_because": "not_deferred"}
    deferred = _defer_for_models(repo, job, resource_logical_id)
    if deferred is not None:
        return deferred

    # What the frozen plan says to do with this resource.
    # Only `create` — and an upgrade job's `add` — falls through to the create path below.
    dispatched = _dispatch_shared(repo, job, resource_logical_id)
    if dispatched is not None:
        return dispatched

    entry = job.resource_states.get(resource_logical_id)
    if entry is None:
        raise ValueError(f"{resource_logical_id!r} is not in job {job_id}'s plan")

    # Idempotent by construction: a resource already created is never re-attempted,
    # which is what makes a retry (a NEW execution over the same record) safe.
    if str(entry.get("create_status")) in {
        CreateStatus.CREATED.value,
        CreateStatus.CREATED_INACTIVE.value,
    }:
        return {
            "resource_logical_id": resource_logical_id,
            "create_status": entry["create_status"],
            "skipped_because": "already_created",
        }

    planned = _planned_resource(job, resource_logical_id)
    if planned is None:
        repo.set_resource_state(
            tenant_id=tenant_id,
            job_id=job_id,
            resource_logical_id=resource_logical_id,
            create_status=CreateStatus.FAILED.value,
            error_code="TEMPLATE-017",
            error_message="resource is absent from the frozen plan",
        )
        return {"resource_logical_id": resource_logical_id, "create_status": "failed"}

    try:
        body = _build_create_body(job, planned)
    except UnresolvedResourceReferenceError as exc:
        # A reference that could not resolve has two causes with different remedies, and
        # reporting both as "your manifest is not valid" sends the reader to correct a
        # package that may have nothing wrong with it.
        blocked_by = blocking_dependencies(
            exc.missing,
            resource_statuses={
                logical_id: str(row.get("create_status", ""))
                for logical_id, row in (job.resource_states or {}).items()
            },
            unattempted_statuses=UNATTEMPTED_CREATE_STATUSES,
        )
        if not blocked_by:
            # Genuinely a manifest fault: an undeclared dependency, or a logical id the
            # package does not contain. Keep TEMPLATE-004 and its instruction.
            logger.warning(
                "A resource reference could not be resolved",
                extra={"resource": resource_logical_id, "missing": list(exc.missing)},
            )
            repo.set_resource_state(
                tenant_id=tenant_id,
                job_id=job_id,
                resource_logical_id=resource_logical_id,
                create_status=CreateStatus.FAILED.value,
                error_code=getattr(exc, "error_code", "TEMPLATE-017"),
                error_message=str(exc),
            )
            return {"resource_logical_id": resource_logical_id, "create_status": "failed"}

        # The dependency was declared and ordered first, and it failed. This resource was
        # never attempted — `skipped`, not `failed`, so the counts distinguish "this broke"
        # from "this never got a turn", and so a retry (which admits anything unlanded)
        # picks it up once the real failure is cleared.
        failure = DependencyNotCreatedError(
            "not created: this resource points at "
            + ", ".join(blocked_by)
            + ", which did not land, so there was no id to substitute. The package is"
            " correct — clear that resource's failure and retry."
        )
        logger.info(
            "A resource was not attempted because a dependency failed",
            extra={"resource": resource_logical_id, "blocked_by": list(blocked_by)},
        )
        repo.set_resource_state(
            tenant_id=tenant_id,
            job_id=job_id,
            resource_logical_id=resource_logical_id,
            create_status=CreateStatus.SKIPPED.value,
            error_code=failure.error_code,
            error_message=str(failure),
        )
        return {
            "resource_logical_id": resource_logical_id,
            "create_status": CreateStatus.SKIPPED.value,
            "blocked_by": list(blocked_by),
        }
    except ChecksumMismatchError as exc:
        # The artifact store and the catalog row disagree about what this release
        # contains. Not a destination refusal and not an author fault, so it does not
        # borrow TEMPLATE-017's code or its "fix your manifest" reading — nothing was
        # sent anywhere and the remedy is an operator's.
        logger.error(
            "A published artifact does not match its release checksum",
            extra={
                "resource": resource_logical_id,
                "source_resource_id": planned.source_resource_id,
                "resolved_version": planned.resolved_version,
            },
        )
        failure = ArtifactIntegrityError(str(exc))
        repo.set_resource_state(
            tenant_id=tenant_id,
            job_id=job_id,
            resource_logical_id=resource_logical_id,
            create_status=CreateStatus.FAILED.value,
            error_code=failure.error_code,
            error_message=str(failure),
        )
        return {"resource_logical_id": resource_logical_id, "create_status": "failed"}
    except Exception as exc:  # noqa: BLE001 — recorded per resource, never raised out
        # A body that cannot be built (unresolved variable, missing snapshot) fails
        # THIS resource and never reaches a destination.
        logger.exception("Could not build the create body", extra={"resource": resource_logical_id})
        repo.set_resource_state(
            tenant_id=tenant_id,
            job_id=job_id,
            resource_logical_id=resource_logical_id,
            create_status=CreateStatus.FAILED.value,
            error_code=getattr(exc, "error_code", "TEMPLATE-017"),
            error_message=str(exc),
        )
        return {"resource_logical_id": resource_logical_id, "create_status": "failed"}

    # Marked before the call: if the response is lost, the next attempt that is told the
    # identity is taken knows it may have been this attempt that took it.
    previously_attempted = bool(entry.get("create_attempted"))
    repo.set_resource_state(
        tenant_id=tenant_id,
        job_id=job_id,
        resource_logical_id=resource_logical_id,
        create_attempted=True,
    )
    outcome = _destinations().create(
        destination=planned.destination,
        body=body,
        actor=_actor_for(job),
        job_id=job_id,
        resource_logical_id=resource_logical_id,
        variant=planned.variant,
    )

    if outcome.kind == OutcomeKind.IDENTITY_TAKEN.value:
        return _identity_taken(
            repo, job, planned, outcome, previously_attempted=previously_attempted
        )

    if outcome.landed:
        repo.set_resource_state(
            tenant_id=tenant_id,
            job_id=job_id,
            resource_logical_id=resource_logical_id,
            create_status=CreateStatus.CREATED.value,
            runtime_resource_id=outcome.runtime_resource_id,
            # Which PARTITION it landed in, for a destination that has more than one.
            # Recorded here because this is the only phase holding the authored body,
            # and every later phase (activate, rollback's observe and delete) needs it
            # to address the resource it just created rather than a same-named one in
            # another partition.
            destination_scope=authored_scope(planned.destination, body),
            # The version the publish (seed) step minted, for a destination whose
            # activation sets a default-version pointer by NAME (agents, skills). Like
            # the scope above it is recorded here and read back in `_activate`, because
            # that phase runs separately and does not have the publish response. An
            # empty string for every other destination is simply not written.
            seed_version=outcome.minted_version or None,
            # A create that lands on a RETRY has a caption from the attempt that did
            # not: the transient branch below records the reason before raising, so the
            # exhausted-budget case has evidence. Cleared here for the same argument
            # `_activate` clears a created_inactive refusal — a recorded error on a
            # resource that no longer has that problem reads as a live failure.
            clear_error=True,
        )
        land_created(
            _installations(),
            _require_job(repo, tenant_id, job_id),
            resource_logical_id,
            runtime_resource_id=str(outcome.runtime_resource_id),
            destination_scope=authored_scope(planned.destination, body),
        )
        if str(job.kind) == JobKind.UPDATE.value:
            # An ADD on an update job. Both axes are written — the creation axis
            # because the resource genuinely came into existence, the update axis
            # because this update is why. `added` rather than `updated`: nothing
            # existing changed, and reporting otherwise would claim it had.
            repo.set_resource_state(
                tenant_id=tenant_id,
                job_id=job_id,
                resource_logical_id=resource_logical_id,
                update_status=UpdateStatus.ADDED.value,
            )
        return {
            "resource_logical_id": resource_logical_id,
            "create_status": CreateStatus.CREATED.value,
            "runtime_resource_id": outcome.runtime_resource_id,
        }

    if outcome.kind == OutcomeKind.AMBIGUOUS.value:
        # Something may exist and nothing can address it. Recorded as failed **with
        # `possibly_created`** so retry excludes it (re-creating could duplicate) and
        # rollback includes it (by idempotency-key lookup). This is the only thing
        # between a lost create response and a permanent orphan.
        repo.set_resource_state(
            tenant_id=tenant_id,
            job_id=job_id,
            resource_logical_id=resource_logical_id,
            create_status=CreateStatus.FAILED.value,
            possibly_created=True,
            error_code="TEMPLATE-024",
            error_message=outcome.message,
        )
        return {
            "resource_logical_id": resource_logical_id,
            "create_status": CreateStatus.FAILED.value,
            "possibly_created": True,
        }

    if outcome.retryable:
        # Record the reason BEFORE raising, then raise.
        #
        # The raise is what gives the state machine's retrier — which lives on this
        # task, never on the iterator — a chance before the row is written off. But a
        # raise is all this used to do, and when the retry budget ran out the row was
        # left exactly as `initial_resource_states` wrote it: create_status `pending`,
        # error_code and error_message both None. The state machine's catch on this
        # task is a bare `Pass`, so nothing downstream recorded anything either, and
        # `terminal_state_for` then settled the job `failed` on the "nothing satisfied"
        # branch — a failed job in which no row says why.
        #
        # That is how both hydrated entity views reported
        # `created nothing (state=failed): person-entity-view: no detail`, and left
        # nothing to diagnose it from.
        #
        # create_status is deliberately NOT written: this outcome is not terminal, and
        # claiming `failed` here would make a resource that the next attempt creates
        # successfully read as failed in between. Only the error fields are set, which
        # no presentation status derives from — `resource_status` projects the three
        # status axes and never reads these (see import_state.resource_status). The
        # landed branch above clears them, so a row that recovers carries no caption
        # from the attempt that did not.
        # `outcome.code` for a transient is `http_<status>` (destinations.classify_create),
        # which is the code the deploy-ordering comment in templates_service_stack.py
        # already refers to by name ("failed with `http_503` — the type catalog did not
        # answer"). `or None` because DestinationOutcome.code defaults to `""`, and
        # set_resource_state writes any non-None value — including an empty string.
        #
        # Best-effort, and it MUST stay that way. `destination_retry` selects on the
        # error name `TransientDestinationError`; if this write raised instead, the
        # exception leaving this function would be a ClientError, no retrier would match
        # it, and the machine's `States.ALL` catch would swallow the whole resource on
        # the FIRST transient blip — turning a recoverable cold start into the exact
        # silent failure this record exists to explain.
        try:
            repo.set_resource_state(
                tenant_id=tenant_id,
                job_id=job_id,
                resource_logical_id=resource_logical_id,
                error_code=outcome.code or None,
                error_message=(
                    f"transient, retrying: {outcome.message} "
                    f"(if this row settled `pending`, the retry budget ran out)"
                ),
            )
        except Exception:  # noqa: BLE001 — see above: never suppress the raise below
            logger.warning(
                "Could not record the transient create reason; retrying regardless",
                extra={
                    "job_id": job_id,
                    "resource_logical_id": resource_logical_id,
                    "destination": planned.destination,
                    "outcome_code": outcome.code,
                },
                exc_info=True,
            )
        raise TransientDestinationError(
            f"{planned.destination} transient failure creating "
            f"{resource_logical_id}: {outcome.message}"
        )

    repo.set_resource_state(
        tenant_id=tenant_id,
        job_id=job_id,
        resource_logical_id=resource_logical_id,
        create_status=CreateStatus.FAILED.value,
        error_code=outcome.code or "TEMPLATE-017",
        error_message=outcome.message,
    )
    return {
        "resource_logical_id": resource_logical_id,
        "create_status": CreateStatus.FAILED.value,
    }


#: Job kinds whose plan phase, levels and outcome come from the update plan document.
_UPDATE_PLAN_KINDS = frozenset({JobKind.UPDATE.value, JobKind.UNINSTALL.value})

#: Update dispositions that change a resource the tenant already runs.
_IN_PLACE_DISPOSITIONS = frozenset({Disposition.UPDATE.value, Disposition.CONFLICT.value})


MODEL_FAILED_CODE = "TEMPLATE-037"


def _drops_model_failure(job: ImportJob, resource_logical_id: str) -> dict[str, Any]:
    """``clear_error`` for a row held again after a model failure, else nothing.

    A Retry asks for a failed model again. While it installs, the row waits; keeping
    the earlier ``TEMPLATE-037`` would show it as failed. Any other error stays.
    """
    row = job.resource_states.get(resource_logical_id) or {}
    return {"clear_error": True} if row.get("error_code") == MODEL_FAILED_CODE else {}


def _upgrades_in_place(job: ImportJob, resource_logical_id: str) -> bool:
    """Whether this row changes a running resource rather than creating one.

    On an upgrade job, an ``update`` or ``conflict`` disposition; on an import, a shared
    resource the import moves to a newer release (other than a republishing ``add``).
    """
    if str(job.kind) == JobKind.UNINSTALL.value:
        return False
    upgrade = update_row(job, resource_logical_id) or {}
    disposition = str(upgrade.get("disposition", ""))
    if str(job.kind) == JobKind.UPDATE.value:
        return disposition in _IN_PLACE_DISPOSITIONS
    action = str(plan_row(job, resource_logical_id).get("action") or Action.CREATE.value)
    return action == Action.UPGRADE.value and disposition != Disposition.ADD.value


def _defer_for_models(
    repo: ImportsRepository, job: ImportJob, resource_logical_id: str
) -> dict[str, Any] | None:
    """Hold an in-place upgrade until the models its new release needs are ready.

    ``None`` lets the upgrade run now. While a model is installing the row stays
    ``pending`` and records the models it waits for; the pass after the wait runs it.
    A model that failed fails the row with ``TEMPLATE-037`` and calls no destination,
    so the running version stays.
    """
    if not _upgrades_in_place(job, resource_logical_id):
        return None
    planned = _planned_resource(job, resource_logical_id)
    gate = gate_for(planned.models if planned else (), job.model_states)
    if gate.open:
        if (job.resource_states.get(resource_logical_id) or {}).get("waiting_for_models"):
            repo.set_resource_state(
                tenant_id=job.tenant_id,
                job_id=job.job_id,
                resource_logical_id=resource_logical_id,
                waiting_for_models=(),
            )
        return None
    update_axis = str(job.kind) == JobKind.UPDATE.value
    status_kwargs = (
        {"update_status": (UpdateStatus.FAILED if gate.failed else UpdateStatus.PENDING).value}
        if update_axis
        else {"create_status": (CreateStatus.FAILED if gate.failed else CreateStatus.PENDING).value}
    )
    if gate.failed:
        repo.set_resource_state(
            tenant_id=job.tenant_id,
            job_id=job.job_id,
            resource_logical_id=resource_logical_id,
            error_code=MODEL_FAILED_CODE,
            error_message=model_failure_message(gate.failed, job.model_states),
            waiting_for_models=(),
            **status_kwargs,
        )
        return {"resource_logical_id": resource_logical_id, "skipped_because": "model_failed"}
    repo.set_resource_state(
        tenant_id=job.tenant_id,
        job_id=job.job_id,
        resource_logical_id=resource_logical_id,
        waiting_for_models=gate.waiting,
        **status_kwargs,
        **_drops_model_failure(job, resource_logical_id),
    )
    return {"resource_logical_id": resource_logical_id, "skipped_because": "waiting_for_models"}


def _dispatch_shared(
    repo: ImportsRepository, job: ImportJob, resource_logical_id: str
) -> dict[str, Any] | None:
    """Act on one resource per the frozen plan, or ``None`` to take the create path.

    * **install** rows carry ``action``: ``adopt`` attaches this installation to the
      tenant's existing copy, ``upgrade`` moves that copy to a version every consumer
      accepts first, ``create`` creates it.
    * **upgrade** and **uninstall** rows carry the update plan's ``disposition``:
      ``add`` creates, ``adopt`` attaches, ``unchanged`` refreshes this installation's
      declared range, ``update``/``conflict`` upgrade, ``removed_from_template`` releases.
    """
    kind = str(job.kind)
    if kind == JobKind.IMPORT.value:
        action = str(plan_row(job, resource_logical_id).get("action") or Action.CREATE.value)
        if action == Action.ADOPT.value:
            return _adopt(repo, job, resource_logical_id, update_axis=False)
        if action == Action.UPGRADE.value:
            upgrade = update_row(job, resource_logical_id) or {}
            if str(upgrade.get("disposition", "")) == Disposition.ADD.value:
                # A destination that versions by republishing: the upgrade IS a create
                # of the new document, which mints the next version in place.
                return None
            return _upgrade_shared(repo, job, resource_logical_id, update_axis=False)
        return None

    row = update_row(job, resource_logical_id) or {}
    disposition = str(row.get("disposition", ""))
    if disposition == Disposition.ADD.value:
        return None
    if disposition == Disposition.ADOPT.value:
        return _adopt(repo, job, resource_logical_id, update_axis=True)
    if disposition == Disposition.REMOVED_FROM_TEMPLATE.value:
        return _release(repo, job, resource_logical_id)
    if disposition == Disposition.UNCHANGED.value:
        # Still this installation's resource under the new release, whose declared range
        # may differ — record it, so later upgrades negotiate against the right range.
        try:
            adopt_resource(_installations(), job, resource_logical_id)
        except ResourceBusyError as exc:
            logger.warning("Could not refresh a consumer range", extra={"error": str(exc)})
    return _upgrade_shared(repo, job, resource_logical_id, update_axis=True)


def _adopt(
    repo: ImportsRepository, job: ImportJob, resource_logical_id: str, *, update_axis: bool
) -> dict[str, Any]:
    """Become a consumer of the tenant's existing copy. No destination call."""
    row = plan_row(job, resource_logical_id)
    try:
        record = adopt_resource(_installations(), job, resource_logical_id)
    except ResourceBusyError as exc:
        repo.set_resource_state(
            tenant_id=job.tenant_id,
            job_id=job.job_id,
            resource_logical_id=resource_logical_id,
            create_status=CreateStatus.FAILED.value,
            **({"update_status": UpdateStatus.FAILED.value} if update_axis else {}),
            error_code=exc.error_code,
            error_message=str(exc),
        )
        return {"resource_logical_id": resource_logical_id, "create_status": "failed"}
    repo.set_resource_state(
        tenant_id=job.tenant_id,
        job_id=job.job_id,
        resource_logical_id=resource_logical_id,
        create_status=CreateStatus.REUSED.value,
        runtime_resource_id=record.runtime_resource_id,
        destination_scope=row.get("destination_scope") or record.destination_scope,
        # Already live: re-activating would re-publish an immutable version.
        activated=True,
        **({"update_status": UpdateStatus.ADOPTED.value} if update_axis else {}),
        note=_shared_note(record, installation_key_of(job)),
        clear_error=True,
    )
    return {
        "resource_logical_id": resource_logical_id,
        "create_status": CreateStatus.REUSED.value,
        "runtime_resource_id": record.runtime_resource_id,
    }


def _shared_note(record: Any, mine: str) -> str | None:
    others = sorted(k for k in record.consumers if k != mine)
    return f"shared with {', '.join(others)}" if others else None


def _upgrade_shared(
    repo: ImportsRepository, job: ImportJob, resource_logical_id: str, *, update_axis: bool
) -> dict[str, Any]:
    """Upgrade the tenant's copy in place through the update executor, then record it.

    On an install the row's creation axis also records the outcome (``reused`` on
    success), so the install's own outcome is judged on one axis like every other row.
    """
    revive_failure = _revive_first(repo, job, resource_logical_id, update_axis=update_axis)
    if revive_failure is not None:
        return revive_failure
    result = update_resource(
        repo=repo,
        job=job,
        resource_logical_id=resource_logical_id,
        destinations=_destinations(),
        actor=_actor_for(job),
        render_body=_build_update_body,
    )
    status = str(result.get("update_status", ""))
    upgrade = update_row(job, resource_logical_id) or {}
    installations = _installations()
    if status == UpdateStatus.UPDATED.value:
        land_upgraded(
            installations,
            _require_job(repo, job.tenant_id, job.job_id),
            resource_logical_id,
            version=str(upgrade.get("to_version") or ""),
        )
        if plan_row(job, resource_logical_id).get("revive"):
            _record_revived(repo, job, upgrade)
    elif status in {UpdateStatus.UNCHANGED.value, UpdateStatus.SKIPPED_KEPT_MINE.value}:
        installations.release_lease(
            job.tenant_id,
            resource_key=str(plan_row(job, resource_logical_id).get("resource_key") or ""),
            job_id=job.job_id,
        )
    if not update_axis:
        satisfied = status in {
            UpdateStatus.UPDATED.value,
            UpdateStatus.UNCHANGED.value,
            UpdateStatus.SKIPPED_KEPT_MINE.value,
        }
        repo.set_resource_state(
            tenant_id=job.tenant_id,
            job_id=job.job_id,
            resource_logical_id=resource_logical_id,
            create_status=(CreateStatus.REUSED if satisfied else CreateStatus.FAILED).value,
            runtime_resource_id=str(upgrade.get("runtime_resource_id") or "") or None,
            activated=True if satisfied else None,
        )
    return result


def _revive_first(
    repo: ImportsRepository, job: ImportJob, resource_logical_id: str, *, update_axis: bool
) -> dict[str, Any] | None:
    """Restore an archived resource a revive publishes onto. ``None`` when nothing failed.

    Only for a revive row on a destination that declares a ``revive_path`` (prompts): an
    archived prompt refuses the draft edit the update makes, so it is restored first. A
    restore that does not land fails the row with the destination's reason; the lease is
    then given back at finalize, which puts the removal marker back as it was.
    """
    row = plan_row(job, resource_logical_id)
    upgrade = update_row(job, resource_logical_id) or {}
    destination = str(upgrade.get("destination") or row.get("destination") or "")
    spec = DESTINATION_SPECS.get(destination)
    runtime_id = str(upgrade.get("runtime_resource_id") or "")
    if not row.get("revive") or spec is None or not spec.revive_path or not runtime_id:
        return None
    outcome = _destinations().revive(
        destination=destination,
        runtime_resource_id=runtime_id,
        actor=_actor_for(job),
        job_id=job.job_id,
        resource_logical_id=resource_logical_id,
        variant=upgrade.get("variant") if spec.requires_variant else None,
    )
    if outcome.retryable:
        raise TransientDestinationError(outcome.message or f"{destination} restore failed")
    if outcome.kind == OutcomeKind.ACTIVATED.value:
        return None
    message = f"could not restore it in {destination}: {outcome.message or outcome.code}"
    repo.set_resource_state(
        tenant_id=job.tenant_id,
        job_id=job.job_id,
        resource_logical_id=resource_logical_id,
        create_status=CreateStatus.FAILED.value,
        **({"update_status": UpdateStatus.FAILED.value} if update_axis else {}),
        error_code=outcome.code or "TEMPLATE-017",
        error_message=message,
    )
    return {"resource_logical_id": resource_logical_id, "create_status": "failed"}


def _record_revived(repo: ImportsRepository, job: ImportJob, upgrade: dict[str, Any]) -> None:
    """Tell the liveness owner a retired resource is live again. Never raises.

    Its lineage still says removed (the uninstall wrote that), and the next update of
    this installation reads liveness from lineage: left alone, every later upgrade of
    the revived schema would be refused as "not running in the tenant".
    """
    destination = str(upgrade.get("destination") or "")
    runtime_id = str(upgrade.get("runtime_resource_id") or "")
    if not destination or not runtime_id:
        return
    try:
        repo.record_lifecycle(
            tenant_id=job.tenant_id,
            destination=destination,
            runtime_resource_id=runtime_id,
            live=True,
            reason="reinstalled",
            event_id=f"revive:{job.job_id}:{destination}:{runtime_id}",
        )
    except Exception:  # noqa: BLE001 — the publish is the fact; liveness is a projection
        logger.exception("Could not mark a revived resource live in its lineage")


def _release(repo: ImportsRepository, job: ImportJob, resource_logical_id: str) -> dict[str, Any]:
    """Stop consuming one resource; remove it if this was its last consumer."""
    row = plan_row(job, resource_logical_id)
    key = str(row.get("resource_key") or "")
    if not key:
        return _record_release(repo, job, resource_logical_id, UpdateStatus.ORPHANED.value, "")
    try:
        result = release_resource(
            installations=_installations(),
            imports=repo,
            destinations=_destinations(),
            actor=_actor_for(job),
            job=job,
            resource_key=key,
            logical_id=resource_logical_id,
            spec_for=DESTINATION_SPECS.get,
        )
    except TransientReleaseError as exc:
        raise TransientDestinationError(str(exc)) from exc
    if not result.ok:
        return _record_release(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.FAILED.value,
            result.note,
            code=result.error_code,
        )
    status = (
        UpdateStatus.REMOVED.value if result.outcome == "removed" else UpdateStatus.ORPHANED.value
    )
    return _record_release(repo, job, resource_logical_id, status, result.note)


def _record_release(
    repo: ImportsRepository,
    job: ImportJob,
    resource_logical_id: str,
    status: str,
    note: str,
    *,
    code: str = "",
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "tenant_id": job.tenant_id,
        "job_id": job.job_id,
        "resource_logical_id": resource_logical_id,
        "update_status": status,
    }
    if code:
        kwargs["error_code"] = code
        kwargs["error_message"] = note or code
    else:
        kwargs["clear_error"] = True
        if note:
            kwargs["note"] = note
    repo.set_resource_state(**kwargs)
    return {"resource_logical_id": resource_logical_id, "update_status": status}


def _identity_taken(
    repo: ImportsRepository,
    job: ImportJob,
    planned: PlannedResource,
    outcome: Any,
    *,
    previously_attempted: bool,
) -> dict[str, Any]:
    """The destination says the identity in this body is already held.

    Nothing managed by a template can hold it: this job leased the shared record before
    creating. So the holder is either a resource made by hand (or by something other than
    a template), or — when an earlier attempt of this same create was sent — that attempt,
    whose response was lost. The first is a refusal the user resolves; the second may
    exist and nothing can address it, so it is recorded ``possibly_created`` exactly as
    an ambiguous create is: excluded from retry, included in rollback. A third holder is
    this installation's own copy from an earlier job whose ledger record was lost; that
    one is recorded as installed (``_record_own_earlier_copy``).
    """
    if previously_attempted:
        repo.set_resource_state(
            tenant_id=job.tenant_id,
            job_id=job.job_id,
            resource_logical_id=planned.resource_logical_id,
            create_status=CreateStatus.FAILED.value,
            possibly_created=True,
            error_code="TEMPLATE-024",
            error_message=(
                f"{planned.destination} reports this identity is already taken after an "
                f"earlier attempt of this create; it may have been created by that "
                f"attempt ({outcome.message})"
            ),
        )
        return {
            "resource_logical_id": planned.resource_logical_id,
            "create_status": CreateStatus.FAILED.value,
            "possibly_created": True,
        }
    recovered = _record_own_earlier_copy(repo, job, planned)
    if recovered is not None:
        return recovered
    failure = InstallBlockedError(
        f"a {planned.destination} resource that no template manages already holds the "
        f"identity {planned.resource_logical_id!r} needs ({outcome.message}). Rename or "
        "remove it, then install again."
    )
    repo.set_resource_state(
        tenant_id=job.tenant_id,
        job_id=job.job_id,
        resource_logical_id=planned.resource_logical_id,
        create_status=CreateStatus.FAILED.value,
        error_code=failure.error_code,
        error_message=str(failure),
    )
    return {
        "resource_logical_id": planned.resource_logical_id,
        "create_status": CreateStatus.FAILED.value,
        "error_code": failure.error_code,
    }


class TransientDestinationError(Exception):
    """Retryable by the state machine's task-level retrier."""


def _record_own_earlier_copy(
    repo: ImportsRepository, job: ImportJob, planned: PlannedResource
) -> dict[str, Any] | None:
    """Record the holder of a taken identity when an earlier job of this installation made it.

    The third holder ``_identity_taken`` can meet: a copy a previous job of this same
    installation created, landed and activated, whose installed-resource record was then
    lost. That happened on a dev account, where the ledger write failed after the create
    (a fractional variable boto3 refused), finalize deleted the pending record, and every
    later upgrade planned the resource as new and was refused with TEMPLATE-033 by its
    own copy.

    Proof is the lineage plus the job that wrote it. There must be exactly one live copy
    minted for this resource key by this installation, by a job still on record whose row
    reached ``created`` and ``activated`` at the version this job plans. Anything less
    returns ``None`` and the identity stays a refusal. Nothing is sent to the destination.
    The row is ``reused``, as an adopt is, so the lineage keeps naming the job that
    created the copy, and this job's lease lands the record so the installation lists it.
    """
    logical_id = planned.resource_logical_id
    key = str(plan_row(job, logical_id).get("resource_key") or "")
    plane, _, entry_id = installation_key_of(job).partition(":")
    if not key or not entry_id:
        return None
    try:
        lineages = repo.live_lineage_for_resource(
            job.tenant_id, destination=planned.destination, resource_key=key
        )
    except Exception:  # noqa: BLE001 — could not tell, so the identity stays a refusal
        logger.exception("Could not read lineage for a taken identity", extra={"key": key})
        return None

    proven: list[tuple[Any, dict[str, Any]]] = []
    for lineage in lineages:
        if lineage.plane != plane or lineage.entry_id != entry_id or lineage.job_id == job.job_id:
            continue
        earlier = repo.get_job(job.tenant_id, lineage.job_id)
        if earlier is None:
            continue
        state = earlier.resource_states.get(lineage.resource_logical_id) or {}
        earlier_version = str(
            plan_row(earlier, lineage.resource_logical_id).get("resolved_version") or ""
        )
        if (
            str(state.get("create_status", "")) == CreateStatus.CREATED.value
            and state.get("activated")
            and state.get("runtime_resource_id") == lineage.runtime_resource_id
            and earlier_version == planned.resolved_version
        ):
            proven.append((lineage, state))
    if len(proven) != 1:
        return None

    lineage, state = proven[0]
    scope = state.get("destination_scope")
    if not land_created(
        _installations(),
        job,
        logical_id,
        runtime_resource_id=lineage.runtime_resource_id,
        destination_scope=scope,
    ):
        return None
    update_axis = str(job.kind) in _UPDATE_PLAN_KINDS
    repo.set_resource_state(
        tenant_id=job.tenant_id,
        job_id=job.job_id,
        resource_logical_id=logical_id,
        create_status=CreateStatus.REUSED.value,
        runtime_resource_id=lineage.runtime_resource_id,
        destination_scope=scope,
        # Activated by the job that created it; activating again would re-publish.
        activated=True,
        **({"update_status": UpdateStatus.ADOPTED.value} if update_axis else {}),
        note=f"already installed by job {lineage.job_id}; recorded for this installation",
        clear_error=True,
    )
    logger.info(
        "Recorded this installation's own earlier copy for a taken identity",
        extra={"resource_key": key, "created_by_job": lineage.job_id},
    )
    return {
        "resource_logical_id": logical_id,
        "create_status": CreateStatus.REUSED.value,
        "runtime_resource_id": lineage.runtime_resource_id,
    }


# ---------------------------------------------------------------------------
# activate
# ---------------------------------------------------------------------------


def _activate(
    tenant_id: str,
    job_id: str,
    resource_logical_id: str,
    *,
    mode: str = RunMode.IMPORT.value,
) -> dict[str, Any]:
    """Activate one created resource. A refusal is not a creation failure.

    ``mode`` narrows what this will touch, and the narrowing is load-bearing.

    On a **reactivation** only a ``created_inactive`` row is admitted — exactly the set
    ``reactivate_candidates`` used to decide the action was available. Admitting a
    ``created`` row whose ``activated`` flag is merely absent looked equivalent and is
    not: a row can be live at the destination while the record does not say so (a lost
    flag write, or a row created by an older deployment), and re-activating it is a
    **destructive no-op** — re-publishing a schema version is refused as immutable
    (``SCHEMA-006``), which then records a healthy resource as ``created_inactive``.
    For example, a reactivation that correctly recovered a stranded
    prompt also flipped the already-published schema beside it to inactive.

    On an ordinary **import** run the wider rule is the right one: nothing has been
    activated yet, and a ``created`` row with no flag is precisely what needs activating.

    On an **update** job this phase does nothing for a resource that was *updated*: an
    update's activation is part of its own verb (``post_update_activate``) and has to
    happen inside the update task, because for a schema the route to publish is addressed
    by the version the update just minted — a number that exists only in that response. A
    separate activation state would have to rediscover it, and could observe a different
    draft. An ``ADD`` still activates here, because an add *is* a creation.
    """
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    entry = job.resource_states.get(resource_logical_id) or {}
    if _cancelled(job):
        # Created resources stay as they are, off; Retry or Roll back picks them up.
        return {
            "resource_logical_id": resource_logical_id,
            "create_status": entry.get("create_status"),
            "skipped_because": "cancelled",
        }

    if str(job.kind) in _UPDATE_PLAN_KINDS:
        upgrade = update_row(job, resource_logical_id) or {}
        if str(upgrade.get("disposition", "")) != Disposition.ADD.value:
            return {
                "resource_logical_id": resource_logical_id,
                "skipped_because": "update_activation_is_part_of_the_update",
            }

    # `created_inactive` is admitted alongside `created` on an import run, and that is
    # the whole of the activation recovery path. A refused activation records the reason and
    # the resource stays on the record as existing-but-not-live; when the reason is fixed
    # — a scope granted, a destination unblocked — the resource has to be able to become
    # live *in place*. Refusing it here was the defect: the machine already visits every
    # resource in dependency order, so re-running activation is the whole job, and the
    # alternative was a fresh import that creates second copies of everything that did
    # activate.
    #
    # Inert on the ordinary first run: activation is visited once per resource per
    # execution, so a row that lands `created_inactive` in this run is not revisited by
    # it. Reached only by a `reactivate` (or a retry) driving the machine again.
    if str(mode) == MODELS_PASS and not entry.get("waiting_for_models"):
        # The pass after the model wait touches only what was held back for a model.
        return {"resource_logical_id": resource_logical_id, "skipped_because": "not_held_back"}
    activatable = (
        {CreateStatus.CREATED_INACTIVE.value}
        if str(mode) in (RunMode.REACTIVATE.value, MODELS_PASS)
        else {CreateStatus.CREATED.value, CreateStatus.CREATED_INACTIVE.value}
    )
    if str(entry.get("create_status")) not in activatable:
        # Nothing for THIS run to activate: never created, failed, skipped — or, on a
        # reactivation, already live and none of its business.
        return {
            "resource_logical_id": resource_logical_id,
            "create_status": entry.get("create_status"),
            "skipped_because": "not_created",
        }

    if entry.get("activated"):
        # Already activated by an earlier run. Re-running it is NOT harmless at
        # every destination: re-publishing a schema version is refused as immutable
        # (422 → recorded created_inactive, so a retry of a fully successful import
        # would report it half-created), and re-publishing a prompt mints another
        # version every time. Neither service honours the idempotency key the
        # client sends, so the guard has to live here.
        return {
            "resource_logical_id": resource_logical_id,
            # The row's own status, not a hardcoded `created`: since inactive rows are
            # admitted above, asserting `created` here would report a resource as live
            # on the strength of a flag that says only that activation *ran*.
            "create_status": entry.get("create_status"),
            "skipped_because": "already_activated",
        }

    planned = _planned_resource(job, resource_logical_id)
    runtime_id = entry.get("runtime_resource_id")
    if planned is None or not runtime_id:
        return {"resource_logical_id": resource_logical_id, "skipped_because": "no_runtime_id"}

    held = _hold_for_models(repo, job, resource_logical_id, planned, str(runtime_id))
    if held is not None:
        return held

    gap = _activation_scope_gap(job, resource_logical_id)
    if gap:
        # Selecting an under-scoped integration never satisfies the activation
        # gate. The resource exists and stays **inactive**, with the missing scopes named
        # — because activating against a credential that cannot do the work produces
        # something that looks live and fails on first use, which is worse than a
        # resource the user was told is not live yet.
        #
        # Deliberately decided *before* the destination is called: asking the destination
        # to activate and hoping it refuses would depend on every destination checking
        # scopes, and on all of them reporting the refusal the same way.
        repo.set_resource_state(
            tenant_id=tenant_id,
            job_id=job_id,
            resource_logical_id=resource_logical_id,
            create_status=CreateStatus.CREATED_INACTIVE.value,
            runtime_resource_id=str(runtime_id),
            error_code="TEMPLATE-014",
            error_message=(
                "not activated: the selected integration is missing " + ", ".join(sorted(gap))
            ),
        )
        return {
            "resource_logical_id": resource_logical_id,
            "create_status": CreateStatus.CREATED_INACTIVE.value,
            "skipped_because": "insufficient_scopes",
        }

    outcome = _destinations().activate(
        destination=planned.destination,
        runtime_resource_id=str(runtime_id),
        actor=_actor_for(job),
        job_id=job_id,
        resource_logical_id=resource_logical_id,
        variant=planned.variant,
        # The partition the create phase recorded. A published view lives in the
        # partition its own `scope` chose, and activation is a bodyless POST that would
        # otherwise derive the partition from the installer's tenant — which is how a
        # platform seed's publish 404'd and a tenant archetype's publish reached SYSTEM.
        scope=_recorded_scope(entry),
        # The version the publish step minted, recorded by the create phase. A
        # default-version activation (agents, skills) names it in the body; this phase
        # does not have the publish response, so it reads what `_create` recorded. Empty
        # for every destination whose activation needs no version, and `activate`
        # refuses by name for one that does and has none.
        minted_version=_activation_version(planned, entry),
    )

    if outcome.kind == OutcomeKind.ACTIVATED.value:
        # Recorded, not merely returned: without this the record cannot say whether
        # activation ran, and the guard above would have nothing to read. Covers the
        # `no_activation_required` short-circuit too — that phase is complete.
        #
        # A row recovering from `created_inactive` also moves **back** onto the
        # creation axis and drops its recorded reason. Both matter: leaving the status
        # inactive would make a resource that is now live keep reading as not-live and
        # keep offering the action that just succeeded, and leaving the error behind
        # would caption a live resource with the refusal it recovered from.
        was_inactive = str(entry.get("create_status")) == CreateStatus.CREATED_INACTIVE.value
        repo.set_resource_state(
            tenant_id=tenant_id,
            job_id=job_id,
            resource_logical_id=resource_logical_id,
            activated=True,
            create_status=CreateStatus.CREATED.value if was_inactive else None,
            clear_error=was_inactive,
        )
        return {
            "resource_logical_id": resource_logical_id,
            "create_status": CreateStatus.CREATED.value,
            **({"reactivated": True} if was_inactive else {}),
        }

    if outcome.retryable:
        raise TransientDestinationError(
            f"{planned.destination} transient failure activating "
            f"{resource_logical_id}: {outcome.message}"
        )

    # The resource exists but is not live. The reason IS the user's
    # remediation instruction, so it is recorded rather than logged and dropped.
    repo.set_resource_state(
        tenant_id=tenant_id,
        job_id=job_id,
        resource_logical_id=resource_logical_id,
        create_status=CreateStatus.CREATED_INACTIVE.value,
        runtime_resource_id=str(runtime_id),
        error_code=outcome.code or "TEMPLATE-017",
        error_message=outcome.message,
    )
    return {
        "resource_logical_id": resource_logical_id,
        "create_status": CreateStatus.CREATED_INACTIVE.value,
    }


def _hold_for_models(
    repo: ImportsRepository,
    job: ImportJob,
    resource_logical_id: str,
    planned: PlannedResource,
    runtime_id: str,
) -> dict[str, Any] | None:
    """Keep a resource off until every model it needs is ready. ``None``: activate it.

    A resource whose model is still installing stays created and inactive and records
    the models it waits for; the pass after the wait activates it. A resource whose model
    failed stays inactive with ``TEMPLATE-037``, which fails the import. Either way it is
    a ``created_inactive`` row with a runtime id, so Retry, Reactivate and Rollback all
    find it, including after a cancel stops the wait.
    """
    gate = gate_for(planned.models, job.model_states)
    if gate.open:
        if (job.resource_states.get(resource_logical_id) or {}).get("waiting_for_models"):
            # No longer held back: whatever activation decides next is the row's story.
            repo.set_resource_state(
                tenant_id=job.tenant_id,
                job_id=job.job_id,
                resource_logical_id=resource_logical_id,
                waiting_for_models=(),
            )
        return None
    if gate.failed:
        repo.set_resource_state(
            tenant_id=job.tenant_id,
            job_id=job.job_id,
            resource_logical_id=resource_logical_id,
            create_status=CreateStatus.CREATED_INACTIVE.value,
            runtime_resource_id=runtime_id,
            error_code=MODEL_FAILED_CODE,
            error_message=model_failure_message(gate.failed, job.model_states),
            waiting_for_models=(),
        )
        return {
            "resource_logical_id": resource_logical_id,
            "create_status": CreateStatus.CREATED_INACTIVE.value,
            "skipped_because": "model_failed",
        }
    repo.set_resource_state(
        tenant_id=job.tenant_id,
        job_id=job.job_id,
        resource_logical_id=resource_logical_id,
        create_status=CreateStatus.CREATED_INACTIVE.value,
        runtime_resource_id=runtime_id,
        waiting_for_models=gate.waiting,
        **_drops_model_failure(job, resource_logical_id),
    )
    return {
        "resource_logical_id": resource_logical_id,
        "create_status": CreateStatus.CREATED_INACTIVE.value,
        "skipped_because": "waiting_for_models",
    }


# ---------------------------------------------------------------------------
# finalize
# ---------------------------------------------------------------------------


def _cancelled(job: ImportJob) -> bool:
    """Whether a person cancelled this job while its run was going.

    Cancel writes the state; the run then winds itself down. Each step that would do
    more work (create, activate, the model wait) checks this and does nothing, and
    finalize records what landed, gives back the leases and leaves the state alone.
    """
    return str(job.state) == JobState.CANCELLED.value


def _finalized_after_cancel(job: ImportJob) -> dict[str, Any]:
    """The end of a cancelled run: everything finalize records, without the transition.

    The job is already terminal, so moving it from ``in_progress`` would fail, and that
    failure used to end every cancelled run as a failed execution.
    """
    logger.info("Cancelled import wound down", extra={"state": job.state})
    return {"job_id": job.job_id, "tenant_id": job.tenant_id, "state": job.state}


def _finalize(tenant_id: str, job_id: str) -> dict[str, Any]:
    """Derive and write the terminal job state. The last write of a run."""
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    if str(job.kind) in _UPDATE_PLAN_KINDS:
        return _finalize_update(repo, job)
    outcome_state = terminal_state_for(job.resource_states, model_states=job.model_states)

    # Before the terminal transition, so `transition` remains the last write of the run
    # and a client that sees a terminal state knows the baselines are settled.
    _baseline_landed_resources(repo, job)
    # Shared records: give back any lease a resource that did not land still holds, then
    # fold the outcome into the installation.
    installations = _installations()
    release_leases(installations, job)
    # What the job's own model requests ended with, recorded on the installation.
    write_installation(installations, job, models=installation_models(job))

    if _cancelled(job):
        return _finalized_after_cancel(job)
    final = repo.transition(
        tenant_id=tenant_id,
        job_id=job_id,
        from_state=JobState.IN_PROGRESS.value,
        to_state=outcome_state,
        expected_version=job.version,
    )
    logger.info("Import job finalized", extra={"state": final.state, "settled": final.settled})
    return {"job_id": job_id, "tenant_id": tenant_id, "state": final.state}


def _finalize_update(repo: ImportsRepository, job: ImportJob) -> dict[str, Any]:
    """Finalize an update: move the recorded version, then transition.

    The outcome comes from the **update** axis. Using ``terminal_state_for`` here would
    read ``create_status`` — which an update's UPDATE rows never set — and report a
    wholly successful update as ``failed``.

    The lineage move happens **before** the terminal transition, for the same reason the
    import's baselining does: ``transition`` stays the last write of the run, so
    a client that sees a terminal state knows the provenance is settled. It is also what
    makes the stale chip clear — currency compares the aggregate's ``last_version``, so
    an update that did not move it would leave the entry reporting
    ``update_available`` after the very update that answered it.

    Best-effort, deliberately. A provenance write that fails must not turn a successful
    update into a failed job: the resources are already changed, and reporting failure
    would invite a retry that re-applies work that has landed. The cost of the failure is
    a chip that stays stale, which is visible and recoverable; the cost of the
    alternative is not.
    """
    tenant_id, job_id = job.tenant_id, job.job_id
    outcome_state = update_terminal_state_for(job.resource_states, model_states=job.model_states)
    _baseline_landed_resources(repo, job)
    installations = _installations()
    release_leases(installations, job)
    uninstall = str(job.kind) == JobKind.UNINSTALL.value
    # An uninstall leaves the models: they are deployment-wide and another package, or
    # another tenant, may run them.
    models = None if uninstall else installation_models(job)
    write_installation(installations, job, uninstall=uninstall, models=models)

    update = job.run_parameters.update
    if update is not None:
        plan_doc = update_plan_doc(job)
        # Only rows that actually reached `updated` move their provenance. A row that
        # failed, was skipped or was refused is still on its old version, and moving it
        # would claim an update that did not happen.
        updated: list[tuple[str, str]] = []
        orphaned: list[tuple[str, str]] = []
        for row in plan_doc.get("resources") or ():
            logical_id = str(row.get("resource_logical_id", ""))
            destination = str(row.get("destination", ""))
            runtime_id = str(row.get("runtime_resource_id") or "")
            if not destination or not runtime_id:
                continue
            status = str((job.resource_states.get(logical_id) or {}).get("update_status", ""))
            if status == UpdateStatus.UPDATED.value:
                updated.append((destination, runtime_id))
            elif status == UpdateStatus.ORPHANED.value:
                orphaned.append((destination, runtime_id))
        try:
            repo.record_update(
                tenant_id=tenant_id,
                job_id=job_id,
                from_version=update.from_version,
                to_version=update.to_version,
                updated=tuple(updated),
                orphaned=tuple(orphaned),
            )
        except Exception:  # noqa: BLE001 — provenance must not fail a landed update
            logger.exception(
                "Could not record update provenance; the stale indicator may not clear",
                extra={"job_id": job_id, "to_version": update.to_version},
            )

    if _cancelled(job):
        return _finalized_after_cancel(job)
    final = repo.transition(
        tenant_id=tenant_id,
        job_id=job_id,
        from_state=JobState.IN_PROGRESS.value,
        to_state=outcome_state,
        expected_version=job.version,
    )
    logger.info("Update job finalized", extra={"state": final.state, "settled": final.settled})
    return {"job_id": job_id, "tenant_id": tenant_id, "state": final.state}


def _baseline_landed_resources(repo: ImportsRepository, job: ImportJob) -> None:
    """Read each landed resource back and record the destination's own ``updatedAt``.

    This is the fix for F1. The modification gate has to answer "has the tenant touched
    this since we made it?", and it cannot answer that from our creation clock, because
    an import keeps writing after it creates: activation deploys a pipeline ~31s after
    the runtime id lands. Anything measured from creation therefore reads every activated
    resource as tenant-modified forever, which is why a corrected default pipeline could
    never supersede the old one.

    So we ask the destination what *it* thinks, at the one moment in the run when the
    import has provably stopped writing — here, after every create and every activate,
    before the terminal transition. Its answer becomes the baseline, and from then on the
    comparison is that service's clock against itself.

    **Best-effort by construction.** Every failure mode lands on retention, never on a
    failed job:

    * an unreadable resource writes no baseline, so the gate keeps using ``created_at``
      and keeps being over-conservative — the behaviour we already had;
    * a resource whose lineage row is missing writes nothing at all;
    * an exception here is logged and swallowed, because a job whose resources all landed
      must not be reported failed over a provenance refinement — and a *retried* create
      of resources that already exist is the outcome idempotency exists to prevent. Same
      isolation, and the same reason, as `_project_lineage`.
    """
    landed = list(landed_resources(job.resource_states, dict(job.run_parameters.plan or {})))
    # Upgraded in place: the runtime id did not change, but the import wrote to it, so
    # its baseline must move or the next release reads our own upgrade as a tenant edit.
    #
    # The create-path write is once-only by design, so an upgraded row goes through
    # `_advance_upgraded_baseline` instead — which moves the baseline only when the
    # upgrade overwrote no tenant edit (see `upgrade_baseline_may_advance`).
    seen = {row.resource_logical_id for row in landed}
    upgraded: dict[str, dict[str, Any]] = {}
    for upgrade in update_plan_doc(job).get("resources") or ():
        lid = str(upgrade.get("resource_logical_id", ""))
        status = str((job.resource_states or {}).get(lid, {}).get("update_status", ""))
        if lid in seen or status != UpdateStatus.UPDATED.value:
            continue
        if upgrade.get("runtime_resource_id") and upgrade.get("destination"):
            upgraded[lid] = dict(upgrade)
            landed.append(
                LandedResource(
                    resource_logical_id=lid,
                    runtime_resource_id=str(upgrade["runtime_resource_id"]),
                    destination=str(upgrade["destination"]),
                )
            )
    if not landed:
        return

    destinations = _destinations()
    actor = _actor_for(job)
    recorded = 0
    for row in landed:
        try:
            planned = _planned_resource(job, row.resource_logical_id)
            observed = destinations.observe(
                destination=row.destination,
                runtime_resource_id=row.runtime_resource_id,
                actor=actor,
                # Schemas key on it and `route` raises without it. Read from the frozen
                # plan, which is the same source the rollback worker uses.
                variant=planned.variant if planned else None,
                # The partition, from the row this resource's create wrote — otherwise
                # the read-back is a 404 for a platform resource and the baseline is
                # silently never recorded.
                scope=_recorded_scope((job.resource_states or {}).get(row.resource_logical_id)),
            )
            stamp = destination_updated_at(observed)
            spec = DESTINATION_SPECS.get(row.destination)
            revision = (
                destination_revision(observed, spec.revision_field)
                if spec and spec.revision_field
                else None
            )
            if not stamp and revision is None:
                logger.info(
                    "Nothing to baseline against; the modification check will fall back "
                    "to the creation time",
                    extra={
                        "destination": row.destination,
                        "resource_logical_id": row.resource_logical_id,
                    },
                )
                continue
            if row.resource_logical_id in upgraded:
                if _advance_upgraded_baseline(
                    repo,
                    job,
                    row,
                    plan_row=upgraded[row.resource_logical_id],
                    observed_updated_at=stamp,
                    observed_revision=revision,
                ):
                    recorded += 1
            elif repo.record_destination_baseline(
                tenant_id=job.tenant_id,
                destination=row.destination,
                runtime_resource_id=row.runtime_resource_id,
                observed_updated_at=stamp,
                observed_revision=revision,
            ):
                recorded += 1
        except Exception:  # noqa: BLE001 — a baseline must not fail a landed import
            logger.exception(
                "Failed to record a destination baseline",
                extra={
                    "job_id": job.job_id,
                    "resource_logical_id": row.resource_logical_id,
                    "destination": row.destination,
                },
            )
    logger.info(
        "Recorded destination baselines",
        extra={"recorded": recorded, "landed": len(landed)},
    )


def _advance_upgraded_baseline(
    repo: ImportsRepository,
    job: ImportJob,
    row: LandedResource,
    *,
    plan_row: dict[str, Any],
    observed_updated_at: str,
    observed_revision: int | None,
) -> bool:
    """Move an upgraded resource's baseline past the upgrade's own write, when safe.

    Without this the baseline stays at the import, the upgrade's PATCH reads as a tenant
    edit, and the resource is retained as the tenant's own on its next release. Kept
    conservative: a resource whose upgrade kept a tenant edit, or whose state cannot be
    judged, keeps its old baseline (retained — wrong in the harmless direction).
    """
    lineage = repo.get_lineage(
        job.tenant_id, destination=row.destination, runtime_resource_id=row.runtime_resource_id
    )
    if lineage is None:
        return False
    update = job.run_parameters.update
    choice = str((update.choices if update else {}).get(row.resource_logical_id, ""))
    # A revive publishes the release onto a copy Templates itself retired; the planner
    # refused it unless the block was still active, and the retired version holds no
    # tenant edit the new one could have overwritten. Without advancing, the next
    # uninstall reads that publish as a tenant edit and keeps the schema as "yours".
    revived = any(
        r.get("resource_logical_id") == row.resource_logical_id and r.get("revive")
        for r in (job.run_parameters.plan or {}).get("resources") or ()
    )
    if not revived and not upgrade_baseline_may_advance(
        plan_row=plan_row,
        choice=choice,
        baseline_revision=lineage.destination_revision,
        baseline_updated_at=lineage.modification_baseline,
    ):
        logger.info(
            "Upgraded resource keeps its import baseline: it may carry a tenant edit",
            extra={"resource_logical_id": row.resource_logical_id, "choice": choice},
        )
        return False
    return repo.advance_destination_baseline(
        tenant_id=job.tenant_id,
        destination=row.destination,
        runtime_resource_id=row.runtime_resource_id,
        observed_updated_at=observed_updated_at,
        observed_revision=observed_revision,
        expected_revision=lineage.destination_revision,
        expected_updated_at=lineage.destination_updated_at or "",
    )


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _require_job(repo: ImportsRepository, tenant_id: str, job_id: str) -> ImportJob:
    job = repo.get_job(tenant_id, job_id)
    if job is None:
        raise ValueError(f"import job {job_id} not found in tenant {tenant_id}")
    return job


def _activation_scope_gap(job: ImportJob, resource_logical_id: str) -> tuple[str, ...]:
    """Scopes this resource's chosen integrations do not grant.

    Scoped to the resource, because a package's requirements span several graphs and one
    node's under-scoped credential must not hold back a sibling resource that is
    perfectly configured. That scoping is the same one the body injector uses, so
    "which requirements belong to this resource" is answered once.
    """
    rows = resolve_requirements(
        (job.run_parameters.plan or {}).get("bindings") or (), job.run_parameters.bindings
    )
    unsatisfied = set(unsatisfied_activation_refs(rows))
    gap: list[str] = []
    for row in rows:
        if binding_key(row.logical_node_ref, row.ref) not in unsatisfied:
            continue
        owner, _node = split_logical_node_ref(row.logical_node_ref)
        if owner and owner != resource_logical_id:
            continue
        gap.extend(row.scope_gap)
    return tuple(dict.fromkeys(gap))


def _planned_resource(job: ImportJob, resource_logical_id: str) -> PlannedResource | None:
    """Find one resource in the job's frozen plan document."""
    for row in job.run_parameters.plan.get("resources") or []:
        if row.get("resource_logical_id") == resource_logical_id:
            return PlannedResource(
                resource_logical_id=row["resource_logical_id"],
                kind=str(row.get("kind", "")),
                destination=str(row.get("destination", "")),
                source_resource_id=str(row.get("source_resource_id", "")),
                resolved_version=str(row.get("resolved_version", "")),
                declared_version_range=row.get("declared_version_range"),
                level=int(row.get("level", 0)),
                depends_on=tuple(row.get("depends_on") or ()),
                variant=row.get("variant"),
                models=tuple(row.get("models") or ()),
            )
    return None


def _created_runtime_ids(job: ImportJob) -> dict[str, str]:
    """``{resource_logical_id: runtime_resource_id}`` for what this job has created.

    Read off the job's own resource states rather than passed down the execution:
    the states are the record rollback and retry already trust, and a second copy
    threaded through the state machine could disagree with them.

    A resource recorded ``possibly_created`` deliberately does NOT appear — it has
    no addressable id, and pointing a sibling at a resource nobody can address is
    strictly worse than refusing to create that sibling.
    """
    return {
        logical_id: str(entry["runtime_resource_id"])
        for logical_id, entry in (job.resource_states or {}).items()
        if entry.get("runtime_resource_id")
    }


def _build_create_body(job: ImportJob, planned: PlannedResource) -> dict[str, Any]:
    """Assemble the destination create body for one planned resource.

    A thin adapter over :func:`domain.body_render.render_destination_body`: it does
    the two things a worker must (read the catalog row, fetch the bytes) and nothing
    else. The rendering itself is pure and shared with the update planner's base
    reconstruction, because a base rendered by a *second* implementation would drift
    from this one and every drift verdict the planner produced would be partly its
    own (:mod:`domain.body_render`).

    The snapshot is **verified against the release's recorded checksum**
    (immutability is verified at consumption, not assumed). That verification used to
    be claimed by this docstring and not performed — the field was read from the
    catalog row and never compared.
    """
    catalog = _catalog_repo()
    record = catalog.get_standalone_release(planned.source_resource_id, planned.resolved_version)
    if record is None:
        raise ValueError(
            f"{planned.source_resource_id}@{planned.resolved_version} is no longer in the catalog"
        )

    return render_destination_body(
        _artifacts().get_bytes(record.snapshot_s3_key),
        RenderInputs(
            content_type=getattr(record, "content_type", "") or "",
            resource_logical_id=planned.resource_logical_id,
            destination=planned.destination,
            source_resource_id=planned.source_resource_id,
            resolved_version=planned.resolved_version,
            resource_name=record.name or "",
            name_field=DESTINATION_SPECS[planned.destination].name_field,
            name_slug=DESTINATION_SPECS[planned.destination].name_slug,
            variables=job.run_parameters.variables or {},
            declared_variables=job.run_parameters.plan.get("variables") or (),
            plan_bindings=job.run_parameters.plan.get("bindings") or (),
            binding_choices=job.run_parameters.bindings,
            sibling_runtime_ids=_created_runtime_ids(job),
        ),
        expected_checksum=record.checksum_sha256,
    )


def authored_scope(destination: str, body: Any) -> str | None:
    """The partition selector the AUTHORED body asks for, or ``None``.

    ``None`` for every destination that has a single partition (all of them but
    entity-views), and for a document that declares no scope — the absent case
    resolves to the caller's own tenant, which is both today's behaviour and the safe
    direction: a lifecycle call that loses its selector fails inside the caller's own
    partition rather than succeeding against the platform default.

    Read from the document rather than from a manifest field so there is exactly one
    thing that decides which partition a seed writes to. The engine already sends the
    document as the create body and ``create_view`` derives the partition from this
    same field, so a selector derived from anything else could disagree with the
    resource it is addressing.
    """
    spec = DESTINATION_SPECS.get(destination)
    if spec is None or not spec.selects_partition:
        return None
    field = str(spec.scope_body_field)
    value = body.get(field) if isinstance(body, dict) else None
    return str(value).strip() or None if isinstance(value, str) else None


def rebuild_plan_for(job: ImportJob, catalog: TemplatesRepository) -> ImportPlan:
    """Recompute a plan from the catalog — **diagnostics only, never execution**.

    Exposed because it is genuinely useful when investigating a job whose plan looks
    wrong, and named explicitly so nobody wires it into the create path: the frozen-plan rule makes
    the frozen plan authoritative, and a task that re-planned could create in a
    different order than the one the user agreed to.
    """
    entry = job.run_parameters.entry
    loaded = load_plan_source(
        catalog,
        plane=str(entry.get("plane", "")),
        entry_id=str(entry.get("entry_id", "")),
        version=str(entry.get("version", "")),
        tenant_id=job.tenant_id,
    )
    return build_plan(loaded.source, supplied_variables=job.run_parameters.variables)
