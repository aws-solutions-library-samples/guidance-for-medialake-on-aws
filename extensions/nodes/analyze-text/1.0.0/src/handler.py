"""Analyze Text node handler (1.1.0) — Models Service chat invocation, inline or queued.

Runs a content-analysis task (summarize / classify / extract / translate /
sentiment, …) over upstream text by delegating to the **Models Service**
(``ctx.models``) rather than calling a provider SDK directly. The node
references a model with a tagged reference (alias / providerModel / string)
and a prompt with a **stable prompt id** (not name). The Models Service
compiles the prompt via the Prompt Service, applies tenant policy + cost
tracking, and invokes the model. No provider SDK lives in the node.

WHAT 1.1.0 ADDS: THE ASYNCHRONOUS PATH
--------------------------------------

API Gateway terminates a connection at **29 seconds**. It is a hard service
limit, not a timeout anyone can raise, so a model that is merely *slow* cannot be
called inline at all — the provider returns a perfectly good answer to a socket
that no longer exists. This is not about large inputs: generation is
output-bound, and a long, richly segmented answer takes longer than a short one
regardless of how much text went in.

With ``async: true`` the same invocation is submitted as a queued job that may
run for up to fifteen minutes. **One node covers the whole lifecycle**, which
role it plays decided by what reaches it:

1. **submit** — no job handle upstream. Submits and emits
   ``{event_source, job_id, metadata}``: the ``async_job_handle`` contract that
   ``wait-for-async-job`` registers against a Step Functions task token.
2. **collect** — a ``job_handle`` arrives from the resumed wait. Reads the
   finished job and emits **the same output shape as an inline run**, so nothing
   downstream can tell which path was taken.

Nothing polls. The Models Service publishes ``ModelJobCompleted``; the pipeline's
async-job router correlates it (``media-lake.models`` is one of its known event
sources) and resumes the execution.

    analyze-text[async] → wait-for-async-job → analyze-text[collect] → …

WHY ONE NODE AND NOT A SUBMIT/COLLECT PAIR

The result shaping — pulling the assistant message out, keeping the prompt
attribution diagnostics — is the same work in both modes, because the job read
returns the response body the synchronous call would have returned. Splitting the
node would duplicate that, and a duplicated shaping rule is one that can drift
between the two paths it is supposed to keep identical.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover - only hits when running outside Lambda
    import sys
    from pathlib import Path

    _LAYER_ROOT = (
        Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    )
    sys.path.insert(0, str(_LAYER_ROOT))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402


from medialake_node_core.models_jobs import (  # noqa: E402
    MODELS_EVENT_SOURCE,
    ModelsJobError,
    incoming_models_job,
    models_job_handle,
    read_finished_job,
    read_job_result,
)

logger = logging.getLogger(__name__)

_VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


# Default max output tokens for the model. The Models Service passes
# ``input.maxTokens`` straight to the provider; when omitted the provider's own
# (low) default applies and a rich structured JSON answer gets truncated
# mid-object. 4096 covers analysis-style outputs (segmentations, extractions)
# without being wasteful; override per-node via the ``maxTokens`` field.
_DEFAULT_MAX_TOKENS = 4096

#: The event source the pipeline's async-job router recognises for Models Service
#: jobs. It must match ``CORRELATION_PATHS`` in the router exactly: the wait node
#: keys its pending-job row on ``JOB#{event_source}#{job_id}``, so a different
#: spelling parks the execution against a key nothing will ever resume.
EVENT_SOURCE = MODELS_EVENT_SOURCE



#: The default binding: every version of the prompt's current major.
_DEFAULT_RANGE = "^1"


def _prompt_reference(config: dict[str, Any]) -> dict[str, Any]:
    """The ``promptRef`` the Models service compiles: id plus ONE of range, label, version.

    A reference with none of the three binds the current major (``^1``), never a
    moving ``latest``: a prompt's major is its contract with the node.
    """
    prompt_cfg = config.get("prompt")
    if not isinstance(prompt_cfg, dict) or not prompt_cfg.get("promptId"):
        raise ValueError("analyze-text: 'prompt' must reference a prompt by promptId")
    ref: dict[str, Any] = {"promptId": str(prompt_cfg["promptId"])}
    for key in ("version", "label", "range"):
        value = prompt_cfg.get(key)
        if isinstance(value, str) and value.strip():
            ref[key] = value.strip()
            return ref
    ref["range"] = _DEFAULT_RANGE
    return ref


def _prompt_label(ref: dict[str, Any]) -> str:
    """How the binding is described in logs and attribution (``^1``, ``production``, ``1.2.0``)."""
    return str(ref.get("version") or ref.get("label") or ref.get("range") or "")


def _invoke_metadata(config: dict[str, Any]) -> dict[str, Any]:
    """Request metadata: the safety-checker setting rides with the call."""
    metadata: dict[str, Any] = {}
    if config.get("safetyChecker") is False:
        metadata["safetyChecker"] = False
    return metadata

def _resolve_max_tokens(config: dict[str, Any]) -> int | None:
    """Resolve the max output tokens: configured value, else the default.

    Returns ``None`` only if explicitly set to 0 (meaning "let the provider
    decide"); otherwise a positive int (the configured value or the default).
    """
    raw = config.get("maxTokens")
    if raw is None or raw == "":
        return _DEFAULT_MAX_TOKENS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_TOKENS
    if value <= 0:
        return None
    return value


def _resolve_temperature(config: dict[str, Any]) -> float | None:
    """The configured sampling temperature, or ``None`` for the provider default.

    1.2.0. Empty means "not asked for": the Models Service then sends no temperature
    at all (some models refuse one). A value outside 0-2 is refused by the service, so
    it is refused here first, naming the node.
    """
    raw = config.get("temperature")
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"analyze-text: temperature must be a number, got {raw!r}") from exc
    if not 0 <= value <= 2:
        raise ValueError(f"analyze-text: temperature must be between 0 and 2, got {value}")
    return value


#: The efforts the Models Service accepts as ``input.reasoning.effort``.
_REASONING_EFFORTS = ("low", "medium", "high")


def _resolve_reasoning_effort(config: dict[str, Any]) -> str | None:
    """The configured reasoning effort, or ``None`` to send no reasoning setting.

    1.2.3. A model that thinks by default (Claude Sonnet 5.5) spends its output budget
    on thinking unless the effort is bounded, and then stops before a structured answer
    is complete (``finishReason: length``). Before 1.2.3 the node could not send an
    effort at all. ``none`` or empty keeps the request identical to 1.2.2.
    """
    raw = config.get("reasoningEffort")
    if raw is None or raw == "" or raw == "none":
        return None
    if raw not in _REASONING_EFFORTS:
        raise ValueError(
            f"analyze-text: reasoningEffort must be one of none, low, medium or high, got {raw!r}"
        )
    return str(raw)


def _invoke_input(config: dict[str, Any], max_tokens: int | None) -> dict[str, Any]:
    """The provider knobs sent as ``input``, the same on the inline and async paths.

    With a reasoning effort set, no temperature is sent: a reasoning model refuses a
    sampling temperature, and the Models Service drops it on that path anyway.
    """
    invoke_input: dict[str, Any] = {}
    if max_tokens is not None:
        invoke_input["maxTokens"] = max_tokens
    temperature = _resolve_temperature(config)
    effort = _resolve_reasoning_effort(config)
    if effort is not None:
        invoke_input["reasoning"] = {"effort": effort}
    elif temperature is not None:
        invoke_input["temperature"] = temperature
    return invoke_input


def _resolve_path(data: dict[str, Any], path: str) -> Any:
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        else:
            return None
    return current


#: A slot value that is exactly one ``{{path}}`` reference and nothing else. Such a
#: slot carries the referenced value *as is*, so a list or object reaches the prompt
#: as a list or object rather than as text.
_WHOLE_VARIABLE_PATTERN = re.compile(r"^\s*\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}\s*$")


def _interpolate(value: Any, data: dict[str, Any]) -> Any:
    """Substitute ``{{path.to.value}}`` references in a string against ``data``.

    Non-string values are returned unchanged so a variable mapping can carry
    booleans/numbers verbatim.

    A slot whose value is exactly one reference carries the referenced value with
    its type intact. The Prompt Service declares slot types — an ``array`` slot
    refuses a string, and ``{{#each}}`` iterates only a real list — so a transcript
    mapped as ``"{{upstream.segments}}"`` has to arrive as the list it is. Before
    1.2.2 every resolved value went through ``str()``, which turned a list into its
    Python repr: the compile then failed ("must be an array") or, on a string slot,
    rendered ``['a', 'b']`` into the prompt. A reference embedded in longer text
    still renders to text; a list or object there is written as JSON, which a model
    can read and which never depended on Python's repr.
    """
    if not isinstance(value, str):
        return value

    whole = _WHOLE_VARIABLE_PATTERN.match(value)
    if whole is not None:
        resolved = _resolve_path(data, whole.group(1))
        if resolved is None:
            logger.warning("Template variable %r did not resolve", whole.group(1))
            return ""
        if isinstance(resolved, (list, dict)):
            return resolved
        return str(resolved)

    def _replace(match: re.Match[str]) -> str:
        path = match.group(1)
        resolved = _resolve_path(data, path)
        if resolved is None:
            logger.warning("Template variable %r did not resolve", path)
            return ""
        if isinstance(resolved, (list, dict)):
            return json.dumps(resolved, ensure_ascii=False, default=str)
        return str(resolved)

    return _VARIABLE_PATTERN.sub(_replace, value)


def _build_variables(config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Resolve the prompt slot values passed to the Prompt Service.

    When ``slots`` is configured, each value is ``{{path}}``-interpolated against
    the upstream payload. When it is empty, the upstream payload is passed
    through wholesale so a prompt's slots can be filled from its keys directly.
    """
    raw_variables = config.get("variables")
    if isinstance(raw_variables, dict) and raw_variables:
        return {key: _interpolate(value, data) for key, value in raw_variables.items()}
    return dict(data)


def _prompt_diagnostics(result: dict[str, Any]) -> dict[str, Any]:
    """The prompt-attribution subset of the Models Service ``diagnostics`` block.

    Only the fields that explain *this* run's output shape are kept: the version
    the alias actually resolved to, the enforcement mode that was used (and
    whether it was degraded from the one the prompt asked for), and any slots the
    PII policy redacted. The rest of ``diagnostics`` is transport detail.
    """
    diagnostics = result.get("diagnostics") or {}
    if not isinstance(diagnostics, dict):
        return {}
    keep = (
        "promptVersion",
        "enforcementMode",
        "enforcementRequested",
        "enforcementDegraded",
        "redactedSlots",
        "schemaViolations",
    )
    return {key: diagnostics[key] for key in keep if key in diagnostics}


def _parse_json_object(text: str) -> dict[str, Any] | None:
    """The text as a JSON object, tolerating a ```json fence or prose around it; else None."""
    candidate = (text or "").strip()
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        if candidate[:4].lower() == "json":
            candidate = candidate[4:]
        candidate = candidate.strip()
    for attempt in (candidate, candidate[candidate.find("{") : candidate.rfind("}") + 1]):
        if not attempt:
            continue
        try:
            parsed = json.loads(attempt)
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _shape_analysis(
    result: dict[str, Any], prompt_id: str, *, extra: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The node's output for a completed invocation — the ONE shaping rule.

    Used by both the inline path and the collect phase, because the Models
    Service's job read hands back the same response body the synchronous call
    would have returned. Keeping it in one function is what makes the promise
    "nothing downstream can tell which path was taken" checkable rather than
    aspirational.
    """
    output = result.get("output") or {}
    messages = output.get("messages") or []
    analysis = ""
    if messages:
        content = messages[0].get("content")
        analysis = content if isinstance(content, str) else str(content)

    shaped: dict[str, Any] = {
        "analysis": analysis,
        # The answer parsed as a JSON object, when it is one (code fences tolerated).
        # ``analysis`` stays the raw text for every existing reference; this is what an
        # update-asset-metadata ``sourcePath`` needs, since that resolves to an object only.
        # Before 1.3.0 a prompt that answered {"description": ...} could not be written to
        # descriptive.base by sourcePath (found on a test deployment: "resolved to str").
        "analysis_json": _parse_json_object(analysis),
        "provider": result.get("provider"),
        "usage": result.get("usage"),
        "prompt_id": prompt_id,
        # Version actually compiled + how the output contract was enforced.
        # Without this a run is unattributable: the alias may have moved
        # between executions, and a degraded enforcement mode is the usual
        # reason otherwise-identical runs produce different-shaped output.
        "prompt_diagnostics": _prompt_diagnostics(result),
    }
    if extra:
        shaped.update(extra)
    return shaped


def _resolve_prompt_ref(config: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """``(prompt_id, promptRef, binding label)`` from config, or a clear failure."""
    ref = _prompt_reference(config)
    return ref["promptId"], ref, _prompt_label(ref)


def _incoming_job_handle(data: dict[str, Any]) -> dict[str, Any]:
    """The Models Service job handle a resumed wait forwarded, if this is a collect run.

    Only handles carrying OUR event source count: another producer's handle reaching
    this node means the graph is miswired, and is treated as ordinary upstream data.
    """
    return incoming_models_job(data) or {}


def _submit(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]) -> NodeOutput:
    """Queue the invocation and emit the handle ``wait-for-async-job`` consumes."""
    log = ctx.logger or logger
    model_ref = config["model"]
    prompt_id, prompt_ref, binding = _resolve_prompt_ref(config)
    variables = _build_variables(config, data)
    max_tokens = _resolve_max_tokens(config)
    invoke_input = _invoke_input(config, max_tokens)

    log.info(
        "analyze-text: submitting asynchronous invocation",
        extra={"prompt_id": prompt_id, "binding": binding, "max_tokens": max_tokens},
    )

    result = ctx.models.invoke(
        model=model_ref,
        input=invoke_input,
        mode="chat",
        prompt={
            "type": "prompt_service",
            "promptRef": prompt_ref,
            "variables": variables,
        },
        metadata={
            "nodeId": ctx.node_id,
            "instanceId": ctx.instance_id,
            "pipelineId": ctx.pipeline_id,
            "executionId": ctx.execution_id,
            **_invoke_metadata(config),
        },
        async_=True,
    )

    job_id = str(result.get("jobId") or "").strip()
    ctx.record_model_invocation_from_result(result, prompt_id=prompt_id, prompt_alias=binding)
    if not job_id:
        # Asking for async from a model that has no async path answers inline
        # instead (the service documents this), which is a success — but it is
        # NOT a handle, and letting it through would park the wait node on an
        # empty job until its deadline. Shape it as a completed inline run.
        if result.get("output"):
            log.info(
                "analyze-text: async requested but the model answered inline; "
                "returning the analysis directly"
            )
            return NodeOutput(data=_shape_analysis(result, prompt_id, extra={"async": False}))
        raise RuntimeError(
            "analyze-text: the Models Service accepted the asynchronous request "
            f"but returned neither a jobId nor an inline answer (keys: {sorted(result)})."
        )

    log.info(
        "analyze-text: job queued",
        extra={
            "job_id": job_id,
            "prompt_id": prompt_id,
            "status": result.get("status"),
        },
    )

    return NodeOutput(
        data=models_job_handle(
            result,
            # Only `metadata` survives the pause: the router carries it through to the
            # resume payload, so anything the collect phase needs and cannot re-derive
            # has to travel here.
            metadata={"prompt_id": prompt_id, "binding": binding},
            # Restated at the top level so a template can reference it without
            # reaching through `metadata`.
            prompt_id=prompt_id,
        )
    )


def _read_result_body(ctx: NodeContext, job: dict[str, Any]) -> dict[str, Any]:
    """The finished job's response body, inline or via its presigned reference."""
    try:
        return read_job_result(ctx.http, job)
    except ModelsJobError as exc:
        raise RuntimeError(f"analyze-text: {exc}") from exc


def _collect(ctx: NodeContext, config: dict[str, Any], handle: dict[str, Any]) -> NodeOutput:
    """Read a job the wait node already saw finish, and shape it like an inline run."""
    log = ctx.logger or logger
    metadata = handle.get("metadata") if isinstance(handle.get("metadata"), dict) else {}
    job_id = str(handle.get("job_id") or metadata.get("job_id") or "").strip()
    if not job_id:
        raise ValueError(
            "analyze-text: the incoming job_handle carries no job_id, so there is nothing to read."
        )

    # Prefer the id recorded at submission: it is the prompt that actually ran.
    # This instance's own config is a fallback, and can legitimately differ if
    # someone edited the node between the two phases.
    prompt_id = str(metadata.get("prompt_id") or "").strip()
    if not prompt_id:
        prompt_id, _ref, _binding = _resolve_prompt_ref(config)

    log.info("analyze-text: reading finished job", extra={"job_id": job_id})
    try:
        job = read_finished_job(ctx.models, handle)
    except ModelsJobError as exc:
        raise RuntimeError(f"analyze-text: {exc}") from exc

    body = _read_result_body(ctx, job)
    # The collect phase is where the finished job's provider/version are known,
    # so attribution for an async run is recorded here, on the collecting run.
    ctx.record_model_invocation_from_result(body, prompt_id=prompt_id)
    return NodeOutput(
        data=_shape_analysis(
            body,
            prompt_id,
            extra={"job_id": job_id, "async": True},
        )
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Analyze upstream text via the Models Service, inline or as a queued job.

    Which of the three roles runs is decided in this order:

    1. A ``job_handle`` for ``media-lake.models`` in the upstream payload means
       the wait node has resumed — read the finished job.
    2. ``async: true`` in config means submit and hand back a handle.
    3. Otherwise invoke inline, exactly as 1.0.0 did.

    The handle check comes first deliberately. A collect instance carries the same
    config as its submit twin (same node, same prompt, ``async`` still true), so
    keying off the flag alone could not tell them apart, and the node would
    resubmit forever.

    Args:
        ctx: The :class:`NodeContext` with resolved config and ``ctx.models``.
        inputs: Upstream node output — the root namespace for
            ``{{path.to.value}}`` substitution, or the resumed wait's payload.

    Returns:
        A :class:`NodeOutput` whose ``data`` reports the assistant ``analysis``
        text, the resolved ``provider``, token ``usage`` and the ``prompt_id`` —
        or, in the submit phase, the ``async_job_handle``.
    """
    config = dict(ctx.config)
    data = inputs.data or {}

    if ctx.models is None:
        raise RuntimeError(
            "analyze-text: ctx.models is not configured; cannot reach the Models "
            "Service (MODELS_SERVICE_URL missing?)."
        )

    handle = _incoming_job_handle(data)
    if handle:
        return _collect(ctx, config, handle)

    # The selector stores a tagged model reference (alias | providerModel) or a
    # convenience string; the Models Service resolves and governs it.
    if not config.get("model"):
        raise ValueError("analyze-text: 'model' config field is required")

    if bool(config.get("async", False)):
        return _submit(ctx, config, data)

    prompt_id, prompt_ref, binding = _resolve_prompt_ref(config)
    variables = _build_variables(config, data)
    max_tokens = _resolve_max_tokens(config)

    ctx.logger.info(
        "analyze-text: invoking Models Service",
        extra={"prompt_id": prompt_id, "binding": binding, "max_tokens": max_tokens},
    )

    # The message content comes entirely from the prompt_service (the compiled IR
    # is translated to wire format by the Models Service), so we send NO
    # ``messages``: ``input.messages`` is ignored outright when a prompt is
    # compiled, and an empty array fails the schema's ``.min(1)``. The prompt
    # supplies the turns; ``input`` carries only the provider knobs, so
    # ``maxTokens`` still belongs here — it caps the provider's output so a rich
    # JSON answer is not truncated mid-object by the provider's low default.
    invoke_input = _invoke_input(config, max_tokens)

    result = ctx.models.invoke(
        model=config["model"],
        input=invoke_input,
        mode="chat",
        prompt={
            "type": "prompt_service",
            "promptRef": prompt_ref,
            "variables": variables,
        },
        metadata=_invoke_metadata(config),
    )
    ctx.record_model_invocation_from_result(result, prompt_id=prompt_id, prompt_alias=binding)
    return NodeOutput(data=_shape_analysis(result, prompt_id))
