"""Unit tests for the generate-text node handler (1.0.0).

Verifies the node delegates generation to the **Models Service** (``ctx.models``):
it invokes the model with the tagged model reference and a prompt referenced by
**id** (compiled by the Models Service via the Prompt Service), interpolates
prompt slot values against upstream data, and returns the assistant text — and
never imports a provider SDK.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from handler import handler
from node_middleware import NodeContext, NodeInput


class FakeModels:
    """Stub Models client recording invoke calls and replaying a response."""

    def __init__(self, response: dict[str, Any]) -> None:
        self._response = response
        self.invoke_calls: list[dict[str, Any]] = []

    def invoke(
        self,
        *,
        model: Any,
        input: dict[str, Any],
        mode: str,
        prompt: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.invoke_calls.append(
            {"model": model, "input": input, "mode": mode, "prompt": prompt, "metadata": metadata},
        )
        return self._response


_DIRECT_REF = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "anthropic.claude-3-5-sonnet-20240620-v1:0",
}


def _make_ctx(
    models: FakeModels, *, config_overrides: dict[str, Any] | None = None
) -> NodeContext:
    config: dict[str, Any] = {
        "model": dict(_DIRECT_REF),
        "prompt": {"promptId": "p_writer", "range": "^1"},
        "variables": {"topic": "{{brief.topic}}", "tone": "formal"},
    }
    if config_overrides:
        config.update(config_overrides)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="generate-text",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        models=models,
        logger=logging.getLogger("test-generate-text"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


def _ok_response(text: str = "Here is the drafted copy.") -> dict[str, Any]:
    return {
        "output": {"messages": [{"role": "assistant", "content": text}]},
        "provider": {
            "id": "bedrock",
            "modelId": "anthropic.claude-3-5-sonnet-20240620-v1:0",
        },
        "usage": {"inputTokens": 50, "outputTokens": 300},
    }


def test_invokes_with_prompt_id_and_returns_text() -> None:
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models)

    out = handler.__wrapped__(
        ctx, NodeInput(data={"brief": {"topic": "launch announcement"}})
    )

    assert len(models.invoke_calls) == 1
    call = models.invoke_calls[0]
    assert call["mode"] == "chat"
    assert call["model"] == _DIRECT_REF
    assert call["prompt"]["promptRef"] == {
        "promptId": "p_writer",
        "range": "^1",
    }
    assert call["prompt"]["variables"]["topic"] == "launch announcement"
    assert call["prompt"]["variables"]["tone"] == "formal"

    assert out.data["text"] == "Here is the drafted copy."
    assert out.data["prompt_id"] == "p_writer"
    assert out.data["usage"]["outputTokens"] == 300


def test_no_slots_passes_upstream_data_through() -> None:
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, config_overrides={"variables": {}})

    payload = {"instruction": "rewrite", "draft": "old text"}
    handler.__wrapped__(ctx, NodeInput(data=payload))

    assert models.invoke_calls[0]["prompt"]["variables"] == payload


def test_never_sends_the_v2_slots_key() -> None:
    """``PromptRefSchema`` is ``.strict()``: ``slots`` is a 422, not a drop (v3 is ``variables``)."""
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models)

    handler.__wrapped__(ctx, NodeInput(data={"brief": {"topic": "x"}}))

    assert "slots" not in models.invoke_calls[0]["prompt"]
    assert set(models.invoke_calls[0]["prompt"]) == {"type", "promptRef", "variables"}


def test_sends_no_messages_so_the_prompt_owns_every_turn() -> None:
    """A compiled prompt supplies all content; ``input.messages`` is ignored.

    An empty array would also fail the request schema's ``.min(1)``, so the key
    must be absent rather than empty.
    """
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models)

    handler.__wrapped__(ctx, NodeInput(data={}))

    assert models.invoke_calls[0]["input"] == {}


def test_surfaces_prompt_attribution_diagnostics() -> None:
    """A run must be attributable to a version and an enforcement outcome."""
    response = _ok_response()
    response["diagnostics"] = {
        "promptId": "p_writer",
        "promptVersion": "7.0.0",
        "enforcementMode": "prompt_instructed",
        "enforcementRequested": "native_structured_output",
        "enforcementDegraded": True,
        "redactedSlots": ["author_email"],
        # Transport detail — deliberately not surfaced on node output.
        "estimatedPromptTokens": 812,
    }
    ctx = _make_ctx(FakeModels(response))

    out = handler.__wrapped__(ctx, NodeInput(data={}))

    assert out.data["prompt_diagnostics"] == {
        "promptVersion": "7.0.0",
        "enforcementMode": "prompt_instructed",
        "enforcementRequested": "native_structured_output",
        "enforcementDegraded": True,
        "redactedSlots": ["author_email"],
    }


def test_missing_diagnostics_yields_an_empty_block() -> None:
    ctx = _make_ctx(FakeModels(_ok_response()))
    out = handler.__wrapped__(ctx, NodeInput(data={}))
    assert out.data["prompt_diagnostics"] == {}


def test_missing_model_raises() -> None:
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, config_overrides={"model": ""})

    with pytest.raises(ValueError, match="model"):
        handler.__wrapped__(ctx, NodeInput(data={}))
    assert models.invoke_calls == []


def test_missing_prompt_id_raises() -> None:
    models = FakeModels(_ok_response())
    ctx = _make_ctx(models, config_overrides={"prompt": {"range": "^1"}})

    with pytest.raises(ValueError, match="promptId"):
        handler.__wrapped__(ctx, NodeInput(data={}))
    assert models.invoke_calls == []


def test_handler_has_no_provider_sdk_usage() -> None:
    """The node must route through the Models Service, not a provider SDK."""
    source = (Path(__file__).resolve().parents[1] / "src" / "handler.py").read_text()
    assert "boto3" not in source
    assert "bedrock" not in source.lower()


def test_the_manifest_declares_this_version() -> None:
    import json

    manifest = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
    assert manifest["version"] == "1.0.0"


def test_the_default_model_is_an_active_bedrock_model() -> None:
    """The default is not Claude 3.5 Sonnet (20240620), which Bedrock shut down:
    a default on it fails every call that does not set a model."""
    import json

    manifest = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
    model = next(p for p in manifest["parameters"] if p["name"] == "model")
    assert model["default"] == {
        "kind": "providerModel",
        "providerId": "bedrock",
        "providerModelId": "anthropic.claude-sonnet-5-5",
    }
