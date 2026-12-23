"""Installation routes — list, inspect, upgrade, uninstall.

An **installation** is one tenant's standing installation of one catalog entry
(:class:`~domain.installations.Installation`). It is the address of every operation that
changes resources the tenant already runs:

    GET    /templates/installations
    GET    /templates/installations/<plane>/<entry_id>
    POST   /templates/installations/<plane>/<entry_id>/upgrade/preview
    POST   /templates/installations/<plane>/<entry_id>/upgrade
    DELETE /templates/installations/<plane>/<entry_id>
    GET    /templates/installed-resources/<kind>/<resource_ref>
    POST   /templates/imports/<job_id>/conflicts       (answer a parked upgrade)

Upgrade and uninstall are jobs on the same import machine, so they inherit its
concurrency cap, single-flight lock, audit trail and recovery. They replace the
job-addressed ``/imports/<job_id>/update*`` routes: an upgrade no longer depends on which
job created a shared resource, or on that job still existing.

**Who may uninstall.** Anyone with ``templates:import`` — it is the inverse of an
install, and it can only delete a resource no other installation uses and the tenant has
not modified. An installation made by the deploy installer (hydration) additionally needs
``templates:admin``, the same rule retry and rollback of a hydration job follow.

"""

from __future__ import annotations

from typing import Annotated, Any, Literal

import deps
import rbac
from aws_lambda_powertools import Logger
from domain.errors import (
    ActionUnavailableError,
    InstallBlockedError,
    ParkExpiredError,
    TemplateNotFoundError,
)
from domain.import_job import RunParameters, UpdateParameters
from domain.import_state import (
    ActiveAction,
    JobAction,
    JobKind,
    JobState,
    UpdateStatus,
    update_terminal_state_for,
)
from domain.installations import Installation, InstallationState
from domain.update_plan import Choice, Disposition, UpdatePlan
from handler import app, tracer
from infra import sfn_callback
from infra.installation_planner import assert_models_installable
from pydantic import Field, StringConstraints
from routes.imports import (
    _actor,
    _job_response,
    _require_action,
    _require_job,
    start_installation_job,
)

from models import PRESERVE_OPAQUE_KEYS
from shared_utilities import json_response, parse_request_body
from shared_utilities.id_utils import new_sortable_id
from shared_utilities.models import BaseRequest

logger = Logger(child=True)

_PRESERVE = PRESERVE_OPAQUE_KEYS


#: A variable name. Author-chosen and matched **verbatim**, so the bound is
#: length only — the publish-time pattern is the rule, and restating it here would be a
#: second copy of it that could disagree.
_VARIABLE_KEY = Annotated[str, StringConstraints(min_length=1, max_length=200)]

#: A release that added more than this many variables is not an update anyone should be
#: filling in through a form, and the cap keeps the request bounded before the expensive
#: reconcile runs.
_MAX_UPDATE_VARIABLES = 100


class PreviewUpdateRequest(BaseRequest):
    """``POST .../upgrade/preview`` body.

    ``to_version`` is optional and, when omitted, resolves to the newest version this
    tenant may see — the same computation the update-available chip uses, so the nudge and the action
    cannot disagree about which version "newest" is.

    ``min_length`` matters because ``None`` and ``""`` mean different things here:
    ``None`` is "resolve newest for me", ``""`` is a client that meant to send a version
    and sent nothing. Without the constraint the empty string reaches the planner and is
    looked up as a literal version, failing somewhere less legible than the boundary.
    """

    to_version: str | None = Field(default=None, min_length=1)
    #: Values for variables the TARGET release declares and the originating import does
    #: not carry. See :class:`SubmitUpdateRequest` for why only those are accepted.
    variables: dict[_VARIABLE_KEY, Any] = Field(
        default_factory=dict, max_length=_MAX_UPDATE_VARIABLES
    )


#: The per-resource decisions a client may send. Closed at the boundary rather than only
#: checked against the plan later, so an unknown verb is rejected as a malformed request
#: instead of surfacing as ``ActionUnavailableError`` — different status, different
#: remedy. The plan check still runs: it answers whether *this* resource may take *this*
#: choice, which is a question about availability, not about spelling.
ChoiceLiteral = Literal["keep_mine", "take_theirs", "merge"]

#: A resource logical id. Authors choose these, and publish lints their stability
#: (``domain.logical_id_stability``), so the bound here is length only — a pattern would
#: encode a naming rule this service does not own.
_CHOICE_KEY = Annotated[str, StringConstraints(min_length=1, max_length=200)]

#: An update of a hundred resources is the documented ceiling; a ``choices`` map larger
#: than that cannot correspond to a real plan, and validating it against one would mean
#: doing the expensive reconcile first.
_MAX_CHOICES = 100


class SubmitUpdateRequest(BaseRequest):
    """``POST .../upgrade`` body.

    ``to_version`` is **required** here even though the preview may omit it. A submit
    that re-resolved "newest" would act on a release published between the preview and
    the click, which is the one thing the frozen import plan exists to prevent — and here
    the thing being acted on is a resource the tenant already depends on.
    """

    to_version: str = Field(min_length=1)
    #: Per-resource decisions for anything the preview reported as conflicted.
    choices: dict[_CHOICE_KEY, ChoiceLiteral] = Field(default_factory=dict, max_length=_MAX_CHOICES)
    #: Values for variables the TARGET release declares and the originating import does
    #: not carry.
    #:
    #: Restricted to those, and enforced: a value for a variable the source already
    #: supplied is refused by name. Changing one is a different operation with a
    #: different blast radius — the resource would be rewritten with an input the user
    #: never reviewed a diff for — and the update flow's whole premise is that the
    #: author's change is what is being approved.
    #:
    #: A release IS entitled to add a variable, though, and before this there was no
    #: channel for one: the target could not be rendered, the row was ``REFUSED``, and
    #: refusals take no answer.
    variables: dict[_VARIABLE_KEY, Any] = Field(
        default_factory=dict, max_length=_MAX_UPDATE_VARIABLES
    )


class ResolveConflictsRequest(BaseRequest):
    """``POST .../conflicts`` body — decisions for a parked update."""

    choices: dict[_CHOICE_KEY, ChoiceLiteral] = Field(default_factory=dict, max_length=_MAX_CHOICES)


def _assert_choices_valid(plan: UpdatePlan, choices: dict[str, str]) -> None:
    """Every choice must name a conflicted resource and be one it may take.

    Validated against the **plan**, not against a static list, because what a resource
    may take depends on it: ``take_theirs`` needs the destination to be reversible and
    ``merge`` needs the drift to have been fully observable. Accepting a
    choice the plan does not offer would perform exactly the destruction the
    availability rules exist to prevent — a ``take_theirs`` on an agent discards a
    tenant edit with nothing to restore it from.
    """
    by_id = {row.resource_logical_id: row for row in plan.resources}
    for logical_id, choice in (choices or {}).items():
        row = by_id.get(logical_id)
        if row is None:
            raise ActionUnavailableError(f"{logical_id!r} is not part of this update")
        if row.disposition != Disposition.CONFLICT.value:
            raise ActionUnavailableError(
                f"{logical_id!r} has no conflict to resolve (it is {row.disposition})"
            )
        if choice not in row.available_choices:
            raise ActionUnavailableError(
                f"{choice!r} is not available for {logical_id!r} "
                f"(available: {list(row.available_choices) or 'none'})"
            )


def _undecided(plan: UpdatePlan, choices: dict[str, str]) -> list[str]:
    """Conflicted resources with no decision yet.

    These do **not** block a submit. They park the job: the run reaches
    ``awaiting_conflict_resolution``, the user answers on the job, and it carries on from
    where it stopped.

    Blocking the submit on them instead — which is what this route did — made the park
    unreachable, because the worker only parks when the frozen plan carries a conflict
    with no choice and the gate guaranteed it never could. Two mechanisms for one problem,
    of which only the stricter could ever fire. It also meant a user facing twelve
    conflicts had to answer all twelve before anything started, and lost the preview if
    they left.
    """
    return sorted(logical_id for logical_id in plan.conflicted if logical_id not in (choices or {}))


def _undecided(plan: UpdatePlan, choices: dict[str, str]) -> list[str]:
    """Conflicted resources with no decision yet.

    These do **not** block a submit. They park the job: the run reaches
    ``awaiting_conflict_resolution``, the user answers on the job, and it carries on from
    where it stopped.

    Blocking the submit on them instead — which is what this route did — made the park
    unreachable, because the worker only parks when the frozen plan carries a conflict
    with no choice and the gate guaranteed it never could. Two mechanisms for one problem,
    of which only the stricter could ever fire. It also meant a user facing twelve
    conflicts had to answer all twelve before anything started, and lost the preview if
    they left.
    """
    return sorted(logical_id for logical_id in plan.conflicted if logical_id not in (choices or {}))


def _require_installation(ctx: Any, plane: str, entry_id: str) -> Installation:
    installation = deps.installations_repo().get_installation(ctx.tenant_id, plane, entry_id)
    if installation is None:
        raise TemplateNotFoundError(f"{plane} {entry_id} is not installed in this tenant")
    return installation


def _require_permitted(ctx: Any, installation: Installation, verb: str) -> None:
    """An installation made by the deploy installer needs ``templates:admin``."""
    if installation.system_installed and not ctx.has_permission("templates:admin"):
        raise rbac.TemplatePermissionError(
            f"to {verb} an installation made by the deploy installer requires templates:admin"
        )


def _require_operable(ctx: Any, installation: Installation, verb: str) -> None:
    """Refuse a second operation on an installation while one is running."""
    _require_permitted(ctx, installation, verb)
    busy = {InstallationState.UPGRADING.value, InstallationState.UNINSTALLING.value}
    if installation.state in busy and installation.last_job_id:
        job = deps.imports_repo().get_job(ctx.tenant_id, installation.last_job_id)
        if job is not None and not job.settled:
            raise ActionUnavailableError(
                f"{installation.key} is already being changed by job {job.job_id}; wait for "
                "it to finish"
            )


def _mark_operating(ctx: Any, installation: Installation, state: str, job_id: str) -> None:
    """Record that ``job_id`` is now operating on the installation. Never raises.

    Written only **after** the job exists and has started: a submit refused earlier
    (a lease, the concurrency cap) must leave the installation as it was. Conditional on
    the revision read at submit, so it loses — correctly — to a fast job's own finalize,
    which writes the authoritative state.
    """
    try:
        deps.installations_repo().put_installation(
            ctx.tenant_id,
            installation.model_copy(update={"state": state, "last_job_id": job_id}),
        )
    except Exception:  # noqa: BLE001 — the job is the authority; this is a status hint
        logger.info("Installation state not marked; the job's finalize will set it")


def _assert_executable(planned: Any) -> None:
    if planned.blockers:
        raise InstallBlockedError(
            f"{planned.installation_key} cannot be {planned.intent.value}d: "
            + "; ".join(
                f"{b.get('resource_ref') or b.get('logical_id')}: "
                f"{(b.get('blocker') or {}).get('message', '')}"
                for b in planned.blockers
            ),
            blockers=planned.blockers,
        )
    assert_models_installable(planned, verb=f"{planned.intent.value}d")


@app.get("/templates/installations")
@tracer.capture_method
def list_installations():
    """Every entry this tenant has installed."""
    ctx = rbac.require_permission("templates:read")
    items = sorted(deps.installations_repo().list_installations(ctx.tenant_id), key=lambda i: i.key)
    return json_response({"items": [i.to_api_response() for i in items]}, preserve_keys=_PRESERVE)


@app.get("/templates/installations/<plane>/<entry_id>")
@tracer.capture_method
def get_installation(plane: str, entry_id: str):
    """One installation, with the shared records of every resource it consumes."""
    ctx = rbac.require_permission("templates:read")
    installation = _require_installation(ctx, plane, entry_id)
    records = deps.installations_repo().get_resources(
        ctx.tenant_id, installation.resources.values()
    )
    body = installation.to_api_response()
    body["installed_resources"] = [records[key].to_api_response() for key in sorted(records)]
    return json_response(body, preserve_keys=_PRESERVE)


@app.get("/templates/installed-resources/<kind>/<resource_ref>")
@tracer.capture_method
def get_installed_resource(kind: str, resource_ref: str):
    """One shared resource: its version, state and every installation that uses it."""
    ctx = rbac.require_permission("templates:read")
    from domain.sharing import resource_key  # noqa: PLC0415

    try:
        key = resource_key(kind, resource_ref)
    except ValueError as exc:
        raise TemplateNotFoundError(str(exc)) from None
    record = deps.installations_repo().get_resource(ctx.tenant_id, key)
    if record is None:
        raise TemplateNotFoundError(f"{kind} {resource_ref} is not installed in this tenant")
    return json_response(record.to_api_response(), preserve_keys=_PRESERVE)


@app.post("/templates/installations/<plane>/<entry_id>/upgrade/preview")
@tracer.capture_method
def preview_upgrade(plane: str, entry_id: str):
    """Reconcile the installation against a newer release. Persists nothing."""
    ctx = rbac.require_permission("templates:import")
    installation = _require_installation(ctx, plane, entry_id)
    _require_permitted(ctx, installation, "upgrade")
    body = parse_request_body(app, PreviewUpdateRequest)
    planned = deps.installation_planner().plan_upgrade(
        tenant_id=ctx.tenant_id,
        actor=_actor(ctx),
        installation=installation,
        to_version=body.to_version,
        supplied_variables=dict(body.variables or {}),
    )
    assert planned.update_plan is not None
    rbac.audit(
        "upgrade_previewed",
        ctx,
        installation=installation.key,
        to_version=planned.update_plan.to_version,
        executable=planned.executable,
    )
    return json_response(
        {
            **planned.update_plan.to_api_response(),
            "installation": planned.to_api_response(),
            "preview": True,
        },
        preserve_keys=_PRESERVE,
    )


@app.post("/templates/installations/<plane>/<entry_id>/upgrade")
@tracer.capture_method
def submit_upgrade(plane: str, entry_id: str):
    """Create and start an upgrade job for an installation.

    The plan is recomputed here and frozen onto the job, never taken from the request.
    Blockers refuse (``TEMPLATE-033``); conflicts with tenant edits park the job until
    answered through ``POST /templates/imports/<job_id>/conflicts``.
    """
    ctx = rbac.require_permission("templates:import")
    installation = _require_installation(ctx, plane, entry_id)
    _require_operable(ctx, installation, "upgrade")
    body = parse_request_body(app, SubmitUpdateRequest)
    supplied = dict(body.variables or {})

    job_id = new_sortable_id()
    planned = deps.installation_planner().plan_upgrade(
        tenant_id=ctx.tenant_id,
        actor=_actor(ctx),
        installation=installation,
        to_version=body.to_version,
        supplied_variables=supplied,
        job_id=job_id,
    )
    plan = planned.update_plan
    assert plan is not None
    # Before the blockers: a variable with no value is a question the user can answer,
    # and every resource that references it refuses — reporting that refusal alone would
    # send them looking for a fault in the release.
    if planned.missing_variables:
        raise ActionUnavailableError(
            f"{plan.to_version} adds "
            + ", ".join(repr(name) for name in planned.missing_variables)
            + ", which this installation did not supply. Send a value for each with "
            "this request."
        )
    _assert_executable(planned)
    _assert_choices_valid(plan, body.choices)
    if plan.is_noop_given(body.choices):
        raise ActionUnavailableError(
            f"upgrading {installation.key} to {plan.to_version} would change nothing"
        )

    run_parameters = RunParameters(
        entry=planned.entry.to_api_response(),
        variables={**installation.variables, **supplied},
        bindings=dict(installation.bindings),
        plan=planned.plan_doc,
        actor_permissions=list(ctx.permissions or []),
        update=UpdateParameters(
            source_job_id=installation.last_job_id,
            from_version=installation.version,
            to_version=plan.to_version,
            choices=dict(body.choices or {}),
            plan=plan.to_api_response(),
        ),
    )
    job = start_installation_job(
        ctx=ctx,
        planned=planned,
        job_id=job_id,
        kind=JobKind.UPDATE.value,
        run_parameters=run_parameters,
        resource_states=_initial_update_states(plan, body.choices),
        active_action=ActiveAction.UPDATE.value,
    )
    _mark_operating(ctx, installation, InstallationState.UPGRADING.value, job_id)
    rbac.audit(
        "upgrade_submitted",
        ctx,
        job_id=job.job_id,
        installation=installation.key,
        from_version=installation.version,
        to_version=plan.to_version,
        choices=dict(body.choices or {}),
        irreversible=list(plan.irreversible),
        will_park_on=_undecided(plan, body.choices),
    )
    return json_response(
        _job_response(job, location=True), status_code=202, preserve_keys=_PRESERVE
    )


@app.delete("/templates/installations/<plane>/<entry_id>")
@tracer.capture_method
def uninstall(plane: str, entry_id: str):
    """Uninstall an entry: release every resource it consumes.

    A resource another installation still uses keeps running. One this installation was
    the last consumer of is removed — unless it was modified in this tenant since it was
    installed, in which case it is kept and becomes the tenant's own.
    """
    ctx = rbac.require_permission("templates:import")
    installation = _require_installation(ctx, plane, entry_id)
    _require_operable(ctx, installation, "uninstall")

    planned = deps.installation_planner().plan_uninstall(
        tenant_id=ctx.tenant_id, installation=installation
    )
    plan = planned.update_plan
    assert plan is not None
    job_id = new_sortable_id()
    run_parameters = RunParameters(
        entry=planned.entry.to_api_response(),
        variables=dict(installation.variables),
        bindings=dict(installation.bindings),
        plan=planned.plan_doc,
        actor_permissions=list(ctx.permissions or []),
        update=UpdateParameters(
            source_job_id=installation.last_job_id,
            from_version=installation.version,
            to_version=installation.version,
            plan=plan.to_api_response(),
        ),
    )
    job = start_installation_job(
        ctx=ctx,
        planned=planned,
        job_id=job_id,
        kind=JobKind.UNINSTALL.value,
        run_parameters=run_parameters,
        resource_states=_initial_update_states(plan, {}),
        active_action=ActiveAction.UNINSTALL.value,
    )
    _mark_operating(ctx, installation, InstallationState.UNINSTALLING.value, job_id)
    rbac.audit(
        "uninstall_submitted",
        ctx,
        job_id=job.job_id,
        installation=installation.key,
        releases=[row.resource_logical_id for row in plan.resources],
    )
    return json_response(
        _job_response(job, location=True), status_code=202, preserve_keys=_PRESERVE
    )


@app.post("/templates/imports/<job_id>/conflicts")
@tracer.capture_method
def resolve_conflicts(job_id: str):
    """Answer a parked update's conflicts and resume it.

    The same callback-token mechanics as ``POST .../bindings``, because it is the same
    contract: a parked job waits for a person, and the person's answer is what resumes
    it. A deploy-time caller has no person, which is why hydration never enters this
    path and keeps the system-installer supersede instead — **that asymmetry is deliberate**, and
    unifying the two paths would reintroduce exactly the destruction of tenant
    customization the no-overwrite rule forbids.
    """
    ctx = rbac.require_permission("templates:import")
    job = _require_job(ctx, job_id)
    if str(job.kind) != JobKind.UPDATE.value:
        raise ActionUnavailableError(f"job {job_id} is not an update and has no conflicts")
    _require_action(job, JobAction.RESOLVE_CONFLICTS.value)
    body = parse_request_body(app, ResolveConflictsRequest)

    frozen = _plan_from_job(job)
    # Merged with what the submit already carried, not substituted for it. A user may
    # answer some conflicts up front and the rest here, and `set_update_choices` writes
    # the attribute whole — so passing only this request's answers would silently discard
    # the earlier ones and re-park the job on conflicts the user had already decided.
    existing = dict(job.run_parameters.update.choices if job.run_parameters.update else {})
    merged = {**existing, **dict(body.choices or {})}
    # Validated as a whole against the frozen plan. Re-checking an answer that was already
    # accepted costs nothing and catches the one case that matters: a plan whose
    # availability the executor has since narrowed.
    _assert_choices_valid(frozen, merged)

    undecided = _undecided(frozen, merged)
    if undecided:
        raise ActionUnavailableError(
            "still undecided: "
            + ", ".join(repr(name) for name in undecided)
            + ". Every conflicted resource needs a decision before the update resumes, "
            "because the run would otherwise stop and ask again."
        )

    repo = deps.imports_repo()
    resumed = repo.set_update_choices(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        choices=merged,
        # The version the merge was computed against. Without it two callers answering the
        # same park both read the same existing choices and the second write silently drops
        # the first's answer — the parked-state condition cannot see that, because both are
        # parked the whole time.
        expected_version=job.version,
    )
    # The token is read BEFORE the transition and resumed AFTER, exactly as the bindings
    # route does it: transitioning first and then discovering a dead token would leave a
    # job in `in_progress` with nothing running.
    token = resumed.task_token
    resumed = repo.transition(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        from_state=JobState.AWAITING_CONFLICT_RESOLUTION.value,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=resumed.version,
        active_action=ActiveAction.UPDATE.value,
    )
    try:
        sfn_callback.resume_waiting_task(
            task_token=token or "",
            job_id=job_id,
            payload={"choices": merged},
        )
    except ParkExpiredError:
        # Put the job where its contents say it is, rather than leaving it `in_progress`
        # with no execution behind it. Same handling as the bindings route: the caller
        # gets TEMPLATE-026, which says the park is over — a different remedy from "try
        # another action".
        repo.transition(
            tenant_id=ctx.tenant_id,
            job_id=job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=update_terminal_state_for(resumed.resource_states),
            expected_version=resumed.version,
        )
        raise

    rbac.audit("update_conflicts_resolved", ctx, job_id=job_id, choices=merged)
    return json_response(_job_response(resumed), status_code=202, preserve_keys=_PRESERVE)


def _plan_from_job(job: Any) -> UpdatePlan:
    """Rehydrate the frozen update plan from the job record.

    Read back rather than recomputed. The plan is the contract the user approved, and a
    conflict resolution arriving hours later must be judged against *that* document —
    recomputing would validate the answer against a diff the person never saw.
    """
    from domain.import_plan import EntryRef  # noqa: PLC0415 — avoids a cycle at import
    from domain.update_plan import UpdateResourcePlan  # noqa: PLC0415

    doc = dict((job.run_parameters.update.plan if job.run_parameters.update else {}) or {})
    entry = dict(doc.get("from_entry") or {})
    rows = []
    for row in doc.get("resources") or ():
        rows.append(
            UpdateResourcePlan(
                resource_logical_id=str(row.get("resource_logical_id", "")),
                kind=str(row.get("kind", "")),
                destination=str(row.get("destination", "")),
                disposition=str(row.get("disposition", "")),
                display_name=str(row.get("display_name", "")),
                runtime_resource_id=row.get("runtime_resource_id"),
                variant=row.get("variant"),
                from_version=str(row.get("from_version", "")),
                to_version=str(row.get("to_version", "")),
                source_resource_id=str(row.get("source_resource_id", "")),
                update_verb=str(row.get("update_verb", "none")),
                reversible=bool(row.get("reversible", False)),
                # Field-by-field rather than ``FieldChange(**change)``. A plan frozen
                # before a field was added to either dataclass is still a valid contract
                # a user approved, and splatting it would raise ``TypeError`` on the one
                # route whose job is to let them finish answering it.
                template_changes=tuple(
                    _field_change(change) for change in row.get("template_changes") or ()
                ),
                tenant_drift=tuple(
                    _field_change(change) for change in row.get("tenant_drift") or ()
                ),
                conflicts=tuple(
                    _field_conflict(conflict) for conflict in row.get("conflicts") or ()
                ),
                unobservable=tuple(row.get("unobservable") or ()),
                converged=tuple(row.get("converged") or ()),
                precondition=dict(row.get("precondition") or {}),
                reason=str(row.get("reason", "")),
                level=int(row.get("level", 0) or 0),
                depends_on=tuple(row.get("depends_on") or ()),
            )
        )
    return UpdatePlan(
        from_entry=EntryRef(
            plane=str(entry.get("plane", "")),
            entry_id=str(entry.get("entry_id", "")),
            version=str(entry.get("version", "")),
            owner_tenant_id=entry.get("owner_tenant_id"),
        ),
        to_version=str(doc.get("to_version", "")),
        source_job_id=str(doc.get("source_job_id", "")),
        resources=tuple(rows),
        levels=tuple(tuple(level) for level in doc.get("levels") or ()),
        warnings=tuple(doc.get("warnings") or ()),
    )


def _field_change(row: Any) -> Any:
    """One ``FieldChange`` from a frozen plan row, tolerant of shape drift.

    Unknown keys are dropped and missing ones default. A frozen plan is an approved
    contract that may outlive the code that wrote it, and the conflict-resolution route
    is the one place a user comes back to *finish* answering it — failing there because
    the dataclass gained a field would strand the job with no way forward.
    """
    from domain.reconcile import FieldChange  # noqa: PLC0415 — avoids a cycle at import

    data = dict(row or {})
    return FieldChange(
        path=str(data.get("path", "")),
        before=data.get("before"),
        after=data.get("after"),
        kind=str(data.get("kind", "changed")),
    )


def _field_conflict(row: Any) -> Any:
    """One ``FieldConflict`` from a frozen plan row. See :func:`_field_change`.

    ``theirs`` is read back verbatim because ``merge`` writes it into the tenant's
    resource at execution time — this is a restore path, not a display path.
    """
    from domain.reconcile import FieldConflict  # noqa: PLC0415

    data = dict(row or {})
    return FieldConflict(
        path=str(data.get("path", "")),
        base=data.get("base"),
        theirs=data.get("theirs"),
        target=data.get("target"),
    )


def _initial_update_states(plan: UpdatePlan, choices: dict[str, str]) -> dict[str, dict[str, Any]]:
    """The per-resource rows an update job starts with.

    Every row carries the full shape from the first write — both the creation axis and
    the update axis — for the same reason the import job does: a field added later
    means a migration on live jobs, and a record whose shape depends on when it was
    created is a read path with two branches forever.

    Non-acting dispositions are recorded **terminal at creation** rather than left
    ``pending``. They are already decided: nothing will be sent for an ``UNCHANGED``,
    or a ``keep_mine``, so marking them pending would have the job
    report outstanding work that no task will ever pick up.
    """
    # A release (``removed_from_template``) is work: this installation's consumer row
    # is removed and, as the last consumer, the resource may be deleted. An ``adopt``
    # attaches the installation. Neither is settled until a task does it.
    settled = {
        Disposition.UNCHANGED.value: UpdateStatus.UNCHANGED.value,
    }
    states: dict[str, dict[str, Any]] = {}
    for row in plan.resources:
        if choices.get(row.resource_logical_id) == Choice.KEEP_MINE.value:
            status = UpdateStatus.SKIPPED_KEPT_MINE.value
        else:
            status = settled.get(row.disposition, UpdateStatus.PENDING.value)
        states[row.resource_logical_id] = {
            "create_status": "pending",
            "rollback_status": "none",
            "update_status": status,
            "runtime_resource_id": row.runtime_resource_id,
            "possibly_created": False,
            "activated": False,
            "error_code": None,
            "error_message": None,
        }
    return states
