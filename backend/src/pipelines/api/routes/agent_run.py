"""POST /pipelines/{pipelineId}/agent-run — launch a workflow on an asset via the agent.

The interface-agent golden path (agent-launch-workflows): a user viewing an
asset asks the agent to run a workflow on it; the agent (through the Gateway,
as the ``agents-runtime`` service principal carrying the user's identity in the
``X-User-ID`` header) calls this route. It:

1. Loads the pipeline (tenant-scoped) and confirms it carries an agent-trigger.
2. Gates the launch with :func:`can_launch_via_agent` — the agent-trigger
   ``allowedTeams``/``allowedUsers`` allowlist, or the tenant-level
   ``pipelines:execute`` fallback (see authorization.py). The **user's** teams/
   permissions come from the ``X-User-Groups`` / request context, NOT the
   service principal — this route reconstructs the launching user's scope.
3. Publishes an ``AgentTriggerRequested`` event carrying ``initiator_user_id``
   (the real user from ``X-User-ID``). The pipeline's agent-trigger EventBridge
   rule matches it and routes to the trigger worker, which starts the execution
   and threads the initiator through so the completion notification reaches the
   user who launched it.

This route never calls ``sfn:StartExecution`` directly — the trigger worker is
the single start path, so agent launches converge with every other
start.

"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.exceptions import BadRequestError, ForbiddenError
from domain.events import AgentTriggerRequested
from infra.authorization import can_launch_via_agent, find_agent_trigger
from infra.repositories import PipelineRepository
from pydantic import Field

from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import NotFoundError
from shared_utilities.models import BaseRequest
from shared_utilities.trigger_envelope import OriginKind, build_envelope

logger = Logger(child=True)
tracer = Tracer()

_repository: PipelineRepository | None = None


def _get_repository() -> PipelineRepository:
    global _repository
    if _repository is None:
        _repository = PipelineRepository(os.environ["PIPELINES_TABLE_NAME"])
    return _repository


class AgentRunRequest(BaseRequest):
    """Request body for POST /pipelines/{pipelineId}/agent-run."""

    asset_id: str = Field(..., min_length=1, alias="assetId")

    model_config = {"populate_by_name": True}


def register_agent_run_route(app: APIGatewayRestResolver) -> None:
    """Register POST /pipelines/<pipelineId>/agent-run on the resolver."""

    @app.post("/pipelines/<pipelineId>/agent-run")
    @tracer.capture_method
    def agent_run(pipelineId: str):
        """Launch *pipelineId* on an asset via the interface agent."""
        ctx = get_current_context()
        body = parse_request_body(app, AgentRunRequest)

        # The launching user is the request context's: on a gateway call the
        # custom authorizer took it from the run the call belongs to
        # (GatewayClientStrategy). No header names a user.
        initiator_user_id = ctx.user_id or ""
        user_teams = list(getattr(ctx, "teams", []) or [])
        user_permissions = list(getattr(ctx, "permissions", []) or [])

        repo = _get_repository()
        pipeline = repo.get(ctx.tenant_id, pipelineId)
        if not pipeline:
            raise NotFoundError(f"Pipeline {pipelineId} not found")

        if find_agent_trigger(pipeline) is None:
            raise BadRequestError(
                f"Pipeline {pipelineId} is not agent-launchable (no agent-trigger node)"
            )

        # Golden-path gate: agent-trigger allowlist or tenant-execute fallback,
        # evaluated against the LAUNCHING USER (not the service principal).
        if not can_launch_via_agent(
            pipeline,
            user_id=initiator_user_id,
            teams=user_teams,
            permissions=user_permissions,
        ):
            raise ForbiddenError(
                f"Access denied: not permitted to launch pipeline {pipelineId} via the agent"
            )

        publish_event(
            AgentTriggerRequested(
                pipeline_id=pipelineId,
                tenant_id=ctx.tenant_id,
                asset_id=body.asset_id,
                initiator_user_id=initiator_user_id,
                # The subject rides the envelope, not the flat asset_id. The trigger
                # worker resolves it against the Asset Service at start time, so an
                # agent launch never carries a location and never needs one.
                envelope=build_envelope(
                    origin=OriginKind.AGENT,
                    subject_asset_ids=[body.asset_id],
                    triggered_by=initiator_user_id,
                ),
            )
        )

        logger.info(
            "Agent-launched workflow request published",
            extra={
                "pipeline_id": pipelineId,
                "asset_id": body.asset_id,
                "initiator_user_id": initiator_user_id,
            },
        )

        return json_response(
            data={
                "pipeline_id": pipelineId,
                "asset_id": body.asset_id,
                "launched": True,
            },
            status_code=202,
        )
