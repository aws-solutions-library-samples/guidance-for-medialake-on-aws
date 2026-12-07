"""Unit tests for V1.1 features: version management, aliases, promotion,
circuit breaker, hash computation, wave detection, Cedar policies, AVP gateway,
test mode, and advanced feature stubs.

"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3
import pytest

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# Note: opensearch_client and opensearchpy are stubbed in conftest.py

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False

from domain.cedar_policies import (
    evaluate_cedar_policy,
    get_cedar_policies,
)
from domain.environment import EnvironmentError, EnvironmentManager
from domain.models import (
    DeploymentStatus,
    EdgeConfig,
    NodeCategory,
    NodeConfig,
    Pipeline,
    PipelineConfiguration,
    PipelineSettings,
)
from domain.services import (
    CircuitBreaker,
    CircuitBreakerState,
    VersionDiffEngine,
)
from domain.variable_resolver import compute_step_hash
from infra.sfn_generator import SfnDefinitionGenerator

# ---------------------------------------------------------------------------
# Version Diff Engine Tests
# ---------------------------------------------------------------------------


class TestVersionDiffEngine:
    """Tests for VersionDiffEngine."""

    def test_compare_identical_snapshots(self):
        snapshot = {"nodes": [{"instance_id": "n1"}], "edges": [], "settings": {"timeout": 300}}
        diff = VersionDiffEngine.compare_versions(snapshot, snapshot)
        assert diff["nodes"]["added"] == []
        assert diff["nodes"]["removed"] == []
        assert diff["nodes"]["modified"] == []
        assert diff["settings"]["changed"] == {}

    def test_compare_added_node(self):
        old = {"nodes": [{"instance_id": "n1"}], "edges": [], "settings": {}}
        new = {"nodes": [{"instance_id": "n1"}, {"instance_id": "n2"}], "edges": [], "settings": {}}
        diff = VersionDiffEngine.compare_versions(old, new)
        assert "n2" in diff["nodes"]["added"]

    def test_compare_removed_node(self):
        old = {"nodes": [{"instance_id": "n1"}, {"instance_id": "n2"}], "edges": [], "settings": {}}
        new = {"nodes": [{"instance_id": "n1"}], "edges": [], "settings": {}}
        diff = VersionDiffEngine.compare_versions(old, new)
        assert "n2" in diff["nodes"]["removed"]

    def test_compare_modified_settings(self):
        old = {"nodes": [], "edges": [], "settings": {"timeout": 300}}
        new = {"nodes": [], "edges": [], "settings": {"timeout": 600}}
        diff = VersionDiffEngine.compare_versions(old, new)
        assert "timeout" in diff["settings"]["changed"]
        assert diff["settings"]["changed"]["timeout"]["old"] == 300
        assert diff["settings"]["changed"]["timeout"]["new"] == 600


# ---------------------------------------------------------------------------
# Circuit Breaker Tests
# ---------------------------------------------------------------------------


class TestCircuitBreaker:
    """Tests for CircuitBreaker state machine."""

    def test_initial_state_is_closed(self):
        cb = CircuitBreaker("dev", "action", "s1")
        assert cb.state == CircuitBreakerState.CLOSED

    def test_trips_open_at_threshold(self):
        cb = CircuitBreaker("dev", "action", "s1", threshold=3)
        cb.record_failure(1.0)
        cb.record_failure(2.0)
        assert cb.state == CircuitBreakerState.CLOSED
        cb.record_failure(3.0)
        assert cb.state == CircuitBreakerState.OPEN

    def test_allows_request_when_closed(self):
        cb = CircuitBreaker("dev", "action", "s1")
        assert cb.should_allow_request(0.0) is True

    def test_blocks_request_when_open(self):
        cb = CircuitBreaker("dev", "action", "s1", threshold=1, cooldown_seconds=60)
        cb.record_failure(0.0)
        assert cb.state == CircuitBreakerState.OPEN
        assert cb.should_allow_request(10.0) is False

    def test_transitions_to_half_open_after_cooldown(self):
        cb = CircuitBreaker("dev", "action", "s1", threshold=1, cooldown_seconds=10)
        cb.record_failure(0.0)
        assert cb.should_allow_request(11.0) is True
        assert cb.state == CircuitBreakerState.HALF_OPEN

    def test_half_open_success_closes_circuit(self):
        cb = CircuitBreaker("dev", "action", "s1", threshold=1, cooldown_seconds=1)
        cb.record_failure(0.0)
        cb.should_allow_request(2.0)
        cb.record_success()
        assert cb.state == CircuitBreakerState.CLOSED
        assert cb.failure_count == 0

    def test_half_open_failure_reopens_circuit(self):
        cb = CircuitBreaker("dev", "action", "s1", threshold=1, cooldown_seconds=1)
        cb.record_failure(0.0)
        cb.should_allow_request(2.0)
        cb.record_failure(2.0)
        assert cb.state == CircuitBreakerState.OPEN

    def test_force_close(self):
        cb = CircuitBreaker("dev", "action", "s1", threshold=1)
        cb.record_failure(0.0)
        assert cb.state == CircuitBreakerState.OPEN
        cb.force_close()
        assert cb.state == CircuitBreakerState.CLOSED

    def test_serialization_roundtrip(self):
        cb = CircuitBreaker("staging", "compute", "s2", threshold=3)
        cb.record_failure(1.0)
        cb.record_failure(2.0)
        data = cb.to_dict()
        cb2 = CircuitBreaker.from_dict(data)
        assert cb2.environment == "staging"
        assert cb2.failure_count == 2
        assert cb2.state == cb.state

    def test_circuit_key_format(self):
        cb = CircuitBreaker("prod", "action", "step1")
        assert cb.circuit_key == "CIRCUIT#prod#action#step1"


# ---------------------------------------------------------------------------
# Hash Computation Tests
# ---------------------------------------------------------------------------


class TestComputeStepHash:
    """Tests for compute_step_hash."""

    def test_deterministic(self):
        h1 = compute_step_hash("v1", {"type": "action"})
        h2 = compute_step_hash("v1", {"type": "action"})
        assert h1 == h2

    def test_different_version_different_hash(self):
        h1 = compute_step_hash("v1", {"type": "action"})
        h2 = compute_step_hash("v2", {"type": "action"})
        assert h1 != h2

    def test_different_config_different_hash(self):
        h1 = compute_step_hash("v1", {"type": "action"})
        h2 = compute_step_hash("v1", {"type": "compute"})
        assert h1 != h2

    def test_dependency_hashes_affect_result(self):
        h1 = compute_step_hash("v1", {"type": "action"}, [])
        h2 = compute_step_hash("v1", {"type": "action"}, ["abc123"])
        assert h1 != h2

    def test_dependency_order_independent(self):
        h1 = compute_step_hash("v1", {"type": "action"}, ["aaa", "bbb"])
        h2 = compute_step_hash("v1", {"type": "action"}, ["bbb", "aaa"])
        assert h1 == h2

    def test_returns_64_char_hex(self):
        h = compute_step_hash("v1", {"x": 1})
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)


# ---------------------------------------------------------------------------
# Wave Detection Tests
# ---------------------------------------------------------------------------


def _make_node(nid: str, alias: str, category=NodeCategory.MEDIA_PROCESSING) -> NodeConfig:
    return NodeConfig(
        instance_id=nid,
        node_type="test",
        alias=alias,
        category=category,
        execution_pattern="lambda",
    )


def _make_edge(src: str, tgt: str) -> EdgeConfig:
    return EdgeConfig(
        id=f"e-{src}-{tgt}",
        source=src,
        source_handle="out",
        target=tgt,
        target_handle="in",
        data_type="any",
    )


class TestWaveDetection:
    """Tests for SfnDefinitionGenerator.detect_waves."""

    def test_linear_chain(self):
        nodes = [_make_node("a", "A"), _make_node("b", "B"), _make_node("c", "C")]
        edges = [_make_edge("a", "b"), _make_edge("b", "c")]
        gen = SfnDefinitionGenerator()
        waves = gen.detect_waves(nodes, edges)
        assert len(waves) == 3
        assert [w[0].instance_id for w in waves] == ["a", "b", "c"]

    def test_parallel_nodes(self):
        nodes = [_make_node("a", "A"), _make_node("b", "B")]
        gen = SfnDefinitionGenerator()
        waves = gen.detect_waves(nodes, [])
        assert len(waves) == 1
        assert len(waves[0]) == 2

    def test_diamond_graph(self):
        nodes = [
            _make_node("root", "root"),
            _make_node("m1", "m1"),
            _make_node("m2", "m2"),
            _make_node("sink", "sink"),
        ]
        edges = [
            _make_edge("root", "m1"),
            _make_edge("root", "m2"),
            _make_edge("m1", "sink"),
            _make_edge("m2", "sink"),
        ]
        gen = SfnDefinitionGenerator()
        waves = gen.detect_waves(nodes, edges)
        assert len(waves) == 3
        assert len(waves[1]) == 2  # m1 and m2 in parallel

    def test_trigger_nodes_excluded(self):
        nodes = [
            _make_node("t", "trigger", NodeCategory.TRIGGER),
            _make_node("a", "action"),
        ]
        edges = [_make_edge("t", "a")]
        gen = SfnDefinitionGenerator()
        waves = gen.detect_waves(nodes, edges)
        assert len(waves) == 1
        assert waves[0][0].instance_id == "a"

    def test_empty_nodes(self):
        gen = SfnDefinitionGenerator()
        waves = gen.detect_waves([], [])
        assert waves == []


# ---------------------------------------------------------------------------
# Promotion Guard Tests
# ---------------------------------------------------------------------------


class TestPromotionGuard:
    """Tests for environment promotion validation."""

    def test_valid_promotion_dev_to_staging(self):
        mgr = EnvironmentManager()
        mgr.validate_promotion("development", "staging")  # Should not raise

    def test_valid_promotion_staging_to_production(self):
        mgr = EnvironmentManager()
        mgr.validate_promotion("staging", "production")  # Should not raise

    def test_invalid_promotion_dev_to_production(self):
        mgr = EnvironmentManager()
        with pytest.raises(EnvironmentError) as exc_info:
            mgr.validate_promotion("development", "production")
        assert exc_info.value.code == "ENV_002"

    def test_invalid_promotion_production_to_staging(self):
        mgr = EnvironmentManager()
        with pytest.raises(EnvironmentError) as exc_info:
            mgr.validate_promotion("production", "staging")
        assert exc_info.value.code == "ENV_002"


# ---------------------------------------------------------------------------
# Cedar Policies Tests
# ---------------------------------------------------------------------------


class TestCedarPolicies:
    """Tests for Cedar policy stubs."""

    def test_get_policies_returns_list(self):
        policies = get_cedar_policies()
        assert len(policies) > 0

    def test_admin_has_full_access(self):
        assert evaluate_cedar_policy("admin", "pipeline:read") is True
        assert evaluate_cedar_policy("admin", "pipeline:delete") is True
        assert evaluate_cedar_policy("admin", "pipeline:circuits:manage") is True

    def test_editor_has_crud_access(self):
        assert evaluate_cedar_policy("editor", "pipeline:read") is True
        assert evaluate_cedar_policy("editor", "pipeline:create") is True
        assert evaluate_cedar_policy("editor", "pipeline:execute") is True

    def test_viewer_read_only(self):
        assert evaluate_cedar_policy("viewer", "pipeline:read") is True
        assert evaluate_cedar_policy("viewer", "pipeline:create") is False
        assert evaluate_cedar_policy("viewer", "pipeline:delete") is False

    def test_owner_has_full_access(self):
        assert (
            evaluate_cedar_policy(
                "viewer",
                "pipeline:delete",
                resource_owner="user-1",
                principal_id="user-1",
            )
            is True
        )

    def test_team_member_read_access(self):
        assert (
            evaluate_cedar_policy(
                "viewer",
                "pipeline:read",
                principal_team="team-a",
                resource_team="team-a",
            )
            is True
        )


# ---------------------------------------------------------------------------
# AVP Gateway Tests
# ---------------------------------------------------------------------------


class TestAVPGateway:
    """Tests for the non-authoritative, fail-closed AVP gateway.

    The single authoritative authorization decision is made at the API edge
    authorizer (AVP IsAuthorized). This in-handler gateway is redundant and MUST
    NOT allow-by-default: it always returns False (fail-closed). The previous
    ``return True`` fallback was a fail-open violation and a competing
    decision path — since removed.
    """

    def test_disabled_by_default(self):
        from infra.avp_gateway import AVPAuthorizationGateway

        gw = AVPAuthorizationGateway()
        assert gw.is_enabled is False

    def test_never_allows_by_default(self):
        """Fail-closed: the gateway never returns an allow-by-default (AC #1/#4)."""
        from infra.avp_gateway import AVPAuthorizationGateway

        gw = AVPAuthorizationGateway()
        assert gw.is_authorized("User", "u1", "pipeline:read") is False

    def test_never_allows_when_enabled(self, monkeypatch):
        """Even with AVP 'enabled', the redundant in-handler gateway denies."""
        monkeypatch.setenv("ENABLE_AVP_AUTHORIZATION", "true")
        from infra.avp_gateway import AVPAuthorizationGateway

        gw = AVPAuthorizationGateway()
        assert gw.is_authorized("User", "u1", "pipeline:read") is False


# ---------------------------------------------------------------------------
# Version Management with DynamoDB Tests
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestVersionManagement:
    """Tests for version management via repository."""

    def _create_table(self):
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
            TableName="test-pipelines",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "GSI2PK", "AttributeType": "S"},
                {"AttributeName": "GSI2SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI2",
                    "KeySchema": [
                        {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
            ],
            BillingMode="PAY_PER_REQUEST",
        )

    def test_create_and_list_versions(self):
        with mock_aws():
            self._create_table()
            from infra.repositories import PipelineRepository

            repo = PipelineRepository("test-pipelines")

            pipeline = Pipeline(
                pipeline_id="p1",
                tenant_id="t1",
                name="test",
                description="",
                active=False,
                status=DeploymentStatus.DRAFT,
                configuration=PipelineConfiguration(
                    nodes=[], edges=[], settings=PipelineSettings()
                ),
            )
            repo.create("t1", pipeline)

            repo.create_version("t1", "p1", 1, {"v": 1})
            repo.create_version("t1", "p1", 2, {"v": 2})

            items, cursor = repo.list_versions("t1", "p1")
            assert len(items) == 2
            assert items[0]["version"] == 1
            assert items[1]["version"] == 2

    def test_version_snapshot_stored_correctly(self):
        with mock_aws():
            self._create_table()
            from infra.repositories import PipelineRepository

            repo = PipelineRepository("test-pipelines")

            pipeline = Pipeline(
                pipeline_id="p1",
                tenant_id="t1",
                name="test",
                description="",
                active=False,
                status=DeploymentStatus.DRAFT,
                configuration=PipelineConfiguration(
                    nodes=[], edges=[], settings=PipelineSettings()
                ),
            )
            repo.create("t1", pipeline)

            snapshot = {"nodes": [{"id": "n1"}], "settings": {"timeout": 300}}
            repo.create_version("t1", "p1", 1, snapshot)

            items, _ = repo.list_versions("t1", "p1")
            stored = json.loads(items[0]["snapshot"])
            assert stored == snapshot


# ---------------------------------------------------------------------------
# Wave ASL Generation Tests
# ---------------------------------------------------------------------------


class TestWaveASLGeneration:
    """Tests for wave-based parallel ASL generation."""

    def test_single_node_wave(self):
        nodes = [_make_node("a", "step_a")]
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, [], PipelineSettings())
        assert "StartAt" in asl
        assert "States" in asl

    def test_multi_node_wave_generates_parallel(self):
        # Two independent nodes (no edges) share wave 0 → a synthetic Parallel.
        nodes = [_make_node("a", "step_a"), _make_node("b", "step_b")]
        gen = SfnDefinitionGenerator()
        asl = gen.generate(nodes, [], PipelineSettings())
        wave_state = asl["States"]["Wave_0"]
        assert wave_state["Type"] == "Parallel"
        assert len(wave_state["Branches"]) == 2
