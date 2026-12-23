"""GET /pipelines/{pipelineId} — Retrieve a single pipeline by ID.

Extends the base pipeline payload with deployment-system enrichment
fields:

* ``deployment_error`` — populated only when ``status=FAILED``.
* ``resource_summary`` — ``{sfn_arn, lambda_count, trigger_count}``
  derived from ``resource_manifest`` when ``status=DEPLOYED``.
* ``current_stage`` — the current provisioning sub-stage while the
  Deploy Lambda is working (``INITIALIZING`` / ``PROVISIONING`` /
  granular sub-stages).
* ``node_definitions`` — (opt-in via ``?include=nodeDefinitions``) the
  live Nodes-catalog definition for every node type on the canvas,
  resolved through the SigV4 catalog client. Unreachable catalog →
  503 (fail closed); the canvas never renders from stub truth.

"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.models import DeploymentStatus, NodeCategory, Pipeline
from infra.authorization import authorize
from infra.backlog_metrics import buffered_event_count
from infra.repositories import PipelineRepository

from shared_utilities import get_current_context, json_response, to_camel_case_dict
from shared_utilities.exceptions import NotFoundError

try:
    from routes._node_body import NODE_BODY_PRESERVE_KEYS
    from routes._run_as import run_as_view
except ImportError:  # pragma: no cover — direct-module import path in tests
    from ._node_body import NODE_BODY_PRESERVE_KEYS
    from ._run_as import run_as_view

logger = Logger(child=True)
tracer = Tracer()

# ---------------------------------------------------------------------------
# Lazy repository initialization
# ---------------------------------------------------------------------------

_repository: PipelineRepository | None = None
_sqs_client = None


def _get_repository() -> PipelineRepository:
    global _repository
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


def _get_sqs_client():
    global _sqs_client
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    return _sqs_client


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Statuses for which ``current_stage`` is included in the response —
# any status from ``INITIALIZING`` through the granular provisioning
# sub-stages set by the Deploy Lambda. Terminal states (DEPLOYED /
# FAILED / DELETED / DRAFT) do not emit ``current_stage``.
_PROVISIONING_STAGES: frozenset[DeploymentStatus] = frozenset(
    {
        DeploymentStatus.INITIALIZING,
        DeploymentStatus.PROVISIONING,
        DeploymentStatus.CREATING_RESOURCES,
        DeploymentStatus.PROCESSING_NODES,
        DeploymentStatus.BUILDING_ASL,
        DeploymentStatus.CREATING_STATE_MACHINE,
        DeploymentStatus.CREATING_EVENT_RULES,
        DeploymentStatus.FINALIZING,
    }
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _compute_has_changes(pipeline: Pipeline) -> bool:
    """Whether the persisted configuration has drifted from the deployed manifest.

    Authoritative redeploy signal (the client cannot reproduce it: the manifest
    hashes are SHA-256 over the domain projection). Compares the current
    configuration's ``graph_hash`` and per-node ``config_hash`` against the
    deployed :class:`ResourceManifest`. ``True`` means "deploy to apply" — the
    saved graph/config differs from what's actually running.

    Only meaningful once deployed; callers gate on ``status == DEPLOYED``.
    """
    manifest = pipeline.resource_manifest or {}
    config = pipeline.configuration
    if not config or not manifest:
        return False

    # Lazy import keeps the domain hashing out of cold-start for list/other routes.
    from domain.incremental import (  # noqa: PLC0415
        compute_config_hash,
        compute_graph_hash,
        compute_step_settings_hash,
    )
    from domain.runtime_config import runtime_configuration  # noqa: PLC0415

    # Topology drift (nodes/edges added, removed, or rewired).
    if compute_graph_hash(config.nodes, config.edges) != manifest.get("graph_hash", ""):
        return True

    # Step settings drift: a retry, a time limit, a compute override, an alias or the
    # pipeline's own retries and deadline. An empty recorded hash is unknown, not changed.
    recorded = manifest.get("step_settings_hash", "")
    if recorded and compute_step_settings_hash(config.nodes, config.settings) != recorded:
        return True

    # Per-node user-config drift, and node add/remove relative to the manifest.
    deployed_lambdas = manifest.get("lambdas", {}) or {}
    deployed_by_instance = {
        entry.get("node_instance_id"): entry for entry in deployed_lambdas.values()
    }
    non_trigger = [n for n in config.nodes if n.category != NodeCategory.TRIGGER]
    if len(non_trigger) != len(deployed_by_instance):
        return True
    for node in non_trigger:
        entry = deployed_by_instance.get(node.instance_id)
        if entry is None:
            return True
        if compute_config_hash(runtime_configuration(node.configuration)) != entry.get(
            "config_hash", ""
        ):
            return True
        if (node.version or "") != (entry.get("version", "") or ""):
            return True

    return False


def _pipeline_to_dict(pipeline: Pipeline) -> dict[str, Any]:
    """Serialize a Pipeline domain object to a JSON-safe dict.

    Adds enrichment fields based on the pipeline's deployment status.
    """
    data = pipeline.model_dump(mode="json")
    data["status"] = str(pipeline.status.value)
    # Run-as on the wire is one object, ``runAs: {kind, id}`` or null, as PATCH takes it.
    for stored in ("run_as_kind", "run_as_id"):
        data.pop(stored, None)
    data["run_as"] = run_as_view(pipeline)

    # deployment_error surfaces when provisioning failed.
    if pipeline.status == DeploymentStatus.FAILED and pipeline.deployment_error is not None:
        data["deployment_error"] = pipeline.deployment_error
    else:
        data.pop("deployment_error", None)

    # resource_summary only makes sense once provisioning completed.
    if pipeline.status == DeploymentStatus.DEPLOYED:
        manifest = pipeline.resource_manifest or {}
        data["resource_summary"] = {
            "sfn_arn": manifest.get("sfn_arn") or pipeline.state_machine_arn or "",
            "lambda_count": len(manifest.get("lambdas", {}) or {}),
            "trigger_count": len(manifest.get("triggers", {}) or {}),
        }
        # Authoritative redeploy signal: does the saved config differ from what's
        # deployed? Drives the canvas RedeployBanner (the client can't reproduce
        # the SHA-256 manifest hashes). Only DEPLOYED pipelines can "need
        # redeploy"; drafts/in-flight deploys never set it.
        data["has_changes"] = _compute_has_changes(pipeline)
    else:
        data["has_changes"] = False

    # current_stage surfaces the sub-stage for in-flight deployments.
    if pipeline.status in _PROVISIONING_STAGES:
        data["current_stage"] = pipeline.status.value

    return data


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_get_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register GET /pipelines/{pipelineId} route on the given resolver."""

    @app.get("/pipelines/<pipelineId>")
    @tracer.capture_method
    def get_pipeline(pipelineId: str):
        """Return the full pipeline definition with deployment enrichment."""
        ctx = get_current_context()
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: even VIEW requires a grant.
        authorize("view", pipeline)

        data = _pipeline_to_dict(pipeline)
        if pipeline.status == DeploymentStatus.DEPLOYED:
            data["buffered_event_count"] = buffered_event_count(_get_sqs_client(), pipeline)
        else:
            data["buffered_event_count"] = None

        # Environment truth: env → alias → served version
        # (+ "N behind" gap) so the canvas header renders it from the same
        # read it already makes. Best-effort — alias enrichment must never
        # break the pipeline read.
        try:
            from domain.promotion import versions_behind

            try:  # Lambda runtime layout vs test layout
                from routes.manage_aliases import get_aliases_for
            except ImportError:
                from pipelines.api.routes.manage_aliases import get_aliases_for

            aliases = get_aliases_for(ctx.tenant_id, pipelineId)
            data["environment_aliases"] = [
                {
                    "alias": name,
                    "version": info.get("version"),
                    "environment": info.get("environment"),
                    "versions_behind": versions_behind(
                        info.get("version"), pipeline.current_version
                    ),
                    "updated_at": info.get("updated_at"),
                }
                for name, info in aliases.items()
            ]
        except Exception:  # noqa: BLE001 — enrichment only
            data["environment_aliases"] = []

        # Canvas enrichment: resolve every node type on
        # the canvas from the live Nodes catalog. Opt-in so plain reads stay
        # cheap; fail-closed (503) when requested and the catalog is down.
        params = app.current_event.query_string_parameters or {}
        include = params.get("include", "")
        if "nodeDefinitions" in include:
            try:  # Lambda runtime layout vs test layout
                from routes import _catalog  # noqa: PLC0415
            except ImportError:  # pragma: no cover
                from . import _catalog  # noqa: PLC0415

            nodes = pipeline.configuration.nodes if pipeline.configuration else []
            node_types = {n.node_type for n in nodes}
            node_versions = {n.node_type: n.version for n in nodes if n.version}
            definitions, _known = _catalog.resolve_catalog_definitions(node_types, node_versions)
            data["node_definitions"] = {nt: dict(defn) for nt, defn in definitions.items()}

        # Node `configuration` payloads are keyed by manifest field names
        # (mixed snake_case / camelCase, e.g. `asset_types`, `outputPurposes`)
        # and must round-trip verbatim — otherwise the canvas cannot hydrate
        # saved values and a load→save cycle corrupts trigger configs.
        # Two-pass conversion: camelize the definition envelope (nodes[].
        # instance_id → instanceId) while preserving each node's inner
        # `configuration`, then tell json_response the (already-converted)
        # top-level `configuration` is off-limits.
        definition = data.get("configuration")
        if isinstance(definition, dict):
            data["configuration"] = to_camel_case_dict(
                definition, preserve_keys=NODE_BODY_PRESERVE_KEYS
            )
        return json_response(data=data, preserve_keys=frozenset({"configuration"}))

    @app.get("/pipelines/<pipelineId>/name-history")
    @tracer.capture_method
    def get_pipeline_name_history(pipelineId: str):
        """Every display name the pipeline has had, oldest first.

        Provenance stamps snapshot the pipeline name at write time; this is how a
        reader correlates an old ``nameAtWrite`` with the pipeline as it is called
        today. Answers for a deleted pipeline too, from its tombstone, because
        old provenance still cites the id.
        """
        ctx = get_current_context()
        repo = _get_repository()
        pipeline = repo.get(ctx.tenant_id, pipelineId)
        tombstone = None
        if pipeline is not None:
            authorize("view", pipeline)
        else:
            tombstone = repo.get_tombstone(ctx.tenant_id, pipelineId)
            if tombstone is None:
                raise NotFoundError(f"Pipeline {pipelineId} not found")
        data: dict[str, Any] = {
            "pipeline_id": pipelineId,
            "revisions": repo.list_name_history(ctx.tenant_id, pipelineId),
        }
        if tombstone is not None:
            data["tombstone"] = tombstone
        # The revision rows are already in the contract's camelCase shape.
        return json_response(data=data, preserve_keys=frozenset({"revisions", "tombstone"}))
