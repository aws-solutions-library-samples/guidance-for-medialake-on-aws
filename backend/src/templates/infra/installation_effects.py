"""What an installation operation does to the shared-resource records.

Called by the submit routes (leases) and by the import task (land, adopt, release,
finalize). Kept in one module so the API and the worker cannot disagree about what a
plan row's ``action`` means for the shared record.

Every function here takes the frozen plan as its authority — it never
re-resolves — and every write it makes is conditional in
:class:`~infra.installations_repository.InstallationsRepository`.

"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.errors import ResourceBusyError
from domain.import_job import ImportJob
from domain.import_state import JobKind
from domain.installations import (
    ConsumerRecord,
    Installation,
    InstallationState,
    RenderContext,
)
from domain.resolution import Action, ResourceScope, ResourceState
from domain.rollback import modification_verdict
from domain.sharing import IDENTITY_RETAINED_ON_REMOVAL, split_installation_key

logger = Logger(child=True)

__all__ = [
    "REMOVED_BY_UNINSTALL",
    "ReleaseResult",
    "TransientReleaseError",
    "adopt_resource",
    "consumer_for",
    "installation_key_of",
    "land_created",
    "land_upgraded",
    "plan_row",
    "release_leases",
    "release_resource",
    "render_context_for",
    "take_leases",
    "write_installation",
]

#: Lineage removal reason for a resource deleted because its last consumer left.
REMOVED_BY_UNINSTALL = "uninstalled"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# ---------------------------------------------------------------------------
# Reading the frozen plan
# ---------------------------------------------------------------------------


def installation_key_of(job: ImportJob) -> str:
    plan = dict(job.run_parameters.plan or {})
    if plan.get("installation"):
        return str(plan["installation"])
    entry = dict(job.run_parameters.entry or {})
    return f"{entry.get('plane', '')}:{entry.get('entry_id', '')}"


def plan_row(job: ImportJob, logical_id: str) -> dict[str, Any]:
    for row in (job.run_parameters.plan or {}).get("resources") or []:
        if row.get("resource_logical_id") == logical_id:
            return dict(row)
    return {}


def consumer_for(row: Mapping[str, Any]) -> ConsumerRecord:
    pinned = str(row.get("pinned_version") or row.get("resolved_version") or "")
    return ConsumerRecord(
        logical_id=str(row.get("resource_logical_id", "")),
        declared_range=str(row.get("declared_version_range") or f"^{pinned}"),
        pinned_version=pinned,
    )


def render_context_for(job: ImportJob, logical_id: str) -> RenderContext:
    """The inputs this job rendered ``logical_id`` with, as a durable record."""
    plan = dict(job.run_parameters.plan or {})
    siblings = {
        lid: str(entry["runtime_resource_id"])
        for lid, entry in (job.resource_states or {}).items()
        if entry.get("runtime_resource_id")
    }
    for row in plan.get("resources") or []:
        rid = row.get("runtime_resource_id")
        if rid and row.get("resource_logical_id") not in siblings:
            siblings[str(row["resource_logical_id"])] = str(rid)
    return RenderContext(
        job_id=job.job_id,
        logical_id=logical_id,
        variables=dict(job.run_parameters.variables or {}),
        declared_variables=list(plan.get("variables") or []),
        plan_bindings=list(plan.get("bindings") or []),
        binding_choices=dict(job.run_parameters.bindings or {}),
        sibling_runtime_ids=siblings,
    )


# ---------------------------------------------------------------------------
# Leases — taken at submission
# ---------------------------------------------------------------------------


def take_leases(
    installations: Any,
    *,
    tenant_id: str,
    job_id: str,
    plan_doc: Mapping[str, Any],
    update_plan_doc: Mapping[str, Any] | None = None,
) -> list[str]:
    """Lease every resource the plan will create or upgrade, all or nothing.

    Returns the leased keys. On a refused lease, releases what was taken and re-raises
    ``TEMPLATE-034`` so the submission writes no job.
    """
    upgrading = {
        str(r.get("resource_logical_id"))
        for r in (update_plan_doc or {}).get("resources") or []
        if r.get("disposition") in {"update", "conflict", "add"}
    }
    taken: list[str] = []
    try:
        for row in plan_doc.get("resources") or []:
            action = str(row.get("action") or Action.CREATE.value)
            key = str(row.get("resource_key") or "")
            if not key:
                continue
            lid = str(row.get("resource_logical_id"))
            if action == Action.CREATE.value:
                _kind, _, rest = key.partition(":")
                ref, _, instance = rest.partition("#")
                installations.lease_for_create(
                    tenant_id,
                    resource_key=key,
                    job_id=job_id,
                    kind=str(row.get("kind")),
                    resource_ref=ref,
                    destination=str(row.get("destination")),
                    version=str(row.get("resolved_version")),
                    instance=instance or None,
                )
                taken.append(key)
            elif action == Action.UPGRADE.value and lid in upgrading:
                installations.lease_for_upgrade(
                    tenant_id,
                    resource_key=key,
                    job_id=job_id,
                    from_version=str(row.get("from_version") or ""),
                    revive=bool(row.get("revive")),
                )
                taken.append(key)
    except ResourceBusyError:
        for key in taken:
            try:
                installations.release_lease(tenant_id, resource_key=key, job_id=job_id)
            except Exception:  # noqa: BLE001 — an expired lease frees itself
                logger.warning("Could not release a lease after a refused submit")
        raise
    return taken


def release_leases(installations: Any, job: ImportJob) -> None:
    """Give up every lease the job still holds. Idempotent; never raises."""
    for row in (job.run_parameters.plan or {}).get("resources") or []:
        key = row.get("resource_key")
        if not key or row.get("action") not in {Action.CREATE.value, Action.UPGRADE.value}:
            continue
        try:
            installations.release_lease(job.tenant_id, resource_key=str(key), job_id=job.job_id)
        except Exception:  # noqa: BLE001 — leases expire on their own
            logger.warning("Could not release a lease at finalize", extra={"resource_key": key})


# ---------------------------------------------------------------------------
# Landing
# ---------------------------------------------------------------------------


def land_created(
    installations: Any,
    job: ImportJob,
    logical_id: str,
    *,
    runtime_resource_id: str,
    destination_scope: str | None,
) -> bool:
    """Make a resource this job created live and record this installation as consumer.

    Best-effort in the same sense lineage is: the create is the fact, and a failed
    record write must not turn it into a failed create that is then retried. Returns
    whether the record was written.
    """
    row = plan_row(job, logical_id)
    key = row.get("resource_key")
    if not key:
        return False
    try:
        installations.land(
            job.tenant_id,
            resource_key=str(key),
            job_id=job.job_id,
            installation=installation_key_of(job),
            consumer=consumer_for(row),
            runtime_resource_id=runtime_resource_id,
            version=str(row.get("resolved_version") or ""),
            render=render_context_for(job, logical_id),
            destination_scope=destination_scope,
        )
    except Exception:  # noqa: BLE001
        logger.exception("Could not record a created shared resource", extra={"resource_key": key})
        return False
    return True


def land_upgraded(installations: Any, job: ImportJob, logical_id: str, *, version: str) -> None:
    """Record an upgrade that landed: new version, new render inputs, lease dropped."""
    row = plan_row(job, logical_id)
    key = row.get("resource_key")
    if not key:
        return
    record = installations.get_resource(job.tenant_id, str(key))
    if record is None:
        return
    try:
        installations.land(
            job.tenant_id,
            resource_key=str(key),
            job_id=job.job_id,
            installation=installation_key_of(job),
            consumer=consumer_for(row),
            runtime_resource_id=record.runtime_resource_id,
            version=version,
            render=render_context_for(job, logical_id),
            destination_scope=record.destination_scope,
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "Could not record an upgraded shared resource", extra={"resource_key": key}
        )


def adopt_resource(installations: Any, job: ImportJob, logical_id: str) -> Any:
    """Add this installation as a consumer of the installed copy the plan resolved.

    Raises:
        ResourceBusyError: the copy changed since the preview; the caller fails the row.
    """
    row = plan_row(job, logical_id)
    return installations.adopt(
        job.tenant_id,
        resource_key=str(row.get("resource_key")),
        installation=installation_key_of(job),
        consumer=consumer_for(row),
        expected_version=str(row.get("resolved_version") or ""),
    )


# ---------------------------------------------------------------------------
# Release
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReleaseResult:
    #: ``released`` (others still use it), ``removed`` (deleted), ``retained``
    #: (last consumer but modified, or not deletable), ``gone`` (already absent).
    outcome: str
    note: str = ""
    error_code: str = ""

    @property
    def ok(self) -> bool:
        return not self.error_code


def release_resource(
    *,
    installations: Any,
    imports: Any,
    destinations: Any,
    actor: Any,
    job: ImportJob,
    resource_key: str,
    logical_id: str,
    spec_for: Any,
    lineage_reason: str = REMOVED_BY_UNINSTALL,
) -> ReleaseResult:
    """Stop this installation consuming one resource; delete it if it was the last.

    The deletion rules are rollback's: a resource the tenant modified since it
    was installed, or whose modification cannot be judged, is **retained** — it becomes
    tenant-owned and is reported — never deleted. A platform-scope resource is never
    deleted by a tenant operation.
    """
    installation = installation_key_of(job)
    before = installations.get_resource(job.tenant_id, resource_key)
    mine = (before.consumers.get(installation), before.version) if before else None
    after = installations.remove_consumer(
        job.tenant_id, resource_key=resource_key, installation=installation
    )
    if after is None:
        return ReleaseResult("gone", "the resource was already removed from this tenant")
    if after.consumers:
        users = ", ".join(sorted(after.consumers))
        return ReleaseResult("released", f"still used by {users}, so it keeps running")
    if after.state == ResourceState.REMOVED.value:
        # Already deleted or archived at its destination; the marker has no consumer
        # left to restore it for.
        installations.delete_resource(job.tenant_id, resource_key=resource_key)
        return ReleaseResult("gone", "it had already been removed at its destination")
    if after.scope == ResourceScope.PLATFORM.value:
        return ReleaseResult("released", "platform-managed; kept for every tenant")
    if not after.runtime_resource_id:
        installations.delete_resource(job.tenant_id, resource_key=resource_key)
        return ReleaseResult("gone", "it was never created")

    spec = spec_for(after.destination)
    lineage = imports.get_lineage(
        job.tenant_id, destination=after.destination, runtime_resource_id=after.runtime_resource_id
    )
    observed = destinations.observe(
        destination=after.destination,
        runtime_resource_id=after.runtime_resource_id,
        actor=actor,
        scope=after.destination_scope,
    )
    if observed is None:
        # Not a clean read — which is "could not tell", not "gone". Retain, the direction
        # every removal path in this service fails in; a resource that really is
        # gone is forgotten by its destination's deletion event instead.
        installations.mark_retained(job.tenant_id, resource_key=resource_key)
        return ReleaseResult(
            "retained",
            "kept: its destination could not be read, so whether it was changed in this "
            "tenant could not be determined",
        )
    verdict = modification_verdict(
        import_wrote_at=(lineage.modification_baseline if lineage else "") or after.updated_at,
        observed=observed,
        revision_field=spec.revision_field if spec else None,
        baseline_revision=lineage.destination_revision if lineage else None,
        initial_revision=spec.initial_revision if spec else 1,
    )
    if verdict.retained:
        installations.mark_retained(job.tenant_id, resource_key=resource_key)
        if verdict.reason == "modification_unknown":
            # Say what we know. This path used to claim a tenant edit it had no
            # evidence of, which sent people looking for a change nobody made.
            return ReleaseResult(
                "retained",
                "kept: whether it was changed in this tenant could not be determined, so "
                "it is now yours and no longer managed by a template",
            )
        return ReleaseResult(
            "retained",
            "kept: it was changed in this tenant since it was installed, so it is now "
            "yours and no longer managed by a template",
        )

    outcome = destinations.delete(
        destination=after.destination,
        runtime_resource_id=after.runtime_resource_id,
        actor=actor,
        job_id=job.job_id,
        resource_logical_id=logical_id,
        scope=after.destination_scope,
    )
    if outcome.retryable:
        _restore_consumer(installations, job, resource_key, mine)
        raise TransientReleaseError(f"{after.destination} transient failure: {outcome.message}")
    if not outcome.removed:
        # The resource is still there and still this installation's: put the consumer
        # back so the installation keeps listing it and a retry releases it again. Found
        # on a live deploy: the Prompts service refused two archives, the consumers had
        # already been removed, and two live prompts were left that no record tracked.
        _restore_consumer(installations, job, resource_key, mine)
        return ReleaseResult(
            "retained",
            outcome.message or f"{after.destination} refused the removal",
            error_code=outcome.code or "TEMPLATE-017",
        )
    try:
        # Through the single liveness owner, which also forgets the installed record.
        imports.record_lifecycle(
            tenant_id=job.tenant_id,
            destination=after.destination,
            runtime_resource_id=after.runtime_resource_id,
            live=False,
            reason=lineage_reason,
            event_id=f"release:{job.job_id}:{after.destination}:{after.runtime_resource_id}",
        )
    except Exception:  # noqa: BLE001 — the deletion is the fact
        logger.exception("Could not mark lineage removed after a release")

    if after.kind in IDENTITY_RETAINED_ON_REMOVAL:
        # A deprecated schema block or an archived prompt is not gone: the destination
        # keeps the identity held (sharing.IDENTITY_RETAINED_ON_REMOVAL), so deleting the
        # record here would erase the only trace that the name is still claimed. Marked
        # directly — not left to `record_lifecycle`'s side effect above, which no-ops
        # without a lineage row — so a later reinstall's preview sees the marker instead
        # of previewing clean and colliding at the destination (found on a dev account:
        # a reinstalled package failed every schema and prompt row with TEMPLATE-033
        # right after a clean uninstall of the same package). The reason records that
        # Templates removed it, so a reinstall republishes a schema onto the held block
        # rather than blocking (resolution.REVIVED_BY_REPUBLISH).
        installations.mark_removed(
            job.tenant_id,
            resource_key=resource_key,
            runtime_resource_id=after.runtime_resource_id,
            reason=lineage_reason,
        )
        return ReleaseResult(
            "removed", "archived at its destination: the identity is still held there"
        )
    installations.delete_resource(job.tenant_id, resource_key=resource_key, require_unused=True)
    return ReleaseResult("removed", "removed: no other installation used it")


def _restore_consumer(installations: Any, job: ImportJob, resource_key: str, consumer: Any) -> None:
    """Re-add this installation's consumer row after a release the destination refused."""
    if consumer is None or consumer[0] is None:
        return
    record, version = consumer
    try:
        installations.adopt(
            job.tenant_id,
            resource_key=resource_key,
            installation=installation_key_of(job),
            consumer=record,
            expected_version=str(version or ""),
        )
    except Exception:  # noqa: BLE001 — the refusal is already recorded on the row
        logger.exception("Could not restore a consumer after a refused release")


class TransientReleaseError(Exception):
    """Retryable by the state machine's task-level retrier."""


# ---------------------------------------------------------------------------
# The installation record — written at finalize
# ---------------------------------------------------------------------------


def ensure_model_requirements(destinations: Any, job: ImportJob, actor: Any) -> list[dict] | None:
    """Install every model the job's release requires and is not met. Never raises.

    The requirements come from the frozen plan (``model_requirements``), so the job acts
    on exactly what the user was shown. Each is sent to the Models Service, which installs
    the newest shipped release in range unless an installation in range exists or is on
    its way, so a re-run, a retry or a second package needing the same model installs
    nothing more. Returns the outcome per model for the installation ledger, or ``None``
    when the release declares none (the record keeps what it had).
    """
    rows = (job.run_parameters.plan or {}).get("model_requirements") or []
    wanted = [
        (str(r.get("model_id") or ""), str(r.get("version_range") or ""))
        for r in rows
        if isinstance(r, dict)
    ]
    wanted = [(m, v) for m, v in wanted if m and v]
    if not wanted:
        return None
    ensure = getattr(destinations, "ensure_runtime_model", None)
    outcomes: list[dict] = []
    for model_id, version_range in sorted(set(wanted)):
        try:
            outcome = (
                ensure(actor=actor, model_id=model_id, version_range=version_range)
                if ensure is not None
                else {"action": "failed", "error": "no Models Service client"}
            )
        except Exception as exc:  # noqa: BLE001 — a model never fails a landed install
            logger.exception("Model requirement failed", extra={"model_id": model_id})
            outcome = {"action": "failed", "error": type(exc).__name__}
        outcomes.append({"model_id": model_id, "version_range": version_range, **dict(outcome)})
    logger.info(
        "Model requirements ensured",
        extra={
            "job_id": job.job_id,
            "outcomes": {o["model_id"]: o.get("action") for o in outcomes},
        },
    )
    return outcomes


def write_installation(
    installations: Any,
    job: ImportJob,
    *,
    uninstall: bool = False,
    models: list[dict] | None = None,
) -> None:
    """Fold a finished job into its installation record. Never raises.

    Install and upgrade: the installation moves to the job's version and records every
    resource it now consumes. Uninstall: the record goes once nothing is consumed.

    The write is conditional on the revision it read, so two jobs finishing at once
    cannot lose each other's fold; a lost race is re-read and folded again.
    """
    for _attempt in range(3):
        if _write_installation_once(installations, job, uninstall=uninstall, models=models):
            return
    logger.error("Gave up folding the installation record", extra={"job_id": job.job_id})


def _write_installation_once(
    installations: Any, job: ImportJob, *, uninstall: bool, models: list[dict] | None = None
) -> bool:
    key = installation_key_of(job)
    try:
        plane, entry_id = split_installation_key(key)
    except ValueError:
        return True
    try:
        existing = installations.get_installation(job.tenant_id, plane, entry_id)
        consumed: dict[str, str] = {}
        runtime_ids: dict[str, str] = {}
        dests: dict[str, str] = {}
        rows = (job.run_parameters.plan or {}).get("resources") or []
        # One batch read for the whole plan rather than a GetItem per row: a package may
        # carry up to 100 resources and this runs on every job's finalize.
        records = installations.get_resources(
            job.tenant_id, [str(r.get("resource_key") or "") for r in rows]
        )
        for row in rows:
            lid = str(row.get("resource_logical_id"))
            key_r = str(row.get("resource_key") or "")
            if not key_r:
                continue
            record = records.get(key_r)
            if record is None or key not in record.consumers:
                continue
            consumed[lid] = key_r
            if record.runtime_resource_id:
                runtime_ids[lid] = record.runtime_resource_id
            dests[lid] = record.destination

        if not consumed:
            if existing is not None:
                installations.delete_installation(job.tenant_id, plane, entry_id)
            return True

        entry = dict(job.run_parameters.entry or {})
        version = str(entry.get("version", ""))
        now = _now()
        complete = all(
            str(
                (job.resource_states or {})
                .get(str(r.get("resource_logical_id")), {})
                .get("create_status", "")
            )
            in {"created", "created_inactive", "reused"}
            or str(
                (job.resource_states or {})
                .get(str(r.get("resource_logical_id")), {})
                .get("update_status", "")
            )
            in {"updated", "added", "unchanged", "adopted", "skipped_kept_mine"}
            # A row the target release dropped is done once it is released: removed, or
            # kept because another installation or a tenant edit still holds it. Without
            # these, every upgrade that drops a resource ended `partial`.
            or (
                str(r.get("action") or "") == Action.RELEASE.value
                and str(
                    (job.resource_states or {})
                    .get(str(r.get("resource_logical_id")), {})
                    .get("update_status", "")
                )
                in {"removed", "orphaned"}
            )
            for r in rows
        )
        upgraded = existing is not None and existing.version and existing.version != version
        # An import that only ADOPTED copies this installation already runs rendered
        # nothing: every row was satisfied by a copy rendered from the inputs the record
        # already holds. Folding the job's variables and bindings in regardless is how a
        # same-version re-import, whose values changed nothing and so looked ignored,
        # became the render inputs of the NEXT upgrade — which then renamed and re-pointed
        # a pipeline at those values with no diff to review. So such a job keeps the
        # record's render inputs, and the job that last rendered with them as both
        # ``installed_by`` and ``last_job_id`` (the source job an upgrade names). The
        # consumed resources and the state are still folded: the adopt rows did attach.
        # Decided on the frozen plan, not on ``create_status``: an install that
        # upgraded a shared copy also records ``reused``, yet it rendered.
        reuse_only = (
            existing is not None
            and not upgraded
            and not uninstall
            and str(job.kind or JobKind.IMPORT.value) == JobKind.IMPORT.value
            and all(str(r.get("action") or Action.CREATE.value) == Action.ADOPT.value for r in rows)
        )
        base = existing or Installation(
            plane=plane,
            entry_id=entry_id,
            first_installed_at=now,
            system_installed=bool(job.system_actor),
        )
        render_inputs = (
            {
                "variables": dict(base.variables),
                "bindings": dict(base.bindings),
                "last_job_id": base.last_job_id,
                "installed_by": base.installed_by,
                "installed_at": base.installed_at,
            }
            if reuse_only
            else {
                "variables": dict(job.run_parameters.variables or {}),
                "bindings": dict(job.run_parameters.bindings or {}),
                "last_job_id": job.job_id,
                "installed_by": job.job_id,
                "installed_at": now,
            }
        )
        updated = base.model_copy(
            update={
                "owner_tenant_id": entry.get("owner_tenant_id") or base.owner_tenant_id,
                "version": version if not uninstall else base.version,
                "state": (
                    InstallationState.INSTALLED.value
                    if complete
                    else InstallationState.PARTIAL.value
                ),
                "resources": consumed,
                "runtime_ids": runtime_ids,
                "destinations": dests,
                **render_inputs,
                "upgraded_from": existing.version if upgraded else base.upgraded_from,
                "upgraded_by_job": job.job_id if upgraded else base.upgraded_by_job,
                "models": list(models) if models is not None else list(base.models),
            }
        )
        installations.put_installation(job.tenant_id, updated)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        logger.exception("Could not write the installation record", extra={"installation": key})
    except Exception:  # noqa: BLE001 — the job outcome is the authority
        logger.exception("Could not write the installation record", extra={"installation": key})
    return True
