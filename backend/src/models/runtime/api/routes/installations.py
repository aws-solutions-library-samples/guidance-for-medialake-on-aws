"""Installation routes.

    GET    /models/runtime                                        platform.models:read
    POST   /models/runtime/install                                platform.models:manage
    POST   /models/runtime/requirements                           templates:import (Templates Service only)
    GET    /models/runtime/<installationId>                       platform.models:read
    DELETE /models/runtime/<installationId>                       platform.models:manage
    POST   /models/runtime/<installationId>/upgrade               platform.models:manage
    POST   /models/runtime/<installationId>/retry                 platform.models:manage
    POST   /models/runtime/<installationId>/failover              platform.models:manage
    PUT    /models/runtime/<installationId>/placement             platform.models:manage
    GET    /models/runtime/<installationId>/plans/<planId>         platform.models:read
    POST   /models/runtime/<installationId>/plans/<planId>/confirm platform.models:manage
    POST   /models/runtime/<installationId>/plans/<planId>/reject  platform.models:manage
    POST   /models/runtime/<installationId>/deployments           platform.models:manage
    DELETE /models/runtime/<installationId>/deployments/<deploymentId>  platform.models:manage
    POST   /models/runtime/<installationId>/deployments/<deploymentId>/abandon    platform.models:manage
    POST   /models/runtime/<installationId>/deployments/<deploymentId>/reconcile  platform.models:manage
    POST   /models/runtime/<installationId>/rollouts/<rolloutId>/abort  platform.models:manage
    POST   /models/runtime/<installationId>/rollouts/<rolloutId>/retry  platform.models:manage
    DELETE /models/runtime/<installationId>/versions/<version>    platform.models:manage
    GET    /models/runtime/<installationId>/deployments/<deploymentId>  platform.models:read
    GET    /models/runtime/<installationId>/rollouts/<rolloutId>  platform.models:read

Every mutation requires an ``Idempotency-Key`` (:mod:`..idempotency`), answers ``202``
once its state change committed and the command reached ``deploy_model``, and replays
its stored result for the same key and payload. The static paths (``install``, the
``locations``/``drivers``/``health``/``placement-previews`` modules imported before this
one) are registered ahead of the ``<installation_id>`` routes.

Responses are the explicit projections of :mod:`..models`: no ARN, role, external ID,
bucket policy, driver config or physical name leaves the table through them.
"""

from __future__ import annotations

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import ForbiddenError, NotFoundError, ValidationError

from ...errors import ErrorCode, StateError
from ...state.identity import is_ulid
from .. import service
from ..errors import translate_errors
from ..handler import app, tracer
from ..idempotency import require_idempotency_key
from ..models import (
    CleanupActionAccepted,
    DeleteVersionAccepted,
    DeploymentChangeAccepted,
    DeploymentResponse,
    FailoverApplied,
    InstallAccepted,
    InstallationListResponse,
    InstallationResponse,
    MatrixResponse,
    PlacementChangeAccepted,
    PlanActionAccepted,
    PlanResponse,
    RetryAccepted,
    RolloutActionAccepted,
    RolloutResponse,
    UninstallAccepted,
    UpgradeAccepted,
)
from ..platform_models import platform_source_keys
from ..rbac import LOCATIONS_READ, MODELS_MANAGE, MODELS_READ, require_permission
from ..requests import (
    AbandonCleanupBody,
    AddDeploymentBody,
    FailoverConfirmBody,
    InstallBody,
    PlacementChangeBody,
    RemoveDeploymentBody,
    RequirementsBody,
    RetryBody,
    UpgradeBody,
    parse_body,
)
from ..requirements import ensure_requirement

ACCEPTED = 202
#: The one caller of the requirement route, and the permission it carries for it.
_TEMPLATES_SERVICE = "templates-service"
_TEMPLATES_IMPORT = "templates:import"


def _installation(part) -> InstallationResponse:  # noqa: ANN001 — ModelPartition
    return InstallationResponse.from_partition(
        part.model,
        versions=part.versions,
        deployments=part.deployments,
        rollouts=part.rollouts,
        plans=part.plans,
        now=service.runtime().clock(),
    )


def _actor(ctx) -> str:  # noqa: ANN001 — RequestContext
    return ctx.user_id or "unknown"


# -- reads ---------------------------------------------------------------------


@app.get("/models/runtime")
@tracer.capture_method
@translate_errors
def list_installations():
    require_permission(MODELS_READ)
    params = app.current_event.query_string_parameters or {}
    include_removed = str(params.get("includeRemoved", "")).lower() == "true"
    parts = service.list_installations(service.runtime(), include_removed=include_removed)
    return json_response(InstallationListResponse(items=[_installation(p) for p in parts]), app=app)


# -- model × location matrix (static path, before <installation_id>) ------------


@app.get("/models/runtime/matrix")
@tracer.capture_method
@translate_errors
def model_location_matrix():
    """Every live Deployment per Model and location, with its cost basis.

    It shows locations as well as Models, so it needs both read scopes.
    """
    require_permission(MODELS_READ)
    require_permission(LOCATIONS_READ)
    locations, rows = service.model_location_matrix(service.runtime())
    return json_response(MatrixResponse.build(locations, rows), app=app)


# -- install (static path, before <installation_id>) ----------------------------


@app.post("/models/runtime/install")
@tracer.capture_method
@translate_errors
def install_model():
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, InstallBody)
    result = service.install(service.runtime(), body, key, actor=_actor(ctx))
    return json_response(
        InstallAccepted(
            installation_id=result.installation_id,
            deployment_id=result.deployment_ids[0],
            rollout_id=result.rollout_id,
        ),
        status_code=ACCEPTED,
        app=app,
    )


@app.post("/models/runtime/requirements")
@tracer.capture_method
@translate_errors
def ensure_model_requirement():
    """The models an import needs: install each one unless it is met.

    The route belongs to the import, so it takes ``templates:import`` and accepts the
    Templates Service only, signed on behalf of the importing user: a person cannot
    call it to install a model outside an import. What the call may do depends on that
    user: with ``platform.models:manage`` it may also upgrade an installed model and
    install a package with no per-call driver; without it those answer
    ``admin_required`` (:func:`..requirements.ensure_requirement`).

    ``200`` with ``items``, one outcome per requirement in request order (``met``,
    ``pending``, ``install``, ``upgrade``, ``waiting``, ``unavailable``, ``refused`` or
    ``admin_required``). Idempotent by construction: a met or pending requirement writes
    nothing, so no ``Idempotency-Key`` is needed; the install it starts carries its own
    key (:mod:`..requirements`).
    """
    ctx = get_current_context()
    if ctx.principal_type != "service" or ctx.principal_id != _TEMPLATES_SERVICE:
        raise ForbiddenError("only the Templates Service may ensure model requirements")
    if not ctx.has_permission(_TEMPLATES_IMPORT):
        raise ForbiddenError(f"missing required permission: {_TEMPLATES_IMPORT}")
    privileged = ctx.has_permission(MODELS_MANAGE)
    body = parse_body(app, RequirementsBody)
    items = []
    for index, req in enumerate(body.requirements):
        try:
            result = ensure_requirement(
                service.runtime(),
                req.model_id,
                req.version_range,
                actor=_actor(ctx),
                dry_run=body.dry_run,
                privileged=privileged,
            )
        except ValueError as exc:
            field = f"requirements[{index}].versionRange"
            raise ValidationError(f"{field}: {exc}", field=field) from None
        items.append(result.to_dict())
    return json_response({"items": items}, app=app)


@app.get("/models/runtime/<installation_id>")
@tracer.capture_method
@translate_errors
def get_installation(installation_id: str):
    require_permission(MODELS_READ)
    part = service.get_installation(service.runtime(), installation_id)
    return json_response(_installation(part), app=app)


@app.get("/models/runtime/<installation_id>/deployments/<deployment_id>")
@tracer.capture_method
@translate_errors
def get_deployment(installation_id: str, deployment_id: str):
    require_permission(MODELS_READ)
    part = service.get_installation(service.runtime(), installation_id)
    found = next((d for d in part.deployments if d.deployment_id == deployment_id), None)
    if found is None:
        raise NotFoundError(f"installation {installation_id} has no Deployment {deployment_id}")
    return json_response(DeploymentResponse.from_deployment(found), app=app)


@app.get("/models/runtime/<installation_id>/rollouts/<rollout_id>")
@tracer.capture_method
@translate_errors
def get_rollout(installation_id: str, rollout_id: str):
    require_permission(MODELS_READ)
    part = service.get_installation(service.runtime(), installation_id)
    found = next((r for r in part.rollouts if r.rollout_id == rollout_id), None)
    if found is None:
        raise NotFoundError(f"installation {installation_id} has no Rollout {rollout_id}")
    return json_response(RolloutResponse.from_rollout(found, part.deployments), app=app)


# -- mutations ------------------------------------------------------------------


@app.post("/models/runtime/<installation_id>/upgrade")
@tracer.capture_method
@translate_errors
def upgrade_model(installation_id: str):
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, UpgradeBody)
    result, _ = service.upgrade(service.runtime(), installation_id, body, key, actor=_actor(ctx))
    return json_response(
        UpgradeAccepted(
            installation_id=result["installation_id"],
            rollout_id=result["rollout_id"],
            target_version=result["target_version"],
        ),
        status_code=ACCEPTED,
        app=app,
    )


@app.post("/models/runtime/<installation_id>/rollouts/<rollout_id>/abort")
@tracer.capture_method
@translate_errors
def abort_rollout(installation_id: str, rollout_id: str):
    """Abort a running or baking Rollout: no later wave starts."""
    return _rollout_action(installation_id, rollout_id, "abort")


@app.post("/models/runtime/<installation_id>/rollouts/<rollout_id>/retry")
@tracer.capture_method
@translate_errors
def retry_rollback(installation_id: str, rollout_id: str):
    """Retry the rollback of a ``rollback_failed`` Rollout."""
    return _rollout_action(installation_id, rollout_id, "retry")


def _rollout_action(installation_id: str, rollout_id: str, action: str):  # noqa: ANN202
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    result, _ = service.rollout_action(
        service.runtime(), installation_id, rollout_id, action, key, actor=_actor(ctx)
    )
    return json_response(
        RolloutActionAccepted(
            installation_id=result["installation_id"],
            rollout_id=result["rollout_id"],
            action=result["action"],
        ),
        status_code=ACCEPTED,
        app=app,
    )


@app.get("/models/runtime/<installation_id>/plans/<plan_id>")
@tracer.capture_method
@translate_errors
def get_plan(installation_id: str, plan_id: str):
    require_permission(MODELS_READ)
    rt = service.runtime()
    plan = service.get_plan(rt, installation_id, plan_id)
    return json_response(PlanResponse.of(plan, rt.clock()), app=app)


@app.post("/models/runtime/<installation_id>/plans/<plan_id>/confirm")
@tracer.capture_method
@translate_errors
def confirm_plan(installation_id: str, plan_id: str):
    """Apply a pending plan if nothing it evaluated changed; ``409 PLAN_STALE`` otherwise."""
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    result, _ = service.confirm_plan(
        service.runtime(), installation_id, plan_id, key, actor=_actor(ctx)
    )
    return json_response(
        PlanActionAccepted(
            installation_id=installation_id,
            plan_id=plan_id,
            status="applied",
            policy_version=result.get("policy_version"),
            rollout_id=result.get("rollout_id"),
        ),
        status_code=ACCEPTED,
        app=app,
    )


@app.post("/models/runtime/<installation_id>/plans/<plan_id>/reject")
@tracer.capture_method
@translate_errors
def reject_plan(installation_id: str, plan_id: str):
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    service.reject_plan(service.runtime(), installation_id, plan_id, key, actor=_actor(ctx))
    return json_response(
        PlanActionAccepted(installation_id=installation_id, plan_id=plan_id, status="rejected"),
        status_code=ACCEPTED,
        app=app,
    )


@app.put("/models/runtime/<installation_id>/placement")
@tracer.capture_method
@translate_errors
def change_placement(installation_id: str):
    """Confirm a placement-change preview."""
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, PlacementChangeBody)
    result, _ = service.placement_change(
        service.runtime(), installation_id, body, key, actor=_actor(ctx)
    )
    return json_response(
        PlacementChangeAccepted(
            installation_id=result["installation_id"],
            policy_version=int(result["policy_version"]),
            rollout_id=result.get("rollout_id"),
            added_deployment_ids=list(result["added_deployment_ids"]),
            removed_deployment_ids=list(result["removed_deployment_ids"]),
        ),
        status_code=ACCEPTED,
        app=app,
    )


@app.post("/models/runtime/<installation_id>/deployments")
@tracer.capture_method
@translate_errors
def add_deployment(installation_id: str):
    """Confirm an add-deployment preview: a Deployment and a one-wave Rollout."""
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, AddDeploymentBody)
    result, _ = service.add_deployment(
        service.runtime(), installation_id, body, key, actor=_actor(ctx)
    )
    return _deployment_change(result)


@app.delete("/models/runtime/<installation_id>/deployments/<deployment_id>")
@tracer.capture_method
@translate_errors
def remove_deployment(installation_id: str, deployment_id: str):
    """Confirm a remove-deployment preview: the member leaves and is drained."""
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, RemoveDeploymentBody)
    result, _ = service.remove_deployment(
        service.runtime(), installation_id, deployment_id, body, key, actor=_actor(ctx)
    )
    return _deployment_change(result)


@app.post("/models/runtime/<installation_id>/deployments/<deployment_id>/abandon")
@tracer.capture_method
@translate_errors
def abandon_cleanup(installation_id: str, deployment_id: str):
    """Break-glass: stop retrying a ``cleanup_pending`` Deployment; guards stay."""
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, AbandonCleanupBody)
    result, _ = service.abandon_cleanup(
        service.runtime(), installation_id, deployment_id, body, key, actor=_actor(ctx)
    )
    return _cleanup_action(result)


@app.post("/models/runtime/<installation_id>/deployments/<deployment_id>/reconcile")
@tracer.capture_method
@translate_errors
def reconcile_abandoned(installation_id: str, deployment_id: str):
    """Re-run every existence probe of a ``cleanup_abandoned`` Deployment."""
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    result, _ = service.reconcile_abandoned(
        service.runtime(), installation_id, deployment_id, key, actor=_actor(ctx)
    )
    return _cleanup_action(result)


def _cleanup_action(result: dict):  # noqa: ANN202
    return json_response(
        CleanupActionAccepted(
            installation_id=result["installation_id"],
            deployment_id=result["deployment_id"],
            status=result["status"],
        ),
        status_code=ACCEPTED,
        app=app,
    )


def _deployment_change(result: dict):  # noqa: ANN202
    return json_response(
        DeploymentChangeAccepted(
            installation_id=result["installation_id"],
            deployment_id=result["deployment_id"],
            policy_version=int(result["policy_version"]),
            rollout_id=result.get("rollout_id"),
        ),
        status_code=ACCEPTED,
        app=app,
    )


@app.post("/models/runtime/<installation_id>/failover")
@tracer.capture_method
@translate_errors
def failover_model(installation_id: str):
    """Confirm a ``failover`` preview: the active member moves; no resource changes."""
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, FailoverConfirmBody)
    result, _ = service.failover(service.runtime(), installation_id, body, key, actor=_actor(ctx))
    return json_response(
        FailoverApplied(
            installation_id=result["installation_id"],
            policy_version=int(result["policy_version"]),
            active_location_id=result["active_location_id"],
        ),
        status_code=ACCEPTED,
        app=app,
    )


@app.post("/models/runtime/<installation_id>/retry")
@tracer.capture_method
@translate_errors
def retry_model(installation_id: str):
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    body = parse_body(app, RetryBody)
    result, _ = service.retry(service.runtime(), installation_id, body, key, actor=_actor(ctx))
    return json_response(
        RetryAccepted(
            installation_id=result["installation_id"],
            deployment_ids=list(result["deployment_ids"]),
        ),
        status_code=ACCEPTED,
        app=app,
    )


@app.delete("/models/runtime/<installation_id>/versions/<version>")
@tracer.capture_method
@translate_errors
def delete_model_version(installation_id: str, version: str):
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    result, _ = service.delete_version(
        service.runtime(), installation_id, version, key, actor=_actor(ctx)
    )
    return json_response(
        DeleteVersionAccepted(
            installation_id=result["installation_id"],
            version=result["version"],
            status=result["status"],
        ),
        status_code=ACCEPTED,
        app=app,
    )


@app.delete("/models/runtime/<installation_id>")
@tracer.capture_method
@translate_errors
def uninstall_model(installation_id: str):
    ctx = require_permission(MODELS_MANAGE)
    key = require_idempotency_key(app)
    rt = service.runtime()
    # A plain read: an unknown ID or a replayed key is the service's to answer.
    model = rt.table.get_model(installation_id) if is_ulid(installation_id) else None
    if model is not None and model.source_key in platform_source_keys():
        raise StateError(
            ErrorCode.PLATFORM_BINDING_REFUSED,
            f"{model.display_slug} is installed and kept current by the platform: "
            "Search depends on it, so it cannot be uninstalled here",
        )
    result, _ = service.uninstall(rt, installation_id, key, actor=_actor(ctx))
    return json_response(
        UninstallAccepted(installation_id=result["installation_id"], status=result["status"]),
        status_code=ACCEPTED,
        app=app,
    )
