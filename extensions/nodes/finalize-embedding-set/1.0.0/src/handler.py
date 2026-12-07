"""finalize-embedding-set node handler (1.0.0).

The last step of the embedding flow: after map-items finalizes the chunk
run, this node writes the EmbeddingSet's ONE readiness transition.

The verdict is derived honestly from the map result:

* ``ready`` — the map completed (zero failed chunks) and every expected
  chunk is accounted for (the service enforces accounted == expected).
* ``failed`` — anything less: a partial-success map, failed chunks, or a
  chunk count that disagrees with the plan. The failure reason names the
  evidence.

Idempotent under redrive: a 409 from the service means readiness was
already written by an earlier attempt — reported as ``already_finalized``
success, never a second transition and never a spurious pipeline failure.
"""

from __future__ import annotations

from typing import Any

from medialake_node_core.assets import EmbeddingSetAlreadyFinalizedError
from medialake_node_core.errors import NodeContractError
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
from node_middleware.provenance import produced_by


def _resolve_path(data: dict[str, Any], path: str) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def derive_verdict(map_result: dict[str, Any]) -> tuple[str, int, str]:
    """Map-items finalize output → ``(status, accounted_chunk_count, reason)``.

    ``accounted`` is the map's total chunk count — every chunk wrote either
    an output or a durable failure, so all of them are accounted evidence.
    The verdict is ``ready`` only for a COMPLETE map; tolerated partial
    success is still a failed embedding set (missing windows would leave
    silent holes in semantic search).
    """
    outcome = str(map_result.get("outcome") or "")
    if not outcome:
        raise NodeContractError(
            "input carries no map outcome — this node runs downstream of a "
            "map-items node and reads its finalize output"
        )
    chunk_count = int(map_result.get("chunk_count", 0) or 0)
    failed = int(map_result.get("failed_chunk_count", 0) or 0)
    if outcome == "complete" and failed == 0:
        return "ready", chunk_count, ""
    return (
        "failed",
        chunk_count,
        f"map outcome {outcome!r} with {failed} failed chunk(s) of {chunk_count}",
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    asset_id = str(config.get("asset_id") or "").strip()
    embedding_set_id = str(config.get("embedding_set_id") or "").strip()
    if not asset_id or not embedding_set_id:
        raise NodeContractError(
            "asset_id and embedding_set_id are required — reference the "
            "prepare step's output ({{nodes.<alias>.output.embedding_set_id}})"
        )

    data = dict(inputs.data)
    status, accounted, reason = derive_verdict(data)

    vector_count_path = str(config.get("vector_count_path") or "vector_count")
    raw_count = _resolve_path(data, vector_count_path)
    try:
        vector_count = int(raw_count)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        vector_count = 0

    try:
        result = ctx.assets.finalize_embedding_set(
            asset_id,
            embedding_set_id,
            status=status,
            accounted_chunk_count=accounted,
            vector_count=vector_count,
            failure_reason=reason,
            # Provenance of the set: this run and the embedding model's contributions
            # carried along the run (the Asset Service verifies and stamps).
            produced_by=produced_by(ctx, inputs),
        )
    except EmbeddingSetAlreadyFinalizedError:
        # Redrive idempotency: the earlier attempt's transition landed.
        # Readiness is written exactly once — this attempt reports the fact
        # instead of failing a run whose readiness already exists.
        ctx.logger.info(
            "EmbeddingSet readiness already written — idempotent finalize",
            extra={"embedding_set_id": embedding_set_id, "asset_id": asset_id},
        )
        return NodeOutput(
            data={
                "embedding_set_id": embedding_set_id,
                "asset_id": asset_id,
                "status": "",
                "vector_count": vector_count,
                "already_finalized": True,
            }
        )

    ctx.logger.info(
        "EmbeddingSet readiness written",
        extra={
            "embedding_set_id": embedding_set_id,
            "status": result.get("status"),
            "vector_count": result.get("vector_count"),
        },
    )
    return NodeOutput(
        data={
            "embedding_set_id": embedding_set_id,
            "asset_id": asset_id,
            "status": str(result.get("status") or status),
            "vector_count": int(result.get("vector_count", vector_count) or 0),
            "already_finalized": False,
        }
    )
