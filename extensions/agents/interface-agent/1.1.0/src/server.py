"""Media Lake interface agent: the AgentCore Runtime container entrypoint (2.0.0).

Each invocation is one Fabric run, named by its run id (C2):

1. A chat run's RunAgentInput carries the run id and, in forwardedProps, the
   user's token; a task, child or external run's payload is ``{ runId }`` and
   its token comes from the machine client.
2. The run's context comes from Media Lake: instructions and skills, the pinned
   model and fallbacks, the tool ceiling, the history and the ingest cursors.
3. A fresh Strands agent runs the turn; ag-ui-strands streams it to the browser
   within the C3 profile.
4. Every event, message and model usage is recorded back to the run in ordered
   batches; a pause flushes its interrupt first, and the last batch is terminal.

Runtime contract: GET /ping (health) and POST /invocations (AG-UI stream).

Environment variables:
    API_ENDPOINT:                     The agents API base (C2 calls, SigV4).
    AWS_REGION:                       Region for Bedrock and the API signature.
    RUNTIME_CLASS:                    ``interface`` (chat) or ``workflow`` (task).
    INTERFACE_AGENT_MEMORY_ID:        AgentCore Memory resource id.
    RUN_STORE_BUCKET:                 The run store, for payloads over 64 KB.
    RECORD_RUN_CONTENT:               ``true`` to record content.
    AGENTS_RUNTIME_CLIENT_ID, AGENTS_RUNTIME_CLIENT_SECRET_ARN, AGENTS_TOKEN_URL:
                                      The machine client (IAM-inbound runtimes only).
    POWERTOOLS_METRICS_NAMESPACE:     ``MediaLake/Agents``.
"""

from __future__ import annotations

import contextvars as _contextvars_ui
import json
import logging
import os
import queue
import threading
import threading as _threading_ui  # noqa: F401 (retained import; collector uses contextvars)
import time
from dataclasses import dataclass
from typing import Any

import boto3
import fabric_run

# Imported at module scope, not lazily inside the turn, so a missing dependency
# breaks the container at boot instead of returning a RUN_ERROR to every user. This
# is the only run path now, so there is no degraded mode worth preserving.
from ag_ui.core import CustomEvent, EventType, RunAgentInput, RunErrorEvent
from agui_runtime import build_agui_agent
from bedrock_agentcore import BedrockAgentCoreApp
from bedrock_agentcore.memory.integrations.strands.config import AgentCoreMemoryConfig
from bedrock_agentcore.memory.integrations.strands.session_manager import (
    AgentCoreMemorySessionManager,
)
from c2_client import C2Client, C2Error
from c3_profile import part
from log_capture import safe_fields
from model_pin import ModelNotPinned, enforce_pinned_model
from strands import Agent
from strands.models.bedrock import BedrockModel
from token_handling import take_forwarded_token

logging.basicConfig(level=logging.INFO)
# Content-free JSON lines with the turn's runId, traceId and
# tenantId, and the per-run secret scrub, on every handler (Gap 4: both filters
# existed but were never installed).
import log_capture as _log_capture  # noqa: E402

_log_capture.install_runtime_logging()
fabric_run.install_log_scrubbing()
logger = logging.getLogger("interface-agent")

# Configuration
# Claude Sonnet 4.6 via the US geo cross-region inference profile. Newer Claude
# models are invokable only through an inference profile, never the bare
# on-demand model id. Sonnet 4.6 profile IDs carry NO date suffix and NO `-v1:0`
# version — appending either yields a ValidationException at invoke time.
DEFAULT_MODEL_ID = "us.anthropic.claude-sonnet-4-6"
MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", DEFAULT_MODEL_ID)
REGION = os.environ.get("AWS_REGION", "us-east-1")
MEMORY_ID = os.environ.get("INTERFACE_AGENT_MEMORY_ID", "")
#: CloudWatch namespace of the runtime's metrics.
METRIC_NAMESPACE = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Agents")
#: The machine client's tokens for IAM-inbound runs (reused until 300 s before expiry).
_MACHINE_TOKENS = fabric_run.MachineTokenSource()
# "interface" (interactive SSE chat) or "workflow" (async pipeline task). The
# same container image serves both runtimes; the class selects the code path.
RUNTIME_CLASS = os.environ.get("RUNTIME_CLASS", "interface")

API_ENDPOINT = os.environ.get("API_ENDPOINT", "")

SYSTEM_PROMPT = """\
You are the Media Lake interface agent — a conversational AI assistant for \
media asset management. You help media managers find, analyze, and act on \
their media assets through natural language.

Capabilities:
- Search and evaluate assets by metadata, tags, and content
- Propose actions on assets (tag, edit, derive) for user review
- Help construct and modify pipeline definitions on the canvas
- Navigate the user to relevant pages and resources
- Report on task status and invocation history

Rules:
- Always respect tenant boundaries — you only see and act on the current tenant's data.
- Never execute write operations directly — propose actions for user review.
- Be concise, accurate, and helpful.
- When you cannot complete a request, explain why clearly and suggest alternatives.
- Reference assets by their ID and name when discussing them.
- When you have context about the user's current page and selection, USE IT proactively.
- If you know the user is on an asset detail page, reference that specific asset.
- If you know the user has assets selected in their bin, reference those assets by ID.

UI actions (navigate, apply a search filter, build a pipeline, run a workflow):
these are surfaced to the user as structured action cards by the runtime. Do NOT
emit XML or raw JSON for them in your text — describe your intent in one short
sentence and call the appropriate tool; the runtime turns tool calls and
action events into cards the user approves. Only state results you actually
received from a tool — never invent counts or IDs.
"""

# Deprecated in the AG-UI rebuild: UI actions are now structured tool calls /
# `media.action` parts driven by the Chat Capability Registry, not XML tags in
# the model's text. Kept as an empty string so any lingering reference is inert;
# the registry-generated action prompt fragment replaces it.
_RESPONSE_ACTION_CONTRACT = ""

# The canvas action needs more than its JSON Schema, because handle names are
# per-node data no schema can enumerate. Measured against the shipped catalog,
# only 8 of 132 node types declare an output literally named `output` and 18 of
# 122 declare an input named `input` — so a guessed handle name is wrong roughly
# nine times in ten, and the canvas rejects that edge while still placing the
# node. That asymmetry is how pipelines kept arriving with three nodes and no
# connections: the proposal looked complete and was not.
_CANVAS_ACTION_GUIDANCE = """\
### Building a pipeline with `apply_canvas_change_set`

A pipeline is nodes AND the connections between them. A change set carrying nodes
but no `addConnections` is not a pipeline — it is a pile of nodes the user has to
wire up by hand. Send both, every time.

payload shape:
{
  "addNodes": [
    {"ref": "n1", "nodeId": "agent-trigger", "fieldValues": {}},
    {"ref": "n2", "nodeId": "analyze-image", "fieldValues": {"prompt": "..."}}
  ],
  "addConnections": [
    {"from": "n1", "fromHandle": "trigger", "to": "n2", "toHandle": "image"}
  ]
}

- `ref` is yours to invent. It only has to be unique within the change set and to
  match what `addConnections` names. `nodeId` must be a real catalog id.
- `fromHandle` / `toHandle` are the source node's declared OUTPUT handle name and
  the target node's declared INPUT handle name — real examples are `trigger`,
  `image`, `analysis`, `upstream_result`, `metadata_updated`. They are almost
  never `output` / `input`.
- Read the real names off `list_nodes` (each summary carries its connection
  handles) or `get_node_version` before you propose. Do not guess them.
- If you truly cannot determine a handle, OMIT `fromHandle`/`toHandle` instead of
  inventing one: an omitted handle is resolved against the node's definition,
  whereas a wrong one is dropped.\
"""

app = BedrockAgentCoreApp()

# --- UI action tool -------------------------------------------------------
# The model proposes UI actions (navigate, filter, select, canvas edits, …) by
# CALLING this tool rather than emitting XML. The tool RETURNS the action as JSON,
# and `agui_runtime.make_ui_action_handler` — registered as this tool's
# `custom_result_handler` — parses that result and emits it as a `media.action` part
# (`CUSTOM ml.part`), which the frontend renders as a themed action card. This is the
# structured replacement for the old XML-in-text response_action hack.
#
# The per-turn collector below is NOT the delivery path. It survives from the
# pre-AG-UI design, where actions were flushed after the stream; nothing consumes
# it now, and its one remaining job is numbering `actionId` within a turn. Do not
# reintroduce a flush without removing the handler, or a card would arrive twice.

# A ContextVar rather than thread-local: Strands may run a tool in an executor
# thread or a child task, and a ContextVar propagates across asyncio tasks and
# ``asyncio.to_thread`` where a threading.local would not — so the collector is
# reachable from wherever the tool actually executes within the run.
_ui_actions_var: _contextvars_ui.ContextVar[list[dict] | None] = _contextvars_ui.ContextVar(
    "ui_actions", default=None
)


def _reset_ui_actions() -> None:
    _ui_actions_var.set([])


def _collected_ui_actions() -> list[dict]:
    return list(_ui_actions_var.get() or [])


_UI_ACTION_RESULT_NOTE = (
    "Shown to the user as an action card; not applied yet. It runs in the browser "
    "only after this reply (navigation after a short countdown the user can cancel, "
    "anything else when the user clicks Apply) and you will not be told whether it "
    "ran. Do not tell the user it already happened: say you are taking them there "
    "or that the card will do it."
)


try:
    from strands import tool as _strands_tool

    @_strands_tool
    def propose_ui_action(action_type: str, payload: dict | None = None, summary: str = "") -> str:
        """Propose a change to what the UI shows, for the user to review.

        This is for things you cannot do yourself because they live in the browser:
        navigating, applying a search filter, setting a filter, selecting assets,
        opening a drawer, building on the canvas. The user sees an action card and
        approves it; the UI performs it, not you.

        This is NOT the way to change data. To update an asset's tags or run a
        workflow on an asset, call that tool directly — it pauses and shows the user
        the exact change for approval before anything is written. Proposing a card
        instead routes around that gate and shows the user a summary you wrote rather
        than the real arguments, so it is less safe, not more.

        Args:
            action_type: the action id (e.g. "navigate", "apply_search_filter",
                "set_filter", "select_rows", "open_drawer", "apply_canvas_change_set",
                "select_workflow").
            payload: action-specific parameters. Shapes differ per action —
                "navigate" takes {"target_path": "/assets/<assetId>"}, an app
                route starting with "/" (not an API path);
                "apply_canvas_change_set" takes
                {"addNodes": [{"ref": "n1", "nodeId": "agent-trigger",
                "fieldValues": {}}], "addConnections": [{"from": "n1",
                "fromHandle": "trigger", "to": "n2", "toHandle": "image"}]},
                where the handle names are the source node's declared output name
                and the target node's declared input name — look them up with
                list_nodes / get_node_version, they are almost never
                "output"/"input". A canvas change set with more than one node and
                no addConnections leaves the user an unwired pile of nodes.
            summary: a one-line description shown on the card.

        Returns the action with ``status: "proposed"``: the card is shown to the
        user, and the browser, not you, applies it later.
        """
        actions = _ui_actions_var.get()
        if actions is None:
            actions = []
            _ui_actions_var.set(actions)
        # camelCase because this dict IS the CUSTOM event value: the AG-UI handler
        # reads `actionType` and the frontend's UiActionData reads `actionId`,
        # `actionType`, `payload`, `summary`. Emitting snake_case here made the
        # handler drop every action for want of `actionType`.
        action = {
            "actionId": f"act_{len(actions)}_{int(time.time() * 1000)}",
            "actionType": action_type,
            "payload": payload or {},
            "summary": summary,
        }
        actions.append(action)
        # The RESULT is the delivery mechanism, not the collector above.
        # `make_ui_action_handler` parses this string as the action to emit as a
        # `media.action` part. Returning a prose acknowledgement instead —
        # which is what this did — meant `json.loads` raised on every call and the
        # card never reached the UI, while the model was told the card had been
        # shown and cheerfully wrote "click Go on the card above".
        #
        # The model reads this same string, so it also says what has NOT happened:
        # the browser applies the action later (an auto action after a countdown
        # the user can cancel), and nothing reports back. A bare action object read
        # as a completed one, and the agent told the user it had navigated while
        # the page had not moved. The handler emits only the action keys.
        return json.dumps({**action, "status": "proposed", "note": _UI_ACTION_RESULT_NOTE})
except Exception:  # noqa: BLE001 — if strands.tool is unavailable at import, skip
    propose_ui_action = None  # type: ignore[assignment]

# Lazily-initialized clients
_dynamodb_table = None
_s3_client = None
_artifact_cache: dict[str, dict] = {}


def _get_s3():
    """Get the S3 client (cached)."""
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3", region_name=REGION)
    return _s3_client


def _extract_prompt(payload: dict[str, Any]) -> str:
    """Extract user prompt from the request payload."""
    if not isinstance(payload, dict):
        return ""

    for key in ("prompt", "input", "inputText", "text", "query"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in reversed(messages):
            if isinstance(msg, dict) and msg.get("role") == "user":
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    return content.strip()
                if isinstance(content, list):
                    parts = [
                        p.get("text", "") for p in content if isinstance(p, dict) and p.get("text")
                    ]
                    joined = " ".join(parts).strip()
                    if joined:
                        return joined
    return ""


def _extract_context_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Extract context payload (page state, selection, etc.) from the request.

    Accepts the AG-UI ``RunAgentInput`` shape (``forwardedProps``) as well as the
    legacy ``contextPayload``/``context_payload`` keys.
    """
    return (
        payload.get("forwardedProps")
        or payload.get("forwarded_props")
        or payload.get("context_payload")
        or payload.get("contextPayload")
        or {}
    )


def _action_prompt_from_context(run_context: dict) -> str:
    """The UI actions fragment from the C2 context's ``uiActions``.

    The agents service resolves the agent's chat capability registry when it
    builds the run context, so the runtime makes no call of its own for it.
    """
    return _render_action_prompt(list(run_context.get("uiActions") or []))


def _render_action_prompt(actions: list[dict]) -> str:
    """Turn resolved action capabilities into the system-prompt fragment.

    Split out from the fetch so the prompt TEXT is testable without a network
    round trip. It needed to be: the payload schema silently went missing from
    this fragment and nothing noticed, which left the model inventing the canvas
    payload's field names and producing pipelines with no connections.
    """
    if not actions:
        return ""

    lines = [
        "## UI actions you may take",
        "When the user's intent matches one of these, CALL the `propose_ui_action` "
        "tool with the matching `action_type` and a `payload` — the runtime turns "
        "it into a card the user approves. Do NOT just describe the action in text, "
        "and do NOT emit XML or JSON; call the tool. Available action types:",
        "",
    ]
    gate_note = {
        # The browser runs an auto action after this reply, behind a countdown the
        # user can cancel. "applies automatically" alone read as "is done", and the
        # agent told users they were on a page the browser had not opened yet.
        "auto": (
            "applies automatically in the browser after a short countdown the user can "
            "cancel; say you are taking them there, never say it already happened"
        ),
        "confirm": "the user confirms on a card",
        "interrupt": "requires explicit approval",
    }
    for a in sorted(actions, key=lambda x: str(x.get("type", ""))):
        note = gate_note.get(str(a.get("gate", "")), str(a.get("gate", "")))
        lines.append(
            f"- **{a.get('type')}** ({a.get('plane')}): {a.get('label')} "
            f"— {a.get('description', '')} [{note}]"
        )
        # The registry's payload_schema is the ONLY place the payload's field names
        # exist. Fetching it and then dropping it — which this did — left the model
        # to invent them from the label, and "Add/connect/configure nodes" was the
        # entire specification it had for a canvas change set. `payloadSchema` is
        # the wire name: ResolvedActionCapability is a BaseResponse, so the field
        # is aliased to camelCase; snake_case is accepted too in case a caller
        # hands us the unaliased form.
        schema = a.get("payloadSchema") or a.get("payload_schema")
        if isinstance(schema, dict) and schema.get("properties"):
            lines.append(f"  - payload: `{json.dumps(schema, separators=(',', ':'))}`")

    if any(str(a.get("type", "")) == "apply_canvas_change_set" for a in actions):
        lines.extend(["", _CANVAS_ACTION_GUIDANCE])

    return "\n".join(lines)


def _cache_config() -> Any:
    """Bedrock prompt caching for the tool block, the system prompt and the history.

    Every model call resends the tools and the instructions, and a turn is several
    calls, so the same prefix was billed in full again and again. ``strategy="auto"``
    places cache points on the tool block, at the end of the system prompt and on the
    conversation for Claude models (and none for a model without caching). The tool
    block is identical across turns; the system prompt carries the page context, so
    it is reused within a turn and across turns on the same page.
    """
    from strands.models import CacheConfig  # noqa: PLC0415 - the runtime's pinned strands

    return CacheConfig(strategy="auto", system_prompt_ttl=True, tools_ttl=True)


def _build_agent(
    artifact: dict | None,
    session_manager: AgentCoreMemorySessionManager | None = None,
    tenant_id: str = "default",  # noqa: ARG001 — positional, callers pass it (as 1.0.0)
    tools: list | None = None,
    action_prompt: str = "",
    plugins: list | None = None,
) -> Agent:
    """Construct a fresh Strands agent per invocation.

    When session_manager is provided, the agent automatically:
    - Loads conversation history from AgentCore Memory at start
    - Persists user + assistant messages after each turn
    - Feeds LTM retrieval results into context

    Tools come from the AgentCore Gateway (MCP), resolved by the caller inside
    the MCP session and passed in via ``tools``. The artifact still supplies the
    model id + compiled instructions. Falls back to the container defaults
    (SYSTEM_PROMPT) when no artifact is available.

    The system prompt holds nothing that changes within a conversation. The
    page context goes into the user's question instead (``turn_history``): a
    replayed thinking block is bound to the system prompt it was produced
    under, so a per-request prompt made the turn after any context change fail.
    """
    model = BedrockModel(
        model_id=artifact.get("model_id", MODEL_ID) if artifact else MODEL_ID,
        region_name=REGION,
        cache_config=_cache_config(),
    )

    # The system prompt: the instructions and the UI actions fragment, both fixed per conversation.
    # NOTE: `.get` with a default only falls back when the key is ABSENT, and
    # _compile_revision_artifact always writes `instructions` — so for any published
    # agent SYSTEM_PROMPT is unreachable and the artifact's text is the whole prompt.
    # An agent published with empty instructions therefore gets an empty prompt, not
    # the container default; `or SYSTEM_PROMPT` makes the fallback mean what it reads.
    system = (artifact.get("instructions") or SYSTEM_PROMPT) if artifact else SYSTEM_PROMPT
    # Assigned skills contribute their instructions. The artifact resolved them at
    # publish time; before that they were compiled and dropped on the floor, so a
    # skill supplied its tool bindings and none of the guidance that explains when
    # and how to use them.
    # UI actions are described by the Chat Capability Registry's generated prompt
    # fragment (fetched per-agent and passed as `action_prompt`), not by a
    # hand-written XML contract. _RESPONSE_ACTION_CONTRACT is retained empty.
    if _RESPONSE_ACTION_CONTRACT:
        system += "\n\n" + _RESPONSE_ACTION_CONTRACT
    if action_prompt:
        system += "\n\n" + action_prompt

    agent_kwargs: dict[str, Any] = {
        "model": model,
        "system_prompt": system,
        "session_manager": session_manager,
    }
    # Combine backend (MCP) tools with the local propose_ui_action tool so the
    # model can propose UI actions as structured tool calls (rendered as cards).
    combined_tools = list(tools or [])
    if propose_ui_action is not None:
        combined_tools.append(propose_ui_action)
    if combined_tools:
        agent_kwargs["tools"] = combined_tools
    if plugins:
        # The AgentSkills plugin: skill names and descriptions in the prompt,
        # instructions loaded on activation (amendment 2026-11-10).
        agent_kwargs["plugins"] = list(plugins)

    return Agent(**agent_kwargs)


#: Deltas held in flight between the model thread and the HTTP response.
#:
#: Bounded because an unbounded queue lets a producer that outruns the consumer
#: grow without limit inside a container with a fixed memory budget. Large enough
#: that ordinary jitter never blocks the model, small enough that an abandoned
#: stream cannot accumulate a whole answer.
_STREAM_QUEUE_MAXSIZE = 256

#: How long a producer waits for room before re-checking cancellation.
_STREAM_OFFER_TIMEOUT_SECONDS = 0.5


def _offer(q: queue.Queue, item: Any, cancelled: threading.Event) -> bool:
    """Put ``item`` on ``q``, giving up if the consumer has gone away.

    A plain ``put`` on a bounded queue blocks forever once nobody is draining it,
    which would pin the worker thread for the life of the container. Waiting in
    slices instead lets the producer notice cancellation and stop.
    """
    while not cancelled.is_set():
        try:
            q.put(item, timeout=_STREAM_OFFER_TIMEOUT_SECONDS)
            return True
        except queue.Full:
            # Re-check whether the consumer is still there, then wait again.
            continue
    return False


def _drain(q: queue.Queue) -> None:
    """Empty the queue so a producer blocked on a full one can finish and exit."""
    while True:
        try:
            q.get_nowait()
        except queue.Empty:
            return


#: Cap on a tool's argument/result text sent to the browser. Tool results can be
#: large (a full pipeline listing, a search page); the card is evidence for the
#: answer, not a data export, and an unbounded payload would bloat every turn's
#: event stream.
_TOOL_LABEL_MAX = 2000


def _tool_payload_label(value: Any) -> str:
    """Render a tool's arguments or result as compact, bounded text.

    Never raises: this decorates a card, so a value that will not serialize must
    degrade to its repr rather than break the turn it is describing.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, default=str, separators=(",", ":"))
        except Exception:  # noqa: BLE001
            text = str(value)
    text = text.strip()
    if len(text) > _TOOL_LABEL_MAX:
        return text[:_TOOL_LABEL_MAX] + "… (truncated)"
    return text


def _summarize_context(context_payload: dict) -> str:
    """Summarize context payload within the injection budget.

    Produces a structured summary the agent can reference directly, so it
    knows what page the user is on, what they have selected, etc.
    """
    parts = []

    page = context_payload.get("currentPage") or context_payload.get("current_page")
    if page:
        parts.append(f"**Current page:** {page}")

    selection = context_payload.get("assetBinSelection") or context_payload.get(
        "asset_bin_selection"
    )
    if selection:
        if isinstance(selection, dict):
            ids = selection.get("assetIds") or selection.get("asset_ids") or []
            count = selection.get("count") or len(ids)
            parts.append(f"**Asset Bin selection:** {count} asset(s) selected")
            if ids:
                parts.append(f"  Asset IDs: {', '.join(str(i) for i in ids[:20])}")
                if len(ids) > 20:
                    parts.append(f"  ...and {len(ids) - 20} more")
        elif isinstance(selection, list):
            parts.append(f"**Asset Bin selection:** {len(selection)} asset(s)")
            parts.append(f"  Asset IDs: {', '.join(str(i) for i in selection[:20])}")

    page_context = context_payload.get("activePageContext") or context_payload.get(
        "active_page_context"
    )
    if page_context and isinstance(page_context, dict):
        ctx_type = page_context.get("type", "unknown")
        parts.append(f"**Page context type:** {ctx_type}")

        if ctx_type == "asset_detail":
            asset_id = page_context.get("assetId") or page_context.get("asset_id")
            if asset_id:
                parts.append(f"  User is viewing asset: {asset_id}")
                parts.append(
                    "  → You can reference 'this asset' or 'this image' to mean this specific asset."
                )

        elif ctx_type == "search":
            query = page_context.get("query")
            if query:
                parts.append(f'  Active search query: "{query}"')
            result_ids = page_context.get("resultIds") or page_context.get("result_ids") or []
            if result_ids:
                parts.append(f"  Search results showing: {len(result_ids)} assets")

        elif ctx_type == "canvas":
            pipeline_id = page_context.get("pipelineId") or page_context.get("pipeline_id")
            if pipeline_id:
                parts.append(f"  User is editing pipeline: {pipeline_id}")
            else:
                parts.append("  User is building a new, unsaved pipeline")
            parts.append(
                "  → The canvas is open: read it with canvas_get_pipeline, change it with"
                " canvas_apply_edits (applied at once, validated, undoable), and save or deploy"
                " it with canvas_save / canvas_deploy (each asks the user first)."
            )
            definition = page_context.get("definition")
            if definition and isinstance(definition, dict):
                nodes = definition.get("nodes") or []
                edges = definition.get("edges") or []
                parts.append(f"  Canvas has {len(nodes)} nodes and {len(edges)} connections")
            if page_context.get("definitionTruncated") or page_context.get("definition_truncated"):
                parts.append("  (Canvas definition truncated due to size)")

        elif ctx_type == "upload":
            status = page_context.get("status", "idle")
            count = page_context.get("uploadCount") or page_context.get("upload_count", 0)
            parts.append(f"  Upload status: {status}, count: {count}")

    # Navigation history
    nav_history = (
        context_payload.get("navigationHistory") or context_payload.get("navigation_history") or []
    )
    if nav_history and len(nav_history) > 0:
        recent = nav_history[-3:]  # Last 3 pages
        paths = [entry.get("path", "") for entry in recent if isinstance(entry, dict)]
        if paths:
            parts.append(f"**Recent navigation:** {' → '.join(paths)}")

    # Resolved @-mentions. Rendered as unambiguous references so the
    # agent reasons over IDs instead of inferring entities from page context.
    parts.extend(_render_mentioned_entities(context_payload))

    # Truncate to budget (~1024 tokens ≈ 4096 chars)
    summary = "\n".join(parts)
    return summary[:4096]


def _render_mentioned_entities(context_payload: dict) -> list[str]:
    """Render the context payload's ``mentionedEntities`` section.

    Produces a compact bullet list, one line per resolved mention, e.g.::

        **Mentioned entities:** (the user explicitly referenced these — prefer
        their IDs over page-context inference)
        - person "Ted Calder" (id: ent-123, matched name:"Ted Calder")

    This is pure prompt-text rendering of what the payload already carries — no
    tools, no auth, no resolution (dependency guard). Malformed entries
    (missing any of the five required fields, or non-dict items) are skipped
    defensively rather than raising.
    """
    mentions = context_payload.get("mentionedEntities") or context_payload.get("mentioned_entities")
    if not isinstance(mentions, list) or not mentions:
        return []

    lines: list[str] = []
    for entry in mentions:
        if not isinstance(entry, dict):
            continue
        entity_type = entry.get("type")
        key = entry.get("key")
        value = entry.get("value")
        entity_id = entry.get("id")
        display_value = entry.get("displayValue") or entry.get("display_value")
        # All five identifiers are required; skip anything incomplete.
        if not all(
            isinstance(field, str) and field
            for field in (entity_type, key, value, entity_id, display_value)
        ):
            continue
        lines.append(
            f'- {entity_type} "{display_value}" (id: {entity_id}, matched {key}:"{value}")'
        )

    if not lines:
        return []

    return [
        "**Mentioned entities:** (the user explicitly referenced these — "
        "prefer their IDs over page-context inference)",
        *lines,
    ]


# ---------------------------------------------------------------------------
# Workflow (async pipeline task) path — RUNTIME_CLASS=workflow
# ---------------------------------------------------------------------------


def _extract_usage(result: Any, duration_ms: int) -> dict[str, int]:
    """Pull token usage + latency off a Strands agent RESULT.

    Scope: the ONE-SHOT task path only, where ``result`` is the ``AgentResult``
    returned by calling the agent directly and its metrics are therefore the
    metrics of the run that just happened.

    Do NOT use this for the AG-UI path. There the agent this container builds is
    only a template — ``ag-ui-strands`` constructs and drives its own Agent — so
    both the result and the template's metrics are empty, and passing the agent
    here returned zeros for every interactive turn. That path uses
    ``usage_collector.UsageCollector``, which rides along as a hook on the agent
    that actually runs.

    The completion route (task_completion.py) records ``input_tokens`` /
    ``output_tokens`` / ``duration_ms`` on the invocation record from the
    ``usage`` block, so return those snake_case keys. Strands surfaces token
    counts in camelCase (``inputTokens`` / ``outputTokens`` / ``totalTokens``)
    either on ``result.metrics.accumulated_usage`` or, on some result shapes,
    under a ``metadata.usage`` dict. Probe both defensively — usage is
    best-effort telemetry and must never break task completion.
    """
    usage: dict[str, Any] = {}
    try:
        # ``metrics`` on an AgentResult, ``event_loop_metrics`` on the Agent
        # itself. Both are probed so this works whether it is handed the result
        # of a one-shot call or the agent left over after a stream, where the
        # result object is not always surfaced to the caller.
        metrics = getattr(result, "metrics", None) or getattr(result, "event_loop_metrics", None)
        acc = getattr(metrics, "accumulated_usage", None) if metrics is not None else None
        if isinstance(acc, dict):
            usage = acc
        elif isinstance(result, dict):
            usage = (result.get("metadata") or {}).get("usage") or {}
    except Exception:  # noqa: BLE001
        usage = {}

    def _int(*keys: str) -> int:
        for k in keys:
            v = usage.get(k)
            if isinstance(v, (int, float)):
                return int(v)
        return 0

    return {
        "input_tokens": _int("inputTokens", "input_tokens"),
        "output_tokens": _int("outputTokens", "output_tokens"),
        "total_tokens": _int("totalTokens", "total_tokens"),
        "duration_ms": max(int(duration_ms), 0),
    }


#: Set once the container discovers its cgroup limits are unreadable. See
#: :func:`_runtime_compute_quantity` — under AgentCore this is a permanent
#: property of the environment, so it is reported once rather than every turn.
_compute_unmeasurable_logged = False


def _count_metric(name: str, dimensions: dict[str, str]) -> None:
    """Publish one count to ``MediaLake/Agents``; best effort."""
    try:
        boto3.client("cloudwatch", region_name=REGION).put_metric_data(
            Namespace=METRIC_NAMESPACE,
            MetricData=[
                {
                    "MetricName": name,
                    "Dimensions": [{"Name": k, "Value": v} for k, v in dimensions.items()],
                    "Value": 1,
                    "Unit": "Count",
                }
            ],
        )
    except Exception:  # noqa: BLE001 — a metric never breaks a turn
        logger.warning("metric %s not published", name)


def _run_store_offload(context: dict[str, Any]):
    """Write a large event payload under the run's own prefix."""
    bucket = os.environ.get("RUN_STORE_BUCKET", "")
    tenant_id = context.get("tenantId") or ""
    if not bucket or not tenant_id:
        return None

    counter = {"n": 0}

    def _offload(body: bytes) -> str:
        if os.environ.get("RECORD_RUN_CONTENT", "true").lower() != "true":
            # Not recorded. The event keeps its digest and no body.
            return ""
        counter["n"] += 1
        key = f"agent-runs/{tenant_id}/{context['runId']}/events/{counter['n']}.json"
        _get_s3().put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json")
        return key

    return _offload


async def _invoke_agui_native(payload: dict[str, Any], context=None):
    """One chat turn on the run contract (C2).

    The browser's RunAgentInput names the Fabric run (``runId``) and carries
    the user's token in ``forwardedProps.userAccessToken``. The token is taken
    out and registered before anything else; the run's context comes from
    Media Lake; ag-ui-strands drives the agent; every streamed event passes the
    C3 profile and is recorded through C2. Errors become a RUN_ERROR frame and
    a failed terminal batch, never a raised exception: the stream has started.
    """

    def _error(code: str, message: str) -> dict[str, Any]:
        return RunErrorEvent(type=EventType.RUN_ERROR, code=code, message=message).model_dump(
            mode="json", by_alias=True, exclude_none=True
        )

    redactor = fabric_run.new_redactor(count=_count_metric)
    try:
        input_data = RunAgentInput.model_validate(payload)
    except Exception:  # noqa: BLE001
        logger.error("Payload is not a valid RunAgentInput")
        yield _error("VALIDATION_ERROR", "The request could not be read.")
        return

    _log_capture.bind_run_keys(run_id=input_data.run_id, trace_id=None, tenant_id=None)
    token, forwarded = take_forwarded_token(input_data.forwarded_props or {}, redactor=redactor)
    c2 = C2Client(fabric_run.SigV4Transport(), input_data.run_id, redactor=redactor)
    try:
        run_context = c2.fetch_context(token or "")
    except C2Error as exc:
        logger.error(
            "Context fetch refused", extra=safe_fields(runId=input_data.run_id, code=exc.code)
        )
        yield _error(exc.code, "This conversation could not be started. Please try again.")
        return
    c2._offload = _run_store_offload(run_context)
    _log_capture.bind_run_keys(
        run_id=str(run_context.get("runId") or c2.run_id),
        trace_id=run_context.get("traceId"),
        tenant_id=run_context.get("tenantId"),
    )

    model = run_context.get("model") or {}
    try:
        model_id = enforce_pinned_model(model, model.get("providerModelId") or "")
    except ModelNotPinned:
        c2.flush(terminal={"status": "failed", "reason": "model-unavailable"})
        yield _error("MODEL_NOT_ALLOWED", "The assistant's model is not available.")
        return

    turn = _build_turn_context(payload, context, prompt="")
    turn.user_jwt = token or turn.user_jwt
    import skills_runtime

    run_skills = skills_runtime.context_skills(run_context)
    recorder = fabric_run.AgUiRecorder(
        c2, model_profile_id=model.get("modelProfileId"), skills=run_skills
    )
    import turn_history

    # The page context rides on the user's question and settled turns lose their
    # thinking, so a replayed thinking block always meets the prefix it was
    # signed under (turn_history). The adapter builds its own agent, so the
    # plugin travels with the skills plugin.
    run_plugins = [
        *skills_runtime.plugins_for(run_context),
        *turn_history.plugins_for(_summarize_context(turn.context_payload or {})),
    ]
    reader = skills_runtime.reference_tool(run_context)
    skill_tools = [reader] if reader is not None else []
    started = time.monotonic()
    try:
        recorder.start()
        action_prompt = _action_prompt_from_context(run_context)
        artifact = {
            "model_id": model_id,
            "instructions": fabric_run.system_prompt(run_context, fallback=SYSTEM_PROMPT),
        }

        import tools as tools_module
        from tools import build_gateway_mcp_client
        from usage_collector import UsageCollector

        usage = UsageCollector()
        loader_hooks: list[Any] = []
        mcp_client = build_gateway_mcp_client(turn.user_jwt, run_id=input_data.run_id)

        async def _shown(agent, tool_names):
            async for ev in _drive_agui(
                agent,
                tool_names,
                input_data,
                turn,
                CustomEvent,
                build_agui_agent,
                usage=usage,
                plugins=run_plugins,
                hooks=loader_hooks,
            ):
                shown = recorder.observe(ev)
                if shown is not None:
                    yield shown
                # The media.generated parts a tool result produced.
                for extra in recorder.drain():
                    yield extra
                if c2.cancelled:
                    return

        async def _stream(agent, tool_names):
            # Gap 5: a heartbeat every 25 s of silence (a long tool call), never
            # recorded on the run: it wraps the recorder, not the other way round.
            from heartbeat import keepalive

            async for ev in keepalive(_shown(agent, tool_names)):
                yield ev

        if mcp_client is None:
            if os.environ.get("GATEWAY_MCP_URL"):
                logger.error(
                    "%s: serving this turn without backend tools",
                    tools_module.TOOLS_UNAVAILABLE_MARKER,
                )
            agent = _build_agent(
                artifact,
                None,
                turn.tenant_id,
                tools=skill_tools,
                action_prompt=action_prompt,
            )
            async for ev in _stream(agent, []):
                yield ev
        else:
            with mcp_client:
                tools_module.set_gateway_client(mcp_client)
                gateway_tools = tools_module.list_all_gateway_tools(mcp_client)
                allowed = set((run_context.get("tools") or {}).get("allowedGatewayToolNames") or [])
                if allowed:
                    # The pinned ceiling (C2 tools); authorization stays the gateway's.
                    gateway_tools = [
                        t for t in gateway_tools if getattr(t, "tool_name", "") in allowed
                    ]
                # A skill's specialised tools are offered once the skill is opened
                # (deferred_tools); the ceiling above is unchanged.
                import deferred_tools  # noqa: PLC0415

                history = getattr(input_data, "messages", None)
                offered_tools, deferred, by_skill = deferred_tools.split_tools(
                    gateway_tools,
                    run_skills,
                    deferred_tools.tool_names_in_messages(history),
                    deferred_tools.skills_opened_in_messages(history),
                )
                if deferred:
                    loader_hooks.append(deferred_tools.DeferredToolLoader(deferred, by_skill))
                logger.info(
                    "Tools offered",
                    extra=safe_fields(offered=len(offered_tools), deferred=len(deferred)),
                )
                # use_prompt / run_prompt are local tools over the turn's gateway client;
                # they exist only while that client is open.
                from prompt_tools import prompt_tools

                agent = _build_agent(
                    artifact,
                    None,
                    turn.tenant_id,
                    tools=[*offered_tools, *skill_tools, *prompt_tools()],
                    action_prompt=action_prompt,
                )
                # Every allowed name, deferred ones included, so approval gating and the
                # run record cover a tool the loader registers mid-turn.
                async for ev in _stream(
                    agent, [getattr(t, "tool_name", "") for t in gateway_tools]
                ):
                    yield ev

        turn_usage = usage.usage(int((time.monotonic() - started) * 1000))
        recorder.usage(
            model_id,
            turn_usage.get("input_tokens", 0),
            turn_usage.get("output_tokens", 0),
            cache_read_tokens=turn_usage.get("cache_read_tokens", 0),
            cache_write_tokens=turn_usage.get("cache_write_tokens", 0),
        )
        logger.info("Turn usage", extra=safe_fields(**turn_usage))
        recorder.finish()
    except Exception as exc:  # noqa: BLE001
        logger.exception("Turn failed", extra=safe_fields(runId=input_data.run_id))
        try:
            recorder.finish(failed_reason=type(exc).__name__)
        except Exception:  # noqa: BLE001 — the run expiry closes it
            logger.exception("Terminal batch not accepted")
        yield _error("AGENT_ERROR", "The assistant hit an error. Please try again.")


def _handle_workflow_task(payload: dict[str, Any], session_id: str) -> dict[str, Any]:  # noqa: ARG001
    """One task, child or external run on the run contract (C8).

    The invoke payload is ``{ runId }`` only. The machine token opens the
    run's context, whose history carries the task; the agent runs once, and
    its answer, usage and terminal status are recorded through C2. The agents
    service answers the pipeline step from the terminal batch.
    """
    run_id = payload.get("runId") or ""
    if not run_id:
        return {"type": "error", "error_code": "INVALID_TASK", "message": "No runId"}
    _log_capture.bind_run_keys(run_id=run_id, trace_id=None, tenant_id=None)
    redactor = fabric_run.new_redactor(count=_count_metric)
    c2 = C2Client(fabric_run.SigV4Transport(), run_id, redactor=redactor)
    try:
        token = _MACHINE_TOKENS.token()
        redactor.register(token)
        run_context = c2.fetch_context(token)
    except Exception as exc:  # noqa: BLE001 — the expiry job ends a run that never starts
        logger.error("Task context fetch failed", extra=safe_fields(runId=run_id, error=type(exc).__name__))
        return {"type": "error", "error_code": "CONTEXT_UNAVAILABLE", "runId": run_id}
    c2._offload = _run_store_offload(run_context)
    _log_capture.bind_run_keys(
        run_id=str(run_context.get("runId") or c2.run_id),
        trace_id=run_context.get("traceId"),
        tenant_id=run_context.get("tenantId"),
    )

    model = run_context.get("model") or {}
    status, reason = "completed", None
    try:
        model_id = enforce_pinned_model(model, model.get("providerModelId") or "")
        c2.add_event("RunStarted")
        import skills_runtime

        reader = skills_runtime.reference_tool(run_context)
        agent = _build_agent(
            {
                "model_id": model_id,
                "instructions": fabric_run.system_prompt(run_context, fallback=SYSTEM_PROMPT),
            },
            tools=[reader] if reader is not None else None,
            plugins=skills_runtime.plugins_for(run_context),
        )
        prompt = fabric_run.history_text(run_context) or "Complete the task."
        started = time.monotonic()
        result = agent(prompt)
        used = _extract_usage(result, int((time.monotonic() - started) * 1000))
        text = str(getattr(result, "message", result) or "")
        c2.add_message(
            "assistant",
            [part("text", {"text": text, "format": "markdown"}, part_id=f"{run_id}-answer")],
            model_profile_id=model.get("modelProfileId"),
        )
        c2.add_event("MessageCompleted", {"parts": 1})
        if used.get("input_tokens") or used.get("output_tokens"):
            c2.add_usage(model_id, used.get("input_tokens", 0), used.get("output_tokens", 0))
    except ModelNotPinned:
        status, reason = "failed", "model-unavailable"
    except Exception as exc:  # noqa: BLE001
        logger.exception("Task run failed", extra=safe_fields(runId=run_id))
        status, reason = "failed", type(exc).__name__
    try:
        c2.flush(terminal={"status": status, "reason": reason})
    except Exception:  # noqa: BLE001
        logger.exception("Terminal batch not accepted", extra=safe_fields(runId=run_id))
    return {"type": "task_completed", "runId": run_id, "status": status}


@app.entrypoint
async def invoke(payload: dict[str, Any], context=None):
    """AgentCore Runtime entrypoint — emits the **AG-UI** event protocol.

    An async generator because ``ag-ui-strands`` yields asynchronously. The workflow
    branch is sync and is iterated normally from here.

    The workflow (async pipeline task) path is not a chat stream, so it is handled
    directly and returns a single status dict.
    """
    # Workflow (async pipeline task) path — non-streaming, run-once task.
    if RUNTIME_CLASS == "workflow" or payload.get("runtime_class") == "workflow":
        session_id = ""
        if context and hasattr(context, "session_id"):
            session_id = context.session_id or ""
        session_id = session_id or payload.get("runtimeSessionId") or ""
        yield _handle_workflow_task(payload, session_id)
        return

    async for ev in _invoke_agui_native(payload, context):
        yield ev


async def _drive_agui(
    agent,
    tool_names,
    input_data,
    turn,
    custom_event_cls,
    build_agui_agent,
    usage=None,
    plugins=None,
    hooks=None,
):
    """Yield serialized AG-UI events for one run.

    ``usage`` is the turn's :class:`~usage_collector.UsageCollector`, forwarded as
    a hook provider so it is attached to the agent the library builds rather than
    the template passed in here — the distinction the cost path got wrong.
    """
    from agui_runtime import allowed_client_tools
    from prompt_tools import PROMPT_TOOL_NAMES
    from skills_runtime import LOCAL_TOOL_NAMES

    # Client tools are an allow-list (agui_runtime.FRONTEND_TOOL_NAMES): anything else a
    # request names is dropped before the adapter turns it into a callable tool.
    offered = list(getattr(input_data, "tools", None) or [])
    kept = allowed_client_tools(offered)
    if len(kept) != len(offered):
        logger.warning(
            "Dropped client tools outside the allow-list",
            extra=safe_fields(dropped=len(offered) - len(kept)),
        )
        input_data = input_data.model_copy(update={"tools": kept})

    agui = build_agui_agent(
        agent,
        tool_names=list(tool_names) + ["propose_ui_action", *sorted(LOCAL_TOOL_NAMES | PROMPT_TOOL_NAMES)],
        custom_event_cls=custom_event_cls,
        session_manager_provider=lambda _input: turn.session_manager,
        hooks=[h for h in (usage, *(hooks or [])) if h is not None] or None,
        plugins=plugins,
    )
    # A browser-run call left unanswered (run failed, tab closed) would make the adapter
    # refuse this new turn with PENDING_INTERRUPTS and strand the conversation. Answer
    # each as cancelled in a run of its own first; its output is not shown or recorded,
    # since the user's new message is what this turn is about.
    from agui_runtime import DANGLING_FRONTEND_CALL_RESULT, dangling_frontend_calls

    dangling = dangling_frontend_calls(getattr(input_data, "messages", None))
    if dangling:
        from ag_ui.core import ToolMessage  # noqa: PLC0415

        msgs = list(input_data.messages)
        closing = input_data.model_copy(
            update={
                "run_id": f"{input_data.run_id}-close",
                "messages": msgs[:-1]
                + [
                    ToolMessage(
                        id=f"close-{call_id}",
                        role="tool",
                        tool_call_id=call_id,
                        content=DANGLING_FRONTEND_CALL_RESULT,
                        error="cancelled",
                    )
                    for call_id in dangling
                ],
            }
        )
        logger.warning(
            "Closing unanswered browser tool calls before a new turn",
            extra=safe_fields(count=len(dangling)),
        )
        try:
            async for _ in agui.run(closing):
                pass
        except Exception:  # noqa: BLE001 — the new turn still runs; it reports its own errors
            logger.exception("Closing unanswered browser tool calls failed")

    async for event in agui.run(input_data):
        yield event.model_dump(mode="json", by_alias=True, exclude_none=True)


@dataclass
class TurnContext:
    """Everything a turn needs before any event is emitted.

    Extracted from the turn generator so the AG-UI-native run path can share it.
    Identity, session and Memory wiring are pure setup (they emit nothing), and
    keeping one copy means the two paths cannot drift on who the Memory actor is
    or which invocation record gets finalized — the exact drift that once
    stranded conversation history under an "anonymous" actor.
    """

    context_payload: dict | None
    session_id: str
    interactive_invocation_id: str
    tenant_id: str
    user_id: str
    user_jwt: str
    actor_id: str
    session_manager: Any


def _build_turn_context(payload: dict[str, Any], context=None, prompt: str = "") -> TurnContext:
    """Resolve identity, session and Memory wiring for a turn. Emits nothing."""
    context_payload = _extract_context_payload(payload)

    # Get session_id from the runtime context (preferred) or payload fallback
    session_id = ""
    if context and hasattr(context, "session_id"):
        session_id = context.session_id or ""
    if not session_id:
        session_id = payload.get("session_id") or payload.get("sessionId") or ""

    # The invocation record this turn belongs to, minted by POST /agents/{id}/invoke
    # before the browser began streaming. Threaded through the payload because
    # AgentCore hands the container no other channel for it, and without it the
    # run cannot be closed out — the record would stay in_progress for good. The
    # workflow/task path has always received it this way; the interactive path did
    # not, which is why interactive runs were never finalized.
    interactive_invocation_id = payload.get("invocationId") or payload.get("invocation_id") or ""

    # Build actor_id for memory scoping
    # Priority: 1) JWT sub from Authorization header, 2) contextPayload, 3) payload, 4) "anonymous"
    tenant_id = (
        context_payload.get("tenantId")
        or context_payload.get("tenant_id")
        or payload.get("tenant_id")
        or payload.get("tenantId")
        or "default"
    )

    # Extract user_id from JWT token (most reliable — same source as the API Gateway authorizer).
    # Also capture the raw token: it is forwarded to the AgentCore Gateway MCP
    # endpoint as the Bearer credential so the Gateway validates it and the
    # interceptor derives tenant/user identity from its claims.
    user_id = ""
    # The raw access token: primary source is the context payload (the frontend
    # puts it there because AgentCore Runtime consumes the Authorization header
    # for its own inbound auth and does not forward it to the container). Header
    # is a fallback for callers that do get forwarded headers.
    user_jwt = (
        context_payload.get("userAccessToken")
        or context_payload.get("user_access_token")
        or payload.get("userAccessToken")
        or ""
    )
    if context and hasattr(context, "request_headers"):
        auth_header = ""
        headers = context.request_headers
        if isinstance(headers, dict):
            auth_header = headers.get("Authorization") or headers.get("authorization") or ""
        if auth_header.startswith("Bearer "):
            try:
                import base64
                import json as _json

                token = auth_header[7:]
                user_jwt = token
                # Decode JWT payload without verification (runtime already authenticated)
                parts = token.split(".")
                if len(parts) >= 2:
                    # Add padding
                    payload_b64 = parts[1] + "=" * (4 - len(parts[1]) % 4)
                    jwt_payload = _json.loads(base64.urlsafe_b64decode(payload_b64))
                    user_id = jwt_payload.get("sub", "")
                    # Also get tenant from JWT if not in context
                    if not tenant_id or tenant_id == "default":
                        jwt_tenant = jwt_payload.get("custom:tenant_id", "")
                        if jwt_tenant:
                            tenant_id = jwt_tenant
            except Exception as jwt_err:
                logger.warning(f"JWT decode failed: {jwt_err}")

    # Decode the user id from the context-payload token too. AgentCore consumes
    # the Authorization header for inbound auth and does NOT forward it to the
    # container, so on the AG-UI path the header branch above never runs — the
    # token arrives only in forwardedProps.userAccessToken. Decode it here so the
    # Memory actor is the real user (matching what /history queries) rather than
    # falling through to "anonymous", which stranded conversation history.
    if not user_id and user_jwt:
        try:
            import base64 as _b64
            import json as _json2

            parts = user_jwt.split(".")
            if len(parts) >= 2:
                payload_b64 = parts[1] + "=" * (4 - len(parts[1]) % 4)
                jwt_payload = _json2.loads(_b64.urlsafe_b64decode(payload_b64))
                user_id = jwt_payload.get("sub", "") or user_id
                if not tenant_id or tenant_id == "default":
                    jwt_tenant = jwt_payload.get("custom:tenant_id", "")
                    if jwt_tenant:
                        tenant_id = jwt_tenant
        except Exception as jwt_err:  # noqa: BLE001
            logger.warning(f"Context-payload JWT decode failed: {jwt_err}")

    # Fallback to context payload / payload fields
    if not user_id:
        user_id = (
            context_payload.get("userId")
            or context_payload.get("user_id")
            or payload.get("user_id")
            or payload.get("userId")
            or "anonymous"
        )

    actor_id = f"tenant/{tenant_id}/user/{user_id}"

    logger.info(
        "Invoking interface agent",
        extra={
            "model_id": MODEL_ID,
            "prompt_chars": len(prompt or ""),
            "has_context": bool(context_payload),
            "session_id": session_id[:20] if session_id else "",
            "actor_id": actor_id[:40],
        },
    )
    logger.info(
        "Identity resolved",
        extra={"has_user_jwt": bool(user_jwt), "tenant_id": tenant_id},
    )

    # Build AgentCore Memory session manager (handles read + write automatically)
    session_manager = None
    if MEMORY_ID and session_id:
        logger.info(
            f"Initializing memory: memory_id={MEMORY_ID}, session_id={session_id[:30]}, actor_id={actor_id[:40]}"
        )
        try:
            memory_config = AgentCoreMemoryConfig(
                memory_id=MEMORY_ID,
                session_id=session_id,
                actor_id=actor_id,
            )
            session_manager = AgentCoreMemorySessionManager(memory_config, region_name=REGION)
            logger.info("Memory session manager initialized successfully")
        except Exception as mem_err:
            logger.error(f"Memory session manager init FAILED: {type(mem_err).__name__}: {mem_err}")
    else:
        logger.warning(
            f"Memory skipped: MEMORY_ID={bool(MEMORY_ID)}, session_id={bool(session_id)}"
        )
    return TurnContext(
        context_payload=context_payload,
        session_id=session_id,
        interactive_invocation_id=interactive_invocation_id,
        tenant_id=tenant_id,
        user_id=user_id,
        user_jwt=user_jwt,
        actor_id=actor_id,
        session_manager=session_manager,
    )


def _handle_background_removal(
    asset_id: str,
    context_payload: dict,  # noqa: ARG001 — positional, callers and tests pass it (as 1.0.0)
    tenant_id: str,
    representation_selector: str | None = None,
):
    """Process background removal on a chosen representation via the Models Service.

    1. Enumerates the asset's representations (tenant-scoped Assets API)
    2. Selects one — the caller's ``representation_selector`` when given,
       otherwise the historical default (``source_original``)
    3. Fetches that representation's bytes and calls the background-removal alias
    4. Returns the result as a response_action with the presigned image URL

    Args:
        representation_selector: a representation id, purpose, or format the user
            named. When it matches nothing on this asset, the run stops and lists
            what the asset actually has — editing a different representation than
            the one asked for would silently produce the wrong output.
    """
    yield {
        "type": "tool_step",
        "tool_use_id": f"bg_remove_{int(time.time())}",
        "tool_id": "remove_background",
        "label": "Processing background removal...",
        "phase": "started",
    }

    # Enumerate first so a named representation can be honoured and, on failure,
    # the real alternatives can be reported. Enumeration is best-effort: when it
    # yields nothing (no API_ENDPOINT, transient fault) and no specific rep was
    # asked for, the default fetch path below still runs — an enhancement must
    # not become a new way for the flow to fail.
    candidates = _list_asset_representations(asset_id, tenant_id)
    chosen = _select_representation(candidates, representation_selector)

    if representation_selector and not chosen:
        available = (
            "\n".join(f"- {c['label']}" for c in candidates)
            if candidates
            else "_none with fetchable bytes_"
        )
        yield {
            "type": "tool_step",
            "tool_use_id": f"bg_remove_{int(time.time())}",
            "tool_id": "remove_background",
            "label": f"No representation matching '{representation_selector}'",
            "phase": "failed",
        }
        yield {
            "type": "delta",
            "text": (
                f"\n\n❌ I couldn't find a representation matching "
                f"`{representation_selector}` on asset `{asset_id}`, so I stopped "
                f"rather than edit a different one.\n\nAvailable representations:\n"
                f"{available}\n\nTell me which one to use "
                f"(by purpose, format, or id) and I'll run it."
            ),
        }
        yield {
            "type": "completion",
            "turn_id": f"turn_{int(time.time() * 1000)}",
            "model_id": "stability.stable-image-remove-background-v1:0",
            "usage": {},
        }
        return

    target_label = chosen["label"] if chosen else "its default representation"
    yield {
        "type": "delta",
        "text": (
            f"I'm removing the background from asset `{asset_id}` "
            f"using {target_label}. Processing..."
        ),
    }

    try:
        # Get the image bytes via the tenant-scoped internal Assets API.
        # A FAILED FETCH raises — it is an access/config fault and must not
        # fall through to the small-file branch below (an S3 AccessDenied was
        # once reported to the user as "your file is too small").
        try:
            image_bytes = _fetch_asset_image(
                asset_id, tenant_id, uri=chosen["uri"] if chosen else None
            )
        except AssetSourceUnavailableError as fetch_err:
            yield {
                "type": "tool_step",
                "tool_use_id": f"bg_remove_{int(time.time())}",
                "tool_id": "remove_background",
                "label": "Could not fetch the source file",
                "phase": "failed",
            }
            yield {
                "type": "delta",
                "text": f"\n\n❌ I couldn't fetch this asset's source file. {fetch_err.user_reason}",
            }
            yield {
                "type": "completion",
                "turn_id": f"turn_{int(time.time() * 1000)}",
                "model_id": "stability.stable-image-remove-background-v1:0",
                "usage": {},
            }
            return

        if len(image_bytes) < 100:
            # The bytes WERE fetched and really are tiny (a test file).
            # This branch is now only reachable with the source in hand.
            #
            # The message names WHICH representation was too small and lists the
            # others: an asset whose source_original is a placeholder stub is the
            # common case, and a bare "too small" left the user with no next move
            # even when a full-size proxy sat right beside it.
            others = [c for c in candidates if not chosen or c["uri"] != chosen["uri"]]
            if others:
                alternatives = (
                    "\n\nOther representations on this asset:\n"
                    + "\n".join(f"- {c['label']}" for c in others)
                    + "\n\nAsk me to use one of these (for example "
                    '"remove the background using the original representation") '
                    "and I'll send that one instead."
                )
            else:
                alternatives = ""
            yield {
                "type": "delta",
                "text": (
                    f"\n\n⚠️ The representation I read ({target_label}) is only "
                    f"{len(image_bytes)} bytes — too small to be a real image, so "
                    f"the background-removal model would have nothing to work on."
                    f"{alternatives}\n\n"
                ),
            }
            yield {
                "type": "tool_step",
                "tool_use_id": f"bg_remove_{int(time.time())}",
                "tool_id": "remove_background",
                "label": "Selected representation is too small to process",
                "phase": "completed",
            }

            # Still show the save option
            yield {
                "type": "response_action",
                "action_id": f"save_bg_remove_{int(time.time())}",
                "action_type": "save_media_result",
                "payload": {
                    "assetId": asset_id,
                    "operation": "background_removal",
                    "saveAs": "derived_asset",
                    "status": "unavailable",
                    "representationId": chosen["representation_id"] if chosen else None,
                    "availableRepresentations": [c["representation_id"] for c in candidates],
                    "reason": "Selected representation too small for background removal model",
                },
                "summary": f"Background removal for asset {asset_id} (selected representation too small)",
            }
            yield {
                "type": "completion",
                "turn_id": f"turn_{int(time.time() * 1000)}",
                "model_id": "stability.stable-image-remove-background-v1:0",
                "usage": {},
            }
            return

        # Call Stability AI background removal
        yield {
            "type": "tool_step",
            "tool_use_id": f"bg_remove_{int(time.time())}",
            "tool_id": "remove_background",
            "label": "Calling Models Service...",
            "phase": "in_progress",
        }

        result_bytes = _call_background_removal(image_bytes, tenant_id)
        if result_bytes:
            # Upload the result to the derived bucket and generate a presigned URL
            # so the frontend can display it inline in the chat
            result_url = _upload_and_sign_result(result_bytes, asset_id, tenant_id)

            yield {
                "type": "tool_step",
                "tool_use_id": f"bg_remove_{int(time.time())}",
                "tool_id": "remove_background",
                "label": "Background removed successfully",
                "phase": "completed",
            }

            yield {
                "type": "delta",
                "text": "\n\n✅ **Background removed successfully!**\n\nHere's the result:\n\n",
            }

            # Send the image URL as a special delta so the frontend renders it inline
            if result_url:
                yield {
                    "type": "delta",
                    "text": f"![Background Removed]({result_url})\n\n",
                }

            # Send the save action with metadata
            yield {
                "type": "response_action",
                "action_id": f"save_bg_remove_{int(time.time())}",
                "action_type": "save_media_result",
                "payload": {
                    "assetId": asset_id,
                    "operation": "background_removal",
                    "saveAs": "derived_asset",
                    # Which representation was edited — the save target needs the
                    # provenance, and a derived asset whose parent rep is unknown
                    # cannot be traced back to what produced it.
                    "sourceRepresentationId": (chosen["representation_id"] if chosen else None),
                    "resultSizeBytes": len(result_bytes),
                    "format": "png",
                    "resultUrl": result_url,
                },
                "summary": f"Save background-removed image as new derived asset from {asset_id}",
            }

            yield {
                "type": "delta",
                "text": f"\nThe processed image ({len(result_bytes):,} bytes, PNG with transparent background) is ready.\n\n**How would you like to save it?**\n- As a **new version** (representation) of this asset\n- As a **new derived asset** linked to the original\n\nClick 'Apply' on the action card above, or tell me your preference.",
            }
        else:
            yield {
                "type": "tool_step",
                "tool_use_id": f"bg_remove_{int(time.time())}",
                "tool_id": "remove_background",
                "label": "Model returned an unexpected response",
                "phase": "failed",
            }
            yield {
                "type": "delta",
                "text": (
                    "\n\n❌ Background removal did not return a result: the model "
                    "responded, but not with an image. This looks like a service "
                    "or model-configuration issue — it is not a statement about "
                    "your image."
                ),
            }

    except ModelsServiceError as svc_err:
        yield {
            "type": "tool_step",
            "tool_use_id": f"bg_remove_{int(time.time())}",
            "tool_id": "remove_background",
            "label": "Models Service call failed",
            "phase": "failed",
        }
        yield {
            "type": "delta",
            "text": f"\n\n❌ Background removal failed before the model ran. {svc_err.user_reason}",
        }

    except Exception:
        # Full details go to the server-side log only — exception text can
        # leak bucket names, internal endpoints, and request identifiers.
        logger.exception("Background removal failed")
        yield {
            "type": "tool_step",
            "tool_use_id": f"bg_remove_{int(time.time())}",
            "tool_id": "remove_background",
            "label": "Background removal failed",
            "phase": "failed",
        }
        yield {
            "type": "delta",
            "text": "\n\n❌ Background removal encountered an error. Please try again or contact support if the issue persists.",
        }

    yield {
        "type": "completion",
        "turn_id": f"turn_{int(time.time() * 1000)}",
        "model_id": "stability.stable-image-remove-background-v1:0",
        "usage": {},
    }


class AssetSourceUnavailableError(Exception):
    """The asset's source bytes could not be FETCHED.

    Distinct from "the source is unusably small": a failed fetch is an
    access/config/platform fault and must never be described to the user as a
    property of their image. ``user_reason`` is safe to surface verbatim
    (no bucket names, endpoints, or request ids).
    """

    def __init__(self, user_reason: str):
        super().__init__(user_reason)
        self.user_reason = user_reason


class ModelsServiceError(Exception):
    """The Models Service call failed BEFORE any model saw the image.

    Carries an honest, user-safe reason: an HTTP 403 from the service is an
    authorization/configuration fault and must not be reported as "format
    incompatibility or the image being too small".
    """

    def __init__(self, user_reason: str):
        super().__init__(user_reason)
        self.user_reason = user_reason


def _fetch_asset_image(asset_id: str, tenant_id: str = "default", uri: str | None = None) -> bytes:
    """Fetch image bytes for an asset, or for one specific representation.

    The S3 URI is ALWAYS resolved through the internal Assets API
    (``_resolve_asset_uri`` / ``_list_asset_representations``), which authorizes
    the read against ``tenant_id``. We deliberately do NOT accept a
    client-supplied ``storageUri`` from the context payload: that payload is
    attacker-controllable, so trusting it would let a caller fetch
    ``s3://<any-bucket>/tenant/<other-tenant>/...`` bytes with this runtime's S3
    permissions, bypassing tenant isolation.

    ``uri`` is for a representation already chosen from this asset's own
    server-resolved candidate list — it must never be threaded through from
    client input, or it reopens exactly the hole described above.

    Raises :class:`AssetSourceUnavailableError` when the bytes cannot be
    fetched. It NEVER returns None/empty for a fetch fault: an S3 AccessDenied
    once fell through to the caller's "too small" check and was reported to the
    user as "your file is too small" — the message must describe the fault
    class it actually saw.
    """
    if uri:
        asset_uri: str | None = uri
    else:
        try:
            # Resolve via the internal Assets API — tenant-scoped, never client input.
            asset_uri = _resolve_asset_uri(asset_id, tenant_id)
        except Exception as exc:
            logger.exception(f"Resolving storage URI for asset {asset_id} failed: {exc}")
            raise AssetSourceUnavailableError(
                "I couldn't look up this asset's storage location (an internal call "
                "failed — this is a platform issue, not a problem with your file)."
            ) from exc

    if not asset_uri:
        logger.warning(f"Could not resolve storage URI for asset {asset_id}")
        raise AssetSourceUnavailableError(
            "I couldn't resolve this asset's storage location. The asset may not "
            "have a registered source file."
        )

    if not asset_uri.startswith("s3://"):
        logger.warning(f"Non-S3 URI not supported: {asset_uri}")
        raise AssetSourceUnavailableError(
            "This asset's source is not stored in S3, which this operation requires."
        )

    # Parse s3://bucket/key
    uri_without_scheme = asset_uri[5:]
    bucket = uri_without_scheme.split("/")[0]
    key = "/".join(uri_without_scheme.split("/")[1:])

    logger.info(f"Fetching image from resolved URI: s3://{bucket}/{key}")
    try:
        s3 = _get_s3()
        response = s3.get_object(Bucket=bucket, Key=key)
        return response["Body"].read()
    except Exception as exc:
        error_code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        logger.exception(f"Failed to fetch asset image for {asset_id}: {exc}")
        if error_code in ("AccessDenied", "403"):
            raise AssetSourceUnavailableError(
                "I don't have permission to read this asset's source file from "
                "storage (S3 access denied). This is an access-configuration "
                "issue on the connector bucket — not a problem with the file "
                "itself. An administrator needs to grant the agent runtime read "
                "access to the bucket."
            ) from exc
        raise AssetSourceUnavailableError(
            "Fetching this asset's source file from storage failed. This is a "
            "storage/configuration issue, not a problem with the file itself."
        ) from exc


def _fetch_asset_tree(asset_id: str, tenant_id: str = "default") -> dict | None:  # noqa: ARG001
    """The asset tree, through the gateway's ``get_asset`` tool.

    The call is bound to the run and authorized like the model's own tool
    calls; the tenant comes from the run, so ``tenant_id`` is not sent.
    Returns the ``data`` block (camelCase wire format) or None when the asset
    could not be read.
    """
    from tools import GatewayToolError, call_gateway_tool

    try:
        answer = call_gateway_tool("get_asset", {"asset_id": asset_id})
    except GatewayToolError as exc:
        logger.warning("get_asset through the gateway failed: %s", exc)
        return None
    return (answer.get("data") if isinstance(answer, dict) else None) or None


def _list_asset_representations(asset_id: str, tenant_id: str = "default") -> list[dict]:
    """Enumerate an asset's representations that have fetchable bytes.

    Returns ONE candidate per representation:

        {representation_id, purposes, format, width, height, uri, label}

    Only Locations with ``storageStatus == "available"`` are considered — a
    candidate the caller cannot read is not a choice, and offering one as an
    alternative would send the user after bytes that are not there. The first
    available Location wins, because selection is by REPRESENTATION: a
    multi-tier rep (an image proxy ladder stores 400.webp and 800.webp under one
    representation) would otherwise appear several times in the alternatives
    list under one identical label, which reads as duplicate options that cannot
    be told apart.

    Enumerating the tree (rather than calling ``POST /assets/{id}/resolve``) is
    deliberate: resolve answers "give me THE rep for this purpose" and, by the
    source_original invariant, refuses to serve source bytes for a delivery
    purpose. Editing needs the opposite shape — the full candidate list, so a
    specific rep can be named and the rejected ones can be reported back to the
    user as alternatives.
    """
    asset_data = _fetch_asset_tree(asset_id, tenant_id)
    if not asset_data:
        return []

    candidates: list[dict] = []
    seen_representations: set[str] = set()
    for rep in asset_data.get("representations", []) or []:
        rep_id = rep.get("representationId") or rep.get("representation_id") or ""
        if rep_id in seen_representations:
            continue
        purposes = [str(p) for p in (rep.get("purposes") or [])]
        technical = rep.get("technical") or {}
        chosen: dict | None = None
        for component in rep.get("components", []) or []:
            # Component format is more specific than the representation's when both
            # are present (a rep can carry several component kinds).
            fmt = component.get("format") or technical.get("format") or ""
            for location in component.get("locations", []) or []:
                uri = location.get("uri") or ""
                status = location.get("storageStatus") or location.get("storage_status")
                if not uri or status != "available":
                    continue
                chosen = {
                    "representation_id": rep_id,
                    "purposes": purposes,
                    "format": str(fmt),
                    "width": technical.get("width"),
                    "height": technical.get("height"),
                    "uri": uri,
                    "label": _describe_representation(rep_id, purposes, str(fmt), technical),
                }
                break
            if chosen:
                break
        if chosen:
            candidates.append(chosen)
            seen_representations.add(rep_id)
    return candidates


def _describe_representation(rep_id: str, purposes: list[str], fmt: str, technical: dict) -> str:
    """A short human label for one representation, for chat and error messages."""
    parts: list[str] = []
    if purposes:
        parts.append("/".join(purposes))
    if fmt:
        parts.append(fmt.upper())
    width, height = technical.get("width"), technical.get("height")
    if width and height:
        parts.append(f"{width}×{height}")
    descriptor = ", ".join(parts) if parts else "unclassified"
    return f"{descriptor} (`{rep_id}`)" if rep_id else descriptor


#: Words a user is likely to type for a representation, mapped to the purpose
#: vocabulary in ``backend/src/assets/domain/purposes.py``. Only aliases are
#: mapped — an exact purpose or representation id is matched directly, so a
#: purpose this table has never heard of still works.
_REPRESENTATION_ALIASES: dict[str, str] = {
    "source": "source_original",
    "source original": "source_original",
    "source file": "source_original",
    "original file": "source_original",
    "high res": "original",
    "hi res": "original",
    "highres": "original",
    "full res": "original",
    "full resolution": "original",
    "viewing proxy": "viewing_proxy",
    "preview": "viewing_proxy",
}

#: Phrasings that introduce a representation, e.g. "use the proxy representation",
#: "from the master rep", "using representation rep-123".
_REPRESENTATION_REQUEST_PATTERNS = (
    r"(?:use|using|from|with|on|of)\s+(?:the\s+)?"
    r"(?:representation|rep)\s+[\"'`]?([\w./-]+)[\"'`]?",
    r"(?:use|using|from|with|on|of)\s+(?:the\s+)?"
    r"[\"'`]?([\w ./-]{2,40}?)[\"'`]?\s+(?:representation|rep|version|copy)\b",
    r"\brepresentation\s*[:=]\s*[\"'`]?([\w./-]+)[\"'`]?",
)


def _parse_representation_selector(prompt: str) -> str | None:
    """Extract a representation the user named in the prompt, if any.

    Returns a representation id, a purpose, or a format token — whatever the
    user actually said. Resolution against the asset happens in
    :func:`_select_representation`; this only reports what was asked for, so an
    unmatched request can be answered with "that rep doesn't exist, here's what
    does" rather than silently editing a different one.
    """
    if not prompt:
        return None

    import re

    lowered = prompt.lower()
    for pattern in _REPRESENTATION_REQUEST_PATTERNS:
        match = re.search(pattern, lowered)
        if not match:
            continue
        token = match.group(1).strip()
        # "use the image"/"on the asset" are not representation requests; they are
        # the words people use for the thing itself.
        if token in ("image", "asset", "file", "photo", "picture", "it", "this"):
            continue
        return _REPRESENTATION_ALIASES.get(token, token)
    return None


def _select_representation(candidates: list[dict], selector: str | None) -> dict | None:
    """Pick one representation from *candidates*.

    With a *selector*, matches (in order) representation id, purpose, then
    format — and returns None when nothing matches, so the caller can say so
    instead of falling back to a rep the user did not ask for.

    Without a selector, preserves the historical default: the
    ``source_original`` rep first, then the first available location of any rep.
    """
    if not candidates:
        return None

    if selector:
        needle = _REPRESENTATION_ALIASES.get(selector.strip().lower(), selector.strip()).lower()
        for candidate in candidates:
            if candidate["representation_id"].lower() == needle:
                return candidate
        for candidate in candidates:
            if any(p.lower() == needle for p in candidate["purposes"]):
                return candidate
        for candidate in candidates:
            if candidate["format"].lower().lstrip(".") == needle.lstrip("."):
                return candidate
        return None

    for candidate in candidates:
        if "source_original" in candidate["purposes"]:
            return candidate
    return candidates[0]


def _resolve_asset_uri(asset_id: str, tenant_id: str = "default") -> str | None:
    """Resolve an asset's default (source_original) S3 URI via the Assets API.

    Retained as the no-selector entry point; representation-aware callers use
    :func:`_list_asset_representations` + :func:`_select_representation` so they
    can also report the alternatives.
    """
    chosen = _select_representation(_list_asset_representations(asset_id, tenant_id), None)
    return chosen["uri"] if chosen else None


def _call_background_removal(
    image_bytes: bytes,
    tenant_id: str = "default",  # noqa: ARG001 — the tenant comes from the run
) -> bytes | None:
    """Call background removal via the Models Service.

    Routes through POST /models/invoke with mode=image-process and the
    'background-removal' alias. The Models Service handles:
    - Alias resolution to the correct provider model
    - Token/usage tracking and invocation records
    - Policy enforcement
    - Cost tracking
    """
    import base64

    from tools import GatewayToolError, call_gateway_tool

    try:
        # mode=image-process tells the Models Service to use raw InvokeModel with
        # the provider payload, passed as a JSON string (the invoke handler
        # extracts it raw). The call goes through the gateway's invoke_model
        # tool, bound to the run.
        provider_payload = json.dumps(
            {
                "image": base64.b64encode(image_bytes).decode("utf-8"),
                "output_format": "png",
            }
        )
        try:
            response_data = call_gateway_tool(
                "invoke_model",
                {
                    "model": "background-removal",
                    "mode": "image-process",
                    "stream": False,
                    "input": {"messages": [{"role": "user", "content": provider_payload}]},
                    "metadata": {"source": "interface-agent", "operation": "background_removal"},
                },
            )
        except GatewayToolError as exc:
            # A failed call is an authorization or configuration fault — the
            # model never saw the image, so the message must not diagnose the
            # image.
            logger.error("invoke_model through the gateway failed: %s", exc)
            raise ModelsServiceError(
                "The Models Service call failed before the model processed the "
                "image. This is a service issue, not a problem with your image."
            ) from exc

        # The Models Service returns {data: {output: {raw: {...}}}}
        output = response_data.get("data", {}).get("output", {}).get("raw", {})

        # The Stability model returns the image as base64
        if "image" in output:
            return base64.b64decode(output["image"])
        elif "images" in output and len(output["images"]) > 0:
            return base64.b64decode(output["images"][0])

        logger.warning(f"Models Service returned unexpected output: {list(output.keys())}")
        return None

    except ModelsServiceError:
        raise
    except Exception as exc:
        logger.exception(f"Models Service image-process call failed: {exc}")
        raise ModelsServiceError(
            "Calling the Models Service failed before the model processed the "
            "image. This is a service issue, not a problem with your image."
        ) from exc


def _upload_and_sign_result(image_bytes: bytes, asset_id: str, tenant_id: str) -> str | None:
    """Upload the processed image to the derived bucket and return a presigned URL.

    Stores the result at: agents/results/{tenant_id}/{asset_id}/{timestamp}.png
    Returns a presigned GET URL valid for 1 hour so the frontend can render it inline.
    """
    # Use the infrastructure bucket for agent results (no tenant isolation policy).
    # REQUIRED — injected by the AgentsService runtime definition. There is
    # deliberately no fallback: a hardcoded bucket name would silently point at
    # a single deployment's bucket regardless of prefix/environment/account.
    derived_bucket = os.environ.get("AGENT_RESULTS_BUCKET")
    if not derived_bucket:
        logger.error(
            "AGENT_RESULTS_BUCKET environment variable is not set — "
            "cannot store the processed result. Check the AgentsService runtime configuration."
        )
        return None

    try:
        import uuid

        result_key = f"agents/results/{tenant_id}/{asset_id}/{uuid.uuid4().hex[:12]}.png"

        s3 = _get_s3()
        s3.put_object(
            Bucket=derived_bucket,
            Key=result_key,
            Body=image_bytes,
            ContentType="image/png",
            Metadata={
                "source": "interface-agent",
                "operation": "background_removal",
                "source-asset-id": asset_id,
                "tenant-id": tenant_id,
            },
        )

        # Generate a presigned URL (1 hour TTL)
        presigned_url = s3.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": derived_bucket, "Key": result_key},
            ExpiresIn=3600,
        )

        logger.info(
            f"Uploaded result to s3://{derived_bucket}/{result_key}, presigned URL generated"
        )
        return presigned_url

    except Exception as exc:
        logger.exception(f"Failed to upload and sign result: {exc}")
        return None


if __name__ == "__main__":
    app.run()
