"""The ASL half of the step-settings deploy test.

Two Generate Embeddings steps: one carries `retryPolicy.maxAttempts: 5` and a 300 s time
limit, the other nothing. The first compiles a fallback retrier of 5 attempts; the second
inherits the node's `max_retries`. Both keep the taxonomy retriers. The sizing half lands
with deploy-time step sizing (P3.5).
"""

from __future__ import annotations

from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
    RetryPolicy,
    StepCompute,
)
from infra.sfn_generator import SfnDefinitionGenerator


def _embed(instance_id: str, alias: str, **fields) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type="generate-embeddings",
        alias=alias,
        category=NodeCategory.CONTENT_ANALYSIS,
        execution_pattern=ExecutionPattern.LAMBDA,
        version="2.0.0",
        configuration={"modality": "image", "execution": "async"},
        **fields,
    )


def _generic(retriers: list[dict]) -> dict | None:
    return next((r for r in retriers if r.get("ErrorEquals") == ["States.TaskFailed"]), None)


def test_two_steps_compile_their_own_and_the_inherited_retrier():
    tuned = _embed(
        "n_a",
        "embed_a",
        retry_policy=RetryPolicy(max_attempts=5),
        compute=StepCompute(type="lambda", profile="VCPU_2", timeout_seconds=300),
    )
    plain = _embed("n_b", "embed_b")
    asl = SfnDefinitionGenerator().generate(
        [tuned, plain],
        [
            EdgeConfig(
                id="e",
                source="n_a",
                source_handle="out",
                target="n_b",
                target_handle="in",
                data_type="any",
            )
        ],
        PipelineSettings(),
        node_max_retries={"generate-embeddings@2.0.0": 1},
    )
    a = asl["States"]["embed_a"]["Retry"]
    b = asl["States"]["embed_b"]["Retry"]
    assert _generic(a) == {
        "ErrorEquals": ["States.TaskFailed"],
        "MaxAttempts": 5,
        "BackoffRate": 2.0,
        "IntervalSeconds": 30,
    }
    assert _generic(b)["MaxAttempts"] == 1
    for retriers in (a, b):
        assert any("NodeThrottledError" in r["ErrorEquals"] for r in retriers)
