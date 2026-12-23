"""POST /pipelines/{pipelineId}/clone — Duplicate a pipeline with a new name."""

from __future__ import annotations

import copy
import os

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.events import PipelineCreated
from domain.models import DeploymentStatus
from domain.validation import normalize_pipeline_name, validate_pipeline_name
from infra.authorization import authorize
from infra.repositories import PipelineRepository
from pydantic import Field, field_validator

from shared_utilities import get_current_context, json_response, new_id, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

try:
    from routes._errors import PipelineNameTakenError
except ImportError:  # pragma: no cover — direct-module import path in tests
    from ._errors import PipelineNameTakenError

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
# Pydantic request model
# ---------------------------------------------------------------------------


class ClonePipelineRequest(BaseRequest):
    """Request body for POST /pipelines/{pipelineId}/clone."""

    name: str = Field(..., min_length=1, max_length=128)

    @field_validator("name")
    @classmethod
    def _normalize_name(cls, value: str) -> str:
        # Stored, uniqueness-checked, and validated in canonical form.
        return normalize_pipeline_name(value)


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_clone_pipeline_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/{pipelineId}/clone route on the given resolver."""

    @app.post("/pipelines/<pipelineId>/clone")
    @tracer.capture_method
    def clone_pipeline(pipelineId: str):
        """Clone a pipeline with a new name.

        Fetches the source pipeline, deep-copies its configuration,
        creates a new pipeline with a new ID and DRAFT status.
        Returns 201 with the new pipeline_id.
        """
        ctx = get_current_context()
        body = parse_request_body(app, ClonePipelineRequest)
        repo = _get_repository()

        # Validate new name format
        name_validation = validate_pipeline_name(body.name)
        if not name_validation.is_valid:
            from aws_lambda_powertools.event_handler.exceptions import BadRequestError

            errors = [{"code": e.code, "message": e.message} for e in name_validation.errors]
            raise BadRequestError(str(errors))

        # Fetch source pipeline
        source = repo.get(ctx.tenant_id, pipelineId)
        if not source:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: cloning reads the source — VIEW grant.
        authorize("view", source)

        # Check name uniqueness
        if not repo.check_name_unique(ctx.tenant_id, body.name):
            # 409, same class and code as create and rename.
            raise PipelineNameTakenError(body.name)

        # Deep-copy configuration
        cloned_config = copy.deepcopy(source.configuration)

        # Prompt bindings (PIPE_018/019/020): the source may bind a prompt that
        # has since been archived or renamed its variables; the clone is a new save
        # and gets the same check create and update run. The node versions are the
        # source's pins, so the definitions are resolved for those exact versions.
        if cloned_config.nodes:
            try:
                from routes import _catalog
                from routes._prompt_bindings import validate_bindings as _validate_bindings
            except ImportError:  # pragma: no cover — direct-module test path
                from . import _catalog
                from ._prompt_bindings import validate_bindings as _validate_bindings

            node_versions = {n.node_type: n.version for n in cloned_config.nodes if n.version}
            definitions, _known = _catalog.resolve_catalog_definitions(
                {n.node_type for n in cloned_config.nodes}, node_versions
            )
            binding_errors = _validate_bindings(
                ctx.tenant_id, cloned_config.nodes, definitions, ctx=ctx
            ).errors
            if binding_errors:
                try:
                    from routes._validation_errors import validation_failed_response
                except ImportError:  # pragma: no cover — direct-module test path
                    from ._validation_errors import validation_failed_response

                return validation_failed_response(binding_errors)
        else:
            definitions = {}

        # Create new pipeline
        from domain.models import Pipeline

        new_pipeline_id = new_id()
        now = utc_iso()

        pipeline = Pipeline(
            pipeline_id=new_pipeline_id,
            tenant_id=ctx.tenant_id,
            name=body.name,
            description=source.description,
            active=False,
            status=DeploymentStatus.DRAFT,
            configuration=cloned_config,
            current_version=1,
            team_id=source.team_id,
            project_id=source.project_id,
            owner_id=ctx.user_id,
            created_by=ctx.user_id,
            created_at=now,
            updated_by=ctx.user_id,
        )

        repo.create(ctx.tenant_id, pipeline)

        # The id exists now: the clone's own binding rows.
        if cloned_config.nodes:
            try:
                from routes._prompt_bindings import record_bindings as _record_bindings
            except ImportError:  # pragma: no cover — direct-module test path
                from ._prompt_bindings import record_bindings as _record_bindings

            _record_bindings(
                ctx.tenant_id,
                new_pipeline_id,
                body.name,
                cloned_config.nodes,
                definitions,
                ctx=ctx,
                user_id=ctx.user_id,
            )

        logger.info(
            "Pipeline cloned",
            extra={
                "source_pipeline_id": pipelineId,
                "new_pipeline_id": new_pipeline_id,
                "tenant_id": ctx.tenant_id,
            },
        )

        publish_event(
            PipelineCreated(
                pipeline_id=new_pipeline_id,
                tenant_id=ctx.tenant_id,
                name=body.name,
                created_by=ctx.user_id,
            )
        )

        return json_response(
            data={"pipeline_id": new_pipeline_id, "status": DeploymentStatus.DRAFT.value},
            status_code=201,
        )
