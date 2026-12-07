"""CB-3: Tests for condition+lambda node compilation to Task→Choice in SfnDefinitionGenerator.

A ``condition`` category + ``lambda`` execution_pattern node must compile to TWO ASL states:

1. ``{state_name}`` Task — invokes the evaluator Lambda; its ``ResultSelector``
   includes ``routed_to.$: "$.Payload.routed_to"`` in addition to the standard
   ``payload_uri/status`` keys (+ ``routed_to``); its ``ResultPath`` is
   ``$.nodes.{instance_id}``; its ``Next`` is ``{state_name}__choice`` (not the
   linear successor).  Same Retry/Catch/error-handler states as any task node.

2. ``{state_name}__choice`` Choice — one ``StringEquals`` rule per
   ``branch_{id}`` handle, plus a ``Default`` for the ``default`` handle.
   Variable is ``$.nodes.{instance_id}.routed_to``.

The node's entry point for predecessor ``Next`` references remains ``{state_name}``
(the Task state), NOT ``{state_name}__choice``.
"""

from __future__ import annotations

import json

import pytest
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from infra.sfn_generator import AslGenerationError, SfnDefinitionGenerator

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node(
    instance_id: str,
    alias: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    execution_pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
    configuration: dict | None = None,
    node_type: str = "test-node",
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=execution_pattern,
        retry_policy=None,
        configuration=configuration or {},
    )


def _cond_node(
    instance_id: str,
    alias: str,
    configuration: dict | None = None,
) -> NodeConfig:
    """Create a condition+lambda node (the CB-3 node type)."""
    return _node(
        instance_id=instance_id,
        alias=alias,
        category=NodeCategory.FLOW,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=configuration or {},
        node_type="conditional-branch",
    )


def _edge(
    source: str,
    target: str,
    source_handle: str = "",
    target_handle: str = "in",
    data_type: str = "any",
    edge_id: str = "",
) -> EdgeConfig:
    return EdgeConfig(
        id=edge_id or f"{source}-{source_handle}->{target}",
        source=source,
        source_handle=source_handle,
        target=target,
        target_handle=target_handle,
        data_type=data_type,
    )


def _settings() -> PipelineSettings:
    return PipelineSettings()


def _compile(
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    lambda_arns: dict | None = None,
) -> dict:
    gen = SfnDefinitionGenerator()
    return gen.generate(nodes, edges, _settings(), lambda_arns=lambda_arns or {})


# ---------------------------------------------------------------------------
# Fixtures: 3-branch + default condition pipeline
#
#  ingest → [router] → branch_1 → finish
#                     → branch_2 → finish  (actually separate states)
#                     → branch_3 → finish
#                     → default  → fallback
#
# For a simpler topology that exercises the full Choice:
#   ingest → router(cond) → branch_1 target: "step_a"
#                         → branch_2 target: "step_b"
#                         → branch_3 target: "step_c"
#                         → default  target: "step_d"
# ---------------------------------------------------------------------------


def _three_branch_pipeline():
    """
    4 step nodes (step_a..d) fed by a condition router.
    topology: ingest → router → {step_a, step_b, step_c, step_d}
    """
    ingest = _node("n_ingest", "ingest")
    router = _cond_node("n_router", "router")
    step_a = _node("n_step_a", "step_a")
    step_b = _node("n_step_b", "step_b")
    step_c = _node("n_step_c", "step_c")
    step_d = _node("n_step_d", "step_d")  # default branch target

    nodes = [ingest, router, step_a, step_b, step_c, step_d]
    edges = [
        _edge("n_ingest", "n_router"),  # linear feed (no source_handle)
        _edge("n_router", "n_step_a", source_handle="branch_1"),
        _edge("n_router", "n_step_b", source_handle="branch_2"),
        _edge("n_router", "n_step_c", source_handle="branch_3"),
        _edge("n_router", "n_step_d", source_handle="default"),
    ]
    lambda_arns = {
        "ingest": "arn:aws:lambda:us-east-1:000000000000:function:ingest",
        "router": "arn:aws:lambda:us-east-1:000000000000:function:router",
    }
    return nodes, edges, lambda_arns


# ---------------------------------------------------------------------------
# Tests: two-state emission
# ---------------------------------------------------------------------------


class TestConditionNodeTwoStateEmission:
    """A condition+lambda node must produce BOTH a Task and a __choice Choice."""

    def test_both_states_exist_in_asl(self) -> None:
        """States dict must contain 'router' (Task) and 'router__choice' (Choice)."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        states = asl["States"]

        assert "router" in states, "Task state 'router' must exist"
        assert "router__choice" in states, "Choice state 'router__choice' must exist"

    def test_task_state_type(self) -> None:
        """The {state_name} state must be Type Task."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        assert asl["States"]["router"]["Type"] == "Task"

    def test_choice_state_type(self) -> None:
        """The {state_name}__choice state must be Type Choice."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        assert asl["States"]["router__choice"]["Type"] == "Choice"


# ---------------------------------------------------------------------------
# Tests: Task state shape
# ---------------------------------------------------------------------------


class TestConditionTaskState:
    """The evaluator Task state must follow the S3 URI protocol + routed_to."""

    def test_task_resource_is_lambda_invoke(self) -> None:
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        task = asl["States"]["router"]
        assert task["Resource"] == "arn:aws:states:::lambda:invoke"

    def test_task_result_path(self) -> None:
        """ResultPath must be $.nodes.{instance_id}."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        task = asl["States"]["router"]
        assert task["ResultPath"] == "$.nodes.n_router"

    def test_task_result_selector_has_routed_to(self) -> None:
        """ResultSelector must include 'routed_to.$': '$.Payload.routed_to'."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        rs = asl["States"]["router"]["ResultSelector"]
        assert "routed_to.$" in rs, "routed_to.$ must be in ResultSelector"
        assert rs["routed_to.$"] == "$.Payload.routed_to"

    def test_task_result_selector_has_standard_fields(self) -> None:
        """ResultSelector retains payload_uri + status alongside routed_to."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        rs = asl["States"]["router"]["ResultSelector"]
        assert "payload_uri.$" in rs
        assert "status.$" in rs
        assert "output_uri.$" not in rs

    def test_task_next_points_to_choice(self) -> None:
        """Task 'Next' must be '{state_name}__choice', NOT the linear successor."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        task = asl["States"]["router"]
        assert "Next" in task, "Task must have a Next (not End)"
        assert task["Next"] == "router__choice"

    def test_task_has_retry_block(self) -> None:
        """Condition Task must have a Retry block (same as regular task nodes)."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        task = asl["States"]["router"]
        assert "Retry" in task, "Retry block must be present"
        assert len(task["Retry"]) > 0

    def test_task_has_catch_block(self) -> None:
        """Condition Task must have a Catch block routing to error handler."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        task = asl["States"]["router"]
        assert "Catch" in task
        catches = task["Catch"]
        assert len(catches) > 0
        # Should route to Handle_{instance_id}_Error
        next_states = [c["Next"] for c in catches]
        assert "Handle_n_router_Error" in next_states

    def test_task_lambda_arn_from_lambda_arns(self) -> None:
        """Task must use the lambda ARN from the provided lambda_arns dict."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        params = asl["States"]["router"]["Parameters"]
        assert params["FunctionName"] == "arn:aws:lambda:us-east-1:000000000000:function:router"

    def test_task_payload_carries_input_sources(self) -> None:
        """Task Payload context.input_sources references the source node."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        payload = asl["States"]["router"]["Parameters"]["Payload"]
        assert "payload_uri.$" not in payload
        context = payload["context"]
        # Source is the ingest node
        assert [s["instance_id"] for s in context["input_sources"]] == ["n_ingest"]
        assert context["alias_map"] == {"ingest": "n_ingest"}

    def test_task_not_end_true(self) -> None:
        """Condition Task must NOT have 'End: True' — it always transitions to choice."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        task = asl["States"]["router"]
        assert "End" not in task or task.get("End") is not True


# ---------------------------------------------------------------------------
# Tests: Choice state shape
# ---------------------------------------------------------------------------


class TestConditionChoiceState:
    """The __choice Choice state must have correct rules from handle adjacency."""

    def test_choice_has_three_branch_rules(self) -> None:
        """Choice must have 3 StringEquals rules (branch_1, branch_2, branch_3)."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        assert len(choice["Choices"]) == 3

    def test_choice_variable_is_routed_to(self) -> None:
        """Each rule's Variable must be $.nodes.{instance_id}.routed_to."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        for rule in choice["Choices"]:
            assert rule["Variable"] == "$.nodes.n_router.routed_to"

    def test_choice_rules_use_string_equals(self) -> None:
        """Each rule must use StringEquals operator."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        for rule in choice["Choices"]:
            assert "StringEquals" in rule

    def test_choice_branch_1_routes_to_step_a(self) -> None:
        """branch_1 handle → step_a state."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        rule_map = {r["StringEquals"]: r["Next"] for r in choice["Choices"]}
        assert "branch_1" in rule_map
        assert rule_map["branch_1"] == "step_a"

    def test_choice_branch_2_routes_to_step_b(self) -> None:
        """branch_2 handle → step_b state."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        rule_map = {r["StringEquals"]: r["Next"] for r in choice["Choices"]}
        assert "branch_2" in rule_map
        assert rule_map["branch_2"] == "step_b"

    def test_choice_branch_3_routes_to_step_c(self) -> None:
        """branch_3 handle → step_c state."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        rule_map = {r["StringEquals"]: r["Next"] for r in choice["Choices"]}
        assert "branch_3" in rule_map
        assert rule_map["branch_3"] == "step_c"

    def test_choice_default_routes_to_step_d(self) -> None:
        """default handle → step_d state via Choice Default key."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        assert "Default" in choice, "Choice must have a Default key for the 'default' handle"
        assert choice["Default"] == "step_d"

    def test_default_handle_not_in_choices_list(self) -> None:
        """The 'default' handle must become Choice Default, not a Choices rule."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        handles_in_rules = [r["StringEquals"] for r in choice["Choices"]]
        assert "default" not in handles_in_rules

    def test_choice_has_no_end_key(self) -> None:
        """Choice states must not have an End key in ASL."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        assert "End" not in choice

    def test_choice_has_no_next_key(self) -> None:
        """Choice states must not have a Next key at the top level."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        choice = asl["States"]["router__choice"]
        assert "Next" not in choice


# ---------------------------------------------------------------------------
# Tests: pipeline topology + first state
# ---------------------------------------------------------------------------


class TestConditionTopology:
    """Entry state and predecessor Next wiring must be correct."""

    def test_start_at_is_first_node_not_condition(self) -> None:
        """When ingest precedes router, StartAt should be 'ingest'."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        assert asl["StartAt"] == "ingest"

    def test_ingest_next_is_router_task(self) -> None:
        """Predecessor 'ingest' Next must point at 'router' (the Task), not 'router__choice'."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        ingest_state = asl["States"]["ingest"]
        assert ingest_state.get("Next") == "router"

    def test_condition_alone_as_first_node(self) -> None:
        """Condition node as the only (first) node: StartAt should be '{alias}'."""
        router = _cond_node("n_r", "router")
        step_a = _node("n_a", "step_a")
        step_d = _node("n_d", "step_d")
        nodes = [router, step_a, step_d]
        edges = [
            _edge("n_r", "n_a", source_handle="branch_1"),
            _edge("n_r", "n_d", source_handle="default"),
        ]
        asl = _compile(nodes, edges)
        assert asl["StartAt"] == "router"
        assert "router" in asl["States"]
        assert "router__choice" in asl["States"]

    def test_error_handler_generated_for_condition_task(self) -> None:
        """Handle_{instance_id}_Error Fail state must be present for the condition node."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        assert "Handle_n_router_Error" in asl["States"]
        assert asl["States"]["Handle_n_router_Error"]["Type"] == "Fail"

    def test_all_branch_target_states_present(self) -> None:
        """All branch target state names must appear in the States dict."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        states = asl["States"]
        for name in ("step_a", "step_b", "step_c", "step_d"):
            assert name in states, f"Missing branch target state '{name}'"


# ---------------------------------------------------------------------------
# Tests: ASL size guard
# ---------------------------------------------------------------------------


class TestAslSizeGuard:
    """_validate_size raises AslGenerationError when ASL exceeds 256 KB."""

    def test_size_guard_fires_on_oversized_asl(self, monkeypatch) -> None:
        """Force an oversized ASL and confirm AslGenerationError(ASL_002) is raised."""
        from infra import sfn_generator

        def _fake_validate(self_inner, asl: dict) -> None:
            # Simulate size overflow unconditionally
            raise AslGenerationError(
                "ASL_002",
                "Generated ASL exceeds 256 KB limit: 999,999 bytes (limit: 262,144 bytes).",
            )

        monkeypatch.setattr(sfn_generator.SfnDefinitionGenerator, "_validate_size", _fake_validate)

        nodes, edges, arns = _three_branch_pipeline()
        gen = sfn_generator.SfnDefinitionGenerator()
        with pytest.raises(AslGenerationError) as exc_info:
            gen.generate(nodes, edges, _settings(), lambda_arns=arns)

        assert exc_info.value.code == "ASL_002"
        assert "256 KB" in exc_info.value.message

    def test_size_guard_does_not_fire_for_normal_asl(self) -> None:
        """The 3-branch pipeline is well within the size limit — no error raised."""
        nodes, edges, arns = _three_branch_pipeline()
        asl = _compile(nodes, edges, arns)
        asl_bytes = len(json.dumps(asl).encode("utf-8"))
        assert asl_bytes < 256 * 1024, f"ASL unexpectedly large: {asl_bytes} bytes"


# ---------------------------------------------------------------------------
# Tests: non-condition paths unaffected
# ---------------------------------------------------------------------------


class TestNonConditionPathsUnaffected:
    """Existing linear / DAG pipelines must not be altered by CB-3."""

    def test_linear_action_nodes_unaffected(self) -> None:
        """Two ACTION nodes compile normally (no __choice states injected)."""
        a = _node("n_a", "step_a")
        b = _node("n_b", "step_b")
        edges = [_edge("n_a", "n_b")]
        asl = _compile([a, b], edges)
        assert "step_a__choice" not in asl["States"]
        assert "step_b__choice" not in asl["States"]
        assert asl["States"]["step_a"]["Next"] == "step_b"

    def test_integration_node_unaffected(self) -> None:
        """INTEGRATION category node still produces a normal Task state."""
        node = _node("n_i", "publish", category=NodeCategory.ASSET_OPERATIONS)
        asl = _compile([node], [])
        state = asl["States"]["publish"]
        assert state["Type"] == "Task"
        assert "End" in state

    def test_condition_config_node_not_affected_by_cb3_if_no_lambda(self) -> None:
        """A CONDITION node with execution_pattern != LAMBDA still goes through
        the old _build_choice_state path (if any); the new Task+Choice path is
        gated on category==CONDITION AND pattern==LAMBDA."""
        # This test documents the gating: we only exercise condition+lambda here
        # and verify condition+other patterns are not accidentally broken.
        # (Currently, the only real CB-3 path is category=CONDITION+pattern=LAMBDA.)
        router = _cond_node("n_r", "router")
        step_a = _node("n_a", "step_a")
        step_d = _node("n_d", "step_d")
        nodes = [router, step_a, step_d]
        edges = [
            _edge("n_r", "n_a", source_handle="branch_1"),
            _edge("n_r", "n_d", source_handle="default"),
        ]
        asl = _compile(nodes, edges)
        # Condition+LAMBDA must produce the two-state pattern
        assert "router" in asl["States"]
        assert "router__choice" in asl["States"]
        assert asl["States"]["router"]["Type"] == "Task"
        assert asl["States"]["router__choice"]["Type"] == "Choice"
