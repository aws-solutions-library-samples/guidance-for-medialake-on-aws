"""OpenSearch service routes — health, preset tools, and free-form console."""

import time

from handler import app, tracer
from services import audit, opensearch_console
from services._common import elapsed_ms
from services.command_guard import classify_opensearch_request

from auth import mutations_enabled, require_platform_admin
from models import OpenSearchQueryRequest, PresetRunRequest
from shared_utilities import json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError

_SERVICE = "opensearch"


@app.get("/platform/services/opensearch/health")
@tracer.capture_method
def get_opensearch_health():
    """Return the OpenSearch health summary."""
    require_platform_admin()
    return json_response(data=opensearch_console.health_summary(), convert_case=False)


@app.get("/platform/services/opensearch/tools")
@tracer.capture_method
def list_opensearch_tools():
    """List the available OpenSearch preset diagnostic tools."""
    require_platform_admin()
    return json_response(data={"tools": opensearch_console.list_presets()}, convert_case=False)


@app.post("/platform/services/opensearch/tools/<tool_id>")
@tracer.capture_method
def run_opensearch_tool(tool_id: str):
    """Run a read-only OpenSearch preset tool."""
    require_platform_admin()
    req = parse_request_body(app, PresetRunRequest)
    params = req.parameters or {}

    start = time.perf_counter()
    result = opensearch_console.run_preset(tool_id, params)
    audit.record_command(
        service=_SERVICE,
        command_type="preset",
        summary=f"tool={tool_id}",
        outcome="executed",
        duration_ms=elapsed_ms(start),
        mutation=False,
    )
    return json_response(data=result, convert_case=False)


@app.post("/platform/services/opensearch/query")
@tracer.capture_method
def run_opensearch_query():
    """Execute a free-form OpenSearch REST request (read-only by default)."""
    require_platform_admin()
    req = parse_request_body(app, OpenSearchQueryRequest)
    classification = classify_opensearch_request(req.method, req.path)
    summary = f"{req.method} {classification.normalized_path}"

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
            "Mutating OpenSearch requests are disabled on the service console "
            f"({classification.reason}). This console is provisioned read-only."
        )

    result = opensearch_console.perform_request(
        req.method, classification.normalized_path, req.body
    )
    audit.record_command(
        service=_SERVICE,
        command_type="query",
        summary=summary,
        outcome="executed" if result.get("ok") else "error",
        duration_ms=elapsed_ms(start),
        mutation=classification.is_mutation,
    )
    return json_response(data=result, convert_case=False)
