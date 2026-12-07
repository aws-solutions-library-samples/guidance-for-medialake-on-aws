"""Main handler for the build-entity-relationship pipeline node.

Creates a typed entity→entity relationship through the Entity Service
(``POST /v1/entities/{sourceEntityId}/relationships``) via the middleware
``HttpClient`` (SigV4 + ``X-Source-Service: pipeline-node``). The Entity
Service — never this node — resolves the relationship-type contract from
the projected ``RELTYPE#`` catalog and enforces endpoints, cardinality,
self-link policy, and circularity before persisting the dual-item edge
and emitting ``RelationshipCreated`` (which drives the typed Neptune edge
MERGE in the graph sync worker).
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

# Add src to path for sibling module imports
sys.path.insert(0, os.path.dirname(__file__))

# Add node_middleware layer to path if not already available
_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import node_handler, NodeContext, NodeInput, NodeOutput  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Journal event name
JOURNAL_RELATIONSHIP_CREATED = "BUILD_ENTITY_RELATIONSHIP_CREATED"


def _entities_base_url() -> str:
    """Entity Service base URL — ``ENTITY_SERVICE_URL`` falling back to
    ``ASSET_SERVICE_URL`` (both scope owners sit behind the shared API Gateway)."""
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get(
        "ASSET_SERVICE_URL", ""
    )
    if not base:
        raise RuntimeError(
            "build-entity-relationship requires ENTITY_SERVICE_URL or "
            "ASSET_SERVICE_URL in the environment."
        )
    return base.rstrip("/")


def _extract_str(data: dict[str, Any], source_path: str | None) -> str | None:
    """Dot-path walk into ``data`` returning a non-empty string or ``None``."""
    if not source_path:
        return None
    node: Any = data
    for part in source_path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    if isinstance(node, str) and node.strip():
        return node.strip()
    return None


def _resolve(
    config: dict[str, Any],
    data: dict[str, Any],
    *,
    static_key: str,
    path_key: str,
) -> str | None:
    """Static config value wins; else the sourcePath extraction."""
    static = config.get(static_key)
    if isinstance(static, str) and static.strip():
        return static.strip()
    return _extract_str(data, config.get(path_key))


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Create the typed entity→entity link and surface the edge on the output.

    Resolution:
        - source: ``sourceEntityId`` → ``sourceEntityIdSourcePath`` →
          ``inputs.data.entity_id`` (the create-entity / find-match-entity
          chaining convention).
        - target: ``targetEntityId`` → ``targetEntityIdSourcePath``.

    Raises:
        ValueError: If the relationship type, source, or target cannot be resolved.
        RuntimeError: If the Entity Service rejects the link (the contract
            violation message is carried verbatim) or transport fails.
    """
    log = ctx.logger if ctx.logger else logger
    config = ctx.config
    data_payload = inputs.data or {}

    relationship_type: str | None = config.get("relationshipType")
    if not relationship_type:
        raise ValueError("Missing 'relationshipType' in config.")

    source_id = _resolve(
        config,
        data_payload,
        static_key="sourceEntityId",
        path_key="sourceEntityIdSourcePath",
    )
    if not source_id:
        fallback = data_payload.get("entity_id")
        source_id = (
            fallback.strip() if isinstance(fallback, str) and fallback.strip() else None
        )
    if not source_id:
        raise ValueError(
            "Missing source entity: provide 'sourceEntityId', a "
            "'sourceEntityIdSourcePath', or ensure inputs.data.entity_id is present."
        )

    target_id = _resolve(
        config,
        data_payload,
        static_key="targetEntityId",
        path_key="targetEntityIdSourcePath",
    )
    if not target_id:
        raise ValueError(
            "Missing target entity: provide 'targetEntityId' or a 'targetEntityIdSourcePath'."
        )

    body: dict[str, Any] = {
        "relationshipType": relationship_type,
        "targetEntityId": target_id,
        "metadata": config.get("metadata") or {},
    }

    log.info(
        "build-entity-relationship: creating typed link",
        extra={
            "relationship_type": relationship_type,
            "source_id": source_id,
            "target_id": target_id,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    endpoint = f"{_entities_base_url()}/v1/entities/{source_id}/relationships"
    response = ctx.http.post(endpoint, json=body)

    if not 200 <= response.status_code < 300:
        try:
            detail = (response.json().get("error") or {}).get("message", "")
        except Exception:
            detail = ""
        msg = f"Entity relationship create failed with status {response.status_code}."
        if detail:
            msg = f"{msg} {detail}"
        raise RuntimeError(msg)

    edge = (response.json() or {}).get("data") or {}

    log.info(
        JOURNAL_RELATIONSHIP_CREATED,
        extra={
            "journal_event": JOURNAL_RELATIONSHIP_CREATED,
            "relationship_id": edge.get("relationshipId"),
            "relationship_type": relationship_type,
            "source_id": source_id,
            "target_id": target_id,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # Pass the source entity_id through top-level so further entity nodes
    # keep chaining off the same entity.
    return NodeOutput(
        data={
            "entity_id": source_id,
            "relationship_created": {
                "relationship_id": edge.get("relationshipId") or "",
                "relationship_type": edge.get("relationshipType") or relationship_type,
                "source_id": edge.get("sourceId") or source_id,
                "target_id": edge.get("targetId") or target_id,
            },
        }
    )
