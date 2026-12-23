"""Main handler for the update-entity-metadata pipeline node.

One of exactly TWO nodes allowed to perform scope-owner metadata writes
(with ``update-asset-metadata``; enforced by the packaging lint).

Performs the versioned, gated write against the **Entity** scope owner
via :class:`~node_middleware.metadata_write.MetadataWriteClient`
(``PATCH /v1/entities/{id}/metadata`` — namespace in the body), carrying
``createdByRunId = ctx.node_run_id`` and the optional per-node
``writeModeOverride``. The Entity service — never this node — resolves the
namespace config from Schema, validates the payload, persists the immutable
MetaVersion, verifies the run's TRUE execution mode from the run record, and
applies the ``direct | gated | review`` gate. This node surfaces the returned
``{metaVersion, alias}`` on its step output so operators can see which writes
were held candidate and why. In ``review`` mode the value lands as a held
candidate (promotion is API-only for now — the human review surface is
deferred).

Requirements validated:

* Contract-conformant node calling the Entity write path
  with ``createdByRunId = node_run_id``; write-mode override in node config;
  ``{metaVersion, alias}`` on step output.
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

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.metadata_write import (  # noqa: E402
    MetadataWriteClient,
    MetadataWriteRejected,
)
from node_middleware.provenance import resolve_contributions  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Journal event name
JOURNAL_ENTITY_METADATA_UPDATED = "UPDATE_ENTITY_METADATA_ENTITY_UPDATED"


def _extract(data: dict[str, Any], source_path: str | None) -> dict[str, Any]:
    """Dot-path walk into ``data``, returning a dict or ``{}``.

    Example: ``_extract(data, "analysis.person")`` returns
    ``data["analysis"]["person"]`` if that value is a dict, otherwise ``{}``.

    Args:
        data: The ``inputs.data`` payload dict.
        source_path: Dot-delimited path string, or ``None`` to skip extraction.

    Returns:
        The extracted dict, or ``{}`` when the path is absent or non-dict.
    """
    if not source_path:
        return {}
    parts = source_path.split(".")
    node = data
    for part in parts:
        if not isinstance(node, dict):
            return {}
        node = node.get(part)
    if not isinstance(node, dict):
        return {}
    return node


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Write validated, versioned metadata onto an entity.

    Flow:
        1. Resolve ``entity_id`` (config → ``inputs.data.detail.entity_id``
           → ``inputs.data.entity_id``).  Error if none found.
        2. Merge static ``metadata`` with ``sourcePath`` extraction from
           upstream data (sourcePath values win on collision).
        3. Perform the versioned write via
           ``MetadataWriteClient.write_entity_metadata(...)`` carrying
           ``createdByRunId = ctx.node_run_id`` plus optional ``confidence``
           / ``complianceStatus`` / ``writeModeOverride`` from config.
           Honour ``fail_on_invalid``.
        4. Return ``NodeOutput`` surfacing ``{meta_version, alias, ...}``.

    Args:
        ctx: Node execution context with pipeline identity and helpers.
        inputs: Node input payload from upstream node.

    Returns:
        NodeOutput whose ``data`` dict contains:

        - ``entity_id``: the entity that was targeted.
        - ``metadata_updated``: dict with ``{namespace, meta_version, alias,
          held_candidate, effective_write_mode, gate_reason,
          compliance_status, validation_errors}``. ``alias == "candidate"`` +
          ``held_candidate: true`` tells the operator the gate (or ``review``
          mode / execution-mode verification) held the value from production.

    Raises:
        ValueError: If ``entityId`` cannot be resolved, ``namespace`` is
            missing, or the merged payload is empty.
        MetadataWriteRejected: If the Entity Service rejects the metadata with
            the 422 contract and ``fail_on_invalid`` is ``True`` (the default).
    """
    log = ctx.logger if ctx.logger else logger
    config = ctx.config
    data_payload = inputs.data or {}

    # --- Resolve entity_id --------------------------------------------------
    entity_id: str | None = config.get("entityId")
    if not entity_id:
        detail = data_payload.get("detail") or {}
        entity_id = detail.get("entity_id") or data_payload.get("entity_id")
    if not entity_id:
        raise ValueError(
            "Missing entity_id: provide 'entityId' in config, or ensure "
            "inputs.data.detail.entity_id or inputs.data.entity_id is present."
        )

    # --- Namespace + payload --------------------------------------------------
    namespace: str | None = config.get("namespace")
    if not namespace:
        raise ValueError("Missing 'namespace' in config.")

    static_metadata: dict[str, Any] = config.get("metadata") or {}
    source_path: str | None = config.get("sourcePath")
    extracted = _extract(data_payload, source_path)
    value: dict[str, Any] = {**static_metadata, **extracted}
    if not value:
        raise ValueError(
            "Empty metadata payload: provide 'metadata' in config and/or a "
            "'sourcePath' that resolves to a dict in inputs.data."
        )

    confidence: float | None = config.get("confidence")
    compliance_status: str | None = config.get("complianceStatus")
    write_mode_override: str | None = config.get("writeModeOverride")
    fail_on_invalid: bool = config.get("fail_on_invalid", True)

    log.info(
        "update-entity-metadata: versioned entity metadata write",
        extra={
            "entity_id": entity_id,
            "namespace": namespace,
            "node_run_id": getattr(ctx, "node_run_id", ""),
            "write_mode_override": write_mode_override,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # The one sanctioned metadata-write client. createdByRunId is
    # stamped from ctx.node_run_id — the join invariant.
    client = MetadataWriteClient(
        http_client=ctx.http,
        node_run_id=getattr(ctx, "node_run_id", "") or "",
    )

    try:
        result = client.write_entity_metadata(
            entity_id,
            namespace=namespace,
            value=value,
            confidence=confidence,
            compliance_status=compliance_status,
            write_mode_override=write_mode_override,
            # Generation contributions of the value — the entity plane records them
            # exactly as the asset plane does (update-asset-metadata 3.0).
            contributions=resolve_contributions(inputs.data or {}, inputs=inputs, ctx=ctx)[0],
        )
    except MetadataWriteRejected as exc:
        if fail_on_invalid or exc.is_namespace_refusal:
            raise
        log.warning(
            "update-entity-metadata: metadata validation failed (fail_on_invalid=False)",
            extra={
                "entity_id": entity_id,
                "namespace": namespace,
                "validation_errors": exc.validation_errors,
                "tenant_id": ctx.tenant_id,
            },
        )
        return NodeOutput(
            data={
                "entity_id": entity_id,
                "metadata_updated": {
                    "namespace": namespace,
                    "meta_version": None,
                    "alias": None,
                    "held_candidate": False,
                    "compliance_status": "invalid",
                    "validation_errors": exc.validation_errors,
                },
            }
        )

    log.info(
        JOURNAL_ENTITY_METADATA_UPDATED,
        extra={
            "journal_event": JOURNAL_ENTITY_METADATA_UPDATED,
            "entity_id": entity_id,
            "namespace": namespace,
            "meta_version": result.get("meta_version"),
            "alias": result.get("alias"),
            "gate_reason": result.get("gate_reason"),
            "compliance_status": result.get("compliance_status"),
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )

    # Step output surfaces {metaVersion, alias} + why a gate held the value.
    return NodeOutput(
        data={
            "entity_id": entity_id,
            "metadata_updated": {
                "namespace": namespace,
                "meta_version": result.get("meta_version"),
                "alias": result.get("alias"),
                "held_candidate": result.get("alias") == "candidate",
                "effective_write_mode": result.get("effective_write_mode"),
                "gate_reason": result.get("gate_reason"),
                "compliance_status": result.get("compliance_status"),
                "validation_errors": result.get("validation_errors", []),
            },
        }
    )
