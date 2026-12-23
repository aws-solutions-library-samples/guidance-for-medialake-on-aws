"""AG-UI run path built on the first-party ``ag-ui-strands`` integration.

Replaces the hand-rolled emitter (``agui_events.AgUiEmitter`` +
``translate_legacy``): ``StrandsAgent.run()`` translates Strands' streaming
events into the AG-UI protocol itself, including the run lifecycle, text message
framing, and the TOOL_CALL_START/ARGS/END/RESULT sequence we previously built by
hand from ``current_tool_use`` / ``toolResult``.

What this module adds on top of the library, and why:

* **``ui_action`` CUSTOM events.** Our ``propose_ui_action`` tool is how the agent
  proposes navigation / filter / canvas changes; the frontend renders them
  against the Chat Capability Registry. The library owns the event stream, so the
  action is emitted from a ``custom_result_handler`` — i.e. from inside the run,
  where the frontend expects it — rather than appended after RUN_FINISHED.

* **Human-in-the-loop on write tools.** ``ToolBehavior(interrupt_on_call=True)``
  pauses the run *before the tool executes* and ends it with
  ``RUN_FINISHED outcome=interrupt``. This is a stronger guarantee than the
  Capability Registry's ``gate: 'confirm'``, which only gates applying a proposed
  UI action after the agent has already finished (and after a write would already
  have happened). Only genuinely mutating tools are gated — gating reads would
  make the assistant unusable.

* **Shared state.** ``predict_state`` publishes a STATE_DELTA from a tool's
  arguments as they stream, and ``state_from_result`` publishes one from the
  result, so a long multi-step turn reports progress the frontend can render
  without waiting for the final text.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator, Iterable
from typing import Any

from c3_profile import ML_PART, part

logger = logging.getLogger(__name__)

#: Tools the BROWSER runs: the open pipeline canvas, the Asset Bin and the Agents Space's results tabs
#: register them for the turn, and
#: ag-ui-strands turns each into a proxy whose call is answered by the client's
#: ``ToolMessage`` on the next run. Only these names are accepted from a client, so a
#: tampered request cannot hand the model a tool of its choosing; the gateway tools and
#: the local tools stay server-defined. Must match the frontend's
#: ``features/chat/runtime/frontendTools.ts`` (a test fails if they drift).
FRONTEND_TOOL_NAMES: tuple[str, ...] = (
    "canvas_get_pipeline",
    "canvas_apply_edits",
    # Saving, deploying and running ask the user on a card IN THE BROWSER before they act
    # (the server approval gate cannot pause a call the browser runs).
    "canvas_save",
    "canvas_deploy",
    "bin_add_assets",
    "bin_run_pipeline",
    # Names the results tab a following search or asset call updates in place; it changes
    # nothing by itself and runs no write, so it needs no approval card.
    "results_refine",
)


def allowed_client_tools(tools: Iterable[Any] | None) -> list[Any]:
    """The client-supplied AG-UI tools this agent accepts: the allow-listed ones."""
    kept = []
    for t in tools or []:
        name = t.get("name") if isinstance(t, dict) else getattr(t, "name", None)
        if name in FRONTEND_TOOL_NAMES:
            kept.append(t)
    return kept


#: What a browser-run call that was never answered reads as, once the user moves on.
DANGLING_FRONTEND_CALL_RESULT = (
    "Not run: the user sent a new message before this finished. Do not retry it; "
    "read their new message and continue from there."
)


def dangling_frontend_calls(messages: Iterable[Any]) -> list[str]:
    """Ids of browser-run tool calls in the history that never got an answer.

    Only when the request is a NEW user turn (its last message is the user's): the
    browser lost the call (the run failed, the tab closed, the user typed instead), and
    ag-ui-strands would refuse the turn with PENDING_INTERRUPTS until it is answered.
    """
    msgs = list(messages or [])
    if not msgs or getattr(msgs[-1], "role", None) != "user":
        return []
    answered = {getattr(m, "tool_call_id", None) for m in msgs if getattr(m, "role", None) == "tool"}
    open_ids: list[str] = []
    for m in msgs:
        if getattr(m, "role", None) != "assistant":
            continue
        for call in getattr(m, "tool_calls", None) or []:
            name = getattr(getattr(call, "function", None), "name", None)
            if name in FRONTEND_TOOL_NAMES and call.id not in answered:
                open_ids.append(call.id)
    return open_ids


#: The C3 part a proposed action travels as. The run contract streams only
#: ``ml.part`` CUSTOM events, so the earlier ``ui_action`` CUSTOM event never reached
#: the browser: ``fabric_run`` drops every other CUSTOM name.
UI_ACTION_PART = "media.action"

#: Action types the browser applies by itself after a short countdown (the
#: frontend's ``actionPolicy.AUTO_APPLY_ACTION_TYPES``); every other one waits for
#: the user's Apply. Carried as the part's ``mode``.
AUTO_UI_ACTION_TYPES = frozenset({"navigate", "open_drawer"})

#: Local tool the agent calls to propose a UI action.
PROPOSE_UI_ACTION_TOOL = "propose_ui_action"

#: Tools that MUTATE tenant data and therefore require explicit human approval
#: before they run. Gateway tools arrive namespaced by their target, so match on
#: suffix rather than an exact name.
#:
#: Deliberately a short, explicit list rather than "anything not read-only": a
#: gate the user hits constantly gets click-through approved, which is worse than
#: no gate at all.
HITL_TOOL_SUFFIXES: tuple[str, ...] = (
    "update_asset_details",
    "run_workflow_on_asset",
    # Creates a library asset from a generation job (assets:create).
    "save_generated_media",
    # Collections and comments: visible to other people, so the user approves each.
    "create_collection",
    "add_to_collection",
    "remove_from_collection",
    "update_asset",
    "add_comment",
    # Prompts: a pipeline built by chat may need a new prompt. Creating, editing and
    # publishing one changes a shared Prompt Service entry, so the user approves each.
    "create_prompt",
    "update_prompt_draft",
    "publish_prompt",
    # Running a prompt on a model is a paid call (local tool).
    "run_prompt",
    # Deleting a pipeline tears down what it deployed and cannot be undone.
    "delete_pipeline",
)

#: Environment variable that OVERRIDES the gate list for one deployment.
#:
#: Unset (the normal case) means :data:`HITL_TOOL_SUFFIXES` applies — so the
#: product default stays gated and this constant remains the answer to "what
#: needs approval". Set to a comma-separated list to gate exactly those tools;
#: set to the EMPTY STRING to gate nothing, which lets the agent perform writes
#: with no human approval step.
#:
#: This exists as an env var rather than an edit to the tuple above so that
#: ungating is a property of a single deployed runtime, not of the source every
#: deployment ships. Note the consequence: an operator reading the code cannot
#: tell whether a given environment is gated, so ``build_tool_behaviors`` logs a
#: warning whenever the override is in force — that line is the only honest
#: record of an unattended-write deployment.
HITL_OVERRIDE_ENV_VAR = "INTERFACE_AGENT_HITL_TOOLS"


def _hitl_suffixes() -> tuple[str, ...]:
    """The gate list in force, honouring the deployment override.

    Read on every call rather than cached at import so a test can monkeypatch the
    variable without reimporting the module.
    """
    raw = os.environ.get(HITL_OVERRIDE_ENV_VAR)
    if raw is None:
        return HITL_TOOL_SUFFIXES
    return tuple(part.strip() for part in raw.split(",") if part.strip())


#: Tool argument → shared-state key, published as a STATE_DELTA while the
#: argument streams. Lets the UI show what the agent is working on before the
#: tool has returned.
STATE_PREDICTIONS: tuple[tuple[str, str, str], ...] = (
    # (state_key, tool suffix, tool argument)
    #
    # The argument names must match the Gateway tool schema EXACTLY or the
    # prediction silently never fires — there is no error, just no state update.
    # All three are verified against
    # extensions/agents/interface-agent/gateway/medialake-openapi.json, which is the
    # schema the Gateway derives its tool definitions from:
    #   search_assets          GET  /search                              -> query param `q`
    #   get_asset              GET  /assets/{asset_id}                   -> path param `asset_id`
    #   run_workflow_on_asset  POST /pipelines/{pipeline_id}/agent-run   -> path param `pipeline_id`
    #
    # `q` was originally written as `query`, which produced zero state updates and no
    # error. Check the spec, not intuition — and note the spec is the source of truth
    # here, so a route signature change is what would silently break these.
    ("search_query", "search_assets", "q"),
    ("selected_asset", "get_asset", "asset_id"),
    ("target_pipeline", "run_workflow_on_asset", "pipeline_id"),
)


def _decode_ui_action(result_data: Any) -> dict | None:
    """Pull the action object out of ``propose_ui_action``'s result.

    The tool returns a JSON string (Strands tool results are text), so a
    non-JSON or non-object result means the model called the tool with something
    unusable — logged and dropped rather than emitted as a malformed card.
    """
    raw = result_data
    if isinstance(raw, (list, tuple)):
        # Strands tool results arrive as content blocks.
        for block in raw:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                raw = block["text"]
                break
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def ui_action_part(action: dict) -> dict:
    """The ``media.action`` part envelope for a proposed action.

    The part id is the action id, so a re-rendered or replayed part is the same
    proposal. ``summary`` rides along in the payload (the part schema is
    open-content) because the card shows it.
    """
    action_type = str(action["actionType"])
    action_id = str(action.get("actionId") or "")
    payload = action.get("payload")
    return part(
        UI_ACTION_PART,
        {
            "actionId": action_id,
            "uiActionKey": action_type,
            "mode": "auto" if action_type in AUTO_UI_ACTION_TYPES else "confirm",
            "arguments": payload if isinstance(payload, dict) else {},
            "summary": str(action.get("summary") or ""),
        },
        part_id=action_id or f"action-{action_type}",
    )


def make_ui_action_handler(custom_event_cls: Any) -> Any:
    """Build the ``custom_result_handler`` that emits a proposed action as an
    ``ml.part`` CUSTOM event carrying a ``media.action`` part.

    ``custom_event_cls`` is injected (rather than imported here) so this module
    stays testable without the ag-ui protocol types installed.
    """

    async def _handler(ctx: Any) -> AsyncIterator[Any]:
        action = _decode_ui_action(getattr(ctx, "result_data", None))
        if not action or not action.get("actionType"):
            logger.warning(
                "propose_ui_action returned no usable action; dropping",
                extra={"tool_use_id": getattr(ctx, "tool_use_id", "")},
            )
            return
        yield custom_event_cls(name=ML_PART, value=ui_action_part(action))

    return _handler


def _matches(tool_name: str, suffix: str) -> bool:
    """Gateway tools are namespaced (``medialake-api___update_asset_details``)."""
    return tool_name == suffix or tool_name.endswith(f"_{suffix}") or tool_name.endswith(suffix)


def requires_human_approval(tool_name: str) -> bool:
    """Whether this tool must be approved by a human before it executes."""
    return any(_matches(tool_name, s) for s in _hitl_suffixes())


def state_prediction_specs_for(tool_name: str) -> list[tuple[str, str]]:
    """(state_key, tool_argument) pairs this tool publishes as shared state.

    Pure: returns plain tuples so the mapping table can be tested without the
    ag-ui-strands types installed (the test harness stubs the heavy runtime
    dependencies). build_tool_behaviors turns these into PredictStateMapping.
    """
    return [(key, arg) for key, suffix, arg in STATE_PREDICTIONS if _matches(tool_name, suffix)]


def build_tool_behaviors(
    tool_names: Iterable[str],
    *,
    custom_event_cls: Any,
) -> dict[str, Any]:
    """Per-tool AG-UI behaviour: UI actions, approval gates, state predictions.

    Built from the tool names actually loaded for this run, so a tool that is not
    present (Gateway unavailable, capability trimmed) contributes nothing.
    """
    from ag_ui_strands import PredictStateMapping, ToolBehavior  # noqa: PLC0415

    # An ungated deployment is invisible in the source, so say so here — this runs
    # once per session build and is the only record that writes are unattended.
    active = _hitl_suffixes()
    if active != HITL_TOOL_SUFFIXES:
        logger.warning(
            "%s override in force: approval gate = %s (default would be %s)",
            HITL_OVERRIDE_ENV_VAR,
            list(active) or "NOTHING — writes execute with no human approval",
            list(HITL_TOOL_SUFFIXES),
        )

    behaviors: dict[str, Any] = {
        PROPOSE_UI_ACTION_TOOL: ToolBehavior(
            custom_result_handler=make_ui_action_handler(custom_event_cls),
            # The proposal is rendered as its own card; a messages snapshot would
            # duplicate it into the transcript as tool noise.
            skip_messages_snapshot=True,
        )
    }

    # A canvas tool's answer is the edit's real outcome (what applied, what the
    # validator said), so the model must WAIT for it rather than read the adapter's
    # "Forwarded to client" placeholder and carry on blind.
    for name in FRONTEND_TOOL_NAMES:
        behaviors[name] = ToolBehavior(continue_after_frontend_call=False)

    for name in tool_names:
        if name == PROPOSE_UI_ACTION_TOOL or name in FRONTEND_TOOL_NAMES:
            continue
        specs = state_prediction_specs_for(name)
        predictions = [
            PredictStateMapping(state_key=k, tool=name, tool_argument=a) for k, a in specs
        ]
        gated = requires_human_approval(name)
        if not predictions and not gated:
            continue
        behaviors[name] = ToolBehavior(
            interrupt_on_call=gated,
            predict_state=predictions or None,
        )
    return behaviors


def build_agui_agent(
    agent: Any,
    *,
    tool_names: Iterable[str],
    custom_event_cls: Any,
    session_manager_provider: Any = None,
    hooks: Iterable[Any] | None = None,
    plugins: Iterable[Any] | None = None,
) -> Any:
    """Wrap a built Strands agent in the AG-UI adapter.

    ``replay_history_into_strands=False``: interactive history is owned by
    AgentCore Memory via the session manager (the Strands session persists both
    sides of every turn). Replaying the client's message list into Strands as
    well would fork history into two stores that can drift, which is the same
    reason the task-completion route refuses to write the assistant message.

    ``hooks`` is a DEDICATED argument rather than something read off ``agent``,
    because that is the only route the library forwards. ``StrandsAgent`` builds
    its own ``strands.Agent`` per thread and skips ``hooks`` when copying the
    template's constructor kwargs (it is in the adapter's
    ``_AGUI_EXPLICIT_PARAMS``), on the documented grounds that a template's
    ``HookRegistry`` holds callbacks bound to the template's own internals and
    must not be cross-wired into per-thread agents. Hooks attached to the agent
    passed in here would therefore never fire on the agent that actually runs —
    which is exactly how token usage came to be measured as zero. See
    ``usage_collector`` for the full account.
    """
    from ag_ui_strands import StrandsAgent, StrandsAgentConfig  # noqa: PLC0415

    # ``plugins`` (the AgentSkills plugin) is a dedicated argument for the same
    # reason as ``hooks``: the adapter builds the per-thread agent itself and
    # does not copy plugins off the template.
    extra = {"plugins": list(plugins)} if plugins else {}
    return StrandsAgent(
        agent=agent,
        name="medialake_interface_agent",
        description="Media Lake interface agent",
        config=StrandsAgentConfig(
            tool_behaviors=build_tool_behaviors(tool_names, custom_event_cls=custom_event_cls),
            session_manager_provider=session_manager_provider,
            replay_history_into_strands=False,
        ),
        hooks=list(hooks) if hooks else None,
        **extra,
    )
