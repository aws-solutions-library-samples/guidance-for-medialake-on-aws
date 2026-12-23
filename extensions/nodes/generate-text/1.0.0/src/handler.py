"""Generate Text node handler (1.0.0) — Models Service chat invocation.

Generates text (write / rewrite / draft / template) from a prompt or structured
input by delegating to the **Models Service** (``ctx.models``) rather than
calling a provider SDK directly. The node references a model with a tagged
reference and a prompt with a **stable prompt id** (not name); the Models
Service compiles the prompt via the Prompt Service, applies tenant policy +
cost tracking, and invokes the model in a single ``invoke`` call.

The handler:

1. Resolves the tagged ``model`` reference and the ``prompt`` reference
   (``{promptId, range | label | version}``) from config.
2. Builds the prompt **variables** — each configured ``variables`` value is
   ``{{path.to.value}}`` interpolated against :attr:`NodeInput.data`; when no
   variables are configured the upstream payload is passed through wholesale.
3. Calls :meth:`ModelsClient.invoke` with the prompt reference (the service
   compiles + invokes), and returns the assistant message text as ``text``.

Slots, not variables: the v2 Prompt Service splits the single v1 ``variables``
bag into *template variables* (import-time, frozen into the published version)
and *variables* (the render-time values a caller supplies). A pipeline node only ever
supplies the latter, and the Models Service's ``PromptRefSchema`` is ``.strict()``
— sending ``variables`` is a 422, not a silent drop.
"""

from __future__ import annotations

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


logger = logging.getLogger(__name__)

_VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")




#: The default binding: every version of the prompt's current major.
_DEFAULT_RANGE = "^1"


def _prompt_reference(config: dict[str, Any]) -> dict[str, Any]:
    """The ``promptRef`` the Models service compiles: id plus ONE of range, label, version.

    A reference with none of the three binds the current major (``^1``), never a
    moving ``latest``: a prompt's major is its contract with the node.
    """
    prompt_cfg = config.get("prompt")
    if not isinstance(prompt_cfg, dict) or not prompt_cfg.get("promptId"):
        raise ValueError("generate-text: 'prompt' must reference a prompt by promptId")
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

def _resolve_path(data: dict[str, Any], path: str) -> Any:
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        else:
            return None
    return current


def _interpolate(value: Any, data: dict[str, Any]) -> Any:
    """Substitute ``{{path.to.value}}`` references in a string against ``data``."""
    if not isinstance(value, str):
        return value

    def _replace(match: re.Match[str]) -> str:
        path = match.group(1)
        resolved = _resolve_path(data, path)
        if resolved is None:
            logger.warning("Template variable %r did not resolve", path)
            return ""
        return str(resolved)

    return _VARIABLE_PATTERN.sub(_replace, value)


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


def _build_variables(config: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Resolve the prompt slot values passed to the Prompt Service.

    Configured ``slots`` values are ``{{path}}``-interpolated against the
    upstream payload; when empty, the upstream payload is passed through so a
    prompt's slots can be filled from its keys directly.
    """
    raw_variables = config.get("variables")
    if isinstance(raw_variables, dict) and raw_variables:
        return {key: _interpolate(value, data) for key, value in raw_variables.items()}
    return dict(data)


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Generate text via the Models Service and return it.

    Args:
        ctx: The :class:`NodeContext` with resolved config and ``ctx.models``.
        inputs: Upstream node output used as the root namespace for
            ``{{path.to.value}}`` substitution in the prompt variables.

    Returns:
        A :class:`NodeOutput` whose ``data`` reports the generated ``text``,
        the resolved ``provider``, token ``usage``, and the ``prompt_id``.
    """
    config = dict(ctx.config)
    data = inputs.data or {}

    model_ref = config.get("model")
    if not model_ref:
        raise ValueError("generate-text: 'model' config field is required")

    prompt_ref = _prompt_reference(config)
    prompt_id = prompt_ref["promptId"]
    binding = _prompt_label(prompt_ref)

    variables = _build_variables(config, data)

    ctx.logger.info(
        "generate-text: invoking Models Service",
        extra={"prompt_id": prompt_id, "binding": binding},
    )

    # Message content comes entirely from the prompt_service (the compiled IR is
    # translated to wire format by the Models Service), so send NO ``messages``.
    # ``input.messages`` is ignored outright when a prompt is compiled, and an
    # empty array fails the schema's ``.min(1)``, so omit it (empty ``input``).
    result = ctx.models.invoke(
        model=model_ref,
        input={},
        mode="chat",
        prompt={
            "type": "prompt_service",
            "promptRef": prompt_ref,
            "variables": variables,
        },
        metadata=_invoke_metadata(config),
    )
    ctx.record_model_invocation_from_result(result, prompt_id=prompt_id, prompt_alias=binding)

    output = result.get("output") or {}
    messages = output.get("messages") or []
    text = ""
    if messages:
        content = messages[0].get("content")
        text = content if isinstance(content, str) else str(content)

    return NodeOutput(
        data={
            "text": text,
            "provider": result.get("provider"),
            "usage": result.get("usage"),
            "prompt_id": prompt_id,
            # Version actually compiled + how the output contract was enforced.
            # Without this a run is unattributable: the alias may have moved
            # between executions, and a degraded enforcement mode is the usual
            # reason otherwise-identical runs produce different-shaped output.
            "prompt_diagnostics": _prompt_diagnostics(result),
        },
    )
