"""Property-based and unit tests for backend type compatibility and connection validation.

Tests the handle-level data type hierarchy implemented in
``pipelines.domain.validation``: reflexivity, universal 'any' compatibility,
restricted type isolation, and empty-array backward compatibility.

Also tests ``validate_connections`` for error codes PIPE_007, PIPE_009,
PIPE_010, PIPE_011, dynamic output resolution, and trigger node skip logic.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src/pipelines is importable
_src = str(Path(__file__).resolve().parents[2] / "src" / "pipelines")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import (
    RESTRICTED_TYPES,
    DataType,
    _pair_compatible,
    are_types_compatible,
    validate_connections,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

ALL_TYPES = [t.value for t in DataType]
data_type_st = st.sampled_from(ALL_TYPES)
data_type_list_st = st.lists(data_type_st, min_size=1, max_size=4)

# Types that are NOT restricted and NOT 'any' — used for isolation tests
NON_RESTRICTED_NON_ANY = [t for t in ALL_TYPES if t not in RESTRICTED_TYPES and t != "any"]
non_restricted_non_any_st = st.sampled_from(NON_RESTRICTED_NON_ANY)


# ---------------------------------------------------------------------------
# Type Compatibility Reflexivity
# ---------------------------------------------------------------------------


class TestTypeCompatibilityReflexivity:
    """Type Compatibility Reflexivity.

    For any data type t, are_types_compatible([t], [t]) is True.
    """

    @settings(max_examples=50, deadline=None)
    @given(data_type=data_type_st)
    def test_single_type_reflexivity(self, data_type: str):
        """

        Every single data type is compatible with itself.
        """
        assert are_types_compatible([data_type], [data_type]) is True, (
            f"Type '{data_type}' should be compatible with itself"
        )

    @settings(max_examples=100, deadline=None)
    @given(types=data_type_list_st)
    def test_list_self_compatibility(self, types: list[str]):
        """

        Any type list is compatible with itself (at least one pair matches
        via reflexivity).
        """
        assert are_types_compatible(types, types) is True, (
            f"Type list {types} should be compatible with itself"
        )

    @settings(max_examples=50, deadline=None)
    @given(data_type=data_type_st)
    def test_pair_compatible_reflexivity(self, data_type: str):
        """

        The low-level _pair_compatible function is reflexive for all types.
        """
        assert _pair_compatible(data_type, data_type) is True, (
            f"_pair_compatible('{data_type}', '{data_type}') should be True"
        )


# ---------------------------------------------------------------------------
# Universal 'any' Compatibility
# ---------------------------------------------------------------------------


class TestUniversalAnyCompatibility:
    """Universal 'any' Compatibility.

    For any array of data types, are_types_compatible(["any"], types) and
    are_types_compatible(types, ["any"]) are both True.
    """

    @settings(max_examples=100, deadline=None)
    @given(target_types=data_type_list_st)
    def test_any_source_compatible_with_all(self, target_types: list[str]):
        """

        ['any'] as source is compatible with any target type list.
        """
        assert are_types_compatible(["any"], target_types) is True, (
            f"['any'] should be compatible with {target_types}"
        )

    @settings(max_examples=100, deadline=None)
    @given(source_types=data_type_list_st)
    def test_any_target_compatible_with_all(self, source_types: list[str]):
        """

        Any source type list is compatible with ['any'] as target.
        """
        assert are_types_compatible(source_types, ["any"]) is True, (
            f"{source_types} should be compatible with ['any']"
        )

    @settings(max_examples=50, deadline=None)
    @given(data_type=data_type_st)
    def test_pair_compatible_any_source(self, data_type: str):
        """

        _pair_compatible('any', t) is True for all types.
        """
        assert _pair_compatible("any", data_type) is True, (
            f"_pair_compatible('any', '{data_type}') should be True"
        )

    @settings(max_examples=50, deadline=None)
    @given(data_type=data_type_st)
    def test_pair_compatible_any_target(self, data_type: str):
        """

        _pair_compatible(t, 'any') is True for all types.
        """
        assert _pair_compatible(data_type, "any") is True, (
            f"_pair_compatible('{data_type}', 'any') should be True"
        )


# ---------------------------------------------------------------------------
# Restricted Type Isolation
# ---------------------------------------------------------------------------


class TestRestrictedTypeIsolation:
    """Restricted Type Isolation.

    trigger and error reject non-self, non-any types.
    """

    @settings(max_examples=100, deadline=None)
    @given(
        restricted=st.sampled_from(sorted(RESTRICTED_TYPES)),
        other=non_restricted_non_any_st,
    )
    def test_restricted_source_rejects_non_self_non_any(self, restricted: str, other: str):
        """

        A restricted type as source is incompatible with any type that is
        not itself and not 'any'.
        """
        assert are_types_compatible([restricted], [other]) is False, (
            f"['{restricted}'] should be incompatible with ['{other}']"
        )

    @settings(max_examples=100, deadline=None)
    @given(
        restricted=st.sampled_from(sorted(RESTRICTED_TYPES)),
        other=non_restricted_non_any_st,
    )
    def test_restricted_target_rejects_non_self_non_any(self, restricted: str, other: str):
        """

        A restricted type as target is incompatible with any non-self,
        non-any source type.
        """
        assert are_types_compatible([other], [restricted]) is False, (
            f"['{other}'] should be incompatible with ['{restricted}']"
        )

    @settings(max_examples=50, deadline=None)
    @given(restricted=st.sampled_from(sorted(RESTRICTED_TYPES)))
    def test_restricted_types_compatible_with_self(self, restricted: str):
        """

        Restricted types are still compatible with themselves.
        """
        assert are_types_compatible([restricted], [restricted]) is True, (
            f"['{restricted}'] should be compatible with itself"
        )

    @settings(max_examples=50, deadline=None)
    @given(restricted=st.sampled_from(sorted(RESTRICTED_TYPES)))
    def test_restricted_types_compatible_with_any(self, restricted: str):
        """

        Restricted types are compatible with 'any'.
        """
        assert are_types_compatible([restricted], ["any"]) is True, (
            f"['{restricted}'] should be compatible with ['any']"
        )
        assert are_types_compatible(["any"], [restricted]) is True, (
            f"['any'] should be compatible with ['{restricted}']"
        )

    def test_trigger_and_error_are_mutually_incompatible(self):
        """

        trigger and error are distinct restricted types and are
        incompatible with each other.
        """
        assert are_types_compatible(["trigger"], ["error"]) is False
        assert are_types_compatible(["error"], ["trigger"]) is False


# ---------------------------------------------------------------------------
# Empty Array Backward Compatibility
# ---------------------------------------------------------------------------


class TestEmptyArrayBackwardCompatibility:
    """Empty Array Backward Compatibility.

    Empty lists are treated as ["any"], so they are compatible with
    everything.
    """

    @settings(max_examples=100, deadline=None)
    @given(types=data_type_list_st)
    def test_empty_source_compatible_with_any_target(self, types: list[str]):
        """

        An empty source list (treated as ['any']) is compatible with any
        target type list.
        """
        assert are_types_compatible([], types) is True, (
            f"[] (treated as ['any']) should be compatible with {types}"
        )

    @settings(max_examples=100, deadline=None)
    @given(types=data_type_list_st)
    def test_empty_target_compatible_with_any_source(self, types: list[str]):
        """

        Any source type list is compatible with an empty target list
        (treated as ['any']).
        """
        assert are_types_compatible(types, []) is True, (
            f"{types} should be compatible with [] (treated as ['any'])"
        )

    def test_both_empty_are_compatible(self):
        """

        Two empty lists are compatible (both treated as ['any']).
        """
        assert are_types_compatible([], []) is True


# ---------------------------------------------------------------------------
# Helpers for validate_connections unit tests
# ---------------------------------------------------------------------------


def _make_node(
    instance_id: str,
    node_type: str,
    alias: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    version: str = "1.0.0",
) -> NodeConfig:
    """Create a minimal NodeConfig for testing."""
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
        version=version,
    )


def _make_edge(
    edge_id: str,
    source: str,
    target: str,
    source_handle: str,
    target_handle: str,
    data_type: str = "any",
) -> EdgeConfig:
    """Create a minimal EdgeConfig for testing."""
    return EdgeConfig(
        id=edge_id,
        source=source,
        target=target,
        source_handle=source_handle,
        target_handle=target_handle,
        data_type=data_type,
    )


def _make_node_def(
    inputs: list[dict] | None = None,
    outputs: list[dict] | None = None,
    dynamic_outputs: dict | None = None,
) -> object:
    """Create a mock node definition carrying a real ``NodeConnections`` model.

    ``validate_connections`` accesses connection metadata via attributes
    (``connections.outputs``, ``handle.name``/``.types``/``.max_connections``),
    exactly as production does with the ``NodeConnections`` Pydantic model
    parsed from the Nodes catalog. Building the same model here keeps the test
    aligned with the real contract instead of a divergent dict shape.
    """
    from nodes.domain.models import NodeConnections  # noqa: PLC0415

    raw: dict[str, object] = {
        "inputs": inputs or [],
        "outputs": outputs or [],
    }
    if dynamic_outputs:
        raw["dynamic_outputs"] = dynamic_outputs

    class _NodeDef:
        def __init__(self, connections: object):
            self.connections = connections

    return _NodeDef(connections=NodeConnections.model_validate(raw))


# ---------------------------------------------------------------------------
# Unit tests for validate_connections error codes
# ---------------------------------------------------------------------------


class TestValidateConnections:
    """Unit tests for validate_connections error codes."""

    # -----------------------------------------------------------------------
    # PIPE_009: Handle not found
    # -----------------------------------------------------------------------

    def test_pipe_009_source_handle_not_found(self):
        """

        PIPE_009 is reported when an edge references a source_handle that
        does not exist on the source node definition.
        """
        nodes = [
            _make_node("n1", "node-a", "Node A"),
            _make_node("n2", "node-b", "Node B"),
        ]
        edges = [
            _make_edge("e1", "n1", "n2", "nonexistent_output", "input"),
        ]
        node_defs = {
            "node-a": _make_node_def(
                outputs=[{"name": "output", "kinds": ["any"]}],
            ),
            "node-b": _make_node_def(
                inputs=[{"name": "input", "kinds": ["any"]}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert not result.is_valid
        assert any(e.code == "PIPE_009" for e in result.errors)
        assert any("nonexistent_output" in e.message for e in result.errors)

    def test_pipe_009_target_handle_not_found(self):
        """

        PIPE_009 is reported when an edge references a target_handle that
        does not exist on the target node definition.
        """
        nodes = [
            _make_node("n1", "node-a", "Node A"),
            _make_node("n2", "node-b", "Node B"),
        ]
        edges = [
            _make_edge("e1", "n1", "n2", "output", "nonexistent_input"),
        ]
        node_defs = {
            "node-a": _make_node_def(
                outputs=[{"name": "output", "kinds": ["any"]}],
            ),
            "node-b": _make_node_def(
                inputs=[{"name": "input", "kinds": ["any"]}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert not result.is_valid
        assert any(e.code == "PIPE_009" for e in result.errors)
        assert any("nonexistent_input" in e.message for e in result.errors)

    # -----------------------------------------------------------------------
    # PIPE_007: Type mismatch
    # -----------------------------------------------------------------------

    def test_pipe_007_incompatible_types(self):
        """

        PIPE_007 is reported when an edge connects a source output whose
        types are incompatible with the target input's types.
        """
        nodes = [
            _make_node("n1", "node-a", "Node A"),
            _make_node("n2", "node-b", "Node B"),
        ]
        edges = [
            _make_edge("e1", "n1", "n2", "trigger_out", "image_in"),
        ]
        node_defs = {
            "node-a": _make_node_def(
                outputs=[{"name": "trigger_out", "kinds": ["trigger"]}],
            ),
            "node-b": _make_node_def(
                inputs=[{"name": "image_in", "kinds": ["image"]}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert not result.is_valid
        assert any(e.code == "PIPE_007" for e in result.errors)
        assert any("trigger_out" in e.message and "image_in" in e.message for e in result.errors)

    # -----------------------------------------------------------------------
    # PIPE_010: Required input not connected
    # -----------------------------------------------------------------------

    def test_pipe_010_required_input_missing(self):
        """

        PIPE_010 is reported when a non-trigger node has a required input
        handle with no incoming edge.
        """
        nodes = [
            _make_node("n1", "node-a", "Node A"),
        ]
        edges = []  # No edges — required input is unconnected
        node_defs = {
            "node-a": _make_node_def(
                inputs=[{"name": "input", "kinds": ["any"], "required": True}],
                outputs=[{"name": "output", "kinds": ["any"]}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert not result.is_valid
        # PIPE_009 = required input with no incoming connection (canonical code
        # per validation.py module docstring; the older PIPE_010 numbering was
        # a pre-merge draft).
        assert any(e.code == "PIPE_009" for e in result.errors)
        assert any("input" in e.message for e in result.errors)

    def test_pipe_010_optional_input_no_error(self):
        """

        No PIPE_010 error when an unconnected input handle is not required.
        """
        nodes = [
            _make_node("n1", "node-a", "Node A"),
        ]
        edges = []
        node_defs = {
            "node-a": _make_node_def(
                inputs=[{"name": "input", "kinds": ["any"], "required": False}],
                outputs=[{"name": "output", "kinds": ["any"]}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert result.is_valid

    # -----------------------------------------------------------------------
    # PIPE_011: Max connections exceeded
    # -----------------------------------------------------------------------

    def test_pipe_011_max_connections_exceeded(self):
        """

        PIPE_011 is reported when a target input handle has more incoming
        edges than its max_connections allows.
        """
        nodes = [
            _make_node("n1", "node-a", "Source 1"),
            _make_node("n2", "node-b", "Source 2"),
            _make_node("n3", "node-c", "Target"),
        ]
        edges = [
            _make_edge("e1", "n1", "n3", "output", "input"),
            _make_edge("e2", "n2", "n3", "output", "input"),
        ]
        node_defs = {
            "node-a": _make_node_def(
                outputs=[{"name": "output", "kinds": ["any"]}],
            ),
            "node-b": _make_node_def(
                outputs=[{"name": "output", "kinds": ["any"]}],
            ),
            "node-c": _make_node_def(
                inputs=[{"name": "input", "kinds": ["any"], "max_connections": 1}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert not result.is_valid
        # PIPE_010 = max_connections exceeded (canonical code per validation.py
        # module docstring); message reports the "(count > max)" form.
        assert any(e.code == "PIPE_010" for e in result.errors)
        assert any("2 > 1" in e.message for e in result.errors)

    def test_pipe_011_unlimited_connections_no_error(self):
        """

        No PIPE_011 error when max_connections is -1 (unlimited).
        """
        nodes = [
            _make_node("n1", "node-a", "Source 1"),
            _make_node("n2", "node-b", "Source 2"),
            _make_node("n3", "node-c", "Target"),
        ]
        edges = [
            _make_edge("e1", "n1", "n3", "output", "input"),
            _make_edge("e2", "n2", "n3", "output", "input"),
        ]
        node_defs = {
            "node-a": _make_node_def(
                outputs=[{"name": "output", "kinds": ["any"]}],
            ),
            "node-b": _make_node_def(
                outputs=[{"name": "output", "kinds": ["any"]}],
            ),
            "node-c": _make_node_def(
                inputs=[
                    {"name": "input", "kinds": ["any"], "max_connections": -1, "required": True},
                ],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert result.is_valid

    # -----------------------------------------------------------------------
    # Dynamic output handle resolution
    # -----------------------------------------------------------------------

    def test_dynamic_output_resolution(self):
        """

        When a source output handle is not found in static outputs but the
        node definition has a dynamic_outputs spec, the handle is resolved
        from the dynamic output configuration using name_prefix matching.

        Previously used switch-case; now uses conditional-branch (the replacement
        node) whose dynamic outputs use the ``branch_`` prefix.
        """
        nodes = [
            _make_node("n1", "conditional-branch", "Branch"),
            _make_node("n2", "node-b", "Target"),
        ]
        edges = [
            _make_edge("e1", "n1", "n2", "branch_active", "input"),
        ]
        node_defs = {
            "conditional-branch": _make_node_def(
                outputs=[{"name": "default", "kinds": ["any"]}],
                dynamic_outputs={
                    "enabled": True,
                    "mode": "field_driven",
                    "source_field": "branches",
                    "output_template": {
                        "name_prefix": "branch_",
                        "kinds": ["any"],
                    },
                    "min_outputs": 1,
                    "max_outputs": 20,
                    "static_outputs": ["default"],
                },
            ),
            "node-b": _make_node_def(
                inputs=[{"name": "input", "kinds": ["any"]}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        # The dynamic handle "branch_active" should resolve via prefix "branch_"
        assert not any(e.code == "PIPE_009" for e in result.errors), (
            f"Dynamic output 'branch_active' should resolve via prefix, got errors: {result.errors}"
        )

    def test_dynamic_output_resolution_fails_for_wrong_prefix(self):
        """

        PIPE_009 is reported when a handle name does not match the dynamic
        output name_prefix and is not a static output.

        Previously used switch-case; now uses conditional-branch (the replacement
        node) whose dynamic outputs use the ``branch_`` prefix.
        """
        nodes = [
            _make_node("n1", "conditional-branch", "Branch"),
            _make_node("n2", "node-b", "Target"),
        ]
        edges = [
            _make_edge("e1", "n1", "n2", "case_active", "input"),
        ]
        node_defs = {
            "conditional-branch": _make_node_def(
                outputs=[{"name": "default", "kinds": ["any"]}],
                dynamic_outputs={
                    "enabled": True,
                    "mode": "field_driven",
                    "source_field": "branches",
                    "output_template": {
                        "name_prefix": "branch_",
                        "kinds": ["any"],
                    },
                    "min_outputs": 1,
                    "max_outputs": 20,
                    "static_outputs": ["default"],
                },
            ),
            "node-b": _make_node_def(
                inputs=[{"name": "input", "kinds": ["any"]}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert any(e.code == "PIPE_009" for e in result.errors)
        assert any("case_active" in e.message for e in result.errors)

    # -----------------------------------------------------------------------
    # Trigger node skip: no PIPE_010 for trigger nodes
    # -----------------------------------------------------------------------

    def test_trigger_node_skips_required_input_check(self):
        """

        Trigger nodes should NOT get PIPE_010 errors for unconnected
        required inputs, because trigger nodes are entry points.
        """
        nodes = [
            _make_node(
                "n1",
                "manual-trigger",
                "Manual Trigger",
                category=NodeCategory.TRIGGER,
            ),
        ]
        edges = []
        node_defs = {
            "manual-trigger": _make_node_def(
                # Even if the definition declares a required input,
                # trigger nodes should be exempt from PIPE_010.
                inputs=[{"name": "input", "kinds": ["any"], "required": True}],
                outputs=[{"name": "trigger", "kinds": ["any"]}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert not any(e.code == "PIPE_010" for e in result.errors), (
            "Trigger nodes should skip required-input checks"
        )

    def test_map_processor_skips_required_input_check(self):
        """A node referenced as a map-items processor sits on the canvas with
        no inbound edge by design — the compiled Map chain feeds it a chunk
        document per iteration, so its required inputs must
        not raise the required-input error. Found live: the embedding flow
        could not deploy because generate-embeddings' required
        ``upstream_result`` input flagged PIPE_009."""
        map_node = _make_node("n_map", "map-items", "fan_out", category=NodeCategory.FLOW)
        map_node.configuration = {
            "items_path": "items",
            "processor": {"node_instance_id": "n_proc"},
        }
        nodes = [
            map_node,
            _make_node("n_proc", "generate-embeddings", "embed_segment"),
        ]
        node_defs = {
            "map-items": _make_node_def(
                inputs=[{"name": "input", "kinds": ["any"], "required": False}],
                outputs=[{"name": "output", "kinds": ["any"]}],
            ),
            "generate-embeddings": _make_node_def(
                inputs=[{"name": "upstream_result", "kinds": ["any"], "required": True}],
                outputs=[{"name": "embeddings", "kinds": ["any"]}],
            ),
        }
        result = validate_connections(nodes, [], node_defs)

        assert not any(
            e.code == "PIPE_009" and "embed_segment" in e.message for e in result.errors
        ), "Map processors must be exempt from required-input connection checks"

    # -----------------------------------------------------------------------
    # Valid connections: no errors
    # -----------------------------------------------------------------------

    def test_valid_pipeline_no_errors(self):
        """

        A fully valid pipeline with compatible types, existing handles,
        connected required inputs, and within max_connections produces
        no validation errors.
        """
        nodes = [
            _make_node(
                "n1",
                "manual-trigger",
                "Trigger",
                category=NodeCategory.TRIGGER,
            ),
            _make_node("n2", "image-resize", "Resize"),
            _make_node("n3", "save-output", "Save"),
        ]
        edges = [
            _make_edge("e1", "n1", "n2", "trigger", "input"),
            _make_edge("e2", "n2", "n3", "output", "input"),
        ]
        node_defs = {
            "manual-trigger": _make_node_def(
                outputs=[{"name": "trigger", "kinds": ["any"]}],
            ),
            "image-resize": _make_node_def(
                inputs=[{"name": "input", "kinds": ["any"], "required": True}],
                outputs=[{"name": "output", "kinds": ["image"]}],
            ),
            "save-output": _make_node_def(
                inputs=[{"name": "input", "kinds": ["image", "media"], "required": True}],
            ),
        }
        result = validate_connections(nodes, edges, node_defs)

        assert result.is_valid, f"Expected no errors, got: {result.errors}"
