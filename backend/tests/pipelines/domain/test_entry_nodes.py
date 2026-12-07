"""Entry-node derivation and the deploy-time subject-reachability gate.

This module shipped with no tests at all, which is how a real bug survived in it:
``assert_subject_satisfiable`` read ``consumes`` with ``getattr`` only, and the
deploy worker passes ``_NodeDefEntry`` — a ``dict`` subclass whose sole attribute
is ``connections``. So the requirement evaluated to ``None`` for every node and the
gate never fired once. A deploy-time guard that cannot fail is worse than no guard,
because it reads as coverage.

``TestBothDefinitionShapes`` is the regression: the same graph must be refused
whether the definition arrives as a Pydantic model or as the dict production uses.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from pipelines.domain.entry_nodes import (
    EntryNodeError,
    assert_subject_satisfiable,
    entry_instance_ids,
)


@dataclass
class _Node:
    instance_id: str
    node_type: str = "some-node"


@dataclass
class _Edge:
    source: str
    target: str


@dataclass
class _AltEdge:
    """The serialised spelling: source_id/target_id rather than source/target."""

    source_id: str
    target_id: str


@dataclass
class _Consumes:
    subject: str = "none"
    accepts: list[str] = field(default_factory=list)


@dataclass
class _ModelDefinition:
    """Stands in for NodeVersionDefinition: consumes is an ATTRIBUTE."""

    consumes: Any = None


class _DictDefinition(dict):
    """Stands in for the deploy worker's _NodeDefEntry: consumes is a KEY."""

    def __init__(self, mapping: dict[str, Any], connections: Any = None) -> None:
        super().__init__(mapping)
        self.connections = connections


# ---------------------------------------------------------------------------
# entry_instance_ids
# ---------------------------------------------------------------------------


class TestEntryInstanceIds:
    def test_linear_graph_has_one_entry(self) -> None:
        nodes = [_Node("n1"), _Node("n2"), _Node("n3")]
        edges = [_Edge("n1", "n2"), _Edge("n2", "n3")]
        assert entry_instance_ids(nodes, edges) == ["n1"]

    def test_a_trigger_edge_does_not_count_as_inbound(self) -> None:
        """A trigger runs no Lambda and writes no output to read.

        Its successors are precisely the nodes that need seeding, so an edge FROM a
        trigger must not disqualify its target from being an entry node.
        """
        nodes = [_Node("n1"), _Node("n2")]
        edges = [_Edge("trigger-1", "n1"), _Edge("n1", "n2")]
        assert entry_instance_ids(nodes, edges) == ["n1"]

    def test_a_fan_out_trigger_seeds_EVERY_root(self) -> None:
        """The bug that motivated this module: only one root was ever seeded.

        FIRST_INSTANCE_ID was a single value, so a trigger fanning out to two roots
        left the second reading no input.json — the middleware defaulted it to an
        empty input and the run completed against nothing.
        """
        nodes = [_Node("n1"), _Node("n2"), _Node("n3")]
        edges = [
            _Edge("trigger-1", "n1"),
            _Edge("trigger-1", "n2"),
            _Edge("n1", "n3"),
            _Edge("n2", "n3"),
        ]
        assert entry_instance_ids(nodes, edges) == ["n1", "n2"]

    def test_entry_order_follows_the_authored_array_not_a_set(self) -> None:
        """Order must be stable across deploys.

        The result becomes a Lambda environment variable; a set would reorder between
        runs and churn the function's configuration for no reason.
        """
        nodes = [_Node("nB"), _Node("nA"), _Node("nC")]
        edges = [_Edge("nB", "nC"), _Edge("nA", "nC")]
        assert entry_instance_ids(nodes, edges) == ["nB", "nA"]

    def test_array_order_does_not_change_the_answer(self) -> None:
        """The whole point: entry-ness comes from EDGES, not array position.

        ``FIRST_INSTANCE_ID = nodes[0]`` made two pipelines of identical shape seed
        different nodes purely because of how the author ordered the array.
        """
        edges = [_Edge("trigger", "root"), _Edge("root", "leaf")]
        author_a = [_Node("root"), _Node("leaf")]
        author_b = [_Node("leaf"), _Node("root")]
        assert entry_instance_ids(author_a, edges) == ["root"]
        assert entry_instance_ids(author_b, edges) == ["root"]

    def test_serialised_edge_spelling_is_read_too(self) -> None:
        nodes = [_Node("n1"), _Node("n2")]
        edges = [_AltEdge(source_id="n1", target_id="n2")]
        assert entry_instance_ids(nodes, edges) == ["n1"]

    def test_no_execution_nodes_is_refused(self) -> None:
        with pytest.raises(EntryNodeError, match="no execution nodes"):
            entry_instance_ids([], [])

    def test_a_cycle_is_refused(self) -> None:
        """Every node has a sibling inbound edge, so nothing could ever be seeded."""
        nodes = [_Node("n1"), _Node("n2")]
        edges = [_Edge("n1", "n2"), _Edge("n2", "n1")]
        with pytest.raises(EntryNodeError, match="no entry point"):
            entry_instance_ids(nodes, edges)

    def test_no_edges_at_all_means_every_node_is_an_entry(self) -> None:
        nodes = [_Node("n1"), _Node("n2")]
        assert entry_instance_ids(nodes, []) == ["n1", "n2"]


# ---------------------------------------------------------------------------
# assert_subject_satisfiable
# ---------------------------------------------------------------------------


class TestSubjectSatisfiable:
    def test_required_entry_node_without_a_subject_trigger_is_refused(self) -> None:
        nodes = [_Node("n1", "image-proxy")]
        definitions = {"image-proxy": _ModelDefinition(consumes=_Consumes(subject="required"))}
        with pytest.raises(EntryNodeError) as exc:
            assert_subject_satisfiable(
                nodes, definitions=definitions, trigger_can_supply_subject=False
            )
        message = str(exc.value)
        assert "image-proxy" in message, "the refusal must name the offending node"
        assert "n1" in message, "and its instance, since a type can appear twice"

    def test_required_entry_node_with_a_subject_trigger_is_allowed(self) -> None:
        nodes = [_Node("n1", "image-proxy")]
        definitions = {"image-proxy": _ModelDefinition(consumes=_Consumes(subject="required"))}
        assert_subject_satisfiable(nodes, definitions=definitions, trigger_can_supply_subject=True)

    @pytest.mark.parametrize("requirement", ["optional", "none"])
    def test_only_required_demands_a_subject_bearing_trigger(self, requirement: str) -> None:
        """``optional`` nodes have another source, so demanding one refuses valid graphs.

        ``document-proxy`` behind ``office-to-pdf`` renders the intermediate PDF that
        step just produced — bytes no asset reference names.
        """
        nodes = [_Node("n1", "document-proxy")]
        definitions = {"document-proxy": _ModelDefinition(consumes=_Consumes(subject=requirement))}
        assert_subject_satisfiable(nodes, definitions=definitions, trigger_can_supply_subject=False)

    def test_a_node_absent_from_the_catalog_demands_nothing(self) -> None:
        """An undeclared node behaves exactly as before — this migration is incremental."""
        assert_subject_satisfiable(
            [_Node("n1", "brand-new-node")],
            definitions={},
            trigger_can_supply_subject=False,
        )

    def test_a_definition_with_no_consumes_demands_nothing(self) -> None:
        assert_subject_satisfiable(
            [_Node("n1", "send-email")],
            definitions={"send-email": _ModelDefinition(consumes=None)},
            trigger_can_supply_subject=False,
        )

    def test_every_demanding_node_is_named_not_just_the_first(self) -> None:
        nodes = [_Node("n1", "image-proxy"), _Node("n2", "audio-proxy")]
        definitions = {
            "image-proxy": _ModelDefinition(consumes=_Consumes(subject="required")),
            "audio-proxy": _ModelDefinition(consumes=_Consumes(subject="required")),
        }
        with pytest.raises(EntryNodeError) as exc:
            assert_subject_satisfiable(
                nodes, definitions=definitions, trigger_can_supply_subject=False
            )
        assert "image-proxy" in str(exc.value)
        assert "audio-proxy" in str(exc.value)


class TestBothDefinitionShapes:
    """The regression. The gate must fire for the shape production actually passes.

    ``_NodeDefEntry`` is a ``dict`` subclass exposing only ``connections`` as an
    attribute, so an attribute-only read of ``consumes`` returned ``None`` for every
    node and the gate silently never fired.
    """

    def test_dict_definition_with_dict_consumes_is_honoured(self) -> None:
        nodes = [_Node("n1", "image-proxy")]
        definitions = {
            "image-proxy": _DictDefinition(
                {"consumes": {"subject": "required", "accepts": ["source/original"]}}
            )
        }
        with pytest.raises(EntryNodeError, match="image-proxy"):
            assert_subject_satisfiable(
                nodes, definitions=definitions, trigger_can_supply_subject=False
            )

    def test_dict_definition_with_model_consumes_is_honoured(self) -> None:
        nodes = [_Node("n1", "image-proxy")]
        definitions = {"image-proxy": _DictDefinition({"consumes": _Consumes(subject="required")})}
        with pytest.raises(EntryNodeError, match="image-proxy"):
            assert_subject_satisfiable(
                nodes, definitions=definitions, trigger_can_supply_subject=False
            )

    def test_dict_definition_with_empty_consumes_demands_nothing(self) -> None:
        """The compiler writes ``consumes: {}`` for a node declaring nothing."""
        definitions = {"image-proxy": _DictDefinition({"consumes": {}})}
        assert_subject_satisfiable(
            [_Node("n1", "image-proxy")],
            definitions=definitions,
            trigger_can_supply_subject=False,
        )

    def test_both_shapes_agree_for_every_requirement(self) -> None:
        nodes = [_Node("n1", "x")]
        for requirement, should_raise in (
            ("required", True),
            ("optional", False),
            ("none", False),
        ):
            shapes = {
                "model": _ModelDefinition(consumes=_Consumes(subject=requirement)),
                "dict-key": _DictDefinition({"consumes": {"subject": requirement}}),
                "dict-model": _DictDefinition({"consumes": _Consumes(subject=requirement)}),
            }
            for label, definition in shapes.items():
                if should_raise:
                    with pytest.raises(EntryNodeError):
                        assert_subject_satisfiable(
                            nodes,
                            definitions={"x": definition},
                            trigger_can_supply_subject=False,
                        )
                else:
                    (
                        assert_subject_satisfiable(
                            nodes,
                            definitions={"x": definition},
                            trigger_can_supply_subject=False,
                        ),
                        f"{label}/{requirement} should not raise",
                    )


class TestRealNodeVersionDefinition:
    """Against the actual Pydantic model, not just a stand-in."""

    def test_a_real_definition_is_read_correctly(self) -> None:
        from nodes.domain.asset_contract import NodeConsumes

        consumes = NodeConsumes.model_validate(
            {"subject": "required", "accepts": ["source/original"], "components": "primary"}
        )
        definitions = {"image-proxy": _DictDefinition({"consumes": consumes})}
        with pytest.raises(EntryNodeError, match="image-proxy"):
            assert_subject_satisfiable(
                [_Node("n1", "image-proxy")],
                definitions=definitions,
                trigger_can_supply_subject=False,
            )

    def test_a_real_optional_definition_does_not_demand(self) -> None:
        from nodes.domain.asset_contract import NodeConsumes

        consumes = NodeConsumes.model_validate(
            {"subject": "optional", "accepts": ["source/original"]}
        )
        assert_subject_satisfiable(
            [_Node("n1", "document-proxy")],
            definitions={"document-proxy": _DictDefinition({"consumes": consumes})},
            trigger_can_supply_subject=False,
        )


# ---------------------------------------------------------------------------
# Native control states (delay) pass entry-ness through
# ---------------------------------------------------------------------------


def _flow(instance_id: str, flow_type: str | None = "wait") -> SimpleNamespace:
    config = {"flow_type": flow_type} if flow_type else {}
    return SimpleNamespace(
        instance_id=instance_id,
        node_type="delay",
        category="flow",
        execution_pattern="lambda",
        configuration=config,
    )


def _plain(instance_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        instance_id=instance_id,
        node_type="test-node",
        category="media_processing",
        execution_pattern="lambda",
        configuration={},
    )


def _e(source: str, target: str) -> SimpleNamespace:
    return SimpleNamespace(source=source, target=target)


class TestNativeControlEntries:
    def test_node_after_a_root_delay_is_seeded(self) -> None:
        nodes = [_flow("d"), _plain("c")]
        assert entry_instance_ids(nodes, [_e("d", "c")]) == ["d", "c"]

    def test_node_after_chained_root_delays_is_seeded(self) -> None:
        nodes = [_flow("d1"), _flow("d2"), _plain("c")]
        assert entry_instance_ids(nodes, [_e("d1", "d2"), _e("d2", "c")]) == ["d1", "d2", "c"]

    def test_node_after_a_delay_with_an_upstream_is_not_seeded(self) -> None:
        nodes = [_plain("src"), _flow("d"), _plain("c")]
        assert entry_instance_ids(nodes, [_e("src", "d"), _e("d", "c")]) == ["src"]

    def test_flow_node_without_flow_type_is_a_real_upstream(self) -> None:
        nodes = [_flow("mail", flow_type=None), _plain("c")]
        assert entry_instance_ids(nodes, [_e("mail", "c")]) == ["mail"]
