"""POST /pipelines — Create a new pipeline, optionally kicking off deployment.

The route supports two flows:

* ``deploy=false`` (default) — persist the pipeline row with
  ``status=DRAFT`` and return **201 Created**. No Deploy Lambda is
  invoked.
* ``deploy=true`` — mint a fresh ``version_token``, persist the row with
  ``status=INITIALIZING``, async-invoke the Deploy Lambda
  (``InvocationType='Event'``) with ``action=deploy`` and return
  **202 Accepted** along with the new token. The API never waits for the
  provisioning tiers — the optimistic-lock discipline guarantees that
  concurrent redeploys are serialised downstream.

The previous PipelineCreator Step Functions orchestrator has been
removed — everything now flows through ``lambda.invoke`` against the
HEAVY deploy worker.

"""

from __future__ import annotations

import json
import os
import uuid
from typing import TYPE_CHECKING

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    InternalServerError,
)
from domain.derived_params import apply_derived
from domain.events import PipelineCreated, PipelineCreatedFromTemplate
from domain.models import (
    DeploymentStatus,
    EdgeConfig,
    NodeConfig,
    Pipeline,
    PipelineConfiguration,
)
from domain.satellite_validation import (
    InvalidSatelliteTargetError,
    validate_satellite_target,
)
from domain.validation import normalize_pipeline_name, validate_pipeline_configuration
from infra.repositories import PipelineRepository
from pydantic import Field, field_validator

from shared_utilities import get_current_context, json_response, new_id, parse_request_body
from shared_utilities.activity import user_label
from shared_utilities.events import publish_event
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

try:
    from routes import _catalog
    from routes._errors import PipelineNameTakenError
    from routes._settings import PipelineSettingsRequest, data_expiration_days, to_pipeline_settings
    from routes._step_settings import RetryPolicyRequest, StepComputeRequest, step_settings_kwargs
except ImportError:  # pragma: no cover — direct-module import path in tests
    from . import _catalog
    from ._errors import PipelineNameTakenError
    from ._settings import PipelineSettingsRequest, data_expiration_days, to_pipeline_settings
    from ._step_settings import RetryPolicyRequest, StepComputeRequest, step_settings_kwargs

if TYPE_CHECKING:
    from shared_utilities.request_context import RequestContext

logger = Logger(child=True)
tracer = Tracer()

# ---------------------------------------------------------------------------
# Lazy repository / Lambda client initialization
# ---------------------------------------------------------------------------

_repository: PipelineRepository | None = None
_lambda_client = None


def _get_repository() -> PipelineRepository:
    global _repository
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


def _get_lambda_client():
    """Return a boto3 Lambda client for async-invoking the Deploy Lambda.

    Tests patch this module-level singleton directly so they can assert
    the exact ``InvocationType`` and payload used on the invocation.
    """
    global _lambda_client
    if _lambda_client is None:
        _lambda_client = boto3.client("lambda")
    return _lambda_client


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
    category: str = Field(...)
    execution_pattern: str = Field(...)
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


class CreatePipelineRequest(BaseRequest):
    """Request body for POST /pipelines."""

    name: str = Field(..., min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    configuration: PipelineConfigurationRequest = Field(
        default_factory=PipelineConfigurationRequest
    )
    # Team scope: a pipeline with ``team_id`` set is
    # team-scoped — grants on it reach only members of the owning team
    # Setting it requires the caller to be a member of that team.
    team_id: str | None = None
    #: Adopt node patch releases automatically and redeploy. Default on.
    auto_adopt_patches: bool = True
    project_id: str | None = None
    # Template lineage — set by the templates-service import/instantiate
    # engine so the created pipeline records the template it was minted
    # from. When ``template_id`` is present the create event is emitted as
    # ``PipelineCreatedFromTemplate`` instead of ``PipelineCreated``.
    template_id: str | None = None
    template_version: str | None = None
    # Satellite deployment fields (Region-Aware Pipelines)
    execution_region: str | None = Field(default=None, max_length=25)
    execution_account_id: str | None = Field(default=None, pattern=r"^\d{12}$")
    # Deployment flag — when ``True`` the Deploy Lambda is async-invoked
    # immediately and the pipeline is created in ``INITIALIZING``. When
    # ``False`` (default) the pipeline is persisted as ``DRAFT`` with no
    # downstream side-effects.
    deploy: bool = False

    @field_validator("name")
    @classmethod
    def _normalize_name(cls, value: str) -> str:
        # Stored, uniqueness-checked, and validated in canonical form.
        return normalize_pipeline_name(value)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_domain_nodes(nodes: list[NodeConfigRequest]) -> list[NodeConfig]:
    """Convert request node models to domain NodeConfig."""
    return [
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
        for n in nodes
    ]


def _to_domain_edges(edges: list[EdgeConfigRequest]) -> list[EdgeConfig]:
    """Convert request edge models to domain EdgeConfig."""
    return [
        EdgeConfig(
            id=e.id,
            source=e.source,
            source_handle=e.source_handle,
            target=e.target,
            target_handle=e.target_handle,
            data_type=e.data_type,
            is_primary=e.is_primary,
        )
        for e in edges
    ]


def _resolve_satellite_target(
    body: CreatePipelineRequest,
    tenant_id: str,
):
    """Validate satellite target when region/account fields are supplied."""
    if not (body.execution_region or body.execution_account_id):
        return None

    primary_region = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")
    primary_account_id = os.environ.get("PRIMARY_ACCOUNT_ID", "")

    def _query_active_satellites(tid: str) -> list[dict]:
        from config.infra.satellite_repository import SatelliteRepository

        config_table = os.environ.get("CONFIG_TABLE_NAME", "")
        if not config_table:
            return []
        sat_repo = SatelliteRepository(config_table)
        return sat_repo.query_by_status(tid, "active")

    try:
        return validate_satellite_target(
            execution_region=body.execution_region,
            execution_account_id=body.execution_account_id,
            tenant_id=tenant_id,
            primary_region=primary_region,
            primary_account_id=primary_account_id,
            query_active_satellites=_query_active_satellites,
        )
    except ValueError as exc:
        raise BadRequestError(str(exc)) from None
    except InvalidSatelliteTargetError as exc:
        available = [
            {
                "satellite_id": s.satellite_id,
                "region": s.region,
                "account_id": s.account_id,
            }
            for s in exc.available_satellites
        ]
        raise BadRequestError(
            str(
                [
                    {
                        "code": "INVALID_SATELLITE_TARGET",
                        "message": str(exc),
                        "available_satellites": available,
                    }
                ]
            )
        ) from None


def _resolve_principal_type(ctx: RequestContext) -> str:
    """Return the authorizer principal type for the current request.

    Falls back to ``user`` when nothing identifying is in the claims —
    every authenticated request must come through one of the auth
    strategies (JWT / IAM / API Key) so this is just a defensive default
    that won't break legacy callers.
    """
    claims = ctx.raw_claims or {}
    principal_type = claims.get("principalType") or claims.get("principal_type") or ""
    if principal_type:
        return str(principal_type).lower()
    # Custom-authorizer JWT path always sets principalType. If we get
    # here we're likely in tests or a misconfigured route — assume user.
    return "user"


def _async_invoke_deploy_lambda(
    *,
    pipeline_id: str,
    tenant_id: str,
    version_token: str,
    user_id: str | None,
    creator_principal_type: str,
    pipeline_name: str,
) -> None:
    """Async-invoke the Deploy Lambda with ``action=deploy``.

    Uses ``InvocationType='Event'`` so the API layer never waits for
    provisioning. Payload is serialised to bytes with UTF-8 encoding
    (raw ``dict`` is not accepted by ``boto3.client('lambda').invoke``).
    """
    function_arn = os.environ.get("DEPLOY_PIPELINE_FN_ARN", "")
    if not function_arn:
        logger.error(
            "DEPLOY_PIPELINE_FN_ARN not configured",
            extra={"pipeline_id": pipeline_id},
        )
        raise InternalServerError("Deploy Lambda is not configured")

    payload = {
        "action": "deploy",
        "pipeline_id": pipeline_id,
        "tenant_id": tenant_id,
        "version_token": version_token,
        "user_id": user_id or "",
        # Who asked, by name: the worker has no request context to label its events.
        "user_label": user_label(get_current_context()),
        "creator_principal_type": creator_principal_type,
        "pipeline_name": pipeline_name,
    }

    client = _get_lambda_client()
    client.invoke(
        FunctionName=function_arn,
        InvocationType="Event",
        Payload=json.dumps(payload).encode("utf-8"),
    )

    logger.info(
        "Deploy Lambda async-invoked",
        extra={
            "pipeline_id": pipeline_id,
            "tenant_id": tenant_id,
            "version_token": version_token,
        },
    )


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_create_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines route on the given resolver."""

    @app.post("/pipelines")
    @tracer.capture_method
    def create_pipeline():
        """Create a pipeline; optionally async-deploy it.

        See the module docstring for the full contract.
        """
        ctx = get_current_context()
        body = parse_request_body(app, CreatePipelineRequest)
        creator_principal_type = _resolve_principal_type(ctx)

        # Team scope: setting team_id requires the caller to be
        # a member of that team — scope is set on purpose, never smuggled.
        if body.team_id and body.team_id not in set(ctx.teams or []):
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

        # Convert to domain models for validation
        domain_nodes = _to_domain_nodes(body.configuration.nodes)
        domain_edges = _to_domain_edges(body.configuration.edges)

        # Resolve node truth from the live Nodes catalog (fail closed on
        # unreachable catalog — CircuitBreakerOpenError → 503).
        node_types = {n.node_type for n in domain_nodes}
        # Resolve declared version ranges against this deployment's catalog and pin
        # them — one version per node type — before the definitions are fetched.
        _catalog.resolve_node_version_ranges(domain_nodes)
        node_versions = {n.node_type: n.version for n in domain_nodes if n.version}
        definitions, known_types = _catalog.resolve_catalog_definitions(node_types, node_versions)

        # Pin the as-ran node version from the same catalog answer the
        # graph is validated against — see _catalog.pin_node_versions.
        _catalog.pin_node_versions(domain_nodes, definitions)
        # Derived parameters are the server's to compute: recomputed on every
        # save, so a body from the API or a template runs with the right value.
        for override in apply_derived(domain_nodes, definitions):
            logger.warning("Derived parameter recomputed on save", extra=override)

        # Validate pipeline configuration (name + graph + catalog)
        validation = validate_pipeline_configuration(
            domain_nodes,
            domain_edges,
            body.name,
            node_definitions=definitions,
            known_node_types=known_types,
            state_settings=body.configuration.settings.state,
            parallel_branches=body.configuration.settings.parallel_branches,
            data_expiration_days=data_expiration_days(),
        )
        # Prompt bindings (PIPE_018/019/020): every node that runs a prompt must
        # name one that exists here and map exactly the slots it declares. Checked
        # at save so a renamed slot fails HERE, not as an empty render at execution.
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
        # Step settings outside their bounds (PIPE_037).
        from domain.step_settings import validate_step_settings  # noqa: PLC0415

        validation.errors.extend(validate_step_settings(domain_nodes, definitions))
        if not validation.is_valid:
            try:
                from routes._validation_errors import validation_failed_response
            except ImportError:  # pragma: no cover — direct-module test path
                from ._validation_errors import validation_failed_response

            return validation_failed_response(validation.errors)

        # Check name uniqueness within tenant. A 409 carrying PIPE_003 as its code, so a
        # caller can tell "this name is taken" from every other refusal without parsing
        # a message — the template engine classifies a create on exactly that code.
        repo = _get_repository()
        if not repo.check_name_unique(ctx.tenant_id, body.name):
            raise PipelineNameTakenError(body.name)

        satellite_target = _resolve_satellite_target(body, ctx.tenant_id)

        settings = to_pipeline_settings(body.configuration.settings)

        configuration = PipelineConfiguration(
            nodes=domain_nodes,
            edges=domain_edges,
            settings=settings,
        )

        pipeline_id = new_id()
        now = utc_iso()

        # Determine initial status + optional version_token.
        if body.deploy:
            initial_status = DeploymentStatus.INITIALIZING
            version_token = uuid.uuid4().hex
        else:
            initial_status = DeploymentStatus.DRAFT
            version_token = None

        pipeline = Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=ctx.tenant_id,
            name=body.name,
            description=body.description,
            active=False,
            status=initial_status,
            configuration=configuration,
            current_version=1,
            source_template_id=body.template_id,
            source_template_version=body.template_version,
            team_id=body.team_id,
            auto_adopt_patches=body.auto_adopt_patches,
            project_id=body.project_id,
            owner_id=ctx.user_id,
            created_by=ctx.user_id,
            creator_principal_type=creator_principal_type,
            created_at=now,
            updated_by=ctx.user_id,
            execution_region=satellite_target.execution_region if satellite_target else None,
            execution_account_id=(
                satellite_target.execution_account_id if satellite_target else None
            ),
            satellite_id=satellite_target.satellite_id if satellite_target else None,
            version_token=version_token,
        )

        repo.create(ctx.tenant_id, pipeline)
        # Version 1's row, as every later save writes its own: without it a pipeline
        # that was never deployed has no version 1 to compare with or restore.
        repo.create_version(
            tenant_id=ctx.tenant_id,
            pipeline_id=pipeline_id,
            version=1,
            snapshot={"configuration": configuration.model_dump(mode="json")},
        )

        # The id exists now: write the prompt binding rows and announce them.
        try:
            from routes._prompt_bindings import record_bindings as _record_bindings
        except ImportError:  # pragma: no cover — direct-module test path
            from ._prompt_bindings import record_bindings as _record_bindings

        _record_bindings(
            ctx.tenant_id,
            pipeline_id,
            body.name,
            domain_nodes,
            definitions,
            ctx=ctx,
            user_id=ctx.user_id,
        )

        logger.info(
            "Pipeline created",
            extra={
                "pipeline_id": pipeline_id,
                "tenant_id": ctx.tenant_id,
                "pipeline_name": body.name,
                "deploy_requested": body.deploy,
                "initial_status": initial_status.value,
            },
        )

        # Emit the template-aware event variant when this pipeline was
        # instantiated from an internal template so consumers can attribute
        # it back to the source template lineage.
        if body.template_id:
            publish_event(
                PipelineCreatedFromTemplate(
                    pipeline_id=pipeline_id,
                    tenant_id=ctx.tenant_id,
                    name=body.name,
                    created_by=ctx.user_id,
                    creator_principal_type=creator_principal_type,
                    source_template_id=body.template_id,
                    source_template_version=body.template_version or "",
                )
            )
        else:
            publish_event(
                PipelineCreated(
                    pipeline_id=pipeline_id,
                    tenant_id=ctx.tenant_id,
                    name=body.name,
                    created_by=ctx.user_id,
                    creator_principal_type=creator_principal_type,
                )
            )

        if not body.deploy:
            return json_response(
                data={
                    "pipeline_id": pipeline_id,
                    "status": DeploymentStatus.DRAFT.value,
                    # The version the canvas now holds: a new pipeline
                    # is version 1 and nothing is deployed yet.
                    "current_version": 1,
                    "deployed_version": None,
                },
                status_code=201,
            )

        # Deploy path — async-invoke the Deploy Lambda.
        assert version_token is not None  # narrow for type-checkers
        try:
            _async_invoke_deploy_lambda(
                pipeline_id=pipeline_id,
                tenant_id=ctx.tenant_id,
                version_token=version_token,
                user_id=ctx.user_id,
                creator_principal_type=creator_principal_type,
                pipeline_name=body.name,
            )
        except InternalServerError:
            # DEPLOY_PIPELINE_FN_ARN not configured — already logged.
            repo.update_status(ctx.tenant_id, pipeline_id, DeploymentStatus.FAILED.value)
            raise
        except Exception:
            logger.exception(
                "Failed to async-invoke Deploy Lambda",
                extra={"pipeline_id": pipeline_id},
            )
            repo.update_status(ctx.tenant_id, pipeline_id, DeploymentStatus.FAILED.value)
            raise InternalServerError("Failed to start pipeline deployment") from None

        return json_response(
            data={
                "pipeline_id": pipeline_id,
                "status": DeploymentStatus.INITIALIZING.value,
                "version_token": version_token,
                "current_version": 1,
                "deployed_version": None,
            },
            status_code=202,
        )
