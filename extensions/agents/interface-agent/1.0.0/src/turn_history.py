"""Keep replayed thinking blocks valid from one turn to the next.

Claude models with extended thinking sign every ``reasoningContent`` block, and
the signature binds the block to everything the model saw before it: the system
prompt and the earlier messages. The conversation history (AgentCore Memory, via
the Strands session manager) replays those blocks on every later request, so
Bedrock rejects the request with "Invalid `signature` in `thinking` block. The
block is bound to a different conversation" as soon as anything before a
replayed block differs from the request that produced it.

The runtime used to rebuild the system prompt on every request with the page
context appended (current page, selection, canvas pipeline id, node count,
navigation). Any change, such as a canvas that gained an id when the user
approved Save, made the next request fail. Two rules keep the request prefix
stable instead:

* **The page context travels with the question, once.** ``with_turn_context``
  appends it to the user's new message before Strands stores it, so it becomes
  part of the durable history and is byte-identical on every later request. A
  continuation (a tool result, an approval) adds nothing: it answers the
  question that already carries its context. The system prompt is the agent's
  instructions only and does not change within a conversation.
* **Settled turns are sent without their thinking.** ``without_settled_reasoning``
  drops ``reasoningContent`` from assistant messages before the latest question,
  for the model call only. A settled turn's reasoning is not needed to answer
  the next question, and dropping it means nothing else that can change between
  turns (the agent's instructions, the tools a page offers) can invalidate it.
  The blocks of the turn in progress are kept: Bedrock needs them while a tool
  loop is open, also when the loop resumes in a later run after an approval.
* **An open tool loop whose prefix changed is sent as text.** The browser
  offers different tools on different pages, so a loop that resumes after the
  user moved on can meet a different ``tools`` list (or system prompt) than its
  thinking was signed under. Each assistant message's binding (a digest of the
  system prompt, the tool specs and the messages sent before it) is recorded in
  agent state when it is produced. When a recorded binding no longer matches,
  the loop from that message on is rewritten, for that call only, as plain
  assistant and user text ("[Called tool ...]", "[Result of ...]"). Dropping
  the thinking alone is not enough: with thinking on, Claude requires the last
  assistant message of an open tool loop to start with a thinking block, and
  turning thinking off mid-loop is not something every fallback model accepts.
  A loop written as text has no open tool call, so it needs neither.

The plugin applies both rules to the agent that actually runs. The AG-UI adapter
builds its own agent per thread, so ``server._drive_agui`` hands it the plugin
explicitly, as it does the skills plugin.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: Heading of the context block appended to a question.
CONTEXT_HEADING = "## Current Context (when this message was sent)"

#: Content block kinds that mark a user message as a continuation, not a question.
_CONTINUATION_BLOCKS = ("toolResult", "interruptResponse")


def is_question(message: Any) -> bool:
    """Whether ``message`` is a user turn the person typed (no tool result in it)."""
    if not isinstance(message, dict) or message.get("role") != "user":
        return False
    content = message.get("content")
    if not isinstance(content, list) or not content:
        return False
    return not any(
        isinstance(block, dict) and any(kind in block for kind in _CONTINUATION_BLOCKS)
        for block in content
    )


def context_block(summary: str) -> dict[str, str] | None:
    """The text block that carries ``summary``, or None when there is no context."""
    summary = (summary or "").strip()
    if not summary:
        return None
    return {"text": f"{CONTEXT_HEADING}\n{summary}"}


def with_turn_context(messages: Any, summary: str) -> list[dict[str, Any]] | None:
    """``messages`` with the context appended to its question, or None for no change.

    Only an invocation that ends in a new question gets the context: a
    continuation carries tool results or interrupt responses and is left as it
    is. The input list and its messages are not mutated.
    """
    block = context_block(summary)
    if block is None or not isinstance(messages, list) or not messages:
        return None
    last = messages[-1]
    if not is_question(last):
        return None
    folded = {**last, "content": [*last["content"], block]}
    return [*messages[:-1], folded]


def without_settled_reasoning(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``messages`` without the reasoning of assistant turns before the latest question.

    Returns the input list itself when nothing is dropped. An assistant message
    that holds nothing but reasoning keeps it, since an empty message is not a
    valid request. The input list and its messages are not mutated.
    """
    latest = next(
        (i for i in range(len(messages) - 1, -1, -1) if is_question(messages[i])),
        -1,
    )
    if latest <= 0:
        return messages
    changed = False
    result: list[dict[str, Any]] = []
    for index, message in enumerate(messages):
        content = message.get("content") if isinstance(message, dict) else None
        if index < latest and message.get("role") == "assistant" and isinstance(content, list):
            kept = [b for b in content if not (isinstance(b, dict) and "reasoningContent" in b)]
            if kept and len(kept) != len(content):
                message = {**message, "content": kept}
                changed = True
        result.append(message)
    return result if changed else messages


#: Agent state key of the bindings: assistant message tracking id -> digest.
BINDINGS_STATE_KEY = "medialake:thinking_bindings"


def _latest_question(messages: list[dict[str, Any]]) -> int:
    return next((i for i in range(len(messages) - 1, -1, -1) if is_question(messages[i])), -1)


def binding_digest(system_prompt: Any, tool_specs: Any, messages: list[dict[str, Any]]) -> str:
    """What a thinking block is signed against: system prompt, tools, earlier messages.

    Only ``role`` and ``content`` count; ``tracking_id`` and ``metadata`` never
    reach the model.
    """
    prefix = [{"role": m.get("role"), "content": m.get("content")} for m in messages]
    blob = json.dumps([system_prompt, tool_specs, prefix], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _has_reasoning(message: dict[str, Any]) -> bool:
    content = message.get("content")
    return isinstance(content, list) and any(
        isinstance(b, dict) and "reasoningContent" in b for b in content
    )


def stale_from(
    messages: list[dict[str, Any]],
    system_prompt: Any,
    tool_specs: Any,
    bindings: dict[str, str],
) -> int | None:
    """Index of the first open-loop assistant message whose thinking lost its binding.

    The open loop is everything after the latest question. A message with no
    recorded binding (produced before bindings were recorded) is trusted.
    """
    for index in range(_latest_question(messages) + 1, len(messages)):
        message = messages[index]
        if message.get("role") != "assistant" or not _has_reasoning(message):
            continue
        recorded = bindings.get(str(message.get("tracking_id") or ""))
        if recorded and recorded != binding_digest(system_prompt, tool_specs, messages[:index]):
            return index
    return None


def _result_text(block: dict[str, Any], names: dict[str, str]) -> str:
    result = block["toolResult"]
    parts = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        if "text" in item:
            parts.append(str(item["text"]))
        elif "json" in item:
            parts.append(json.dumps(item["json"], default=str))
        else:
            parts.append(f"[{next(iter(item), 'content')} omitted]")
    call_id = str(result.get("toolUseId") or "")
    status = result.get("status") or "success"
    return f"[Result of {names.get(call_id, 'tool')} ({status}): {' '.join(parts)}]"


def _as_text(message: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    texts: list[str] = []
    for block in message.get("content") or []:
        if not isinstance(block, dict) or "reasoningContent" in block:
            continue
        if "text" in block:
            texts.append(str(block["text"]))
        elif "toolUse" in block:
            use = block["toolUse"]
            names[str(use.get("toolUseId") or "")] = str(use.get("name") or "tool")
            texts.append(
                f"[Called tool {use.get('name')} with input "
                f"{json.dumps(use.get('input'), default=str)}]"
            )
        elif "toolResult" in block:
            texts.append(_result_text(block, names))
        else:
            texts.append(f"[{next(iter(block), 'content')} omitted]")
    return {"role": message["role"], "content": [{"text": "\n".join(texts) or "[no content]"}]}


def fold_tool_loop(messages: list[dict[str, Any]], start: int) -> list[dict[str, Any]]:
    """``messages`` with ``messages[start:]`` written as plain text, roles kept.

    The count and the role order stay as they were, so alternation holds. The
    input list and its messages are not mutated.
    """
    names: dict[str, str] = {}
    for message in messages[:start]:
        for block in message.get("content") or []:
            if isinstance(block, dict) and "toolUse" in block:
                use = block["toolUse"]
                names[str(use.get("toolUseId") or "")] = str(use.get("name") or "tool")
    return [*messages[:start], *(_as_text(m, names) for m in messages[start:])]


def plugins_for(summary: str) -> list[Any]:
    """The turn-history plugin for one run, carrying that run's page context."""
    from strands.hooks import (  # noqa: PLC0415 - the runtime's pinned strands
        BeforeInvocationEvent,
        MessageAddedEvent,
    )
    from strands.middleware import InvokeModelStage  # noqa: PLC0415
    from strands.plugins import Plugin  # noqa: PLC0415

    class TurnHistory(Plugin):
        name = "medialake:turn-history"

        def __init__(self) -> None:
            super().__init__()
            self.summary = summary
            # The binding of the request in flight, for the message it produces.
            self.pending: str | None = None

        def init_agent(self, agent: Any) -> None:
            agent.add_hook(self._before_invocation, BeforeInvocationEvent)
            agent.add_hook(self._message_added, MessageAddedEvent)
            agent.add_middleware(InvokeModelStage.Input, self._before_model_call)

        @staticmethod
        def _bindings(agent: Any) -> dict[str, str]:
            try:
                value = agent.state.get(BINDINGS_STATE_KEY)
            except Exception:  # noqa: BLE001 - no state, no bindings
                return {}
            return dict(value) if isinstance(value, dict) else {}

        def _message_added(self, event: Any) -> None:
            message = event.message
            pending, self.pending = self.pending, None
            if message.get("role") != "assistant" or not pending:
                return
            agent = event.agent
            messages = list(getattr(agent, "messages", None) or [])
            # Only the open loop's bindings can matter later; settled turns
            # are sent without thinking.
            live = {
                str(m.get("tracking_id"))
                for m in messages[_latest_question(messages) + 1 :]
                if m.get("tracking_id")
            }
            bindings = {k: v for k, v in self._bindings(agent).items() if k in live}
            if message.get("tracking_id"):
                bindings[str(message["tracking_id"])] = pending
            try:
                agent.state.set(BINDINGS_STATE_KEY, bindings)
            except Exception:  # noqa: BLE001 - a lost record only means the block is trusted
                logger.warning("Thinking binding not recorded")

        def _before_invocation(self, event: Any) -> None:
            # Runs before Strands appends the invocation's messages to the
            # history, so the session manager stores the question with it.
            folded = with_turn_context(event.messages, self.summary)
            if folded is not None:
                event.messages = folded

        async def _before_model_call(self, context: Any) -> Any:
            # The middleware context is a per-call copy: the stored history
            # keeps every block.
            kept = without_settled_reasoning(context.messages)
            start = stale_from(
                kept, context.system_prompt, context.tool_specs, self._bindings(context.agent)
            )
            if start is not None:
                logger.warning(
                    "The open tool loop's thinking no longer matches the request; "
                    "sending the loop from message %d as text",
                    start,
                )
                kept = fold_tool_loop(kept, start)
            self.pending = binding_digest(context.system_prompt, context.tool_specs, kept)
            return context if kept is context.messages else context.replace(messages=kept)

    return [TurnHistory()]
