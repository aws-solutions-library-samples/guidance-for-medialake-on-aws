"""Alias management routes for pipelines.

GET /pipelines/{id}/aliases — list aliases with environment truth (env → alias
→ served version + "N behind" gap)
PUT /pipelines/{id}/aliases/{alias} — point alias to a specific version — the
guarded promote operation

The alias-move operation IS the promotion mechanism, so **enforcement
lives here on the operation itself** — ``authorize('promote', pipeline)``
(the single decision point) plus the server-evaluated ``promotionSource``
guard. No path (UI or API-direct) bypasses it, rejected moves share one error
contract, and every successful move emits an audit event.

"""

from __future__ import annotations

import os
from dataclasses import dataclass

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.promotion import (
    derive_source_environment,
    evaluate_promotion_guard,
    versions_behind,
)
from infra.authorization import authorize

try:
    from routes._run_as import require_run_as_authority
except ImportError:  # pragma: no cover — direct-module import path in tests
    from ._run_as import require_run_as_authority
from infra.repositories import PipelineRepository
from pydantic import Field

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)
tracer = Tracer()

_repository: PipelineRepository | None = None


def _get_repository() -> PipelineRepository:
    global _repository
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


def get_aliases_for(tenant_id: str, pipeline_id: str) -> dict[str, dict]:
    """Return persisted aliases ``{alias: {version, environment, updated_at}}``.

    DynamoDB-backed (via :meth:`PipelineRepository.list_aliases`) — shared by the
    pipeline read (env→version chips) and the promotion-preview read.
    Replaces the former in-memory ``_alias_store`` stub, which did
    not persist across Lambda cold starts / instances / redeploys.
    """
    return _get_repository().list_aliases(tenant_id, pipeline_id)


class SetAliasRequest(BaseRequest):
    """Request body for PUT /pipelines/{id}/aliases/{alias}."""

    version: int = Field(..., ge=1, description="Version number to point the alias to")
    environment: str | None = Field(default=None, description="Environment for promotion guard")


def register_alias_routes(app: APIGatewayRestResolver) -> None:
    """Register alias management routes."""

    @app.get("/pipelines/<pipelineId>/aliases")
    @tracer.capture_method
    def list_aliases(pipelineId: str):
        """List all aliases for a pipeline with environment truth.

        Each alias carries the environment it serves, the served version, and
        ``versions_behind`` — how far it trails the newest version — so every
        surface (canvas header, pipeline list) renders the same truth.
        """
        ctx = get_current_context()
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: even VIEW requires a grant.
        authorize("view", pipeline)

        latest = pipeline.current_version
        aliases = repo.list_aliases(ctx.tenant_id, pipelineId)
        alias_list = [
            {
                "alias": name,
                "version": info["version"],
                "environment": info.get("environment"),
                "updated_at": info.get("updated_at"),
                "versions_behind": versions_behind(info.get("version"), latest),
            }
            for name, info in aliases.items()
        ]

        return json_response(
            data={
                "pipeline_id": pipelineId,
                "latest_version": latest,
                "aliases": alias_list,
            }
        )

    @app.put("/pipelines/<pipelineId>/aliases/<alias>")
    @tracer.capture_method
    def set_alias(pipelineId: str, alias: str):
        """Point an alias to a specific version — the guarded promote operation.

        Enforcement is on THIS operation, not the UI:
        1. ``authorize('promote', pipeline)`` — the single decision point.
        2. The ``promotionSource`` guard, evaluated server-side against the
           environment this alias serves. A blocked guard rejects the move
           with the same error contract for every entry path.
        """
        ctx = get_current_context()
        body = parse_request_body(app, SetAliasRequest)
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # One decision point: repointing an alias is the
        # PROMOTE surface — requires a ``promote`` grant. Enforced on the
        # OPERATION so API-direct calls hit the same wall as the UI.
        authorize("promote", pipeline)
        # Repointing an alias chooses which saved version runs, with the run-as's access.
        require_run_as_authority(ctx, pipeline, "promote a version of this pipeline")

        if body.version > pipeline.current_version:
            from aws_lambda_powertools.event_handler.exceptions import BadRequestError

            raise BadRequestError(
                f"Version {body.version} does not exist. Current version: {pipeline.current_version}"
            )

        # Validate version exists
        items, _ = repo.list_versions(ctx.tenant_id, pipelineId, limit=1000)
        version_exists = any(item.get("version") == body.version for item in items)
        if not version_exists and body.version != pipeline.current_version:
            raise NotFoundError(f"Version {body.version} not found")

        # ------------------------------------------------------------------
        # Promotion guard — server-evaluated on the operation.
        # Target environment: the one this alias serves (request body, falling
        # back to the stored binding). Source environment: DERIVED server-side
        # as whichever other environment currently serves the candidate
        # version — never client-asserted.
        # ------------------------------------------------------------------
        aliases = repo.list_aliases(ctx.tenant_id, pipelineId)
        current_alias_info = aliases.get(alias, {})
        target_env = body.environment or current_alias_info.get("environment")

        guard_result = None
        if target_env:
            try:  # Lambda runtime layout (code root = pipelines/) vs test layout
                from routes.manage_variables import get_environment_manager_for
            except ImportError:
                from pipelines.api.routes.manage_variables import (
                    get_environment_manager_for,
                )

            manager = get_environment_manager_for(pipelineId)
            try:
                manager.get_environment(target_env)
            except Exception:
                raise NotFoundError(f"Environment '{target_env}' not found") from None

            source_env = derive_source_environment(
                aliases, candidate_version=body.version, target_env=target_env
            )
            guard_result = evaluate_promotion_guard(
                manager, source_env=source_env, target_env=target_env
            )

            if not guard_result.allowed:
                logger.warning(
                    "Alias move blocked by promotion guard",
                    extra={
                        "pipeline_id": pipelineId,
                        "alias": alias,
                        "guard_code": guard_result.code,
                        "source_environment": guard_result.source_environment,
                        "target_environment": target_env,
                        "user_id": ctx.user_id,
                    },
                )
                # One error contract for every entry path (UI or API-direct).
                return error_response(
                    status_code=409,
                    code="PROMOTION_BLOCKED",
                    message=guard_result.reason,
                    details=[
                        {
                            "field": "guard",
                            "message": guard_result.code or "PROMOTION_BLOCKED",
                        }
                    ],
                )

        previous_version = current_alias_info.get("version")

        repo.set_alias(
            ctx.tenant_id,
            pipelineId,
            alias,
            version=body.version,
            environment=target_env,
            updated_at=utc_iso(),
        )

        logger.info(
            "Alias updated",
            extra={
                "pipeline_id": pipelineId,
                "alias": alias,
                "version": body.version,
                "environment": target_env,
            },
        )

        # All promotions are auditable — best-effort emit.
        _emit_promotion_audit(
            pipeline_id=pipelineId,
            alias=alias,
            from_version=previous_version,
            to_version=body.version,
            environment=target_env,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
        )

        return json_response(
            data={
                "pipeline_id": pipelineId,
                "alias": alias,
                "version": body.version,
                "environment": target_env,
                "previous_version": previous_version,
                "guard": guard_result.to_dict() if guard_result else None,
            }
        )


@dataclass
class PipelineAliasUpdatedEvent:
    """Audit event for an alias move / promotion."""

    pipeline_id: str
    alias: str
    from_version: int | None
    to_version: int
    environment: str | None
    tenant_id: str
    user_id: str
    action: str = "promote"
    outcome: str = "completed"
    source: str = "media-lake.pipelines"
    detail_type: str = "PipelineAliasUpdated"


def _emit_promotion_audit(
    *,
    pipeline_id: str,
    alias: str,
    from_version: int | None,
    to_version: int,
    environment: str | None,
    tenant_id: str,
    user_id: str,
) -> None:
    """Emit an audit event for an alias move / promotion (best-effort)."""
    try:
        publish_event(
            PipelineAliasUpdatedEvent(
                pipeline_id=pipeline_id,
                alias=alias,
                from_version=from_version,
                to_version=to_version,
                environment=environment,
                tenant_id=tenant_id,
                user_id=user_id,
            )
        )
    except Exception:  # noqa: BLE001 — audit must not fail the action
        logger.exception("Failed to emit promotion audit event")
