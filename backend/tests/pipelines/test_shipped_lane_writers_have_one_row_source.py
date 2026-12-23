"""No shipped body feeds a lane writer from two upstream steps without naming one.

``update-asset-metadata`` (segments grain, ``itemsSourcePath``) reads its rows from the
primary source's output. The routed lower-third wired both the step that merged the on-screen
names and the step that built the lane rows into one writer, so the writer took the label-only
rows of the first and never saw the ``participants`` and ``headline`` of the second.
PIPE_052 refuses that shape. This runs the rule over every version of every shipped body.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import validate_graph

_PIPELINES = Path(__file__).resolve().parents[3] / "extensions/templates/resources/pipelines"
_BODIES = sorted(_PIPELINES.glob("*/*/body.json"))


def _graph(path: Path) -> tuple[list[NodeConfig], list[EdgeConfig]]:
    body = json.loads(path.read_text())
    nodes = [
        NodeConfig(
            instance_id=raw["instanceId"],
            node_type=raw["nodeType"],
            alias=raw["alias"],
            category=NodeCategory.FLOW,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration=raw.get("configuration") or {},
            version=raw["version"],
        )
        for raw in body["nodes"]
    ]
    edges = [
        EdgeConfig(
            id=e["id"],
            source=e["source"],
            source_handle=e["sourceHandle"],
            target=e["target"],
            target_handle=e["targetHandle"],
            data_type=e.get("dataType", "any"),
            is_primary=e.get("isPrimary", True),
        )
        for e in body["edges"]
    ]
    return nodes, edges


def test_the_shipped_bodies_are_found() -> None:
    assert len(_BODIES) > 40


@pytest.mark.parametrize("path", _BODIES, ids=lambda p: f"{p.parent.parent.name}@{p.parent.name}")
def test_every_lane_writer_has_one_row_source(path: Path) -> None:
    nodes, edges = _graph(path)
    problems = [e.message for e in validate_graph(nodes, edges).errors if e.code == "PIPE_052"]
    assert problems == []
