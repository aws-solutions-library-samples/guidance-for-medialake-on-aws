"""Main handler for the build-asset-relationship pipeline node.

Links the pipeline's asset to another asset or to a canonical entity via
the middleware ``HttpClient`` (SigV4 + ``X-Source-Service: pipeline-node``):

- ``targetKind=asset`` → ``POST /v1/assets/{assetId}/relationships`` with
  ``{targetAssetId, type, metadata}`` where ``type`` is one of the Asset
  Service's typed cross-asset edges (``ATTACHES_TO``, ``DERIVED_FROM``,
  ``DUPLICATE_OF``, ``MEMBER_OF``, ``REFERENCES``, ``DEPENDS_ON``,
  ``GROUPED_WITH``). Versions are not edges: a version lives inside its asset.
- ``targetKind=entity`` → ``POST /v1/entities/assets/{assetId}/relationships``
  with ``{relationshipType, targetEntityId, metadata}`` where the type is a
  published ``scope=relationship`` schema; the Entity Service enforces the
  endpoint/cardinality contract and emits ``AssetRelationshipCreated``.

The two services own validation — this node resolves ids, makes ONE call,
and surfaces the result (or the server's rejection message) on its output.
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
from medialake_node_core.provenance import produced_by  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Journal event name
JOURNAL_RELATIONSHIP_CREATED = "BUILD_ASSET_RELATIONSHIP_CREATED"

#: The Asset Service's typed cross-asset edges (mirrors
#: ``assets.domain.models.RelationshipType`` — validated server-side too;
#: checked here so a typo fails fast with a clear message instead of a 422).
_ASSET_EDGE_TYPES = {
    "ATTACHES_TO",
    "DERIVED_FROM",
    "DUPLICATE_OF",
    "MEMBER_OF",
    "REFERENCES",
    "DEPENDS_ON",
    "GROUPED_WITH",
}


def _base_url(env_first: str) -> str:
    """Service base URL — ``{env_first}`` falling back to ``ASSET_SERVICE_URL``."""
    base = os.environ.get(env_first, "") or os.environ.get("ASSET_SERVICE_URL", "")
    if not base:
        raise RuntimeError(
            f"build-asset-relationship requires {env_first} or ASSET_SERVICE_URL "
            "in the environment."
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


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Create the asset→asset or asset→entity link.

    Resolution:
        - asset: ``assetId`` config → ``inputs.data.detail.asset_id`` →
          ``inputs.data.asset_id`` (the update-asset-metadata convention).
        - target: ``targetIdSourcePath`` extraction wins over static ``targetId``.

    Raises:
        ValueError: If targetKind/relationshipType/asset/target cannot be
            resolved, or an unknown asset edge type is configured.
        RuntimeError: If the service rejects the link or transport fails.
    """
    log = ctx.logger if ctx.logger else logger
    config = ctx.config
    data_payload = inputs.data or {}

    target_kind: str = (config.get("targetKind") or "").strip()
    if target_kind not in {"asset", "entity"}:
        raise ValueError("'targetKind' must be 'asset' or 'entity'.")

    relationship_type: str | None = config.get("relationshipType")
    if not relationship_type:
        raise ValueError("Missing 'relationshipType' in config.")

    # --- Resolve asset_id (update-asset-metadata fallback convention) -----
    asset_id: str | None = config.get("assetId")
    if not asset_id:
        detail = data_payload.get("detail") or {}
        asset_id = detail.get("asset_id") or data_payload.get("asset_id")
    if not asset_id:
        raise ValueError(
            "Missing asset_id: provide 'assetId' in config, or ensure "
            "inputs.data.detail.asset_id or inputs.data.asset_id is present."
        )

    # --- Resolve target ----------------------------------------------------
    target_id = _extract_str(data_payload, config.get("targetIdSourcePath"))
    if not target_id:
        static_target = config.get("targetId")
        target_id = (
            static_target.strip()
            if isinstance(static_target, str) and static_target.strip()
            else None
        )
    if not target_id:
        raise ValueError(
            "Missing target id: provide 'targetId' or a 'targetIdSourcePath' "
            "that resolves in inputs.data."
        )

    metadata = config.get("metadata") or {}

    log.info(
        "build-asset-relationship: creating link",
        extra={
            "target_kind": target_kind,
            "relationship_type": relationship_type,
            "asset_id": asset_id,
            "target_id": target_id,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    if target_kind == "asset":
        edge_type = relationship_type.upper()
        if edge_type not in _ASSET_EDGE_TYPES:
            raise ValueError(
                f"Unknown asset relationship type '{relationship_type}'. "
                f"Must be one of: {sorted(_ASSET_EDGE_TYPES)}"
            )
        endpoint = (
            f"{_base_url('ASSET_SERVICE_URL')}/v1/assets/{asset_id}/relationships"
        )
        body: dict[str, Any] = {
            "targetAssetId": target_id,
            "type": edge_type,
            "metadata": metadata,
        }
    else:
        endpoint = f"{_base_url('ENTITY_SERVICE_URL')}/v1/entities/assets/{asset_id}/relationships"
        body = {
            "relationshipType": relationship_type,
            "targetEntityId": target_id,
            "metadata": metadata,
        }
        # Run provenance, the way collect-entities and materialize-entity-graph send
        # it: the run (verified by the Entity Service, which derives the pipeline run
        # and step Activity shows) and the contributions that reached this node. The
        # body never names an actor or a step.
        run = produced_by(ctx, inputs, data_payload)
        if run:
            body["producedBy"] = run

    response = ctx.http.post(endpoint, json=body)

    if not 200 <= response.status_code < 300:
        try:
            detail_msg = (response.json().get("error") or {}).get("message", "")
        except Exception:
            detail_msg = ""
        msg = f"Asset relationship create failed with status {response.status_code}."
        if detail_msg:
            msg = f"{msg} {detail_msg}"
        raise RuntimeError(msg)

    edge = (response.json() or {}).get("data") or {}

    log.info(
        JOURNAL_RELATIONSHIP_CREATED,
        extra={
            "journal_event": JOURNAL_RELATIONSHIP_CREATED,
            "target_kind": target_kind,
            "relationship_type": relationship_type,
            "asset_id": asset_id,
            "target_id": target_id,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    if target_kind == "asset":
        created = {
            "source_asset_id": edge.get("sourceAssetId") or asset_id,
            "target_asset_id": edge.get("targetAssetId") or target_id,
            "type": edge.get("type") or relationship_type.upper(),
        }
    else:
        created = {
            "relationship_id": edge.get("relationshipId") or "",
            "relationship_type": edge.get("relationshipType") or relationship_type,
            "source_id": edge.get("sourceId") or asset_id,
            "target_id": edge.get("targetId") or target_id,
        }

    # asset_id passes through top-level so downstream asset nodes
    # (e.g. update-asset-metadata) keep resolving the same asset.
    return NodeOutput(
        data={
            "asset_id": asset_id,
            "relationship_created": created,
        }
    )
