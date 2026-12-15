"""One decision point — ``authorize(action, pipeline)``.

Every pipeline surface (view, edit, deploy, test, trigger, promote,
abort/redrive, delete) asks this single client one question per request:
*may the current principal perform this action on this pipeline?* Deny-by-
default is absolute — a principal with no matching grant is denied everything,
**including view**; there is no allow-by-default and no "no sets configured"
special case (the default system sets carry the initial grants).

Decision composition per evaluation:

1. **Tenant isolation (absolute).** A pipeline outside the caller's tenant is
   denied before grants are even loaded.
2. **Grant load.** The caller's permission sets are resolved live from the
   permissions table (direct USER assignments + TEAM assignments for each of
   the caller's teams — the same key shapes ``PermissionsRepository`` writes).
   Only ``status=active`` sets contribute. No materialized cache — decisions
   always reflect current grants (no stale materialization).
3. **Grant match.** The shared vocabulary/matcher
   (``shared_utilities.pipeline_grants``) composes each grant with the
   pipeline's ``tags`` and id. This is the same matcher the list filter
   compiler compiles from, so filter-visible ⊆ authorize-visible by
   construction.

**AVP fidelity.** When AVP evaluation is enabled
(``ENABLE_AVP_AUTHORIZATION=true`` + ``AVP_POLICY_STORE_ID``), batch decisions
are delegated to Verified Permissions ``BatchIsAuthorized`` with the
pipeline's tags/tenant supplied as **Cedar entity attributes per evaluation**,
chunked at :data:`AVP_BATCH_LIMIT` (30) entries per call — the service limit.
Any AVP error fails **closed** (deny). When AVP is disabled the local matcher
is authoritative; both paths evaluate the identical grant semantics.

**one decision point)**
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from aws_lambda_powertools import Logger

from shared_utilities.exceptions import ForbiddenError
from shared_utilities.permissions import permission_granted
from shared_utilities.pipeline_grants import (
    PIPELINE_ACTIONS,
    PipelineGrant,
    grants_allow,
)

#: The pipeline actions a SERVICE principal may perform, mapped to the same
#: coarse permission spelling ``route_permissions.py`` gates the matching route
#: on (view → GET pipelines/*, deploy → POST pipelines/*/deploy, delete →
#: DELETE pipelines/*). Exactly the surface the templates import engine reaches
#: (create/activate on import, observe/delete on rollback and supersede);
#: everything else is denied for a service principal, fail closed.
_SERVICE_ACTION_PERMISSIONS: dict[str, str] = {
    "view": "pipelines:read",
    # The templates UPDATE path (`PATCH /pipelines/{id}`). Absent from this table, an
    # update of an imported pipeline was refused here with
    # ``no grant for pipelines action 'edit'`` — *after* passing the edge authorizer,
    # which had already checked `pipelines:update` for the same call. Found live on the
    # first release pair whose diff landed on a pipeline.
    #
    # The mapped capability is the one the route table requires for that route, so this
    # confers nothing the edge did not already verify: a service's ``permissions`` are the
    # service ceiling ∩ the on-behalf-of actor's own, so this branch cannot exceed what the
    # acting user could do by hand.
    "edit": "pipelines:update",
    "deploy": "pipelines:execute",
    "delete": "pipelines:delete",
    # A type action of Collections runs a pipeline as the caller (`POST
    # /pipelines/{id}/executions`, on behalf of). The mapped capability is the one the route
    # requires, and a service's permissions are its ceiling ∩ the acting user's own, so the call
    # never exceeds what that user holds. The team-scope boundary below applies with the
    # teams the call relays.
    "trigger": "pipelines:execute",
}

if TYPE_CHECKING:  # pragma: no cover — typing only, no runtime AWS import
    from domain.models import Pipeline

logger = Logger(child=True)

#: AVP ``BatchIsAuthorized`` accepts at most 30 entries per call.
AVP_BATCH_LIMIT = 30

# Lazy singletons — never created at import time (module-level AWS clients are
# a guardrail violation and break unit tests).
_dynamodb = None
_avp_client = None


def _get_table():
    global _dynamodb
    if _dynamodb is None:
        import boto3

        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb.Table(os.environ["PERMISSIONS_TABLE_NAME"])


def _avp_enabled() -> bool:
    return os.environ.get("ENABLE_AVP_AUTHORIZATION", "false").lower() == "true" and bool(
        os.environ.get("AVP_POLICY_STORE_ID", "")
    )


def _get_avp_client():
    global _avp_client
    if _avp_client is None:
        import boto3

        _avp_client = boto3.client("verifiedpermissions")
    return _avp_client


# ---------------------------------------------------------------------------
# Grant loading (live — no stale materialization)
# ---------------------------------------------------------------------------


def _query_assignment_ps_ids(
    table: Any, tenant_id: str, principal_type: str, principal_id: str
) -> list[str]:
    """PS ids assigned to one principal (``PS_ASSIGNMENT#`` rows)."""
    from boto3.dynamodb.conditions import Key

    ps_ids: list[str] = []
    params: dict[str, Any] = {
        "KeyConditionExpression": (
            Key("PK").eq(f"TENANT#{tenant_id}#{principal_type}#{principal_id}")
            & Key("SK").begins_with("PS_ASSIGNMENT#")
        ),
    }
    while True:
        response = table.query(**params)
        for item in response.get("Items", []):
            sk: str = item.get("SK", "")
            if sk.startswith("PS_ASSIGNMENT#"):
                ps_ids.append(sk[len("PS_ASSIGNMENT#") :])
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        params["ExclusiveStartKey"] = last_key
    return ps_ids


def load_pipeline_grants(
    tenant_id: str, user_id: str, teams: list[str], role: str | None = None
) -> list[PipelineGrant]:
    """Load the caller's effective pipeline grants from their permission sets.

    Union of the ``pipeline_grants`` of every ACTIVE permission set assigned to
    the user directly or to any of the user's teams. Grants are permit-only, so
    a plain union is the correct composition. Read live on every decision.
    """
    table = _get_table()

    ps_ids: set[str] = set(_query_assignment_ps_ids(table, tenant_id, "USER", user_id))
    for team in teams:
        ps_ids.update(_query_assignment_ps_ids(table, tenant_id, "TEAM", team))
    # The member's role is their baseline access: its permission set is a ROLE
    # assignment. Without this every role-based member (every admin, once member
    # roles replaced system teams) held zero pipeline grants and saw an empty list.
    if role:
        ps_ids.update(_query_assignment_ps_ids(table, tenant_id, "ROLE", role))

    grants: list[PipelineGrant] = []
    for ps_id in sorted(ps_ids):
        response = table.get_item(Key={"PK": f"TENANT#{tenant_id}#PS#{ps_id}", "SK": "METADATA"})
        item = response.get("Item")
        if not item or item.get("status") != "active":
            continue
        for raw in item.get("pipeline_grants", []) or []:
            try:
                grants.append(PipelineGrant.model_validate(raw))
            except ValueError:
                # A malformed stored grant contributes nothing (fail-closed) —
                # it must never widen or crash the decision.
                logger.warning(
                    "Skipping malformed pipeline grant",
                    extra={"tenant_id": tenant_id, "permission_set_id": ps_id},
                )
    return grants


# ---------------------------------------------------------------------------
# AVP batch path — Cedar entity attributes per evaluation, chunked at 30
# ---------------------------------------------------------------------------


def _cedar_pipeline_entity(tenant_id: str, pipeline_id: str, tags: list[str]) -> dict[str, Any]:
    """Represent one pipeline as a Cedar entity with tags/tenant attributes."""
    return {
        "identifier": {"entityType": "MediaLake::Pipeline", "entityId": pipeline_id},
        "attributes": {
            "tenant_id": {"string": tenant_id},
            "tags": {"set": [{"string": t} for t in tags]},
        },
    }


def _avp_batch_decisions(
    *,
    tenant_id: str,
    user_id: str,
    action: str,
    pipelines: list[tuple[str, list[str]]],
) -> dict[str, bool]:
    """Evaluate (action, pipeline) pairs via AVP ``BatchIsAuthorized``.

    Chunks requests at :data:`AVP_BATCH_LIMIT` (30) entries per call and
    composes each pipeline's tags/tenant as Cedar entity attributes. Any API
    error denies the whole chunk (fail-closed).
    """
    client = _get_avp_client()
    policy_store_id = os.environ["AVP_POLICY_STORE_ID"]
    decisions: dict[str, bool] = {}

    for start in range(0, len(pipelines), AVP_BATCH_LIMIT):
        chunk = pipelines[start : start + AVP_BATCH_LIMIT]
        requests = [
            {
                "principal": {"entityType": "MediaLake::User", "entityId": user_id},
                "action": {"actionType": "MediaLake::Action", "actionId": action},
                "resource": {"entityType": "MediaLake::Pipeline", "entityId": pid},
            }
            for pid, _tags in chunk
        ]
        entities = {
            "entityList": [_cedar_pipeline_entity(tenant_id, pid, tags) for pid, tags in chunk]
        }
        try:
            response = client.batch_is_authorized(
                policyStoreId=policy_store_id,
                requests=requests,
                entities=entities,
            )
            results = response.get("results", [])
            for (pid, _tags), result in zip(chunk, results, strict=False):
                decisions[pid] = result.get("decision") == "ALLOW"
            # Any pipeline missing from the results is denied (fail-closed).
            for pid, _tags in chunk:
                decisions.setdefault(pid, False)
        except Exception:  # noqa: BLE001 — fail closed on any AVP error
            logger.exception("AVP batch authorization failed — denying chunk")
            for pid, _tags in chunk:
                decisions[pid] = False
    return decisions


# ---------------------------------------------------------------------------
# The one decision point
# ---------------------------------------------------------------------------


def is_authorized(action: str, pipeline: Pipeline | Any) -> bool:
    """Boolean form of the single decision: may the caller do *action*?

    Composes tenant isolation (absolute), live grants, and the pipeline's
    tags. Unknown actions and cross-tenant targets are always denied.
    """
    from shared_utilities import get_current_context

    ctx = get_current_context()

    if action not in PIPELINE_ACTIONS:
        return False

    # Tenant isolation — absolute, before any grant is consulted.
    if not ctx.tenant_id or pipeline.tenant_id != ctx.tenant_id:
        return False

    # Team-scope boundary: grants on a team-scoped pipeline
    # take effect ONLY for members of the owning team. Non-members are
    # denied regardless of their grants. Scopes are boundaries on grant
    # reach, not access conferrals — membership alone confers nothing,
    # but without membership the grants can't reach.
    pipeline_team_id = getattr(pipeline, "team_id", None)
    if pipeline_team_id:
        caller_teams = set(getattr(ctx, "teams", None) or [])
        if pipeline_team_id not in caller_teams:
            return False

    # Service-principal path (the templates import engine's create/activate/
    # rollback calls): the grant subject (a user's permission sets) does
    # not exist for a service, and ``user_id``/``teams`` arrive empty — so the
    # grants read below would fail closed on EVERY service call. Found live:
    # every imported pipeline landed created_inactive because the activate
    # (deploy) call was refused here. The service's authority is the context's
    # effective permission set — the authorizer already computed it as the
    # service ceiling ∩ the on-behalf-of actor's permissions, so this branch
    # can never exceed what the acting user could do by hand. Only the actions
    # a service flow performs are mapped; the rest stay denied (fail closed).
    # The team-scope boundary above applies to a service call too. It sees the teams an
    # on-behalf-of service relayed (``X-On-Behalf-Of-Teams``); a call that relays none carries
    # no membership, so a team-scoped pipeline stays refused.
    if getattr(ctx, "principal_type", "user") == "service":
        required = _SERVICE_ACTION_PERMISSIONS.get(action)
        if required is None:
            return False
        return permission_granted(set(getattr(ctx, "permissions", None) or []), required)

    tags = list(getattr(pipeline, "tags", []) or [])

    if _avp_enabled():
        decisions = _avp_batch_decisions(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            action=action,
            pipelines=[(pipeline.pipeline_id, tags)],
        )
        return decisions.get(pipeline.pipeline_id, False)

    teams = list(getattr(ctx, "teams", None) or [])
    grants = load_pipeline_grants(
        ctx.tenant_id, ctx.user_id, teams, getattr(ctx, "member_role", "") or None
    )
    return grants_allow(grants, action, pipeline.pipeline_id, tags)


def authorize(action: str, pipeline: Pipeline | Any) -> None:
    """THE decision point: raise ``ForbiddenError`` (403) unless allowed.

    Usage (every pipeline surface, including view)::

        pipeline = repo.get(ctx.tenant_id, pipeline_id)
        if not pipeline:
            raise NotFoundError(...)
        authorize("edit", pipeline)
    """
    if not is_authorized(action, pipeline):
        from shared_utilities import get_current_context

        ctx = get_current_context()
        logger.warning(
            "Pipeline action denied",
            extra={
                "action": action,
                "pipeline_id": getattr(pipeline, "pipeline_id", "unknown"),
                "tenant_id": ctx.tenant_id,
                "user_id": ctx.user_id,
            },
        )
        raise ForbiddenError(f"Access denied: no grant for pipelines action '{action}'")


def _fetch_pipeline(tenant_id: str, pipeline_id: str) -> Any:
    """Tenant-scoped pipeline load for :func:`authorize_pipeline_id`.

    Module-level seam (looked up as a global at call time) so tests can patch
    the fetch without a live table.
    """
    from infra.repositories import PipelineRepository

    repo = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return repo.get(tenant_id, pipeline_id)


def authorize_pipeline_id(action: str, tenant_id: str, pipeline_id: str) -> Any:
    """Resolve a pipeline by id then :func:`authorize` — for execution routes.

    Execution-scoped surfaces (abort/redrive/resume/retry) hold only a
    ``pipeline_id``; this helper loads the pipeline row (tenant-scoped get, so
    cross-tenant ids resolve to nothing) and asks the same single decision.
    Returns the pipeline on success so callers can reuse it.

    Raises:
        NotFoundError: When the pipeline does not exist in this tenant.
        ForbiddenError: When no grant allows the action.
    """
    from shared_utilities.exceptions import NotFoundError

    pipeline = _fetch_pipeline(tenant_id, pipeline_id)
    if not pipeline:
        raise NotFoundError(f"Pipeline {pipeline_id} not found")
    authorize(action, pipeline)
    return pipeline


# ---------------------------------------------------------------------------
# Agent-launch filter (golden path) — the agent-trigger allowlist + fallback
# ---------------------------------------------------------------------------

#: Node type of the trigger that gates agent-launched runs.
AGENT_TRIGGER_NODE_TYPE = "agent-trigger"

#: Tenant-level permission a user must hold to launch a workflow via the agent
#: when the agent-trigger declares no explicit allowlist.
AGENT_LAUNCH_PERMISSION = "pipelines:execute"


def find_agent_trigger(pipeline: Pipeline | Any) -> Any | None:
    """Return the pipeline's ``agent-trigger`` node, or ``None``.

    A pipeline is agent-launchable only when its graph carries an agent-trigger
    node — the presence of that node is what makes "launch via the interface
    agent" a valid entry point at all.
    """
    configuration = getattr(pipeline, "configuration", None)
    if configuration is None:
        return None
    for node in getattr(configuration, "nodes", []) or []:
        if getattr(node, "node_type", None) == AGENT_TRIGGER_NODE_TYPE:
            return node
    return None


def _agent_trigger_allowlist(trigger_node: Any) -> tuple[list[str], list[str]]:
    """Extract ``(allowedTeams, allowedUsers)`` from the agent-trigger config."""
    config = getattr(trigger_node, "configuration", None) or {}
    teams = config.get("allowedTeams") or config.get("allowed_teams") or []
    users = config.get("allowedUsers") or config.get("allowed_users") or []
    teams = [str(t) for t in teams] if isinstance(teams, list) else []
    users = [str(u) for u in users] if isinstance(users, list) else []
    return teams, users


def can_launch_via_agent(
    pipeline: Pipeline | Any,
    *,
    user_id: str | None = None,
    teams: list[str] | None = None,
    permissions: list[str] | None = None,
) -> bool:
    """May the launching user run *pipeline* through the interface agent?

    Golden-path filter (agent-launch-workflows):

    1. **Tenant isolation** — absolute, as everywhere (cross-tenant → deny).
    2. **Must be agent-launchable** — the graph must carry an agent-trigger.
    3. **Allowlist (when declared)** — if the agent-trigger names any
       ``allowedTeams`` and/or ``allowedUsers``, allow iff the user's
       ``user_id`` is in ``allowedUsers`` **or** one of the user's teams is
       in ``allowedTeams``. A declared-but-unmatched user is denied.
    4. **Fallback (no allowlist)** — when the agent-trigger names neither, fall
       back to the tenant-level ``pipelines:execute`` permission the user holds.

    User scope (``user_id`` / ``teams`` / ``permissions``) defaults to the
    request context, but callers on the **service-principal** path (the agent
    Gateway, where ``ctx`` is ``agents-runtime`` rather than the human) MUST
    pass the launching user's identity explicitly — reconstructed from the
    interceptor-injected ``X-User-ID`` / ``X-User-Groups`` / ``X-User-Permissions``
    headers — or the allowlist/fallback would evaluate the service, not the user.

    Deliberately separate from :func:`is_authorized` (grant/AVP for the
    canonical ``trigger`` action): the agent-launch surface has its own
    product-defined allowlist semantics. Tenant isolation always uses the
    request context's tenant (the authoritative boundary).
    """
    from shared_utilities import get_current_context

    ctx = get_current_context()

    # Tenant isolation — absolute, always the request context's tenant.
    if not ctx.tenant_id or getattr(pipeline, "tenant_id", None) != ctx.tenant_id:
        return False

    trigger_node = find_agent_trigger(pipeline)
    if trigger_node is None:
        return False

    # Resolve the launching user's scope: explicit args (service-principal
    # path) win, else the request context (direct human caller).
    eff_user_id = user_id if user_id is not None else ctx.user_id
    eff_teams = teams if teams is not None else (getattr(ctx, "teams", None) or [])
    eff_permissions = (
        permissions if permissions is not None else (getattr(ctx, "permissions", None) or [])
    )

    allowed_teams, allowed_users = _agent_trigger_allowlist(trigger_node)

    if allowed_teams or allowed_users:
        if eff_user_id and eff_user_id in set(allowed_users):
            return True
        return bool(set(eff_teams) & set(allowed_teams))

    # No allowlist → tenant-level execute permission is the gate.
    from shared_utilities.permissions import permission_granted

    return permission_granted(eff_permissions, AGENT_LAUNCH_PERMISSION)
