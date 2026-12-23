"""PATCH /pipelines/{pipelineId} — Update a pipeline configuration."""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain import projections
from domain.derived_params import apply_derived
from domain.events import PipelineUpdated
from domain.models import (
    EdgeConfig,
    NodeConfig,
    PipelineConfiguration,
)
from domain.pipeline_tags import (
    MAX_TAGS_PER_PIPELINE,
    TagValidationError,
    normalize_tags,
)
from domain.validation import (
    edge_route_key,
    normalize_pipeline_name,
    validate_pipeline_configuration,
    validate_pipeline_name,
)
from infra.authorization import authorize
from infra.repositories import PipelineRepository
from pydantic import Field, field_validator

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ConflictError, NotFoundError
from shared_utilities.models import BaseRequest


class PipelineChangedConcurrentlyError(ConflictError):
    """PIPE_022 — the pipeline changed after this request read it (409).

    A deploy finished, or another edit or rename landed, in between. The caller
    reloads and retries; writing anyway would revert that change.
    """

    def __init__(self, pipeline_id: str) -> None:
        super().__init__(f"Pipeline {pipeline_id} changed since it was loaded; reload and retry")
        self.error_code = "PIPE_022"


try:
    from routes import _catalog
    from routes._errors import PipelineNameTakenError
    from routes._run_as import (
        RunAsRequest,
        apply_run_as_change,
        require_run_as_authority,
    )
    from routes._settings import PipelineSettingsRequest, data_expiration_days, to_pipeline_settings
    from routes._step_settings import RetryPolicyRequest, StepComputeRequest, step_settings_kwargs
except ImportError:  # pragma: no cover — direct-module import path in tests
    from . import _catalog
    from ._errors import PipelineNameTakenError
    from ._run_as import (
        RunAsRequest,
        apply_run_as_change,
        require_run_as_authority,
    )
    from ._settings import PipelineSettingsRequest, data_expiration_days, to_pipeline_settings
    from ._step_settings import RetryPolicyRequest, StepComputeRequest, step_settings_kwargs

logger = Logger(child=True)
tracer = Tracer()


def _deployed_state(pipeline: Any) -> tuple[int, int]:
    """``(epoch, partitions)`` of the deployed state grant, ``(0, 0)`` when none."""
    from domain.resource_manifest import ResourceManifest  # noqa: PLC0415

    raw = getattr(pipeline, "resource_manifest", None)
    if not isinstance(raw, dict) or not raw:
        return 0, 0
    return ResourceManifest.from_dict(raw).deployed_state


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
# Pydantic request models
# ---------------------------------------------------------------------------


class NodeConfigRequest(BaseRequest):
    instance_id: str = Field(..., min_length=1)
    # Catalog ids are kebab-case; the value is interpolated into the catalog URL path,
    # so refuse anything that could be a path segment or a query.
    node_type: str = Field(..., min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9-]*$")
    alias: str = Field(..., min_length=1, max_length=32)
    category: str
    execution_pattern: str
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
    # Preset provenance — pure lineage; deploy,
    # validation, and digests ignore these (AR-P2-1).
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
    id: str = Field(..., min_length=1)
    source: str = Field(..., min_length=1)
    source_handle: str = Field(default="")
    target: str = Field(..., min_length=1)
    target_handle: str = Field(default="")
    data_type: str = Field(default="any")
    is_primary: bool = False


class PipelineConfigurationRequest(BaseRequest):
    nodes: list[NodeConfigRequest] = Field(default_factory=list)
    edges: list[EdgeConfigRequest] = Field(default_factory=list)
    settings: PipelineSettingsRequest = Field(default_factory=PipelineSettingsRequest)
    #: Read-only here. GET returns ``variables`` inside the configuration, so
    #: forbidding it refused every PATCH that sent back what it read. Accepted and
    #: ignored; variables are edited through ``PUT /pipelines/{id}/variables`` and
    #: an update keeps the stored ones.
    variables: dict | None = None


class UpdatePipelineRequest(BaseRequest):
    """Request body for PATCH /pipelines/{pipelineId}.

    ``tags`` is a full-replacement list (add/remove a tag by sending the
    desired final set). Values are normalized lowercase and bounded
    (see ``pipeline_tags``); ``None`` means "leave tags unchanged".
    """

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    configuration: PipelineConfigurationRequest | None = None
    tags: list[str] | None = Field(default=None, max_length=MAX_TAGS_PER_PIPELINE)
    #: Toggle automatic node patch adoption.
    auto_adopt_patches: bool | None = None
    #: The template version this pipeline now corresponds to (``templateVersion``).
    #: Sent by the templates service when it upgrades an imported pipeline in place, so
    #: ``source_template_version`` follows the upgrade instead of naming the version
    #: first imported forever. Only accepted on a pipeline that carries template
    #: lineage; ``templateId`` stays create-only — an upgrade never changes which
    #: template a pipeline came from.
    template_version: str | None = Field(default=None, min_length=1, max_length=64)
    # Team scope: explicit ``team_id`` sets team scope
    # (``null`` clears back to tenant scope; omitted leaves it unchanged —
    # distinguished via ``model_fields_set``). Setting a team requires the
    # caller to be a member of that team; clearing requires membership of
    # the CURRENT owning team (a non-member can't lift the boundary).
    team_id: str | None = None
    #: Run-as: the user or team this pipeline's collections nodes act as when nobody
    #: started the run. ``null`` clears it (the pipeline then acts as itself); omitted
    #: leaves it unchanged. Setting it needs the authority to lend that actor's access
    #: (``domain.run_as``): yourself, a team you are an admin of, or anyone for a tenant
    #: admin.
    run_as: RunAsRequest | None = None

    @field_validator("name")
    @classmethod
    def _normalize_name(cls, value: str | None) -> str | None:
        # Stored, uniqueness-checked, and validated in canonical form.
        return None if value is None else normalize_pipeline_name(value)


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_update_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register PATCH /pipelines/{pipelineId} route on the given resolver."""

    @app.patch("/pipelines/<pipelineId>")
    @tracer.capture_method
    def update_pipeline(pipelineId: str):
        """Update a pipeline's name, description, and/or configuration.

        Validates graph if configuration is provided. Checks name uniqueness
        if name is changed. Publishes PipelineUpdated event.
        """
        ctx = get_current_context()
        body = parse_request_body(app, UpdatePipelineRequest)
        repo = _get_repository()

        # Fetch existing pipeline
        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: editing (incl. tag changes) requires
        # an ``edit`` grant on this pipeline.
        authorize("edit", pipeline)

        updated_fields: list[str] = []
        renamed_from: str | None = None
        _binding_definitions: dict = {}

        # Update name if provided and changed
        if body.name is not None and body.name != pipeline.name:
            from aws_lambda_powertools.event_handler.exceptions import BadRequestError

            # A name-only PATCH never reaches the configuration validation
            # below, so the name is checked here or not at all.
            name_validation = validate_pipeline_name(body.name)
            if not name_validation.is_valid:
                raise BadRequestError(
                    str([{"code": e.code, "message": e.message} for e in name_validation.errors])
                )
            if not repo.check_name_unique(
                ctx.tenant_id, body.name, exclude_pipeline_id=pipeline.pipeline_id
            ):
                # 409, same class and code as create and clone.
                raise PipelineNameTakenError(body.name)
            renamed_from = pipeline.name
            pipeline.name = body.name
            updated_fields.append("name")

        # Update description if provided
        if body.description is not None:
            pipeline.description = body.description
            updated_fields.append("description")

        # Template lineage follows an in-place upgrade (the version only — the source
        # template is create-only). Refused on a pipeline with no lineage, which would
        # otherwise be given half a provenance record it never had.
        if body.template_version is not None and (
            body.template_version != pipeline.source_template_version
        ):
            if not pipeline.source_template_id:
                from aws_lambda_powertools.event_handler.exceptions import BadRequestError

                raise BadRequestError(
                    str(
                        [
                            {
                                "code": "PIPE_TEMPLATE_001",
                                "message": (
                                    "templateVersion can only be set on a pipeline "
                                    "created from a template"
                                ),
                            }
                        ]
                    )
                )
            pipeline.source_template_version = body.template_version
            updated_fields.append("template_version")

        # Team scope change — explicit field presence required
        # so ``null`` (clear to tenant scope) is distinguishable from
        # "unchanged". Both directions require team membership.
        if "team_id" in body.model_fields_set and body.team_id != pipeline.team_id:
            from aws_lambda_powertools.event_handler.exceptions import BadRequestError

            caller_teams = set(ctx.teams or [])
            if body.team_id and body.team_id not in caller_teams:
                raise BadRequestError(
                    str(
                        [
                            {
                                "code": "PIPE_TEAM_001",
                                "message": (
                                    f"Cannot set team scope: you are not a member "
                                    f"of team '{body.team_id}'."
                                ),
                            }
                        ]
                    )
                )
            if pipeline.team_id and pipeline.team_id not in caller_teams:
                raise BadRequestError(
                    str(
                        [
                            {
                                "code": "PIPE_TEAM_002",
                                "message": (
                                    f"Cannot change team scope: you are not a member "
                                    f"of the owning team '{pipeline.team_id}'."
                                ),
                            }
                        ]
                    )
                )
            logger.info(
                "Pipeline team scope changed",
                extra={
                    "pipeline_id": pipelineId,
                    "tenant_id": ctx.tenant_id,
                    "team_id_before": pipeline.team_id,
                    "team_id_after": body.team_id,
                    "changed_by": ctx.user_id,
                },
            )
            pipeline.team_id = body.team_id
            updated_fields.append("team_id")

        # Run-as: explicit field presence, like team scope, so ``null`` (clear) is
        # distinguishable from "unchanged".
        if "run_as" in body.model_fields_set and apply_run_as_change(ctx, pipeline, body.run_as):
            updated_fields.append("run_as")

        # Update tags if provided — full replacement, normalized
        # lowercase, bounded. Removing a tag value here NEVER mutates any
        # permission set that references it; the grant just stops matching.
        if body.tags is not None:
            try:
                normalized = normalize_tags(body.tags)
            except TagValidationError as exc:
                from aws_lambda_powertools.event_handler.exceptions import BadRequestError

                raise BadRequestError(str([{"code": "PIPE_TAG_001", "message": str(exc)}])) from exc
            if normalized != pipeline.tags:
                pipeline.tags = normalized
                updated_fields.append("tags")

        if (
            body.auto_adopt_patches is not None
            and body.auto_adopt_patches != pipeline.auto_adopt_patches
        ):
            pipeline.auto_adopt_patches = body.auto_adopt_patches
            updated_fields.append("auto_adopt_patches")

        # Update configuration if provided
        if body.configuration is not None:
            previous_configuration = pipeline.configuration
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
                    source_preset_id=n.source_preset_id,
                    source_preset_version=n.source_preset_version,
                    source_preset_revision=n.source_preset_revision,
                    source_preset_origin=n.source_preset_origin,
                    source_block_id=n.source_block_id,
                    source_block_version=n.source_block_version,
                    block_instance_id=n.block_instance_id,
                    block_member_id=n.block_member_id,
                    block_preset_id=n.block_preset_id,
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
            _catalog.resolve_node_version_ranges(domain_nodes, retain_pins=True)
            node_versions = {n.node_type: n.version for n in domain_nodes if n.version}
            definitions, known_types = _catalog.resolve_catalog_definitions(
                node_types, node_versions
            )
            _binding_definitions = definitions

            # Pin the as-ran node version — see
            # _catalog.pin_node_versions.
            _catalog.pin_node_versions(domain_nodes, definitions)
            # Derived parameters are the server's to compute: recomputed on every
            # save, so a body from the API or a template runs with the right value.
            for override in apply_derived(domain_nodes, definitions):
                logger.warning("Derived parameter recomputed on save", extra=override)

            # Validate graph + catalog. Existing instance ids are passed so
            # deprecation blocks only NEW placements — stored
            # instances keep validating.
            existing_instance_ids = {n.instance_id for n in pipeline.configuration.nodes}
            # Stored edges keep saving under PIPE_031 (routes the compiler cannot
            # honour yet); only new or edited ones are refused.
            existing_edges = {edge_route_key(e) for e in pipeline.configuration.edges}
            name_to_validate = body.name or pipeline.name
            validation = validate_pipeline_configuration(
                domain_nodes,
                domain_edges,
                name_to_validate,
                node_definitions=definitions,
                known_node_types=known_types,
                existing_instance_ids=existing_instance_ids,
                existing_edges=existing_edges,
                state_settings=body.configuration.settings.state,
                parallel_branches=body.configuration.settings.parallel_branches,
                data_expiration_days=data_expiration_days(),
                deployed_state=_deployed_state(pipeline),
            )

            # Prompt bindings (PIPE_018/019/020) — see create_pipeline.
            try:
                from routes._prompt_bindings import validate_bindings as _validate_bindings
            except ImportError:  # pragma: no cover — direct-module test path
                from ._prompt_bindings import validate_bindings as _validate_bindings

            validation.errors.extend(
                _validate_bindings(ctx.tenant_id, domain_nodes, definitions, ctx=ctx).errors
            )

            # Node settings against each node's catalog schema (PIPE_035) and links from
            # ports that cannot fire in the saved configuration (PIPE_039). Every node and
            # edge is checked: a save never stores a pipeline the handler would refuse.
            from domain.node_settings import validate_node_settings  # noqa: PLC0415
            from domain.port_firing import validate_port_firing  # noqa: PLC0415

            validation.errors.extend(validate_node_settings(domain_nodes, definitions))
            validation.errors.extend(validate_port_firing(domain_nodes, domain_edges, definitions))
            # Step settings outside their bounds (PIPE_037), on every step.
            from domain.step_settings import validate_step_settings  # noqa: PLC0415

            validation.errors.extend(validate_step_settings(domain_nodes, definitions))

            # Sub-pipeline composition cycles: reject
            # direct and transitive A→B→…→A references across STORED
            # definitions, fail-closed on unresolvable children (PIPE_016).
            try:
                from routes._composition import validate_composition
            except ImportError:  # pragma: no cover — direct-module test path
                from ._composition import validate_composition
            composition = validate_composition(
                ctx.tenant_id, pipelineId, domain_nodes, repository=repo
            )
            validation.errors.extend(composition.errors)

            if not validation.is_valid:
                try:
                    from routes._validation_errors import validation_failed_response
                except ImportError:  # pragma: no cover — direct-module test path
                    from ._validation_errors import validation_failed_response

                return validation_failed_response(validation.errors)

            settings = to_pipeline_settings(
                body.configuration.settings,
                identity=previous_configuration.settings.identity,
            )

            pipeline.configuration = PipelineConfiguration(
                nodes=domain_nodes,
                edges=domain_edges,
                settings=settings,
                variables=previous_configuration.variables,
            )
            # One versioning value per save. Only a definition change is
            # a new version: a move (layout) or a rename, note or pin (presentation)
            # cannot behave differently, so minting a version for one would push
            # environment aliases "behind" for nothing. Both are still written.
            updated_fields.extend(
                projections.save_kind(pipeline.configuration, previous_configuration)
            )

        # A pipeline with a run-as acts with that user's or team's access, so changing
        # what it does is lending that access: only someone who could set the run-as may.
        # Checked after the request's own run-as change, so clearing it in the same
        # request lifts this. A layout or presentation save changes no behaviour.
        if "configuration" in updated_fields:
            require_run_as_authority(ctx, pipeline, "change this pipeline's steps")

        pipeline.updated_by = ctx.user_id

        # A tenant edit (definition or presentation, not layout) moves the edit
        # counter the templates service reads.
        if "configuration" in updated_fields or "presentation" in updated_fields:
            pipeline.edit_revision = int(pipeline.edit_revision or 1) + 1

        # Auto-versioning: a definition change is a new version, and its row holds the
        # whole configuration as saved: every node with its parameters, version,
        # step settings, presentation and position, the edges and the settings. That is
        # the shape a deploy writes, so a draft and a deployed version hold the same record.
        if "configuration" in updated_fields:
            pipeline.current_version += 1
            snapshot = {"configuration": pipeline.configuration.model_dump(mode="json")}

        # The write is a definition-only update conditioned on the version_token
        # read above (and, for a rename, on name_revision): a deploy that finished,
        # or another edit or rename that landed, since then makes it fail rather
        # than silently revert that change.
        try:
            repo.update(ctx.tenant_id, pipeline, renamed_from=renamed_from, changed_by=ctx.user_id)
        except repo.ConditionalCheckFailed:
            raise PipelineChangedConcurrentlyError(pipelineId) from None

        if "configuration" in updated_fields:
            # The binding rows follow the saved configuration.
            try:
                from routes._prompt_bindings import record_bindings as _record_bindings
            except ImportError:  # pragma: no cover — direct-module test path
                from ._prompt_bindings import record_bindings as _record_bindings

            _record_bindings(
                ctx.tenant_id,
                pipelineId,
                pipeline.name,
                pipeline.configuration.nodes,
                _binding_definitions,
                ctx=ctx,
                user_id=ctx.user_id,
            )

        # Snapshot only once the record has committed, so a rejected (conflicting)
        # edit leaves no history row for a version the pipeline never reached.
        if "configuration" in updated_fields:
            repo.create_version(
                tenant_id=ctx.tenant_id,
                pipeline_id=pipelineId,
                version=pipeline.current_version,
                snapshot=snapshot,
            )

        logger.info(
            "Pipeline updated",
            extra={
                "pipeline_id": pipelineId,
                "tenant_id": ctx.tenant_id,
                "updated_fields": updated_fields,
            },
        )

        publish_event(
            PipelineUpdated(
                pipeline_id=pipelineId,
                tenant_id=ctx.tenant_id,
                updated_fields=updated_fields,
                updated_by=ctx.user_id,
            )
        )

        # The version the save produced, what is deployed and the status, so the
        # canvas header shows "Version N · not deployed" without a refetch.
        status = pipeline.status
        data = {
            "pipeline_id": pipelineId,
            "updated_fields": updated_fields,
            "current_version": pipeline.current_version,
            "deployed_version": pipeline.deployed_version,
            "status": status.value if hasattr(status, "value") else status,
        }
        return json_response(data=data)
