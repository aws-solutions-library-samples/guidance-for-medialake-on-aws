"""Agent Task node handler (2.0.0): starts a task run on the C8 protocol.

Step Functions invokes this Lambda with a task token (waitForTaskToken). It:

1. resolves the task instructions (inline, or compiled by the Prompts Service);
2. starts the task run with a SigV4 ``POST /agents/tasks`` carrying C8's
   ``TaskRunRequest`` and ``Idempotency-Key: pipeline-{executionId}-{nodeRunId}``;
3. invokes the IAM-inbound runtime the answer names, on its qualifier
   (``live``) with ``runtimeSessionId``, and the payload ``{ "runId" }`` only;
4. returns, leaving the step parked on its task token. The agents service's
   task_callback worker answers it once when the run ends.

A high-cost start answers ``awaiting-approval``: the node does not invoke the
runtime, and the resume worker starts the run once it is approved (C8 pause).

Execution Pattern: agentcore (async, nondeterministic, no reuse)
"""

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Tracer

logger = Logger()
tracer = Tracer()

# Environment
API_ENDPOINT = os.environ.get("API_ENDPOINT", "")
AGENTS_API_ENDPOINT = os.environ.get("AGENTS_API_ENDPOINT", "")
# The deploy worker injects service base URLs into every node Lambda (same REST
# API, different resource paths). The agents-internal routes live on that same
# API, so fall back to these when API_ENDPOINT isn't explicitly set.
_FALLBACK_API_BASE = os.environ.get("MODELS_SERVICE_URL", "") or os.environ.get(
    "ASSET_SERVICE_URL", ""
)
REGION = os.environ.get("AWS_REGION", "us-east-1")

sfn_client = boto3.client("stepfunctions", region_name=REGION)

#: The invocation's correlation id, for the shared HTTP client's header.
_CORRELATION: dict[str, str] = {}


def _api_base() -> str:
    """Resolve the REST API base URL, ensuring the ``/v1`` stage suffix.

    Prefers an explicit API_ENDPOINT/AGENTS_API_ENDPOINT; else the deploy-worker
    service URLs (same REST API). API_GW stage is ``v1`` — append it when the
    base lacks a path so ``{base}/agents/...`` resolves.
    """
    base = (API_ENDPOINT or AGENTS_API_ENDPOINT or _FALLBACK_API_BASE or "").rstrip("/")
    if not base:
        return ""
    # If the base is a bare execute-api host (no stage path), add /v1.
    if base.endswith(".amazonaws.com"):
        base = f"{base}/v1"
    return base


@logger.inject_lambda_context
@tracer.capture_lambda_handler
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:  # noqa: ARG001 — Lambda signature
    """Agent Task node entry point — records its outbound calls, then dispatches.

    This node does not run under ``@node_handler`` (it parks on a task token),
    so it starts and stops the shared call recorder itself and writes
    ``calls.json`` next to its other documents, where the step inspector finds
    it. Recording never affects the dispatch.
    """
    from medialake_node_core import call_recorder

    call_recorder.start()
    try:
        return _dispatch(event)
    finally:
        _persist_calls(event, call_recorder.stop())


def _persist_calls(event: dict[str, Any], document: dict[str, Any] | None) -> None:
    """Write calls.json under this node's execution prefix. Best-effort."""
    if not document or not (document.get("calls") or document.get("omitted")):
        return
    try:
        ctx = (event.get("Payload", event) or {}).get("context", {}) or {}
        bucket = ctx.get("data_bucket") or ""
        prefix = ctx.get("execution_prefix") or ""
        instance = ctx.get("instance_id") or ""
        if not (bucket and prefix and instance):
            return
        boto3.client("s3").put_object(
            Bucket=bucket,
            Key=f"{prefix.rstrip('/')}/nodes/{instance}/calls.json",
            Body=json.dumps(document, default=str).encode(),
            ContentType="application/json",
        )
    except Exception as exc:  # noqa: BLE001 — never fail the node over diagnostics
        logger.debug("Failed to persist calls.json", extra={"error": str(exc)})


def _resolve_task_prompt(node_config: dict, execution_context: dict) -> str:
    """Resolve the task instructions from inline text or Prompts Service.

    Supports {{variable}} resolution from the execution context.
    """
    source = node_config.get("task_prompt_source", "inline")

    if source == "prompt_service":
        # prompt_reference is the canonical object {promptId, range | label | version}
        # (matching the analyze-image/generate-text prompt field). Tolerate a legacy
        # bare string (== promptId, the current major) for backward compatibility.
        raw_ref = node_config.get("prompt_reference", "")
        if isinstance(raw_ref, dict):
            prompt_id = str(raw_ref.get("promptId") or "")
            reference = _binding_from(raw_ref)
        else:
            prompt_id = str(raw_ref or "")
            reference = {"range": _DEFAULT_RANGE}
        if prompt_id:
            # Call Prompts Service to resolve the prompt
            return _fetch_prompt_from_service(prompt_id, reference, execution_context)
        # Fallback to inline if prompt_reference is empty
        logger.warning("prompt_reference empty, falling back to inline")

    # Inline instructions
    instructions = node_config.get("task_prompt", "")

    # Resolve {{variables}} from execution context
    variables = execution_context.get("variables", {})
    for key, value in variables.items():
        instructions = instructions.replace(f"{{{{{key}}}}}", str(value))

    return instructions


def _instructions_from_ir(ir: dict) -> str:
    """Flatten a compiled IR into the single instructions string an agent takes.

    The ``/compile`` response is an ordered list of role-tagged messages of
    typed parts, not a rendered string — the Prompt Service stopped emitting one
    because a provider-agnostic IR is the whole point of the boundary. An agent
    invocation has exactly one instructions field, so the text parts are joined
    in IR order with the role kept as a marker: dropping the role would merge a
    system directive into user content, which is exactly the distinction a
    prompt-injection boundary depends on.

    Non-text parts (media/schema/entity refs) cannot be carried by an
    instructions string and are reported, not silently dropped.
    """
    lines: list[str] = []
    dropped: list[str] = []
    for message in ir.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        for part in message.get("parts") or []:
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "text")
            if part_type == "text":
                text = part.get("text")
                if isinstance(text, str) and text.strip():
                    # ``none`` is a real IR role (destinations with no role
                    # concept); it carries no marker because there is nothing to
                    # distinguish it from.
                    prefix = "" if role == "none" else f"[{role}]\n"
                    lines.append(f"{prefix}{text.strip()}")
            elif part_type == "json_schema":
                schema = part.get("json_schema")
                if schema:
                    lines.append(
                        "[system]\nRespond with JSON conforming to this schema:\n"
                        + json.dumps(schema)
                    )
            else:
                dropped.append(part_type)

    if dropped:
        logger.warning(
            "Compiled prompt contained parts an agent instructions string cannot carry",
            extra={"dropped_part_types": sorted(set(dropped))},
        )
    return "\n\n".join(lines)


#: The default binding: every version of the prompt's current major.
_DEFAULT_RANGE = "^1"


def _binding_from(ref: dict[str, Any]) -> dict[str, str]:
    """ONE of version, label, range from a prompt reference; the current major by default."""
    for key in ("version", "label", "range"):
        value = ref.get(key)
        if isinstance(value, str) and value.strip():
            return {key: value.strip()}
    return {"range": _DEFAULT_RANGE}


def _fetch_prompt_from_service(
    prompt_id: str, reference: dict[str, str], execution_context: dict
) -> str:
    """Compile a prompt via the Prompts Service and flatten it to instructions.

    ``reference`` selects a published version: a major range (``^1``), a label or
    an exact version. The execution context's ``variables`` become the compile
    call's **variables** — the render-time values the prompt declares.

    The call is SigV4-signed and carries ``X-Tenant-ID``: ``/prompts/*/compile``
    requires ``prompts:execute`` and rejects a tenant-less service call rather
    than resolving the wrong tenant, so an unsigned request is a 401.

    Raises on failure. An empty-string fallback would dispatch the agent with no
    task at all, and a gate rejection (unsupported capability, missing binding)
    would surface as an agent that produced nothing rather than a failed node.
    """
    import urllib.parse

    api_base = _api_base()
    if not api_base:
        raise ValueError(
            "No API endpoint configured for prompt compile (API_ENDPOINT / AGENTS_API_ENDPOINT)"
        )

    tenant_id = execution_context.get("tenant_id") or ""
    if not tenant_id:
        raise ValueError("tenant_id missing from execution context; cannot compile prompt")

    url = f"{api_base}/prompts/{urllib.parse.quote(prompt_id)}/compile"
    compile_body: dict[str, Any] = {
        "variables": execution_context.get("variables", {}) or {},
        **reference,
    }

    response = _signed_post(url, compile_body, tenant_id=tenant_id, timeout=15)
    result = response.get("data", response)
    instructions = _instructions_from_ir(result.get("ir") or {})

    logger.info(
        "Compiled prompt for agent task",
        extra={
            "prompt_id": prompt_id,
            "binding": next(iter(reference.values()), ""),
            "prompt_version": result.get("version"),
        },
    )

    # A published prompt that renders to nothing means every segment was
    # conditionally skipped or every slot was empty — the agent would run with no
    # task, so fail here where the cause is still visible.
    if not instructions.strip():
        raise ValueError(
            f"Prompt {prompt_id} ({next(iter(reference.values()), '')}) compiled to empty instructions"
        )
    return instructions


def _signed_post(
    url: str,
    body: dict,
    tenant_id: str = "",
    timeout: int = 30,
    headers: dict[str, str] | None = None,
) -> dict:
    """POST ``body`` to an internal REST API route, returning the JSON.

    Through the shared node ``HttpClient``, so the call is recorded with the
    step's other calls. The client signs
    for ``execute-api`` and sets ``X-Source-Service: pipeline-node`` before
    signing — the identity the custom authorizer's IAMStrategy needs, since the
    per-pipeline node role does not match the ``MediaLake-{Service}`` pattern —
    plus ``X-Tenant-Id`` when a tenant is given (``/prompts/*/compile`` rejects a
    tenant-less service call). ``retry_on=frozenset()``: one attempt; a retry is
    the state machine's (with the same Idempotency-Key, so a task start that
    already happened answers the same run). Raises on a non-2xx answer.
    """
    response = _http(tenant_id).post(
        url, json=body, headers=headers or {}, timeout=timeout, retry_on=frozenset()
    )
    response.raise_for_status()
    return response.json()


def _http(tenant_id: str = "") -> Any:
    """The shared node HTTP client (medialake_node_core, from the node layer)."""
    from medialake_node_core.http_client import HttpClient

    return HttpClient(correlation_id=_CORRELATION.get("id", ""), tenant_id=tenant_id, region=REGION)


def _parse_tools_allowed(tools: Any) -> list[str] | None:
    """Normalize the allowed-tools config into a list, or None for 'all tools'.

    The ``tools_allowed`` field is a multiselect that emits a list of tool IDs.
    A legacy comma-separated string is still accepted for backward compatibility.
    Empty (list or string) means "no constraint" → all of the agent's tools.
    """
    if isinstance(tools, list):
        cleaned = [str(t).strip() for t in tools if str(t).strip()]
        return cleaned or None
    if isinstance(tools, str):
        if not tools.strip():
            return None
        return [t.strip() for t in tools.split(",") if t.strip()]
    return None


# ---------------------------------------------------------------------------
# C8: the task start and the runtime invoke
# ---------------------------------------------------------------------------

#: C8's default run deadline when the node configures none.
_DEFAULT_TIMEOUT_SECONDS = 300


class TaskStartRefused(Exception):
    """POST /agents/tasks refused the start; the step fails with this error name."""


def _context(event: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    payload = event.get("Payload", event) or {}
    return payload, payload.get("context", {}) or {}


def idempotency_key(event: dict[str, Any]) -> str:
    """``pipeline-{executionId}-{nodeRunId}``, today's key format (C8)."""
    _, ctx = _context(event)
    node_run_id = ctx.get("instance_id", "") or ctx.get("node_run_id", "")
    return f"pipeline-{ctx.get('execution_id', '')}-{node_run_id}"


def _task_content(input_data: Any) -> str:
    """Upstream data as one string. RunService marks taskContent untrusted (C8)."""
    if isinstance(input_data, str):
        return input_data
    if not input_data:
        return ""
    return json.dumps(input_data, default=str, sort_keys=True)


def build_task_run_request(event: dict[str, Any]) -> dict[str, Any]:
    """Build C8's TaskRunRequest from the Step Functions payload.

    Raises ValueError for a payload the agents service would refuse anyway,
    so the step fails with the cause in view.
    """
    payload, ctx = _context(event)
    config = ctx.get("config", {}) or {}

    agent_id = config.get("agent_reference", "")
    if not agent_id:
        raise ValueError("agent_reference is required but not configured")
    execution_arn = ctx.get("execution_arn", "")
    if not execution_arn:
        raise ValueError("execution_arn missing from the node context")
    node_run_id = ctx.get("instance_id", "") or ctx.get("node_run_id", "")
    execution_id = ctx.get("execution_id", "")

    request: dict[str, Any] = {
        "taskToken": payload.get("taskToken", ""),
        "executionArn": execution_arn,
        "pipelineId": ctx.get("pipeline_id", ""),
        "nodeRunId": node_run_id,
        "agentRef": {"agentId": agent_id},
        "tenantId": ctx.get("tenant_id", ""),
        "triggeredBy": ctx.get("triggered_by") or None,
        "taskInstructions": _resolve_task_prompt(config, ctx),
        "taskContent": _task_content(payload.get("input")),
        "toolsAllowed": _parse_tools_allowed(config.get("tools_allowed")) or [],
        "timeoutSeconds": int(config.get("timeout_seconds") or _DEFAULT_TIMEOUT_SECONDS),
        "correlationId": str(ctx.get("correlation_id") or f"{execution_id}#{node_run_id}"),
        "dataBucket": ctx.get("data_bucket") or None,
    }
    if ctx.get("parent_run_id"):
        request["parentRunId"] = ctx["parent_run_id"]
    return request


def start_task_run(request: dict[str, Any], key: str) -> dict[str, Any]:
    """SigV4 ``POST /agents/tasks``; returns C8's TaskRunStart."""
    api_base = _api_base()
    if not api_base:
        raise ValueError("No API endpoint configured (API_ENDPOINT / AGENTS_API_ENDPOINT)")
    try:
        answer = _signed_post(
            f"{api_base}/agents/tasks",
            request,
            tenant_id=request["tenantId"],
            timeout=30,
            headers={"Idempotency-Key": key},
        )
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        raise TaskStartRefused(
            f"POST /agents/tasks failed ({status or type(exc).__name__})"
        ) from exc
    return answer.get("data", answer)


def invoke_runtime(start: dict[str, Any]) -> None:
    """InvokeAgentRuntime on the answer's runtime and qualifier, payload ``{ runId }``.

    Signed with the node role for ``bedrock-agentcore`` (no Media Lake headers),
    one attempt: a repeated invoke would start the agent twice.
    """
    from urllib.parse import quote

    url = (
        f"https://bedrock-agentcore.{REGION}.amazonaws.com/runtimes/"
        f"{quote(start['runtimeArn'], safe='')}/invocations"
        f"?qualifier={quote(start['qualifier'], safe='')}"
    )
    response = _http().post(
        url,
        data=json.dumps({"runId": start["runId"]}),
        headers={
            "Content-Type": "application/json",
            "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": start["runtimeSessionId"],
        },
        sign="bedrock-agentcore",
        retry_on=frozenset(),
        timeout=30,
    )
    response.raise_for_status()


def _fail_step(task_token: str, error: str, cause: str) -> None:
    if not task_token:
        return
    try:
        sfn_client.send_task_failure(taskToken=task_token, error=error, cause=cause[:256])
    except Exception as sfn_err:  # noqa: BLE001 — the original error is what matters
        logger.warning("Failed to send task failure", extra={"error": str(sfn_err)})


def _dispatch(event: dict[str, Any]) -> dict[str, Any]:
    """Start the task run, invoke its runtime, and leave the step parked."""
    payload, ctx = _context(event)
    task_token = payload.get("taskToken", "")
    _CORRELATION["id"] = str(ctx.get("correlation_id") or "")
    try:
        request = build_task_run_request(event)
        start = start_task_run(request, idempotency_key(event))
        run_id = start["runId"]
        if start.get("status") == "awaiting-approval":
            # High-cost start: the resume worker starts it once approved (C8).
            logger.info("Task run awaits approval", extra={"run_id": run_id})
            return {"status": "awaiting-approval", "runId": run_id}
        try:
            invoke_runtime(start)
        except Exception as exc:
            # The run stays starting; the expiry job ends it runtime-not-started.
            # The step fails now so the pipeline sees why.
            logger.error("Runtime invocation failed", extra={"run_id": run_id, "error": str(exc)})
            _fail_step(task_token, "RuntimeInvocationFailed", str(exc))
            raise
        logger.info("Task run started", extra={"run_id": run_id})
        return {"status": "dispatched", "runId": run_id}
    except TaskStartRefused as exc:
        logger.error("Task start refused", extra={"error": str(exc)})
        _fail_step(task_token, "AgentTaskStartRefused", str(exc))
        raise
    except ValueError as exc:
        logger.error("Agent task misconfigured", extra={"error": str(exc)})
        _fail_step(task_token, "AgentTaskError", str(exc))
        raise
