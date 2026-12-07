"""S3 Vectors service routes — health, preset tools, and a bounded read-only query.

Mirrors the OpenSearch and Neptune console routes, with one deliberate difference:
there is **no free-form path**. The OpenSearch console forwards arbitrary REST
requests and the Neptune console arbitrary openCypher, so both must classify a
command as mutating and gate it behind ``PLATFORM_CONSOLE_ALLOW_MUTATIONS``. S3
Vectors here exposes a closed set of read operations — list, describe, sample, and a
nearest-neighbour query — none of which reach a mutating API, so there is nothing to
classify and no flag to honour. Commands are still audited, because "who looked at
which vectors" is worth the same record as "who ran which query".

No return annotations on the route functions, deliberately — see the note in
``routes/observability.py``: the resolver validates responses against the annotation
and ``json_response`` returns a Powertools ``Response``, so annotating produces a 422
after the handler has done its work.
"""

import time

from handler import app, tracer
from services import audit, s3vectors_console
from services._common import elapsed_ms

from auth import require_platform_admin
from models import PresetRunRequest, S3VectorsQueryRequest
from shared_utilities import json_response, parse_request_body

_SERVICE = "s3vectors"


@app.get("/platform/services/s3vectors/health")
@tracer.capture_method
def get_s3vectors_health():
    """Return the S3 Vectors bucket health summary."""
    require_platform_admin()
    return json_response(data=s3vectors_console.health_summary(), convert_case=False)


@app.get("/platform/services/s3vectors/tools")
@tracer.capture_method
def list_s3vectors_tools():
    """List the available S3 Vectors preset diagnostic tools."""
    require_platform_admin()
    return json_response(data={"tools": s3vectors_console.list_presets()}, convert_case=False)


@app.get("/platform/services/s3vectors/indexes")
@tracer.capture_method
def list_s3vectors_indexes():
    """Every vector index in the deployment's bucket — the console's index list.

    A GET so the UI can fetch it on mount and cache it, unlike the equivalent preset
    which is a POST returning raw upstream JSON. Both exist on purpose: this is what
    the page navigates, the preset is what an operator reads.
    """
    require_platform_admin()
    return json_response(data=s3vectors_console.indexes_payload(), convert_case=False)


@app.get("/platform/services/s3vectors/indexes/<index>")
@tracer.capture_method
def describe_s3vectors_index(index: str):
    """One index's geometry — dimension, distance metric, data type."""
    require_platform_admin()
    return json_response(data=s3vectors_console.index_detail_payload(index), convert_case=False)


@app.post("/platform/services/s3vectors/tools/<tool_id>")
@tracer.capture_method
def run_s3vectors_tool(tool_id: str):
    """Run a read-only S3 Vectors preset tool."""
    require_platform_admin()
    req = parse_request_body(app, PresetRunRequest)
    params = req.parameters or {}

    start = time.perf_counter()
    result = s3vectors_console.run_preset(tool_id, params)
    audit.record_command(
        service=_SERVICE,
        command_type="preset",
        summary=f"tool={tool_id}",
        outcome="executed",
        duration_ms=elapsed_ms(start),
        mutation=False,
    )
    return json_response(data=result, convert_case=False)


@app.post("/platform/services/s3vectors/query")
@tracer.capture_method
def run_s3vectors_query():
    """Nearest neighbours in one index, by an existing vector key or a raw vector.

    A POST because the query carries a body (a key, a filter, possibly a vector), not
    because it writes anything — the underlying call is ``QueryVectors``, which is a
    read. It is audited on the same path as the presets.
    """
    require_platform_admin()
    req = parse_request_body(app, S3VectorsQueryRequest)

    start = time.perf_counter()
    result = s3vectors_console.query_index(
        index=req.index,
        top_k=req.top_k,
        key=req.key,
        vector=req.vector,
        query_filter=req.filter,
    )
    audit.record_command(
        service=_SERVICE,
        command_type="query",
        summary=(f"index={req.index} topK={req.top_k} by={'key' if req.key else 'vector'}"),
        outcome="executed" if result.get("ok") else "error",
        duration_ms=elapsed_ms(start),
        mutation=False,
    )
    return json_response(data=result, convert_case=False)
