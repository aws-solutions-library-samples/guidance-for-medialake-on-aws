"""Two shipped templates resolve their bindings against what their nodes really output.

* ``product-shot-enrichment``: every ``{{nodes.image_metadata.output.*}}`` path is declared
  in ``image-metadata``'s output schema, and every prompt variable ``analyze-text`` sends
  resolves to text (the prompt declares them ``type: text``), both for a fully read image
  and for the fallback output with no measured facts. A run with no ``instructions`` on the
  trigger still resolves.
* ``analysis-audio-pipeline``: a source with no audio (``audio-normalize`` answers
  ``normalized: null``) resolves the register step's config and the step skips, instead of
  failing on an unresolved reference.

The real middleware resolver is used, against a fake run store.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_LAYER = _REPO / "layers" / "node-middleware-python" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from medialake_node_core.node_variable_resolver import (  # noqa: E402
    resolve_node_variables,
)

_PIPELINES = _REPO / "extensions" / "templates" / "resources" / "pipelines"
_NODES = _REPO / "extensions" / "nodes"
_REF = re.compile(r"\{\{nodes\.([a-z0-9_]+)\.output\.([A-Za-z0-9_.\[\]-]+)")


def _body(name: str) -> dict[str, Any]:
    return json.loads((_PIPELINES / name / "1.0.0" / "body.json").read_text())


def _node(body: dict[str, Any], alias: str) -> dict[str, Any]:
    return next(n for n in body["nodes"] if n["alias"] == alias)


class _Store:
    """``s3_helpers`` for the resolver: each node's ``output.json`` by instance id."""

    def __init__(self, outputs: dict[str, Any]):
        self.outputs = outputs

    def node_output_uri(self, instance_id: str) -> str:
        return f"s3://run/exec/nodes/{instance_id}/output.json"

    def get_json(self, uri: str) -> Any:
        instance_id = uri.split("/nodes/")[1].split("/")[0]
        if instance_id not in self.outputs:
            raise FileNotFoundError(uri)
        return {"data": self.outputs[instance_id]}


def _resolve(body: dict[str, Any], config: dict[str, Any], outputs: dict[str, Any]) -> dict:
    aliases = {n["alias"]: n["instanceId"] for n in body["nodes"]}
    by_instance = {aliases[alias]: data for alias, data in outputs.items()}
    return resolve_node_variables(
        config,
        aliases=aliases,
        execution_prefix="exec/",
        s3_helpers=_Store(by_instance),
        logger=MagicMock(),
    )


# ---------------------------------------------------------------------------
# product-shot-enrichment
# ---------------------------------------------------------------------------

_TRIGGER = {
    "schema": "trigger-output/3",
    "assetId": "a-1",
    "subject": {"assetId": "a-1"},
    "params": {},
}
_IMAGE_READ = {
    "asset_id": "a-1",
    "source_uri": "s3://b/a-1.jpg",
    "technical": {
        "width": 1200,
        "height": 800,
        "bands": 3,
        "has_alpha": False,
        "interpretation": "srgb",
        "n_pages": 1,
        "xdpi": 72,
        "ydpi": 72,
    },
    "descriptive": {"exif": {}, "iptc_present": False, "xmp_present": False},
}
#: The node's own fallback when no reader could measure the file (``metadata_available``).
_IMAGE_FALLBACK = {
    "asset_id": "a-1",
    "source_uri": "s3://b/a-1.jpg",
    "technical": {"mediaType": "image", "metadata_available": False},
    "descriptive": {},
}


def _declared_paths(node_type: str) -> set[str]:
    manifest = json.loads((_NODES / node_type / "1.0.0" / "node-manifest.json").read_text())
    return {
        field["path"]
        for output in manifest["connections"]["outputs"]
        for field in output.get("output_schema") or []
    }


def _prompt_text_variables() -> set[str]:
    path = _REPO / "extensions/templates/resources/prompts/product-shot-description/1.0.0/body.yaml"
    variables = yaml.safe_load(path.read_text())["draft"]["variables"]
    return {v["name"] for v in variables if v["type"] == "text"}


def test_every_image_metadata_reference_is_a_declared_output() -> None:
    body = _body("product-shot-enrichment")
    declared = _declared_paths("image-metadata")
    used = {path for alias, path in _REF.findall(json.dumps(body)) if alias == "image_metadata"}
    assert used, "the template reads image-metadata's output"
    assert used <= declared, f"not declared by image-metadata: {sorted(used - declared)}"


@pytest.mark.parametrize("image", [_IMAGE_READ, _IMAGE_FALLBACK], ids=["read", "fallback"])
@pytest.mark.parametrize(
    "params", [{}, {"instructions": "warm tone"}], ids=["no-instructions", "instructions"]
)
def test_every_prompt_variable_resolves_to_text(image, params) -> None:
    body = _body("product-shot-enrichment")
    config = _node(body, "generate_description")["configuration"]
    trigger = {**_TRIGGER, "params": params}
    resolved = _resolve(body, config, {"manual_trigger": trigger, "image_metadata": image})
    variables = resolved["variables"]
    assert set(variables) <= _prompt_text_variables()
    for name, value in variables.items():
        assert isinstance(value, str), f"{name} resolved to {type(value).__name__}, not text"
    assert variables["instructions"] == params.get("instructions", "")
    if image is _IMAGE_READ:
        assert "1200" in variables["image_metadata"] and "800" in variables["image_metadata"]


# ---------------------------------------------------------------------------
# analysis-audio-pipeline
# ---------------------------------------------------------------------------

_SILENT = {
    "asset_id": "a-silent",
    "source_uri": "s3://b/silent.mp4",
    "source_representation_id": "r-src",
    "normalized": None,
    "asr_derivative": None,
    "analysis_profile": None,
    "skipped": {"reason": "no_audio_stream", "detail": "no audio"},
}
_PRESIGNED = {
    "uri": "https://x",
    "representation_id": "r-src",
    "asset_id": "a-silent",
    "version_id": "v1",
}


def test_a_silent_source_resolves_and_the_register_step_skips() -> None:
    body = _body("analysis-audio-pipeline")
    register = _node(body, "register_analysis")
    config = _resolve(
        body,
        register["configuration"],
        {"audio_normalize": _SILENT, "resolve_audio": _PRESIGNED},
    )
    assert config["outputComponents"] is None

    handler_dir = _NODES / "representation-register" / "1.0.0" / "src"
    sys.path.insert(0, str(handler_dir))
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("_rr_handler", handler_dir / "handler.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(handler_dir))
    from node_middleware import NodeContext, NodeInput

    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p1",
        execution_id="e1",
        correlation_id="c1",
        node_id="representation-register",
        instance_id=register["instanceId"],
        version="1.0.0",
        config=config,
        logger=MagicMock(),
    )
    out = module.handler.__wrapped__(ctx, NodeInput(data=_SILENT))
    assert out.data["status"] == "skipped_no_components"
