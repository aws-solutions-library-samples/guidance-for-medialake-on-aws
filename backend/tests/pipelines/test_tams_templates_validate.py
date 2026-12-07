"""The TAMS Default Pipelines' bodies pass the validator an import runs.

The package's own tests (``backend/tests/templates/test_tams_default_pipelines.py``) check
what the pipelines claim (triggers, order, params, the batch setting). None of them ran the
deploy-time graph validator, so a ``conditional-branch`` with no edge on its mandatory
``default`` handle (PIPE_012) shipped, and the package's import failed on a test deployment with
``PIPE_VALIDATION_FAILED`` for the Default TAMS Pipeline. This file runs
``validate_pipeline_configuration`` with the shipped node manifests, as
``test_person_identity_templates.py`` does for its package.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from domain.models import EdgeConfig, NodeConfig
from domain.validation import validate_pipeline_configuration

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
_NODES = _REPO_ROOT / "extensions" / "nodes"

TEMPLATES = [("default-tams-pipeline", "1.0.0"), ("tams-webhook-pipeline", "1.0.0")]


def _body(template_id: str, version: str) -> dict[str, Any]:
    return json.loads((_PIPELINES / template_id / version / "body.json").read_text())


def _node_manifest(node_type: str, version: str) -> dict[str, Any]:
    return json.loads((_NODES / node_type / version / "node-manifest.json").read_text())


def _catalog_node_ids() -> set[str]:
    ids: set[str] = set()
    for path in _NODES.rglob("node-manifest.json"):
        node_id = json.loads(path.read_text()).get("node_id")
        if node_id:
            ids.add(str(node_id))
    return ids


def _connection(entry: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        name=entry["name"],
        types=list(entry.get("types") or ["any"]),
        # The platform model defaults `required` to True when a manifest omits it.
        required=bool(entry.get("required", True)),
        max_connections=int(entry.get("max_connections", -1)),
    )


def _dynamic(spec: dict[str, Any] | None) -> SimpleNamespace | None:
    """A manifest's ``dynamic_outputs`` (``conditional-branch``'s ``branch_*`` handles)."""
    if not spec:
        return None
    template = spec.get("output_template") or {}
    return SimpleNamespace(
        enabled=bool(spec.get("enabled")),
        static_outputs=list(spec.get("static_outputs") or []),
        output_template=SimpleNamespace(
            name_prefix=template.get("name_prefix"), types=list(template.get("types") or ["any"])
        ),
    )


def _node_definitions(body: dict[str, Any]) -> dict[str, SimpleNamespace]:
    definitions: dict[str, SimpleNamespace] = {}
    for node in body["nodes"]:
        connections = _node_manifest(node["nodeType"], node["version"]).get("connections") or {}
        definitions[node["nodeType"]] = SimpleNamespace(
            connections=SimpleNamespace(
                inputs=[_connection(i) for i in connections.get("inputs") or []],
                outputs=[_connection(o) for o in connections.get("outputs") or []],
                dynamic_outputs=_dynamic(connections.get("dynamic_outputs")),
            )
        )
    return definitions


def _configs(body: dict[str, Any]) -> tuple[list[NodeConfig], list[EdgeConfig]]:
    nodes = [
        NodeConfig(
            instance_id=n["instanceId"],
            node_type=n["nodeType"],
            alias=n["alias"],
            category=n["category"],
            execution_pattern=n.get("executionPattern", "lambda"),
            position=n.get("position", {}),
            configuration=n.get("configuration", {}),
            retry_policy=None,
            version=n.get("version"),
        )
        for n in body["nodes"]
    ]
    edges = [
        EdgeConfig(
            id=e["id"],
            source=e["source"],
            source_handle=e.get("sourceHandle", "") or "",
            target=e["target"],
            target_handle=e.get("targetHandle", "") or "",
            data_type=e.get("dataType", "any"),
            is_primary=e.get("isPrimary", False),
        )
        for e in body["edges"]
    ]
    return nodes, edges


@pytest.mark.parametrize(("template_id", "version"), TEMPLATES)
def test_the_graph_passes_the_real_deploy_validator(template_id: str, version: str) -> None:
    body = _body(template_id, version)
    nodes, edges = _configs(body)
    result = validate_pipeline_configuration(
        nodes,
        edges,
        template_id,
        node_definitions=_node_definitions(body),
        known_node_types=_catalog_node_ids(),
    )
    assert result.is_valid, [f"{e.code}: {e.message}" for e in result.errors]
