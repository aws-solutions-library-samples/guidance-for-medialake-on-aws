"""The block contract: what makes a saved subgraph placeable.

The fixture is the shipped async-job shape — submit → wait → collect — which is
the block that recurs most in the catalog.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from nodes.domain.blocks import (
    Block,
    BlockEdge,
    BlockMember,
    BlockOrigin,
    derive_ports,
    rebase_positions,
)


def member(mid: str, alias: str, node_type: str = "wait-for-async-job", **cfg) -> BlockMember:
    return BlockMember(
        member_id=mid,
        node_type=node_type,
        version="1.0.0",
        alias=alias,
        label=alias.replace("_", " ").title(),
        position={"x": 100.0, "y": 50.0},
        configuration=cfg,
    )


TRIO = [
    member("m1", "align_submit", "align-words-submit", words="{{nodes.transcribe.output.words}}"),
    member("m2", "wait_align", job_id="{{nodes.align_submit.output.job_id}}"),
    member("m3", "align_words", "align-words", job="{{nodes.wait_align.output.job}}"),
]
EDGES = [
    BlockEdge(source="m1", source_handle="job", target="m2", target_handle="job"),
    BlockEdge(source="m2", source_handle="result", target="m3", target_handle="job"),
]


def block(**over) -> Block:
    base = {
        "block_id": "async-align-abc12345",
        "name": "Async align",
        "members": TRIO,
        "edges": EDGES,
    }
    base.update(over)
    return Block(**base)


class TestInvariants:
    def test_a_coherent_subgraph_is_accepted(self) -> None:
        b = block()
        assert b.origin is BlockOrigin.TENANT and b.is_mutable

    def test_one_node_is_a_preset_not_a_block(self) -> None:
        with pytest.raises(ValidationError, match="at least 2 members"):
            block(members=[TRIO[0]], edges=[])

    def test_member_aliases_must_be_unique(self) -> None:
        dup = [TRIO[0], member("m9", "align_submit")]
        with pytest.raises(ValidationError, match="duplicated: \\['align_submit'\\]"):
            block(members=dup, edges=[])

    def test_an_edge_may_not_leave_the_block(self) -> None:
        stray = [
            *EDGES,
            BlockEdge(source="m3", source_handle="out", target="ELSEWHERE", target_handle="in"),
        ]
        with pytest.raises(ValidationError, match="leaves the block"):
            block(edges=stray)

    def test_an_alias_must_be_lower_snake(self) -> None:
        with pytest.raises(ValidationError, match="lower-snake"):
            member("m", "Align Submit")

    def test_a_name_is_required_and_capped(self) -> None:
        with pytest.raises(ValidationError, match="needs a name"):
            block(name="   ")
        with pytest.raises(ValidationError, match="cap 80"):
            block(name="x" * 81)


class TestReferences:
    """The coupling a block exists to carry, separated from what it expects upstream."""

    def test_internal_references_are_the_ones_between_members(self) -> None:
        assert block().internal_references() == {"align_submit", "wait_align"}

    def test_external_references_are_what_the_block_needs_from_upstream(self) -> None:
        assert block().external_references() == {"transcribe"}


class TestDerivedPorts:
    def handles(self, node_type: str, version: str):
        table = {
            "align-words-submit": (
                [{"name": "words", "kinds": ["data"], "label": "Words"}],
                [
                    {"name": "job", "kinds": ["job"], "label": "Job"},
                    {"name": "failure", "kinds": ["error"]},
                ],
            ),
            "wait-for-async-job": (
                [{"name": "job", "kinds": ["job"]}, {"name": "start", "kinds": ["trigger"]}],
                [{"name": "result", "kinds": ["data"]}],
            ),
            "align-words": (
                [{"name": "job", "kinds": ["data"]}],
                [
                    {"name": "aligned", "kinds": ["data"], "label": "Aligned"},
                    {"name": "failure", "kinds": ["error"]},
                ],
            ),
        }
        return table[node_type]

    def test_needs_are_the_unconnected_inputs_and_gives_the_unconnected_outputs(self) -> None:
        needs, gives = derive_ports(TRIO, EDGES, self.handles)
        assert [(p.member_id, p.handle) for p in needs] == [("m1", "words")]
        assert [(p.member_id, p.handle, p.label) for p in gives] == [("m3", "aligned", "Aligned")]

    def test_error_outputs_and_trigger_inputs_are_never_ports(self) -> None:
        needs, gives = derive_ports(TRIO, EDGES, self.handles)
        assert all("error" not in p.kinds for p in gives)
        assert all("trigger" not in p.kinds for p in needs)

    def test_with_no_edges_every_handle_is_a_port(self) -> None:
        needs, gives = derive_ports(TRIO, [], self.handles)
        assert len(needs) == 3  # words, job, job — trigger excluded
        assert len(gives) == 3  # job, result, aligned — failures excluded


class TestRebase:
    def test_top_left_member_lands_at_the_origin(self) -> None:
        members = [
            member("a", "a").model_copy(update={"position": {"x": 300.0, "y": 120.0}}),
            member("b", "b").model_copy(update={"position": {"x": 540.0, "y": 80.0}}),
        ]
        rebased = rebase_positions(members)
        assert [m.position for m in rebased] == [{"x": 0.0, "y": 40.0}, {"x": 240.0, "y": 0.0}]

    def test_relative_layout_is_preserved(self) -> None:
        rebased = rebase_positions(TRIO)
        assert all(m.position == {"x": 0.0, "y": 0.0} for m in rebased)


class TestPresets:
    def test_a_preset_can_reference_a_node_preset_and_overlay_settings(self) -> None:
        from nodes.domain.blocks import BlockPreset

        p = BlockPreset.model_validate(
            {
                "preset_id": "interview",
                "name": "Interview",
                "members": {
                    "m2": {
                        "node_preset": {"preset_id": "interview-diarized", "version": "1.0.0"},
                        "configuration": {"language": "en-US"},
                    }
                },
            }
        )
        assert p.members["m2"].node_preset.preset_id == "interview-diarized"
        assert block(presets=[p]).presets[0].preset_id == "interview"

    def test_preset_values_may_not_be_wiring(self) -> None:
        from nodes.domain.blocks import BlockPresetMember

        with pytest.raises(ValidationError, match="wiring is not a setting"):
            BlockPresetMember(configuration={"assetId": "{{nodes.manual_trigger.output.asset_id}}"})

    def test_a_preset_may_only_name_members_of_the_block(self) -> None:
        with pytest.raises(ValidationError, match="not in the block"):
            block(presets=[{"preset_id": "x", "name": "X", "members": {"nope": {}}}])

    def test_preset_ids_are_unique(self) -> None:
        with pytest.raises(ValidationError, match="unique"):
            block(presets=[{"preset_id": "x", "name": "A"}, {"preset_id": "x", "name": "B"}])
