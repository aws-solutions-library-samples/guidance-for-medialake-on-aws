"""Tests for SFN Generator TASK_TOKEN execution pattern.

:
- Task state with Resource "arn:aws:states:::lambda:invoke.waitForTaskToken"
- Payload contains "taskToken.$": "$$.Task.Token"
- TimeoutSeconds from config (default 21600); HeartbeatSeconds only when
  the node configures it explicitly (never defaulted)
- Retry and Catch blocks consistent with other patterns
"""

from __future__ import annotations

from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
    RetryPolicy,
)
from hypothesis import given, settings
from hypothesis import strategies as st
from infra.sfn_generator import SfnDefinitionGenerator

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _task_token_node(
    instance_id: str = "n_wait_001",
    alias: str = "wait_for_job",
    category: NodeCategory = NodeCategory.ASSET_OPERATIONS,
    configuration: dict | None = None,
    retry_policy: RetryPolicy | None = None,
    version: str | None = None,
) -> NodeConfig:
    """Create a task_token node for testing."""
    return NodeConfig(
        instance_id=instance_id,
        node_type="core/wait-for-async-job",
        alias=alias,
        category=category,
        execution_pattern=ExecutionPattern.TASK_TOKEN,
        configuration=configuration or {},
        retry_policy=retry_policy,
        version=version,
    )


def _node(
    instance_id: str,
    alias: str,
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    execution_pattern: ExecutionPattern = ExecutionPattern.LAMBDA,
    configuration: dict | None = None,
) -> NodeConfig:
    """Create a standard Lambda node for testing."""
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-node",
        alias=alias,
        category=category,
        execution_pattern=execution_pattern,
        configuration=configuration or {},
    )


def _edge(source: str, target: str) -> EdgeConfig:
    return EdgeConfig(
        id=f"{source}->{target}",
        source=source,
        source_handle="out",
        target=target,
        target_handle="in",
        data_type="any",
    )


def _settings() -> PipelineSettings:
    # A pipeline that sets 3 retries; unset, a step reads its node's max_retries (R44).
    return PipelineSettings(retry_attempts=3)


def _generate_task_token_asl(
    configuration: dict | None = None,
    retry_policy: RetryPolicy | None = None,
    lambda_arns: dict[str, str] | None = None,
) -> dict:
    """Generate ASL for a single task_token node and return the state dict."""
    gen = SfnDefinitionGenerator()
    node = _task_token_node(configuration=configuration, retry_policy=retry_policy)
    asl = gen.generate([node], [], _settings(), lambda_arns=lambda_arns)
    return asl["States"]["wait_for_job"]


# ---------------------------------------------------------------------------
# Property-Based Tests
# ---------------------------------------------------------------------------


class TestTaskTokenPropertyTests:
    """SFN Generator TASK_TOKEN ASL output.


    For any node configuration with execution_pattern="task_token", the
    SFN_Generator SHALL produce a Task state with:
    - Resource="arn:aws:states:::lambda:invoke.waitForTaskToken"
    - Payload containing "taskToken.$": "$$.Task.Token"
    - TimeoutSeconds matching the configured value (default 21600)
    - HeartbeatSeconds matching the configured value, clamped strictly below
      TimeoutSeconds, and absent entirely when not configured
    """

    @settings(max_examples=50)
    @given(
        timeout_seconds=st.integers(min_value=60, max_value=86400),
        heartbeat_seconds=st.integers(min_value=30, max_value=3600),
    )
    def test_task_token_resource_arn(self, timeout_seconds: int, heartbeat_seconds: int):
        """Resource is always.waitForTaskToken regardless of config values."""
        state = _generate_task_token_asl(
            configuration={
                "timeout_seconds": timeout_seconds,
                "heartbeat_seconds": heartbeat_seconds,
            }
        )
        assert state["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"

    @settings(max_examples=50)
    @given(
        timeout_seconds=st.integers(min_value=60, max_value=86400),
        heartbeat_seconds=st.integers(min_value=30, max_value=3600),
    )
    def test_task_token_injected_in_payload(self, timeout_seconds: int, heartbeat_seconds: int):
        """Payload always contains taskToken.$: "$$.Task.Token"."""
        state = _generate_task_token_asl(
            configuration={
                "timeout_seconds": timeout_seconds,
                "heartbeat_seconds": heartbeat_seconds,
            }
        )
        payload = state["Parameters"]["Payload"]
        assert "taskToken.$" in payload
        assert payload["taskToken.$"] == "$$.Task.Token"

    @settings(max_examples=50)
    @given(
        timeout_seconds=st.integers(min_value=60, max_value=86400),
        heartbeat_seconds=st.integers(min_value=30, max_value=3600),
    )
    def test_timeout_matches_config(self, timeout_seconds: int, heartbeat_seconds: int):
        """TimeoutSeconds matches configured value."""
        state = _generate_task_token_asl(
            configuration={
                "timeout_seconds": timeout_seconds,
                "heartbeat_seconds": heartbeat_seconds,
            }
        )
        assert state["TimeoutSeconds"] == timeout_seconds

    @settings(max_examples=50)
    @given(
        timeout_seconds=st.integers(min_value=60, max_value=86400),
        heartbeat_seconds=st.integers(min_value=30, max_value=3600),
    )
    def test_heartbeat_matches_config(self, timeout_seconds: int, heartbeat_seconds: int):
        """an explicit HeartbeatSeconds is honoured, clamped strictly
        below TimeoutSeconds because ASL rejects HeartbeatSeconds >=
        TimeoutSeconds."""
        state = _generate_task_token_asl(
            configuration={
                "timeout_seconds": timeout_seconds,
                "heartbeat_seconds": heartbeat_seconds,
            }
        )
        assert state["HeartbeatSeconds"] == min(heartbeat_seconds, timeout_seconds - 1)
        assert state["HeartbeatSeconds"] < state["TimeoutSeconds"]

    @settings(max_examples=30)
    @given(
        timeout_seconds=st.integers(min_value=60, max_value=86400),
        heartbeat_seconds=st.integers(min_value=30, max_value=3600),
    )
    def test_retry_and_catch_always_present(self, timeout_seconds: int, heartbeat_seconds: int):
        """Retry and Catch blocks are always present."""
        state = _generate_task_token_asl(
            configuration={
                "timeout_seconds": timeout_seconds,
                "heartbeat_seconds": heartbeat_seconds,
            }
        )
        assert "Retry" in state
        assert "Catch" in state
        assert len(state["Catch"]) >= 2  # At least heartbeat + timeout catches


# ---------------------------------------------------------------------------
# Unit Tests
# ---------------------------------------------------------------------------


class TestTaskTokenResourceArn:
    """Test generated ASL contains correct Resource ARN."""

    def test_resource_is_wait_for_task_token(self):
        """Task state uses .waitForTaskToken resource."""
        state = _generate_task_token_asl()
        assert state["Type"] == "Task"
        assert state["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"

    def test_resource_differs_from_standard_task(self):
        """Standard lambda:invoke is NOT used for task_token nodes."""
        state = _generate_task_token_asl()
        assert state["Resource"] != "arn:aws:states:::lambda:invoke"


class TestTaskTokenPayload:
    """Test taskToken injection via "$$.Task.Token" in Payload."""

    def test_task_token_in_payload(self):
        """Payload contains taskToken.$ pointing to SFN context object."""
        state = _generate_task_token_asl()
        payload = state["Parameters"]["Payload"]
        assert payload["taskToken.$"] == "$$.Task.Token"

    def test_payload_has_context_no_uri_threading(self):
        """Payload carries the context block; no payload_uri state threading."""
        state = _generate_task_token_asl()
        payload = state["Parameters"]["Payload"]
        assert "payload_uri.$" not in payload
        assert "context" in payload
        assert "input_sources" in payload["context"]

    def test_payload_context_has_standard_fields(self):
        """Context block has all standard dynamic/static fields."""
        state = _generate_task_token_asl()
        context = state["Parameters"]["Payload"]["context"]
        assert context["pipeline_id.$"] == "$.context.pipeline_id"
        assert context["execution_id.$"] == "$$.Execution.Name"
        assert context["tenant_id.$"] == "$.context.tenant_id"
        assert context["instance_id"] == "n_wait_001"
        assert context["node_id"] == "core/wait-for-async-job"

    def test_no_input_dollar_in_payload(self):
        """Unlike approval nodes, task_token nodes don't include input.$."""
        state = _generate_task_token_asl()
        payload = state["Parameters"]["Payload"]
        assert "input.$" not in payload


class TestTaskTokenTimeoutAndHeartbeat:
    """Test TimeoutSeconds and HeartbeatSeconds from config."""

    def test_custom_timeout(self):
        """TimeoutSeconds reflects configured value."""
        state = _generate_task_token_asl(configuration={"timeout_seconds": 3600})
        assert state["TimeoutSeconds"] == 3600

    def test_custom_heartbeat(self):
        """HeartbeatSeconds reflects configured value."""
        state = _generate_task_token_asl(configuration={"heartbeat_seconds": 120})
        assert state["HeartbeatSeconds"] == 120

    def test_default_timeout_21600(self):
        """Default TimeoutSeconds is 21600 (6h) when not specified — transcode
        time scales with source duration, and feature-length MediaConvert jobs
        regularly exceed 2h. Per-pipeline override: the wait node's
        timeout_seconds config field."""
        state = _generate_task_token_asl(configuration={})
        assert state["TimeoutSeconds"] == 21600

    def test_heartbeat_never_defaulted(self):
        """No HeartbeatSeconds is emitted when the node does not configure one.

        Regression guard. A defaulted 2100s (35 min) heartbeat silently
        overrode the timeout the pipeline actually asked for: the default video
        pipeline configures 28800s (8h) and every execution died at 35 minutes
        with States.HeartbeatTimeout. TimeoutSeconds plus the stale-job
        sweeper's timeout_at check already bound the job, so the heartbeat only
        added a second, shorter deadline tied to a 15-minute cron."""
        state = _generate_task_token_asl(configuration={})
        assert "HeartbeatSeconds" not in state

    def test_multi_hour_timeout_has_no_shorter_heartbeat(self):
        """A multi-hour wait is bounded only by its own timeout.

        Mirrors the default video pipeline's wait nodes (timeout_seconds=28800):
        the state must be able to sit parked for the full 8 hours."""
        state = _generate_task_token_asl(configuration={"timeout_seconds": 28800})
        assert state["TimeoutSeconds"] == 28800
        assert "HeartbeatSeconds" not in state

    def test_no_heartbeat_for_short_timeout_either(self):
        """A short timeout also gets no heartbeat — TimeoutSeconds bounds it."""
        state = _generate_task_token_asl(configuration={"timeout_seconds": 600})
        assert state["TimeoutSeconds"] == 600
        assert "HeartbeatSeconds" not in state

    def test_explicit_heartbeat_honoured(self):
        """An explicitly configured heartbeat that fits is passed through."""
        state = _generate_task_token_asl(
            configuration={"timeout_seconds": 7200, "heartbeat_seconds": 1800}
        )
        assert state["HeartbeatSeconds"] == 1800

    def test_explicit_heartbeat_clamped_below_timeout(self):
        """An explicit heartbeat wider than the timeout is clamped strictly
        below it — ASL rejects HeartbeatSeconds >= TimeoutSeconds."""
        state = _generate_task_token_asl(
            configuration={"timeout_seconds": 600, "heartbeat_seconds": 3600}
        )
        assert state["TimeoutSeconds"] == 600
        assert state["HeartbeatSeconds"] == 599

    def test_default_timeout_only_when_empty_config(self):
        """Empty config yields the timeout default and no heartbeat."""
        state = _generate_task_token_asl(configuration={})
        assert state["TimeoutSeconds"] == 21600
        assert "HeartbeatSeconds" not in state


class TestTaskTokenRetryBlocks:
    """Test Retry and Catch blocks present."""

    def test_retry_block_present_with_defaults(self):
        """Default retry policy produces the guard plus a States.TaskFailed Retry block.

        The wave generator emits one Retry entry scoped to ``States.TaskFailed``
        using the task-7.4 defaults (3 attempts, 2.0 backoff, 30s interval). An
        ``ExternalJobFailed`` guard with ``MaxAttempts: 0`` is prepended so a
        terminal provider failure is NOT swallowed by that catch-all (retrying a
        dead provider job re-waits on the same id and hangs the execution).
        """
        state = _generate_task_token_asl()
        assert "Retry" in state
        error_lists = [r["ErrorEquals"] for r in state["Retry"]]
        # ExternalJobFailed guard is first (MaxAttempts=0); the generic
        # States.TaskFailed retrier is last; the per-class taxonomy retriers sit
        # between them.
        assert error_lists[0] == ["ExternalJobFailed"]
        assert state["Retry"][0]["MaxAttempts"] == 0
        assert error_lists[-1] == ["States.TaskFailed"]
        standard = state["Retry"][-1]
        assert standard["MaxAttempts"] == 3
        assert standard["BackoffRate"] == 2.0
        assert standard["IntervalSeconds"] == 30
        # Taxonomy retriers are present between the guard and the fallback.
        assert any("NodeThrottledError" in e for e in error_lists)

    def test_throttle_retry_block(self):
        """The generic (States.TaskFailed) Retry block carries the task-7.4 backoff."""
        state = _generate_task_token_asl()
        retry = next(r for r in state["Retry"] if r["ErrorEquals"] == ["States.TaskFailed"])
        assert retry["MaxAttempts"] == 3
        assert retry["IntervalSeconds"] == 30
        assert retry["BackoffRate"] == 2.0

    def test_custom_retry_policy(self):
        """Custom retry policy values shape the States.TaskFailed block."""
        policy = RetryPolicy(max_attempts=2, backoff_rate=1.5, interval_seconds=10)
        state = _generate_task_token_asl(retry_policy=policy)
        error_lists = [r["ErrorEquals"] for r in state["Retry"]]
        assert error_lists[0] == ["ExternalJobFailed"]
        assert error_lists[-1] == ["States.TaskFailed"]
        standard = state["Retry"][-1]
        assert standard["MaxAttempts"] == 2
        assert standard["BackoffRate"] == 1.5
        assert standard["IntervalSeconds"] == 10

    def test_terminal_external_job_failure_is_never_retried(self):
        """``ExternalJobFailed`` must be guarded ahead of the catch-all retrier.

        Regression guard for a hung execution: a MediaConvert job reached terminal
        ERROR, the router raised ``TaskFailed(ExternalJobFailed)``, the generic
        ``States.TaskFailed`` retrier matched it, and the state re-registered a wait
        against the SAME (already dead) provider job id — so no further completion
        event could ever arrive and the execution ran until its 6h timeout.
        """
        state = _generate_task_token_asl()
        retry = state["Retry"]
        guard_index = next(
            i for i, r in enumerate(retry) if "ExternalJobFailed" in r["ErrorEquals"]
        )
        catch_all_index = next(
            i for i, r in enumerate(retry) if "States.TaskFailed" in r["ErrorEquals"]
        )
        # ASL evaluates Retriers in order: the guard must come first to win.
        assert guard_index < catch_all_index
        assert retry[guard_index]["MaxAttempts"] == 0

    def test_zero_retry_no_block(self):
        """max_attempts=0 suppresses the node's GENERIC retrier.

        The per-class taxonomy retriers (incl. the ``ExternalJobFailed`` guard
        and the non-retryable/throttled/timeout/transient entries) are still
        emitted — a node opting out of its own retry must still never-retry a
        contract error and still back off a throttle — but there is no generic
        ``States.TaskFailed`` retrier.
        """
        policy = RetryPolicy(max_attempts=0)
        state = _generate_task_token_asl(retry_policy=policy)
        retriers = state.get("Retry", [])
        # No generic fallback retrier.
        assert all("States.TaskFailed" not in r.get("ErrorEquals", []) for r in retriers)
        # The external-job guard and taxonomy retriers remain.
        assert any(r.get("ErrorEquals") == ["ExternalJobFailed"] for r in retriers)
        assert any("NodeThrottledError" in r.get("ErrorEquals", []) for r in retriers)


class TestTaskTokenCatchBlocks:
    """Test Catch blocks for States.HeartbeatTimeout and States.Timeout."""

    def test_catch_block_has_heartbeat_entry(self):
        """Catch includes States.HeartbeatTimeout routing to reconciliation."""
        state = _generate_task_token_asl()
        catch = state["Catch"]
        heartbeat_catches = [c for c in catch if "States.HeartbeatTimeout" in c["ErrorEquals"]]
        assert len(heartbeat_catches) == 1

    def test_heartbeat_catch_routes_to_reconciliation(self):
        """States.HeartbeatTimeout routes to Handle_{id}_Heartbeat state."""
        state = _generate_task_token_asl()
        catch = state["Catch"]
        heartbeat_catch = next(c for c in catch if "States.HeartbeatTimeout" in c["ErrorEquals"])
        assert heartbeat_catch["Next"] == "Handle_n_wait_001_Heartbeat"
        assert heartbeat_catch["ResultPath"] == "$.nodes.n_wait_001.error"

    def test_catch_block_has_timeout_entry(self):
        """Catch includes States.Timeout routing to error handler."""
        state = _generate_task_token_asl()
        catch = state["Catch"]
        timeout_catches = [c for c in catch if "States.Timeout" in c["ErrorEquals"]]
        assert len(timeout_catches) == 1

    def test_timeout_catch_routes_to_error_handler(self):
        """States.Timeout routes to Handle_{id}_Error state."""
        state = _generate_task_token_asl()
        catch = state["Catch"]
        timeout_catch = next(c for c in catch if "States.Timeout" in c["ErrorEquals"])
        assert timeout_catch["Next"] == "Handle_n_wait_001_Error"

    def test_catch_block_has_node_error_entry(self):
        """Catch includes the contract error taxonomy entry."""
        state = _generate_task_token_asl()
        catch = state["Catch"]
        node_error_catches = [c for c in catch if "NodeExecutionError" in c["ErrorEquals"]]
        assert len(node_error_catches) == 1

    def test_catch_order_heartbeat_first(self):
        """Heartbeat catch is first (most specific), then timeout, external job, node errors."""
        state = _generate_task_token_asl()
        catch = state["Catch"]
        assert catch[0]["ErrorEquals"] == ["States.HeartbeatTimeout"]
        assert catch[1]["ErrorEquals"] == ["States.Timeout"]
        assert catch[2]["ErrorEquals"] == ["ExternalJobFailed"]
        # Node-error catch now routes the full taxonomy (correct NodeTimeoutError
        # spelling) + the NodeExecutionError catch-all.
        assert "NodeTimeoutError" in catch[3]["ErrorEquals"]
        assert "NodeExecutionError" in catch[3]["ErrorEquals"]
        assert "NodeTimeout" not in catch[3]["ErrorEquals"]

    def test_external_job_failure_routes_to_node_error_handler(self):
        """A terminal provider failure is handled as a node failure, not left unhandled.

        Without this Catch entry ``ExternalJobFailed`` propagates as an unhandled Task
        failure, so the step is never recorded and the UI shows no reason for the stop.
        """
        state = _generate_task_token_asl()
        entry = next(c for c in state["Catch"] if "ExternalJobFailed" in c["ErrorEquals"])
        assert entry["Next"] == "Handle_n_wait_001_Error"
        assert entry["ResultPath"] == "$.nodes.n_wait_001.error"


class TestTaskTokenErrorHandlerStates:
    """Test that error handler states are generated for task_token nodes."""

    def test_error_handler_state_exists(self):
        """Handle_{id}_Error Fail state is generated."""
        gen = SfnDefinitionGenerator()
        node = _task_token_node()
        asl = gen.generate([node], [], _settings())
        assert "Handle_n_wait_001_Error" in asl["States"]
        handler = asl["States"]["Handle_n_wait_001_Error"]
        assert handler["Type"] == "Fail"
        assert handler["Error"] == "NodeExecutionFailed"

    def test_heartbeat_handler_state_exists(self):
        """Handle_{id}_Heartbeat Fail state is generated for task_token nodes."""
        gen = SfnDefinitionGenerator()
        node = _task_token_node()
        asl = gen.generate([node], [], _settings())
        assert "Handle_n_wait_001_Heartbeat" in asl["States"]
        handler = asl["States"]["Handle_n_wait_001_Heartbeat"]
        assert handler["Type"] == "Fail"
        assert handler["Error"] == "HeartbeatTimeout"

    def test_heartbeat_handler_cause_message(self):
        """Heartbeat handler has descriptive cause message."""
        gen = SfnDefinitionGenerator()
        node = _task_token_node()
        asl = gen.generate([node], [], _settings())
        handler = asl["States"]["Handle_n_wait_001_Heartbeat"]
        assert "heartbeat" in handler["Cause"].lower()


class TestTaskTokenInPipeline:
    """Test task_token node in a multi-node pipeline context."""

    def test_task_token_in_chain(self):
        """Task_token node works correctly in a linear chain."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_001", "submit"),
            _task_token_node(instance_id="n_002", alias="wait_for_job"),
            _node("n_003", "finalize"),
        ]
        edges = [_edge("n_001", "n_002"), _edge("n_002", "n_003")]
        asl = gen.generate(nodes, edges, _settings())

        # Submit is standard task
        assert asl["States"]["submit"]["Resource"] == "arn:aws:states:::lambda:invoke"
        # Wait is task_token
        assert (
            asl["States"]["wait_for_job"]["Resource"]
            == "arn:aws:states:::lambda:invoke.waitForTaskToken"
        )
        # Finalize is standard task
        assert asl["States"]["finalize"]["Resource"] == "arn:aws:states:::lambda:invoke"

        # Chain is correct
        assert asl["States"]["submit"]["Next"] == "wait_for_job"
        assert asl["States"]["wait_for_job"]["Next"] == "finalize"
        assert asl["States"]["finalize"]["End"] is True

    def test_task_token_reads_from_predecessor(self):
        """Task_token node's input_sources reference its predecessor."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_001", "submit"),
            _task_token_node(instance_id="n_002", alias="wait_for_job"),
        ]
        edges = [_edge("n_001", "n_002")]
        asl = gen.generate(nodes, edges, _settings())

        context = asl["States"]["wait_for_job"]["Parameters"]["Payload"]["context"]
        assert "payload_uri.$" not in asl["States"]["wait_for_job"]["Parameters"]["Payload"]
        assert len(context["input_sources"]) == 1
        assert context["input_sources"][0]["instance_id"] == "n_001"
        assert context["input_sources"][0]["alias"] == "submit"

    def test_task_token_result_path(self):
        """Task_token node stores result at $.nodes.{instance_id}."""
        state = _generate_task_token_asl()
        assert state["ResultPath"] == "$.nodes.n_wait_001"

    def test_task_token_result_selector(self):
        """Task_token ResultSelector reads the callback output directly.

        SendTaskSuccess's ``output`` becomes the raw Task result for a
        ``.waitForTaskToken`` state — it is never wrapped in the
        ``{Payload, StatusCode}`` envelope a synchronous lambda:invoke
        produces, so fields must be read from the root.
        """
        state = _generate_task_token_asl()
        assert state["ResultSelector"] == {
            "payload_uri.$": "$.payload_uri",
            "status.$": "$.status",
        }

    def test_all_next_references_valid(self):
        """All Next references in task_token pipeline point to existing states."""
        gen = SfnDefinitionGenerator()
        nodes = [
            _node("n_001", "submit"),
            _task_token_node(instance_id="n_002", alias="wait_for_job"),
            _node("n_003", "finalize"),
        ]
        edges = [_edge("n_001", "n_002"), _edge("n_002", "n_003")]
        asl = gen.generate(nodes, edges, _settings())

        all_state_names = set(asl["States"].keys())
        for name, state_def in asl["States"].items():
            if "Next" in state_def:
                assert state_def["Next"] in all_state_names, (
                    f"State '{name}' references non-existent state '{state_def['Next']}'"
                )

    def test_custom_lambda_arn_applied(self):
        """Custom Lambda ARN is applied to task_token node."""
        custom_arn = "arn:aws:lambda:us-east-1:123456789012:function:wait-handler"
        state = _generate_task_token_asl(lambda_arns={"wait_for_job": custom_arn})
        assert state["Parameters"]["FunctionName"] == custom_arn
