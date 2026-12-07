"""``shared_utilities.compute_sizing``: the typed ``compute`` block and its resolution."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError
from shared_utilities.compute_sizing import (
    PROFILE_SIZING,
    STEP_COMPUTE_PROFILES,
    AgentcoreSizing,
    BatchSizing,
    FargateSizing,
    LambdaSizing,
    batch_shape,
    compute_type_for_pattern,
    describe_compute,
    fargate_pair,
    parse_compute,
    resolve_compute,
)


class TestLambda:
    def test_no_block_is_the_default_profile(self) -> None:
        assert resolve_compute(None) == LambdaSizing(1024, 300, 512, "BACKGROUND")

    @pytest.mark.parametrize("profile", sorted(PROFILE_SIZING))
    def test_each_profile_resolves_to_its_table_row(self, profile: str) -> None:
        memory, timeout, ephemeral = PROFILE_SIZING[profile]
        assert resolve_compute({"type": "lambda", "profile": profile}) == LambdaSizing(
            memory, timeout, ephemeral, profile
        )

    def test_node_overrides_win_over_the_profile(self) -> None:
        sizing = resolve_compute(
            {
                "type": "lambda",
                "profile": "API",
                "memory_mb": 2048,
                "ephemeral_mb": 1024,
                "timeout_seconds": 600,
            }
        )
        assert (sizing.memory_mb, sizing.timeout_seconds, sizing.ephemeral_mb) == (2048, 600, 1024)

    def test_a_task_deadline_is_clamped_to_the_lambda_ceiling(self) -> None:
        sizing = resolve_compute({"type": "lambda", "timeout_seconds": 7200})
        assert sizing.timeout_seconds == 900

    def test_a_step_profile_replaces_the_node_baseline_and_its_overrides(self) -> None:
        node = {
            "type": "lambda",
            "profile": "BACKGROUND",
            "memory_mb": 3000,
            "timeout_seconds": 120,
        }
        sizing = resolve_compute(node, {"profile": "VCPU_2"})
        assert (sizing.memory_mb, sizing.ephemeral_mb, sizing.profile) == (3538, 2048, "VCPU_2")
        # The timeout is the step's, else the node's, else the profile's.
        assert sizing.timeout_seconds == 120
        assert (
            resolve_compute(node, {"profile": "VCPU_2", "timeout_seconds": 60}).timeout_seconds
            == 60
        )

    def test_a_decimal_from_dynamodb_parses(self) -> None:
        sizing = resolve_compute({"type": "lambda", "timeout_seconds": Decimal("120")})
        assert sizing.timeout_seconds == 120

    @pytest.mark.parametrize(
        "block",
        [
            {"type": "lambda", "profile": "heavy"},
            {"type": "lambda", "memory_mb": 99999},
            {"type": "lambda", "lambda_profile": "HEAVY"},
            {"type": "gpu"},
        ],
    )
    def test_a_malformed_block_is_refused(self, block: dict) -> None:
        with pytest.raises(ValidationError):
            parse_compute(block)


class TestContainers:
    def test_fargate_resolves_to_the_declared_pair(self) -> None:
        sizing = resolve_compute(
            {"type": "fargate", "vcpu": 4, "memory_mb": 8192, "ephemeral_gb": 200}
        )
        assert sizing == FargateSizing(
            cpu_units=4096, memory_mb=8192, ephemeral_gb=200, timeout_seconds=3600
        )

    @pytest.mark.parametrize(
        "block",
        [
            {"type": "fargate", "vcpu": 3, "memory_mb": 8192},
            {"type": "fargate", "vcpu": 4, "memory_mb": 4096},
            {"type": "fargate", "vcpu": 4, "memory_mb": 8500},
        ],
    )
    def test_fargate_refuses_a_size_fargate_does_not_offer(self, block: dict) -> None:
        with pytest.raises(ValidationError):
            parse_compute(block)

    def test_a_step_override_replaces_only_the_keys_it_sets(self) -> None:
        node = {"type": "fargate", "vcpu": 4, "memory_mb": 8192, "ephemeral_gb": 50}
        sizing = resolve_compute(node, {"vcpu": 8, "memory_mb": 16384})
        assert (sizing.cpu_units, sizing.memory_mb, sizing.ephemeral_gb) == (8192, 16384, 50)

    def test_batch_takes_its_gpu_count_from_the_block(self) -> None:
        sizing = resolve_compute(
            {"type": "batch", "vcpu": 5, "memory_mb": 10240, "gpu": {"count": 2}}
        )
        assert sizing == BatchSizing(
            vcpu=5, memory_mb=10240, gpu_count=2, gpu_kind=None, timeout_seconds=3600
        )

    def test_agentcore_has_only_a_timeout(self) -> None:
        assert resolve_compute({"type": "agentcore", "timeout_seconds": 300}) == AgentcoreSizing(
            300
        )


class TestTheProvisionersOlderRules:
    """Kept for the rewrite's proof; the values are the provisioner's."""

    def test_heavy_lands_on_4_vcpu_and_8_gib(self) -> None:
        assert fargate_pair(4096) == (4096, 8192)

    def test_batch_floors_at_two_vcpus(self) -> None:
        assert batch_shape(1024) == (2, 2048)
        assert batch_shape(10240) == (5, 10240)


class TestPatterns:
    @pytest.mark.parametrize(
        ("pattern", "kind"),
        [
            ("lambda", "lambda"),
            ("task_token", "lambda"),
            ("human_approval", "lambda"),
            ("ecs_fargate", "fargate"),
            ("aws_batch", "batch"),
            ("agentcore", "agentcore"),
            ("eventbridge", None),
        ],
    )
    def test_each_pattern_declares_its_type(self, pattern: str, kind: str | None) -> None:
        assert compute_type_for_pattern(pattern) == kind


class TestDescribe:
    def test_a_lambda_node_offers_the_step_rungs(self) -> None:
        described = describe_compute(
            {"type": "lambda", "profile": "BACKGROUND", "timeout_seconds": 120}
        )
        assert described["type"] == "lambda"
        assert described["default"] == {
            "profile": "BACKGROUND",
            "memory_mb": 1024,
            "timeout_seconds": 120,
            "ephemeral_mb": 512,
        }
        assert [o["profile"] for o in described["options"]] == list(STEP_COMPUTE_PROFILES)
        # The node's timeout carries into every rung.
        assert {o["timeout_seconds"] for o in described["options"]} == {120}

    def test_a_fargate_node_offers_the_tiers(self) -> None:
        described = describe_compute({"type": "fargate", "vcpu": 1, "memory_mb": 2048})
        assert described["default"]["vcpu"] == 1
        assert described["options"][0] == {
            "vcpu": 0.5,
            "min_memory_mb": 1024,
            "max_memory_mb": 4096,
        }

    def test_no_block_describes_as_none(self) -> None:
        assert describe_compute(None) is None


def test_a_batch_step_gpu_count_keeps_the_node_gpu_kind():
    from shared_utilities.compute_sizing import resolve_compute

    node = {
        "type": "batch",
        "vcpu": 4,
        "memory_mb": 16384,
        "gpu": {"count": 1, "kind": "nvidia-a10g"},
    }
    sizing = resolve_compute(node, {"gpu": {"count": 2}})
    assert (sizing.gpu_count, sizing.gpu_kind) == (2, "nvidia-a10g")
