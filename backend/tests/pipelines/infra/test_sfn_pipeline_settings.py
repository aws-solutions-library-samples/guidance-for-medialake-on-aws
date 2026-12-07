"""The pipeline's settings reach the compiled state machine.

``settings.retry_attempts`` sets every step's fallback retrier and
``settings.timeout`` the run deadline (top-level ``TimeoutSeconds``). Both were
stored and ignored before: ``generate()`` threaded ``settings`` down to a leaf
that marked it unused.
"""

from __future__ import annotations

import pytest
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
    RetryPolicy,
)
from infra.sfn_generator import SfnDefinitionGenerator, execution_timeout_seconds


def _lambda(instance_id: str, alias: str, retry_policy: RetryPolicy | None = None) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="test-node",
        alias=alias,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        retry_policy=retry_policy,
        configuration={},
    )


def _wait_for_job(instance_id: str = "n_wait", alias: str = "wait", **config) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="wait-for-async-job",
        alias=alias,
        category=NodeCategory.ASSET_OPERATIONS,
        execution_pattern=ExecutionPattern.TASK_TOKEN,
        configuration=dict(config),
    )


def _approval(instance_id: str = "n_review", alias: str = "review", **config) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="human-review",
        alias=alias,
        category=NodeCategory.REVIEW,
        execution_pattern=ExecutionPattern.HUMAN_APPROVAL,
        configuration=dict(config),
    )


def _wait_until(instance_id: str = "n_delay", alias: str = "delay") -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="delay",
        alias=alias,
        category=NodeCategory.FLOW,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration={"flow_type": "wait", "mode": "until", "until": "2030-01-01T00:00:00Z"},
    )


def _chain(*nodes: NodeConfig) -> list[EdgeConfig]:
    return [
        EdgeConfig(
            id=f"{a.instance_id}->{b.instance_id}",
            source=a.instance_id,
            source_handle="out",
            target=b.instance_id,
            target_handle="in",
            data_type="any",
        )
        for a, b in zip(nodes, nodes[1:], strict=False)
    ]


def _generate(nodes: list[NodeConfig], **settings) -> dict:
    return SfnDefinitionGenerator().generate(nodes, _chain(*nodes), PipelineSettings(**settings))


def _generic(retriers: list[dict]) -> dict | None:
    return next((r for r in retriers if "States.TaskFailed" in r.get("ErrorEquals", [])), None)


# ---------------------------------------------------------------------------
# retry_attempts
# ---------------------------------------------------------------------------


class TestRetryAttempts:
    @pytest.mark.parametrize("attempts", [1, 2, 5])
    def test_sets_every_steps_fallback_retrier(self, attempts):
        nodes = [_lambda("n_a", "a"), _wait_for_job(), _lambda("n_b", "b")]
        asl = _generate(nodes, retry_attempts=attempts)

        for name in ("a", "wait", "b"):
            assert _generic(asl["States"][name]["Retry"])["MaxAttempts"] == attempts

    def test_zero_removes_the_fallback_but_keeps_the_taxonomy(self):
        asl = _generate([_lambda("n_a", "a")], retry_attempts=0)
        retriers = asl["States"]["a"]["Retry"]

        assert _generic(retriers) is None
        # A throttle still backs off and a contract error is still never retried.
        assert any("NodeThrottledError" in r["ErrorEquals"] for r in retriers)

    def test_unset_falls_back_to_the_nodes_max_retries(self):
        """R44: step, then pipeline, then the node version's manifest max_retries."""
        node = _lambda("n_a", "a")
        asl = SfnDefinitionGenerator().generate(
            [node],
            [],
            PipelineSettings(),
            node_max_retries={f"{node.node_type}@{node.version}": 2},
        )
        assert _generic(asl["States"]["a"]["Retry"])["MaxAttempts"] == 2

    def test_unset_everywhere_means_no_fallback_retrier(self):
        asl = _generate([_lambda("n_a", "a")])
        assert _generic(asl["States"]["a"]["Retry"]) is None

    def test_the_pipeline_beats_the_node_and_the_step_beats_both(self):
        node = _lambda("n_a", "a")
        key = {f"{node.node_type}@{node.version}": 2}
        gen = SfnDefinitionGenerator()
        asl = gen.generate([node], [], PipelineSettings(retry_attempts=4), node_max_retries=key)
        assert _generic(asl["States"]["a"]["Retry"])["MaxAttempts"] == 4
        own = _lambda("n_a", "a", retry_policy=RetryPolicy(max_attempts=1))
        asl = gen.generate([own], [], PipelineSettings(retry_attempts=4), node_max_retries=key)
        assert _generic(asl["States"]["a"]["Retry"])["MaxAttempts"] == 1

    def test_an_unset_wait_and_multiplier_take_the_defaults(self):
        own = _lambda("n_a", "a", retry_policy=RetryPolicy(max_attempts=2))
        retry = _generic(_generate([own])["States"]["a"]["Retry"])
        assert (retry["IntervalSeconds"], retry["BackoffRate"]) == (30, 2.0)

    def test_a_steps_own_policy_still_wins(self):
        own = RetryPolicy(max_attempts=4, interval_seconds=7)
        asl = _generate([_lambda("n_a", "a", retry_policy=own)], retry_attempts=1)

        assert _generic(asl["States"]["a"]["Retry"])["MaxAttempts"] == 4

    def test_one_generator_compiles_two_pipelines_independently(self):
        # The deploy worker reuses one generator for the hash and the deploy.
        gen = SfnDefinitionGenerator()
        nodes = [_lambda("n_a", "a")]
        gen.generate(nodes, [], PipelineSettings(retry_attempts=1))
        asl = gen.generate(nodes, [], PipelineSettings(retry_attempts=3))

        assert _generic(asl["States"]["a"]["Retry"])["MaxAttempts"] == 3


# ---------------------------------------------------------------------------
# timeout
# ---------------------------------------------------------------------------


class TestRunDeadline:
    def test_unset_compiles_no_deadline(self):
        assert "TimeoutSeconds" not in _generate([_lambda("n_a", "a")])

    def test_lambda_steps_take_the_setting_as_is(self):
        asl = _generate([_lambda("n_a", "a"), _lambda("n_b", "b")], timeout=900)

        assert asl["TimeoutSeconds"] == 900

    def test_raised_to_the_longest_limit_a_step_declares(self):
        # The lyrics templates: a 900 s run with a 7200 s transcription wait.
        nodes = [_lambda("n_a", "a"), _wait_for_job(timeout_seconds=7200)]
        asl = _generate(nodes, timeout=900)

        assert asl["TimeoutSeconds"] == 7200

    def test_a_wait_with_no_configured_limit_counts_its_default(self):
        asl = _generate([_wait_for_job()], timeout=3600)

        assert asl["TimeoutSeconds"] == 21600

    def test_kept_when_longer_than_every_step(self):
        asl = _generate([_wait_for_job(timeout_seconds=7200)], timeout=28800)

        assert asl["TimeoutSeconds"] == 28800

    def test_an_approval_without_an_sla_lifts_it(self):
        # A review queue must not lose every item still waiting at the deadline.
        asl = _generate([_lambda("n_a", "a"), _approval()], timeout=28800)

        assert "TimeoutSeconds" not in asl

    def test_an_approval_with_an_sla_bounds_it(self):
        asl = _generate([_approval(timeoutHours=24)], timeout=3600)

        # The SLA heartbeat: (24 + 1) hours.
        assert asl["TimeoutSeconds"] == 25 * 3600

    def test_a_wait_until_a_timestamp_lifts_it(self):
        asl = _generate([_lambda("n_a", "a"), _wait_until()], timeout=900)

        assert "TimeoutSeconds" not in asl


class TestExecutionTimeoutSeconds:
    """The deadline rule on hand-written states, including nested ones."""

    def test_unset(self):
        assert (
            execution_timeout_seconds(None, {"a": {"Type": "Task", "TimeoutSeconds": 60}}) is None
        )

    def test_reads_parallel_branches(self):
        states = {
            "p": {
                "Type": "Parallel",
                "Branches": [
                    {
                        "States": {
                            "x": {"Type": "Task", "Resource": "arn:aws:states:::lambda:invoke"}
                        }
                    },
                    {"States": {"y": {"Type": "Task", "TimeoutSeconds": 5000}}},
                ],
            }
        }
        assert execution_timeout_seconds(600, states) == 5000

    def test_reads_map_item_processors(self):
        processor = {"States": {"chunk": {"Type": "Task", "TimeoutSeconds": 21600}}}
        states = {"m": {"Type": "Map", "ItemProcessor": processor}}

        assert execution_timeout_seconds(600, states) == 21600

    def test_an_unbounded_step_inside_a_map_lifts_it(self):
        processor = {
            "States": {
                "review": {
                    "Type": "Task",
                    "Resource": "arn:aws:states:::lambda:invoke.waitForTaskToken",
                }
            }
        }
        states = {"m": {"Type": "Map", "ItemProcessor": processor}}

        assert execution_timeout_seconds(600, states) is None

    def test_a_fixed_wait_counts_its_seconds(self):
        assert execution_timeout_seconds(60, {"w": {"Type": "Wait", "Seconds": 120}}) == 120
