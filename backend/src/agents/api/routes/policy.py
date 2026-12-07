"""Tenant policy, restrictions, UI actions, per-chat selection and assignments.

- ``GET /agents/policy`` (agents:read) and ``PUT`` (agents:manage, If-Match):
  versioned saves, POLICY_CONFLICT, policy validation and team checks;
  each save writes TenantAgentPolicyUpdated with the changed fields in the same
  transaction.
- ``GET``/``PUT /agents/policy/restrictions``: entitlement restrictions, replaced by item.
- ``GET /agents/ui-actions``.
- ``GET``/``PUT /agents/sessions/{id}/tool-selection`` (agents:invoke, the
  chat's owner only, If-Match): SELECTION_CONFLICT; the next run pins it.
- ``GET``/``POST /agents/assignments`` and ``DELETE /agents/assignments/{id}``:
  platform rows by operators, tenant rows by tenant admins.
"""

from __future__ import annotations

import uuid
from typing import Any

from domain.errors import FabricError, NotFoundError, SharedErrorCode
from domain.models import AgentItemAssignment, OwnerScope, TenantAgentPolicy
from handler import app, tracer

from routes.registry import (
    TABLE_NAME,
    _event,
    _idempotent,
    _now,
    _permissions,
)
from shared_utilities import get_current_context, json_response, paginated_response

_POLICY_FIELDS = {
    "userServersAllowed": "user_servers_allowed",
    "teamServersAllowed": "team_servers_allowed",
    "userSkillsAllowed": "user_skills_allowed",
    "teamSkillsAllowed": "team_skills_allowed",
    "serverApprovalDefaults": "server_approval_defaults",
    "approvalRequiredActions": "approval_required_actions",
    "allowedModelProfileIds": "allowed_model_profile_ids",
    "catalogueEnablements": "catalogue_enablements",
    "tenantDenies": "tenant_denies",
    "uiActionModes": "ui_action_modes",
    "memoryEnabled": "memory_enabled",
    "pauseOnUnattended": "pause_on_unattended",
    "unattendedApproverTeamIds": "unattended_approver_team_ids",
    "highCostRunThreshold": "high_cost_run_threshold",
}


def _body() -> dict[str, Any]:
    raw = app.current_event.json_body
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR, "the request body must be a JSON object"
        )
    return raw


def _if_match() -> int:
    headers = {k.lower(): v for k, v in (app.current_event.headers or {}).items()}
    raw = str(headers.get("if-match") or "").strip().strip('"')
    if not raw.lstrip("-").isdigit():
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR,
            "If-Match must carry the version this change replaces",
            details={"field": "If-Match"},
        )
    return int(raw)


def _keep_teams(tenant_id: str):
    def keep(_tenant: str, team_ids: list[str]) -> list[str]:
        from infra.teams_client import TeamsClient

        return TeamsClient().keep_tenant_teams(tenant_id=tenant_id, teams=team_ids)

    return keep


def _policy_service(tenant_id: str):
    from domain.policy import PolicyService
    from infra.fabric_repositories import ModelRegistryRepository, PolicyRepository
    from infra.run_catalog import _ActiveChatModels

    repo = PolicyRepository(TABLE_NAME)
    return repo, PolicyService(
        repo,
        clock=_now,
        models=_ActiveChatModels(ModelRegistryRepository(TABLE_NAME)),
        keep_teams=_keep_teams(tenant_id),
        external_catalog=_ExternalCatalog(),
    )


class _ExternalCatalog:
    """The Media Lake tools entitled to the tenant (external clients see
    only Media Lake tools) and the agents available to it."""

    def entitled_tool_ids(self, tenant_id: str) -> set[str]:
        from infra.fabric_repositories import ToolCatalogueRepository

        rows = ToolCatalogueRepository(TABLE_NAME, tenant_id=tenant_id).list_tools()
        return {
            str(r["tool_id"])
            for r in rows
            if str(r.get("server_id") or "") == "medialake-api"
            and r.get("status", "active") == "active"
        }

    def available_agent_ids(self, tenant_id: str) -> set[str]:
        from infra.fabric_repositories import AgentRegistryRepository

        return {
            a.agent_id
            for a in AgentRegistryRepository(TABLE_NAME, tenant_id=tenant_id).list_agents()
        }


def policy_view(policy: TenantAgentPolicy) -> dict[str, Any]:
    """TenantAgentPolicy."""
    view: dict[str, Any] = {"policyVersion": policy.policy_version}
    for api, attr in _POLICY_FIELDS.items():
        value = getattr(policy, attr)
        if attr == "server_approval_defaults":
            value = {k: getattr(v, "value", v) for k, v in value.items()}
        elif attr == "approval_required_actions":
            value = [getattr(v, "value", v) for v in value]
        elif attr == "high_cost_run_threshold":
            value = None if value is None else str(value)
        view[api] = value
    ext = policy.external_clients
    clients: dict[str, Any] = {
        "enabled": ext.enabled,
        "allowedToolIds": list(ext.allowed_tool_ids),
        "allowedAgentIds": list(ext.allowed_agent_ids),
    }
    if ext.permission_cap is not None:
        clients["permissionCap"] = list(ext.permission_cap)
    view["externalClients"] = clients
    return view


# ------------------------------------------------------------------ policy


@app.get("/agents/policy")
@tracer.capture_method
def get_policy():
    ctx = get_current_context()
    _, service = _policy_service(ctx.tenant_id)
    return json_response(
        policy_view(service.get_effective_policy(ctx.tenant_id)), convert_case=False
    )


@app.put("/agents/policy")
@tracer.capture_method
def put_policy():
    ctx = get_current_context()
    body = _body()
    if_match = _if_match()
    unknown = sorted(set(body) - set(_POLICY_FIELDS) - {"policyVersion", "externalClients"})
    if unknown:
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR, "unknown policy fields", details={"fields": unknown}
        )
    changes = {_POLICY_FIELDS[k]: v for k, v in body.items() if k in _POLICY_FIELDS}
    repo, service = _policy_service(ctx.tenant_id)
    before = service.get_effective_policy(ctx.tenant_id)
    if "externalClients" in body:
        # Validated by PolicyService.
        ext = body["externalClients"]
        if not isinstance(ext, dict):
            raise FabricError(
                SharedErrorCode.UNPROCESSABLE_ENTITY,
                "externalClients must be an object",
                details={"field": "externalClients"},
            )
        if ext != policy_view(before)["externalClients"]:
            names = {
                "enabled": "enabled",
                "allowedToolIds": "allowed_tool_ids",
                "allowedAgentIds": "allowed_agent_ids",
                "permissionCap": "permission_cap",
            }
            unknown = sorted(set(ext) - set(names))
            if unknown:
                raise FabricError(
                    SharedErrorCode.VALIDATION_ERROR,
                    "unknown externalClients fields",
                    details={"fields": unknown},
                )
            changes["external_clients"] = {names[k]: v for k, v in ext.items()}

    def event(item: dict[str, Any]):
        from domain.policy import changed_fields

        after = TenantAgentPolicy.model_validate(item)
        return [
            _event(
                ctx,
                "TenantAgentPolicyUpdated",
                tenant_id=ctx.tenant_id,
                policy_version=after.policy_version,
                changed_fields=changed_fields(before, after),
            )
        ]

    from domain.errors import FabricErrorCode
    from domain.policy import PolicyConflict

    try:
        with repo.emitting(event):
            saved = service.save_policy(
                ctx.tenant_id,
                changes,
                if_match=if_match,
                permissions=_permissions(ctx),
                updated_by=ctx.user_id,
            )
    except PolicyConflict as exc:
        # error.details.current is the view of the current policy.
        raise FabricError(
            FabricErrorCode.POLICY_CONFLICT,
            "policy version conflict",
            details={"current": policy_view(exc.current)},
        ) from None
    return json_response(policy_view(saved), convert_case=False)


@app.get("/agents/policy/restrictions")
@tracer.capture_method
def list_restrictions():
    ctx = get_current_context()
    _, service = _policy_service(ctx.tenant_id)
    items = [
        {"itemType": r.item_type, "itemId": r.item_id, "allowedTeamIds": list(r.allowed_team_ids)}
        for r in service.list_restrictions(ctx.tenant_id)
    ]
    return paginated_response(items, convert_case=False)


@app.put("/agents/policy/restrictions")
@tracer.capture_method
def put_restriction():
    ctx = get_current_context()
    body = _body()
    _, service = _policy_service(ctx.tenant_id)
    r = service.put_restriction(
        ctx.tenant_id,
        item_type=str(body.get("itemType") or ""),
        item_id=str(body.get("itemId") or ""),
        allowed_team_ids=[str(t) for t in body.get("allowedTeamIds") or []],
        permissions=_permissions(ctx),
        updated_by=ctx.user_id,
    )
    return json_response(
        {"itemType": r.item_type, "itemId": r.item_id, "allowedTeamIds": list(r.allowed_team_ids)},
        convert_case=False,
    )


@app.get("/agents/ui-actions")
@tracer.capture_method
def list_ui_actions():
    from domain.policy import ui_action_list

    return paginated_response(ui_action_list(), convert_case=False)


# ------------------------------------------------------------------ per-chat selection


def _owned_session(ctx: Any, session_id: str):
    from routes import _factory

    return _factory.session_service(ctx.tenant_id).get_session(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, session_id=session_id
    )


def _selection_service(tenant_id: str):
    from domain.tool_selection import ToolSelectionService
    from infra.fabric_repositories import ToolSelectionRepository

    return ToolSelectionService(
        ToolSelectionRepository(TABLE_NAME, tenant_id=tenant_id), clock=_now
    )


@app.get("/agents/sessions/<session_id>/tool-selection")
@tracer.capture_method
def get_tool_selection(session_id: str):
    from domain.tool_selection import selection_view

    ctx = get_current_context()
    session = _owned_session(ctx, session_id)
    return json_response(
        selection_view(_selection_service(ctx.tenant_id).get(session)), convert_case=False
    )


@app.put("/agents/sessions/<session_id>/tool-selection")
@tracer.capture_method
def put_tool_selection(session_id: str):
    from domain.tool_selection import selection_view

    ctx = get_current_context()
    session = _owned_session(ctx, session_id)
    if_match = _if_match()
    _, policy = _policy_service(ctx.tenant_id)
    from infra.effective_tools_reader import chat_tool_limit_check

    saved = _selection_service(ctx.tenant_id).put(
        session,
        _body(),
        if_match=if_match,
        policy_version=policy.get_effective_policy(ctx.tenant_id).policy_version,
        limit_check=chat_tool_limit_check(
            tenant_id=ctx.tenant_id,
            table_name=TABLE_NAME,
            session=session,
            user_id=ctx.user_id,
            team_ids=[str(t) for t in (getattr(ctx, "teams", None) or [])],
        ),
    )
    return json_response(selection_view(saved), convert_case=False)


# ------------------------------------------------------------------ assignments


def _assignment_view(a: AgentItemAssignment) -> dict[str, Any]:
    return {
        "id": a.assignment_id,
        "agentId": a.agent_id,
        "itemType": a.item_type,
        "itemId": a.item_id,
        "scope": a.scope.value,
    }


def _assignments(tenant_id: str):
    from infra.fabric_repositories import AssignmentRepository

    return AssignmentRepository(TABLE_NAME, tenant_id=tenant_id)


def _scope_for(ctx: Any, body: dict[str, Any]) -> OwnerScope:
    """Platform rows by operators (every tenant), tenant rows by tenant admins."""
    perms = _permissions(ctx)
    if body.get("scope") == "platform":
        if "platform.agents:manage" not in perms:
            raise FabricError(
                SharedErrorCode.FORBIDDEN, "a platform assignment needs platform.agents:manage"
            )
        return OwnerScope.PLATFORM
    if "agents:manage" not in perms:
        raise FabricError(SharedErrorCode.FORBIDDEN, "assigning to an agent needs agents:manage")
    return OwnerScope.TENANT


@app.get("/agents/assignments")
@tracer.capture_method
def list_assignments():
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    agent_id = params.get("agentId")
    item_type, item_id = params.get("itemType"), params.get("itemId")
    repo = _assignments(ctx.tenant_id)
    if agent_id:
        rows = repo.for_agent(agent_id)
        if item_type and item_id:
            rows = [a for a in rows if a.item_type == item_type and a.item_id == item_id]
    elif item_type in ("server", "tool", "skill") and item_id:
        # One item's assignments: what a retire would remove.
        rows = repo.for_item(item_type, item_id)
    else:
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR,
            "agentId, or itemType and itemId, is required",
            details={"field": "agentId"},
        )
    rows = sorted(rows, key=lambda a: a.assignment_id)
    return paginated_response([_assignment_view(a) for a in rows], convert_case=False)


def _check_assignable_skill(ctx: Any, skill_id: str, scope: OwnerScope) -> None:
    """A platform skill at platform scope, a tenant skill at tenant scope.

    A team or personal skill needs no record, and a missing, unseen or retired
    skill cannot be assigned.
    """
    from domain.models import FabricSkillStatus
    from domain.skills_registry import SkillCaller, visible_to
    from infra.fabric_repositories import SkillRegistryRepository

    skill = SkillRegistryRepository(TABLE_NAME, tenant_id=ctx.tenant_id).get_skill(skill_id)
    caller = SkillCaller(
        user_id=str(ctx.user_id or ""),
        permissions=_permissions(ctx),
        team_ids=[str(t) for t in (getattr(ctx, "teams", None) or [])],
    )
    owner = getattr(getattr(skill, "owner_scope", None), "value", None)
    if skill is None or not visible_to(skill, caller):
        reason = "no such skill"
    elif skill.status is FabricSkillStatus.RETIRED:
        reason = "a retired skill cannot be assigned"
    elif owner in ("team", "user"):
        reason = "team and personal skills need no assignment"
    elif owner != scope.value:
        reason = f"a {owner} skill is assigned at {owner} scope"
    else:
        return
    raise FabricError(SharedErrorCode.UNPROCESSABLE_ENTITY, reason, details={"field": "itemId"})


@app.post("/agents/assignments")
@tracer.capture_method
def create_assignment():
    ctx = get_current_context()
    body = _body()
    item_type = body.get("itemType")
    if (
        item_type not in ("server", "tool", "skill")
        or not body.get("itemId")
        or not body.get("agentId")
    ):
        raise FabricError(
            SharedErrorCode.UNPROCESSABLE_ENTITY,
            "agentId, itemType (server, tool or skill) and itemId are required",
            details={"field": "itemType"},
        )

    def produce():
        scope = _scope_for(ctx, body)
        if item_type == "skill":
            _check_assignable_skill(ctx, str(body["itemId"]), scope)
        assignment = AgentItemAssignment(
            assignment_id=f"asg-{uuid.uuid4().hex[:12]}",
            tenant_id="platform" if scope is OwnerScope.PLATFORM else ctx.tenant_id,
            agent_id=str(body["agentId"]),
            item_type=item_type,
            item_id=str(body["itemId"]),
            scope=scope,
            assigned_by=ctx.user_id,
            created_at=_now(),
        )
        repo = _assignments(ctx.tenant_id)
        if not repo.put(assignment):
            existing = next(
                a
                for a in repo.for_agent(assignment.agent_id)
                if (a.item_type, a.item_id, a.scope) == (item_type, assignment.item_id, scope)
            )
            return _assignment_view(existing), 200
        return _assignment_view(assignment), 201

    answer, status = _idempotent(ctx, "POST /agents/assignments", body, produce)
    return json_response(answer, status_code=status, convert_case=False)


@app.delete("/agents/assignments/<assignment_id>")
@tracer.capture_method
def delete_assignment(assignment_id: str):
    ctx = get_current_context()
    repo = _assignments(ctx.tenant_id)
    found = repo.get(assignment_id)
    if found is None:
        raise NotFoundError("assignment not found")
    _scope_for(ctx, {"scope": found.scope.value})
    repo.delete(found)
    return json_response(None, status_code=204)
