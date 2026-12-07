"""``domain.exclusive_outputs`` must match what the nodes actually do.

The registry stands in for a manifest field that released node versions cannot
gain (their manifests are immutable). These tests read every version of every node
package and fail when the registry drifts from the routing keys a handler emits or
from the outputs its manifest declares.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from domain.exclusive_outputs import EXCLUSIVE_OUTPUTS, PASSTHROUGH_OUTPUTS, routed_exclusive_ids
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig

_NODES = Path(__file__).resolve().parents[4] / "extensions" / "nodes"
#: Routes too, through its own dynamic-output compile path.
_SELF_ROUTING = {"conditional-branch"}


def _versions(node_type: str) -> list[Path]:
    found = [p for p in (_NODES / node_type).iterdir() if (p / "node-manifest.json").is_file()]
    return sorted(found, key=lambda p: tuple(int(x) for x in p.name.split(".") if x.isdigit()))


def _handler_routing(handler: Path) -> tuple[set[str], int, int]:
    """(routing_key literals, NodeOutput(...) calls, calls that pass routing_key)."""
    tree = ast.parse(handler.read_text())
    keys: set[str] = set()
    outputs = with_key = 0
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "id", getattr(call.func, "attr", ""))
        if name != "NodeOutput":
            continue
        outputs += 1
        for kw in call.keywords:
            if kw.arg == "routing_key":
                with_key += 1
                if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    keys.add(kw.value.value)
    return keys, outputs, with_key


def _routing_node_types() -> set[str]:
    found: set[str] = set()
    for handler in _NODES.glob("*/*/src/handler.py"):
        if "routing_key=" in handler.read_text():
            found.add(handler.parents[2].name)
    return found


def test_every_routing_node_is_registered() -> None:
    assert _routing_node_types() - _SELF_ROUTING == set(EXCLUSIVE_OUTPUTS)


@pytest.mark.parametrize("node_type", sorted(EXCLUSIVE_OUTPUTS))
def test_every_version_matches_the_registry(node_type: str) -> None:
    versions = _versions(node_type)
    assert versions, f"no released versions of {node_type}"
    plain = PASSTHROUGH_OUTPUTS.get(node_type, frozenset())
    seen: set[str] = set()
    for version in versions:
        manifest = json.loads((version / "node-manifest.json").read_text())
        assert manifest["execution_pattern"] == "lambda", version
        outputs = {
            o["name"]
            for o in manifest["connections"]["outputs"]
            if "error" not in (o.get("kinds") or [])
        }
        outcomes = outputs - plain
        # A later version may add outcomes (or, with a plain output, drop some); every
        # version routes on a subset of the registry, and each handler on exactly its
        # outcomes.
        assert outcomes <= EXCLUSIVE_OUTPUTS[node_type], f"{version}: manifest outputs {outputs}"
        keys, calls, with_key = _handler_routing(version / "src" / "handler.py")
        assert keys == outcomes, f"{version}: handler routes {keys}, manifest {outcomes}"
        seen |= outcomes
        if version == versions[-1] and not plain:
            assert outcomes == EXCLUSIVE_OUTPUTS[node_type], f"{version}: newest {outcomes}"
        # Every successful return names its outcome; a missing routed_to would
        # fail the compiled Choice with States.Runtime. Only a version with a plain
        # output may return without one (that step is never wired as a router).
        if not (outputs & plain):
            assert calls == with_key, (
                f"{version}: {calls - with_key} NodeOutput without routing_key"
            )
    assert seen == EXCLUSIVE_OUTPUTS[node_type], f"versions together route {seen}"


def _node(instance_id: str, node_type: str = "test-node") -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=instance_id,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
    )


def _edge(source: str, target: str, handle: str) -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}-{handle}-{target}",
        source=source,
        source_handle=handle,
        target=target,
        target_handle="in",
        data_type="any",
    )


def test_routed_only_when_an_outcome_is_wired() -> None:
    nodes = [_node("t", "tmdb-lookup"), _node("x"), _node("w", "send-webhook")]
    assert routed_exclusive_ids(nodes, [_edge("t", "x", "match")]) == {"t"}
    assert routed_exclusive_ids(nodes, [_edge("t", "x", "failure")]) == set()
    assert routed_exclusive_ids(nodes, []) == set()
