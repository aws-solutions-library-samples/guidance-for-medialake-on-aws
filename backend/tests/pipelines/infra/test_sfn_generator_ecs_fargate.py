"""Tests for SFN Generator ECS_FARGATE execution pattern.

An ecs_fargate node compiles to a ``.waitForTaskToken`` invoke of the shared
ecs-dispatcher Lambda: the dispatcher starts the node's Fargate task and the
container's runtime adapter redeems the token. Structurally the state mirrors
the task_token kind with one deliberate inversion — HeartbeatSeconds is
DEFAULTED (the container adapter pumps heartbeats every 60 s, so the window
is the prompt failure detector for containers that never start), whereas
task_token waits never default it (external systems mostly do not heartbeat).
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

DISPATCHER_ARN = "arn:aws:lambda:us-east-1:123456789012:function:ml2-dev-ecs-dispatcher:1"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fargate_node(
    instance_id: str = "n_stem_001",
    alias: str = "stem_proxy",
    configuration: dict | None = None,
    retry_policy: RetryPolicy | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="audio-proxy",
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.ECS_FARGATE,
        configuration=configuration or {},
        retry_policy=retry_policy,
        version="2.0.0",
    )


def _lambda_node(instance_id: str, alias: str) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-node",
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={},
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


def _generate(
    configuration: dict | None = None,
    retry_policy: RetryPolicy | None = None,
    lambda_arns: dict[str, str] | None = None,
) -> dict:
    """Generate ASL for a single ecs_fargate node; return the full ASL."""
    gen = SfnDefinitionGenerator()
    node = _fargate_node(configuration=configuration, retry_policy=retry_policy)
    if lambda_arns is None:
        lambda_arns = {"stem_proxy": DISPATCHER_ARN}
    return gen.generate(
        [node],
        [],
        PipelineSettings(retry_attempts=3),
        lambda_arns=lambda_arns,
    )


def _state(configuration: dict | None = None, **kwargs) -> dict:
    return _generate(configuration, **kwargs)["States"]["stem_proxy"]


# ---------------------------------------------------------------------------
# State shape
# ---------------------------------------------------------------------------


class TestEcsFargateState:
    def test_resource_is_wait_for_task_token(self):
        assert _state()["Resource"] == "arn:aws:states:::lambda:invoke.waitForTaskToken"

    def test_invokes_dispatcher_arn_from_alias_map(self):
        state = _state()
        assert state["Parameters"]["FunctionName"] == DISPATCHER_ARN

    def test_task_token_injected_in_payload(self):
        state = _state()
        assert state["Parameters"]["Payload"]["taskToken.$"] == "$$.Task.Token"

    def test_result_selector_reads_root_not_payload_envelope(self):
        # SendTaskSuccess output IS the task result — no {Payload, StatusCode}
        # wrapper. Reading $.Payload.* here is a States.Runtime failure the
        # moment the callback lands.
        selector = _state()["ResultSelector"]
        assert selector["payload_uri.$"] == "$.payload_uri"
        assert selector["status.$"] == "$.status"

    def test_context_payload_block_present(self):
        payload = _state()["Parameters"]["Payload"]
        assert payload["context"]["node_id"] == "audio-proxy"
        assert payload["context"]["instance_id"] == "n_stem_001"
        assert payload["context"]["version"] == "2.0.0"


# ---------------------------------------------------------------------------
# Timeout / heartbeat policy
# ---------------------------------------------------------------------------


class TestTimeoutAndHeartbeat:
    def test_default_timeout_is_six_hours(self):
        assert _state()["TimeoutSeconds"] == 21600

    def test_timeout_from_configuration(self):
        assert _state({"timeout_seconds": 14400})["TimeoutSeconds"] == 14400

    def test_string_timeout_coerced(self):
        # Canvas/preset numeric config round-trips as strings.
        assert _state({"timeout_seconds": "7200"})["TimeoutSeconds"] == 7200

    def test_heartbeat_defaulted_unlike_task_token(self):
        # THE inversion: ecs_fargate defaults HeartbeatSeconds because our own
        # adapter heartbeats every 60s — the window catches never-started
        # containers instead of silently killing healthy external jobs.
        assert _state()["HeartbeatSeconds"] == 600

    def test_heartbeat_from_configuration(self):
        assert _state({"heartbeat_seconds": 900})["HeartbeatSeconds"] == 900

    def test_heartbeat_clamped_below_timeout(self):
        state = _state({"timeout_seconds": 300, "heartbeat_seconds": 900})
        assert state["HeartbeatSeconds"] == 299

    def test_heartbeat_dropped_when_no_room(self):
        # A sub-60s window would race the adapter's 60s cadence.
        state = _state({"timeout_seconds": 45})
        assert "HeartbeatSeconds" not in state

    @settings(max_examples=50)
    @given(
        timeout_seconds=st.integers(min_value=120, max_value=86400),
        heartbeat_seconds=st.integers(min_value=60, max_value=7200),
    )
    def test_heartbeat_always_strictly_below_timeout(
        self, timeout_seconds: int, heartbeat_seconds: int
    ):
        state = _state({"timeout_seconds": timeout_seconds, "heartbeat_seconds": heartbeat_seconds})
        if "HeartbeatSeconds" in state:
            assert state["HeartbeatSeconds"] < state["TimeoutSeconds"]
            assert state["HeartbeatSeconds"] >= 60


# ---------------------------------------------------------------------------
# Retry / Catch / handlers
# ---------------------------------------------------------------------------


class TestRetryCatchAndHandlers:
    def test_retry_block_present_with_defaults(self):
        retry = _state()["Retry"]
        # The generic fallback retrier (States.TaskFailed) carries the node's
        # policy; the per-class taxonomy retriers precede it.
        generic = next(r for r in retry if "States.TaskFailed" in r.get("ErrorEquals", []))
        assert generic["MaxAttempts"] == 3
        assert generic["BackoffRate"] == 2.0

    def test_a_missed_heartbeat_is_retried_before_it_is_caught(self):
        # A container that never started (TaskFailedToStart: capacity, image pull,
        # CloudWatch Logs throttling) reports to no one; the heartbeat window is the
        # only signal, so the state must re-dispatch rather than fail outright.
        retry = _state()["Retry"]
        first = retry[0]
        assert first["ErrorEquals"] == ["States.HeartbeatTimeout"]
        assert first["MaxAttempts"] >= 1
        assert first["IntervalSeconds"] >= 1
        # No earlier retrier may swallow it with MaxAttempts 0.
        assert not any(
            "States.HeartbeatTimeout" in r["ErrorEquals"] and r.get("MaxAttempts") == 0
            for r in retry
        )

    def test_heartbeat_retry_is_present_even_with_retries_disabled(self):
        state = _state(retry_policy=RetryPolicy(max_attempts=0))
        assert state["Retry"][0]["ErrorEquals"] == ["States.HeartbeatTimeout"]

    def test_catch_routes_heartbeat_and_timeout_and_node_errors(self):
        catch = _state()["Catch"]
        by_error = {tuple(c["ErrorEquals"]): c["Next"] for c in catch}
        assert by_error[("States.HeartbeatTimeout",)] == "Handle_n_stem_001_Heartbeat"
        assert by_error[("States.Timeout",)] == "Handle_n_stem_001_Error"

    def test_both_fail_handlers_emitted(self):
        # Regression guard for MISSING_TRANSITION_TARGET: every Catch target
        # must exist as a state. agentcore hit exactly this when the heartbeat
        # handler was gated on TASK_TOKEN only.
        states = _generate()["States"]
        assert states["Handle_n_stem_001_Heartbeat"]["Type"] == "Fail"
        assert states["Handle_n_stem_001_Error"]["Type"] == "Fail"

    def test_placeholder_arn_when_alias_unmapped(self):
        state = _generate(lambda_arns={})["States"]["stem_proxy"]
        assert "placeholder" in state["Parameters"]["FunctionName"]


# ---------------------------------------------------------------------------
# Chaining
# ---------------------------------------------------------------------------


class TestChaining:
    def test_chained_fargate_node_sets_next(self):
        gen = SfnDefinitionGenerator()
        fargate = _fargate_node()
        downstream = _lambda_node("n_reg_001", "register_stem")
        asl = gen.generate(
            [fargate, downstream],
            [_edge("n_stem_001", "n_reg_001")],
            PipelineSettings(retry_attempts=3),
            lambda_arns={"stem_proxy": DISPATCHER_ARN, "register_stem": "arn:x"},
        )
        assert asl["States"]["stem_proxy"]["Next"] == "register_stem"
        assert asl["StartAt"] == "stem_proxy"

    def test_terminal_fargate_node_is_end(self):
        state = _state()
        assert state.get("End") is True
