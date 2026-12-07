"""Tool catalogue and interface-agent overlay routes.

These stay on today's handlers in the change. The skill registry routes
moved to ``routes/registry.py`` on the Fabric registries; the overlay checks
its skill ids there.
"""

import os
from datetime import UTC, datetime

from aws_lambda_powertools import Logger
from handler import app, tracer
from infra.fabric_repositories import (
    InterfaceOverlayRepository,
    SkillRegistryRepository,
    ToolCatalogueRepository,
)

from models import UpdateSkillOverlayRequest
from shared_utilities import (
    get_current_context,
    json_response,
    paginated_response,
    parse_request_body,
)

logger = Logger(child=True)

TABLE_NAME = os.environ.get("AGENTS_TABLE_NAME", "")


def _repo() -> InterfaceOverlayRepository:
    return InterfaceOverlayRepository(TABLE_NAME)


_TOOL_STATUSES = {"active", "quarantined", "retired", "all"}


@app.get("/agents/tools")
@tracer.capture_method
def list_tools():
    """ToolDefinitionList: the tenant's and the platform's tool rows.

    Filterable by ``serverId`` and ``status``. ``status`` defaults to
    ``active``, the tools a picker may offer; ``all`` lists every row, for
    naming a tool a version still refers to. The platform
    rows are the ``medialake-api`` catalogue that PlatformSeeder writes.
    """
    from domain.errors import UnprocessableError

    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    status = params.get("status") or "active"
    if status not in _TOOL_STATUSES:
        raise UnprocessableError("unknown tool status", details={"field": "status"})
    tools = ToolCatalogueRepository(TABLE_NAME, tenant_id=ctx.tenant_id).list_tools()
    if params.get("serverId"):
        tools = [t for t in tools if t.get("server_id") == params["serverId"]]
    if status != "all":
        tools = [t for t in tools if (t.get("status") or "active") == status]
    tools.sort(key=lambda t: t.get("tool_id", ""))
    return paginated_response([_tool_view(t) for t in tools], convert_case=False)


def _tool_view(t: dict) -> dict:
    view = {
        "id": t["tool_id"],
        "serverId": t.get("server_id", ""),
        "name": t.get("alias") or t.get("source_name") or t["tool_id"],
        "description": t.get("description", ""),
        "effectClass": t.get("effect_class"),
        "approvalNeed": t.get("approval_need"),
        "recordedEffectClass": t.get("recorded_effect_class"),
        "recordedApprovalNeed": t.get("recorded_approval_need"),
        "status": t.get("status", "active"),
        "version": str(t.get("version", "1")),
    }
    return {k: v for k, v in view.items() if v is not None}


@app.get("/agents/interface-agent/overlay")
@tracer.capture_method
def get_interface_overlay():
    """Get the Interface Agent's per-tenant skill overlay."""
    ctx = get_current_context()
    repo = _repo()
    overlay = repo.get(ctx.tenant_id)
    skill_ids = overlay.get("skill_ids", []) if overlay else []
    return json_response(
        {
            "skillIds": sorted(skill_ids),
            "updatedAt": overlay.get("updated_at") if overlay else None,
            "updatedBy": overlay.get("updated_by") if overlay else None,
        }
    )


@app.post("/agents/interface-agent/overlay")
@tracer.capture_method
def update_interface_overlay():
    """Update the Interface Agent's per-tenant skill overlay.

    Persists the tenant's overlay configuration in DDB and validates
    that all referenced skill_ids exist in the registry.
    """
    ctx = get_current_context()
    body = parse_request_body(app, UpdateSkillOverlayRequest)
    repo = _repo()

    # Load current overlay (stored as a tenant-scoped config record)
    current_overlay = repo.get(ctx.tenant_id)
    current_skills = set(current_overlay.get("skill_ids", []) if current_overlay else [])

    # Validate referenced skills exist
    skills = SkillRegistryRepository(TABLE_NAME, tenant_id=ctx.tenant_id)
    for skill_id in body.add_skill_ids or []:
        skill = skills.get_skill(skill_id)
        if not skill:
            from shared_utilities.exceptions import ValidationError

            raise ValidationError(f"Skill {skill_id} not found in registry")

    # Apply additions and removals
    for sid in body.add_skill_ids or []:
        current_skills.add(sid)
    for sid in body.remove_skill_ids or []:
        current_skills.discard(sid)

    # Persist the updated overlay

    now = datetime.now(UTC).isoformat()
    repo.put(
        ctx.tenant_id,
        {
            "skill_ids": sorted(current_skills),
            "updated_at": now,
            "updated_by": ctx.user_id,
        },
    )

    logger.info(
        "Overlay updated",
        extra={"tenant_id": ctx.tenant_id, "skill_count": len(current_skills)},
    )
    return json_response(
        {
            "skillIds": sorted(current_skills),
            "updatedAt": now,
        }
    )
