"""Config references are validated against the graph (PIPE_024 / PIPE_025).

Both node middlewares refuse an unresolved ``{{nodes.<alias>.output.*}}`` and every
``{{prev.*}}`` at runtime, so a reference that can never resolve fails the run every
time. ``validate_graph`` refuses those at save/validate/deploy instead:

* ``{{prev.*}}`` (retired);
* an alias no node has;
* a node reading itself, or a node downstream of it;
* a Map processor's output, which is written per chunk and never as a node output.

A reference to a node that is merely not upstream (it runs in an earlier wave) is
advice (PIPE_025), not an error: shipped templates rely on it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import reference_advisories, validate_graph

_REPO = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO / "extensions" / "templates" / "resources" / "pipelines"
_NODES = _REPO / "extensions" / "nodes"


def _node(
    instance_id: str,
    alias: str,
    config: dict | None = None,
    *,
    node_type: str = "test-node",
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=config or {},
        version="1.0.0",
    )


def _edge(source: str, target: str) -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}->{target}",
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type="any",
    )


def _trigger() -> NodeConfig:
    return _node("t", "trigger", node_type="manual-trigger", category=NodeCategory.TRIGGER)


def _codes(nodes, edges, code="PIPE_024"):
    return [e for e in validate_graph(nodes, edges).errors if e.code == code]


class TestReferenceErrors:
    def test_upstream_reference_is_valid(self):
        nodes = [_trigger(), _node("a", "a"), _node("b", "b", {"x": "{{nodes.a.output.uri}}"})]
        assert _codes(nodes, [_edge("t", "a"), _edge("a", "b")]) == []

    def test_trigger_reference_is_valid(self):
        nodes = [_trigger(), _node("a", "a", {"id": "{{nodes.trigger.output.assetId}}"})]
        assert _codes(nodes, [_edge("t", "a")]) == []

    def test_unknown_alias(self):
        nodes = [_trigger(), _node("a", "a", {"x": "{{nodes.nope.output.uri}}"})]
        [error] = _codes(nodes, [_edge("t", "a")])
        assert "no node in this pipeline has alias 'nope'" in error.message
        assert error.instance_id == "a"

    def test_prev_is_refused(self):
        nodes = [_trigger(), _node("a", "a", {"x": "{{prev.output.uri}}"})]
        [error] = _codes(nodes, [_edge("t", "a")])
        assert (
            "{{prev.output.uri}}" in error.message
            and "{{nodes.<alias>.output.<path>}}" in error.message
        )

    def test_self_reference(self):
        nodes = [_trigger(), _node("a", "a", {"x": "{{nodes.a.output.uri}}"})]
        [error] = _codes(nodes, [_edge("t", "a")])
        assert "cannot read its own output" in error.message

    def test_downstream_reference(self):
        nodes = [_trigger(), _node("a", "a", {"x": "{{nodes.b.output.uri}}"}), _node("b", "b")]
        [error] = _codes(nodes, [_edge("t", "a"), _edge("a", "b")])
        assert "'b' runs after 'a'" in error.message

    def test_nested_and_embedded_references_are_found(self):
        nodes = [
            _trigger(),
            _node("a", "a", {"deep": [{"k": "prefix-{{ nodes.zzz.output.p }}-suffix"}]}),
        ]
        assert len(_codes(nodes, [_edge("t", "a")])) == 1

    def test_each_bad_alias_reported_once_per_node(self):
        nodes = [
            _trigger(),
            _node("a", "a", {"x": "{{nodes.nope.output.a}}", "y": "{{nodes.nope.output.b}}"}),
        ]
        assert len(_codes(nodes, [_edge("t", "a")])) == 1

    def test_map_processor_output_is_refused_and_processor_reads_map_ancestors(self):
        nodes = [
            _trigger(),
            _node("gen", "gen"),
            _node("map", "map", {"processor": {"node_instance_id": "proc"}}, node_type="map-items"),
            # The processor runs inside the Map: the Map's upstream is its upstream.
            _node("proc", "proc", {"items_from": "{{nodes.gen.output.items}}"}),
            _node(
                "after",
                "after",
                {"x": "{{nodes.proc.output.uri}}", "y": "{{nodes.map.output.uri}}"},
            ),
        ]
        edges = [_edge("t", "gen"), _edge("gen", "map"), _edge("map", "after")]
        errors = _codes(nodes, edges)
        assert [e.instance_id for e in errors] == ["after"]
        assert "Map processor" in errors[0].message and "'map'" in errors[0].message


class TestReferenceAdvice:
    def test_non_upstream_sibling_is_advice_not_error(self):
        # b and c are siblings: c may resolve b only if b finished first.
        nodes = [_trigger(), _node("b", "b"), _node("c", "c", {"x": "{{nodes.b.output.uri}}"})]
        edges = [_edge("t", "b"), _edge("t", "c")]
        assert _codes(nodes, edges) == []
        [advice] = reference_advisories(nodes, edges).errors
        assert advice.code == "PIPE_025" and advice.instance_id == "c"

    def test_upstream_reference_gets_no_advice(self):
        nodes = [_trigger(), _node("a", "a"), _node("b", "b", {"x": "{{nodes.a.output.uri}}"})]
        assert reference_advisories(nodes, [_edge("t", "a"), _edge("a", "b")]).errors == []


def _shipped(version_dir: Path) -> tuple[list[NodeConfig], list[EdgeConfig]]:
    body = json.loads((version_dir / "body.json").read_text())
    nodes = []
    for raw in body["nodes"]:
        manifest = json.loads(
            (_NODES / raw["nodeType"] / raw["version"] / "node-manifest.json").read_text()
        )
        nodes.append(
            NodeConfig(
                instance_id=raw["instanceId"],
                node_type=raw["nodeType"],
                alias=raw["alias"],
                category=NodeCategory(manifest["category"]),
                execution_pattern=ExecutionPattern(manifest["execution_pattern"]),
                configuration=raw.get("configuration") or {},
                version=raw["version"],
            )
        )
    edges = [
        EdgeConfig(
            id=e["id"],
            source=e["source"],
            source_handle=e["sourceHandle"],
            target=e["target"],
            target_handle=e["targetHandle"],
            data_type=e.get("dataType", "any"),
        )
        for e in body["edges"]
    ]
    return nodes, edges


def _latest_versions() -> list[Path]:
    def key(p: Path) -> tuple[int, ...]:
        return tuple(int(x) for x in p.name.split("."))

    out = []
    for resource in sorted(p for p in _PIPELINES.iterdir() if p.is_dir()):
        versions = [v for v in resource.iterdir() if v.is_dir() and (v / "body.json").is_file()]
        if versions:
            out.append(max(versions, key=key))
    return out


@pytest.mark.parametrize(
    "version_dir", _latest_versions(), ids=lambda p: f"{p.parent.name}@{p.name}"
)
def test_every_shipped_pipeline_has_resolvable_references(version_dir: Path):
    """The newest version of every shipped pipeline passes PIPE_024 — so the new
    check refuses nothing a user can install today."""
    nodes, edges = _shipped(version_dir)
    errors = [e for e in validate_graph(nodes, edges).errors if e.code == "PIPE_024"]
    assert errors == [], [e.message for e in errors]
