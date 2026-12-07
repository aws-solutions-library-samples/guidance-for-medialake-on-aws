"""GET /pipelines/executions/{executionId}/snapshot — the as-ran pipeline graph.

Returns the pipeline configuration (nodes/edges/settings) as it existed at the
version the execution ran, so Visual Replay can hydrate the exact graph
that produced the run — even after the pipeline has since been edited.

Resolution order:
  1. The execution's ``pipeline_version`` → the ``PIPELINE#{id}#VERSION#{n}``
     snapshot written at deploy time (the authoritative as-ran graph).
  2. Fallback to the pipeline's CURRENT configuration when no snapshot exists
     (e.g. runs from before snapshotting shipped). The response flags this via
     ``isAsRan: false`` so the UI can note the graph may differ from what ran.

"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.version_graph import resolve_version_graph
from infra.repositories import ExecutionRepository, PipelineRepository

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

logger = Logger(child=True)
tracer = Tracer()

_exec_repo: ExecutionRepository | None = None
_pipeline_repo: PipelineRepository | None = None


def _get_exec_repo() -> ExecutionRepository:
    global _exec_repo  # noqa: PLW0603
    if _exec_repo is None:
        table = os.environ.get("EXECUTIONS_TABLE_NAME") or os.environ["EXECUTIONS_TABLE"]
        _exec_repo = ExecutionRepository(table)
    return _exec_repo


def _get_pipeline_repo() -> PipelineRepository:
    global _pipeline_repo  # noqa: PLW0603
    if _pipeline_repo is None:
        table = os.environ.get("PIPELINES_TABLE_NAME") or os.environ["PIPELINES_TABLE"]
        _pipeline_repo = PipelineRepository(table)
    return _pipeline_repo


def register_get_execution_snapshot_route(app: APIGatewayRestResolver) -> None:
    """Register GET /pipelines/executions/{executionId}/snapshot."""

    @app.get("/pipelines/executions/<executionId>/snapshot")
    @tracer.capture_method
    def get_execution_snapshot(executionId: str):
        ctx = get_current_context()
        execution = _get_exec_repo().get_execution(ctx.tenant_id, executionId)
        if execution is None:
            raise NotFoundError(f"Execution {executionId} not found")

        pipeline_id = execution.pipeline_id
        version = execution.pipeline_version
        pipe_repo = _get_pipeline_repo()

        configuration: dict | None = None
        is_as_ran = False

        # 1. As-ran snapshot at the execution's version.
        # Not every version record is a graph: node-patch adoption writes an
        # audit record (pins, no edges). The resolver serves the graph that
        # version ran — see domain/version_graph.py.
        if version is not None:
            configuration = resolve_version_graph(
                lambda v: pipe_repo.get_version(ctx.tenant_id, pipeline_id, v), version
            )
            is_as_ran = configuration is not None

        # 2. Fallback: current pipeline definition (graph may differ from run).
        if configuration is None:
            pipeline = pipe_repo.get(ctx.tenant_id, pipeline_id)
            if pipeline is None:
                raise NotFoundError(f"Pipeline {pipeline_id} not found")
            configuration = pipeline.configuration.model_dump(mode="json")
            is_as_ran = False

        return json_response(
            data={
                "executionId": executionId,
                "pipelineId": pipeline_id,
                "pipelineVersion": version,
                "isAsRan": is_as_ran,
                "configuration": configuration,
            }
        )
