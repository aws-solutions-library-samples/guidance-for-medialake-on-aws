"""Deploy-time hydration entry point — the ONE place the installer actor exists.

    POST /templates/hydrate    (IAM service principal only, never JWT)

Hydration instantiates shipped content into a tenant **through the same import
engine, job model and signed seam a user import uses**: the
job this route creates is an ordinary job in the tenant's history, carries
ordinary lineage, and its resources are created by the same destination adapter.
What differs is exactly one thing — *who the work acts as* — and this module is
where that difference is confined:

* :func:`_installer_actor` is the **only** constructor of an
  ``Actor(system_installer=True)`` in the codebase, and ``create_job(...,
  system_actor=True)`` appears only here. A source-scan test holds both.
  The recovery routes cannot mint this actor: retry replays the permissions
  frozen onto the job at this entry point, and the rollback task acts as the
  *initiating user* by design — so an Editor who rolls back a hydration job is
  acting as themselves, gated by the ``system_actor`` → ``templates:admin``
  check on the route.
* The target tenant, the entry and the variables are **parameters of the call**
  — per-tenant hydration at provisioning is a caller change, not a rewrite.

Reconciliation is an ordinary **upgrade** of the installation:
a resource the tenant modified is kept (``keep_mine``), never replaced, and nothing is
deleted to make room for a re-import — the shared record means the resource is upgraded
in place or adopted.

"""

from __future__ import annotations

from typing import Any

import deps
import rbac
from aws_lambda_powertools import Logger
from domain.errors import InvalidManifestError
from domain.import_job import RunParameters, UpdateParameters
from domain.import_plan import initial_resource_states
from domain.import_state import ActiveAction, JobKind
from domain.lineage import REMOVED_BY_DESTINATION
from domain.semver import Version
from domain.update_plan import Choice
from handler import app, tracer
from infra.destinations import DESTINATION_SPECS, Actor, DestinationClient
from routes.imports import (
    _assert_eligible,
    _assert_secret_free,
    _job_response,
    _resolve_importable,
    _upgrade_parameters,
    start_installation_job,
)
from routes.installations import _initial_update_states, _mark_operating

from models import PRESERVE_OPAQUE_KEYS, HydrateRequest
from shared_utilities import json_response, parse_request_body
from shared_utilities.id_utils import new_sortable_id
from shared_utilities.request_context import RequestContext
from shared_utilities.system_identity import SYSTEM_INSTALLER_USER_ID

logger = Logger(child=True)

#: The identity hydration acts as, re-exported from the shared layer so this module
#: keeps its own name for it while there is exactly ONE definition. It moved to
#: ``shared_utilities.system_identity`` because the entities domain has to *fence* on
#: it: a platform-scope write is admitted for this acting user id and refused for every
#: other, and a second copy of the string is a constant that can drift while both
#: domains keep passing their own tests.
#:
#: The permissions below mirror the templates-service ceiling seeded in the service
#: registry, so the effective authority (ceiling ∩ actor) is exactly the ceiling — the
#: deploy installer does what the templates service can do, and nothing else. This is
#: what replaces the fabricated ``custom:permissions: "*:*"`` claims.
_INSTALLER_PERMISSIONS: tuple[str, ...] = (
    "pipelines:create",
    "pipelines:update",
    "pipelines:delete",
    "pipelines:read",
    # Activation is `POST /pipelines/{id}/deploy` → pipelines:execute in
    # route_permissions. Without it every hydrated pipeline lands
    # created_inactive (the ceiling∩actor intersection floors on both sides).
    "pipelines:execute",
    "prompts:create",
    # Activation is `POST /prompts/{id}/versions` → prompts:publish. A created
    # prompt is a draft that nothing can resolve, so without this every
    # imported prompt lands created_inactive and unusable.
    "prompts:publish",
    # The UPDATE write: `PUT /prompts/{id}/draft` → prompts:update. Without it
    # every prompt update is refused FORBIDDEN by the destination — observed
    # live, because create and publish were granted and nothing needed to
    # *change* a prompt until the update planner shipped.
    "prompts:update",
    "prompts:delete",
    "prompts:read",
    "agents:create",
    "agents:read",
    # The UPDATE write for agents: `PATCH /agents/{id}` → agents:**edit**, which
    # is the route table's spelling and not `agents:update`. Same gap as
    # prompts:update, unobserved only because every shipped agent has so far
    # reconciled `unchanged`.
    "agents:edit",
    "agents:delete",
    # The agents domain checks agents:manage when it creates a tenant agent.
    "agents:manage",
    "skills:create",
    # A skill is created, then its first `SkillVersion` is published
    # (`POST /agents/skills/{id}/versions` → skills:edit) and made the default
    # (`PATCH /agents/skills/{id}` → skills:edit). An update republishes through the
    # same route, so the same capability covers both. Without it the publish that
    # makes an imported skill usable — and every skill update — fails FORBIDDEN at the
    # destination, the same gap `prompts:update`/`agents:edit` closed for their kinds.
    "skills:edit",
    "skills:delete",
    "schemas:create",
    "schemas:read",
    "schemas:update",
    # Schema activation and removal. **Separate actions now**: V1 routed both
    # through a `schemas/*/*/...` wildcard mapped to `schemas:update`, and deleting it revealed
    # that the route table names them individually. Publish is `schemas:publish`; removal is
    # `schemas:deprecate` (a deprecated major still resolves for mounts already pinning it —
    # that refusal to break existing pins is the difference from archive). Without both, every
    # imported schema lands created_inactive as an unresolvable draft and rollback cannot
    # remove one.
    "schemas:publish",
    "schemas:deprecate",
    # Entity-view seeds. Create lands a DRAFT that nothing can
    # resolve; activation is `POST /entity-views/{id}/publish` →
    # entity-views:publish, which mints VERSION#n and swaps ACTIVE. Without the
    # publish capability every seeded view lands created_inactive — a draft the
    # resolve ladder cannot see — so every entity page falls back to the generic
    # renderer while the deploy reports success. `entity-views:read` is the
    # supersede/observe GET (`GET /entity-views/{id}` → entity-views:read).
    "entity-views:create",
    "entity-views:publish",
    "entity-views:read",
    # Node destination (custom nodes shipped in a template package). These were
    # `pipelines:*` until the nodes capability family landed (decision 8B) — the
    # nodes routes moved to `nodes:read`/`nodes:update`/`nodes:delete`, and a
    # ceiling still naming the old family refuses every node call FORBIDDEN at
    # runtime rather than at build. `test_destination_ceiling.py` is what catches
    # that, and it is the reason this list is derived from the route table and not
    # from memory.
    "nodes:read",
    "nodes:update",
    # Rollback/supersede removes a node the import created; catalog DELETE is the
    # one route on the delete tier.
    "nodes:delete",
    "integrations:read",
    "integrations:list",
    # No model permission: hydration refuses any plan that needs a self-hosted model
    # (`_refuse_models`), because a model install takes longer than the deploy waits.
)


def _installer_actor(tenant_id: str) -> Actor:
    """The system installer, for THIS call's destination work. Module-private.

    The only place in the codebase that constructs ``system_installer=True``
    (held by a source-scan test). It exists so a supersede's observe and
    delete calls act as the installer rather than as a fabricated admin — and so
    nothing outside this entry point can acquire that authority by import.
    """
    return Actor(
        tenant_id=tenant_id,
        user_id=SYSTEM_INSTALLER_USER_ID,
        permissions=_INSTALLER_PERMISSIONS,
        system_installer=True,
    )


def _tenant_context(tenant_id: str) -> RequestContext:
    """The target tenant's view, for visibility/eligibility evaluation.

    Hydration must see the catalog exactly as the tenant would (per-tenant targeting
    included): an entry withheld from this tenant must not be hydrated into it by
    a deploy that outranks the availability admin.
    """
    return RequestContext(
        tenant_id=tenant_id,
        user_id=SYSTEM_INSTALLER_USER_ID,
        permissions=list(_INSTALLER_PERMISSIONS),
        principal_type="service",
    )


@app.post("/templates/hydrate")
@tracer.capture_method
def hydrate_entry():
    """Install or upgrade one entry into one tenant, as the deploy installer.

    The same planner, leases and job a user install gets; the
    only differences are the installer actor and ``system_actor=True``. Outcomes, as the
    response's ``action``:

    * ``noop`` — installed at the declared version and every resource is present.
    * ``imported`` — not installed; an install job was submitted.
    * ``restored`` — installed at the declared version but a resource is gone; an install
      job re-creates what is missing and adopts the rest.
    * ``upgraded`` — installed at an older version; an upgrade job was submitted. A
      resource the tenant modified is kept (``keep_mine``), never overwritten.
    * ``installed_newer`` — the tenant runs a newer version than the deploy declares.
      Nothing happens; installations are never downgraded.
    * ``retained_modified`` — an upgrade would only touch resources the tenant modified,
      so nothing runs.
    * ``blocked`` — a shared resource cannot satisfy every consumer's range, or a
      resource no template manages holds an identity. Reported with the blockers;
      nothing runs.
    """
    ctx = rbac.require_iam()
    body = parse_request_body(app, HydrateRequest)
    _assert_secret_free(body.variables)

    tenant_ctx = _tenant_context(body.tenant_id)
    installations = deps.installations_repo()
    installation = installations.get_installation(body.tenant_id, body.plane, body.entry_id)

    def respond(action: str, **extra: Any) -> Any:
        rbac.audit(
            f"hydration_{action}",
            ctx,
            tenant_id=body.tenant_id,
            entry_id=body.entry_id,
            version=body.version,
            **{k: v for k, v in extra.items() if k in {"job_id", "blockers"}},
        )
        payload = {"action": action, "entry_id": body.entry_id, "version": body.version, **extra}
        status = 202 if "job" in extra else 200
        return json_response(payload, status_code=status, preserve_keys=PRESERVE_OPAQUE_KEYS)

    if installation is not None and installation.version == body.version:
        if not _forget_missing(installation, tenant_id=body.tenant_id):
            return respond("noop")
        installation = installations.get_installation(body.tenant_id, body.plane, body.entry_id)
        job = _submit_hydration_install(tenant_ctx, body)
        return job if not isinstance(job, dict) else respond("restored", job=job)

    if installation is not None and installation.version:
        try:
            newer = Version.parse(installation.version) > Version.parse(body.version)
        except Exception:  # noqa: BLE001 — a damaged stored version: try the upgrade
            newer = False
        if newer:
            return respond("installed_newer", installed_version=installation.version)
        return _submit_hydration_upgrade(tenant_ctx, body, installation, respond)

    job = _submit_hydration_install(tenant_ctx, body)
    return job if not isinstance(job, dict) else respond("imported", job=job)


def _forget_missing(installation: Any, *, tenant_id: str) -> bool:
    """Drop installed records whose resource is gone; return whether any were.

    Verifies presence at the destination for destinations whose resources can live
    outside the tenant's partition (entity-view platform seeds), because their removal
    events carry the partition rather than the installing tenant and so never reach the
    lifecycle owner. Everywhere else the record is authoritative. An unobservable
    resource counts as present — the direction ``observe`` fails in everywhere else.
    """
    installations = deps.installations_repo()
    records = installations.get_resources(tenant_id, installation.resources.values())
    missing = any(key not in records for key in installation.resources.values())
    client = DestinationClient()
    actor = _installer_actor(tenant_id)
    for record in records.values():
        spec = DESTINATION_SPECS.get(record.destination)
        if spec is None or not spec.scope_query_param or not record.runtime_resource_id:
            continue
        observed = client.observe(
            destination=record.destination,
            runtime_resource_id=record.runtime_resource_id,
            actor=actor,
            scope=record.destination_scope,
        )
        if observed is None or _has_live_pointer(observed):
            continue
        logger.info(
            "A hydrated resource is no longer live at its destination; it will be restored",
            extra={"destination": record.destination, "resource_key": record.resource_key},
        )
        installations.mark_removed(
            tenant_id,
            resource_key=record.resource_key,
            runtime_resource_id=record.runtime_resource_id,
            reason=REMOVED_BY_DESTINATION,
        )
        missing = True
    return missing or not installation.installed


def _has_live_pointer(observed: dict[str, Any]) -> bool:
    """Whether an observed entity-view document still has something serving.

    ``GET /entity-views/{id}`` answers ``{entityTypeId, draft, active}``; archiving clears
    ``active``, and a lingering ``draft`` is not a seed because nothing resolves it.
    """
    payload = observed.get("data") if isinstance(observed.get("data"), dict) else observed
    if not isinstance(payload, dict):
        return True
    if "active" not in payload:
        return True
    return payload.get("active") is not None


def _blocked(planned: Any, respond: Any) -> Any:
    logger.warning(
        "Hydration blocked by shared-resource resolution",
        extra={"installation": planned.installation_key, "blockers": planned.blockers},
    )
    return respond("blocked", blockers=planned.blockers)


def _refuse_models(plan: Any, body: HydrateRequest) -> None:
    """Hydration installs nothing that needs a self-hosted model (``TEMPLATE-004``).

    Publish refuses auto-hydrated content that declares one; this catches a model that
    arrives through a pulled-in dependency, which publish of the entry cannot see.
    Installing a model takes longer than the deploy waits for each entry.
    """
    models = sorted(m.model_id for m in plan.model_requirements)
    if models:
        raise InvalidManifestError(
            f"{body.plane} {body.entry_id}@{body.version} needs self-hosted models "
            + ", ".join(models)
            + " — hydration cannot wait for a model install. Import it instead."
        )


def _submit_hydration_install(tenant_ctx: RequestContext, body: HydrateRequest) -> Any:
    """Install the entry as the deploy installer. Returns the job response, or a response."""
    loaded, eligibility = _resolve_importable(
        tenant_ctx, plane=body.plane, entry_id=body.entry_id, version=body.version
    )
    _assert_eligible(eligibility, plane=body.plane, entry_id=body.entry_id, version=body.version)
    job_id = new_sortable_id()
    planned = deps.installation_planner().plan_install(
        tenant_id=tenant_ctx.tenant_id,
        actor=_installer_actor(tenant_ctx.tenant_id),
        loaded=loaded,
        variables=body.variables,
        job_id=job_id,
    )
    plan = planned.plan
    assert plan is not None
    _refuse_models(plan, body)
    if plan.would_park:
        raise InvalidManifestError(
            f"{body.plane} {body.entry_id}@{body.version} would park awaiting "
            f"{sorted(plan.missing_variables) or 'bindings'} — hydration runs with nobody "
            "present to resume it. Mark the content hydration-fit and republish, or "
            "supply the missing variables."
        )
    if not planned.executable:
        return _blocked(planned, _plain_respond(body))
    # A conflicted upgrade of a shared resource keeps the tenant's edit: the deploy has
    # no person to ask, and a customised resource is the tenant's decision.
    choices = dict.fromkeys(planned.conflicted, Choice.KEEP_MINE.value)
    run_parameters = RunParameters(
        entry=plan.entry.to_api_response(),
        variables=dict(body.variables),
        bindings={},
        plan=planned.plan_doc,
        actor_permissions=list(_INSTALLER_PERMISSIONS),
        update=_upgrade_parameters(planned, choices),
    )
    job = start_installation_job(
        ctx=tenant_ctx,
        planned=planned,
        job_id=job_id,
        kind=JobKind.IMPORT.value,
        run_parameters=run_parameters,
        resource_states=initial_resource_states(plan),
        system_actor=True,
        performed_by=SYSTEM_INSTALLER_USER_ID,
    )
    return _job_response(job, eligibility=eligibility, location=True)


def _submit_hydration_upgrade(
    tenant_ctx: RequestContext, body: HydrateRequest, installation: Any, respond: Any
) -> Any:
    supplied = {k: v for k, v in body.variables.items() if k not in installation.variables}
    job_id = new_sortable_id()
    planned = deps.installation_planner().plan_upgrade(
        tenant_id=tenant_ctx.tenant_id,
        actor=_installer_actor(tenant_ctx.tenant_id),
        installation=installation,
        to_version=body.version,
        supplied_variables=supplied,
        job_id=job_id,
    )
    if planned.plan is not None:
        _refuse_models(planned.plan, body)
    if not planned.executable:
        return _blocked(planned, respond)
    plan = planned.update_plan
    assert plan is not None
    if planned.missing_variables:
        raise InvalidManifestError(
            f"{body.entry_id}@{body.version} adds {list(planned.missing_variables)}, which the "
            "deploy does not supply"
        )
    choices = dict.fromkeys(plan.conflicted, Choice.KEEP_MINE.value)
    if plan.is_noop_given(choices):
        return respond("retained_modified" if plan.conflicted else "noop")
    run_parameters = RunParameters(
        entry=planned.entry.to_api_response(),
        variables={**installation.variables, **supplied},
        bindings=dict(installation.bindings),
        plan=planned.plan_doc,
        actor_permissions=list(_INSTALLER_PERMISSIONS),
        update=UpdateParameters(
            source_job_id=installation.last_job_id,
            from_version=installation.version,
            to_version=plan.to_version,
            choices=choices,
            plan=plan.to_api_response(),
        ),
    )
    job = start_installation_job(
        ctx=tenant_ctx,
        planned=planned,
        job_id=job_id,
        kind=JobKind.UPDATE.value,
        run_parameters=run_parameters,
        resource_states=_initial_update_states(plan, choices),
        system_actor=True,
        active_action=ActiveAction.UPDATE.value,
        performed_by=SYSTEM_INSTALLER_USER_ID,
    )
    _mark_operating(tenant_ctx, installation, "upgrading", job_id)
    return respond("upgraded", job=_job_response(job, location=True))


def _plain_respond(body: HydrateRequest) -> Any:
    def respond(action: str, **extra: Any) -> Any:
        return json_response(
            {"action": action, "entry_id": body.entry_id, "version": body.version, **extra},
            preserve_keys=PRESERVE_OPAQUE_KEYS,
        )

    return respond
