"""Tests for ConditionalBranchConfig model and conditional-branch graph validation.

Tests the ``ConditionalBranchConfig`` Pydantic model (operator enum, branch
rules, field constraints) and the PIPE_012 / PIPE_013 validation rules
introduced in CB-4.

Handle-id conventions (tested/documented here so CB-5/CB-7 align):
  - Branch output handle id:  ``branch_{rule.id}``
  - Default output handle id: ``default``

Error codes:
    PIPE_012 — mandatory ``default`` output handle has no outgoing edge
    PIPE_013 — duplicate branch label values

**CB-4: ConditionalBranchConfig + deploy-time validation**
"""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------------------
# Import the new models (will fail until implemented)
# ---------------------------------------------------------------------------
from domain.conditional_branch import (
    BranchRule,
    ConditionalBranchConfig,
    Operator,
)
from domain.models import EdgeConfig, ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import validate_graph
from pydantic import ValidationError

# ---------------------------------------------------------------------------
# Helpers (mirror test_validation.py style)
# ---------------------------------------------------------------------------


def _node(
    instance_id: str,
    category: NodeCategory = NodeCategory.FLOW,
    alias: str = "",
    node_type: str = "conditional-branch",
    configuration: dict | None = None,
) -> NodeConfig:
    """Create a minimal NodeConfig for testing."""
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias or instance_id,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=configuration or {},
    )


def _edge(
    source: str,
    target: str,
    source_handle: str = "output",
    target_handle: str = "input",
    data_type: str = "any",
    edge_id: str = "",
) -> EdgeConfig:
    """Create a minimal EdgeConfig for testing."""
    return EdgeConfig(
        id=edge_id or f"e_{source}_{target}_{source_handle}",
        source=source,
        source_handle=source_handle,
        target=target,
        target_handle=target_handle,
        data_type=data_type,
    )


def _action_node(instance_id: str, alias: str = "") -> NodeConfig:
    """Create a minimal action node."""
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-action",
        alias=alias or instance_id,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
    )


def _valid_branch_rule(
    rule_id: str = "rule1",
    label: str = "Is Active",
    field: str = "status",
    operator: Operator = Operator.EQ,
    value: object = "active",
    value_type: str | None = None,
) -> BranchRule:
    """Create a valid BranchRule for testing."""
    return BranchRule(
        id=rule_id,
        label=label,
        field=field,
        operator=operator,
        value=value,
        value_type=value_type,
    )


# ---------------------------------------------------------------------------
# Operator enum tests
# ---------------------------------------------------------------------------


class TestOperatorEnum:
    """Verify Operator has exactly the 13 required values."""

    EXPECTED_OPERATORS = {
        "eq",
        "ne",
        "gt",
        "gte",
        "lt",
        "lte",
        "exists",
        "notExists",
        "contains",
        "startsWith",
        "endsWith",
        "in",
        "regex",
    }

    def test_operator_count(self):
        """Exactly 13 operators defined."""
        assert len(list(Operator)) == 13

    def test_all_expected_values_present(self):
        """All 13 operator string values match the spec."""
        values = {op.value for op in Operator}
        assert values == self.EXPECTED_OPERATORS

    def test_operators_are_strings(self):
        """Operator is a StrEnum — values are plain strings."""
        assert Operator.EQ == "eq"
        assert Operator.NOT_EXISTS == "notExists"
        assert Operator.STARTS_WITH == "startsWith"
        assert Operator.ENDS_WITH == "endsWith"
        assert Operator.IN == "in"
        assert Operator.REGEX == "regex"


# ---------------------------------------------------------------------------
# BranchRule model tests
# ---------------------------------------------------------------------------


class TestBranchRuleModel:
    def test_valid_rule(self):
        rule = _valid_branch_rule()
        assert rule.id == "rule1"
        assert rule.operator == Operator.EQ
        assert rule.value == "active"

    def test_id_pattern_valid(self):
        """IDs matching ^[a-z0-9_-]{1,57}$ are accepted."""
        for valid_id in ["a", "abc", "my-rule_01", "x" * 57, "rule-1"]:
            r = BranchRule(id=valid_id, label="L", field="f", operator=Operator.EQ, value="v")
            assert r.id == valid_id

    def test_id_pattern_uppercase_rejected(self):
        """Uppercase letters are not allowed in branch id."""
        with pytest.raises(ValidationError):
            BranchRule(id="MyRule", label="L", field="f", operator=Operator.EQ, value="v")

    def test_id_pattern_too_long_rejected(self):
        """Branch id over 57 chars is rejected."""
        with pytest.raises(ValidationError):
            BranchRule(id="x" * 58, label="L", field="f", operator=Operator.EQ, value="v")

    def test_id_empty_rejected(self):
        with pytest.raises(ValidationError):
            BranchRule(id="", label="L", field="f", operator=Operator.EQ, value="v")

    def test_label_max_64_chars(self):
        """Label at exactly 64 chars is valid."""
        r = BranchRule(id="r1", label="A" * 64, field="f", operator=Operator.EQ, value="v")
        assert len(r.label) == 64

    def test_label_too_long_rejected(self):
        with pytest.raises(ValidationError):
            BranchRule(id="r1", label="A" * 65, field="f", operator=Operator.EQ, value="v")

    def test_label_empty_rejected(self):
        with pytest.raises(ValidationError):
            BranchRule(id="r1", label="", field="f", operator=Operator.EQ, value="v")

    def test_field_empty_rejected(self):
        """Empty dot-path field is not allowed."""
        with pytest.raises(ValidationError):
            BranchRule(id="r1", label="L", field="", operator=Operator.EQ, value="v")

    def test_value_none_allowed_for_exists(self):
        rule = BranchRule(id="r1", label="L", field="f", operator=Operator.EXISTS)
        assert rule.value is None

    def test_value_none_allowed_for_not_exists(self):
        rule = BranchRule(id="r1", label="L", field="f", operator=Operator.NOT_EXISTS)
        assert rule.value is None

    def test_value_type_optional(self):
        rule = _valid_branch_rule()
        assert rule.value_type is None

    def test_value_type_valid_literals(self):
        for vt in ("string", "number", "boolean"):
            r = BranchRule(
                id="r1", label="L", field="f", operator=Operator.EQ, value="v", value_type=vt
            )
            assert r.value_type == vt

    def test_value_type_invalid_rejected(self):
        with pytest.raises(ValidationError):
            BranchRule(
                id="r1", label="L", field="f", operator=Operator.EQ, value="v", value_type="integer"
            )


# ---------------------------------------------------------------------------
# ConditionalBranchConfig model tests
# ---------------------------------------------------------------------------


class TestConditionalBranchConfigModel:
    def test_valid_single_branch(self):
        cfg = ConditionalBranchConfig(branches=[_valid_branch_rule()])
        assert len(cfg.branches) == 1

    def test_valid_20_branches(self):
        """Maximum of 20 branches is valid."""
        branches = [_valid_branch_rule(rule_id=f"r{i}", label=f"Rule {i}") for i in range(20)]
        cfg = ConditionalBranchConfig(branches=branches)
        assert len(cfg.branches) == 20

    def test_zero_branches_rejected(self):
        """branches list must have at least 1 entry."""
        with pytest.raises(ValidationError):
            ConditionalBranchConfig(branches=[])

    def test_21_branches_rejected(self):
        """More than 20 branches is not allowed."""
        branches = [_valid_branch_rule(rule_id=f"r{i}", label=f"Rule {i}") for i in range(21)]
        with pytest.raises(ValidationError):
            ConditionalBranchConfig(branches=branches)


# ---------------------------------------------------------------------------
# validate_graph: conditional-branch rules
# ---------------------------------------------------------------------------


def _make_conditional_branch_pipeline(
    branch_ids: list[str],
    connect_default: bool = True,
    connect_branches: list[str] | None = None,
    duplicate_labels: list[str] | None = None,
) -> tuple[list[NodeConfig], list[EdgeConfig]]:
    """Build a minimal pipeline with a conditional-branch node.

    Args:
        branch_ids: ids of branches defined in the node configuration.
        connect_default: if True, add an outgoing edge on the ``default`` handle.
        connect_branches: list of branch ids to connect (outgoing edges);
            defaults to all branch_ids.
        duplicate_labels: if supplied, override branch labels to create dupes.
    """
    if connect_branches is None:
        connect_branches = list(branch_ids)

    labels = duplicate_labels or [f"Branch {bid}" for bid in branch_ids]

    branches = [
        BranchRule(
            id=bid,
            label=labels[i] if i < len(labels) else f"Branch {bid}",
            field="status",
            operator=Operator.EQ,
            value="active",
        )
        for i, bid in enumerate(branch_ids)
    ]
    cfg = ConditionalBranchConfig(branches=branches)

    trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
    cb_node = _node("cb1", configuration=cfg.model_dump())

    nodes = [trigger, cb_node]
    edges: list[EdgeConfig] = [_edge("trigger", "cb1")]

    target_counter = 0

    if connect_default:
        target_id = f"t_default_{target_counter}"
        target_counter += 1
        nodes.append(_action_node(target_id))
        edges.append(_edge("cb1", target_id, source_handle="default"))

    for bid in connect_branches:
        target_id = f"t_{bid}_{target_counter}"
        target_counter += 1
        nodes.append(_action_node(target_id))
        edges.append(_edge("cb1", target_id, source_handle=f"branch_{bid}"))

    return nodes, edges


class TestConditionalBranchGraphValidation:
    """validate_graph rules for conditional-branch nodes."""

    # -------------------------------------------------------------------------
    # PIPE_012: default handle must be connected
    # -------------------------------------------------------------------------

    def test_pipe_012_missing_default_edge_rejected(self):
        """PIPE_012 fires when no outgoing edge uses source_handle='default'."""
        nodes, edges = _make_conditional_branch_pipeline(
            branch_ids=["b1"],
            connect_default=False,
        )
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        assert "PIPE_012" in codes

    def test_pipe_012_default_connected_passes(self):
        """No PIPE_012 when the default handle has an outgoing edge."""
        nodes, edges = _make_conditional_branch_pipeline(
            branch_ids=["b1"],
            connect_default=True,
        )
        result = validate_graph(nodes, edges)
        codes = [e.code for e in result.errors]
        assert "PIPE_012" not in codes

    # -------------------------------------------------------------------------
    # PIPE_013: duplicate branch labels
    # -------------------------------------------------------------------------

    def test_pipe_013_duplicate_labels_rejected(self):
        """PIPE_013 fires when two branches share the same label."""
        nodes, edges = _make_conditional_branch_pipeline(
            branch_ids=["b1", "b2"],
            duplicate_labels=["Same Label", "Same Label"],
        )
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        assert "PIPE_013" in codes

    def test_pipe_013_unique_labels_passes(self):
        """No PIPE_013 when all branch labels are distinct."""
        nodes, edges = _make_conditional_branch_pipeline(
            branch_ids=["b1", "b2"],
            duplicate_labels=["Label A", "Label B"],
        )
        result = validate_graph(nodes, edges)
        codes = [e.code for e in result.errors]
        assert "PIPE_013" not in codes

    # -------------------------------------------------------------------------
    # Duplicate branch IDs
    # -------------------------------------------------------------------------

    def test_duplicate_branch_ids_rejected(self):
        """Duplicate branch ids within the config are rejected (validation error)."""
        branches = [
            BranchRule(id="same", label="L1", field="f", operator=Operator.EQ, value="v"),
            BranchRule(id="same", label="L2", field="f", operator=Operator.EQ, value="v"),
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        target = _action_node("t1")
        nodes = [trigger, cb_node, target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", target.instance_id, source_handle="default"),
            _edge("cb1", target.instance_id, source_handle="branch_same", edge_id="e_same"),
        ]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        # Duplicate IDs are a separate structural error code
        codes = [e.code for e in result.errors]
        assert "PIPE_013" in codes  # duplicate id error uses PIPE_013

    # -------------------------------------------------------------------------
    # Orphaned branch handle (branch defined but no outgoing edge)
    # -------------------------------------------------------------------------

    def test_orphaned_branch_rejected(self):
        """A branch with no outgoing edge is an orphan — validation error."""
        nodes, edges = _make_conditional_branch_pipeline(
            branch_ids=["b1", "b2"],
            connect_branches=["b1"],  # b2 has no edge
        )
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        codes = [e.code for e in result.errors]
        # Orphaned branch — expect a PIPE_012-series code
        assert any(c.startswith("PIPE_012") or c == "PIPE_012" for c in codes)

    # -------------------------------------------------------------------------
    # Operator / value compatibility
    # -------------------------------------------------------------------------

    def test_exists_operator_no_value_passes(self):
        """exists operator: value is not required."""
        branches = [
            BranchRule(id="b1", label="Has Field", field="status", operator=Operator.EXISTS)
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert result.is_valid, f"Unexpected errors: {result.errors}"

    def test_not_exists_operator_no_value_passes(self):
        """notExists operator: value is not required."""
        branches = [
            BranchRule(
                id="b1", label="Missing Field", field="deleted_at", operator=Operator.NOT_EXISTS
            )
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert result.is_valid, f"Unexpected errors: {result.errors}"

    def test_eq_operator_missing_value_rejected(self):
        """Non-exists operators require a value."""
        branches = [BranchRule(id="b1", label="Status Check", field="status", operator=Operator.EQ)]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        assert any("value" in e.message.lower() for e in result.errors)

    def test_gt_operator_requires_numeric_value(self):
        """Numeric operators (gt/gte/lt/lte) require a numeric value."""
        branches = [
            BranchRule(
                id="b1", label="File Size", field="size", operator=Operator.GT, value="not-a-number"
            )
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        assert any("numeric" in e.message.lower() for e in result.errors)

    def test_gt_operator_with_numeric_value_passes(self):
        """Numeric operators pass with a numeric value."""
        branches = [
            BranchRule(id="b1", label="File Size", field="size", operator=Operator.GT, value=1024)
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert result.is_valid, f"Unexpected errors: {result.errors}"

    def test_gt_operator_with_value_type_number_string_passes(self):
        """Numeric operators pass with string value when value_type=='number'."""
        branches = [
            BranchRule(
                id="b1",
                label="File Size",
                field="size",
                operator=Operator.LTE,
                value="500",
                value_type="number",
            )
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert result.is_valid, f"Unexpected errors: {result.errors}"

    def test_regex_invalid_pattern_rejected(self):
        """regex operator with a non-compiling pattern is rejected."""
        branches = [
            BranchRule(
                id="b1", label="Pattern", field="name", operator=Operator.REGEX, value="[invalid("
            )
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        assert any("regex" in e.message.lower() for e in result.errors)

    def test_regex_valid_pattern_passes(self):
        """regex operator with a valid regex passes."""
        branches = [
            BranchRule(
                id="b1",
                label="Pattern",
                field="name",
                operator=Operator.REGEX,
                value=r"^\d{4}-\d{2}$",
            )
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert result.is_valid, f"Unexpected errors: {result.errors}"

    def test_in_operator_requires_list_value(self):
        """in operator must have a list as its value."""
        branches = [
            BranchRule(
                id="b1", label="Status", field="status", operator=Operator.IN, value="not-a-list"
            )
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert not result.is_valid
        assert any("list" in e.message.lower() for e in result.errors)

    def test_in_operator_with_list_value_passes(self):
        """in operator with a list value passes."""
        branches = [
            BranchRule(
                id="b1",
                label="Status",
                field="status",
                operator=Operator.IN,
                value=["active", "pending"],
            )
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        default_target = _action_node("t_default")
        branch_target = _action_node("t_b1")
        nodes = [trigger, cb_node, default_target, branch_target]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", default_target.instance_id, source_handle="default"),
            _edge("cb1", branch_target.instance_id, source_handle="branch_b1"),
        ]
        result = validate_graph(nodes, edges)
        assert result.is_valid, f"Unexpected errors: {result.errors}"

    # -------------------------------------------------------------------------
    # Valid 3-branch + default config (the acceptance test)
    # -------------------------------------------------------------------------

    def test_valid_3_branch_plus_default_pipeline(self):
        """A valid 3-branch conditional-branch pipeline with all edges connected passes."""
        branches = [
            BranchRule(
                id="approved",
                label="Approved",
                field="status",
                operator=Operator.EQ,
                value="approved",
            ),
            BranchRule(
                id="pending", label="Pending", field="status", operator=Operator.EQ, value="pending"
            ),
            BranchRule(
                id="large", label="Large File", field="size", operator=Operator.GT, value=1073741824
            ),
        ]
        cfg = ConditionalBranchConfig(branches=branches)
        cb_node = _node("cb1", configuration=cfg.model_dump())
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")

        # All branch + default targets
        t_default = _action_node("t_default", "default_handler")
        t_approved = _action_node("t_approved", "approve_handler")
        t_pending = _action_node("t_pending", "pending_handler")
        t_large = _action_node("t_large", "large_file_handler")

        nodes = [trigger, cb_node, t_default, t_approved, t_pending, t_large]
        edges = [
            _edge("trigger", "cb1"),
            _edge("cb1", t_default.instance_id, source_handle="default"),
            _edge("cb1", t_approved.instance_id, source_handle="branch_approved"),
            _edge("cb1", t_pending.instance_id, source_handle="branch_pending"),
            _edge("cb1", t_large.instance_id, source_handle="branch_large"),
        ]

        result = validate_graph(nodes, edges)
        assert result.is_valid, f"Unexpected errors: {result.errors}"

    # -------------------------------------------------------------------------
    # Non-conditional-branch nodes are not affected
    # -------------------------------------------------------------------------

    def test_non_conditional_branch_nodes_unaffected(self):
        """Regular (non conditional-branch) nodes are not subject to these rules."""
        trigger = _node("trigger", category=NodeCategory.TRIGGER, node_type="trigger")
        action = _action_node("a1")
        nodes = [trigger, action]
        edges = [_edge("trigger", "a1")]
        result = validate_graph(nodes, edges)
        assert result.is_valid
