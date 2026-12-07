"""A required parameter left unset runs with the default the node's manifest declares.

Found on a test deployment: an analyze-image node added by the assistant had no ``model`` in its saved
configuration, and every run failed "analyze-image: 'model' config field is required"
although the node declares a default model.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from medialake_node_core import node_manifest
from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler

MODEL = {"kind": "providerModel", "providerId": "bedrock", "providerModelId": "m-1"}


@pytest.fixture()
def manifest(tmp_path, monkeypatch):
    def write(parameters: list[dict[str, Any]]) -> None:
        path = tmp_path / "node-manifest.json"
        path.write_text(json.dumps({"parameters": parameters}))
        monkeypatch.setenv("NODE_MANIFEST_PATH", str(path))
        node_manifest.load_node_manifest.cache_clear()

    yield write
    node_manifest.load_node_manifest.cache_clear()


def _run(base_event, lambda_context, config: dict[str, Any]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    base_event["context"]["config"] = config

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
        seen.update(ctx.config)
        return NodeOutput(data={}, routing_key="done")

    execute(base_event, lambda_context)
    return seen


def test_an_unset_required_parameter_gets_its_declared_default(
    s3_client, base_event, lambda_context, manifest
) -> None:
    manifest([{"name": "model", "required": True, "default": MODEL}])
    assert _run(base_event, lambda_context, {"maxTokens": 10})["model"] == MODEL
    # null and "" are unset too (a cleared field in the form saves one of these).
    assert _run(base_event, lambda_context, {"model": None})["model"] == MODEL
    assert _run(base_event, lambda_context, {"model": ""})["model"] == MODEL


def test_an_explicit_value_wins_even_when_falsy(
    s3_client, base_event, lambda_context, manifest
) -> None:
    manifest(
        [
            {"name": "model", "required": True, "default": MODEL},
            {"name": "count", "required": True, "default": 5},
            {"name": "on", "required": True, "default": True},
        ]
    )
    other = {"kind": "alias", "aliasId": "a-1"}
    seen = _run(base_event, lambda_context, {"model": other, "count": 0, "on": False})
    assert (seen["model"], seen["count"], seen["on"]) == (other, 0, False)


def test_optional_and_conditional_parameters_are_left_alone(
    s3_client, base_event, lambda_context, manifest
) -> None:
    manifest(
        [
            {"name": "style", "default": "short"},
            {
                "name": "sourcePath",
                "required": True,
                "default": "x",
                "visible_when": {"field": "grain", "equals": "asset"},
            },
        ]
    )
    seen = _run(base_event, lambda_context, {})
    assert "style" not in seen and "sourcePath" not in seen


def test_no_manifest_changes_nothing(s3_client, base_event, lambda_context, monkeypatch) -> None:
    monkeypatch.setenv("NODE_MANIFEST_PATH", "/nonexistent/node-manifest.json")
    monkeypatch.delenv("LAMBDA_TASK_ROOT", raising=False)
    monkeypatch.chdir("/")
    node_manifest.load_node_manifest.cache_clear()
    try:
        assert _run(base_event, lambda_context, {"a": 1}) == {"a": 1}
    finally:
        node_manifest.load_node_manifest.cache_clear()


def test_defaults_are_copies(manifest) -> None:
    manifest([{"name": "model", "required": True, "default": MODEL}])
    node_manifest.required_parameter_defaults()["model"]["providerModelId"] = "changed"
    assert node_manifest.required_parameter_defaults()["model"] == MODEL
