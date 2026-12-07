"""``domain.native_controls`` must classify nodes exactly like the ASL compiler."""

from __future__ import annotations

import itertools

import pytest
from domain.models import ExecutionPattern, NodeCategory, NodeConfig
from domain.native_controls import is_native_control, resolve_through_controls
from infra.sfn_generator import _state_kind


@pytest.mark.parametrize(
    ("category", "pattern", "node_type", "flow_type"),
    list(
        itertools.product(
            list(NodeCategory),
            [p for p in ExecutionPattern if p != ExecutionPattern.EVENTBRIDGE],
            ["delay", "conditional-branch", "map-items", "send-email"],
            [None, "wait", "pass", "parallel", "map", "bogus"],
        )
    ),
)
def test_matches_compiler_state_kind(category, pattern, node_type, flow_type) -> None:
    config = {"flow_type": flow_type} if flow_type else {}
    if node_type == "map-items":
        config["processor"] = {"node_instance_id": "p"}
    node = NodeConfig(
        instance_id="n",
        node_type=node_type,
        alias="n",
        category=category,
        execution_pattern=pattern,
        configuration=config,
    )
    assert is_native_control(node) == (_state_kind(node) == "flow")


def test_resolve_keeps_order_and_dedupes() -> None:
    inbound = {"c": ["a", "d", "b"], "d": ["b", "a"], "a": [], "b": []}
    assert resolve_through_controls(inbound, {"d"})["c"] == ["a", "b"]


def test_resolve_control_without_sources_contributes_nothing() -> None:
    assert resolve_through_controls({"c": ["d"], "d": []}, {"d"})["c"] == []
