"""Neptune graph service routes — health, preset tools, and free-form console."""

import time

from handler import app, tracer
from services import audit, neptune_console
from services._common import elapsed_ms
from services.command_guard import classify_neptune_query

from auth import can_mutate, mutations_enabled, require_platform_admin
from models import NeptuneQueryRequest
from shared_utilities import json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError

_SERVICE = "neptune"


@app.get("/platform/services/neptune/health")
@tracer.capture_method
def get_neptune_health():
    """Return the Neptune graph health summary."""
    ctx = require_platform_admin()
    return json_response(data=neptune_console.health_summary(ctx.tenant_id), convert_case=False)


@app.get("/platform/services/neptune/tools")
@tracer.capture_method
def list_neptune_tools():
    """List the available Neptune preset diagnostic tools."""
    require_platform_admin()
    return json_response(data={"tools": neptune_console.list_presets()}, convert_case=False)


@app.post("/platform/services/neptune/tools/<tool_id>")
@tracer.capture_method
def run_neptune_tool(tool_id: str):
    """Run a read-only, tenant-scoped Neptune preset tool."""
    ctx = require_platform_admin()
    if not neptune_console.is_configured():
        return json_response(data=neptune_console.health_summary(ctx.tenant_id), convert_case=False)

    start = time.perf_counter()
    result = neptune_console.run_preset(tool_id, ctx.tenant_id)
    audit.record_command(
        service=_SERVICE,
        command_type="preset",
        summary=f"tool={tool_id}",
        outcome="executed" if result.get("ok") else "error",
        duration_ms=elapsed_ms(start),
        mutation=False,
    )
    return json_response(data=result, convert_case=False)


@app.post("/platform/services/neptune/query")
@tracer.capture_method
def run_neptune_query():
    """Execute a free-form openCypher query (read-only by default)."""
    ctx = require_platform_admin()
    req = parse_request_body(app, NeptuneQueryRequest)

    if not neptune_console.is_configured():
        raise ForbiddenError("Neptune is not configured for this environment")

    # Cross-tenant Neptune access is an elevated platform-plane capability.
    # Gate it on an explicit platform-console write/execute scope (via the
    # matcher), NOT ``ctx.is_admin`` — a tenant ``*:*`` must not reach
    # cross-tenant data through a principal attribute (platform carve-out).
    if req.cross_tenant and not can_mutate(ctx):
        raise ForbiddenError("Cross-tenant queries require platform administrator privileges")

    classification = classify_neptune_query(req.query)
    summary = req.query.strip().replace("\n", " ")

    start = time.perf_counter()
    if classification.is_mutation and not mutations_enabled():
        audit.record_command(
            service=_SERVICE,
            command_type="query",
            summary=summary,
            outcome="rejected",
            duration_ms=elapsed_ms(start),
            mutation=True,
        )
        raise ForbiddenError(
            "Mutating Neptune queries are disabled on the service console "
            f"({classification.reason}). This console is provisioned read-only."
        )

    tenant_id = "" if req.cross_tenant else ctx.tenant_id
    result = neptune_console.execute_query(req.query, req.parameters, tenant_id)
    audit.record_command(
        service=_SERVICE,
        command_type="query",
        summary=summary,
        outcome="executed" if result.get("ok") else "error",
        duration_ms=elapsed_ms(start),
        mutation=classification.is_mutation,
    )
    return json_response(data=result, convert_case=False)
