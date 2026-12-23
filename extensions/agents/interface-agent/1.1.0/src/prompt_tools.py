"""``use_prompt``: the chat assistant uses a Prompt Service prompt at run time.

The Prompt Service replaces the Agents prompt projection with a tool.
Two runtime-local tools, never gateway REST operations:

- ``use_prompt`` compiles the prompt through the gateway's ``compile_prompt`` and
  decides how to use it. With no ``variables`` it answers the version's variables
  and output schema first, so the model asks the user for what the prompt needs
  instead of guessing. **Apply** (a text or JSON prompt whose media, if any, are
  already named as asset references) returns the rendered messages for the
  assistant to follow with its own model; after answering, the assistant records
  the execution with ``record_prompt_execution`` (``source: chat``) so usage is
  counted without a second invocation cost. A prompt that produces media, that
  segments a video, that uses a reference library, or whose output is strict JSON
  must **Run** instead, and the tool says so.
- ``run_prompt`` runs the prompt on a model through ``invoke_model`` with the prompt
  reference, so the Models service compiles, fits, gates and records it. It is a
  paid call on the approval list (``agui_runtime.HITL_TOOL_SUFFIXES``, kept in
  step with the seeded ``approvalAlways`` by a parity test).

The default reference is the newest version (``latest``), as a chat user expects.
"""

from __future__ import annotations

import json
from typing import Any

USE_PROMPT_TOOL = "use_prompt"
RUN_PROMPT_TOOL = "run_prompt"
PROMPT_TOOL_NAMES = frozenset({USE_PROMPT_TOOL, RUN_PROMPT_TOOL})

#: Output kinds the assistant can produce itself; anything else needs a model run.
_APPLIABLE_PRODUCES = frozenset({"text", "json"})


def _reference(label: str | None, version: str | None) -> dict[str, Any]:
    if version:
        return {"version": version}
    if label and label != "latest":
        return {"label": label}
    return {}


def _parse_variables(variables: str | dict[str, Any] | None) -> dict[str, Any]:
    if not variables:
        return {}
    if isinstance(variables, dict):
        return variables
    parsed = json.loads(variables)
    if not isinstance(parsed, dict):
        raise ValueError("variables must be a JSON object")
    return parsed


def _data(answer: dict[str, Any]) -> dict[str, Any]:
    data = answer.get("data")
    return data if isinstance(data, dict) else answer


def _variables_summary(version: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for variable in version.get("variables") or []:
        if not isinstance(variable, dict):
            continue
        out.append(
            {
                key: variable.get(key)
                for key in ("name", "type", "required", "description", "purpose", "count")
                if variable.get(key) is not None
            }
        )
    return out


def decide_mode(compiled: dict[str, Any]) -> tuple[str, str]:
    """``(mode, reason)``: Apply when the assistant can follow the prompt itself."""
    produces = str(compiled.get("produces") or "text")
    if produces not in _APPLIABLE_PRODUCES:
        return "run", f"the prompt produces {produces}, which needs a model run"
    needs = compiled.get("needs") or {}
    if needs.get("segmentation"):
        return "run", "the prompt segments a video, which needs a model run"
    if needs.get("libraryKinds"):
        return "run", "the prompt uses a reference library, which needs a model run"
    output = compiled.get("output") or {}
    if produces == "json" and output.get("strict"):
        return "run", "the prompt requires strict JSON output, which needs a model run"
    return "apply", "the prompt is text or JSON you can follow yourself"


def use_prompt_impl(
    call_gateway_tool: Any,
    *,
    prompt: str,
    variables: str | dict[str, Any] | None = None,
    label: str | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """The tool body, with the gateway call injected for tests."""
    reference = _reference(label, version)
    values = _parse_variables(variables)
    if not values:
        # First call: what the prompt needs, before anything is rendered with defaults.
        meta = _data(call_gateway_tool("get_prompt", {"prompt_id": prompt}))
        resolved = version or (meta.get("labels") or {}).get(label or "") or meta.get("latestVersion")
        if not resolved:
            return {
                "mode": "unavailable",
                "promptId": meta.get("promptId"),
                "why": "the prompt has no published version",
            }
        detail = _data(
            call_gateway_tool("get_prompt_version", {"prompt_ref": prompt, "version": resolved})
        )
        output = detail.get("output") or {}
        mode, reason = decide_mode(
            {"produces": detail.get("produces"), "output": output, "needs": {}}
        )
        return {
            "mode": "describe",
            "promptId": meta.get("promptId"),
            "slug": meta.get("slug"),
            "name": meta.get("name"),
            "version": resolved,
            "variables": _variables_summary(detail),
            "produces": detail.get("produces") or "text",
            "outputSchema": output.get("schema"),
            "wouldUse": mode,
            "why": reason,
            "next": (
                "Collect the variable values (media as {assetId}) and call use_prompt again with them."
                if mode == "apply"
                else "Collect the variable values and call run_prompt with them; it asks the user first."
            ),
        }
    compiled = _data(
        call_gateway_tool("compile_prompt", {"prompt_ref": prompt, **reference, "variables": values})
    )
    mode, reason = decide_mode(compiled)
    if mode == "run":
        return {
            "mode": "run_required",
            "promptId": compiled.get("promptId"),
            "version": compiled.get("version"),
            "why": reason,
            "next": "Call run_prompt with the same prompt and variables; it asks the user before running.",
        }
    output = compiled.get("output") or {}
    schema = output.get("resolvedSchema")
    return {
        "mode": "apply",
        "promptId": compiled.get("promptId"),
        "slug": compiled.get("slug"),
        "version": compiled.get("version"),
        "messages": (compiled.get("ir") or {}).get("messages") or [],
        "outputSchema": schema,
        "settings": compiled.get("settings") or {},
        "instructions": (
            "Follow these messages as your instructions for the answer"
            + (", answering with a JSON object that conforms to outputSchema" if schema else "")
            + ". Then call record_prompt_execution with source 'chat', this version, "
            "your model and token counts."
        ),
    }


def run_prompt_impl(
    call_gateway_tool: Any,
    *,
    prompt: str,
    variables: str | dict[str, Any] | None = None,
    label: str | None = None,
    version: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Run the prompt on a model through ``invoke_model``; the Models service records it."""
    body: dict[str, Any] = {
        "model": model or "default-text",
        # A compiled prompt supplies its own messages; the request schema rejects
        # input.messages beside a prompt reference.
        "input": {},
        "prompt": {
            "type": "prompt_service",
            "promptRef": {"promptId": prompt, **_reference(label, version)},
            "variables": _parse_variables(variables),
        },
        "metadata": {"source": "interface-agent", "operation": "run_prompt"},
    }
    data = _data(call_gateway_tool("invoke_model", body))
    return {
        "mode": "run",
        "promptId": prompt,
        "output": data.get("output"),
        "usage": data.get("usage"),
        "invocationId": data.get("invocationId") or data.get("id"),
        "provenance": data.get("provenance"),
    }


def prompt_tools() -> list[Any]:
    """The two Strands tools, bound to the turn's gateway client."""
    from strands import tool  # noqa: PLC0415
    from tools import call_gateway_tool  # noqa: PLC0415

    @tool
    def use_prompt(
        prompt: str,
        variables: str | None = None,
        label: str | None = None,
        version: str | None = None,
    ) -> str:
        """Use a prompt from the Prompt Service in this conversation.

        Call it first with only the prompt: the answer lists the version's variables
        and output schema so you can collect values from the user (an asset in the
        conversation is a media value {"assetId": "..."}). Call it again with
        variables as a JSON object: for a text or JSON prompt it returns the
        rendered messages for you to follow yourself (then record the execution
        with record_prompt_execution); for a prompt that needs a model run it tells
        you to call run_prompt.

        Args:
            prompt: The prompt's slug or id.
            variables: JSON object of variable name to value; omit on the first call.
            label: A label such as production; the newest version when omitted.
            version: An exact MAJOR.MINOR.PATCH version instead of a label.
        """
        return json.dumps(
            use_prompt_impl(
                call_gateway_tool, prompt=prompt, variables=variables, label=label, version=version
            )
        )

    @tool
    def run_prompt(
        prompt: str,
        variables: str | None = None,
        label: str | None = None,
        version: str | None = None,
        model: str | None = None,
    ) -> str:
        """Run a prompt on a model (a paid call; the user approves it first).

        Use after use_prompt said the prompt needs a model run, or when the user
        asks for a specific model. The Models service compiles the prompt, checks
        the model fits it and records the execution.

        Args:
            prompt: The prompt's slug or id.
            variables: JSON object of variable name to value (media as {"assetId": "..."}).
            label: A label such as production; the newest version when omitted.
            version: An exact MAJOR.MINOR.PATCH version instead of a label.
            model: A Models alias (default-text, default-vision) or model id.
        """
        return json.dumps(
            run_prompt_impl(
                call_gateway_tool,
                prompt=prompt,
                variables=variables,
                label=label,
                version=version,
                model=model,
            )
        )

    return [use_prompt, run_prompt]
