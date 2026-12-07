"""GET /pipelines/{pipelineId}/export — Export pipeline as JSON backup."""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.template_bundling import snapshot_node_config
from infra.authorization import authorize
from infra.repositories import PipelineRepository

from shared_utilities import get_current_context, json_response, to_camel_case_dict
from shared_utilities.exceptions import NotFoundError

try:
    from routes._node_body import NODE_BODY_PRESERVE_KEYS
except ImportError:  # pragma: no cover — direct-module import path in tests
    from ._node_body import NODE_BODY_PRESERVE_KEYS

logger = Logger(child=True)
tracer = Tracer()

# ---------------------------------------------------------------------------
# Lazy repository initialization
# ---------------------------------------------------------------------------

_repository: PipelineRepository | None = None


def _get_repository() -> PipelineRepository:
    global _repository
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


# ---------------------------------------------------------------------------
# Preset lineage projection
# ---------------------------------------------------------------------------


def _preset_lineage(pipeline: Any) -> list[dict[str, Any]]:
    """The distinct presets this pipeline's nodes were configured from.

    Snapshot + reference: the exported ``configuration`` IS the
    snapshot — it already carries each node's resolved values verbatim — and this is
    the reference beside it. A tenant importing the export never takes a runtime
    dependency on a preset they may not have; the lineage is there so the
    relationship is still legible afterwards.

    Built through ``snapshot_node_config`` / ``PresetProvenance.to_bundle_block``
    (``pipelines.domain.template_bundling``) rather than by hand-assembling dicts,
    so the block's shape has ONE definition. That module shipped earlier and had
    no production caller until now; this is the caller.

    De-duplicated on ``(preset_id, origin)``: several nodes in a pipeline commonly
    come from the same preset, and the lineage answers "which presets is this
    pipeline related to", not "how many nodes used each".
    """
    configuration = getattr(pipeline, "configuration", None)
    nodes = list(getattr(configuration, "nodes", None) or [])

    blocks: dict[tuple[str, str], dict[str, Any]] = {}
    for node in nodes:
        if not getattr(node, "source_preset_id", None):
            continue
        snapshot = snapshot_node_config(
            instance_id=node.instance_id,
            node_type=node.node_type,
            # The node version the instance is pinned to IS the version the
            # configuration was resolved against, so it is also the version the
            # snapshot applies to. `NodeConfig.version` is optional; an unpinned
            # node contributes an empty string rather than dropping the lineage.
            node_version=node.version or "",
            configuration=node.configuration or {},
            source_preset_id=node.source_preset_id,
            source_preset_version=node.source_preset_version,
            source_preset_revision=node.source_preset_revision,
            source_preset_origin=node.source_preset_origin,
            target_node_version=node.version,
        )
        block = snapshot.provenance.to_bundle_block()
        if block is None:  # pragma: no cover - guarded by the source_preset_id check
            continue
        blocks.setdefault((str(block["preset_id"]), str(block.get("origin") or "")), block)

    # Sorted so two exports of the same pipeline are byte-identical, which is what
    # makes an export diffable and a checksum meaningful.
    return [blocks[key] for key in sorted(blocks)]


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_export_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register GET /pipelines/{pipelineId}/export route on the given resolver."""

    @app.get("/pipelines/<pipelineId>/export")
    @tracer.capture_method
    def export_pipeline(pipelineId: str):
        """Export a pipeline configuration as JSON suitable for import.

        Returns the full pipeline definition including name, description,
        configuration, version, and timestamps.
        """
        ctx = get_current_context()
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: exporting is a VIEW surface.
        authorize("view", pipeline)

        export_data = {
            "name": pipeline.name,
            "description": pipeline.description,
            # Two-pass conversion: camelize the definition envelope while
            # preserving each node's inner `configuration` (opaque user data
            # keyed by manifest field names — must survive export → import
            # verbatim). json_response then skips the converted subtree.
            "configuration": to_camel_case_dict(
                pipeline.configuration.model_dump(mode="json"),
                preserve_keys=NODE_BODY_PRESERVE_KEYS,
            ),
            "current_version": pipeline.current_version,
            "created_at": pipeline.created_at,
            "updated_at": pipeline.updated_at,
        }

        # Preset lineage — a TOP-LEVEL sibling of
        # `configuration`, deliberately not a per-node block.
        #
        # Two constraints force that placement. `NodeConfigRequest` is a
        # `BaseRequest` with `extra="forbid"`, so an unrecognised key inside a node
        # dict makes the import's `POST /pipelines` fail with a 422 — a per-node
        # `preset_provenance` block would break the very import this export exists
        # to feed. And the templates import path (`shape_for_destination`) keeps
        # only `nodes`/`edges`/`settings` out of `configuration`, so anything at this
        # level is dropped before it reaches the pipelines API. Lineage that a
        # human or a bundler reads, never a runtime input.
        #
        # The per-node provenance itself already travels inside each node dict as
        # `sourcePresetId` / `sourcePresetOrigin` / … — `NodeConfigRequest` declares
        # all four fields and `populate_by_name` accepts either casing.
        lineage = _preset_lineage(pipeline)
        if lineage:
            export_data["preset_lineage"] = lineage

        return json_response(data=export_data, preserve_keys=frozenset({"configuration"}))
