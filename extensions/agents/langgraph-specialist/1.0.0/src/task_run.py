"""One task, child or external run on the LangGraph runtime.

The same run contract as the Strands runtime's task path
(``interface-agent/1.0.0/src/server.py`` ``_handle_workflow_task``):

1. The invoke payload is ``{ runId }`` only.
2. The machine token opens the run's C2 context; it is registered with the run's
   redactor first, so nothing recorded can carry it.
3. ``RunStarted`` is flushed before the graph runs, so a run the API already
   cancelled stops here and never calls the model.
4. The graph runs the version's instructions over the task (the last user message)
   with the run's pinned model, falling back in order on a throttle or an
   unavailable model ((a) stand-in: no other model is invoked).
5. The answer, its usage and the terminal status are recorded through C2. The
   agents service answers the parent from the terminal batch.

Like the Strands task path, it calls no gateway tools.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any, TypedDict

from c3_profile import part
from lg_adapter import LangGraphRunAdapter
from model_pin import ModelNotPinned, allowed_model_ids
from run_redactor import RunRedactor

logger = logging.getLogger(__name__)

REGION = os.environ.get("AWS_REGION", "us-east-1")

#: Errors after which the next pinned model is tried; anything else fails the run.
FALLBACK_CODES = frozenset(
    {
        "ThrottlingException",
        "ServiceUnavailableException",
        "ModelNotReadyException",
        "ModelTimeoutException",
        "InternalServerException",
    }
)

#: ``(model_id=, system=, messages=)`` -> ``{"text", "input_tokens", "output_tokens"}``.
ModelCall = Callable[..., dict[str, Any]]


class RunState(TypedDict, total=False):
    system: str
    messages: list[dict[str, str]]
    answer: str
    model_id: str
    input_tokens: int
    output_tokens: int


def _code(exc: BaseException) -> str:
    code = getattr(exc, "code", "")
    if code:
        return str(code)
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", "") or "")
    return ""


def build_graph(model: ModelCall, *, allowed: list[str]):
    """The specialist's graph: one ``model`` node over the run's pinned models."""
    from langgraph.graph import END, START, StateGraph

    if not allowed:
        raise ModelNotPinned("the run has no pinned model")

    def call_model(state: RunState) -> RunState:
        last: BaseException | None = None
        for model_id in allowed:
            try:
                answer = model(
                    model_id=model_id, system=state["system"], messages=state["messages"]
                )
            except Exception as exc:  # noqa: BLE001 — classified below
                if _code(exc) not in FALLBACK_CODES:
                    raise
                last = exc
                logger.warning(
                    "model unavailable; trying the next pinned model",
                    extra={"error_code": _code(exc)},
                )
                continue
            return {
                "answer": str(answer.get("text") or ""),
                "model_id": model_id,
                "input_tokens": int(answer.get("input_tokens") or 0),
                "output_tokens": int(answer.get("output_tokens") or 0),
            }
        assert last is not None
        raise last

    graph = StateGraph(RunState)
    graph.add_node("model", call_model)
    graph.add_edge(START, "model")
    graph.add_edge("model", END)
    return graph.compile()


def task_text(context: dict[str, Any]) -> str:
    """The last user message's text parts (the task)."""
    messages = (context.get("history") or {}).get("messages") or []
    for message in reversed(messages):
        if message.get("role") == "user":
            return "\n\n".join(
                str((p.get("payload") or {}).get("text") or "")
                for p in message.get("parts") or []
                if p.get("type") == "text"
            ).strip()
    return ""


def bedrock_converse(*, model_id: str, system: str, messages: list[dict[str, str]]) -> dict:
    """Bedrock Converse with the container role (the deployed model call)."""
    import boto3

    client = boto3.client("bedrock-runtime", region_name=REGION)
    response = client.converse(
        modelId=model_id,
        system=[{"text": system}] if system else [],
        messages=[{"role": m["role"], "content": [{"text": m["text"]}]} for m in messages],
    )
    blocks = ((response.get("output") or {}).get("message") or {}).get("content") or []
    usage = response.get("usage") or {}
    return {
        "text": "".join(str(b.get("text") or "") for b in blocks),
        "input_tokens": int(usage.get("inputTokens") or 0),
        "output_tokens": int(usage.get("outputTokens") or 0),
    }


def handle(
    payload: dict[str, Any],
    *,
    transport: Any,
    token: Callable[[], str],
    model: ModelCall = bedrock_converse,
    offload_for: Callable[[dict[str, Any]], Callable[[bytes], str] | None] | None = None,
) -> dict[str, Any]:
    """Run one IAM-inbound run to its terminal batch."""
    run_id = str(payload.get("runId") or "")
    if not run_id:
        return {"type": "error", "error_code": "INVALID_TASK", "message": "No runId"}

    redactor = RunRedactor()
    c2 = LangGraphRunAdapter(transport, run_id, redactor=redactor)
    try:
        machine_token = token()
        redactor.register(machine_token)
        context = c2.fetch_context(machine_token)
    except Exception as exc:  # noqa: BLE001 — the expiry job ends a run that never starts
        logger.error("context fetch failed", extra={"run_id": run_id, "error": type(exc).__name__})
        return {"type": "error", "error_code": "CONTEXT_UNAVAILABLE", "runId": run_id}
    if offload_for is not None:
        c2._offload = offload_for(context)  # noqa: SLF001 — the run's own store prefix

    model_pin = context.get("model") or {}
    status, reason = "completed", None
    try:
        allowed = allowed_model_ids(model_pin)
        if not allowed:
            raise ModelNotPinned("the run has no pinned model")
        c2.add_event("RunStarted")
        c2.flush()
        if c2.cancelled:
            return {"type": "task_completed", "runId": run_id, "status": "cancelled"}
        version = context.get("agentVersion") or {}
        state = build_graph(model, allowed=allowed).invoke(
            {
                "system": str(version.get("instructions") or "").strip(),
                "messages": [{"role": "user", "text": task_text(context) or "Complete the task."}],
            }
        )
        c2.add_message(
            "assistant",
            [
                part(
                    "text",
                    {"text": state["answer"], "format": "markdown"},
                    part_id=f"{run_id}-answer",
                )
            ],
            model_profile_id=model_pin.get("modelProfileId"),
        )
        c2.add_event("MessageCompleted", {"parts": 1})
        if state.get("input_tokens") or state.get("output_tokens"):
            c2.add_usage(
                state["model_id"], state.get("input_tokens", 0), state.get("output_tokens", 0)
            )
    except ModelNotPinned:
        status, reason = "failed", "model-unavailable"
    except Exception as exc:  # noqa: BLE001
        logger.exception("task run failed", extra={"run_id": run_id})
        status, reason = "failed", type(exc).__name__
    if c2.cancelled:
        return {"type": "task_completed", "runId": run_id, "status": "cancelled"}
    try:
        c2.flush(terminal={"status": status, "reason": reason})
    except Exception:  # noqa: BLE001
        logger.exception("terminal batch not accepted", extra={"run_id": run_id})
    return {"type": "task_completed", "runId": run_id, "status": status}
