"""Executing an update — the same state machine, a different verb per resource.

**Nothing new is orchestrated here.** The update runs through the import machine
unchanged: the same ``plan → park → levels → activate → finalize``
shape, the same nested per-level Maps, the same ``max_concurrency`` across levels. It
has to, for the same reason an import does — a prompt that pins a schema must be
updated *after* it — and reusing the machine is what gives the update a free audit
trail, a free progress surface and free recovery.

What differs is what one task *does* to one resource, and that is dispatched on the
frozen plan's per-resource ``disposition``:

* ``UPDATE`` → precondition-checked update, then activate if the destination declares
  ``post_update_activate``;
* ``ADD`` → the existing create path, unchanged;
* ``UNCHANGED`` / ``REMOVED_FROM_TEMPLATE`` / ``keep_mine`` → recorded and skipped, with
  no destination call at all.

Three rules here are load-bearing rather than incidental:

**A precondition failure is not a transient**. If the recorded revision or ETag no
longer matches, the tenant changed the resource between the preview and now, so the plan
is stale — retrying would apply a diff computed against a base that no longer describes
the resource, silently overwriting the edit that arrived during the run. The row is
recorded ``conflict`` and the answer is to re-preview.

**The precondition is checked even where the destination will not check it.** Only
prompts enforce one (``If-Unmodified-Since-Version``); pipelines, schemas and agents read
no such header. For those, this module pre-flights an ``observe()`` and compares the
plan's recorded value itself. That check is read-then-write and therefore **not atomic** —
an edit landing in the window between the read and the write is lost — and saying so is
the difference between a known bounded race and an unexamined one.

**An irreversible update snapshots first**. Agents have no version axis, so
``PATCH`` destroys the prior state. The fields the update will touch are copied onto the
job before the call, bounded to those fields rather than the whole resource, because "we
changed your agent and cannot undo it" is not an acceptable outcome of clicking a chip.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain.body_render import ChecksumMismatchError
from domain.errors import ArtifactIntegrityError
from domain.import_job import ImportJob
from domain.import_state import UpdateStatus
from domain.reconcile import (
    leaf_paths,
    normalize_document,
    set_leaves,
    tenant_layout,
    unwrap_envelope,
)
from domain.rollback import destination_revision, destination_updated_at
from domain.update_plan import Choice, Disposition
from infra.destinations import (
    DESTINATION_SPECS,
    Actor,
    DestinationClient,
    OutcomeKind,
    carry_identities,
)

logger = Logger(child=True)

__all__ = [
    "update_plan_doc",
    "update_resource",
    "update_row",
]

#: Dispositions that make no destination call, and the status each records.
_SETTLED_WITHOUT_A_CALL: dict[str, str] = {
    Disposition.UNCHANGED.value: UpdateStatus.UNCHANGED.value,
    Disposition.REMOVED_FROM_TEMPLATE.value: UpdateStatus.ORPHANED.value,
    Disposition.REFUSED.value: UpdateStatus.REFUSED.value,
    Disposition.CONFLICT.value: UpdateStatus.CONFLICT.value,
}


def update_plan_doc(job: ImportJob) -> dict[str, Any]:
    """The frozen update plan, or an empty document on a non-update job."""
    update = job.run_parameters.update
    return dict((update.plan if update else {}) or {})


def update_row(job: ImportJob, resource_logical_id: str) -> dict[str, Any] | None:
    """One resource's row from the frozen update plan.

    Read from the plan, never re-derived. The plan is the contract the user approved,
    and re-deriving a disposition at execution time could act on a diff nobody
    ever saw — which matters more here than for an import, because the thing being acted
    on already exists and the tenant already depends on it.
    """
    for row in update_plan_doc(job).get("resources") or ():
        if str(row.get("resource_logical_id", "")) == resource_logical_id:
            return dict(row)
    return None


def _choice(job: ImportJob, resource_logical_id: str) -> str:
    update = job.run_parameters.update
    return str((update.choices if update else {}).get(resource_logical_id, "")) if update else ""


def _precondition_holds(
    *,
    plan_row: dict[str, Any],
    observed: dict[str, Any] | None,
    spec: Any,
) -> tuple[bool, str]:
    """Whether the resource still matches what the plan recorded about it.

    Returns ``(holds, reason)``. ``holds`` is ``True`` when the resource is unchanged
    **or** when there was nothing to compare — the second case is deliberate rather than
    lax: a destination that publishes neither a revision counter nor an ``updatedAt``
    gives this no signal, and blocking every such update would refuse work on the basis
    of a check that cannot exist. The bound on that permissiveness is the destination's
    own preconditions, where it has them, and the fact that the *diff* was computed
    field-by-field against what the resource actually contained.

    The revision counter is preferred over the timestamp wherever both exist, for the
    reason ``DestinationSpec.revision_field`` records: ``updatedAt`` moves for writes
    that are *ours* — the pipelines service finishes deploying ~31s after the import's
    state machine has already finished — while a revision counter only moves when a
    tenant changes the configuration.
    """
    recorded = dict(plan_row.get("precondition") or {})
    if not recorded or observed is None:
        return True, ""

    field = str(recorded.get("revision_field") or (spec.revision_field or ""))
    expected_revision = recorded.get("revision")
    if field and expected_revision is not None:
        current = destination_revision(observed, field)
        if current is not None and current != expected_revision:
            return False, (
                f"{field} is now {current}, not the {expected_revision} this plan was "
                "made against — the resource changed in this tenant since the preview"
            )
        # A readable, matching counter is the strongest answer available; the timestamp
        # is not consulted, precisely because it moves for our own writes.
        if current is not None:
            return True, ""

    expected_stamp = str(recorded.get("expected_updated_at") or "")
    if expected_stamp:
        current_stamp = destination_updated_at(observed)
        if current_stamp and current_stamp != expected_stamp:
            return False, (
                f"the resource was last changed at {current_stamp}, not the "
                f"{expected_stamp} this plan was made against"
            )
    return True, ""


def _snapshot_touched_fields(
    *, observed: dict[str, Any] | None, plan_row: dict[str, Any]
) -> dict[str, Any]:
    """Copy the pre-update values of exactly the fields this update will change.

    Bounded to the touched fields rather than the whole resource, because this is tenant
    content being stored in a job record and the smallest sufficient copy is the only
    defensible amount. It exists for the one destination with no version axis: an agent
    ``PATCH`` leaves nothing to revert to, and without this the honest answer to "undo
    that" would be that there is none.
    """
    if observed is None:
        return {}
    leaves = leaf_paths(normalize_document(unwrap_envelope(observed)))
    return {
        change["path"]: leaves.get(change["path"])
        for change in plan_row.get("template_changes") or ()
        if change.get("path") in leaves
    }


def update_resource(
    *,
    repo: Any,
    job: ImportJob,
    resource_logical_id: str,
    destinations: DestinationClient,
    actor: Actor,
    render_body: Any,
) -> dict[str, Any]:
    """Apply one resource's disposition, recording the outcome per resource.

    **What is guaranteed:** every destination outcome and every per-resource fault — a
    stale precondition, an unrenderable body, a refusal, a failed activation — is
    *recorded* on the row and returned, never raised. One resource's problem never fails
    the job or its siblings.

    **What deliberately propagates:** a failure to write the job record itself
    (``JobStateConflictError``, a DynamoDB fault from ``set_resource_state``). Wrapping
    those would be worse than letting them out — the function would return an outcome
    that was never persisted, and the job would finalize over rows that do not say what
    the run actually did. Those are the state machine's to retry, which is why the task
    is idempotent per resource.

    ``render_body`` is injected rather than imported so this module carries no dependency
    on the catalog or the artifact store — the same seam the create path uses, handed in.
    """
    plan_row = update_row(job, resource_logical_id)
    if plan_row is None:
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.REFUSED.value,
            code="TEMPLATE-023",
            message="this resource is not part of the approved update plan",
        )

    disposition = str(plan_row.get("disposition", ""))
    choice = _choice(job, resource_logical_id)

    # A user who chose to stay on their own version. Checked before the disposition,
    # because `keep_mine` is an answer to a CONFLICT and must not fall through to the
    # conflict branch and be reported as unresolved.
    if choice == Choice.KEEP_MINE.value:
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.SKIPPED_KEPT_MINE.value,
            note="kept this tenant's version; the template version was not applied",
        )

    # **A conflict the user resolved is work to do, not a conflict.** Without this the
    # settled map below claims it and the row is recorded `conflict` — so `take_theirs`
    # and `merge` would be accepted at the route, validated against the plan, audited,
    # and then silently do nothing. That is worse than refusing them, because the job
    # reports the resource as still conflicted while the user has been told their
    # decision was taken.
    resolved_conflict = disposition == Disposition.CONFLICT.value and choice in {
        Choice.TAKE_THEIRS.value,
        Choice.MERGE.value,
    }

    if disposition in _SETTLED_WITHOUT_A_CALL and not resolved_conflict:
        status = _SETTLED_WITHOUT_A_CALL[disposition]
        reason = str(plan_row.get("reason", ""))
        # `conflict` and `refused` are the two that genuinely did not do the work the
        # user approved, so those carry a code. `unchanged` and `orphaned` are correct
        # outcomes and carry a note.
        failed = status in {UpdateStatus.CONFLICT.value, UpdateStatus.REFUSED.value}
        return _record(
            repo,
            job,
            resource_logical_id,
            status,
            code="TEMPLATE-023" if failed else "",
            message=reason if failed else "",
            note="" if failed else reason,
        )

    if disposition != Disposition.UPDATE.value and not resolved_conflict:
        # ADD is handled by the ordinary create path, which the caller runs instead of
        # this function. Reaching here with anything else means the plan carries a
        # disposition this executor does not implement, and guessing at it is exactly
        # what fail-closed exists to prevent.
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.REFUSED.value,
            code="TEMPLATE-023",
            message=f"no update action is defined for disposition {disposition!r}",
        )

    destination = str(plan_row.get("destination", ""))
    runtime_id = str(plan_row.get("runtime_resource_id") or "")
    variant = plan_row.get("variant")
    spec = DESTINATION_SPECS.get(destination)
    if spec is None or not spec.updatable or not runtime_id:
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.REFUSED.value,
            code="TEMPLATE-023",
            message=f"{destination} cannot be updated, or the resource has no id",
        )
    route_variant = variant if spec.requires_variant else None

    # Pre-flight read. Two jobs at once: verifying the plan is not stale where the
    # destination will not verify it for us, and capturing the snapshot an irreversible
    # update needs. One read serves both — asking twice would leave a window between
    # the check and the copy.
    observed = destinations.observe(
        destination=destination,
        runtime_resource_id=runtime_id,
        actor=actor,
        variant=route_variant,
    )
    if observed is None:
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.REFUSED.value,
            code="TEMPLATE-023",
            message=(
                f"{destination} did not return the resource, so the update could not be "
                "verified as safe to apply"
            ),
        )

    holds, why = _precondition_holds(
        plan_row=plan_row,
        # Compared against the record the plan's value was *taken from*. For a
        # destination that guards a different record than it serves (prompts guard the
        # draft), comparing the frozen draft timestamp against the item's would refuse
        # every update: the two are separate records and never equal.
        observed=destinations.read_precondition_source(
            destination=destination,
            runtime_resource_id=runtime_id,
            actor=actor,
            variant=route_variant,
        )
        or observed,
        spec=spec,
    )
    if not holds:
        logger.warning(
            "Refusing a stale update",
            extra={"resource": resource_logical_id, "reason": why, "job_id": job.job_id},
        )
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.CONFLICT.value,
            code="TEMPLATE-023",
            message=f"{why}. Preview the update again — retrying would discard that change",
        )

    # Tracked so the success note can say whether this update is undoable. An
    # irreversible destination whose snapshot did not store is a resource with no way
    # back, and the one moment that is worth saying is on the row that changed it.
    revert_note = ""
    if not bool(plan_row.get("reversible", False)):
        snapshot = _snapshot_touched_fields(observed=observed, plan_row=plan_row)
        if snapshot:
            stored = repo.record_pre_update_snapshot(
                tenant_id=job.tenant_id,
                job_id=job.job_id,
                resource_logical_id=resource_logical_id,
                snapshot=snapshot,
            )
            if not stored:
                revert_note = (
                    "; the previous values could not be recorded, so this change cannot be reverted"
                )
        else:
            revert_note = (
                "; no previous values were available to record, so this change cannot be reverted"
            )

    try:
        full_body = render_body(job, plan_row)
        rendered = spec.update_body(full_body)
    except ChecksumMismatchError as exc:
        # The artifact store and the catalog row disagree about what this release
        # contains. Mapped explicitly, ahead of the generic handler, because
        # `ChecksumMismatchError` carries no `error_code` — so it fell through and was
        # stamped `TEMPLATE-017`, which means "a destination looked at your payload and
        # refused it". Nothing was sent anywhere and no author edit helps; the remedy is
        # an operator's. The create path has always distinguished these two, and an
        # update reporting the opposite of the truth about where the fault lies is worse
        # than reporting nothing.
        logger.error(
            "A published artifact does not match its release checksum",
            extra={"resource": resource_logical_id, "job_id": job.job_id},
        )
        failure = ArtifactIntegrityError(str(exc))
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.FAILED.value,
            code=failure.error_code,
            message=str(failure),
        )
    except Exception as exc:  # noqa: BLE001 — one resource, never the job
        logger.exception("Could not build the update body", extra={"resource": resource_logical_id})
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.FAILED.value,
            code=getattr(exc, "error_code", "TEMPLATE-017"),
            message=str(exc),
        )

    # Carry the ids the destination already minted for items the template names only by
    # name. Without this a schema's additive change reads as *every field replaced* and
    # publishes a MAJOR — which is over-cautious rather than destructive, but it means
    # consumers pinned to the old major never receive the addition, so the update
    # delivers nothing to the pipeline that reads the schema.
    body = carry_identities(
        rendered,
        spec,
        destinations.read_identities(
            destination=destination,
            runtime_resource_id=runtime_id,
            actor=actor,
            variant=route_variant,
        ),
    )

    # Layout is the tenant's, under every choice (``domain.reconcile.is_layout_path``).
    # The body is the full target, so without this every update — a plain one included
    # — would put each node back at the template's coordinates and undo whatever the
    # tenant arranged. Read from `observed`, fetched just above, so a node moved after
    # the preview keeps its newest position. A node only the template has keeps the
    # template's position (`set_leaves` skips paths the body does not contain).
    layout = tenant_layout(observed)
    body = set_leaves(body, layout)
    full_body = set_leaves(full_body, layout)

    # `merge`: apply the author's non-conflicting changes and **keep the tenant's value
    # on every field the two collided over**. The body is the full target, so
    # merging is writing `theirs` back onto exactly the conflicting paths — which is why
    # the conflicts travel on the frozen plan carrying all three values.
    #
    # `take_theirs` needs no rewrite: the target IS their version, and discarding the
    # tenant's edit is what the user chose. It is spelled out rather than left implicit
    # because "no branch needed" and "we forgot the branch" look identical in code, and
    # the difference here is a destroyed tenant edit.
    if choice == Choice.MERGE.value:
        kept = {
            str(conflict.get("path")): conflict.get("theirs")
            for conflict in plan_row.get("conflicts") or ()
            if conflict.get("path")
        }
        body = set_leaves(body, kept)
        # The SAME decision has to reach the metadata hop's document, and applying it to
        # `body` alone does not get there. `spec.update_body` narrows `body` to
        # `update_body_fields` — for schemas, `fields`/`relationship`/`keyPolicy`/
        # `granularityPolicy` — so a conflict on `description` or `presentation.*` is a
        # path `body` does not contain, and `set_leaves` (correctly) skips it. Those keys
        # survive only on `full_body`, which is what the hop below sends.
        #
        # Without this the merge contract inverts for exactly the fields the hop owns: the
        # author chose "keep the tenant's value on every collided field" and
        # the hop would push the TEMPLATE's value over it. Before the hop existed the
        # metadata half was dropped entirely, so no tenant edit could be lost this way —
        # the hop is what made this reachable, and this is what keeps it honest.
        full_body = set_leaves(full_body, kept)

    outcome = destinations.update(
        destination=destination,
        runtime_resource_id=runtime_id,
        body=body,
        actor=actor,
        job_id=job.job_id,
        resource_logical_id=resource_logical_id,
        variant=route_variant,
        precondition=_precondition_header_value(plan_row),
    )

    if outcome.kind == OutcomeKind.PRECONDITION_FAILED.value:
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.CONFLICT.value,
            code=outcome.code or "TEMPLATE-023",
            message=(
                f"{outcome.message}. Preview the update again — retrying would apply a "
                "change computed against an older version of this resource"
            ),
        )
    if outcome.kind == OutcomeKind.GONE.value:
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.REFUSED.value,
            code=outcome.code or "TEMPLATE-023",
            message=outcome.message or "the resource is no longer in this tenant",
        )
    if not outcome.updated:
        return _record(
            repo,
            job,
            resource_logical_id,
            UpdateStatus.FAILED.value,
            code=outcome.code or "TEMPLATE-017",
            message=outcome.message or f"{destination} did not apply the update",
        )

    # The update landed. Anything after this point must not report the resource as
    # un-updated: a failed activation is a *separate* fact (the frozen-plan rule for creation
    # applies unchanged — the resource exists, it is simply not live), so it records the
    # activation failure without unwinding the update.
    #
    # The METADATA hop sits here, and the position is load-bearing in both directions.
    #
    # It is AFTER the version update because a block's mutable attributes
    # (`description`, `presentation`) have NO version axis — a PATCH overwrites them in
    # place. This destination is classified `reversible` because it version-bumps, and
    # `_snapshot_touched_fields` only records a pre-update copy for destinations that are
    # NOT reversible, so nothing captures the old attribute values. Running the hop first
    # therefore meant a failed version update left presentation already rewritten with no
    # recorded way back — a partial update of an "undoable" resource. Ordering it after
    # the update's failure arms means the attributes are only touched once the version
    # half has actually landed.
    #
    # It is BEFORE activation so the publish that activation performs emits
    # `BlockVersionPublished` carrying the NEW presentation rather than the old one.
    #
    # A failure here is reported like the activation failure below rather than as
    # "not updated": the version DID land, so unwinding that claim would be false.
    metadata_error = ""
    metadata_outcome = destinations.update_metadata(
        destination=destination,
        runtime_resource_id=runtime_id,
        body=full_body,
        actor=actor,
        job_id=job.job_id,
        resource_logical_id=resource_logical_id,
        variant=route_variant,
    )
    if not metadata_outcome.updated:
        metadata_error = (
            metadata_outcome.message or f"{destination} did not apply the metadata update"
        )
        logger.warning(
            "Metadata update did not apply; the version landed without it",
            extra={
                "resource": resource_logical_id,
                "destination": destination,
                "code": metadata_outcome.code,
            },
        )

    activated = True
    activation_error = ""
    if spec.post_update_activate:
        activation = destinations.activate_after_update(
            destination=destination,
            runtime_resource_id=runtime_id,
            actor=actor,
            job_id=job.job_id,
            resource_logical_id=resource_logical_id,
            variant=route_variant,
            # A destination that publishes the template's version (prompts) is
            # given the release version it is being updated to; the rest name what
            # their update minted.
            minted_version=(
                str(plan_row.get("to_version") or "")
                if spec.activate_version_source == "template"
                else outcome.minted_version
            ),
        )
        activated = activation.kind == OutcomeKind.ACTIVATED.value
        if not activated:
            activation_error = (
                activation.message or f"{destination} did not make the updated version live"
            )

    # Both post-update failures are reported, and neither retracts the update. A metadata
    # failure is joined rather than dropped: the version landed and is live, but the
    # block's labels/presentation are NOT what the template says, and a row recorded as a
    # clean success would hide a half-applied update behind a green tick.
    post_update_error = "; ".join(part for part in (activation_error, metadata_error) if part)

    result = _record(
        repo,
        job,
        resource_logical_id,
        UpdateStatus.UPDATED.value,
        code="TEMPLATE-017" if post_update_error else "",
        message=post_update_error,
        # The irreversibility warning survives an activation failure. It used to be
        # dropped exactly then — the one moment it matters most, because the resource has
        # been changed, is not live, and now also has no recorded way back.
        note=revert_note.lstrip("; ")
        if post_update_error
        else f"updated to {plan_row.get('to_version', '')}{revert_note}",
        activated=activated,
    )
    result["minted_version"] = outcome.minted_version
    return result


def _precondition_header_value(plan_row: dict[str, Any]) -> str | None:
    """The value to send in the destination's precondition header, if it reads one."""
    recorded = dict(plan_row.get("precondition") or {})
    if not recorded.get("header"):
        return None
    stamp = recorded.get("expected_updated_at")
    return str(stamp) if stamp else None


def _record(
    repo: Any,
    job: ImportJob,
    resource_logical_id: str,
    status: str,
    *,
    code: str = "",
    message: str = "",
    note: str = "",
    activated: bool | None = None,
) -> dict[str, Any]:
    """Write one row's update outcome. The **only** writer of this axis.

    ``message`` is a *failure* explanation and always travels with an error code;
    ``note`` is an explanation of a **successful** outcome ("the target version changes
    nothing here") and travels with no code at all.

    The distinction is not cosmetic. Recording a note under ``TEMPLATE-017`` — which is
    what an earlier version of this function did, because it derived the code from the
    presence of a message — labels an `unchanged` row with a destination-refusal code.
    For example, three resources that correctly did nothing were
    each stamped ``TEMPLATE-017 the target version changes nothing here``, which reads to
    every surface, log filter and support conversation as three failures.
    """
    kwargs: dict[str, Any] = {
        "tenant_id": job.tenant_id,
        "job_id": job.job_id,
        "resource_logical_id": resource_logical_id,
        "update_status": status,
    }
    if activated is not None:
        kwargs["activated"] = activated
    if code or message:
        kwargs["error_code"] = code or "TEMPLATE-017"
        kwargs["error_message"] = message or code
    else:
        # No failure. Any error left by an earlier attempt is a caption on a resource
        # that no longer has that problem, so it goes.
        kwargs["clear_error"] = True
    if note:
        # Persisted, not merely logged. The note is the *entire* explanation for a row
        # that correctly did nothing, and a surface showing `unchanged` with no reason
        # leaves a user to guess whether the update worked or quietly skipped them.
        kwargs["note"] = note
    repo.set_resource_state(**kwargs)
    logger.info(
        "Recorded an update outcome",
        extra={
            "resource": resource_logical_id,
            "update_status": status,
            "code": code,
            "note": note,
        },
    )
    return {"resource_logical_id": resource_logical_id, "update_status": status}
