"""Property-based tests for wave parallelism safety.

Every node in wave N has all dependencies in waves 0..N-1;
no intra-wave dependencies.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.models import EdgeConfig, NodeCategory, NodeConfig
from infra.sfn_generator import SfnDefinitionGenerator


def _make_node(instance_id: str, alias: str) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-action",
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern="lambda",
    )


def _make_edge(source: str, target: str) -> EdgeConfig:
    return EdgeConfig(
        id=f"e-{source}-{target}",
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type="any",
    )


class TestWaveParallelismSafety:
    """Wave Parallelism Safety."""

    @settings(max_examples=100, deadline=None)
    @given(
        chain_length=st.integers(min_value=2, max_value=6),
    )
    def test_linear_chain_produces_single_node_waves(self, chain_length):
        """

        A linear chain A→B→C should produce waves [[A], [B], [C]].
        """
        nodes = [_make_node(f"n{i}", f"step_{i}") for i in range(chain_length)]
        edges = [_make_edge(f"n{i}", f"n{i + 1}") for i in range(chain_length - 1)]

        gen = SfnDefinitionGenerator()
        waves = gen.detect_waves(nodes, edges)

        assert len(waves) == chain_length
        for wave in waves:
            assert len(wave) == 1

    @settings(max_examples=100, deadline=None)
    @given(
        parallel_count=st.integers(min_value=2, max_value=5),
    )
    def test_independent_nodes_in_same_wave(self, parallel_count):
        """

        Independent nodes (no edges between them) should be in the same wave.
        """
        nodes = [_make_node(f"n{i}", f"step_{i}") for i in range(parallel_count)]
        edges: list[EdgeConfig] = []  # No edges = all independent

        gen = SfnDefinitionGenerator()
        waves = gen.detect_waves(nodes, edges)

        assert len(waves) == 1
        assert len(waves[0]) == parallel_count

    @settings(max_examples=100, deadline=None)
    @given(
        fan_out=st.integers(min_value=2, max_value=4),
    )
    def test_no_intra_wave_dependencies(self, fan_out):
        """

        No node in wave N depends on another node in wave N.
        """
        # Diamond: A → [B1, B2, ...] → C
        root = _make_node("root", "root")
        middle = [_make_node(f"m{i}", f"middle_{i}") for i in range(fan_out)]
        sink = _make_node("sink", "sink")

        edges = [_make_edge("root", f"m{i}") for i in range(fan_out)]
        edges += [_make_edge(f"m{i}", "sink") for i in range(fan_out)]

        all_nodes = [root] + middle + [sink]

        gen = SfnDefinitionGenerator()
        waves = gen.detect_waves(all_nodes, edges)

        # Build dependency map
        deps: dict[str, set[str]] = {n.instance_id: set() for n in all_nodes}
        for e in edges:
            deps[e.target].add(e.source)

        # Verify no intra-wave dependencies
        for wave in waves:
            wave_ids = {n.instance_id for n in wave}
            for node in wave:
                intra_deps = deps[node.instance_id] & wave_ids
                assert len(intra_deps) == 0, (
                    f"Node {node.instance_id} depends on {intra_deps} in same wave"
                )
