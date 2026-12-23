"""POST /pipelines/validate — Dry-run validation without persistence.

Node truth comes from the live Nodes catalog (catalog-driven
deploy): every referenced node type is resolved through the SigV4 catalog
client, unknown types fail validation (PIPE_014), and an unreachable
catalog fails the request closed with 503 — never a silent pass.

"""

from __future__ import annotations

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.models import EdgeConfig, NodeConfig
from domain.trigger_loops import (
    governed_namespace_warnings,
    listened_namespaces,
    self_review_warnings,
    split_triggers,
    validate_no_self_loop,
)
from domain.validation import (
    edge_route_key,
    reference_advisories,
    state_advisories,
    validate_pipeline_configuration,
)
from pydantic import Field

from shared_utilities import get_current_context, json_response
from shared_utilities.models import BaseRequest

try:
    from routes import _catalog
    from routes._settings import PipelineSettingsRequest, data_expiration_days
    from routes._step_settings import RetryPolicyRequest, StepComputeRequest, step_settings_kwargs
except ImportError:  # pragma: no cover — direct-module import path in tests
    from . import _catalog
    from ._settings import PipelineSettingsRequest, data_expiration_days
    from ._step_settings import RetryPolicyRequest, StepComputeRequest, step_settings_kwargs

logger = Logger(child=True)
tracer = Tracer()


# ---------------------------------------------------------------------------
# Pydantic request models
# ---------------------------------------------------------------------------


class NodeConfigRequest(BaseRequest):
    """Node configuration in the request body."""

    instance_id: str = Field(..., min_length=1)
    # Catalog ids are kebab-case; the value is interpolated into the catalog URL path,
    # so refuse anything that could be a path segment or a query.
    node_type: str = Field(..., min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9-]*$")
    alias: str = Field(..., min_length=1, max_length=32)
    category: str = ""
    execution_pattern: str = ""
    position: dict = Field(default_factory=dict)
    configuration: dict = Field(default_factory=dict)
    retry_policy: RetryPolicyRequest | None = None
    # Step settings: bounds are PIPE_037.
    label: str | None = None
    compute: StepComputeRequest | None = None
    site: str | None = None
    note: str | None = None
    #: Parameter name → pinned on the node face; keys are kept as sent.
    face_overrides: dict[str, bool] | None = None
    version: str | None = None
    #: Node version range; resolved against the catalog at save. Defaults to ~<version>.
    version_range: str | None = None
    # Preset provenance — accepted and ignored by validation
    # (provenance never affects validation or digests, AR-P2-1).
    source_preset_id: str | None = None
    source_preset_version: str | None = None
    source_preset_revision: int | None = None
    source_preset_origin: str | None = None
    # Block provenance — which saved subgraph placed this node, and which
    # placement. Pure lineage, like preset provenance: deploy, validation,
    # digests and execution ignore it. The canvas groups nodes sharing a
    # `block_instance_id` into one block.
    source_block_id: str | None = None
    source_block_version: str | None = None
    block_instance_id: str | None = None
    # Which member of the block this node is, and which of the block's presets
    # was last applied to it. Lineage, like the fields above.
    block_member_id: str | None = None
    block_preset_id: str | None = None
    #: Event facts a TRIGGER copies into the run: ``param → detail path``.
    #: Validated at save (PIPE_048); names are data, so responses keep them verbatim.
    event_params: dict[str, str] | None = None


class EdgeConfigRequest(BaseRequest):
    """Edge configuration in the request body."""

    id: str = Field(..., min_length=1)
    source: str = Field(..., min_length=1)
    source_handle: str = Field(default="")
    target: str = Field(..., min_length=1)
    target_handle: str = Field(default="")
    data_type: str = Field(default="any")
    is_primary: bool = False


class PipelineConfigurationRequest(BaseRequest):
    """Full pipeline configuration in the request body."""

    nodes: list[NodeConfigRequest] = Field(default_factory=list)
    edges: list[EdgeConfigRequest] = Field(default_factory=list)
    settings: PipelineSettingsRequest = Field(default_factory=PipelineSettingsRequest)


class ValidatePipelineRequest(BaseRequest):
    """Request body for POST /pipelines/validate."""

    name: str = Field(..., min_length=1, max_length=128)
    configuration: PipelineConfigurationRequest = Field(
        default_factory=PipelineConfigurationRequest
    )
    # When validating an EXISTING pipeline, the canvas passes its id so
    # instances already stored keep validating even if their node type was
    # deprecated (deprecation blocks only NEW placements).
    pipeline_id: str | None = None


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_validate_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/validate route on the given resolver."""

    @app.post("/pipelines/validate")
    @tracer.capture_method
    def validate_pipeline():
        """Dry-run validation of a pipeline configuration.

        Runs all validations (DAG, connections, name format) without
        persisting anything. Returns validation results with errors
        and warnings.
        """
        get_current_context()
        from shared_utilities import parse_request_body

        body = parse_request_body(app, ValidatePipelineRequest)

        domain_nodes = [
            NodeConfig(
                instance_id=n.instance_id,
                node_type=n.node_type,
                alias=n.alias,
                category=n.category,
                execution_pattern=n.execution_pattern,
                position=n.position,
                configuration=n.configuration,
                **step_settings_kwargs(n),
                version=n.version,
                version_range=n.version_range,
                event_params=n.event_params,
            )
            for n in body.configuration.nodes
        ]
        domain_edges = [
            EdgeConfig(
                id=e.id,
                source=e.source,
                source_handle=e.source_handle,
                target=e.target,
                target_handle=e.target_handle,
                data_type=e.data_type,
                is_primary=e.is_primary,
            )
            for e in body.configuration.edges
        ]

        # Resolve node truth from the live Nodes catalog (fail closed).
        node_types = {n.node_type for n in domain_nodes}
        # Resolve declared version ranges against this deployment's catalog and pin
        # them — one version per node type — before the definitions are fetched.
        _catalog.resolve_node_version_ranges(domain_nodes)
        node_versions = {n.node_type: n.version for n in domain_nodes if n.version}
        definitions, known_types = _catalog.resolve_catalog_definitions(node_types, node_versions)

        # Existing instances (when a pipeline id is supplied) are exempt
        # from the deprecated-placement check — deprecation is forward-
        # looking only.
        existing_instance_ids: set[str] = set()
        existing_edges: set[tuple[str, str, str]] = set()
        deployed_state: tuple[int, int] = (0, 0)
        if body.pipeline_id:
            import os  # noqa: PLC0415 — lazy, mirrors sibling routes

            from infra.repositories import PipelineRepository  # noqa: PLC0415

            ctx = get_current_context()
            repo = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
            stored = repo.get(ctx.tenant_id, body.pipeline_id)
            if stored is not None:
                existing_instance_ids = {n.instance_id for n in stored.configuration.nodes}
                existing_edges = {edge_route_key(e) for e in stored.configuration.edges}
                if stored.resource_manifest:
                    from domain.resource_manifest import ResourceManifest  # noqa: PLC0415

                    deployed_state = ResourceManifest.from_dict(
                        stored.resource_manifest
                    ).deployed_state

        validation = validate_pipeline_configuration(
            domain_nodes,
            domain_edges,
            body.name,
            node_definitions=definitions,
            known_node_types=known_types,
            existing_instance_ids=existing_instance_ids,
            existing_edges=existing_edges,
            state_settings=body.configuration.settings.state,
            parallel_branches=body.configuration.settings.parallel_branches,
            data_expiration_days=data_expiration_days(),
            deployed_state=deployed_state,
        )

        # Sub-pipeline composition cycles (PIPE_016).
        try:
            from routes._composition import validate_composition
        except ImportError:  # pragma: no cover — direct-module test path
            from ._composition import validate_composition

        ctx = get_current_context()
        composition = validate_composition(ctx.tenant_id, body.pipeline_id or "", domain_nodes)
        validation.errors.extend(composition.errors)

        # Prompt bindings (PIPE_018/019/020) — see create_pipeline.
        try:
            from routes._prompt_bindings import validate_bindings as _validate_bindings
        except ImportError:  # pragma: no cover — direct-module test path
            from ._prompt_bindings import validate_bindings as _validate_bindings

        validation.errors.extend(
            _validate_bindings(ctx.tenant_id, domain_nodes, definitions).errors
        )

        # Node settings against each node's catalog config schema (PIPE_035).
        from domain.node_settings import validate_node_settings  # noqa: PLC0415

        validation.errors.extend(validate_node_settings(domain_nodes, definitions))

        # Links from ports that cannot fire in this configuration (PIPE_039).
        from domain.port_firing import validate_port_firing  # noqa: PLC0415

        validation.errors.extend(validate_port_firing(domain_nodes, domain_edges, definitions))

        # Step settings outside their bounds (PIPE_037).
        from domain.step_settings import validate_step_settings  # noqa: PLC0415

        validation.errors.extend(validate_step_settings(domain_nodes, definitions))

        # Trigger/body self-loop (PIPE_SELF_LOOP) — same check the deploy worker
        # runs, surfaced here so the canvas learns before the deploy does.
        trigger_nodes, body_nodes = split_triggers(domain_nodes)
        validation.errors.extend(validate_no_self_loop(trigger_nodes, body_nodes).errors)

        # Governed namespace (PIPE_GOVERNED_NAMESPACE) — advisory: a metadata
        # condition on a governed namespace is met on promotion, not on the write.
        warnings: list[dict[str, str]] = []
        if listened_namespaces(trigger_nodes):
            from infra.namespace_governance import namespace_write_mode  # noqa: PLC0415

            tenant_id = ctx.tenant_id
            advice = governed_namespace_warnings(
                trigger_nodes, lambda ns: namespace_write_mode(tenant_id, ns)
            )
            warnings = [{"code": w.code, "message": w.message} for w in advice.errors]
        # Self-review (PIPE_SELF_REVIEW) — advisory: the trigger worker drops review
        # events from this pipeline's own reviews, so they never start it.
        warnings.extend(
            {"code": w.code, "message": w.message}
            for w in self_review_warnings(trigger_nodes, body_nodes).errors
        )
        # References that resolve only because of run order (PIPE_025) — advisory.
        warnings.extend(
            {"code": w.code, "message": w.message}
            for w in reference_advisories(domain_nodes, domain_edges).errors
        )
        # Shared writable state documents (PIPE_039) and step reuse switched off on
        # state nodes (PIPE_040) — advisory.
        warnings.extend(
            {"code": w.code, "message": w.message}
            | ({"instance_id": w.instance_id} if w.instance_id else {})
            for w in state_advisories(domain_nodes, definitions).errors
        )

        errors = [
            {"code": e.code, "message": e.message}
            | ({"instance_id": e.instance_id} if getattr(e, "instance_id", None) else {})
            # The setting and scope the panel puts the error on.
            | (
                {"field": e.field, "field_scope": e.field_scope}
                if getattr(e, "field", None)
                else {}
            )
            | ({"params": dict(e.params)} if getattr(e, "params", None) else {})
            for e in validation.errors
        ]

        return json_response(
            data={
                "valid": validation.is_valid,
                "errors": errors,
                "warnings": warnings,
            }
        )
