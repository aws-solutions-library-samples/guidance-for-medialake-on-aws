"""Import routes — the job-based import engine's HTTP surface.

The dry run:

    POST /templates/packages/<package_id>/releases/<version>/preview
    POST /templates/resources/<resource_id>/releases/<version>/preview
    POST /templates/<template_id>/versions/<version>/preview

Submit, bindings, cancel, retry, rollback, the imports list and job detail arrive
later on this module, against the same plan and the same envelope.

**A preview persists nothing and issues no job id.** It runs the same pure planner
the state machine's plan state will call (``domain.import_plan.build_plan``) over
the same loaded records (``infra.plan_loader``), and returns the result through the
same envelope builder the job detail read will use
(``domain.import_state.job_envelope``). Three shared seams rather than one is
deliberate: sharing only the planner would still let the route and the task load
different records, and sharing only the loader would still let them shape two
different documents.

**Not-found parity.** An entry this tenant may not see answers exactly as a
nonexistent one does — ``TEMPLATE-001``, 404, no hint that it exists. An
entry the tenant *can* see but cannot import *here* is a different answer: the
plan is returned with the blocking gate named, because "your region is wrong" is
actionable and withholding it would be a lie about existence rather than a
protection.

"""

from __future__ import annotations

import base64
import json
from typing import Any, Literal

import deps
import rbac
from aws_lambda_powertools import Logger
from domain.availability import (
    entry_state_for_release,
    evaluate,
    resolve_importability,
)
from domain.bindings import (
    IntegrationCandidate,
    candidate_from_wire,
    resolve_requirements,
    stamp_scope_gaps,
    unresolved_required_refs,
)
from domain.errors import (
    ActionUnavailableError,
    EnvironmentGateError,
    ImportDisabledError,
    InstallBlockedError,
    InvalidManifestError,
    JobNotFoundError,
    ParkExpiredError,
    PartialImportError,
    PlatformVersionError,
    TemplateNotFoundError,
    UnresolvedBindingError,
    UnresolvedVariableError,
)
from domain.import_job import RunParameters, UpdateParameters
from domain.import_plan import ImportPlan, initial_resource_states
from domain.import_state import (
    ActiveAction,
    CreateStatus,
    JobAction,
    JobKind,
    JobState,
    available_actions,
    job_envelope,
    reactivate_candidates,
    resource_counts,
    retry_candidates,
    rollback_candidates,
    terminal_state_for,
)
from domain.security_scan import scan_for_secrets
from handler import app, tracer
from infra import orchestrator, sfn_callback
from infra.destinations import Actor, DestinationClient
from infra.environment import request_env
from infra.imports_repository import MAX_CONCURRENT_IMPORTS_PER_TENANT
from infra.installation_effects import release_leases, take_leases
from infra.installation_planner import assert_models_installable
from infra.plan_loader import (
    PLANE_INTERNAL_TEMPLATE,
    PLANE_PACKAGE,
    PLANE_RESOURCE,
    LoadedPlanSource,
    load_plan_source,
)
from pydantic import Field

from models import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, PRESERVE_OPAQUE_KEYS
from shared_utilities import json_response, paginated_response, parse_request_body
from shared_utilities.exceptions import ValidationError
from shared_utilities.id_utils import new_sortable_id
from shared_utilities.models import BaseRequest
from shared_utilities.request_context import RequestContext

logger = Logger(child=True)

#: Variable *names* need no protection here because the envelope carries them as
#: values (``{"name": "slack_channel_id_2"}``), never as keys — the mapper is not
#: injective over user-authored keys, so a name used as a key cannot round-trip.
#: The authoring version read shares this set for the same reason.
_PRESERVE = PRESERVE_OPAQUE_KEYS


class PreviewImportRequest(BaseRequest):
    """Optional preview body. Everything is optional — a preview needs no input.

    ``variables`` is keyed verbatim by variable name: Pydantic aliases
    field *names*, so a ``dict`` field's keys pass through untouched, which is what
    lets a user re-preview with values filled in and see the missing set shrink.
    """

    variables: dict[str, Any] = Field(default_factory=dict)
    #: Binding answers, keyed by ``"{logical_node_ref}::{ref}"`` (bindings resolve per
    #: requirement *per node*). Accepted on a preview so a user filling bindings in can
    #: re-preview and watch the unresolved set shrink, exactly as with variables.
    bindings: dict[str, Any] = Field(default_factory=dict)


class SubmitImportRequest(BaseRequest):
    """``POST .../import`` body. Variables keyed verbatim by name."""

    variables: dict[str, Any] = Field(default_factory=dict)
    #: Binding answers keyed by ``"{logical_node_ref}::{ref}"``. Supplying them at
    #: submission is the path that avoids a park entirely; supplying them later through
    #: ``POST .../bindings`` resumes a parked job.
    bindings: dict[str, Any] = Field(default_factory=dict)
    #: Optional subset of the entry's resources. Accepted so a partial-package
    #: request can be **refused with the right error** (``TEMPLATE-016``)
    #: instead of being silently widened into a whole-package import — which is what
    #: ignoring an unknown field would do, and it is the worse outcome: the user asked
    #: for two resources and got nine.
    resources: list[str] = Field(default_factory=list)
    #: Decisions for shared resources this install upgrades whose reconcile found a
    #: conflict with an edit made in this tenant (``keep_mine``/``take_theirs``/``merge``).
    choices: dict[str, Literal["keep_mine", "take_theirs", "merge"]] = Field(
        default_factory=dict, max_length=100
    )


def _resolve_importable(
    ctx: RequestContext, *, plane: str, entry_id: str, version: str
) -> tuple[LoadedPlanSource, dict]:
    """Load an entry and settle whether this tenant may import it.

    Shared by preview and submit so the two cannot disagree about what is visible.
    Returns the loaded records and the eligibility block; raises ``TEMPLATE-001``
    when the entry is not visible, in exactly the shape a nonexistent entry gets.
    """
    loaded = load_plan_source(
        deps.repo(),
        plane=plane,
        entry_id=entry_id,
        version=version,
        tenant_id=ctx.tenant_id,
    )

    # Visibility through the availability specification rather than a local predicate. The
    # ``import`` verb is the right one: it admits ``hidden`` (importable by
    # direct reference, absent from browse), so evaluating ``browse`` here would
    # 404 an entry the product says is importable.
    decision = evaluate(
        "import",
        entry_state_for_release(loaded.root, loaded.release),
        request_env(ctx.tenant_id),
    )
    if not decision.visible:
        # Same shape and code as a nonexistent entry. Deliberately no detail: the
        # gate name would confirm the entry exists.
        logger.info(
            "Import refused as not-found by the availability specification",
            extra={
                "plane": plane,
                "entry_id": entry_id,
                "version": version,
                "gate": decision.gate,
                "tenant_id": ctx.tenant_id,
            },
        )
        raise TemplateNotFoundError(f"{plane} {entry_id} not found")

    # Compose the gate evaluation with the entry's governed importability.
    # Whether it is *visible* was settled above and is a different question with a
    # different non-disclosure rule; this is whether it may be imported here.
    governed = resolve_importability(
        decision, getattr(loaded.release, "importability_state", "importable")
    )
    return loaded, {
        "importable": governed.clean,
        "proceeds": governed.proceeds,
        "outcome": governed.resolution,
        "gate": governed.gate,
        "reason": governed.reason,
    }


#: Which error a blocked import raises. Kept as a table rather than a chain of ifs so
#: a new gate cannot land without a decision about what the user is told — the two
#: remedies (update the platform / change the deployment) are genuinely different, and
#: a client that cannot tell them apart cannot tell the user what to do.
_GATE_ERRORS: dict[str, type] = {
    "importability_state": ImportDisabledError,
    "min_platform_version": PlatformVersionError,
    "region": EnvironmentGateError,
    "required_capabilities": EnvironmentGateError,
    "required_integrations": EnvironmentGateError,
}


def _assert_eligible(eligibility: dict, *, plane: str, entry_id: str, version: str) -> None:
    """Refuse a blocked import, naming the gate in actionable terms.

    A ``warning_only`` resolution deliberately does **not** raise: it proceeds and the
    gap is recorded on the job. That is the whole reason the state exists.
    """
    if eligibility.get("proceeds", True):
        return

    gate = str(eligibility.get("gate") or "")
    reason = str(eligibility.get("reason") or "")
    error_class = _GATE_ERRORS.get(gate, EnvironmentGateError)
    logger.info(
        "Import refused by an environment gate",
        extra={"plane": plane, "entry_id": entry_id, "version": version, "gate": gate},
    )
    raise error_class(
        f"cannot import {plane} {entry_id}@{version}: {reason or gate or 'not eligible'}"
    )


def _assert_secret_free(variables: dict[str, Any]) -> None:
    """Refuse variable values that look like credentials.

    Variables are never credentials: they are persisted verbatim in
    ``run_parameters`` and shown on the job record for audit, so a token accepted
    here becomes a durable secret in a place nobody treats as a secret store. The
    bindings path is the only credential path.
    """
    findings = sorted(
        {
            finding
            for value in variables.values()
            if isinstance(value, str)
            for finding in scan_for_secrets(value)
        }
    )
    if findings:
        # The offending value is deliberately not echoed — an error message is a
        # log line, and logging the secret is the thing being prevented.
        raise InvalidManifestError(
            "variable values must not contain credentials; detected: "
            + ", ".join(findings)
            + ". Use an integration binding instead."
        )


def _assert_whole_entry(
    loaded: LoadedPlanSource, *, requested: list[str], plane: str, entry_id: str
) -> None:
    """Refuse a partial-package request (``TEMPLATE-016``).

    A package is whole-package-or-nothing: its resources are resolved against each
    other's exact versions and wired by its own dependency edges, so a subset is not
    a smaller version of the package — it is a different, unvalidated thing. A
    resource that is meant to be usable alone is *also published standalone* and is
    importable through its own route, which is the sanctioned escape hatch.

    The policy is read from the release rather than assumed, so a package that ever
    declares a different mode is honoured instead of overridden.
    """
    if not requested:
        return

    planned = {r.resource_logical_id for r in loaded.source.resources}
    unknown = sorted(set(requested) - planned)
    if unknown:
        # Naming something that is not in the entry at all is a different mistake,
        # and reporting it as a policy refusal would send the caller to fix the
        # wrong thing.
        raise TemplateNotFoundError(f"{plane} {entry_id} does not contain: {', '.join(unknown)}")

    mode = str(getattr(loaded.release, "import_policy_mode", "whole-package-only"))
    if set(requested) == planned:
        # Explicitly naming every resource is the whole entry, not a subset.
        return
    if mode == "whole-package-only":
        raise PartialImportError(
            f"{plane} {entry_id} declares {mode}; import the whole entry or import a "
            "standalone resource through its own route"
        )


def _actor(ctx: RequestContext) -> Actor:
    return Actor.for_user(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id or "service-principal",
        permissions=ctx.permissions or (),
    )


def _preview(*, plane: str, entry_id: str, version: str) -> dict:
    """Plan one entry against what the tenant already runs. Writes nothing.

    The envelope is the job-shaped document a submitted job starts as, plus the
    ``installation`` block: per resource whether it will be **created**, **adopted**
    from another installed entry, **upgraded** within every consumer's range, or
    **blocked** — with the blocker and the release that would clear it.
    """
    ctx = rbac.require_permission("templates:import")
    body = parse_request_body(app, PreviewImportRequest)

    loaded, eligibility = _resolve_importable(ctx, plane=plane, entry_id=entry_id, version=version)
    planned = deps.installation_planner().plan_install(
        tenant_id=ctx.tenant_id,
        actor=_actor(ctx),
        loaded=loaded,
        variables=body.variables,
        bindings=body.bindings,
    )
    plan = planned.plan
    assert plan is not None

    plan_doc = planned.plan_doc
    envelope = job_envelope(
        plan=plan_doc,
        resource_states=initial_resource_states(plan),
        state=JobState.PENDING.value,
        job_id=None,
        eligibility=eligibility,
        binding_requirements=[
            row.to_api_response()
            for row in resolve_requirements(
                plan_doc.get("bindings") or (),
                body.bindings,
                candidates=_integration_candidates(ctx, plan_doc),
            )
        ],
    )
    envelope["preview"] = True
    envelope["installation"] = planned.to_api_response()

    return json_response(envelope, preserve_keys=_PRESERVE)


def _integration_candidates(
    ctx: RequestContext, plan_doc: dict[str, Any]
) -> list[IntegrationCandidate] | None:
    """The tenant's integrations, for binding auto-matching — or ``None`` if unavailable.

    Read through the signed cross-domain seam as the requesting user, so the candidate list is the one
    that user is entitled to see, enforced by the Integrations domain rather than by a
    filter here.

    **Skipped entirely when the entry declares no bindings**, which is most of the
    catalog: a cross-service round trip to answer a question nobody asked would put the
    Integrations service on the latency path of every preview.

    ``None`` on failure, never ``[]``. An empty list means "you have no integrations,
    create one"; a failed read reported as empty would tell a user to create a duplicate
    of something they already own.
    """
    if not (plan_doc.get("bindings") or ()):
        return None
    actor = Actor.for_user(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id or "service-principal",
        permissions=ctx.permissions or (),
    )
    try:
        rows = DestinationClient().list_integrations(actor=actor)
    except Exception:  # noqa: BLE001 — matching is a convenience, previewing is not
        logger.warning("Integration read failed; requirements are presented unmatched")
        return None
    if rows is None:
        return None
    candidates = [candidate_from_wire(row) for row in rows]
    return [candidate for candidate in candidates if candidate is not None]


def _submit(*, plane: str, entry_id: str, version: str) -> dict:
    """Create the durable job for one entry. The API is the sole creator.

    Refused before any job exists when the installation plan has a blocker
    (``TEMPLATE-033``), when a shared resource it must create or upgrade is leased by
    another job (``TEMPLATE-034``), or when an upgrade of a shared resource conflicts
    with a tenant edit and no decision was sent.
    """
    ctx = rbac.require_permission("templates:import")
    body = parse_request_body(app, SubmitImportRequest)
    _assert_secret_free(body.variables)

    loaded, eligibility = _resolve_importable(ctx, plane=plane, entry_id=entry_id, version=version)
    _assert_eligible(eligibility, plane=plane, entry_id=entry_id, version=version)
    _assert_whole_entry(loaded, requested=body.resources, plane=plane, entry_id=entry_id)

    job_id = new_sortable_id()
    planned = deps.installation_planner().plan_install(
        tenant_id=ctx.tenant_id,
        actor=_actor(ctx),
        loaded=loaded,
        variables=body.variables,
        bindings=body.bindings,
        job_id=job_id,
    )
    plan = planned.plan
    assert plan is not None
    _assert_installable(planned, body.choices)
    plan_doc = planned.plan_doc
    bindings = stamp_scope_gaps(
        plan_doc.get("bindings") or (),
        body.bindings,
        _integration_candidates(ctx, plan_doc),
    )

    job = start_installation_job(
        ctx=ctx,
        planned=planned,
        job_id=job_id,
        kind=JobKind.IMPORT.value,
        run_parameters=_run_parameters(
            plan, body.variables, ctx, bindings, plan_doc=plan_doc
        ).model_copy(update={"update": _upgrade_parameters(planned, body.choices)}),
        resource_states=initial_resource_states(plan),
        warnings=_submission_warnings(eligibility, plan),
    )

    rbac.audit(
        "import_submitted",
        ctx,
        job_id=job.job_id,
        plane=plane,
        entry_id=entry_id,
        version=version,
        would_park=plan.would_park,
        adopted=[r.logical_id for r in planned.resolution.resources if r.action.value == "adopt"],
        upgraded=[
            r.logical_id for r in planned.resolution.resources if r.action.value == "upgrade"
        ],
    )

    return json_response(
        _job_response(job, eligibility=eligibility, location=True),
        status_code=202,
        preserve_keys=_PRESERVE,
    )


def _assert_installable(planned: Any, choices: dict[str, str] | None) -> None:
    """Refuse a plan that cannot run as it stands, naming every reason."""
    blockers = planned.blockers
    if blockers:
        raise InstallBlockedError(
            f"{planned.installation_key} cannot be installed: "
            + "; ".join(
                f"{b.get('resource_ref') or b.get('logical_id')}: "
                f"{(b.get('blocker') or {}).get('message', '')}"
                for b in blockers
            ),
            blockers=blockers,
        )
    assert_models_installable(planned, verb="installed")
    undecided = sorted(lid for lid in planned.conflicted if lid not in (choices or {}))
    if undecided:
        raise ActionUnavailableError(
            "upgrading the shared "
            + ", ".join(repr(n) for n in undecided)
            + " would overwrite changes made in this tenant; send a decision for each "
            "(keep_mine, take_theirs or merge) with the install"
        )


def _upgrade_parameters(planned: Any, choices: dict[str, str] | None) -> UpdateParameters | None:
    """The reconcile rows an install carries for shared resources it upgrades."""
    if planned.update_plan is None:
        return None
    return UpdateParameters(
        source_job_id=planned.update_plan.source_job_id,
        from_version=planned.update_plan.from_entry.version,
        to_version=planned.update_plan.to_version,
        choices=dict(choices or {}),
        plan=planned.update_plan.to_api_response(),
    )


def start_installation_job(
    *,
    ctx: Any,
    planned: Any,
    job_id: str,
    kind: str,
    run_parameters: RunParameters,
    resource_states: dict[str, dict[str, Any]],
    warnings: list[str] | None = None,
    system_actor: bool = False,
    active_action: str | None = None,
    performed_by: str | None = None,
) -> Any:
    """Lease, create and start one installation job. Shared by every submit route.

    The leases are taken under the job's id **before** the job exists, so a refused
    lease (``TEMPLATE-034``) leaves nothing behind; a job that cannot be created gives
    its leases straight back.
    """
    installations = deps.installations_repo()
    update_doc = run_parameters.update.plan if run_parameters.update else None
    taken = take_leases(
        installations,
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        plan_doc=run_parameters.plan,
        update_plan_doc=update_doc,
    )
    repo = deps.imports_repo()
    try:
        kwargs: dict[str, Any] = {
            "tenant_id": ctx.tenant_id,
            "run_parameters": run_parameters,
            "resource_states": resource_states,
            "performed_by": performed_by or ctx.user_id or "service-principal",
            "warnings": list(warnings or []) + list(planned.warnings),
            "kind": kind,
            "job_id": job_id,
            "system_actor": system_actor,
        }
        if active_action is not None:
            kwargs["active_action"] = active_action
        job = repo.create_job(**kwargs)
    except Exception:
        for key in taken:
            installations.release_lease(ctx.tenant_id, resource_key=key, job_id=job_id)
        raise

    execution_arn = orchestrator.start_import(tenant_id=ctx.tenant_id, job_id=job.job_id)
    if execution_arn:
        job = repo.attach_execution(
            tenant_id=ctx.tenant_id, job_id=job.job_id, execution_arn=execution_arn
        )
    return job


def _run_parameters(
    plan: ImportPlan,
    variables: dict[str, Any],
    ctx: RequestContext,
    bindings: dict[str, Any] | None = None,
    *,
    plan_doc: dict[str, Any] | None = None,
) -> RunParameters:
    """Freeze what this job was asked to do. Written once, never rewritten.

    The **plan** is part of it, not a separate mutable field: the frozen-plan rule requires the plan
    to be computed once and re-read by every task, and a task that re-planned could
    pick a different creation order than the one the user was shown.
    """
    return RunParameters(
        entry=plan.entry.to_api_response(),
        variables=dict(variables),
        #: Binding answers keyed by ``"{logical_node_ref}::{ref}"``. Supplied at
        #: submission, or later through ``POST .../bindings`` — which is the *only*
        #: write to `run_parameters` after creation, and it is scoped to this one
        #: attribute.
        bindings=dict(bindings or {}),
        plan=plan_doc if plan_doc is not None else plan.to_api_response(),
        # Frozen at submission so the destination seam can re-authorize as this
        # actor. The service identity is the ceiling, so a caller-supplied list
        # cannot widen what the job can do.
        actor_permissions=list(ctx.permissions or []),
    )


def _submission_warnings(eligibility: dict, plan: ImportPlan) -> list[str]:
    """Everything the job should carry forward about how it was allowed to start.

    Two sources, both worth keeping: an environment gap the entry's ``warning_only``
    policy waved through, and any conflict the planner found in the content itself
    (a variable declared twice with different types, say). Both are facts about *this
    run* that the job record is the only durable home for.
    """
    warnings: list[str] = []
    if eligibility.get("outcome") == "warning_only":
        gate = eligibility.get("gate") or "environment"
        warnings.append(f"{gate}: {eligibility.get('reason') or 'requirement not verified'}")
    warnings.extend(plan.warnings)
    return warnings


def _job_response(
    job,
    *,
    eligibility: dict | None = None,
    location: bool = False,
    candidates: list[IntegrationCandidate] | None = None,
) -> dict:
    """Render a job through the one envelope builder.

    The persisted operational fields are *added* to the envelope rather than
    rebuilt into a second shape, which is what keeps the preview, the running job
    and the rollback confirmation on one renderer.
    """
    envelope = job_envelope(
        plan=job.run_parameters.plan,
        resource_states=job.resource_states,
        state=job.state,
        job_id=job.job_id,
        eligibility=eligibility,
        settled=job.settled,
        model_states=job.model_states,
        # The server decides what is actionable. The client renders this list
        # and holds no eligibility logic of its own.
        available_actions=available_actions(
            state=job.state,
            resource_states=job.resource_states,
            active_action=job.active_action,
            in_flight_tasks=job.in_flight_tasks,
            # An update offers a strict subset — no rollback, no reactivate. Passed
            # rather than inferred so the import predicates never run over an update's
            # rows and answer from an axis they do not understand.
            kind=job.kind,
        ),
        # The frozen plan's requirements folded together with the answers supplied so
        # far. A parked job names each unresolved requirement **against its node** from
        # here: "Slack" is not an actionable answer when four nodes want Slack.
        binding_requirements=[
            row.to_api_response()
            for row in resolve_requirements(
                (job.run_parameters.plan or {}).get("bindings") or (),
                job.run_parameters.bindings,
                candidates=candidates,
            )
        ],
    )
    envelope["in_flight_tasks"] = job.in_flight_tasks
    envelope["active_action"] = job.active_action
    envelope["version"] = job.version
    envelope["created_at"] = job.created_at
    envelope["updated_at"] = job.updated_at
    envelope["performed_by"] = job.performed_by
    envelope["warnings"] = list(job.warnings)
    envelope["kind"] = job.kind
    if job.run_parameters.update is not None:
        # The frozen update plan travels on the job read, because it is what the
        # conflict-resolution surface renders and what a reviewer reads afterwards to
        # see which decisions were taken. Same discipline as `plan`: the document the
        # user approved is the document that is shown.
        envelope["update"] = job.run_parameters.update.model_dump(mode="json")
    if location:
        envelope["location"] = f"/templates/imports/{job.job_id}"
    return envelope


@app.post("/templates/packages/<package_id>/releases/<version>/preview")
@tracer.capture_method
def preview_package_import(package_id: str, version: str):
    """Dry-run a whole-package import."""
    return _preview(plane=PLANE_PACKAGE, entry_id=package_id, version=version)


@app.post("/templates/resources/<resource_id>/releases/<version>/preview")
@tracer.capture_method
def preview_resource_import(resource_id: str, version: str):
    """Dry-run a single standalone-resource import."""
    return _preview(plane=PLANE_RESOURCE, entry_id=resource_id, version=version)


@app.post("/templates/<template_id>/versions/<version>/preview")
@tracer.capture_method
def preview_internal_template_import(template_id: str, version: str):
    """Dry-run an internal-template version import."""
    return _preview(plane=PLANE_INTERNAL_TEMPLATE, entry_id=template_id, version=version)


# ---------------------------------------------------------------------------
# Submit — the job becomes durable and addressable the moment this returns
# ---------------------------------------------------------------------------


@app.post("/templates/packages/<package_id>/releases/<version>/import")
@tracer.capture_method
def submit_package_import(package_id: str, version: str):
    """Submit a whole-package import and return its durable job."""
    return _submit(plane=PLANE_PACKAGE, entry_id=package_id, version=version)


@app.post("/templates/resources/<resource_id>/releases/<version>/import")
@tracer.capture_method
def submit_resource_import(resource_id: str, version: str):
    """Submit a single standalone-resource import."""
    return _submit(plane=PLANE_RESOURCE, entry_id=resource_id, version=version)


@app.post("/templates/<template_id>/versions/<version>/import")
@tracer.capture_method
def submit_internal_template_import(template_id: str, version: str):
    """Submit an internal-template version import.

    **This path replaced a synchronous shim.** It used to build a synthetic API
    Gateway event and invoke the pipelines-api Lambda directly, bypassing the shared
    authorizer — the pattern the signed cross-domain seam exists to remove. It now creates an ordinary job
    that runs through the ordinary state machine and the ordinary destination seam,
    so the response is `202` with a job id rather than a created pipeline.

    Deploy-time hydration calls this route and polls the job to completion, which is
    what keeps it working across the change. Later work finishes the
    job by replacing hydration's fabricated claims with a real system installer
    actor.
    """
    return _submit(plane=PLANE_INTERNAL_TEMPLATE, entry_id=template_id, version=version)


# ---------------------------------------------------------------------------
# Read — always from the job item, never from Step Functions
# ---------------------------------------------------------------------------


def _require_job(ctx: RequestContext, job_id: str):
    job = deps.imports_repo().get_job(ctx.tenant_id, job_id)
    if job is None:
        # A job in another tenant's partition is unreachable by key shape, so this is
        # not-found rather than forbidden — and says nothing about existence.
        raise JobNotFoundError(f"import job {job_id} not found")
    return job


def _require_action(job, action: str):
    """Refuse an action the server did not offer.

    The route re-derives the same ``available_actions`` the read returned rather than
    trusting the caller to have looked, because the client renders that list and a
    stale page is the normal case — a user who left a tab open on a job that has since
    settled must get a refusal, not a second execution.
    """
    offered = available_actions(
        state=job.state,
        resource_states=job.resource_states,
        active_action=job.active_action,
        in_flight_tasks=job.in_flight_tasks,
        kind=job.kind,
    )
    if action not in offered:
        raise ActionUnavailableError(
            f"{action!r} is not available on import job {job.job_id} "
            f"(state={job.state}, available={offered or 'none'})"
        )


@app.post("/templates/imports/<job_id>/cancel")
@tracer.capture_method
def cancel_import_job(job_id: str):
    """Stop an in-flight import.

    Cancel stops **scheduling**; a task already in flight completes. That is why the
    job transition happens first and ``StopExecution`` second, and why the transition
    is conditional on the item's ``version`` — the late resource-created write is then
    a safe CAS rather than a race, and it is *observable* because terminal is not
    settled.
    """
    ctx = rbac.require_permission("templates:import")
    job = _require_job(ctx, job_id)
    _require_action(job, JobAction.CANCEL.value)

    repo = deps.imports_repo()
    cancelled = repo.transition(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        from_state=job.state,
        to_state=JobState.CANCELLED.value,
        expected_version=job.version,
    )
    # After the record says cancelled, not before: a stop that succeeded against a
    # transition that failed would leave a running-looking job with a dead execution.
    if job.task_token:
        # A parked job is *waiting*, not running: stopping the execution would leave the
        # callback dangling until the machine's own timeout. Failing the task ends the
        # park immediately, and it is tolerant of an already-dead token because the
        # cancel is already written by this point.
        sfn_callback.fail_waiting_task(
            task_token=job.task_token, job_id=job_id, reason="cancelled_by_user"
        )
    if job.active_execution_arn:
        orchestrator.stop_execution(job.active_execution_arn, reason="cancelled_by_user")
    if job.state == JobState.AWAITING_BINDINGS.value:
        # A parked job has nothing in flight, and its run never reaches finalize,
        # which is where leases are normally given back. Without this its pending
        # leases (31 days) keep every other import that shares a resource refused
        # with TEMPLATE-033. A cancel of a running job leaves the release to
        # finalize, because a task already in flight may still land its resource.
        release_leases(deps.installations_repo(), cancelled)

    rbac.audit("import_cancelled", ctx, job_id=job_id, from_state=job.state)
    return json_response(_job_response(cancelled), preserve_keys=_PRESERVE)


class SubmitBindingsRequest(BaseRequest):
    """``POST .../bindings`` body — answers keyed by ``"{logical_node_ref}::{ref}"``."""

    bindings: dict[str, Any] = Field(default_factory=dict)


@app.post("/templates/imports/<job_id>/bindings")
@tracer.capture_method
def submit_bindings(job_id: str):
    """Answer a parked job's requirements and resume **the same execution**.

    The whole point is the absence of a second job. The plan, the variables and the
    creation order the user already agreed to are untouched; the answers are merged into
    the one attribute of ``run_parameters`` that is allowed to change after creation, the
    job transitions out of the park, and the *waiting execution* is handed back its
    callback — so the run continues from where it stopped rather than starting over.

    Ordering, and it is load-bearing in both directions:

    1. **Merge, then check.** The answers land on the record before anything is
       validated against them, so a submission that resolves *some* requirements is not
       lost when it fails to resolve all — the user picks up where they left off rather
       than re-entering everything.
    2. **Transition, then resume.** A resume that succeeded against a failed transition
       would restart creation on a job whose record still says parked. If the resume then
       turns out to be impossible — the park expired — the job is settled from what it
       created rather than left ``in_progress`` behind a dead execution.
    """
    ctx = rbac.require_permission("templates:import")
    body = parse_request_body(app, SubmitBindingsRequest)
    job = _require_job(ctx, job_id)
    if job.state != JobState.AWAITING_BINDINGS.value:
        raise ActionUnavailableError(
            f"import job {job_id} is not awaiting input (state={job.state}); "
            "bindings can only be submitted to a parked job"
        )
    # Captured before the transition, which clears it.
    task_token = job.task_token

    repo = deps.imports_repo()
    plan_doc = job.run_parameters.plan or {}
    plan_bindings = plan_doc.get("bindings") or ()
    candidates = _integration_candidates(ctx, plan_doc)
    merged = {
        **(job.run_parameters.bindings or {}),
        # The new answers are stamped with the gap they were accepted with; the ones
        # already on the record keep the gap they were accepted with, which may have been
        # measured against a different integration list. That is the point — each decision
        # is preserved as it was presented.
        **stamp_scope_gaps(plan_bindings, body.bindings, candidates),
    }
    job = repo.set_bindings(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        bindings=merged,
        expected_version=job.version,
    )

    still_open = unresolved_required_refs(resolve_requirements(plan_bindings, merged))
    if still_open:
        # Refused *after* the merge, so the accepted half is kept. The job stays parked,
        # which is the state that can still be answered.
        raise UnresolvedBindingError(
            "still unresolved: "
            + ", ".join(still_open)
            + ". Each requirement is named against the node that needs it."
        )

    resumed = repo.transition(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        from_state=JobState.AWAITING_BINDINGS.value,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=job.version,
        # The lock is claimed in the same conditional write, so a second submission a
        # moment later loses the CAS instead of resuming the execution twice.
        active_action=ActiveAction.IMPORT.value,
        clear_task_token=True,
    )

    try:
        sfn_callback.resume_waiting_task(task_token=task_token or "", job_id=job_id)
    except ParkExpiredError:
        # The execution is gone. Settle the job from what it created rather than leaving
        # it `in_progress` behind a callback nobody will answer, then tell the caller the
        # park is over — which is a different remedy from "try another action".
        repo.transition(
            tenant_id=ctx.tenant_id,
            job_id=job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=terminal_state_for(resumed.resource_states),
            expected_version=resumed.version,
        )
        raise

    rbac.audit(
        "import_bindings_submitted",
        ctx,
        job_id=job_id,
        # The *keys* answered, never the integration ids: an integration id is a
        # reference to a credential and the audit trail is not the place to accumulate
        # them.
        answered=sorted(body.bindings or {}),
    )
    return json_response(_job_response(resumed), status_code=202, preserve_keys=_PRESERVE)


@app.post("/templates/imports/<job_id>/retry")
@tracer.capture_method
def retry_import_job(job_id: str):
    """Retry a failed or partly-failed import as a **new execution** over the same record.

    Never ``RedriveExecution``: its 14-day window and resume-from-failure-point
    semantics do not fit a job retried later, and a bounded redrive window would put a
    silent expiry on recovery.

    Idempotency is carried by the seam's idempotency key derived from ``(job_id,
    resource_logical_id)``, which is byte-identical to the first attempt's by
    construction — so a destination that already created the resource returns the
    existing id rather than a second copy.
    """
    ctx = rbac.require_permission("templates:import")
    job = _require_job(ctx, job_id)
    if job.system_actor and not ctx.has_permission("templates:admin"):
        # Retry on a deploy-time hydration job requires admin, or an Editor
        # could re-drive the tenant's default pipelines.
        raise rbac.TemplatePermissionError("retrying a deploy-time import requires templates:admin")
    _require_action(job, JobAction.RETRY.value)

    # A retry may not re-park: planning would legitimately park on a job that
    # already has live resources, via an edge the state model does not have. Refuse at
    # submission with the unresolved requirement named, leaving job state untouched.
    plan_doc = job.run_parameters.plan or {}
    missing = list(plan_doc.get("missing_variables") or [])
    # Resolved against what the job actually holds, not against the frozen list. The
    # frozen `unresolved_bindings` was computed before anything was supplied, so reading
    # it here would refuse to retry the one job most likely to need it: a job that parked,
    # had its bindings answered, ran, and partly failed.
    unresolved = list(
        unresolved_required_refs(
            resolve_requirements(plan_doc.get("bindings") or (), job.run_parameters.bindings)
        )
    )
    if missing:
        raise UnresolvedVariableError(
            "cannot retry: no value for "
            + ", ".join(f"${{{name}}}" for name in missing)
            + ". Re-collecting input is a fresh import."
        )
    if unresolved:
        raise UnresolvedBindingError(
            "cannot retry: unresolved required binding(s) "
            + ", ".join(unresolved)
            + ". Re-collecting input is a fresh import."
        )

    # The job gave its shared-resource leases back when it settled. The rows it will
    # attempt again need them again, or a shared resource another job created in the
    # meantime would be created a second time (TEMPLATE-034 if it now is).
    # A resource held off for a model already exists, and its shared record is live:
    # the retry only turns it on, so it takes no lease.
    attempting = {
        lid
        for lid in retry_candidates(job.resource_states)
        if str((job.resource_states.get(lid) or {}).get("create_status"))
        != CreateStatus.CREATED_INACTIVE.value
    }
    take_leases(
        deps.installations_repo(),
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        plan_doc={
            "resources": [
                row
                for row in plan_doc.get("resources") or []
                if row.get("resource_logical_id") in attempting
            ]
        },
        update_plan_doc=job.run_parameters.update.plan if job.run_parameters.update else None,
    )

    repo = deps.imports_repo()
    running = repo.transition(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        from_state=job.state,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=job.version,
        # The lock is claimed in the same conditional write as the transition,
        # so a second retry submitted a moment later loses the CAS rather than starting
        # a concurrent execution.
        active_action=ActiveAction.RETRY.value,
    )

    execution_arn = orchestrator.start_import(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        # The retry reuses the job id, so the execution name must carry the attempt
        # or Step Functions rejects it as a duplicate of the FIRST execution and the
        # job wedges in `in_progress` with the retry lock held. `running.version` is
        # the post-transition version, which advances on every write.
        attempt=running.version,
    )
    if execution_arn:
        running = repo.attach_execution(
            tenant_id=ctx.tenant_id, job_id=job_id, execution_arn=execution_arn
        )
    else:
        # A start that fails here is NOT the same as one on the submit path: there the
        # job is still `pending` and the user can submit again, whereas this record is
        # already `in_progress` and holds the retry lock, so nothing — not even another
        # retry — can move it. Put it back where it was so the action stays available.
        running = repo.transition(
            tenant_id=ctx.tenant_id,
            job_id=job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=job.state,
            expected_version=running.version,
            active_action=None,
        )
        logger.error(
            "Retry could not start an execution; the job was returned to its prior state",
            extra={"job_id": job_id, "state": job.state},
        )

    rbac.audit(
        "import_retried",
        ctx,
        job_id=job_id,
        from_state=job.state,
        attempting=list(retry_candidates(job.resource_states)),
    )
    return json_response(_job_response(running), status_code=202, preserve_keys=_PRESERVE)


@app.post("/templates/imports/<job_id>/reactivate")
@tracer.capture_method
def reactivate_import_job(job_id: str):
    """Re-attempt activation of resources this job created but could not make live.

    The recovery path for ``created_inactive``. A refused activation leaves a real
    resource on the record that is not usable, with the reason recorded — and the reason
    is usually something the user can fix (grant the integration a scope, unblock the
    destination). Before this route the fix had nowhere to land: retry is not offered on
    a ``completed`` job, rollback is excluded from it by policy, and a fresh import would
    create *second* copies of everything that did activate.

    **An activation-only run of the import machine**, not a retry: ``mode=reactivate``
    routes the execution past the creation levels straight to activation, so a
    reactivation of a ``partial_failed`` job cannot quietly re-attempt its failed rows.
    Activation still walks the frozen plan's levels in order, because one resource's
    activation can depend on another's.

    The job moves to ``in_progress`` — unlike rollback, which deliberately keeps its pill
    — because this run's own ``finalize`` re-derives the outcome from the rows, and that
    derivation is a fixpoint on the two states the action is offered from. Carrying the
    lock on that transition is what stops a second reactivation from racing the first.
    """
    ctx = rbac.require_permission("templates:import")
    job = _require_job(ctx, job_id)
    if job.system_actor and not ctx.has_permission("templates:admin"):
        # Same gate as retry and rollback. Activation is a write against the
        # tenant's default resources, so an Editor may not drive a hydration job.
        raise rbac.TemplatePermissionError(
            "reactivating a deploy-time import requires templates:admin"
        )
    _require_action(job, JobAction.REACTIVATE.value)

    repo = deps.imports_repo()
    running = repo.transition(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        from_state=job.state,
        to_state=JobState.IN_PROGRESS.value,
        expected_version=job.version,
        active_action=ActiveAction.REACTIVATE.value,
    )

    execution_arn = orchestrator.start_reactivate(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        # Same reason retry passes one: the job id is reused, so a name without the
        # attempt collides with an existing execution and the start fails silently,
        # wedging the job in `in_progress` with the lock held.
        attempt=running.version,
    )
    if execution_arn:
        running = repo.attach_execution(
            tenant_id=ctx.tenant_id, job_id=job_id, execution_arn=execution_arn
        )
    else:
        # Put it back, exactly as retry does: this record already left its terminal
        # state and holds the lock, so nothing could move it again.
        running = repo.transition(
            tenant_id=ctx.tenant_id,
            job_id=job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=job.state,
            expected_version=running.version,
            active_action=None,
        )
        logger.error(
            "Reactivation could not start an execution; the job was returned to its prior state",
            extra={"job_id": job_id, "state": job.state},
        )

    rbac.audit(
        "import_reactivated",
        ctx,
        job_id=job_id,
        from_state=job.state,
        attempting=list(reactivate_candidates(job.resource_states)),
    )
    return json_response(_job_response(running), status_code=202, preserve_keys=_PRESERVE)


@app.get("/templates/imports")
@tracer.capture_method
def list_import_jobs():
    """The tenant's import history, newest-first.

    A **base-table query**, not a search projection: `PK=TENANT#{t}`,
    `SK begins_with IMPORTJOB#`, `ScanIndexForward=False`. The sort key embeds a
    millisecond timestamp, so newest-first needs no index and no sort field — and
    because there is no projection there is no window in which the list disagrees with
    the item a user is about to open.

    State filtering happens **in the repository**, inside the query and across rounds —
    not here over one already-fetched page. DynamoDB counts ``Limit`` against items
    *read*, so filtering a fetched page returned an empty result beside
    ``hasMore: true`` whenever the newest page held nothing matching, and "show me my
    failed imports" read as if the tenant had never had one.
    """
    ctx = rbac.require_permission("templates:read")
    params = app.current_event.query_string_parameters or {}
    page_size = _page_size(params.get("page_size"))
    wanted_states = _wanted_states(params.get("state"))

    repo = deps.imports_repo()
    jobs, cursor = repo.list_jobs(
        ctx.tenant_id,
        limit=page_size,
        cursor=_decode_cursor(params.get("cursor")),
        states=wanted_states,
    )

    return paginated_response(
        items=[_job_summary(job) for job in jobs],
        next_cursor=_encode_cursor(cursor),
        has_more=cursor is not None,
        page_size=page_size,
        # Computed over the WHOLE partition, never over this page. A page-scoped
        # "3 running" is a different number from the one enforcement uses, and the two
        # disagreeing is worse than neither being shown.
        summary=_tenant_summary(repo, ctx.tenant_id),
    )


def _wanted_states(raw: str | None) -> frozenset[str]:
    """Parse the ``state`` filter against the closed vocabulary, refusing anything else.

    A name the state model does not have can never match a row, so the alternatives are
    both lies: passing it through returns an empty page (a typo reported as an empty
    history) and dropping it returns everything (a filter silently ignored). Refusing and
    naming the legal set is the same call ``CatalogQuery.from_query_string`` makes for an
    unrecognised facet axis, for the same reason.
    """
    requested = {part.strip() for part in (raw or "").split(",") if part.strip()}
    legal = {state.value for state in JobState}
    unknown = sorted(requested - legal)
    if unknown:
        # A generic 400, not a `TEMPLATE-` code: this is input validation on an existing
        # read, not a new operation, and the catalog route's equivalent refusal is a
        # Pydantic failure that lands as `VALIDATION_ERROR` too. Minting a domain code
        # for it would put a stable contract on a typo.
        raise ValidationError(
            "unknown import state(s) "
            + ", ".join(repr(name) for name in unknown)
            + "; expected one of "
            + ", ".join(sorted(legal))
        )
    return frozenset(requested)


def _page_size(raw: str | None) -> int:
    try:
        requested = int(raw) if raw else DEFAULT_PAGE_SIZE
    except ValueError:
        requested = DEFAULT_PAGE_SIZE
    return max(1, min(requested, MAX_PAGE_SIZE))


def _encode_cursor(last_key: dict | None) -> str | None:
    if not last_key:
        return None
    return base64.urlsafe_b64encode(json.dumps(last_key).encode()).decode()


def _decode_cursor(cursor: str | None) -> dict | None:
    """Decode an opaque cursor, or restart on a malformed one.

    A bad cursor restarts the listing rather than returning an empty page: an
    unparseable cursor that decoded to "resume from nothing" would silently show a user
    zero imports and look like an empty history.
    """
    if not cursor:
        return None
    try:
        decoded = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    except Exception:  # noqa: BLE001 — a malformed cursor is a restart, not an error
        logger.warning("Discarding a malformed imports cursor")
        return None
    return decoded if isinstance(decoded, dict) and decoded else None


def _job_summary(job) -> dict:
    """One list row. Deliberately not the full job — the plan is a detail read.

    Counts and actions are still server-derived here so a row can render its
    state strip and its affordances without a second request per row.
    """
    return {
        "job_id": job.job_id,
        "state": job.state,
        "settled": job.settled,
        "entry": job.run_parameters.entry,
        "counts": resource_counts(job.resource_states),
        "available_actions": available_actions(
            state=job.state,
            resource_states=job.resource_states,
            active_action=job.active_action,
            in_flight_tasks=job.in_flight_tasks,
            # Passed here for the same reason the detail read passes it: an update
            # offers a strict subset — no rollback, no reactivate — because
            # `rollback_candidates` reads the *creation* axis and would offer to delete
            # only what the update ADDed. Omitting it made the list offer a row an
            # action the detail page correctly withholds, and the API then refuses.
            kind=job.kind,
        ),
        "warnings": list(job.warnings),
        "performed_by": job.performed_by,
        # Whether deploy-time hydration created this, not who. The id alone cannot say
        # so — `system-installer` is a string a tenant user could in principle also
        # be — and the row needs it for two reasons: the recovery actions on such a job
        # additionally require `templates:admin`, and a list that shows a raw
        # actor id where every other row shows a person reads as a data error.
        "system_actor": bool(job.system_actor),
        # `import` or `update`. On the row because the two report different axes: an
        # update's resources land as `updated`/`unchanged`/`orphaned` and almost never
        # as `created`, so a list that renders `created / total` for both shows every
        # update as "0 of N" for its entire life.
        "kind": job.kind,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "version": job.version,
    }


def _tenant_summary(repo, tenant_id: str) -> dict:
    """The tenant-wide strip: running, awaiting input, needs recovery, slots.

    ``concurrency_used`` reads the **same `IMPORTCONTROL` item enforcement reads**, so
    the number shown and the number enforced are one number by construction rather than
    two implementations that agree today.

    The three state counts are drawn over the whole partition. That is a scan of the
    tenant's job history, which is bounded by the retention window and is the price of
    the counts being true; a page-scoped count would be cheaper and wrong.
    """
    running = 0
    awaiting = 0
    needs_recovery = 0
    cursor: dict | None = None
    while True:
        page, cursor = repo.list_jobs(tenant_id, limit=MAX_PAGE_SIZE, cursor=cursor)
        for job in page:
            if job.state in {
                JobState.PENDING.value,
                JobState.VALIDATING.value,
                JobState.IN_PROGRESS.value,
            }:
                running += 1
            elif job.state == JobState.AWAITING_BINDINGS.value:
                awaiting += 1
            elif job.state == JobState.AWAITING_CONFLICT_RESOLUTION.value:
                # Counted in the same tile because the tile means "waiting on a person".
                # A parked UPDATE was in neither branch, so the one job class that cannot
                # progress without someone answering was the one class the recovery strip
                # never mentioned.
                awaiting += 1
            if JobAction.ROLLBACK.value in available_actions(
                state=job.state,
                resource_states=job.resource_states,
                active_action=job.active_action,
                in_flight_tasks=job.in_flight_tasks,
                # Without this the summary derives IMPORT actions for an update job and
                # counts it as rollback-eligible — a recovery the detail page correctly
                # withholds and the API refuses. The same omission the list row had.
                kind=job.kind,
            ):
                needs_recovery += 1
        if cursor is None:
            break
    return {
        "running": running,
        # Named for what it counts, not for one of its two reasons: both
        # `awaiting_bindings` and `awaiting_conflict_resolution` are a job
        # stopped until a person answers, which is what the tile says.
        "awaiting_input": awaiting,
        "needs_recovery": needs_recovery,
        "concurrency_used": repo.active_import_count(tenant_id),
        "concurrency_limit": MAX_CONCURRENT_IMPORTS_PER_TENANT,
    }


@app.post("/templates/imports/<job_id>/rollback")
@tracer.capture_method
def rollback_import_job(job_id: str):
    """Remove exactly what this job created, in reverse dependency order.

    **The job's state does not change.** It keeps its ``partial_failed`` or ``cancelled``
    pill while per-resource rows tick through deletion, because the outcome of the *import*
    has not changed — overwriting it would lose the record of what happened, which is the
    thing a user comes back to a failed job to read. The lock is what changes, and it is
    claimed in a conditional write against the state and version the eligibility decision
    was made on, so a second request loses the CAS instead of starting a concurrent
    rollback.

    The blast radius is **not** taken from the request. It is recomputed by the rollback
    machine from this job's own rows, so a client cannot widen it, and the
    ``rollbackCandidates`` this route's response carries is the same predicate the machine
    will run — the confirmation the user saw and the set that gets deleted come from one
    function.
    """
    ctx = rbac.require_permission("templates:import")
    job = _require_job(ctx, job_id)
    if job.system_actor and not ctx.has_permission("templates:admin"):
        # Rolling back deploy-time hydration requires admin, or an Editor could
        # delete the tenant's default pipelines.
        raise rbac.TemplatePermissionError(
            "rolling back a deploy-time import requires templates:admin"
        )
    _require_action(job, JobAction.ROLLBACK.value)

    repo = deps.imports_repo()
    claimed = repo.claim_action(
        tenant_id=ctx.tenant_id,
        job_id=job_id,
        action=ActiveAction.ROLLBACK.value,
        expected_state=job.state,
        expected_version=job.version,
    )
    execution_arn = orchestrator.start_rollback(tenant_id=ctx.tenant_id, job_id=job_id)
    if execution_arn:
        claimed = repo.attach_execution(
            tenant_id=ctx.tenant_id, job_id=job_id, execution_arn=execution_arn
        )

    rbac.audit(
        "import_rolled_back",
        ctx,
        job_id=job_id,
        from_state=job.state,
        # What the user authorized, so the audit answer to "what did this cleanup remove"
        # does not depend on the rollback's own later writes.
        candidates=list(rollback_candidates(job.resource_states)),
    )
    return json_response(_job_response(claimed), status_code=202, preserve_keys=_PRESERVE)


@app.get("/templates/imports/<job_id>")
@tracer.capture_method
def get_import_job(job_id: str):
    """Return one job. Strongly consistent, version-stamped.

    No ``DescribeExecution``: the item is the authority, so the answer here cannot
    disagree with the answer the imports list gives. The client discards any
    response whose ``version`` is lower than the one it holds, which is what stops
    an operational surface from moving backwards.
    """
    ctx = rbac.require_permission("templates:read")
    job = _require_job(ctx, job_id)
    # Candidates are resolved **here and not on the list read**. This is the surface a
    # user resolves bindings on, so it needs the choices; a page of twenty rows would
    # otherwise put the Integrations service on the latency path of the history view for
    # a list that renders no binding controls at all.
    candidates = (
        _integration_candidates(ctx, job.run_parameters.plan or {})
        if job.state == JobState.AWAITING_BINDINGS.value
        else None
    )
    return json_response(_job_response(job, candidates=candidates), preserve_keys=_PRESERVE)
