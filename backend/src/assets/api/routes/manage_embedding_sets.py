"""EmbeddingSet routes — assets-domain provenance records.

* ``POST /assets/<asset_id>/embedding-sets`` — the prepare step registers a
  set (or deterministically supersedes its previous run; same source + model
  + sampling ⇒ same id, reset to ``pending``).
* ``POST /assets/<asset_id>/embedding-sets/<set_id>/finalize`` — the ONE
  readiness transition, written after all expected chunks are accounted for;
  a duplicate finalize is a 409, never a rewrite. Emits ``EmbeddingSetReady``
  on the transition that actually landed.
* ``GET`` list/detail for the asset surfaces.

Vector materialization is the indexes domain's; these rows carry linkage,
model/sampling provenance, readiness, and the manifest reference only.
"""

import os

from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.embedding_sets import (
    CreateEmbeddingSetRequest,
    EmbeddingSetStateError,
    FinalizeEmbeddingSetRequest,
    compute_embedding_set_id,
    validate_finalize,
)
from domain.events import EmbeddingSetReady
from handler import app, tracer
from infra.execution_verifier import PipelineExecutionVerifier
from infra.repositories import AssetRepository

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities import provenance as provenance_contract
from shared_utilities.agent_runs import verified_agent_run_for
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ConflictError
from shared_utilities.time_utils import utc_iso

_execution_verifier = PipelineExecutionVerifier()
_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))


@app.post("/assets/<asset_id>/embedding-sets")
@tracer.capture_method
def create_embedding_set(asset_id: str):
    """Register a pending EmbeddingSet (deterministic identity)."""
    ctx = get_current_context()
    body = parse_request_body(app, CreateEmbeddingSetRequest)

    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")

    embedding_set_id = compute_embedding_set_id(
        ctx.tenant_id,
        asset_id,
        body.representation_id,
        body.version,
        body.model_id,
        body.model_version,
        body.sampling,
    )
    now = utc_iso()
    record = {
        "embedding_set_id": embedding_set_id,
        "asset_id": asset_id,
        "representation_id": body.representation_id,
        "version": body.version,
        "model_id": body.model_id,
        "model_version": body.model_version,
        "sampling": body.sampling,
        "status": "pending",
        "manifest_uri": body.manifest_uri,
        "expected_chunk_count": int(body.expected_chunk_count),
        "vector_count": 0,
        "failure_reason": "",
        "execution_id": body.execution_id,
        "map_run_id": body.map_run_id,
        "created_at": now,
        "updated_at": now,
        "ready_at": "",
    }
    _repository.put_embedding_set(ctx.tenant_id, record)
    return json_response(data=record, status_code=201)


@app.post("/assets/<asset_id>/embedding-sets/<set_id>/finalize")
@tracer.capture_method
def finalize_embedding_set(asset_id: str, set_id: str):
    """Write the single readiness transition; announce it once."""
    ctx = get_current_context()
    body = parse_request_body(app, FinalizeEmbeddingSetRequest)

    record = _repository.get_embedding_set(ctx.tenant_id, asset_id, set_id)
    if record is None:
        raise NotFoundError(f"EmbeddingSet {set_id} not found on asset {asset_id}")

    try:
        validate_finalize(
            str(record.get("status", "")),
            accounted_chunk_count=int(body.accounted_chunk_count),
            expected_chunk_count=int(record.get("expected_chunk_count", 0)),
            outcome=body.status,
        )
    except EmbeddingSetStateError as exc:
        raise ConflictError(str(exc)) from exc

    now = utc_iso()
    # The ONE provenance stamp of the vector set (contract `provenance`): the
    # verified finalizing run and the embedding model's contributions. Vectors
    # reference the set (embedding_set_id) and carry no copy.
    produced_by = body.produced_by or {}
    run_id = str(produced_by.get("runId") or produced_by.get("run_id") or "") or None
    writer_run = _execution_verifier.verify(ctx.tenant_id, run_id).writer_run if run_id else None
    provenance = provenance_contract.stamp_for_write(
        principal_type=getattr(ctx, "principal_type", "user"),
        principal_id=getattr(ctx, "principal_id", "") or "",
        user_id=ctx.user_id or "",
        run_id=run_id,
        verified_writer_run=writer_run,
        contributions=produced_by.get("contributions"),
        derived_from=[{"kind": "representation", "id": str(record["representation_id"])}]
        if record.get("representation_id")
        else [],
        written_at=now,
        verified_agent_run=(
            None if run_id else verified_agent_run_for(ctx, source_service="asset-service")
        ),
    )
    transitioned = _repository.finalize_embedding_set(
        ctx.tenant_id,
        asset_id,
        set_id,
        status=body.status,
        vector_count=int(body.vector_count),
        finalized_at=now,
        failure_reason=body.failure_reason,
        provenance=provenance,
    )
    if not transitioned:
        # A concurrent finalize won the conditional write — readiness is
        # written exactly once, so the loser reports the conflict honestly.
        raise ConflictError(f"EmbeddingSet {set_id} readiness was already written")

    publish_event(
        EmbeddingSetReady(
            provenance=provenance,
            embedding_set_id=set_id,
            tenant_id=ctx.tenant_id,
            asset_id=asset_id,
            representation_id=str(record.get("representation_id", "")),
            version=record.get("version"),
            model_id=str(record.get("model_id", "")),
            model_version=str(record.get("model_version", "")),
            status=body.status,
            vector_count=int(body.vector_count),
            manifest_uri=str(record.get("manifest_uri", "")),
            execution_id=str(record.get("execution_id", "")),
            map_run_id=str(record.get("map_run_id", "")),
            failure_reason=body.failure_reason,
        )
    )

    updated = _repository.get_embedding_set(ctx.tenant_id, asset_id, set_id)
    return json_response(data=updated)


@app.get("/assets/<asset_id>/embedding-sets")
@tracer.capture_method
def list_embedding_sets(asset_id: str):
    """Every EmbeddingSet on the asset, newest first."""
    ctx = get_current_context()
    if _repository.find_meta_core(ctx.tenant_id, asset_id) is None:
        raise NotFoundError(f"Asset {asset_id} not found")
    return json_response(data={"items": _repository.list_embedding_sets(ctx.tenant_id, asset_id)})


@app.get("/assets/<asset_id>/embedding-sets/<set_id>")
@tracer.capture_method
def get_embedding_set(asset_id: str, set_id: str):
    ctx = get_current_context()
    record = _repository.get_embedding_set(ctx.tenant_id, asset_id, set_id)
    if record is None:
        raise NotFoundError(f"EmbeddingSet {set_id} not found on asset {asset_id}")
    return json_response(data=record)
