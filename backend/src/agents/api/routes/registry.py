"""registry routes: agents, versions, skills and model profiles.

Every route runs on the Fabric registry services over the Fabric
repositories, with bodies (docs/api/agents.yaml). An agent or skill lives in
its owner's partition: the caller's tenant, or the platform for a platform item
such as the seeded interface agent; another tenant's item is
not found.

Owner checks are the services'. They compare
exact permission names, so the route expands the caller's grants, wildcards
included, into the names they satisfy with ``permission_granted``, which keeps
the platform carve-out: a tenant ``*:*`` never grants ``platform.agents:manage``.

Creates, publishes and retires write their event in the same transaction as
the state change, and every POST takes an Idempotency-Key.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import UTC, datetime
from typing import Any

from domain.agents_registry import AgentRegistryService
from domain.errors import (
    FabricError,
    FabricErrorCode,
    NotFoundError,
    SharedErrorCode,
    UnprocessableError,
)
from domain.models import FabricAgentStatus, OutboxRecord, OwnerScope
from domain.models_registry import ModelRegistryService
from domain.skills_registry import SkillCaller, SkillRegistryService, visible_to
from domain.versioning import version_sort_key
from handler import app, tracer
from infra.fabric_repositories import (
    AgentRegistryRepository,
    IdempotencyRepository,
    ModelRegistryRepository,
    SkillRegistryRepository,
)

from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
)
from shared_utilities.api_helpers import to_snake_case_dict
from shared_utilities.permissions import permission_granted

TABLE_NAME = os.environ.get("AGENTS_TABLE_NAME", "")
SCHEMA_VERSION = "2.0.0"

#: The exact names the registry services check.
_CHECKED_PERMISSIONS = (
    "platform.agents:manage",
    "agents:manage",
    "agents:create",
    "agents:delete",
    "skills:create",
    "skills:edit",
    "skills:delete",
    "agents.servers:create",
    "agents.servers:edit",
    "agents.servers:delete",
)


# --------------------------------------------------------------------- helpers


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _permissions(ctx: Any) -> set[str]:
    granted = list(getattr(ctx, "permissions", []) or [])
    return {name for name in _CHECKED_PERMISSIONS if permission_granted(granted, name)}


def _body() -> dict[str, Any]:
    raw = app.current_event.json_body
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR, "the request body must be a JSON object"
        )
    return to_snake_case_dict(raw)


def _query() -> dict[str, str]:
    return app.current_event.query_string_parameters or {}


def _event(ctx: Any, detail_type: str, *, tenant_id: str, **fields: Any) -> OutboxRecord:
    """A event on DetailBase, as an outbox row."""
    event_id = str(uuid.uuid4())
    now = _now()
    detail = {
        "tenant_id": tenant_id,
        "event_id": event_id,
        "correlation_id": getattr(ctx, "correlation_id", "") or event_id,
        "performed_by": ctx.user_id,
        "schema_version": SCHEMA_VERSION,
        "occurred_at": now,
        **fields,
    }
    return OutboxRecord(
        event_id=event_id,
        tenant_id=tenant_id,
        detail_type=detail_type,
        detail=detail,
        correlation_ids={"correlation_id": detail["correlation_id"]},
        performed_by=ctx.user_id,
        created_at=now,
    )


def _event_tenant(owner_scope: Any, tenant_id: str) -> str:
    """DetailBase tenant_id: the resource's tenant, SYSTEM for a platform item."""
    scope = getattr(owner_scope, "value", owner_scope)
    return "SYSTEM" if scope == "platform" else tenant_id


def _idempotent(ctx: Any, route: str, body: dict[str, Any], produce) -> tuple[dict[str, Any], int]:
    """Run ``produce`` once per Idempotency-Key.

    A repeat with the same body answers the stored result; with a different
    body it is 409 IDEMPOTENCY_MISMATCH; while the first is still running it is
    a retryable 503. A refused request releases the key, so a corrected retry
    can use it.
    """
    headers = {k.lower(): v for k, v in (app.current_event.headers or {}).items()}
    key = headers.get("idempotency-key") or ""
    if not 8 <= len(key) <= 128:
        raise FabricError(
            SharedErrorCode.VALIDATION_ERROR,
            "this POST needs an Idempotency-Key of 8 to 128 characters",
        )
    ledger = IdempotencyRepository(TABLE_NAME)
    scope = f"{ctx.tenant_id}|{ctx.user_id}|{route}"
    request_hash = hashlib.sha256(
        json.dumps(body, sort_keys=True, default=str).encode()
    ).hexdigest()
    record = ledger.get(scope, key)
    if record is not None:
        if record.get("request_hash") != request_hash:
            raise FabricError(
                FabricErrorCode.IDEMPOTENCY_MISMATCH, "same key, different request body"
            )
        if record.get("status") == "completed":
            stored = record.get("result") or {}
            return stored.get("body", {}), int(stored.get("status", 201))
        raise FabricError(
            SharedErrorCode.SERVICE_UNAVAILABLE,
            "the first request with this key is still in progress",
            retryable=True,
        )
    ledger.put_in_progress(scope, key, tenant_id=ctx.tenant_id, request_hash=request_hash)
    try:
        answer, status = produce()
    except Exception:
        ledger.release(scope, key)
        raise
    ledger.complete(
        scope, key, request_hash=request_hash, result={"body": answer, "status": status}
    )
    return answer, status


# ----------------------------------------------------------------------- views


def _agent_view(agent: Any) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": agent.agent_id,
        "ownerScope": getattr(agent.owner_scope, "value", agent.owner_scope),
        "displayName": agent.display_name,
        "capabilities": list(agent.capabilities),
        "defaultVersion": agent.default_version,
        "status": getattr(agent.status, "value", agent.status),
        "systemManaged": agent.system_managed,
    }
    summary = agent.model_summary or None
    if summary:
        view["modelSummary"] = {
            k: v
            for k, v in summary.items()
            if v is not None and k in ("allActiveChatProfiles", "modelProfileCount")
        }
    return view


def _supported_models_view(supported: Any) -> Any:
    if isinstance(supported, dict) and "model_profile_ids" in supported:
        return {"modelProfileIds": list(supported["model_profile_ids"])}
    return supported


def _agent_version_view(version: Any) -> dict[str, Any]:
    limits = version.limits
    return {
        "version": version.version,
        "digest": version.digest,
        "instructions": version.instructions,
        "promptRefs": list(version.prompt_refs),
        "skillRefs": [
            {"skillId": ref.get("skill_id", ref.get("skillId")), "version": ref.get("version")}
            for ref in version.skill_refs
        ],
        "directToolIds": list(version.direct_tool_ids),
        "supportedModels": _supported_models_view(version.supported_models),
        "defaultModelProfileId": version.default_model_profile_id,
        "acceptsUserSuppliedTools": version.accepts_user_supplied_tools,
        "retrievalPolicy": version.retrieval_policy,
        "limits": {
            "maxInvocations": limits.max_invocations,
            "maxDurationSeconds": limits.max_duration_seconds,
            "maxDelegationDepth": limits.max_delegation_depth,
        },
        **({"releaseNotes": version.release_notes} if version.release_notes else {}),
    }


def _skill_view(skill: Any) -> dict[str, Any]:
    return {
        "id": skill.skill_id,
        "ownerScope": getattr(skill.owner_scope, "value", skill.owner_scope),
        "teamId": skill.team_id,
        "name": skill.name,
        "status": getattr(skill.status, "value", skill.status),
        "defaultVersion": skill.default_version,
        "description": skill.description,
        "requestedToolIds": list(skill.requested_tool_ids),
    }


def _skill_version_view(version: Any, name: str = "") -> dict[str, Any]:
    from domain.skill_md import warnings

    return {
        "version": version.version,
        "digest": version.digest,
        **({"name": name} if name else {}),
        "description": version.description,
        "instructions": version.instructions,
        "references": list(version.references),
        "requestedToolIds": list(version.requested_tool_ids),
        "license": version.license,
        "compatibility": version.compatibility,
        "metadata": dict(version.metadata),
        "warnings": warnings(version.instructions),
    }


def _raw_metadata() -> Any:
    """``metadata`` as sent: its keys are the author's, not to be re-cased."""
    raw = app.current_event.json_body
    return raw.get("metadata") if isinstance(raw, dict) else None


def _model_view(profile: Any, *, operator: bool, restricted: int | None = None) -> dict[str, Any]:
    view = {
        "id": profile.model_profile_id,
        "displayName": profile.display_name,
        "providerModelId": profile.provider_model_id,
        "fallbackProviderModelIds": list(profile.fallback_provider_model_ids),
        "modalities": list(profile.modalities),
        "chat": profile.chat,
        "status": getattr(profile.status, "value", profile.status),
    }
    if operator and restricted is not None:
        view["restrictedTenantCount"] = restricted  # A12: operators only
    return view


# ---------------------------------------------------------------------- agents


def _prompt_resolver(tenant_id: str):
    """The copy made at publish, from the projection and a prompts read."""
    from domain.prompt_projection import PromptResolver
    from infra.fabric_repositories import PromptTemplateRefRepository
    from infra.prompts_client import PromptsClient

    return PromptResolver(
        projection=PromptTemplateRefRepository(TABLE_NAME),
        prompts=PromptsClient(),
        tenant_id=tenant_id,
    )


def _agents(ctx: Any) -> tuple[AgentRegistryRepository, AgentRegistryService]:
    repo = AgentRegistryRepository(TABLE_NAME, tenant_id=ctx.tenant_id)
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    return repo, AgentRegistryService(
        repo,
        clock=_now,
        deployment_region=region,
        prompts=_prompt_resolver(ctx.tenant_id),
    )


def _require_agent(repo: AgentRegistryRepository, agent_id: str) -> Any:
    agent = repo.get_agent(agent_id)
    if agent is None:
        raise NotFoundError(f"unknown agent {agent_id}")
    return agent


@app.get("/agents")
@tracer.capture_method
def list_agents():
    """AgentList: the tenant's agents and the platform's."""
    ctx = get_current_context()
    repo, _ = _agents(ctx)
    agents = sorted(repo.list_agents(), key=lambda a: (a.display_name.lower(), a.agent_id))
    return paginated_response([_agent_view(a) for a in agents], convert_case=False)


@app.post("/agents")
@tracer.capture_method
def create_agent():
    """Agent create: platform or tenant owner, status draft."""
    ctx = get_current_context()
    body = _body()
    for field in ("owner_scope", "display_name"):
        if not body.get(field):
            raise UnprocessableError(f"{field} is required", field=field)

    def produce():
        repo, service = _agents(ctx)
        scope = body["owner_scope"]
        outbox = _event(
            ctx,
            "AgentCreated",
            tenant_id=_event_tenant(scope, ctx.tenant_id),
            owner_scope=scope,
            agent_id="",
        )

        def with_id(item: dict[str, Any]) -> OutboxRecord:
            detail = {**outbox.detail, "agent_id": item["agent_id"]}
            return outbox.model_copy(update={"detail": detail})

        with repo.emitting(with_id):
            agent = service.create_agent(
                owner_scope=scope,
                owner_tenant_id=ctx.tenant_id,
                display_name=body["display_name"],
                capabilities=body.get("capabilities"),
                permissions=_permissions(ctx),
            )
        return _agent_view(agent), 201

    answer, status = _idempotent(ctx, "POST /agents", body, produce)
    return json_response(answer, status_code=status, convert_case=False)


@app.get("/agents/<agent_id>")
@tracer.capture_method
def get_agent(agent_id: str):
    ctx = get_current_context()
    repo, _ = _agents(ctx)
    return json_response(_agent_view(_require_agent(repo, agent_id)), convert_case=False)


@app.patch("/agents/<agent_id>")
@tracer.capture_method
def update_agent(agent_id: str):
    """AgentPatch; refused for a system-managed agent."""
    ctx = get_current_context()
    body = _body()
    repo, service = _agents(ctx)
    _require_agent(repo, agent_id)
    agent = service.update_agent(
        agent_id,
        permissions=_permissions(ctx),
        display_name=body.get("display_name"),
        capabilities=body.get("capabilities"),
        status=body.get("status"),
    )
    return json_response(_agent_view(agent), convert_case=False)


@app.delete("/agents/<agent_id>")
@tracer.capture_method
def delete_agent(agent_id: str):
    """Retire the agent and emit AgentDeleted."""
    ctx = get_current_context()
    repo, service = _agents(ctx)
    agent = _require_agent(repo, agent_id)
    if agent.status is FabricAgentStatus.RETIRED:
        return no_content_response()
    outbox = _event(
        ctx,
        "AgentDeleted",
        tenant_id=_event_tenant(agent.owner_scope, ctx.tenant_id),
        agent_id=agent_id,
    )
    with repo.emitting(outbox):
        service.retire_agent(agent_id, permissions=_permissions(ctx))
    return no_content_response()


@app.get("/agents/<agent_id>/versions")
@tracer.capture_method
def list_agent_versions(agent_id: str):
    ctx = get_current_context()
    repo, _ = _agents(ctx)
    _require_agent(repo, agent_id)
    versions = sorted(
        repo.list_versions(agent_id), key=lambda v: version_sort_key(v.version), reverse=True
    )
    return paginated_response([_agent_version_view(v) for v in versions], convert_case=False)


@app.get("/agents/<agent_id>/versions/<version>")
@tracer.capture_method
def get_agent_version(agent_id: str, version: str):
    ctx = get_current_context()
    repo, _ = _agents(ctx)
    _require_agent(repo, agent_id)
    found = repo.get_version(agent_id, version)
    if found is None:
        raise NotFoundError(f"agent {agent_id} has no version {version}")
    return json_response(_agent_version_view(found), convert_case=False)


@app.post("/agents/<agent_id>/versions")
@tracer.capture_method
def publish_agent_version(agent_id: str):
    """Publish an immutable version."""
    ctx = get_current_context()
    body = _body()
    if not body.get("instructions"):
        raise UnprocessableError("instructions are required", field="instructions")

    def produce():
        repo, service = _agents(ctx)
        agent = _require_agent(repo, agent_id)
        tenant = _event_tenant(agent.owner_scope, ctx.tenant_id)

        def published(item: dict[str, Any]) -> OutboxRecord:
            return _event(
                ctx,
                "AgentVersionPublished",
                tenant_id=tenant,
                agent_id=agent_id,
                version=str(item["version"]),
                digest=str(item["digest"]),
            )

        with repo.emitting(published):
            version = service.publish_version(
                agent_id, body, published_by=ctx.user_id, permissions=_permissions(ctx)
            )
        return _agent_version_view(version), 201

    answer, status = _idempotent(ctx, f"POST /agents/{agent_id}/versions", body, produce)
    return json_response(answer, status_code=status, convert_case=False)


@app.put("/agents/<agent_id>/default-version")
@tracer.capture_method
def set_agent_default_version(agent_id: str):
    """DefaultVersion: the agent becomes active on its new default."""
    ctx = get_current_context()
    body = _body()
    if not body.get("version"):
        raise UnprocessableError("version is required", field="version")
    repo, service = _agents(ctx)
    _require_agent(repo, agent_id)
    agent = service.set_default_version(
        agent_id, str(body["version"]), permissions=_permissions(ctx)
    )
    return json_response(_agent_view(agent), convert_case=False)


# ---------------------------------------------------------------------- skills


def _skill_caller(ctx: Any) -> SkillCaller:
    return SkillCaller(
        user_id=str(getattr(ctx, "user_id", "") or ""),
        permissions=_permissions(ctx),
        team_ids=[str(t) for t in (getattr(ctx, "teams", None) or [])],
    )


def _owner_switches(tenant_id: str):
    """The tenant's owner/kind switches, read once per request."""
    from domain.policy import PolicyService
    from infra.fabric_repositories import PolicyRepository

    policy = PolicyService(PolicyRepository(TABLE_NAME), clock=_now, models=None)
    cache: dict[tuple[str, str], bool] = {}

    def allowed(owner: str, kind: str) -> bool:
        if (owner, kind) not in cache:
            cache[(owner, kind)] = policy.owner_kind_allowed(tenant_id, owner, kind)
        return cache[(owner, kind)]

    return allowed


def _team_admin(tenant_id: str):
    """An authorization decision, so a point read of the Teams row. A failure raises 503, never allows."""

    def check(team_id: str, user_id: str) -> bool:
        from infra.team_rows import TeamRows

        return TeamRows().is_team_admin(tenant_id=tenant_id, team_id=team_id, user_id=user_id)

    return check


def _skills(ctx: Any) -> tuple[SkillRegistryRepository, SkillRegistryService]:
    repo = SkillRegistryRepository(TABLE_NAME, tenant_id=ctx.tenant_id)
    return repo, SkillRegistryService(
        repo,
        clock=_now,
        team_admin=_team_admin(ctx.tenant_id),
        owner_kind_allowed=_owner_switches(ctx.tenant_id),
        prompts=_prompt_resolver(ctx.tenant_id),
    )


def _require_skill(repo: SkillRegistryRepository, skill_id: str, ctx: Any = None) -> Any:
    """The skill, or 404 when it does not exist or the caller does not see it."""
    skill = repo.get_skill(skill_id)
    if skill is None or (ctx is not None and not visible_to(skill, _skill_caller(ctx))):
        raise NotFoundError(f"unknown skill {skill_id}")
    return skill


@app.get("/agents/skills")
@tracer.capture_method
def list_skills():
    """SkillList, filterable by ownerScope and teamId."""
    ctx = get_current_context()
    params = _query()
    repo, _ = _skills(ctx)
    caller = _skill_caller(ctx)
    skills = [s for s in repo.list_skills() if visible_to(s, caller)]
    if params.get("ownerScope"):
        skills = [
            s
            for s in skills
            if getattr(s.owner_scope, "value", s.owner_scope) == params["ownerScope"]
        ]
    if params.get("teamId"):
        skills = [s for s in skills if s.team_id == params["teamId"]]
    skills.sort(key=lambda s: (s.name.lower(), s.skill_id))
    return paginated_response([_skill_view(s) for s in skills], convert_case=False)


@app.post("/agents/skills")
@tracer.capture_method
def create_skill():
    """Skill create: platform, tenant, team or user owner."""
    ctx = get_current_context()
    body = _body()
    if not body.get("owner_scope"):
        raise UnprocessableError("owner_scope is required", field="ownerScope")
    if not body.get("name") and not body.get("skill_md"):
        raise UnprocessableError("name, or a skillMd to import, is required", field="name")
    try:
        scope = OwnerScope(body["owner_scope"])
    except ValueError as exc:
        raise UnprocessableError("ownerScope is not an owner scope", field="ownerScope") from exc

    def produce():
        repo, service = _skills(ctx)
        outbox = _event(
            ctx,
            "SkillCreated",
            tenant_id=_event_tenant(scope, ctx.tenant_id),
            owner_scope=scope.value,
            skill_id="",
        )

        def with_id(item: dict[str, Any]) -> OutboxRecord:
            return outbox.model_copy(
                update={"detail": {**outbox.detail, "skill_id": item["skill_id"]}}
            )

        if body.get("skill_md"):
            with repo.emitting(with_id):
                skill, _version = service.import_skill(
                    owner_scope=scope,
                    tenant_id=ctx.tenant_id,
                    skill_md=str(body["skill_md"]),
                    references=body.get("references") or [],
                    team_id=body.get("team_id"),
                    caller=_skill_caller(ctx),
                )
            return _skill_view(skill), 201
        with repo.emitting(with_id):
            skill = service.create_skill(
                owner_scope=scope,
                tenant_id=ctx.tenant_id,
                name=body["name"],
                team_id=body.get("team_id"),
                caller=_skill_caller(ctx),
            )
        return _skill_view(skill), 201

    answer, status = _idempotent(ctx, "POST /agents/skills", body, produce)
    return json_response(answer, status_code=status, convert_case=False)


@app.get("/agents/skills/<skill_id>")
@tracer.capture_method
def get_skill(skill_id: str):
    ctx = get_current_context()
    repo, _ = _skills(ctx)
    return json_response(_skill_view(_require_skill(repo, skill_id, ctx)), convert_case=False)


@app.patch("/agents/skills/<skill_id>")
@tracer.capture_method
def update_skill(skill_id: str):
    """SkillPatch: set the default version. A skill's name is fixed."""
    ctx = get_current_context()
    body = _body()
    repo, service = _skills(ctx)
    _require_skill(repo, skill_id, ctx)
    if "name" in body:
        raise UnprocessableError("a skill's name is fixed at create", field="name")
    if body.get("default_version") is None:
        raise UnprocessableError("defaultVersion is required", field="defaultVersion")
    skill = service.set_default_version(
        skill_id, str(body["default_version"]), caller=_skill_caller(ctx)
    )
    return json_response(_skill_view(skill), convert_case=False)


@app.delete("/agents/skills/<skill_id>")
@tracer.capture_method
def delete_skill(skill_id: str):
    """Retire the skill and emit SkillDeleted; a retire needs no switch."""
    ctx = get_current_context()
    repo, service = _skills(ctx)
    skill = _require_skill(repo, skill_id, ctx)
    if getattr(skill.status, "value", skill.status) == "retired":
        return no_content_response()
    outbox = _event(
        ctx,
        "SkillDeleted",
        tenant_id=_event_tenant(skill.owner_scope, ctx.tenant_id),
        skill_id=skill_id,
    )
    # Its assignments go in the same write: a retired skill is never used again
    deletes, audits = _assignment_removals(ctx, "skill", skill_id)
    with repo.emitting(outbox), repo.with_extra(audits, deletes):
        service.retire_skill(skill_id, caller=_skill_caller(ctx))
    return no_content_response()


def _assignment_removals(ctx: Any, item_type: str, item_id: str):
    from infra.fabric_repositories import AssignmentRepository

    assignments = AssignmentRepository(TABLE_NAME, tenant_id=ctx.tenant_id)
    return assignments.removal_entries(
        assignments.for_item(item_type, item_id),
        performed_by=ctx.user_id,
        correlation_id=getattr(ctx, "correlation_id", None),
    )


@app.get("/agents/skills/<skill_id>/versions")
@tracer.capture_method
def list_skill_versions(skill_id: str):
    ctx = get_current_context()
    repo, _ = _skills(ctx)
    skill = _require_skill(repo, skill_id, ctx)
    versions = sorted(
        repo.list_versions(skill_id), key=lambda v: version_sort_key(v.version), reverse=True
    )
    return paginated_response(
        [_skill_version_view(v, skill.name) for v in versions], convert_case=False
    )


@app.get("/agents/skills/<skill_id>/versions/<version>/skill-md")
@tracer.capture_method
def export_skill_version(skill_id: str, version: str):
    """SkillMd: a version as SKILL.md and its reference files."""
    ctx = get_current_context()
    repo, service = _skills(ctx)
    _require_skill(repo, skill_id, ctx)
    return json_response(service.export_version(skill_id, version), convert_case=False)


@app.post("/agents/skills/<skill_id>/versions")
@tracer.capture_method
def publish_skill_version(skill_id: str):
    """Publish an immutable, behaviour-only version."""
    ctx = get_current_context()
    body = _body()
    if "metadata" in body:
        body["metadata"] = _raw_metadata()

    def produce():
        repo, service = _skills(ctx)
        skill = _require_skill(repo, skill_id, ctx)
        tenant = _event_tenant(skill.owner_scope, ctx.tenant_id)

        def published(item: dict[str, Any]) -> OutboxRecord:
            return _event(
                ctx,
                "SkillVersionPublished",
                tenant_id=tenant,
                skill_id=skill_id,
                version=str(item["version"]),
                digest=str(item["digest"]),
            )

        with repo.emitting(published):
            version = service.publish_version(
                skill_id, body, published_by=ctx.user_id, caller=_skill_caller(ctx)
            )
        return _skill_version_view(version, skill.name), 201

    answer, status = _idempotent(ctx, f"POST /agents/skills/{skill_id}/versions", body, produce)
    return json_response(answer, status_code=status, convert_case=False)


# --------------------------------------------------------------- model profiles


def _models() -> tuple[ModelRegistryRepository, ModelRegistryService]:
    repo = ModelRegistryRepository(TABLE_NAME)
    return repo, ModelRegistryService(repo, clock=_now)


def _model_changed(ctx: Any, change: str):
    """ModelProfileChanged for the profile row being written (SYSTEM tenant)."""

    def build(item: dict[str, Any]) -> OutboxRecord:
        return _event(
            ctx,
            "ModelProfileChanged",
            tenant_id="SYSTEM",
            model_profile_id=item["model_profile_id"],
            change=change,
        )

    return build


def _restricted_count(repo: ModelRegistryRepository, profile_id: str) -> int:
    tenants_with_list, in_list = repo.restricted_counts()
    return max(0, tenants_with_list - in_list.get(profile_id, 0))


@app.get("/agents/models")
@tracer.capture_method
def list_models():
    """ModelProfileList; restrictedTenantCount for operators only."""
    ctx = get_current_context()
    repo, _ = _models()
    operator = "platform.agents:manage" in _permissions(ctx)
    profiles = sorted(
        repo.list_profiles(), key=lambda p: (p.display_name.lower(), p.model_profile_id)
    )
    items = [
        _model_view(
            p,
            operator=operator,
            restricted=_restricted_count(repo, p.model_profile_id) if operator else None,
        )
        for p in profiles
    ]
    return paginated_response(items, convert_case=False)


@app.post("/agents/models")
@tracer.capture_method
def create_model():
    """Operator only. providerModelId is not checked against the catalogue."""
    ctx = get_current_context()
    body = _body()
    for field in ("display_name", "provider_model_id"):
        if not body.get(field):
            raise UnprocessableError(f"{field} is required", field=field)

    def produce():
        repo, service = _models()
        with repo.emitting(_model_changed(ctx, "added")):
            profile = service.create_profile(
                display_name=body["display_name"],
                provider_model_id=body["provider_model_id"],
                fallback_provider_model_ids=body.get("fallback_provider_model_ids"),
                modalities=body.get("modalities"),
                chat=bool(body.get("chat", True)),
                permissions=_permissions(ctx),
            )
        return _model_view(
            profile, operator=True, restricted=_restricted_count(repo, profile.model_profile_id)
        ), 201

    answer, status = _idempotent(ctx, "POST /agents/models", body, produce)
    return json_response(answer, status_code=status, convert_case=False)


@app.get("/agents/models/<model_profile_id>")
@tracer.capture_method
def get_model(model_profile_id: str):
    ctx = get_current_context()
    repo, _ = _models()
    profile = repo.get_profile(model_profile_id)
    if profile is None:
        raise NotFoundError(f"unknown model profile {model_profile_id}")
    operator = "platform.agents:manage" in _permissions(ctx)
    restricted = _restricted_count(repo, model_profile_id) if operator else None
    return json_response(
        _model_view(profile, operator=operator, restricted=restricted), convert_case=False
    )


@app.patch("/agents/models/<model_profile_id>")
@tracer.capture_method
def update_model(model_profile_id: str):
    ctx = get_current_context()
    body = _body()
    repo, service = _models()
    if repo.get_profile(model_profile_id) is None:
        raise NotFoundError(f"unknown model profile {model_profile_id}")
    with repo.emitting(_model_changed(ctx, "edited")):
        profile = service.update_profile(
            model_profile_id,
            permissions=_permissions(ctx),
            display_name=body.get("display_name"),
            fallback_provider_model_ids=body.get("fallback_provider_model_ids"),
            modalities=body.get("modalities"),
            chat=body.get("chat"),
        )
    return json_response(
        _model_view(profile, operator=True, restricted=_restricted_count(repo, model_profile_id)),
        convert_case=False,
    )


@app.delete("/agents/models/<model_profile_id>")
@tracer.capture_method
def retire_model(model_profile_id: str):
    """Retire; runs pinned to the profile keep it."""
    ctx = get_current_context()
    repo, service = _models()
    if repo.get_profile(model_profile_id) is None:
        raise NotFoundError(f"unknown model profile {model_profile_id}")
    # A retire of a retired profile writes nothing, so it emits nothing.
    with repo.emitting(_model_changed(ctx, "retired")):
        service.retire_profile(model_profile_id, permissions=_permissions(ctx))
    return no_content_response()
