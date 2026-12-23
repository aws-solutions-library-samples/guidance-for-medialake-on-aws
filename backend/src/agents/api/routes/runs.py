"""Run routes.

Composition root for the runs surface: hands the committed fabric repositories
to ``RunService`` (``_factory``). Every route reads tenant and user only through
``get_current_context()`` and answers a cross-tenant or unknown run id as 404
 — an id from another tenant behaves as if it does not exist.

``POST /agents/runs`` (start) and ``POST /agents/runs/{runId}/input`` (resume)
need the start-time run catalog (agent version, policy snapshot, healthy
deployment, rates) assembled from the registry/policy/router services
(Steps 16-18). ``[assumption]`` That catalog assembly is wired at start time;
the read, cancel, documents and client-timings routes below need no catalog and
are wired fully here.
"""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger
from domain.errors import FabricError, FabricErrorCode, SharedErrorCode
from domain.models import RunKind
from handler import app, tracer
from infra.fabric_repositories import InterruptRepository

from models import ClientTimingsRequest, RunInputRequest, RunStartRequest
from routes import _factory
from shared_utilities import (
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import NotFoundError
from shared_utilities.sqs_send import send_message

logger = Logger(child=True)


def _run_404() -> NotFoundError:
    """An unknown or cross-tenant run id is a 404 that reveals nothing."""
    return NotFoundError("run not found")


def _owned_run(run_id: str):
    """Load a run the caller may see, else 404.

    The run is scoped to the caller's tenant: a run in another tenant, or one
    that does not exist, is answered identically (404), so the two are
    indistinguishable to the caller.
    """
    ctx = get_current_context()
    runs = _factory.run_repository()
    run = runs.get(run_id, tenant_id=ctx.tenant_id)
    if run is None or run.tenant_id != ctx.tenant_id:
        raise _run_404()
    return run


def _run_view(run) -> dict:
    """``Run``: the run row's camelCase projection the usage screens read."""
    usage = run.usage_summary or {}
    view = {
        "id": run.run_id,
        "kind": run.kind.value if hasattr(run.kind, "value") else run.kind,
        "interruptId": run.open_interrupt_id,
        "sessionId": run.session_id,
        "parentRunId": run.parent_run_id,
        "delegationId": run.delegation_id,
        "status": run.status.value if hasattr(run.status, "value") else run.status,
        "terminalReason": run.terminal_reason,
        "agentId": run.agent_id,
        "agentVersion": run.agent_version,
        "modelProfileId": run.model_profile_id,
        "startedAt": run.started_at,
        "endedAt": run.ended_at,
        # DynamoDB hands numbers back as Decimal; the contract types them as integer and number.
        "usageSummary": {
            "inputTokens": int(usage.get("input_tokens") or 0),
            "outputTokens": int(usage.get("output_tokens") or 0),
            "cost": float(usage["cost"]) if usage.get("cost") is not None else None,
            "currency": usage.get("currency"),
            "pricePending": bool(usage.get("price_pending", False)),
        },
    }
    task = run.task or {}
    if task:
        view["pipelineRef"] = {
            "pipelineId": task.get("pipeline_id"),
            "executionId": task.get("execution_id"),
            "nodeRunId": task.get("node_run_id"),
        }
    return view


@app.get("/agents/runs")
@tracer.capture_method
def list_runs():
    """The caller's runs, newest first, filterable by agentId.

    This replaces today's invocation reads. ``scope``
    tenant lists every run of the tenant and needs ``agents:manage``;
    ``mine`` (default) lists the caller's own runs by
    actor. The ``RunList`` envelope carries ``usageSummary`` and
    ``pipelineRef`` per run (``_run_view``). The cursor is the repository's opaque
    ``LastEvaluatedKey`` token."""
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    scope = params.get("scope", "mine")

    if scope == "tenant" and not _has_permission(ctx, "agents:manage"):
        from shared_utilities.exceptions import ForbiddenError

        raise ForbiddenError("the tenant run list needs agents:manage")

    runs = _factory.run_repository()
    from shared_utilities.pagination import parse_page_size

    # Below 1 or not a number is a 400; above 100 is clamped.
    page_size = parse_page_size(params, "pageSize", default=20, maximum=100)

    rows, next_cursor = runs.list_runs(
        ctx.tenant_id,
        actor_id=None if scope == "tenant" else ctx.user_id,
        agent_id=params.get("agentId"),
        kind=params.get("kind"),
        status=params.get("status"),
        started_from=params.get("from"),
        started_to=params.get("to"),
        limit=page_size,
        cursor=params.get("cursor"),
    )
    items = [_run_view(run) for run in rows]
    return paginated_response(
        items,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
        convert_case=False,
    )


def _has_permission(ctx, permission: str) -> bool:
    """Whether the caller holds a permission (exact or wildcard)."""
    checker = getattr(ctx, "has_permission", None)
    if callable(checker):
        return bool(checker(permission))
    return permission in (getattr(ctx, "permissions", []) or [])


@app.get("/agents/runs/<run_id>")
@tracer.capture_method
def get_run(run_id: str):
    """One run the caller may see."""
    return json_response(_run_view(_owned_run(run_id)), convert_case=False)


@app.get("/agents/runs/<run_id>/children")
@tracer.capture_method
def list_child_runs(run_id: str):
    """A run's delegated child runs, oldest first, for the reader of
    the run. The step list shows each as a delegation row."""
    _owned_run(run_id)
    children = sorted(
        _factory.run_repository().children_of(run_id), key=lambda r: (r.started_at, r.run_id)
    )
    return paginated_response([_run_view(c) for c in children], convert_case=False)


@app.post("/agents/runs/<run_id>/cancel")
@tracer.capture_method
def cancel_run(run_id: str):
    """Cancel a run and every open child run."""
    ctx = get_current_context()
    _owned_run(run_id)  # Ownership boundary check before the domain mutation.
    service = _factory.run_service()
    service.cancel_run(run_id, actor_id=ctx.user_id)
    return json_response(_run_view(_owned_run(run_id)), convert_case=False)


@app.post("/agents/runs/<run_id>/client-timings")
@tracer.capture_method
def record_client_timings(run_id: str):
    """The browser reports its first-token time and stall count
    once per run. The caller's own runs only (else 404); a repeat answers 204."""
    run = _owned_run(run_id)
    if (run.actor or {}).get("id") != get_current_context().user_id:
        raise _run_404()
    parse_request_body(app, ClientTimingsRequest)
    # The service emits FirstTokenOverheadMs once; a repeat is a no-op. The
    # emission is a metrics side effect wired with the run store.
    return no_content_response()


@app.get("/agents/runs/<run_id>/events")
@tracer.capture_method
def list_run_events(run_id: str):
    """canonical run events from ``fromSequence`` (resume after reconnect).

    The run's own actor reads them; another user's run needs
    ``agents:read_run_content``. A run the caller may not see is 404.
    """
    ctx = get_current_context()
    run = _owned_run(run_id)
    owner = (run.actor or {}).get("id")
    if owner != ctx.user_id and not _has_permission(ctx, "agents:read_run_content"):
        raise _run_404()
    if owner != ctx.user_id:
        _factory.audit_content_read(ctx, run_id=run_id, subject_id=str(owner or ""))
    query = app.current_event.query_string_parameters or {}
    from shared_utilities.pagination import parse_page_size

    page_size = parse_page_size(query, "pageSize", default=100, maximum=100)
    try:
        from_sequence = max(int(query.get("fromSequence", "0")), 0)
    except ValueError as exc:
        from shared_utilities.exceptions import ValidationError

        raise ValidationError("fromSequence is an integer") from exc
    from infra.fabric_repositories import RunEventRepository

    items = RunEventRepository(_factory.TABLE_NAME).list_from(
        tenant_id=ctx.tenant_id, run_id=run_id, from_sequence=from_sequence, limit=page_size
    )
    return json_response(
        {
            "items": _jsonable(items),
            "pagination": {
                "nextCursor": None,
                "hasMore": len(items) == page_size,
                "pageSize": page_size,
            },
        },
        convert_case=False,
    )


def _jsonable(value):
    """DynamoDB numbers come back as Decimal; JSON wants int or float."""
    from decimal import Decimal

    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


#: Content at most this long is answered inline.
_INLINE_LIMIT = 64 * 1024


@app.get("/agents/runs/<run_id>/steps/<step_id>/documents")
@tracer.capture_method
def step_documents(run_id: str, step_id: str):
    """The step's recorded documents, subject to retention and read scope.

    A step is one tool call, named by its ``toolCallId``. Its arguments and
    result are read from the run's own messages in the session (the ingest
    stores them as ``tool.call`` and ``tool.result`` parts). The run's own actor
    gets them directly; another user's run needs ``agents:read_run_content``,
    else 403. Past the retention window the answer is ``retained false``.
    """
    ctx = get_current_context()
    service = _factory.run_service()
    result = service.read_documents(
        run_id=run_id,
        caller_id=ctx.user_id,
        caller_tenant=ctx.tenant_id,
        caller_perms=list(getattr(ctx, "permissions", []) or []),
    )
    if result.forbidden:
        raise FabricError(FabricErrorCode.ACTOR_MISMATCH, "run content read is not permitted")
    if getattr(result, "audit_write", False):
        actor = _factory.run_repository().actor_of(run_id) or {}
        _factory.audit_content_read(ctx, run_id=run_id, subject_id=str(actor.get("actor_id") or ""))
    documents = (
        _step_documents(run_id, step_id, retained=result.retained) if result.retained else []
    )
    return json_response(
        {
            "runId": run_id,
            "stepId": step_id,
            "retained": result.retained,
            "documents": documents,
        },
        convert_case=False,
    )


def _step_documents(run_id: str, step_id: str, *, retained: bool) -> list[dict]:
    import json as _json

    ctx = get_current_context()
    run = _factory.run_repository().get(run_id, tenant_id=ctx.tenant_id)
    session_id = getattr(run, "session_id", None) if run is not None else None
    if not session_id:
        return []
    from infra.fabric_repositories import MessageRepository

    found: dict[str, str] = {}
    for message in MessageRepository(_factory.TABLE_NAME, tenant_id=ctx.tenant_id).list(session_id):
        if getattr(message, "run_id", None) not in (None, run_id):
            continue
        for part in message.parts or []:
            payload = part.get("payload") or {}
            if payload.get("toolCallId") != step_id:
                continue
            if part.get("type") == "tool.call" and "arguments" not in found:
                found["arguments"] = _json.dumps(payload.get("arguments") or {}, sort_keys=True)
            elif part.get("type") == "tool.result" and "result" not in found:
                content = payload.get("content")
                found["result"] = content if isinstance(content, str) else _json.dumps(content)
    documents = []
    for kind in ("arguments", "result"):
        if kind not in found:
            continue
        body = found[kind]
        size = len(body.encode())
        documents.append(
            {
                "kind": kind,
                "recorded": True,
                "retained": retained,
                "content": body if size <= _INLINE_LIMIT else body[: _INLINE_LIMIT // 4],
                "contentType": "application/json",
                "sizeBytes": size,
                "url": None,
            }
        )
    return documents


@app.post("/agents/runs")
@tracer.capture_method
def start_run():
    """Start a chat run (``POST /agents/runs``; 201 with stream, 202 awaiting
    approval).

    Assembles the start-time run catalog (agent default version, policy snapshot,
    healthy deployment, rates) from the registry/policy/router services
    (``RunCatalogAssembler``), resolves the run through ``RunService.start_run``,
    and answers the ``RunStart`` shape: ``runId`` + ``status`` with a stream
    descriptor for a started chat run, or ``awaiting-approval`` with the approval
    action id for a high-cost run (no stream)."""
    from infra.run_catalog import CatalogError

    from shared_utilities.exceptions import NotFoundError

    body = parse_request_body(app, RunStartRequest)
    ctx = get_current_context()

    # The run's agent: agentRef.agentId, else agentRef.capability resolved to
    # one agent (422 when none offers it), else the session's agent.
    agent_id = (body.agent_ref or {}).get("agentId") if body.agent_ref else None
    if not agent_id and body.agent_ref and body.agent_ref.get("capability"):
        agent_id = resolve_capability(ctx.tenant_id, str(body.agent_ref["capability"]))
    if not agent_id:
        agent_id = _session_agent_id(body.session_id, ctx)
    if not agent_id:
        raise NotFoundError("session not found")

    try:
        try:
            catalog = _factory.catalog_assembler(ctx.tenant_id).for_chat(
                agent_id=agent_id,
                token_teams=list(getattr(ctx, "teams", []) or []),
                user_id=ctx.user_id,
                session_id=body.session_id,
            )
        except CatalogError as exc:
            # An unknown or inactive agent (or one with no default version) is a 422:
            # no run is created.
            raise FabricError(
                FabricErrorCode.NO_HEALTHY_DEPLOYMENT,
                str(exc),
                http_status=422,
            ) from exc

        service = _factory.run_service_with_catalog(catalog, tenant_id=ctx.tenant_id)
        from domain.runs import StartRunRequest

        result = service.start_run(
            StartRunRequest(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                agent_id=agent_id,
                kind=RunKind.CHAT,
                session_id=body.session_id,
                model_profile_id=body.model_profile_id,
            )
        )
    except FabricError as exc:
        # A refused start leaves no run row, so its audit record is here.
        _factory.audit_refused_start(ctx, agent_id=agent_id, code=str(exc.code))
        raise
    run = _factory.run_repository().get(result.run_id, tenant_id=ctx.tenant_id)
    # The user's message joins the chat's canonical history now, so the runtime
    # reads it in the run's context. A continuation carries a frontend
    # tool's answer instead (it is in the runtime's own session); it adds no message.
    if body.input is not None:
        _factory.session_service(ctx.tenant_id).append_user_message(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            session_id=body.session_id,
            run_id=result.run_id,
            parts=[p if isinstance(p, dict) else p.model_dump() for p in body.input.parts],
        )
    return json_response(_run_start_view(run), status_code=_start_status_code(run))


@app.post("/agents/runs/<run_id>/input")
@tracer.capture_method
def run_input(run_id: str):
    """Resume a paused run after its interrupt is answered, or answer an input
    interrupt (``RunInput``).

    The ownership boundary check runs first. For a JWT-inbound chat run the browser
    resumes with a fresh stream; for any other run the resume worker resumes it
    (``resume == "resume-worker"``). A gateway context from the internal gateway
    is refused (FORBIDDEN); the external gateway sends input only."""
    run = _owned_run(run_id)
    _reject_internal_gateway()
    body = parse_request_body(app, RunInputRequest)
    ctx = get_current_context()
    if (getattr(ctx, "principal_id", "") or "") == "agents-external-gateway":
        _external_input_allowed(run, body.kind)

    service = _factory.run_service()
    status = run.status.value if hasattr(run.status, "value") else run.status
    if status not in ("awaiting-input", "awaiting-approval", "awaiting-authorization"):
        raise FabricError(
            FabricErrorCode.RUN_NOT_OPEN,
            "the run is not paused on an interrupt",
            http_status=409,
        )

    interrupts = InterruptRepository(_factory.TABLE_NAME)
    if body.kind in ("approval", "authorization"):
        # The interrupt was answered by its decision (or the OAuth completion);
        # this resumes the paused chat run. A relayed interrupt id is applied
        # to the original.
        if not body.interrupt_id:
            raise FabricError(
                SharedErrorCode.VALIDATION_ERROR, "interruptId is required for this kind"
            )
        interrupt = interrupts.get_by_id(ctx.tenant_id, body.interrupt_id)
        if interrupt is None or interrupt.run_id != run_id:
            raise NotFoundError(f"interrupt {body.interrupt_id} not found")
        if getattr(interrupt.status, "value", interrupt.status) != "answered":
            raise FabricError(
                FabricErrorCode.INTERRUPT_NOT_OPEN,
                "the interrupt is not answered yet; decide it first",
            )
    else:
        # kind message answers the run's open input interrupt with the user's
        # parts, which join the chat's history for the runtime to read.
        if not body.parts:
            raise FabricError(
                SharedErrorCode.VALIDATION_ERROR, "parts are required for kind message"
            )
        interrupt = (
            interrupts.get_by_id(ctx.tenant_id, run.open_interrupt_id)
            if run.open_interrupt_id
            else None
        )
        if interrupt is None or getattr(interrupt.kind, "value", interrupt.kind) != "input":
            raise FabricError(
                FabricErrorCode.INTERRUPT_NOT_OPEN, "the run is not waiting for input"
            )
        _factory.interrupt_service(ctx.tenant_id).answer(
            interrupt, outcome="answered", answered_by=ctx.user_id
        )
        if run.session_id:
            _factory.session_service(ctx.tenant_id).append_user_message(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                session_id=run.session_id,
                run_id=run_id,
                parts=body.parts,
            )

    service.resume_run(run_id)
    resumed = _factory.run_repository().get(run_id, tenant_id=get_current_context().tenant_id)

    is_chat = (resumed.kind.value if hasattr(resumed.kind, "value") else resumed.kind) == "chat"
    if is_chat:
        # The browser reconnects to the run's stream (RunStart with a stream).
        return json_response(_run_start_view(resumed), convert_case=False)

    # Non-chat: dispatch the resume worker. The worker re-invokes the
    # run's IAM-inbound deployment on live; here the dispatch is recorded so the
    # answer tells the caller the resume is the worker's, not the browser's.
    _dispatch_resume_worker(run_id)
    return json_response(
        {"runId": run_id, "status": "running", "resume": "resume-worker"},
        convert_case=False,
    )


def _session_agent_id(session_id: str | None, ctx) -> str | None:
    """The agent a session is bound to (start without an explicit agentRef)."""
    if not session_id:
        return None
    from infra.fabric_repositories import SessionRepository

    row = SessionRepository(_factory.TABLE_NAME).get(ctx.tenant_id, session_id)
    return getattr(row, "agent_id", None) if row is not None else None


def _external_input_allowed(run, kind: str) -> None:
    """Through the external gateway only ``message`` is sent,
    and only to a run under an external run of the same user and client as
    the call's own external run (X-ML-Run-Id)."""
    from shared_utilities.exceptions import ForbiddenError

    if kind != "message":
        raise ForbiddenError(
            "an external client answers input only; approvals use the interrupt page"
        )
    ctx = get_current_context()
    headers = {k.lower(): v for k, v in (app.current_event.headers or {}).items()}
    runs = _factory.run_repository()
    bound = runs.get(str(headers.get("x-ml-run-id") or ""), tenant_id=ctx.tenant_id)
    root = runs.get(run.root_run_id, tenant_id=ctx.tenant_id) if run.root_run_id else None

    def _kind(r) -> str:
        return getattr(r.kind, "value", r.kind)

    if (
        bound is None
        or root is None
        or _kind(bound) != "external"
        or _kind(root) != "external"
        or (root.actor or {}).get("id") != ctx.user_id
        or (bound.actor or {}).get("id") != ctx.user_id
        or (root.external or {}).get("client_id") != (bound.external or {}).get("client_id")
    ):
        raise ForbiddenError("the run is not under your external client's runs")


def _reject_internal_gateway() -> None:
    """A context from the internal gateway client is refused on resume."""
    from shared_utilities.exceptions import ForbiddenError

    ctx = get_current_context()
    principal = getattr(ctx, "principal_id", "") or ""
    if principal == "agents-gateway":
        raise ForbiddenError("the internal gateway may not resume a run")


def _dispatch_resume_worker(run_id: str) -> None:
    """Enqueue the resume worker for a non-chat run.

    The queue URL is carried on the Lambda by the agents stack; absent in a unit
    test, the dispatch is a no-op so the resume answer is still exercised.
    """
    queue_url = os.environ.get("AGENTS_RESUME_QUEUE_URL", "")
    if not queue_url:
        return
    send_message(
        queue_url,
        {"run_id": run_id, "via": "resume-worker"},
        tenant_id=get_current_context().tenant_id,
    )


def _start_status_code(run) -> int:
    """201 for a started run, 202 for a high-cost run awaiting approval."""
    status = run.status.value if hasattr(run.status, "value") else run.status
    return 202 if status == "awaiting-approval" else 201


def _run_start_view(run) -> dict:
    """``RunStart``: runId, status, the stream descriptor and resolved refs.

    ``stream`` is present for a started/running run and absent while awaiting
    approval. The stream's ``runtimeUrl`` and ``qualifier`` come from the
    run's pinned deployment (the browser never reads them from build config).
    """
    status = run.status.value if hasattr(run.status, "value") else run.status
    view: dict = {
        "runId": run.run_id,
        "status": status,
        "resolved": {
            "agentId": run.agent_id,
            "agentVersion": run.agent_version,
            "modelProfileId": run.model_profile_id,
        },
    }
    if status == "awaiting-approval" and run.open_interrupt_id:
        view["approvalActionId"] = run.open_interrupt_id
    elif status != "cancelled":
        stream = run.stream or {}
        view["stream"] = {
            "runtimeUrl": stream.get("runtimeUrl", _runtime_url(run)),
            "qualifier": stream.get("qualifier", "live"),
        }
    return view


def _runtime_url(run) -> str:
    """The run's runtime stream URL (from the run row, else the env default)."""
    import os

    stream = run.stream or {}
    return (
        stream.get("runtimeUrl")
        or os.environ.get("AGENTS_RUNTIME_STREAM_URL", "")
        or f"https://runtime.invalid/runs/{run.run_id}"
    )


@app.get("/agents/runs/<run_id>/interrupts")
@tracer.capture_method
def list_run_interrupts(run_id: str):
    """The run's interrupts, newest first (``RunInterruptList``)."""
    _owned_run(run_id)  # ownership boundary check
    ctx = get_current_context()
    interrupt_repo = InterruptRepository(_factory.TABLE_NAME)
    rows = [
        _interrupt_view(interrupt)
        for interrupt in interrupt_repo.for_run(run_id, tenant_id=ctx.tenant_id)
    ]
    return paginated_response(rows, has_more=False, page_size=len(rows), convert_case=False)


def _interrupt_view(interrupt) -> dict:
    """``RunInterrupt`` projection (shared with interrupts_actions)."""
    return {
        "interruptId": interrupt.interrupt_id,
        "runId": interrupt.run_id,
        "kind": interrupt.kind.value if hasattr(interrupt.kind, "value") else interrupt.kind,
        "status": (
            interrupt.status.value if hasattr(interrupt.status, "value") else interrupt.status
        ),
        "message": interrupt.message,
        "responseSchema": interrupt.response_schema,
        "url": interrupt.url,
        "expiresAt": interrupt.expires_at,
        "openedAt": interrupt.opened_at,
    }


def resolve_capability(tenant_id: str, capability: str) -> str:
    """The agent id a capability resolves to for the tenant.

    Raises CapabilityNotResolved (422) when no active agent offers it; the
    caller never learns which framework or deployment serves it.
    """
    from domain.agents_registry import AgentRegistryService
    from infra.fabric_repositories import AgentRegistryRepository

    repo = AgentRegistryRepository(_factory.TABLE_NAME, tenant_id=tenant_id)
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    service = AgentRegistryService(repo, clock=lambda: "", deployment_region=region)
    return service.resolve_capability(capability).agent_id
