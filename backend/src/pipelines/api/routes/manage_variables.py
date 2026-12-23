"""Variable management API routes for the Pipelines Service.

Provides CRUD operations for pipeline variable definitions, environment
overrides, and a design-time variable resolution preview endpoint.

Routes:
    GET    /pipelines/{pipelineId}/variables          — Get variable definitions
    PUT    /pipelines/{pipelineId}/variables          — Update variable definitions
    GET    /pipelines/{pipelineId}/environments       — List environments
    PUT    /pipelines/{pipelineId}/environments/{env} — Set environment overrides
    POST   /pipelines/{pipelineId}/variables/resolve  — Design-time dry run

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response, content_types
from domain.environment import (
    DEFAULT_ENVIRONMENTS,
    EnvironmentConfig,
    EnvironmentManager,
)
from domain.models import (
    VariableDefinition,
    VariablesConfig,
    VariableType,
)
from domain.variable_resolver import (
    ResolutionContext,
    VariableResolutionError,
    VariableResolver,
)
from infra.authorization import authorize_pipeline_id

try:
    from routes._run_as import require_run_as_authority
except ImportError:  # pragma: no cover — direct-module import path in tests
    from ._run_as import require_run_as_authority
from pydantic import BaseModel, Field

from shared_utilities.models import BaseRequest

tracer = Tracer()

# ---------------------------------------------------------------------------
# Pydantic request/response models
# ---------------------------------------------------------------------------


class VariableDefinitionModel(BaseModel):
    """A single variable definition for API input/output."""

    name: str = Field(..., min_length=1, max_length=128)
    type: str = Field(..., pattern=r"^(string|number|boolean)$")
    default: str | int | float | bool | None = None
    validations: dict[str, Any] | None = None


class UpdateVariablesRequest(BaseRequest):
    """Request body for PUT /pipelines/{pipelineId}/variables."""

    definitions: list[VariableDefinitionModel] = Field(..., min_length=0, max_length=100)


class EnvironmentOverridesRequest(BaseRequest):
    """Request body for PUT /pipelines/{pipelineId}/environments/{env}."""

    overrides: dict[str, Any] = Field(default_factory=dict)


class ResolveVariablesRequest(BaseRequest):
    """Request body for POST /pipelines/{pipelineId}/variables/resolve."""

    environment: str = Field(..., min_length=1, max_length=64)
    runtime_overrides: dict[str, Any] = Field(default_factory=dict)
    variable_names: list[str] | None = None


# ---------------------------------------------------------------------------
# In-memory stub storage (to be replaced by PipelineRepository)
# ---------------------------------------------------------------------------

_stub_variables: dict[str, VariablesConfig] = {}
_stub_environments: dict[str, dict[str, EnvironmentConfig]] = {}


def _get_variables_config(pipeline_id: str) -> VariablesConfig:
    """Get or create a stub VariablesConfig for a pipeline."""
    if pipeline_id not in _stub_variables:
        _stub_variables[pipeline_id] = VariablesConfig()
    return _stub_variables[pipeline_id]


def _get_environment_manager(pipeline_id: str) -> EnvironmentManager:
    """Get or create a stub EnvironmentManager for a pipeline."""
    if pipeline_id not in _stub_environments:
        _stub_environments[pipeline_id] = dict(DEFAULT_ENVIRONMENTS)
    return EnvironmentManager(_stub_environments[pipeline_id])


# Public accessors — shared with the promotion-preview and alias routes
# so every promotion surface reads the SAME environment/variable state.


def get_environment_manager_for(pipeline_id: str) -> EnvironmentManager:
    """Return the pipeline's EnvironmentManager (promotion guards live here)."""
    return _get_environment_manager(pipeline_id)


def get_variables_state(pipeline_id: str) -> VariablesConfig:
    """Return the pipeline's VariablesConfig (definitions + env overrides)."""
    return _get_variables_config(pipeline_id)


# ---------------------------------------------------------------------------
# Helper: convert domain models to dicts
# ---------------------------------------------------------------------------


def _variable_def_to_dict(vd: VariableDefinition) -> dict[str, Any]:
    """Serialize a VariableDefinition to a JSON-safe dict."""
    result: dict[str, Any] = {
        "name": vd.name,
        "type": vd.type.value,
    }
    if vd.default is not None:
        result["default"] = vd.default
    if vd.validations is not None:
        validations: dict[str, Any] = {}
        if vd.validations.min is not None:
            validations["min"] = vd.validations.min
        if vd.validations.max is not None:
            validations["max"] = vd.validations.max
        if vd.validations.enum is not None:
            validations["enum"] = vd.validations.enum
        if vd.validations.pattern is not None:
            validations["pattern"] = vd.validations.pattern
        if validations:
            result["validations"] = validations
    return result


def _env_config_to_dict(env: EnvironmentConfig) -> dict[str, Any]:
    """Serialize an EnvironmentConfig to a JSON-safe dict."""
    return {
        "slug": env.slug,
        "name": env.name,
        "description": env.description,
        "promotion_source": env.promotion_source,
    }


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def _authorize_variables(action: str, pipeline_id: str) -> None:
    """One decision point for the variables/environments surface.

    Resolves the pipeline in the caller's tenant then asks ``authorize`` —
    view for reads, edit for writes.
    """
    from shared_utilities import get_current_context

    ctx = get_current_context()
    pipeline = authorize_pipeline_id(action, ctx.tenant_id, pipeline_id)
    # A variable can name the collection a step writes to, so a write to the variables of
    # a pipeline with a run-as is a change to what it does with that actor's access.
    if action == "edit":
        require_run_as_authority(ctx, pipeline, "change this pipeline's variables")


def register_variable_routes(app: APIGatewayRestResolver) -> None:
    """Register all variable management routes on the given resolver."""

    @app.get("/pipelines/<pipelineId>/variables")
    @tracer.capture_method
    def get_variables(pipelineId: str) -> dict:
        """Return variable definitions for a pipeline.

        Returns:
            JSON with ``definitions`` list and ``environments`` dict.
        """
        _authorize_variables("view", pipelineId)
        config = _get_variables_config(pipelineId)
        return {
            "pipeline_id": pipelineId,
            "definitions": [_variable_def_to_dict(d) for d in config.definitions],
            "environments": config.environments,
        }

    @app.put("/pipelines/<pipelineId>/variables")
    @tracer.capture_method
    def update_variables(pipelineId: str) -> dict:
        """Update variable definitions for a pipeline.

        Expects a JSON body with a ``definitions`` list.
        """
        _authorize_variables("edit", pipelineId)
        body = app.current_event.json_body or {}
        request = UpdateVariablesRequest(**body)

        from domain.models import VariableValidations

        definitions: list[VariableDefinition] = []
        for item in request.definitions:
            validations = None
            if item.validations:
                validations = VariableValidations(
                    min=item.validations.get("min"),
                    max=item.validations.get("max"),
                    enum=item.validations.get("enum"),
                    pattern=item.validations.get("pattern"),
                )
            definitions.append(
                VariableDefinition(
                    name=item.name,
                    type=VariableType(item.type),
                    default=item.default,
                    validations=validations,
                )
            )

        config = _get_variables_config(pipelineId)
        config.definitions = definitions
        _stub_variables[pipelineId] = config

        return {
            "pipeline_id": pipelineId,
            "definitions": [_variable_def_to_dict(d) for d in config.definitions],
            "message": "Variable definitions updated",
        }

    @app.get("/pipelines/<pipelineId>/environments")
    @tracer.capture_method
    def list_environments(pipelineId: str) -> dict:
        """List environments for a pipeline with their overrides."""
        _authorize_variables("view", pipelineId)
        manager = _get_environment_manager(pipelineId)
        config = _get_variables_config(pipelineId)

        environments = []
        for slug, env in manager.environments.items():
            env_data = _env_config_to_dict(env)
            env_data["overrides"] = config.environments.get(slug, {})
            environments.append(env_data)

        return {
            "pipeline_id": pipelineId,
            "environments": environments,
        }

    @app.put("/pipelines/<pipelineId>/environments/<env>")
    @tracer.capture_method
    def set_environment_overrides(pipelineId: str, env: str) -> dict:
        """Set environment-specific variable overrides."""
        _authorize_variables("edit", pipelineId)
        # Validate environment exists
        manager = _get_environment_manager(pipelineId)
        try:
            manager.get_environment(env)
        except Exception:
            return Response(
                status_code=404,
                content_type=content_types.APPLICATION_JSON,
                body='{"error": "ENV_001", "message": "Environment \'' + env + "' not found\"}",
            )

        body = app.current_event.json_body or {}
        request = EnvironmentOverridesRequest(**body)

        config = _get_variables_config(pipelineId)
        config.environments[env] = request.overrides
        _stub_variables[pipelineId] = config

        return {
            "pipeline_id": pipelineId,
            "environment": env,
            "overrides": request.overrides,
            "message": f"Environment overrides for '{env}' updated",
        }

    @app.post("/pipelines/<pipelineId>/variables/resolve")
    @tracer.capture_method
    def resolve_variables(pipelineId: str) -> dict:
        """Design-time dry run of variable resolution.

        Resolves all (or specified) variable definitions against the
        4-layer hierarchy for the given environment, without executing
        the pipeline.
        """
        _authorize_variables("view", pipelineId)
        body = app.current_event.json_body or {}
        request = ResolveVariablesRequest(**body)

        config = _get_variables_config(pipelineId)
        resolver = VariableResolver()

        # Build pipeline-level env overrides for the target environment
        pipeline_env_overrides = config.environments.get(request.environment, {})

        # Determine which variables to resolve
        var_names = request.variable_names
        if var_names is None:
            var_names = [d.name for d in config.definitions]

        results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        for var_name in var_names:
            # Find the variable definition
            var_def = next((d for d in config.definitions if d.name == var_name), None)

            context = ResolutionContext(
                variable_definitions=config.definitions,
                runtime_overrides=request.runtime_overrides,
                pipeline_env_overrides=pipeline_env_overrides,
                environment_slug=request.environment,
                env_metadata={"slug": request.environment},
            )

            try:
                value = resolver.resolve_variable(f"vars.{var_name}", context)
                results.append(
                    {
                        "name": var_name,
                        "resolved_value": value,
                        "type": var_def.type.value if var_def else None,
                    }
                )
            except VariableResolutionError as exc:
                errors.append(
                    {
                        "name": var_name,
                        "error_code": exc.code,
                        "message": exc.message,
                    }
                )

        return {
            "pipeline_id": pipelineId,
            "environment": request.environment,
            "resolved": results,
            "errors": errors,
        }
