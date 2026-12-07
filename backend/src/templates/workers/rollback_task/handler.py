"""Rollback state-machine task handler — plan · delete · finalize.

**Its own machine, writing the same job item**. Two unrelated flows branched
inside one machine is worse than two machines: the import machine's states would have to
carry a "which direction am I going" flag through every level, and the two retriers, the
two timeouts and the two failure vocabularies would sit on top of each other.

A separate *task module* for the same reason the machine is separate: nothing here may
create, and nothing in the import task may delete. The two writing machines for the two
per-resource axes are these two files, and the axis a file is allowed to write is
the one thing about them that must never be edited by accident.

Four rules this module exists to hold:

1. **Only what this job created.** The candidate set is computed by
   ``rollback_candidates`` over this job's own rows — never a query for "resources of this
   kind in this tenant". The exact-blast-radius invariant is the difference between a
   cleanup and an outage.
2. **Reverse dependency order**, from the job's own frozen plan.
3. **A resource changed since import is retained and reported**, and so is one whose
   modification cannot be determined.
4. **A refusal is a refusal, not a transient.** Integrity and authorization failures are
   recorded against the resource and never retried, because retrying them produces the
   same answer and buries the reason under attempts.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.import_job import ImportJob
from domain.import_state import (
    RollbackStatus,
    recorded_destination_scope,
    rollback_candidates,
)
from domain.lineage import REMOVED_BY_ROLLBACK
from domain.rollback import (
    RETAINED_REASONS,
    deletion_order,
    modification_verdict,
    rollback_outcome_state,
    rollback_report,
)
from domain.sharing import IDENTITY_RETAINED_ON_REMOVAL
from infra.destinations import DESTINATION_SPECS, Actor, DestinationClient, OutcomeKind
from infra.imports_repository import ImportsRepository
from infra.installation_effects import installation_key_of, plan_row, write_installation
from infra.installations_repository import InstallationsRepository

logger = Logger()
tracer = Tracer()

__all__ = ["handler"]


class TransientDeleteError(Exception):
    """Retryable by the state machine's task-level retrier."""


# ---------------------------------------------------------------------------
# Adapters — built per invocation so tests can swap one seam
# ---------------------------------------------------------------------------


def _installations() -> InstallationsRepository:
    return InstallationsRepository(os.environ["TEMPLATE_IMPORTS_TABLE_NAME"])


def _imports_repo() -> ImportsRepository:
    return ImportsRepository(os.environ["TEMPLATE_IMPORTS_TABLE_NAME"])


def _destinations() -> DestinationClient:
    return DestinationClient()


def _actor_for(job: ImportJob) -> Actor:
    """Who the deletions act as.

    **The initiating user**, from the actor recorded on the job when the rollback was
    requested — never a service principal and never the installer. The system installer's whole point:
    one delete implementation whose actor is caller-supplied is otherwise reachable from
    the recovery path with installer authority, and an Editor could roll back deploy-time
    hydration and delete the tenant's default pipelines.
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
    """Dispatch one rollback task."""
    action = str(event.get("action", "")).strip()
    tenant_id = str(event.get("tenant_id", ""))
    job_id = str(event.get("job_id", ""))
    logger.append_keys(job_id=job_id, tenant_id=tenant_id, action=action)

    if action == "plan":
        return _plan(tenant_id, job_id)
    if action == "delete":
        return _delete(tenant_id, job_id, str(event.get("resource_logical_id", "")))
    if action == "finalize":
        return _finalize(tenant_id, job_id)
    raise ValueError(f"unknown rollback task action {action!r}")


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


def _plan(tenant_id: str, job_id: str) -> dict[str, Any]:
    """Compute the blast radius and the order, and report both.

    The candidate set is computed **again** here rather than passed in with the execution
    input, for the same reason the import machine re-reads its plan: the record is
    the authority, and a set carried in the start payload is a second source of truth the
    requesting route could get wrong with nothing noticing. It is also *narrower* by the
    time this runs if anything settled in between, and narrower is the safe direction.
    """
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    candidates = list(rollback_candidates(job.resource_states))
    levels = deletion_order(job.run_parameters.plan, candidates)

    logger.info(
        "Rollback planned",
        extra={"candidates": len(candidates), "levels": len(levels)},
    )
    return {
        "job_id": job_id,
        "tenant_id": tenant_id,
        # Reverse dependency order, as levels the machine iterates sequentially.
        "levels": [list(level) for level in levels],
        "level_count": len(levels),
        "candidates": candidates,
    }


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


def _delete(tenant_id: str, job_id: str, resource_logical_id: str) -> dict[str, Any]:
    """Remove one resource, or record why it was kept."""
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    entry = job.resource_states.get(resource_logical_id)
    if entry is None:
        raise ValueError(f"{resource_logical_id!r} is not in job {job_id}'s record")

    already = str(entry.get("rollback_status", RollbackStatus.NONE.value))
    if already != RollbackStatus.NONE.value:
        # Idempotent: a retried iteration must not re-decide a resource whose outcome is
        # already recorded, or a retained row could be turned into a deleted one.
        return {
            "resource_logical_id": resource_logical_id,
            "rollback_status": already,
            "skipped_because": "already_recorded",
        }

    destination = _destination_for(job, resource_logical_id)
    variant = _variant_for(job, resource_logical_id)
    # WHICH PARTITION of the destination this resource landed in, recorded by the create
    # phase from the authored body's own scope. Load-bearing on this path specifically:
    # a removal aimed at the wrong partition archives the platform default that every
    # tenant on the deployment resolves, so a tenant undoing their own import would
    # remove everybody's. Absent → the caller's own tenant.
    scope = recorded_destination_scope(entry)
    runtime_id = entry.get("runtime_resource_id")
    actor = _actor_for(job)

    shared = _still_shared(job, resource_logical_id)
    if shared is not None:
        return _record(
            repo,
            tenant_id,
            job_id,
            resource_logical_id,
            RollbackStatus.RETAINED_SHARED.value,
            message=shared,
        )

    if not runtime_id:
        # `possibly_created` with no id: something may exist under this job's idempotency
        # key and nothing can address it. Recorded as refused rather than deleted, because
        # claiming a deletion we did not perform is the one report entry that could send a
        # user away from a live orphan.
        return _record(
            repo,
            tenant_id,
            job_id,
            resource_logical_id,
            RollbackStatus.REFUSED.value,
            code="TEMPLATE-024",
            message="no runtime id to delete; reconcile by idempotency key",
        )

    if not destination:
        return _record(
            repo,
            tenant_id,
            job_id,
            resource_logical_id,
            RollbackStatus.REFUSED.value,
            code="TEMPLATE-017",
            message="resource is absent from the frozen plan; its owner is unknown",
        )

    spec = DESTINATION_SPECS.get(destination)
    verdict = modification_verdict(
        # **This resource's own** baseline, not the job's: the moment the import last
        # wrote to *this* resource, which is the only timestamp a per-resource comparison
        # can honestly use. The job's `updated_at` moves with every later write, so using
        # it would make an untouched resource look modified as soon as anything else on
        # the job happened after it.
        import_wrote_at=_import_wrote_at(repo, job, destination, str(runtime_id)),
        observed=_destinations().observe(
            destination=destination,
            runtime_resource_id=str(runtime_id),
            actor=actor,
            variant=variant,
            scope=scope,
        ),
        # Preferred over the timestamp where the destination publishes a counter, because
        # a timestamp also moves for writes that were ours.
        revision_field=spec.revision_field if spec else None,
        baseline_revision=_baseline_revision(repo, job, destination, str(runtime_id)),
        initial_revision=spec.initial_revision if spec else 1,
    )
    if verdict.retained:
        # Retained and *reported*. The row is the only place a user finds out their
        # edit survived, which is why the reason is recorded rather than logged.
        recorded = _record(
            repo,
            tenant_id,
            job_id,
            resource_logical_id,
            RollbackStatus.RETAINED_MODIFIED_SINCE_IMPORT.value,
            code=verdict.reason,
            message=RETAINED_REASONS.get(verdict.reason, verdict.reason),
        )
        _forget_created(job, resource_logical_id, retained=True)
        return recorded

    outcome = _destinations().delete(
        destination=destination,
        runtime_resource_id=str(runtime_id),
        actor=actor,
        job_id=job_id,
        resource_logical_id=resource_logical_id,
        variant=variant,
        # The partition, same as the observe above. Omitting it here was the whole
        # defect in miniature: the verdict was computed against the right resource and
        # the REMOVAL then went to the caller's own tenant — or, while the selector was
        # still a constant in the path template, to the platform partition for every
        # caller. A removal in the wrong partition archives the Default Entity Page
        # every tenant on the deployment resolves.
        scope=scope,
    )

    if outcome.retryable:
        # Raised so the machine's task-level retrier gets a chance before the row is
        # written off. The retrier lives on this task, never on the iterator.
        raise TransientDeleteError(
            f"{destination} transient failure deleting {resource_logical_id}: {outcome.message}"
        )

    if outcome.removed:
        updated = _record(
            repo,
            tenant_id,
            job_id,
            resource_logical_id,
            RollbackStatus.DELETED.value,
            already_deleted=outcome.kind == OutcomeKind.ALREADY_DELETED.value,
        )
        # The mapping is **retained and marked**, never deleted, and it goes
        # through the same single owner the destination-deletion consumer uses — so the
        # catalog badge and the provenance record move together.
        _mark_lineage_removed(repo, job, destination, str(runtime_id))
        _forget_created(job, resource_logical_id, retained=False)
        return updated

    # A refusal on integrity or authorization grounds. Recorded against the resource and
    # **not** retried: retrying produces the same answer and buries the reason.
    return _record(
        repo,
        tenant_id,
        job_id,
        resource_logical_id,
        RollbackStatus.REFUSED.value,
        code=outcome.code or "TEMPLATE-017",
        message=outcome.message,
    )


# ---------------------------------------------------------------------------
# finalize
# ---------------------------------------------------------------------------


def _finalize(tenant_id: str, job_id: str) -> dict[str, Any]:
    """Write the terminal rollback state. The last write of the run."""
    repo = _imports_repo()
    job = _require_job(repo, tenant_id, job_id)
    _release_adopted(job)

    # The set the outcome is judged over: every row this rollback was responsible for,
    # which is every row that now carries a rollback outcome. Recomputing
    # `rollback_candidates` here would return *nothing* — they all have an outcome now —
    # so the judgement reads the outcomes themselves.
    decided = [
        logical_id
        for logical_id, entry in job.resource_states.items()
        if str(entry.get("rollback_status", RollbackStatus.NONE.value)) != RollbackStatus.NONE.value
    ]
    outcome_state = rollback_outcome_state(job.resource_states, decided)

    final = repo.transition(
        tenant_id=tenant_id,
        job_id=job_id,
        from_state=job.state,
        to_state=outcome_state,
        expected_version=job.version,
    )
    report = rollback_report(job.resource_states, decided)
    logger.info("Rollback finalized", extra={"state": final.state, "report": report})
    return {
        "job_id": job_id,
        "tenant_id": tenant_id,
        "state": final.state,
        "report": report,
    }


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _still_shared(job: ImportJob, resource_logical_id: str) -> str | None:
    """Why a resource this job wrote must be kept, or ``None`` if it may be removed.

    * Upgraded in place (including a republish that went through the create path): it
      existed before this job, so a rollback never removes it.
    * Created by this job, but another installation adopted it since: this
      installation's use is removed and the resource stays, because deleting it would
      break every other installation that uses it.
    """
    row = plan_row(job, resource_logical_id)
    if str(row.get("action") or "") == "upgrade":
        return "kept: it existed before this job, which upgraded it in place"
    key = str(row.get("resource_key") or "")
    if not key:
        return None
    installations = _installations()
    record = installations.get_resource(job.tenant_id, key)
    mine = installation_key_of(job)
    others = sorted(k for k in (record.consumers if record else {}) if k != mine)
    if not others:
        return None
    installations.remove_consumer(job.tenant_id, resource_key=key, installation=mine)
    return f"kept: also used by {', '.join(others)}"


def _forget_created(job: ImportJob, resource_logical_id: str, *, retained: bool) -> None:
    """Stop this installation consuming a resource its rollback just decided. Never raises.

    The same end state an uninstall leaves: a resource rollback deleted is forgotten, and
    one it kept because the tenant changed it stays as a tenant-owned record with no
    template consuming it. Without this the installation kept listing a resource it no
    longer has, so it survived the rollback as ``partial`` and blocked a clean reinstall.
    Only reached when no other installation uses the resource: `_still_shared` returns
    first otherwise.
    """
    row = plan_row(job, resource_logical_id)
    key = str(row.get("resource_key") or "")
    if not key:
        return
    try:
        installations = _installations()
        after = installations.remove_consumer(
            job.tenant_id, resource_key=key, installation=installation_key_of(job)
        )
        if after is None or after.consumers:
            return
        if retained:
            installations.mark_retained(job.tenant_id, resource_key=key)
        elif str(row.get("kind") or "") in IDENTITY_RETAINED_ON_REMOVAL:
            # A deprecated schema block or an archived prompt still holds its identity
            # at the destination — see installation_effects.release_resource for the
            # full explanation. Marked directly, not left to `_mark_lineage_removed`'s
            # side effect, which no-ops without a lineage row: leave the marker standing
            # so a later reinstall does not collide at the destination. The reason says
            # Templates removed it, which is what lets a reinstall republish a schema.
            if after.runtime_resource_id:
                installations.mark_removed(
                    job.tenant_id,
                    resource_key=key,
                    runtime_resource_id=after.runtime_resource_id,
                    reason=REMOVED_BY_ROLLBACK,
                )
        else:
            installations.delete_resource(job.tenant_id, resource_key=key, require_unused=True)
    except Exception:  # noqa: BLE001 — the rollback outcome is the fact; this is a projection
        logger.exception("Could not release a rolled-back resource", extra={"resource_key": key})


def _release_adopted(job: ImportJob) -> None:
    """Undo this job's adoptions: remove the consumer rows it added. Never raises.

    An adopted resource was never this job's to delete, so it is not a rollback
    candidate; but the installation's use of it began with this job, and a rollback
    that left it would keep the installation pinned to a resource it no longer has.
    Then refold the installation record from what remains.
    """
    installations = _installations()
    mine = installation_key_of(job)
    for logical_id, entry in (job.resource_states or {}).items():
        row = plan_row(job, logical_id)
        if str(entry.get("create_status")) != "reused" or not row.get("new_consumer"):
            continue
        try:
            installations.remove_consumer(
                job.tenant_id, resource_key=str(row.get("resource_key")), installation=mine
            )
        except Exception:  # noqa: BLE001
            logger.exception("Could not release an adopted resource on rollback")
    write_installation(installations, _require_job(_imports_repo(), job.tenant_id, job.job_id))


def _require_job(repo: ImportsRepository, tenant_id: str, job_id: str) -> ImportJob:
    job = repo.get_job(tenant_id, job_id)
    if job is None:
        raise ValueError(f"import job {job_id} not found in tenant {tenant_id}")
    return job


def _destination_for(job: ImportJob, resource_logical_id: str) -> str:
    """Which domain owns this resource, from the job's frozen plan."""
    for row in (job.run_parameters.plan or {}).get("resources") or []:
        if row.get("resource_logical_id") == resource_logical_id:
            return str(row.get("destination", ""))
    return ""


def _variant_for(job: ImportJob, resource_logical_id: str) -> str | None:
    """Which of the destination's routes this resource used, from the frozen plan.

    Read from the plan rather than re-derived from the catalog: rollback must address
    the resource at the route the import actually created it under, and the release's
    declaration could have changed in a later version since.
    """
    for row in (job.run_parameters.plan or {}).get("resources") or []:
        if row.get("resource_logical_id") == resource_logical_id:
            return row.get("variant")
    return None


def _record(
    repo: ImportsRepository,
    tenant_id: str,
    job_id: str,
    resource_logical_id: str,
    status: str,
    *,
    code: str = "",
    message: str = "",
    already_deleted: bool = False,
) -> dict[str, Any]:
    """Write one resource's rollback outcome and return the task result."""
    repo.set_resource_state(
        tenant_id=tenant_id,
        job_id=job_id,
        resource_logical_id=resource_logical_id,
        rollback_status=status,
        error_code=code or None,
        error_message=message or None,
    )
    return {
        "resource_logical_id": resource_logical_id,
        "rollback_status": status,
        "already_deleted": already_deleted,
    }


def _baseline_revision(
    repo: ImportsRepository, job: ImportJob, destination: str, runtime_resource_id: str
) -> int | None:
    """The destination's edit counter as the import left it, or ``None``.

    ``None`` is meaningful rather than missing: the gate then compares against the
    destination's declared *initial* revision, which is how a resource imported before
    baselines were recorded can still be judged.
    """
    try:
        lineage = repo.get_lineage(
            job.tenant_id, destination=destination, runtime_resource_id=runtime_resource_id
        )
    except Exception:  # noqa: BLE001 — an unreadable lineage degrades to retention
        logger.warning("Could not read lineage for the revision check")
        return None
    return lineage.destination_revision if lineage else None


def _import_wrote_at(
    repo: ImportsRepository, job: ImportJob, destination: str, runtime_resource_id: str
) -> str:
    """When the import last wrote to *this* resource, from its lineage item.

    Delegates the choice of clock to `ResourceLineage.modification_baseline`, which
    prefers the destination's own read-back stamp over our creation time — the F1 fix.
    Reading `created_at` directly here would reintroduce it.

    Falls back to the job's creation time — not its `updated_at`, which moves with every
    later write. An empty answer is fine: `modification_verdict` treats "we do not know
    when we wrote it" as an absent signal and retains, which is the safe direction.
    """
    try:
        lineage = repo.get_lineage(
            job.tenant_id, destination=destination, runtime_resource_id=runtime_resource_id
        )
    except Exception:  # noqa: BLE001 — an unreadable lineage degrades to retention
        logger.warning("Could not read lineage for the modification check")
        return ""
    if lineage and lineage.modification_baseline:
        return lineage.modification_baseline
    return job.created_at


def _mark_lineage_removed(
    repo: ImportsRepository, job: ImportJob, destination: str, runtime_resource_id: str
) -> None:
    """Mark the lineage removed through the single owner, never raising outward.

    A projection: the deletion is a fact and the rollback outcome is already recorded, so
    a failed lineage write must not turn a completed deletion into a refusal — which would
    then be reported to the user as debris that is actually gone.
    """
    try:
        # `record_lifecycle` carries the liveness up to the entry aggregate too, so the
        # catalog stops claiming the tenant has something this rollback just removed.
        # The dedupe key is derived from the job and the resource rather than random, so a
        # retried iteration is refused rather than re-applied.
        repo.record_lifecycle(
            tenant_id=job.tenant_id,
            destination=destination,
            runtime_resource_id=runtime_resource_id,
            live=False,
            reason=REMOVED_BY_ROLLBACK,
            event_id=f"rollback:{job.job_id}:{destination}:{runtime_resource_id}",
        )
    except Exception:  # noqa: BLE001 — a projection must not fail a recorded deletion
        logger.exception(
            "Could not mark lineage removed after a rollback deletion",
            extra={"destination": destination, "runtime_resource_id": runtime_resource_id},
        )
