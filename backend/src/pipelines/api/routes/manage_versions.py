"""Version management routes for pipelines.

GET /pipelines/{id}/versions — list versions
GET /pipelines/{id}/versions/compare — diff two versions
POST /pipelines/{id}/rollback — rollback to a previous version

"""

from __future__ import annotations

import json
import os

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.openapi.params import Query
from domain.events import PipelineUpdated
from domain.models import PipelineConfiguration
from domain.services import VersionDiffEngine
from domain.version_graph import NoGraphToRestore, configuration_to_restore
from infra.authorization import authorize

try:
    from routes._run_as import require_run_as_authority
except ImportError:  # pragma: no cover — direct-module import path in tests
    from ._run_as import require_run_as_authority
from infra.repositories import PipelineRepository
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ConflictError, NotFoundError, ValidationError
from shared_utilities.models import BaseRequest

logger = Logger(child=True)
tracer = Tracer()

_repository: PipelineRepository | None = None


def _get_repository() -> PipelineRepository:
    global _repository
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


class RollbackRequest(BaseRequest):
    """Request body for POST /pipelines/{id}/rollback."""

    target_version: int = Field(..., ge=1, description="Version number to rollback to")


def register_version_routes(app: APIGatewayRestResolver) -> None:
    """Register version management routes."""

    @app.get("/pipelines/<pipelineId>/versions")
    @tracer.capture_method
    def list_versions(
        pipelineId: str,
        page_size: int = Query(default=50, ge=1, le=100, alias="pageSize"),
        cursor: str | None = Query(default=None),
    ):
        """List all versions for a pipeline, sorted by version number."""
        ctx = get_current_context()
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: version history is a VIEW surface.
        authorize("view", pipeline)

        items, next_cursor = repo.list_versions(
            ctx.tenant_id, pipelineId, limit=page_size, cursor=cursor
        )

        versions = []
        for item in items:
            versions.append(
                {
                    "version": item.get("version"),
                    "created_at": item.get("created_at"),
                    "pipeline_id": pipelineId,
                }
            )

        return json_response(
            data={
                "versions": versions,
                "next_cursor": next_cursor,
                "pipeline_id": pipelineId,
                "current_version": pipeline.current_version,
            }
        )

    @app.get("/pipelines/<pipelineId>/versions/compare")
    @tracer.capture_method
    def compare_versions(
        pipelineId: str,
        version_a: int = Query(default=1, ge=1),
        version_b: int = Query(default=2, ge=1),
    ):
        """Compare two versions and return a structured diff."""
        ctx = get_current_context()
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: version history is a VIEW surface.
        authorize("view", pipeline)

        items_a, _ = repo.list_versions(ctx.tenant_id, pipelineId, limit=1000)
        snapshot_a = None
        snapshot_b = None
        for item in items_a:
            v = item.get("version")
            if v == version_a:
                raw = item.get("snapshot", "{}")
                snapshot_a = json.loads(raw) if isinstance(raw, str) else raw
            if v == version_b:
                raw = item.get("snapshot", "{}")
                snapshot_b = json.loads(raw) if isinstance(raw, str) else raw

        if snapshot_a is None:
            raise NotFoundError(f"Version {version_a} not found")
        if snapshot_b is None:
            raise NotFoundError(f"Version {version_b} not found")

        diff = VersionDiffEngine.compare_versions(snapshot_a, snapshot_b)

        # Version snapshots embed node `configuration` payloads keyed by
        # manifest field names — keep them verbatim in the diff output.
        return json_response(
            data={
                "pipeline_id": pipelineId,
                "version_a": version_a,
                "version_b": version_b,
                "diff": diff,
            },
            preserve_keys=frozenset({"configuration", "event_params"}),
        )

    @app.post("/pipelines/<pipelineId>/rollback")
    @tracer.capture_method
    def rollback_pipeline(pipelineId: str):
        """Restore version M: the pipeline's configuration becomes M's, recorded as N+1."""
        ctx = get_current_context()
        body = parse_request_body(app, RollbackRequest)
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: rollback repoints the live version —
        # a PROMOTE surface.
        authorize("promote", pipeline)
        # A rollback changes what the pipeline does, to a version anyone may have saved
        # before its run-as was set.
        require_run_as_authority(ctx, pipeline, "roll this pipeline back")

        if body.target_version >= pipeline.current_version:
            from aws_lambda_powertools.event_handler.exceptions import BadRequestError

            raise BadRequestError(
                f"Target version {body.target_version} must be less than current version {pipeline.current_version}"
            )

        # Restore: the pipeline's configuration becomes the one the target
        # version held, so the canvas, the next save and the next deploy use it. The
        # history keeps every version; the restore is a new version N+1.
        if repo.get_version(ctx.tenant_id, pipelineId, body.target_version) is None:
            raise NotFoundError(f"Version {body.target_version} not found")
        try:
            restored = configuration_to_restore(
                lambda v: repo.get_version(ctx.tenant_id, pipelineId, v), body.target_version
            )
            configuration = PipelineConfiguration.model_validate(restored)
        except NoGraphToRestore:
            raise ValidationError(
                f"Version {body.target_version} has no recorded pipeline to restore"
            ) from None
        except ValueError as exc:
            raise ValidationError(
                f"Version {body.target_version} can no longer be restored: {exc}"
            ) from None

        new_version = pipeline.current_version + 1
        pipeline.configuration = configuration
        pipeline.current_version = new_version
        pipeline.edit_revision = int(pipeline.edit_revision or 1) + 1
        pipeline.updated_by = ctx.user_id
        # Conditioned on the version_token read above: a deploy or edit that
        # landed meanwhile makes this a 409 rather than being reverted.
        try:
            repo.update(ctx.tenant_id, pipeline)
        except repo.ConditionalCheckFailed:
            conflict = ConflictError(
                f"Pipeline {pipelineId} changed since it was loaded; reload and retry"
            )
            conflict.error_code = "PIPE_022"  # same code as the PATCH conflict
            raise conflict from None

        repo.create_version(
            tenant_id=ctx.tenant_id,
            pipeline_id=pipelineId,
            version=new_version,
            snapshot={"configuration": configuration.model_dump(mode="json")},
        )

        publish_event(
            PipelineUpdated(
                pipeline_id=pipelineId,
                tenant_id=ctx.tenant_id,
                updated_fields=["configuration"],
                updated_by=ctx.user_id,
            )
        )

        logger.info(
            "Pipeline rolled back",
            extra={
                "pipeline_id": pipelineId,
                "from_version": new_version - 1,
                "to_version": body.target_version,
                "new_version": new_version,
            },
        )

        return json_response(
            data={
                "pipeline_id": pipelineId,
                "new_version": new_version,
                "rolled_back_to": body.target_version,
                # The restored definition runs once the pipeline is deployed again;
                # the UI offers Deploy.
                "configuration_restored": True,
                "redeploy_required": True,
            }
        )
