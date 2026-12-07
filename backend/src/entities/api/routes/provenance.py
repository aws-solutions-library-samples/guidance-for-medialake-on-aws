"""GET /entities/representations/<representation_id>/provenance.

The exact, access-honest provenance read: the keyed representation →
its producing NodeRun (node type/version, timing) → that run's pipeline run
(pipeline identity, when) → all direct CONSUMED input representations. No
recursion into input producers — the lineage explorer (``routes/lineage_traverse.py``) owns traversal.

A producer may instead be a **model invocation** (``generated_by``): media the
agent generated has no NodeRun and no pipeline run. ``producer_kind`` says which
kind answered, and ``unknown`` is a real answer — a representation registered
directly through the API has no producer, and claiming one would be worse.

Access control:
- The whole query is gated by asset-read on the keyed representation's
  asset (deny → 403).
- Each consumed input is independently checked; an unreadable input is
  returned as an opaque ``{redacted: true}`` stub. Cardinality is always
  honest — inputs are never omitted and an unreadable input is never a
  whole-query 403.

Test executions: provenance produced by ``is_test`` runs is excluded by
default (``includeTest=true`` opts in — e.g. draft verification surfaces).
"""

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.asset_access import can_read_asset
from handler import app, tracer
from infra.provenance_gateway import ProvenanceGateway

from shared_utilities import get_current_context, json_response
from shared_utilities.api_helpers import error_response

_gateway = ProvenanceGateway()


@app.get("/entities/representations/<representation_id>/provenance")
@tracer.capture_method
def get_representation_provenance(representation_id: str):
    """Bounded provenance read for one representation.

    Query parameters:
        includeTest: "true" to include provenance from is_test runs
            (excluded by default).

    Returns:
        {representation, producedBy, pipelineRun, generatedBy, producerKind,
        inputs[]} — inputs carry either identity or an opaque
        {redacted: true} stub.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    include_test = str(params.get("includeTest", "")).lower() == "true"

    provenance = _gateway.get_representation_provenance(
        representation_id,
        tenant_id=ctx.tenant_id,
        include_test=include_test,
    )
    if provenance is None:
        raise NotFoundError(f"Representation {representation_id} not found")

    # Whole-query gate: asset-read on the keyed representation's asset.
    if not can_read_asset(ctx, provenance.representation.asset_id):
        return error_response(
            403, "FORBIDDEN", "Not authorized to read this representation's asset"
        )

    # Per-input access honesty: unreadable inputs become opaque redacted
    # stubs — never omitted, never a whole-query failure.
    inputs = []
    for item in provenance.inputs:
        if item.asset_id and can_read_asset(ctx, item.asset_id):
            inputs.append(item.to_dict())
        else:
            inputs.append({"redacted": True})

    produced_by = None
    if provenance.produced_by is not None:
        produced_by = {
            "node_run_id": provenance.produced_by.node_run_id,
            "node_id": provenance.produced_by.node_id,
            "node_version": provenance.produced_by.node_version,
            "node_instance_id": provenance.produced_by.node_instance_id,
            "status": provenance.produced_by.status,
            "started_at": provenance.produced_by.started_at,
            "completed_at": provenance.produced_by.completed_at,
            "is_test": provenance.produced_by.is_test,
        }

    pipeline_run = None
    if provenance.pipeline_run is not None:
        pipeline_run = {
            "pipeline_run_id": provenance.pipeline_run.pipeline_run_id,
            "pipeline_id": provenance.pipeline_run.pipeline_id,
            "manifest_digest": provenance.pipeline_run.manifest_digest,
            "pipeline_version": provenance.pipeline_run.pipeline_version,
            "draft_id": provenance.pipeline_run.draft_id,
        }

    generated_by = None
    if provenance.generated_by is not None:
        generated_by = {
            "job_id": provenance.generated_by.job_id,
            "provider": provenance.generated_by.provider,
            "model_id": provenance.generated_by.model_id,
            "invocation_type": provenance.generated_by.invocation_type,
            # Included deliberately. For generated media the prompt IS the
            # provenance: the input was an instruction rather than another asset,
            # and omitting it leaves the answer "a model made this" with no way to
            # see what from.
            "prompt": provenance.generated_by.prompt,
            "started_at": provenance.generated_by.started_at,
            "completed_at": provenance.generated_by.completed_at,
        }

    return json_response(
        data={
            "representation": {
                "representation_id": provenance.representation.representation_id,
                "asset_id": provenance.representation.asset_id,
                "purposes": provenance.representation.purposes,
            },
            "produced_by": produced_by,
            "pipeline_run": pipeline_run,
            "generated_by": generated_by,
            # Saves the caller re-deriving which of the two producer fields
            # answered, and names the third case honestly.
            "producer_kind": provenance.producer_kind,
            "inputs": inputs,
        }
    )
