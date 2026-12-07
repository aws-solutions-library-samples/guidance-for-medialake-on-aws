"""GET /pipelines/{id}/environments/{envId}/promotion-preview — server-composed
promotion diff.

ONE response composes everything the promote flow renders:

* ``guard`` — the server-evaluated ``promotionSource`` guard result (the UI
  shows it, never computes it),
* ``definition_diff`` — nodes/edges/settings diff between the target
  environment's currently-served version and the candidate,
* ``variable_overrides`` — per-variable before/after across source → target,
* ``blast_radius`` — server-known facts (active, triggers, lambdas, backlog).

Gated by the promote decision — ``authorize('promote', pipeline)`` (the
single decision point), the same authorization the alias-move operation
itself enforces, so the preview never shows more than the caller could act on.

"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.openapi.params import Query
from domain.promotion import (
    compose_blast_radius,
    compose_override_delta,
    derive_source_environment,
    evaluate_promotion_guard,
)
from domain.services import VersionDiffEngine
from infra.authorization import authorize
from infra.repositories import PipelineRepository

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
tracer = Tracer()

_repository: PipelineRepository | None = None


def _get_repository() -> PipelineRepository:
    global _repository
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


def _load_snapshot(items: list[dict[str, Any]], version: int) -> dict[str, Any] | None:
    """Find and parse the snapshot for one version from a list_versions page."""
    for item in items:
        if item.get("version") == version:
            raw = item.get("snapshot", "{}")
            return json.loads(raw) if isinstance(raw, str) else raw
    return None


def register_promotion_diff_route(app: APIGatewayRestResolver) -> None:
    """Register the promotion-preview route on the given resolver."""

    @app.get("/pipelines/<pipelineId>/environments/<envId>/promotion-preview")
    @tracer.capture_method
    def promotion_preview(
        pipelineId: str,
        envId: str,
        candidate_version: int | None = Query(default=None, ge=1, alias="candidateVersion"),
    ):
        """Compose the promotion preview for promoting into ``envId``."""
        # Late imports: these route modules are registered on the same
        # resolver; importing them via the same package path keeps their
        # in-memory stub stores shared (single module instance).
        try:  # Lambda runtime layout (code root = api/)
            from routes.manage_aliases import get_aliases_for
            from routes.manage_variables import (
                get_environment_manager_for,
                get_variables_state,
            )
        except ImportError:  # test layout (backend/src on sys.path)
            from pipelines.api.routes.manage_aliases import get_aliases_for
            from pipelines.api.routes.manage_variables import (
                get_environment_manager_for,
                get_variables_state,
            )

        ctx = get_current_context()
        repo = _get_repository()

        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        # ------------------------------------------------------------------
        # Authorization — the SAME decision the alias-move operation enforces
        # (the single decision point). The preview never shows more than
        # the caller could act on. Raises ForbiddenError (403) on deny.
        # ------------------------------------------------------------------
        authorize("promote", pipeline)

        manager = get_environment_manager_for(pipelineId)
        try:
            manager.get_environment(envId)
        except Exception:
            raise NotFoundError(f"Environment '{envId}' not found") from None

        aliases = get_aliases_for(ctx.tenant_id, pipelineId)

        # Candidate defaults to the newest version.
        candidate = candidate_version or pipeline.current_version
        if candidate > pipeline.current_version:
            from aws_lambda_powertools.event_handler.exceptions import BadRequestError

            raise BadRequestError(
                f"Version {candidate} does not exist. Current version: {pipeline.current_version}"
            )

        # What the target environment serves today (None → nothing yet).
        target_alias: str | None = None
        target_version: int | None = None
        for name, info in aliases.items():
            if info.get("environment") == envId or name == envId:
                target_alias = name
                target_version = info.get("version")
                break

        # Source environment: derived server-side from which env serves the
        # candidate version — never supplied by the client.
        source_env = derive_source_environment(
            aliases, candidate_version=candidate, target_env=envId
        )

        guard = evaluate_promotion_guard(manager, source_env=source_env, target_env=envId)

        # ------------------------------------------------------------------
        # Definition diff — target's currently-served snapshot vs candidate.
        # ------------------------------------------------------------------
        items, _ = repo.list_versions(ctx.tenant_id, pipelineId, limit=1000)
        candidate_snapshot = _load_snapshot(items, candidate) or {}
        current_snapshot = (
            _load_snapshot(items, target_version) if target_version is not None else {}
        ) or {}
        definition_diff = VersionDiffEngine.compare_versions(current_snapshot, candidate_snapshot)

        # ------------------------------------------------------------------
        # Variable-override before/after (source env → target env).
        # ------------------------------------------------------------------
        variables_config = get_variables_state(pipelineId)
        definitions = [{"name": d.name, "default": d.default} for d in variables_config.definitions]
        override_delta = compose_override_delta(
            definitions,
            variables_config.environments,
            source_env=source_env,
            target_env=envId,
        )

        # ------------------------------------------------------------------
        # Blast radius — server-known facts only.
        # ------------------------------------------------------------------
        blast_radius = compose_blast_radius(
            pipeline.model_dump(mode="json"),
            buffered_event_count=None,
        )

        return json_response(
            data={
                "pipeline_id": pipelineId,
                "target_environment": envId,
                "target_alias": target_alias,
                "current_version": target_version,
                "candidate_version": candidate,
                "source_environment": source_env,
                "guard": guard.to_dict(),
                "definition_diff": definition_diff,
                "variable_overrides": override_delta,
                "blast_radius": blast_radius,
            }
        )
