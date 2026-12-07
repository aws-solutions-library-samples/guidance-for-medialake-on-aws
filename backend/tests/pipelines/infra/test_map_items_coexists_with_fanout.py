"""A ``map-items`` node must not cost the pipeline its fan-outs.

## The defect this pins

The compiler has two emission strategies. Independent nodes normally become **waves** —
one synthetic ``Parallel`` per wave, one branch per node — which is how a node with several
outbound edges gets all of its successors. When it cannot use waves it falls back to
**sequential** emission, where every state has exactly one ``Next``.

Any ``map-items`` node used to force sequential emission for the WHOLE pipeline, because
its three-state chain (prepare → Map → finalize) cannot live inside a ``Parallel`` branch:
its ``Catch`` routes to a top-level ``Handle_{id}_Error`` and ASL only allows a Catch inside
a branch to target a state within that branch.

The consequence was silent and total. A pipeline with a Map lost every fan-out it had —
each such node kept one successor and ORPHANED the rest, producing a definition
``CreateStateMachine`` rejects with ``MISSING_TRANSITION_TARGET``. Two shipped templates
failed exactly that way, with the three-way fan-out at ``n_cluster`` leaving
``speaker_channels`` and ``voice_index_prep`` unreachable, while the SAME fan-out compiled
correctly in the template that had no Map.

The fix keeps waves and gives every map-items node a wave to itself
(``_isolate_map_items``), so the chain stays top-level and everything else keeps its
``Parallel``.

## What is asserted here rather than in the reachability test

``test_shipped_pipelines_compile_reachable.py`` proves the shipped templates compile
reachable, which is the outcome. These rows pin the MECHANISM, so a future change that
happens to keep those templates working while re-breaking the general case is still caught:
the chain is top-level, its handler exists, unrelated nodes keep their Parallel, and a
pipeline with no Map compiles byte-identically to before.
"""

from __future__ import annotations

from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from infra.sfn_generator import SfnDefinitionGenerator, _isolate_map_items


def _node(instance_id: str, node_type: str = "echo", **config) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=instance_id.removeprefix("n_"),
        category=NodeCategory.DATA_TRANSFORMATION,
        execution_pattern=ExecutionPattern.LAMBDA,
        version="1.0.0",
        retry_policy=None,
        configuration=config or {},
    )


def _processor(instance_id: str = "n_proc") -> NodeConfig:
    """The node the Map runs per chunk. It exists only inside the ItemProcessor."""
    return _node(instance_id)


def _map_node(instance_id: str = "n_map", processor: str = "n_proc") -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="map-items",
        alias=instance_id.removeprefix("n_"),
        category=NodeCategory.DATA_TRANSFORMATION,
        execution_pattern=ExecutionPattern.LAMBDA,
        version="1.0.0",
        retry_policy=None,
        configuration={
            "execution_mode": "inline",
            "items_path": "items",
            "chunking": {"strategy": "size", "chunk_size": 1},
            "max_concurrency": 5,
            "max_iterations": 100,
            "processor": {"node_instance_id": processor},
            "failure_policy": {"mode": "fail_fast"},
            "reduce": {"strategy": "manifest"},
        },
    )


def _edge(source: str, target: str, *, primary: bool = True) -> EdgeConfig:  # noqa: ARG001
    return EdgeConfig(
        id=f"e_{source}_{target}",
        source=source,
        target=target,
        source_handle="output",
        target_handle="input",
        data_type="any",
    )


class TestIsolateMapItems:
    """The wave splitter, in isolation — pure list surgery."""

    def test_a_wave_sharing_a_map_items_node_is_split(self) -> None:
        wave = [_map_node(), _node("n_a"), _node("n_b")]

        result = _isolate_map_items([wave])

        assert [[n.instance_id for n in w] for w in result] == [["n_map"], ["n_a", "n_b"]]

    def test_a_wave_with_no_map_items_node_is_untouched(self) -> None:
        """So every pipeline without a Map compiles exactly as it did before."""
        waves = [[_node("n_a"), _node("n_b")], [_node("n_c")]]

        assert _isolate_map_items(waves) == waves

    def test_a_map_items_node_already_alone_is_untouched(self) -> None:
        waves = [[_map_node()]]

        assert _isolate_map_items(waves) == waves

    def test_two_map_items_nodes_in_one_wave_each_get_their_own(self) -> None:
        wave = [_map_node("n_map1"), _map_node("n_map2"), _node("n_a")]

        result = _isolate_map_items([wave])

        assert [[n.instance_id for n in w] for w in result] == [
            ["n_map1"],
            ["n_map2"],
            ["n_a"],
        ]

    def test_a_wave_of_only_map_items_nodes_leaves_no_empty_wave(self) -> None:
        """An empty remainder must not become a wave — `_generate_waves` would emit a
        Parallel with no branches."""
        result = _isolate_map_items([[_map_node("n_map1"), _map_node("n_map2")]])

        assert all(w for w in result)
        assert [[n.instance_id for n in w] for w in result] == [["n_map1"], ["n_map2"]]


class TestMapItemsAndFanOutTogether:
    """The compiled ASL for the shape that used to break."""

    @staticmethod
    def _compile() -> dict:
        """A Map, then a node that fans out to three successors.

        This is the shipped diarization shape reduced to its essentials: before the fix the
        Map forced sequential emission and two of `n_hub`'s three successors were orphaned.
        """
        nodes = [
            _map_node(),
            # The Map's processor. It is filtered out of the top-level graph by
            # `_map_processor_ids` and appears only inside the ItemProcessor, but it must
            # EXIST and carry a Lambda or the compiler refuses the Map.
            _processor(),
            _node("n_hub"),
            _node("n_out1"),
            _node("n_out2"),
            _node("n_out3"),
        ]
        edges = [
            _edge("n_map", "n_hub"),
            _edge("n_hub", "n_out1"),
            _edge("n_hub", "n_out2", primary=False),
            _edge("n_hub", "n_out3", primary=False),
        ]
        return SfnDefinitionGenerator().generate(
            nodes=nodes,
            edges=edges,
            settings=PipelineSettings(),
            lambda_arns={
                n.alias: f"arn:aws:lambda:us-east-1:1:function:pipe-{n.alias}" for n in nodes
            },
        )

    @staticmethod
    def _reachable(asl: dict) -> set[str]:
        """Every state reachable from StartAt, descending into Parallel branches."""
        states = asl["States"]
        seen: set[str] = set()
        stack = [asl["StartAt"]]
        while stack:
            name = stack.pop()
            if name in seen or name not in states:
                continue
            seen.add(name)
            state = states[name]
            for key in ("Next", "Default"):
                if state.get(key):
                    stack.append(state[key])
            for choice in state.get("Choices", []) or []:
                if choice.get("Next"):
                    stack.append(choice["Next"])
            for catch in state.get("Catch", []) or []:
                if catch.get("Next"):
                    stack.append(catch["Next"])
            for branch in state.get("Branches", []) or []:
                # A branch is its own States map; its members are reachable from the
                # Parallel, and its own internal targets resolve inside it.
                seen.update(branch["States"])
        return seen

    def test_every_state_is_reachable(self) -> None:
        """The whole point: a Map no longer costs the pipeline its fan-out."""
        asl = self._compile()

        reachable = self._reachable(asl)
        unreachable = [
            name
            for name in asl["States"]
            if name not in reachable and not name.startswith("Handle_")
        ]

        assert unreachable == []

    def test_the_three_fanout_successors_all_survive(self) -> None:
        asl = self._compile()
        reachable = self._reachable(asl)

        for alias in ("out1", "out2", "out3"):
            assert any(alias in name for name in reachable), (
                f"{alias} is unreachable — the fan-out was flattened to a single Next, "
                "which is the defect this file exists for"
            )

    def test_the_map_chain_is_top_level_not_inside_a_parallel(self) -> None:
        """Its Catch targets a top-level Fail state, and a Catch inside a Parallel branch
        may only target a state within that branch."""
        asl = self._compile()

        branch_states: set[str] = set()
        for state in asl["States"].values():
            for branch in state.get("Branches", []) or []:
                branch_states.update(branch["States"])

        map_states = [name for name, s in asl["States"].items() if s.get("Type") == "Map"]
        assert map_states, "no Map state was emitted at all"
        assert not (set(map_states) & branch_states)

    def test_the_map_chains_catch_target_exists(self) -> None:
        """A dangling Catch is what CreateStateMachine rejects with
        MISSING_TRANSITION_TARGET — the failure this whole area is about."""
        asl = self._compile()

        for name, state in asl["States"].items():
            for catch in state.get("Catch", []) or []:
                target = catch.get("Next")
                assert target in asl["States"], (
                    f"state {name!r} catches to {target!r}, which is not a top-level state"
                )

    def test_unrelated_independent_nodes_still_share_a_parallel(self) -> None:
        """The split must isolate the MAP, not abandon wave emission — otherwise the fix
        would trade one flattening for another."""
        nodes = [_node("n_root"), _node("n_a"), _node("n_b"), _map_node(), _processor()]
        edges = [
            _edge("n_root", "n_a"),
            _edge("n_root", "n_b", primary=False),
            _edge("n_a", "n_map"),
        ]
        asl = SfnDefinitionGenerator().generate(
            nodes=nodes,
            edges=edges,
            settings=PipelineSettings(),
            lambda_arns={
                n.alias: f"arn:aws:lambda:us-east-1:1:function:pipe-{n.alias}" for n in nodes
            },
        )

        parallels = [s for s in asl["States"].values() if s.get("Type") == "Parallel"]
        assert parallels, (
            "n_a and n_b are independent and should still share a synthetic Parallel; "
            "emitting everything sequentially would flatten fan-outs elsewhere"
        )


class TestNoMapMeansNoChange:
    def test_a_pipeline_without_a_map_is_unaffected(self) -> None:
        """`_isolate_map_items` returns non-Map waves by identity, so the previous
        behaviour is preserved exactly rather than reproduced."""
        waves = [[_node("n_a"), _node("n_b")], [_node("n_c")]]

        result = _isolate_map_items(waves)

        assert result is not waves  # a new list...
        assert all(a is b for a, b in zip(result, waves, strict=True))  # ...same waves
