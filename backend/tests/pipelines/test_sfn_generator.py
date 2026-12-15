"""Unit tests for SfnDefinitionGenerator.

These tests validate the S3 URI payload protocol introduced by task 7.4 of
the pipeline-system-implementation spec.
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
    RetryPolicy,
)
from infra.sfn_generator import (
    MAX_ASL_SIZE_BYTES,
    AslGenerationError,
    SfnDefinitionGenerator,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node(
    instance_id: str,
    alias: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    node_type: str = "test-node",
    retry_policy: RetryPolicy | None = None,
    configuration: dict | None = None,
    execution_pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
    version: str | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias,
        category=category,
        execution_pattern=execution_pattern,
        retry_policy=retry_policy,
        configuration=configuration or {},
        version=version,
    )


def _edge(
    source: str,
    target: str,
    edge_id: str = "",
    data_type: str = "any",
) -> EdgeConfig:
    return EdgeConfig(
        id=edge_id or f"{source}->{target}",
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type=data_type,
    )


def _settings() -> PipelineSettings:
    # A pipeline that sets 3 retries; unset, a step reads its node's max_retries (R44).
    return PipelineSettings(retry_attempts=3)


def _generic_retrier(retriers: list[dict]) -> dict:
    """Return the node's generic fallback retrier (the States.TaskFailed one).

    The Retry block now leads with the contract error-taxonomy retriers (each
    class with its own backoff); the node's own policy is the last, generic
    retrier keyed on States.TaskFailed.
    """
    for r in retriers:
        if "States.TaskFailed" in r.get("ErrorEquals", []):
            return r
    raise AssertionError(f"no generic States.TaskFailed retrier in {retriers}")


# ---------------------------------------------------------------------------
# Tests: basic generation
# ---------------------------------------------------------------------------


class TestBasicGeneration:
    """Test basic ASL generation scenarios."""

    def test_single_node_pipeline(self):
        """A single action node produces a valid ASL with StartAt and End."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "transcode")]
        asl = gen.generate(nodes, [], _settings())

        assert asl["StartAt"] == "transcode"
        assert "transcode" in asl["States"]
        state = asl["States"]["transcode"]
        assert state["Type"] == "Task"
        assert state["End"] is True
        assert state["ResultPath"] == "$.nodes.n_001"

    def test_linear_chain(self):
        """A→B→C produces correct Next references."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_001", "step_a"),
            _node("n_002", "step_b"),
            _node("n_003", "step_c"),
        ]
        edges = [
            _edge("n_001", "n_002"),
            _edge("n_002", "n_003"),
        ]
        asl = gen.generate(nodes, edges, _settings())

        assert asl["StartAt"] == "step_a"
        assert asl["States"]["step_a"]["Next"] == "step_b"
        assert asl["States"]["step_b"]["Next"] == "step_c"
        assert asl["States"]["step_c"]["End"] is True

    def test_trigger_nodes_excluded(self):
        """Trigger nodes are filtered out of the ASL."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_trigger", "my_trigger", category=NodeCategory.TRIGGER),
            _node("n_001", "process"),
        ]
        edges = [_edge("n_trigger", "n_001")]
        asl = gen.generate(nodes, edges, _settings())

        assert "my_trigger" not in asl["States"]
        assert asl["StartAt"] == "process"
        assert asl["States"]["process"]["End"] is True

    def test_empty_pipeline_raises(self):
        """Pipeline with only trigger nodes raises AslGenerationError."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_trigger", "trigger", category=NodeCategory.TRIGGER),
        ]
        with pytest.raises(AslGenerationError, match="ASL_001"):
            gen.generate(nodes, [], _settings())

    def test_no_nodes_raises(self):
        """Empty node list raises AslGenerationError."""
        gen = SfnDefinitionGenerator()
        with pytest.raises(AslGenerationError, match="ASL_001"):
            gen.generate([], [], _settings())


# ---------------------------------------------------------------------------
# Tests: state types
# ---------------------------------------------------------------------------


class TestStateTypes:
    """Test that different node categories produce correct state types."""

    def test_action_produces_task(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "action_node", category=NodeCategory.MEDIA_PROCESSING)]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["action_node"]["Type"] == "Task"

    def test_integration_produces_task(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "int_node", category=NodeCategory.ASSET_OPERATIONS)]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["int_node"]["Type"] == "Task"

    def test_compute_produces_task(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "comp_node", category=NodeCategory.MEDIA_PROCESSING)]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["comp_node"]["Type"] == "Task"

    def test_ai_produces_task(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "ai_node", category=NodeCategory.CONTENT_ANALYSIS)]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["ai_node"]["Type"] == "Task"

    def test_transform_produces_task(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "xform_node", category=NodeCategory.DATA_TRANSFORMATION)]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["xform_node"]["Type"] == "Task"

    def test_condition_lambda_produces_task_and_choice(self):
        """CB-3: condition+lambda emits Task evaluator + Choice router (two states)."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_001", "cond_node", category=NodeCategory.FLOW, node_type="conditional-branch")
        ]
        asl = gen.generate(nodes, [], _settings())
        # Entry state is Task (the evaluator)
        assert asl["States"]["cond_node"]["Type"] == "Task"
        # Router state is Choice
        assert asl["States"]["cond_node__choice"]["Type"] == "Choice"
        # Task Next points to the Choice state
        assert asl["States"]["cond_node"]["Next"] == "cond_node__choice"

    def test_flow_without_flow_type_produces_task(self):
        """A FLOW-categorised Lambda node with no explicit flow_type is a real
        action (send-email, generate-items) and must invoke its Lambda —
        defaulting to Pass silently skipped it (found live: generate-items
        compiled to a Pass so map-items had no upstream output)."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "flow_node", category=NodeCategory.FLOW)]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["flow_node"]["Type"] == "Task"

    def test_flow_explicit_pass_produces_pass(self):
        gen = SfnDefinitionGenerator()
        nodes = [
            _node(
                "n_001",
                "flow_node",
                category=NodeCategory.FLOW,
                configuration={"flow_type": "pass"},
            )
        ]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["flow_node"]["Type"] == "Pass"

    def test_flow_parallel_produces_parallel(self):
        gen = SfnDefinitionGenerator()
        nodes = [
            _node(
                "n_001",
                "par_node",
                category=NodeCategory.FLOW,
                configuration={"flow_type": "parallel"},
            )
        ]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["par_node"]["Type"] == "Parallel"

    def test_flow_parallel_ignores_request_supplied_branches(self):
        gen = SfnDefinitionGenerator()
        smuggled = {
            "start_at": "Evil",
            "states": {
                "Evil": {"Type": "Task", "Resource": "arn:aws:states:::lambda:invoke", "End": True}
            },
        }
        nodes = [
            _node(
                "n_001",
                "par_node",
                category=NodeCategory.FLOW,
                configuration={"flow_type": "parallel", "branches": [smuggled]},
            )
        ]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["par_node"]["Branches"] == [
            {"StartAt": "PassThrough", "States": {"PassThrough": {"Type": "Pass", "End": True}}}
        ]

    def test_flow_map_produces_map(self):
        gen = SfnDefinitionGenerator()
        nodes = [
            _node(
                "n_001",
                "map_node",
                category=NodeCategory.FLOW,
                configuration={"flow_type": "map", "items_path": "$.data"},
            )
        ]
        asl = gen.generate(nodes, [], _settings())
        state = asl["States"]["map_node"]
        assert state["Type"] == "Map"
        assert state["ItemsPath"] == "$.data"

    def test_flow_wait_produces_wait(self):
        gen = SfnDefinitionGenerator()
        nodes = [
            _node(
                "n_001",
                "wait_node",
                category=NodeCategory.FLOW,
                configuration={"flow_type": "wait", "wait_seconds": 30},
            )
        ]
        asl = gen.generate(nodes, [], _settings())
        state = asl["States"]["wait_node"]
        assert state["Type"] == "Wait"
        assert state["Seconds"] == 30

    def test_approval_produces_wait_for_task_token(self):
        gen = SfnDefinitionGenerator()
        nodes = [
            _node(
                "n_001",
                "review_node",
                category=NodeCategory.REVIEW,
                execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
            )
        ]
        asl = gen.generate(nodes, [], _settings())
        state = asl["States"]["review_node"]
        assert state["Type"] == "Task"
        assert "waitForTaskToken" in state["Resource"]

        payload = state["Parameters"]["Payload"]
        # Approval carries taskToken + input alongside the context block.
        # ``$$.Task.Token`` is the AWS-correct lookup path (Context Object,
        # not the state payload).
        assert payload["taskToken.$"] == "$$.Task.Token"
        assert payload["input.$"] == "$"
        # No SFN-state data threading — inputs come from S3 (input_sources).
        assert "payload_uri.$" not in payload
        assert payload["context"]["instance_id"] == "n_001"
        # First (and only) node has no inbound edges → empty input_sources.
        assert payload["context"]["input_sources"] == []

    def test_a_top_level_approval_selects_only_paths_the_review_service_SENDS(self):
        """The bug: it selected `$.Payload.*`, which a callback result never has.

        For `.waitForTaskToken` the Task result IS the `SendTaskSuccess` output, with
        no `{Payload, StatusCode}` envelope — that envelope only exists for a Lambda's
        own synchronous return. A ResultSelector JSONPath that matches nothing is a
        `States.Runtime` failure, so a top-level review died the moment a reviewer
        decided. Nothing caught it because no shipped template puts a review at the top
        level; the review-gated identity pipeline fans its review out inside a
        `map-items` Map, which compiles down a different path.
        """
        gen = SfnDefinitionGenerator()
        nodes = [
            _node(
                "n_001",
                "review_node",
                category=NodeCategory.REVIEW,
                execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
            )
        ]
        asl = gen.generate(nodes, [], _settings())
        selector = asl["States"]["review_node"]["ResultSelector"]

        # Read from the ROOT, never through a Lambda envelope.
        for path in selector.values():
            assert not path.startswith("$.Payload."), (
                f"{path} reads a Lambda envelope a task-token result does not have"
            )

        # `decision` is what the Choice router keys on, so it has to survive.
        assert selector == {"decision.$": "$.decision"}

    def test_the_approval_selector_names_only_UNIVERSAL_callback_fields(self):
        """Guards the field CHOICE, not just the root-vs-envelope shape.

        `status` is the obvious partner to `decision` and is what the synchronous
        selector retains — and selecting it here would break every review that TIMED
        OUT rather than being answered, because `reviews_scheduled` sends no `status`.
        The intersection of all three senders is reviewId / decision / revisionCycle.
        """
        universal = {"reviewId", "decision", "revisionCycle"}
        gen = SfnDefinitionGenerator()
        nodes = [
            _node(
                "n_001",
                "review_node",
                category=NodeCategory.REVIEW,
                execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
            )
        ]
        asl = gen.generate(nodes, [], _settings())
        selector = asl["States"]["review_node"]["ResultSelector"]

        for path in selector.values():
            field = path.removeprefix("$.")
            assert field in universal, (
                f"{field} is not sent by every review callback; selecting it fails "
                "the state on the paths that omit it"
            )


# ---------------------------------------------------------------------------
# Tests: retry and catch
# ---------------------------------------------------------------------------


class TestRetryAndCatch:
    """Test Retry and Catch block generation."""

    def test_default_retry_policy(self):
        """Default retry policy produces a Retry block with task-7.4 defaults."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step_a")]
        asl = gen.generate(nodes, [], _settings())
        state = asl["States"]["step_a"]

        assert "Retry" in state
        # The Retry block now leads with per-class taxonomy retriers; the node's
        # generic policy is the last (States.TaskFailed) retrier.
        retry = _generic_retrier(state["Retry"])
        assert retry["MaxAttempts"] == 3
        assert retry["BackoffRate"] == 2.0
        # upgrades the default initial interval to 30 seconds.
        assert retry["IntervalSeconds"] == 30

    def test_taxonomy_retriers_present_per_class(self):
        """Each retryable contract class gets its own Retry entry with its own backoff."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step_a")]
        asl = gen.generate(nodes, [], _settings())
        retriers = asl["States"]["step_a"]["Retry"]

        # Non-retryable classes: a MaxAttempts=0 entry that includes them.
        non_retry = next(r for r in retriers if r.get("MaxAttempts") == 0)
        for cls in ("NodePermanentError", "NodeContractError", "NodeCredentialError"):
            assert cls in non_retry["ErrorEquals"]
        # Throttled: 6 attempts, 5s, 300s ceiling.
        throttled = next(r for r in retriers if "NodeThrottledError" in r["ErrorEquals"])
        assert throttled["MaxAttempts"] == 6
        assert throttled["IntervalSeconds"] == 5
        assert throttled["MaxDelaySeconds"] == 300
        # Timeout: 3 attempts, 10s. Transient: 5 attempts, 2s.
        timeout = next(r for r in retriers if "NodeTimeoutError" in r["ErrorEquals"])
        assert timeout["MaxAttempts"] == 3
        assert timeout["IntervalSeconds"] == 10
        transient = next(r for r in retriers if "NodeTransientError" in r["ErrorEquals"])
        assert transient["MaxAttempts"] == 5
        # Lambda-native aliases share the class backoff.
        assert "Lambda.TooManyRequestsException" in throttled["ErrorEquals"]

    def test_custom_retry_policy(self):
        """Custom retry policy values are reflected in ASL (generic fallback retrier)."""
        gen = SfnDefinitionGenerator()
        policy = RetryPolicy(
            max_attempts=5,
            backoff_rate=3.0,
            interval_seconds=10,
        )
        nodes = [_node("n_001", "step_a", retry_policy=policy)]
        asl = gen.generate(nodes, [], _settings())
        retry = _generic_retrier(asl["States"]["step_a"]["Retry"])

        assert retry["MaxAttempts"] == 5
        assert retry["BackoffRate"] == 3.0
        assert retry["IntervalSeconds"] == 10

    def test_zero_max_attempts_no_generic_retry(self):
        """max_attempts=0 suppresses the node's generic retrier.

        The per-class taxonomy retriers are still emitted (a node opting out of
        its own retry must still never-retry a contract error and still back off
        a throttle), but there is no generic States.TaskFailed retrier.
        """
        gen = SfnDefinitionGenerator()
        policy = RetryPolicy(max_attempts=0)
        nodes = [_node("n_001", "step_a", retry_policy=policy)]
        asl = gen.generate(nodes, [], _settings())
        retriers = asl["States"]["step_a"].get("Retry", [])

        # No generic fallback retrier.
        assert all("States.TaskFailed" not in r.get("ErrorEquals", []) for r in retriers)
        # Taxonomy retriers still present.
        assert any("NodeThrottledError" in r.get("ErrorEquals", []) for r in retriers)

    def test_non_retryable_errors_excluded(self):
        """NON_RETRYABLE_ERRORS are excluded from the generic Retry ErrorEquals."""
        gen = SfnDefinitionGenerator()
        policy = RetryPolicy(
            max_attempts=3,
            retryable_errors=[
                "States.TaskFailed",
                "CircuitBreakerOpen",
                "States.Timeout",
                "ValidationError",
            ],
        )
        nodes = [_node("n_001", "step_a", retry_policy=policy)]
        asl = gen.generate(nodes, [], _settings())
        retry = _generic_retrier(asl["States"]["step_a"]["Retry"])

        assert "CircuitBreakerOpen" not in retry["ErrorEquals"]
        assert "States.Timeout" not in retry["ErrorEquals"]
        assert "ValidationError" not in retry["ErrorEquals"]
        assert "States.TaskFailed" in retry["ErrorEquals"]

    def test_catch_block_present(self):
        """Every Task state has a Catch block scoped to node-level errors."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step_a")]
        asl = gen.generate(nodes, [], _settings())
        state = asl["States"]["step_a"]

        assert "Catch" in state
        catch = state["Catch"][0]
        # Routes the taxonomy classes (correct NodeTimeoutError spelling) plus
        # the unclassified catch-all — NOT the old buggy "NodeTimeout".
        assert "NodeTimeoutError" in catch["ErrorEquals"]
        assert "NodeExecutionError" in catch["ErrorEquals"]
        assert "NodeContractError" in catch["ErrorEquals"]
        assert "NodeTimeout" not in catch["ErrorEquals"]
        assert catch["Next"] == "Handle_n_001_Error"
        assert catch["ResultPath"] == "$.nodes.n_001.error"

    def test_error_handler_state_exists(self):
        """Error handler Fail states are generated keyed by instance_id."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step_a")]
        asl = gen.generate(nodes, [], _settings())

        assert "Handle_n_001_Error" in asl["States"]
        handler = asl["States"]["Handle_n_001_Error"]
        assert handler["Type"] == "Fail"

    def test_retry_max_attempts_clamped_to_5(self):
        """max_attempts > 5 is clamped to 5 (generic fallback retrier)."""
        gen = SfnDefinitionGenerator()
        policy = RetryPolicy(max_attempts=10)
        nodes = [_node("n_001", "step_a", retry_policy=policy)]
        asl = gen.generate(nodes, [], _settings())
        retry = _generic_retrier(asl["States"]["step_a"]["Retry"])
        assert retry["MaxAttempts"] == 5

    def test_backoff_rate_minimum_1(self):
        """backoffRate < 1.0 is clamped to 1.0 (generic fallback retrier)."""
        gen = SfnDefinitionGenerator()
        policy = RetryPolicy(backoff_rate=0.5)
        nodes = [_node("n_001", "step_a", retry_policy=policy)]
        asl = gen.generate(nodes, [], _settings())
        retry = _generic_retrier(asl["States"]["step_a"]["Retry"])
        assert retry["BackoffRate"] == 1.0

    def test_interval_seconds_minimum_1(self):
        """intervalSeconds < 1 is clamped to 1 (generic fallback retrier)."""
        gen = SfnDefinitionGenerator()
        policy = RetryPolicy(interval_seconds=0)
        nodes = [_node("n_001", "step_a", retry_policy=policy)]
        asl = gen.generate(nodes, [], _settings())
        retry = _generic_retrier(asl["States"]["step_a"]["Retry"])
        assert retry["IntervalSeconds"] == 1


# ---------------------------------------------------------------------------
# Tests: ResultPath
# ---------------------------------------------------------------------------


class TestResultPath:
    """Test that node outputs are placed at ``$.nodes.{instance_id}``."""

    def test_task_result_path(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "my_step")]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["my_step"]["ResultPath"] == "$.nodes.n_001"

    def test_pass_result_path(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "pass_step", category=NodeCategory.FLOW)]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["pass_step"]["ResultPath"] == "$.nodes.n_001"

    def test_parallel_result_path(self):
        gen = SfnDefinitionGenerator()
        nodes = [
            _node(
                "n_001",
                "par_step",
                category=NodeCategory.FLOW,
                configuration={"flow_type": "parallel"},
            )
        ]
        asl = gen.generate(nodes, [], _settings())
        assert asl["States"]["par_step"]["ResultPath"] == "$.nodes.n_001"


# ---------------------------------------------------------------------------
# Tests: S3 URI payload protocol
# ---------------------------------------------------------------------------


class TestS3UriPayloadProtocol:
    """Validate the S3 URI payload protocol."""

    def test_first_state_has_empty_input_sources(self):
        """The first (root) node has no inbound edges → empty input_sources.

        The node middleware then reads the node's own seeded ``input.json``
        (written by the trigger worker) instead of assembling inputs from
        upstream node outputs.
        """
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_root", "first")]
        asl = gen.generate(nodes, [], _settings())

        payload = asl["States"]["first"]["Parameters"]["Payload"]
        assert "payload_uri.$" not in payload
        assert payload["context"]["input_sources"] == []

    def test_downstream_input_sources_reference_predecessor(self):
        """A downstream node's input_sources reference its inbound edge source."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_001", "step_a"),
            _node("n_002", "step_b"),
        ]
        edges = [_edge("n_001", "n_002")]
        asl = gen.generate(nodes, edges, _settings())

        first_sources = asl["States"]["step_a"]["Parameters"]["Payload"]["context"]["input_sources"]
        second_sources = asl["States"]["step_b"]["Parameters"]["Payload"]["context"][
            "input_sources"
        ]

        assert first_sources == []
        assert second_sources == [{"instance_id": "n_001", "alias": "step_a", "handle": "out"}]

    def test_no_inline_payload_data(self):
        """Parameters.Payload carries only the context block.

        Input data is assembled from S3 via ``context.input_sources`` — there
        is no inline payload and no ``payload_uri.$`` state threading.
        """
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step_a", configuration={"foo": "bar"})]
        asl = gen.generate(nodes, [], _settings())
        payload = asl["States"]["step_a"]["Parameters"]["Payload"]

        # The old shape passed the entire state via ``Payload.$: "$"``.
        assert "Payload.$" not in asl["States"]["step_a"]["Parameters"]
        # Only the context block should appear (no payload_uri threading).
        assert set(payload.keys()) == {"context"}

    def test_context_carries_static_and_dynamic_fields(self):
        """The context block mixes baked-in identity with $$ context lookups."""
        gen = SfnDefinitionGenerator()
        node = _node(
            "n_001",
            "step_a",
            node_type="send-email",
            configuration={"subject": "hi"},
            version="2.3.4",
        )
        asl = gen.generate([node], [], _settings())
        context = asl["States"]["step_a"]["Parameters"]["Payload"]["context"]

        # Static (baked at deploy time)
        assert context["node_id"] == "send-email"
        assert context["instance_id"] == "n_001"
        assert context["version"] == "2.3.4"
        assert context["config"] == {"subject": "hi"}

        # Dynamic (resolved at runtime from SFN context / state)
        assert context["pipeline_id.$"] == "$.context.pipeline_id"
        assert context["execution_id.$"] == "$$.Execution.Name"
        assert context["tenant_id.$"] == "$.context.tenant_id"
        assert context["retry_attempt.$"] == "$$.State.RetryCount"
        # Step identity + redrive epoch (per-step observability): the middleware
        # needs its own SFN state name to label the NodeRun events that populate
        # the step row's log/artifact coordinates, and the redrive epoch so the
        # I/O writer lands on the same ATTEMPT# row as the lifecycle writer.
        assert context["step_name.$"] == "$$.State.Name"
        assert context["redrive_epoch.$"] == "$$.Execution.RedriveCount"
        assert context["data_bucket.$"] == "$.context.data_bucket"
        assert context["derived_bucket.$"] == "$.context.derived_bucket"
        assert context["execution_prefix.$"] == "$.context.execution_prefix"
        # The run's correlation id, threaded from the StartExecution input. Without
        # it every node middleware minted its own, and a consumer pipeline started
        # by a node's event joined a story of one (found live).
        assert context["correlation_id.$"] == "$.context.correlation_id"

        # S3 input-assembly fields — a single root node has no inbound edges.
        assert context["input_sources"] == []
        assert context["alias_map"] == {}

    def test_every_node_payload_carries_step_identity(self):
        """EVERY compiled node payload carries ``step_name.$`` + ``redrive_epoch.$``.

        Structural guardrail: a node whose payload lacks ``step_name.$`` emits
        NodeRun events with no step name, so the step-I/O ingest consumer can
        only write the node-run pointer — the step row never gets its
        ``node_instance_id`` / ``log_group`` and per-step logs silently return
        an empty result. Walks nested wave ``Parallel`` branches too, since a
        wave member is compiled through a different code path.
        """
        gen = SfnDefinitionGenerator()
        # Mixed shapes: a root, a fan-out wave (two members), a fan-in, and an
        # approval node (task-token payload path).
        nodes = [
            _node("n_root", "ingest"),
            _node("n_b", "path_b"),
            _node("n_c", "path_c", category=NodeCategory.CONTENT_ANALYSIS),
            _node("n_agg", "aggregate"),
            _node(
                "n_appr",
                "review",
                category=NodeCategory.REVIEW,
                execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
            ),
        ]
        edges = [
            _edge("n_root", "n_b"),
            _edge("n_root", "n_c"),
            _edge("n_b", "n_agg"),
            _edge("n_c", "n_agg"),
            _edge("n_agg", "n_appr"),
        ]
        asl = gen.generate(nodes, edges, _settings())

        def _walk(states: dict) -> list[dict]:
            contexts: list[dict] = []
            for state in states.values():
                payload = state.get("Parameters", {}).get("Payload", {})
                if "context" in payload:
                    contexts.append(payload["context"])
                for branch in state.get("Branches", []):
                    contexts.extend(_walk(branch["States"]))
            return contexts

        contexts = _walk(asl["States"])
        assert len(contexts) == 5, f"Expected one payload per node, got {len(contexts)}"
        for context in contexts:
            assert context["step_name.$"] == "$$.State.Name", context["instance_id"]
            assert context["redrive_epoch.$"] == "$$.Execution.RedriveCount", context["instance_id"]

    def test_missing_version_falls_back_to_default(self):
        """NodeConfig without an explicit version gets the ``1.0.0`` default."""
        gen = SfnDefinitionGenerator()
        asl = gen.generate([_node("n_001", "step_a")], [], _settings())
        assert asl["States"]["step_a"]["Parameters"]["Payload"]["context"]["version"] == "1.0.0"

    def test_result_selector_strips_lambda_response(self):
        """ResultSelector retains only payload_uri + status (observability)."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step_a")]
        asl = gen.generate(nodes, [], _settings())
        selector = asl["States"]["step_a"]["ResultSelector"]

        assert selector == {
            "payload_uri.$": "$.Payload.payload_uri",
            "status.$": "$.Payload.status",
        }


# ---------------------------------------------------------------------------
# Tests: Lambda ARN integration
# ---------------------------------------------------------------------------


class TestLambdaArns:
    """Test that Lambda ARNs are correctly wired into Task states."""

    def test_custom_lambda_arn(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step_a")]
        arns = {"step_a": "arn:aws:lambda:us-east-1:123456789012:function:my-fn"}
        asl = gen.generate(nodes, [], _settings(), lambda_arns=arns)

        params = asl["States"]["step_a"]["Parameters"]
        assert params["FunctionName"] == arns["step_a"]
        # New shape: Payload is a structured object, not a JSONPath string.
        assert isinstance(params["Payload"], dict)
        assert "context" in params["Payload"]
        assert params["Payload"]["context"]["instance_id"] == "n_001"

    def test_placeholder_arn_when_missing(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step_a")]
        asl = gen.generate(nodes, [], _settings())

        params = asl["States"]["step_a"]["Parameters"]
        assert "placeholder" in params["FunctionName"]


# ---------------------------------------------------------------------------
# Tests: ASL size validation
# ---------------------------------------------------------------------------


class TestSizeValidation:
    """Test ASL size validation."""

    def test_valid_size_passes(self):
        """Normal pipeline is well under 256 KB."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step_a")]
        asl = gen.generate(nodes, [], _settings())
        size = len(json.dumps(asl).encode("utf-8"))
        assert size < MAX_ASL_SIZE_BYTES

    def test_oversized_asl_raises(self):
        """ASL exceeding 256 KB raises AslGenerationError."""
        gen = SfnDefinitionGenerator()
        # Create many nodes to push size over limit
        nodes = []
        edges = []
        for i in range(500):
            alias = f"step_{i:04d}_{'x' * 200}"
            nodes.append(_node(f"n_{i:04d}", alias))
            if i > 0:
                edges.append(_edge(f"n_{i - 1:04d}", f"n_{i:04d}"))

        with pytest.raises(AslGenerationError, match="ASL_002"):
            gen.generate(nodes, edges, _settings())


# ---------------------------------------------------------------------------
# Tests: topological sort
# ---------------------------------------------------------------------------


class TestTopologicalSort:
    """Test topological sort correctness."""

    def test_linear_order_preserved(self):
        """A→B→C sorts to [A, B, C]."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_a", "a"),
            _node("n_b", "b"),
            _node("n_c", "c"),
        ]
        edges = [_edge("n_a", "n_b"), _edge("n_b", "n_c")]
        sorted_nodes = gen._topological_sort(nodes, edges)
        aliases = [n.alias for n in sorted_nodes]
        assert aliases.index("a") < aliases.index("b") < aliases.index("c")

    def test_diamond_dag(self):
        """Diamond: A→B, A→C, B→D, C→D — A first, D last."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_a", "a"),
            _node("n_b", "b"),
            _node("n_c", "c"),
            _node("n_d", "d"),
        ]
        edges = [
            _edge("n_a", "n_b"),
            _edge("n_a", "n_c"),
            _edge("n_b", "n_d"),
            _edge("n_c", "n_d"),
        ]
        sorted_nodes = gen._topological_sort(nodes, edges)
        aliases = [n.alias for n in sorted_nodes]
        assert aliases[0] == "a"
        assert aliases[-1] == "d"

    def test_disconnected_nodes_included(self):
        """Disconnected nodes are still included in the sort."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_a", "a"),
            _node("n_b", "b"),
        ]
        sorted_nodes = gen._topological_sort(nodes, [])
        assert len(sorted_nodes) == 2


# ---------------------------------------------------------------------------
# Tests: ASL structural validity
# ---------------------------------------------------------------------------


class TestAslStructuralValidity:
    """Test that generated ASL has valid structure."""

    def test_start_at_exists_in_states(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "first")]
        asl = gen.generate(nodes, [], _settings())
        assert asl["StartAt"] in asl["States"]

    def test_all_next_references_valid(self):
        """All Next references point to existing states."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_001", "step_a"),
            _node("n_002", "step_b"),
            _node("n_003", "step_c"),
        ]
        edges = [_edge("n_001", "n_002"), _edge("n_002", "n_003")]
        asl = gen.generate(nodes, edges, _settings())

        all_state_names = set(asl["States"].keys())
        for name, state in asl["States"].items():
            if "Next" in state:
                assert state["Next"] in all_state_names, (
                    f"State '{name}' references non-existent state '{state['Next']}'"
                )

    def test_exactly_one_start_at(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "only")]
        asl = gen.generate(nodes, [], _settings())
        assert "StartAt" in asl
        assert isinstance(asl["StartAt"], str)

    def test_last_state_has_end(self):
        """The last state in a linear chain has End: true."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_001", "step_a"),
            _node("n_002", "step_b"),
        ]
        edges = [_edge("n_001", "n_002")]
        asl = gen.generate(nodes, edges, _settings())
        assert asl["States"]["step_b"]["End"] is True

    def test_comment_present(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_001", "step")]
        asl = gen.generate(nodes, [], _settings())
        assert "Comment" in asl

    def test_asl_is_valid_json(self):
        """Generated ASL can be serialized to valid JSON."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_001", "step_a"),
            _node("n_002", "step_b"),
        ]
        edges = [_edge("n_001", "n_002")]
        asl = gen.generate(nodes, edges, _settings())
        json_str = json.dumps(asl)
        parsed = json.loads(json_str)
        assert parsed["StartAt"] == asl["StartAt"]


# ---------------------------------------------------------------------------
# Tests: wave-based parallel fan-out (feed-forward DAGs)
# ---------------------------------------------------------------------------


def _diamond_nodes_edges() -> tuple[list[NodeConfig], list[EdgeConfig]]:
    """A→(B,C)→D diamond used across wave fan-out tests."""
    nodes = [
        _node("n_a", "a"),
        _node("n_b", "b"),
        _node("n_c", "c"),
        _node("n_d", "d"),
    ]
    edges = [
        _edge("n_a", "n_b"),
        _edge("n_a", "n_c"),
        _edge("n_b", "n_d"),
        _edge("n_c", "n_d"),
    ]
    return nodes, edges


class TestWaveFanOut:
    """Feed-forward DAGs emit synthetic Parallel states for multi-node waves."""

    def test_diamond_middle_wave_is_parallel(self):
        """A→(B,C)→D emits a Parallel state for the [B, C] wave."""
        gen = SfnDefinitionGenerator()
        nodes, edges = _diamond_nodes_edges()
        asl = gen.generate(nodes, edges, _settings())

        assert asl["StartAt"] == "a"
        assert "Wave_1" in asl["States"]
        wave = asl["States"]["Wave_1"]
        assert wave["Type"] == "Parallel"
        assert len(wave["Branches"]) == 2
        # a → Wave_1 → d (barrier semantics: d starts after both branches join)
        assert asl["States"]["a"]["Next"] == "Wave_1"
        assert wave["Next"] == "d"
        assert asl["States"]["d"]["End"] is True

    def test_parallel_preserves_context_via_null_result_path(self):
        """The synthetic Parallel discards branch output so $.context survives."""
        gen = SfnDefinitionGenerator()
        nodes, edges = _diamond_nodes_edges()
        asl = gen.generate(nodes, edges, _settings())
        assert asl["States"]["Wave_1"]["ResultPath"] is None

    def test_branch_states_are_terminal_with_inline_error_handler(self):
        """Each branch node is terminal and carries its handler inside the branch."""
        gen = SfnDefinitionGenerator()
        nodes, edges = _diamond_nodes_edges()
        asl = gen.generate(nodes, edges, _settings())

        branches = {br["StartAt"]: br for br in asl["States"]["Wave_1"]["Branches"]}
        assert set(branches) == {"b", "c"}

        b_branch = branches["b"]
        assert b_branch["States"]["b"]["End"] is True
        assert b_branch["States"]["b"]["Catch"][0]["Next"] == "Handle_n_b_Error"
        # The Fail handler lives inside the branch (SFN scopes Catch.Next to the
        # branch's own States), not at the top level.
        assert "Handle_n_b_Error" in b_branch["States"]
        assert "Handle_n_b_Error" not in asl["States"]

    def test_top_level_handlers_only_for_single_node_waves(self):
        """Single-node-wave nodes keep their handlers at the top level."""
        gen = SfnDefinitionGenerator()
        nodes, edges = _diamond_nodes_edges()
        asl = gen.generate(nodes, edges, _settings())

        assert "Handle_n_a_Error" in asl["States"]
        assert "Handle_n_d_Error" in asl["States"]

    def test_wave_membership_mirrors_generated_asl(self):
        """wave_membership names waves + members exactly like generate()."""
        gen = SfnDefinitionGenerator()
        nodes, edges = _diamond_nodes_edges()
        asl = gen.generate(nodes, edges, _settings())

        membership = gen.wave_membership(nodes, edges)
        assert membership == {"Wave_1": ["b", "c"]}
        # Every computed wave exists in the compiled ASL as a Parallel state
        # whose branches start at exactly the computed member states.
        for wave_name, members in membership.items():
            state = asl["States"][wave_name]
            assert state["Type"] == "Parallel"
            assert sorted(br["StartAt"] for br in state["Branches"]) == sorted(members)

    def test_wave_membership_empty_for_linear_pipeline(self):
        """A straight chain has only single-node waves — no containers."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_a", "a"), _node("n_b", "b")]
        edges = [_edge("n_a", "n_b")]
        assert gen.wave_membership(nodes, edges) == {}

    def test_wave_membership_empty_for_branching_pipeline(self):
        """Choice pipelines compile sequentially — never synthetic waves."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_a", "a"),
            _node(
                "n_choice",
                "router",
                category=NodeCategory.FLOW,
                node_type="conditional-branch",
                configuration={
                    "branches": [
                        {"id": "yes", "label": "Yes"},
                        {"id": "no", "label": "No"},
                    ]
                },
            ),
        ]
        edges = [_edge("n_a", "n_choice")]
        assert gen.wave_membership(nodes, edges) == {}

    def test_wave_membership_ignores_triggers(self):
        """Trigger nodes never join waves (they are not SFN states)."""
        gen = SfnDefinitionGenerator()
        trigger = _node("n_t", "trigger", category=NodeCategory.TRIGGER)
        nodes, edges = _diamond_nodes_edges()
        membership = gen.wave_membership([trigger, *nodes], edges)
        assert membership == {"Wave_1": ["b", "c"]}

    def test_fan_in_node_reads_all_predecessors(self):
        """The join node's input_sources reference every inbound edge source."""
        gen = SfnDefinitionGenerator()
        nodes, edges = _diamond_nodes_edges()
        asl = gen.generate(nodes, edges, _settings())

        branches = {br["StartAt"]: br for br in asl["States"]["Wave_1"]["Branches"]}
        b_sources = branches["b"]["States"]["b"]["Parameters"]["Payload"]["context"][
            "input_sources"
        ]
        assert b_sources == [{"instance_id": "n_a", "alias": "a", "handle": "out"}]

        d_sources = asl["States"]["d"]["Parameters"]["Payload"]["context"]["input_sources"]
        assert {s["instance_id"] for s in d_sources} == {"n_b", "n_c"}

    def test_all_next_references_valid_with_parallel(self):
        """Every Next (top-level and in-branch) resolves to an existing state."""
        gen = SfnDefinitionGenerator()
        nodes, edges = _diamond_nodes_edges()
        asl = gen.generate(nodes, edges, _settings())

        top_level = set(asl["States"].keys())
        for name, state in asl["States"].items():
            if state.get("Type") == "Parallel":
                for branch in state["Branches"]:
                    branch_states = set(branch["States"].keys())
                    for bstate in branch["States"].values():
                        for catch in bstate.get("Catch", []):
                            assert catch["Next"] in branch_states
            if "Next" in state:
                assert state["Next"] in top_level, f"{name} → {state['Next']}"

    def test_two_independent_roots_form_parallel_wave_zero(self):
        """Disconnected roots run concurrently in wave 0 (StartAt=Wave_0)."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_a", "a"), _node("n_b", "b")]
        asl = gen.generate(nodes, [], _settings())

        assert asl["StartAt"] == "Wave_0"
        assert asl["States"]["Wave_0"]["Type"] == "Parallel"
        assert asl["States"]["Wave_0"]["End"] is True

    def test_wide_fan_out_single_parallel(self):
        """A hub feeding N leaves emits one Parallel with N branches."""
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_hub", "hub")]
        edges = []
        for i in range(6):
            nodes.append(_node(f"n_leaf{i}", f"leaf{i}"))
            edges.append(_edge("n_hub", f"n_leaf{i}"))
        asl = gen.generate(nodes, edges, _settings())

        assert asl["States"]["hub"]["Next"] == "Wave_1"
        wave = asl["States"]["Wave_1"]
        assert wave["Type"] == "Parallel"
        assert len(wave["Branches"]) == 6
        assert wave["End"] is True


class TestTriggerInstancesInContext:
    """The context names the trigger instances, so the middleware's resolver can
    limit its trigger-payload fallback to them (a missing output.json of any other
    node must fail its references, not resolve against trigger data)."""

    def test_trigger_aliases_become_trigger_instances(self):
        gen = SfnDefinitionGenerator()
        nodes = [_node("n_a", "a"), _node("n_b", "b")]
        asl = gen.generate(
            nodes,
            [_edge("n_a", "n_b")],
            _settings(),
            trigger_aliases={"manual_trigger": "n_trigger", "s3_trigger": "n_trigger_2"},
        )
        for name in ("a", "b"):
            context = asl["States"][name]["Parameters"]["Payload"]["context"]
            assert context["trigger_instances"] == ["n_trigger", "n_trigger_2"]
            assert context["aliases"]["manual_trigger"] == "n_trigger"

    def test_no_triggers_means_an_empty_list(self):
        asl = SfnDefinitionGenerator().generate([_node("n_a", "a")], [], _settings())
        assert asl["States"]["a"]["Parameters"]["Payload"]["context"]["trigger_instances"] == []
