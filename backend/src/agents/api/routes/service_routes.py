"""Agents service routes (context/events, tasks).

These three routes are served by ``/agents/{proxy+}`` and authorized by the
shared custom authorizer's IAM strategy, which grants each only to the service
whose seeded ceiling holds its capability. Each route then checks that caller
through ``service_routes_guard``, which installs the route's request context (so
route code still reads only ``get_current_context()``), and calls the committed
``RunService``.

  * ``POST /agents/runs/{runId}/context`` — context fetch (read-only; exempt
    from Idempotency-Key). The ``agents-run-contract`` service only, for a run of
    the caller's tenant.
  * ``POST /agents/runs/{runId}/events`` — runtime ingest. Same binding.
  * ``POST /agents/tasks`` — task-run start. The ``pipeline-node`` service
    only; the body's tenantId must equal the caller's tenant.
"""

from __future__ import annotations

import json

from aws_lambda_powertools import Logger
from domain.runs import IngestBatch
from handler import app, tracer
from service_routes_guard import (
    bind_runtime_context,
    bind_task_node_context,
)

from models import TaskRunRequestModel
from routes import _factory
from shared_utilities import get_current_context, json_response, parse_request_body

logger = Logger(child=True)


def _raw_event() -> dict:
    """The raw API Gateway event the guards receive."""
    return app.current_event.raw_event


def _body() -> dict:
    raw = app.current_event.body
    if not raw:
        return {}
    return json.loads(raw) if isinstance(raw, str) else raw


@app.post("/agents/runs/<run_id>/context")
@tracer.capture_method
def runtime_context(run_id: str):
    """context fetch (read-only). Binds the agents-run-contract caller to the
    run, then returns the run's ``RunContext``."""
    runs = _factory.run_repository()
    ctx = bind_runtime_context(_raw_event(), run_id, runs_repo=runs)
    run = runs.get(run_id, tenant_id=ctx.tenant_id)
    from infra.run_catalog import RunCatalogAssembler

    assembler = RunCatalogAssembler(tenant_id=ctx.tenant_id, table_name=_factory.TABLE_NAME)
    return json_response(assembler.run_context(run), convert_case=False)


@app.post("/agents/runs/<run_id>/events")
@tracer.capture_method
def runtime_ingest(run_id: str):
    """runtime ingest (202). agents-run-contract only, bound to the run."""
    runs = _factory.run_repository()
    ctx = bind_runtime_context(_raw_event(), run_id, runs_repo=runs)
    service = _factory.run_service()
    payload = _body()
    batch = IngestBatch(
        batch_sequence=int(payload.get("batchSequence", payload.get("batch_sequence", 0))),
        events=payload.get("events", []) or [],
        terminal=payload.get("terminal"),
        messages=payload.get("messages", []) or [],
        usage=payload.get("usage", []) or [],
    )
    before = runs.get(run_id, tenant_id=ctx.tenant_id)
    is_new = before is None or batch.batch_sequence >= before.next_batch_sequence
    result = service.ingest(run_id, batch)
    run_status = result.run_status
    if is_new:
        # side effects, once per accepted batch: a replay answers as before
        # and appends nothing twice.
        _factory.ingest_effects(tenant_id=ctx.tenant_id).apply(run_id, batch)
        after = runs.get(run_id, tenant_id=ctx.tenant_id)
        if after is not None:
            run_status = after.status
    return json_response(
        {
            "acceptedThroughSequence": result.accepted_through_sequence,
            "runStatus": run_status.value if hasattr(run_status, "value") else run_status,
        },
        status_code=202,
        convert_case=False,
    )


@app.post("/agents/tasks")
@tracer.capture_method
def start_task():
    """task-run start (201). pipeline-node only; the caller's tenant must equal
    the body's tenantId (ACTOR_MISMATCH).

    Assembles the task catalog (agent default version, policy, deployment) and
    starts the run through ``RunService.start_task_run``; answers the
    ``TaskRunStart`` the node uses to invoke the IAM-inbound runtime on ``live``
    with payload ``{ runId }``."""
    import os

    body = parse_request_body(app, TaskRunRequestModel)
    bind_task_node_context(_raw_event(), declared_tenant_id=body.tenant_id)
    ctx = get_current_context()

    agent_id = body.agent_ref.get("agentId") or body.agent_ref.get("agent_id")
    if not agent_id and body.agent_ref.get("capability"):
        from routes.runs import resolve_capability

        agent_id = resolve_capability(ctx.tenant_id, str(body.agent_ref["capability"]))
    if not agent_id:
        from shared_utilities.exceptions import ValidationError

        raise ValidationError("agentRef.agentId or agentRef.capability is required for a task run")

    from infra.run_catalog import CatalogError, RunCatalogAssembler

    try:
        catalog = RunCatalogAssembler(
            tenant_id=ctx.tenant_id, table_name=_factory.TABLE_NAME
        ).for_task(
            agent_id=agent_id,
            user_groups=None,
        )
    except CatalogError as exc:
        from shared_utilities.exceptions import UnprocessableEntityError

        raise UnprocessableEntityError(str(exc)) from exc

    from domain.runs import TaskRunRequest

    service = _factory.run_service_with_catalog(catalog, tenant_id=ctx.tenant_id)
    result = service.start_task_run(
        TaskRunRequest(
            tenant_id=ctx.tenant_id,
            agent_id=agent_id,
            principal="agent-task-node",
            role_tenant=ctx.tenant_id,
            execution_arn=body.execution_arn,
            execution_id=body.execution_arn.rsplit(":", 1)[-1],
            pipeline_id=body.pipeline_id,
            node_run_id=body.node_run_id,
            triggered_by=body.triggered_by,
            tools_allowed=body.tools_allowed,
            timeout_seconds=body.timeout_seconds,
            task_instructions=body.task_instructions,
            task_content=body.task_content,
            task_token=body.task_token,
        )
    )
    run = _factory.run_repository().get(result.run_id, tenant_id=ctx.tenant_id)
    status = run.status.value if hasattr(run.status, "value") else run.status
    answer = {
        "runId": run.run_id,
        "status": status,
        # The run's pinned IAM-inbound deployment; the env value is the
        # fallback for a run started before its deployment carried one.
        "runtimeArn": (run.stream or {}).get("runtimeArn", "")
        or os.environ.get("WORKFLOW_RUNTIME_ARN", ""),
        "qualifier": (run.stream or {}).get("qualifier") or "live",
        "runtimeSessionId": _runtime_session_id(run.run_id),
    }
    if status == "awaiting-approval" and run.open_interrupt_id:
        answer["approvalActionId"] = run.open_interrupt_id
    return json_response(answer, status_code=201, convert_case=False)


def _runtime_session_id(run_id: str) -> str:
    """A >=33-char session id for InvokeAgentRuntime (AgentCore requirement)."""
    return run_id if len(run_id) >= 33 else f"{run_id}{'0' * 33}"[:33]
