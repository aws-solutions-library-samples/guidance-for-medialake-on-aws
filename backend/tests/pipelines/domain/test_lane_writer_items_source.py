"""PIPE_052: a lane writer with several upstream steps names the one that feeds its rows.

A step that has more than one incoming edge reads ``inputs.data`` from its primary source
(primary edges first, then the topological order of the source). A lane writer that takes
``itemsSourcePath`` reads its rows from ``inputs.data``, so with two upstream steps the rows
came from whichever one sorted first, and the other step's rows were ignored without an error.
The rule asks for exactly one primary source whenever a lane writer has more than one.
"""

from __future__ import annotations

from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import validate_graph


def _node(instance_id: str, node_type: str, alias: str, **config) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=NodeCategory.FLOW,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=config,
    )


def _edge(source: str, target: str, *, primary: bool = False, handle: str = "output") -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}-{handle}-{target}",
        source=source,
        source_handle=handle,
        target=target,
        target_handle="upstream_result",
        data_type="any",
        is_primary=primary,
    )


def _writer(**config) -> NodeConfig:
    return _node(
        "n_writer",
        "update-asset-metadata",
        "writer",
        grain="segments",
        segmentsNamespace="editorial.interviews",
        itemsSourcePath="segment_items",
        **config,
    )


def _nodes() -> list[NodeConfig]:
    return [
        _node("n_rows", "normalize-partition", "rows"),
        _node("n_merge", "merge-onscreen-names", "merge"),
        _writer(),
    ]


def _codes(nodes: list[NodeConfig], edges: list[EdgeConfig]) -> list[str]:
    return [e.code for e in validate_graph(nodes, edges).errors if e.code == "PIPE_052"]


def test_a_writer_with_one_upstream_needs_no_primary_edge() -> None:
    assert _codes(_nodes(), [_edge("n_rows", "n_writer")]) == []


def test_two_edges_from_one_upstream_are_one_source() -> None:
    edges = [_edge("n_rows", "n_writer", handle="a"), _edge("n_rows", "n_writer", handle="b")]
    assert _codes(_nodes(), edges) == []


def test_two_upstreams_with_no_primary_edge_are_refused() -> None:
    edges = [_edge("n_merge", "n_writer"), _edge("n_rows", "n_writer")]
    assert _codes(_nodes(), edges) == ["PIPE_052"]


def test_two_upstreams_with_two_primary_edges_are_refused() -> None:
    edges = [_edge("n_merge", "n_writer", primary=True), _edge("n_rows", "n_writer", primary=True)]
    assert _codes(_nodes(), edges) == ["PIPE_052"]


def test_two_upstreams_with_one_primary_edge_are_accepted() -> None:
    edges = [_edge("n_merge", "n_writer"), _edge("n_rows", "n_writer", primary=True)]
    assert _codes(_nodes(), edges) == []


def test_a_writer_that_reads_an_artifact_has_no_items_path_to_confuse() -> None:
    nodes = _nodes()[:2] + [
        _node(
            "n_writer",
            "update-asset-metadata",
            "writer",
            grain="segments",
            segmentsNamespace="editorial.interviews",
            itemsSourceUri="{{nodes.rows.output.items_uri}}",
        )
    ]
    edges = [_edge("n_merge", "n_writer"), _edge("n_rows", "n_writer")]
    assert _codes(nodes, edges) == []
