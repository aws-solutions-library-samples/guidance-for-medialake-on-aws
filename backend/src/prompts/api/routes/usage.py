"""Usage routes — token usage stats (from rollups) and raw execution records."""

import uuid
from datetime import UTC, datetime

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.openapi.params import Query
from deps import create_executions_repo, create_service, require_permission, require_person
from domain.errors import ExecutionNotFoundError
from handler import app, tracer
from infra.executions_repository import RAW_RETENTION_DAYS

from models import RecordExecutionRequest, UsageResponse
from shared_utilities import (
    get_current_context,
    json_response,
    paginated_response,
    parse_request_body,
)
from shared_utilities.exceptions import ForbiddenError

#: Record keys whose value is returned exactly as stored.
_VERBATIM = frozenset({"compiled_prompt", "variables"})

logger = Logger(child=True)

# Rollups are kept 400 days (a period cap of 90d left most of them unreadable).
_PERIOD_DAYS = {"1d": 1, "7d": 7, "30d": 30, "90d": 90, "365d": 365}


@app.get("/prompts/<prompt_ref>/usage")
@tracer.capture_method
def get_usage(
    prompt_ref: str,
    period: str = Query(default="7d"),
):
    """``prompt_ref`` is a prompt id or a slug — reads accept either (writes stay id-addressed)."""
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    prompt_id = service.resolve_prompt_id(prompt_ref)
    service.get_prompt(prompt_id)  # existence + tenant scoping (PROMPTS-001)

    days = _PERIOD_DAYS.get(period, 7)
    repo = create_executions_repo()
    result = repo.get_usage(ctx.tenant_id, prompt_id, period_days=days)
    return json_response(UsageResponse.from_result(result))


@app.get("/prompts/<prompt_ref>/executions")
@tracer.capture_method
def list_executions(
    prompt_ref: str,
    page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
    cursor: str | None = Query(default=None),
    pipeline_execution_id: str | None = Query(default=None, alias="pipelineExecutionId"),
):
    """``prompt_ref`` is a prompt id or a slug — reads accept either (writes stay id-addressed).

    ``pipelineExecutionId`` narrows to the invocations made by one pipeline run,
    which is how a reader goes from a produced metadata value (whose version
    records the execution id) to the prompt text that produced it.
    """
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    prompt_id = service.resolve_prompt_id(prompt_ref)
    service.get_prompt(prompt_id)

    repo = create_executions_repo()
    items, next_cursor = repo.list_executions(
        ctx.tenant_id,
        prompt_id,
        page_size=page_size,
        cursor=cursor,
        pipeline_execution_id=pipeline_execution_id,
    )
    return paginated_response(
        items=items,
        preserve_keys=_VERBATIM,
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
    )


@app.get("/prompts/<prompt_ref>/executions/<execution_id>")
@tracer.capture_method
def get_execution(prompt_ref: str, execution_id: str):
    """One execution, including the compiled prompt it sent.

    The read that answers "show me the prompt behind this value": the record keeps
    the rendered text as sent (post-redaction, presigned query strings stripped)
    plus its hash, which recompiling the version cannot reproduce.
    """
    ctx = get_current_context()
    require_permission(ctx, "prompts:read")
    service = create_service(ctx.tenant_id)
    prompt_id = service.resolve_prompt_id(prompt_ref)
    service.get_prompt(prompt_id)

    repo = create_executions_repo()
    record = repo.get_execution(ctx.tenant_id, prompt_id, execution_id)
    if record is None:
        raise ExecutionNotFoundError(prompt_id, execution_id, RAW_RETENTION_DAYS)
    # The snapshot is the provider request verbatim (already camelCase from the Models
    # Service); converting inside it would rename a prompt's own snake_case field names.
    return json_response(record, preserve_keys=_VERBATIM)


@app.post("/prompts/<prompt_ref>/executions")
@tracer.capture_method
def record_execution(prompt_ref: str):
    """Record an **Apply**: the chat assistant or an agent followed the
    prompt in its own invocation, so the Models service never saw a prompt run.

    Service callers only (the Agents service, the interface agent's runtime) and
    the call must carry the person it acts for; a user token cannot write an
    execution record directly.
    """
    ctx = get_current_context()
    require_permission(ctx, "prompts:execute")
    if not getattr(ctx, "is_service", False):
        raise ForbiddenError("Executions are recorded by services, not users")
    require_person(ctx, "Recording an applied prompt execution")
    body = parse_request_body(app, RecordExecutionRequest)
    service = create_service(ctx.tenant_id)
    prompt_id = service.resolve_prompt_id(prompt_ref)
    service.get_prompt(prompt_id)

    now = datetime.now(UTC).isoformat()
    execution_id = body.invocation_id or f"apply-{uuid.uuid4().hex}"
    record = {
        "tenant_id": ctx.tenant_id,
        "prompt_id": prompt_id,
        "execution_id": execution_id,
        "executed_at": now,
        "source": body.source,
        "version": body.version,
        "model_id": body.model_id,
        "provider_id": body.provider_id,
        "invocation_id": body.invocation_id,
        "agent_id": body.agent_id,
        "conversation_id": body.conversation_id,
        "user_id": ctx.user_id,
        "status": body.status,
        "prompt_tokens": body.prompt_tokens,
        "completion_tokens": body.completion_tokens,
        "total_tokens": body.prompt_tokens + body.completion_tokens,
        "latency_ms": body.latency_ms,
        "variables": body.variables,
        "compiled_prompt": body.compiled_prompt,
        "content_digest": body.content_digest,
        "applied": True,
    }
    repo = create_executions_repo()
    created = repo.put_execution(record)
    return json_response({"execution_id": execution_id, "created": created}, status_code=201)
