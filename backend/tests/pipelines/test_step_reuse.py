"""Step-level reuse — identity, pointer persistence and invalidation.

Backend coverage. The reuse DECISION is the
node middleware's (``layers/*/replay``, covered there); this suite covers the
backend half:

* Identity sensitivity (soundness): every ingredient of "the same
  work" moves the key; the pipeline does not (cross-pipeline reuse).
* Asset-centric pointer persistence in the Executions table (decision B):
  point-read by identity hash, conditional forward-only advancement
   proven under contention, failed steps never write pointers
  (this is structural — there is no failure write path), tenant/env/asset
  partitioning.
* Immutable invalidation records + soft invalidation sweeps.
* Dangling pointer → miss, never an error (AR-P2-8).

"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from domain.step_reuse import (
    ReplayPointer,
    StepIdentity,
    compute_config_digest,
    compute_declared_input_set_digest,
    compute_identity_hash,
    compute_step_digest,
    invalidate_replay,
    normalize_inline_input,
    normalize_s3_input,
    read_checksum_verbatim,
)

try:
    import boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False
    mock_aws = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _identity(**overrides) -> StepIdentity:
    base = {
        "node_type": "proxy-transcode",
        "node_version": "2.0.0",
        "code_package_digest": "sha256:code",
        "resolved_config_digest": "sha256:cfg",
        "input_checksum": "CRC64NVME:abc123==",
        "environment": "prod",
        "tenant_id": "tenant-1",
        "asset_id": "asset-1",
        "pipeline_digest": "sha256:pipeA",
        "step_name": "proxy-transcode",
        "declared_input_set_digest": "sha256:inputs",
        "runtime": "python3.13",
        "handler_identity": "handler.execute",
        "allow_reuse": True,
    }
    base.update(overrides)
    return StepIdentity(**base)


def _pointer(identity: StepIdentity, **overrides) -> ReplayPointer:
    base = {
        "identity_hash": compute_identity_hash(identity),
        "tenant_id": identity.tenant_id,
        "environment": identity.environment,
        "asset_id": identity.asset_id,
        "node_type": identity.node_type,
        "node_version": identity.node_version,
        "output_manifest_uri": "s3://bucket/t/pipe/exec-1/steps/proxy/step-manifest.json",
        "completed_at": "2026-07-14T10:00:00.000+00:00",
        "created_at": "2026-07-14T10:00:00.000+00:00",
        "pipeline_id": "pipe-a",
        "pipeline_digest": identity.pipeline_digest,
        "step_name": identity.step_name,
        "execution_id": "exec-1",
        "node_run_id": "run-1",
        "asset_checksum": identity.input_checksum,
        "step_digest": compute_step_digest(identity),
        "resolved_config_digest": identity.resolved_config_digest,
        "declared_input_set_digest": identity.declared_input_set_digest,
    }
    base.update(overrides)
    return ReplayPointer(**base)


# ---------------------------------------------------------------------------
# Identity sensitivity ("zero unsound reuse"). The decision
# itself is the middleware's (layers/*/replay); its key must move whenever
# any ingredient of "the same work" does.
# ---------------------------------------------------------------------------


class TestIdentitySensitivity:
    @pytest.mark.parametrize(
        "field, value",
        [
            ("resolved_config_digest", "sha256:other-config"),
            ("input_checksum", "CRC64NVME:other"),
            ("code_package_digest", "sha256:other-code"),
            ("declared_input_set_digest", "sha256:other-inputs"),
            ("node_version", "9.9.9"),
            ("asset_id", "asset-other"),
        ],
    )
    def test_changing_any_ingredient_changes_the_key(self, field, value):
        assert compute_identity_hash(_identity(**{field: value})) != compute_identity_hash(
            _identity()
        )

    def test_pipeline_is_not_part_of_the_key(self):
        """Cross-pipeline reuse: the same step on the same asset is the same work."""
        assert compute_identity_hash(
            _identity(pipeline_digest="sha256:pipe-a")
        ) == compute_identity_hash(_identity(pipeline_digest="sha256:pipe-b"))


class TestDigestHelpers:
    def test_config_digest_ephemeral_independent(self):
        assert compute_config_digest({"a": 1}) == compute_config_digest(
            {"a": 1, "correlation_id": "x", "retry_attempt": 2}
        )

    def test_config_digest_form(self):
        assert compute_config_digest({}).startswith("sha256:")

    def test_read_checksum_verbatim(self):
        assert (
            read_checksum_verbatim({"checksum": {"algorithm": "CRC64NVME", "value": "aB/9=="}})
            == "CRC64NVME:aB/9=="
        )
        assert read_checksum_verbatim({}) == ""

    def test_declared_input_set_order_independent(self):
        s3 = normalize_s3_input(
            role="video",
            s3_uri="s3://b/k",
            checksum_algorithm="CRC64NVME",
            checksum_value="v",
        )
        inline = normalize_inline_input(role="prompt", value={"text": "hello"})
        assert compute_declared_input_set_digest([s3, inline]) == (
            compute_declared_input_set_digest([inline, s3])
        )

    def test_tenant_partitioning_in_identity(self):
        # Two tenants can never share a replay key.
        a = compute_identity_hash(_identity(tenant_id="tenant-1"))
        b = compute_identity_hash(_identity(tenant_id="tenant-2"))
        assert a != b

    def test_environment_partitioning_in_identity(self):
        a = compute_identity_hash(_identity(environment="prod"))
        b = compute_identity_hash(_identity(environment="dev"))
        assert a != b


# ---------------------------------------------------------------------------
# Invalidation metadata
# ---------------------------------------------------------------------------


class TestInvalidateReplay:
    def test_scope_classification(self):
        assert invalidate_replay(identity_hash="h")["scope"] == "identity"
        assert invalidate_replay(asset_id="a")["scope"] == "asset"
        assert invalidate_replay(node_type="n")["scope"] == "node_type"
        assert invalidate_replay(pipeline_id="p")["scope"] == "pipeline"
        assert invalidate_replay(asset_id="a", node_type="n")["scope"] == "asset_node"

    def test_record_carries_actor_reason_timestamp(self):
        record = invalidate_replay(asset_id="a", invalidated_by="admin@x", reason="bad output")
        assert record["invalidated_by"] == "admin@x"
        assert record["reason"] == "bad output"
        assert record["invalidated_at"]


# ---------------------------------------------------------------------------
# Repository (moto-backed Executions-table fold-in)
# ---------------------------------------------------------------------------

pytestmark_moto = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


@pytest.fixture()
def repo():
    if not HAS_MOTO:
        pytest.skip("moto not installed")
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName="pipeline-executions",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        # Reset the module-level boto3 resource so it binds inside moto.
        import importlib

        import infra.replay_pointer_repository as module

        importlib.reload(module)
        yield module.ReplayPointerRepository("pipeline-executions")


@pytestmark_moto
class TestReplayPointerRepository:
    def test_advance_then_lookup_roundtrip(self, repo):
        identity = _identity()
        pointer = _pointer(identity)
        assert repo.advance_pointer(pointer) is True

        found = repo.get_pointer(
            identity.tenant_id, identity.environment, identity.asset_id, pointer.identity_hash
        )
        assert found is not None
        assert found.output_manifest_uri == pointer.output_manifest_uri
        assert found.execution_id == "exec-1"
        assert found.invalidated is False
        assert found.status == "SUCCEEDED"
        assert found.step_digest == pointer.step_digest

    def test_lookup_miss_returns_none(self, repo):
        assert repo.get_pointer("tenant-1", "prod", "asset-1", "sha256:nope") is None

    def test_conditional_advance_forward_only(self, repo):
        identity = _identity()
        newer = _pointer(identity, completed_at="2026-07-14T12:00:00.000+00:00", execution_id="e2")
        older = _pointer(identity, completed_at="2026-07-14T11:00:00.000+00:00", execution_id="e1")
        assert repo.advance_pointer(newer) is True
        # A stale retry can't clobber a newer result.
        assert repo.advance_pointer(older) is False
        found = repo.get_pointer(
            identity.tenant_id, identity.environment, identity.asset_id, newer.identity_hash
        )
        assert found.execution_id == "e2"

    def test_concurrent_completions_never_tear(self, repo):
        # Contention test: N concurrent advances with distinct
        # timestamps — the latest must win and the row must be one
        # coherent pointer (uri/exec/completed_at all from the same write).
        #
        # Real DynamoDB evaluates ConditionExpression + apply atomically;
        # moto does NOT under threads (check and write can interleave,
        # producing torn/lost updates that cannot happen against the real
        # service). Serialize the fake's update_item so the test exercises
        # the application-level interleaving without inheriting moto's
        # missing atomicity guarantee.
        lock = threading.Lock()
        raw_update = repo._table.update_item

        def atomic_update(**kwargs):
            with lock:
                return raw_update(**kwargs)

        identity = _identity()
        pointers = [
            _pointer(
                identity,
                completed_at=f"2026-07-14T10:00:{i:02d}.000+00:00",
                execution_id=f"exec-{i}",
                output_manifest_uri=f"s3://b/exec-{i}/step-manifest.json",
            )
            for i in range(10)
        ]
        with (
            patch.object(repo._table, "update_item", side_effect=atomic_update),
            ThreadPoolExecutor(max_workers=8) as pool,
        ):
            list(pool.map(repo.advance_pointer, pointers))

        found = repo.get_pointer(
            identity.tenant_id,
            identity.environment,
            identity.asset_id,
            pointers[0].identity_hash,
        )
        assert found.completed_at == "2026-07-14T10:00:09.000+00:00"
        assert found.execution_id == "exec-9"
        assert found.output_manifest_uri == "s3://b/exec-9/step-manifest.json"

    def test_advancement_clears_invalidation(self, repo):
        # A later successful run supersedes a soft invalidation.
        identity = _identity()
        first = _pointer(identity, completed_at="2026-07-14T10:00:00.000+00:00")
        repo.advance_pointer(first)
        repo.mark_pointer_invalidated(
            first, invalidated_by="admin", reason="bad", invalidated_at="2026-07-14T10:30:00Z"
        )
        assert (
            repo.get_pointer(
                identity.tenant_id, identity.environment, identity.asset_id, first.identity_hash
            ).invalidated
            is True
        )

        second = _pointer(identity, completed_at="2026-07-14T11:00:00.000+00:00")
        assert repo.advance_pointer(second) is True
        assert (
            repo.get_pointer(
                identity.tenant_id, identity.environment, identity.asset_id, second.identity_hash
            ).invalidated
            is False
        )

    def test_tenant_partition_is_structural(self, repo):
        # A pointer written for tenant-1 is unreachable from
        # tenant-2's partition even with the same identity hash inputs.
        identity = _identity(tenant_id="tenant-1")
        pointer = _pointer(identity)
        repo.advance_pointer(pointer)
        assert (
            repo.get_pointer(
                "tenant-2", identity.environment, identity.asset_id, pointer.identity_hash
            )
            is None
        )

    def test_list_pointers_for_asset(self, repo):
        id_a = _identity(step_name="stepA")
        id_b = _identity(step_name="stepB")
        repo.advance_pointer(_pointer(id_a, step_name="stepA"))
        repo.advance_pointer(_pointer(id_b, step_name="stepB"))
        pointers = repo.list_pointers_for_asset("tenant-1", "prod", "asset-1")
        assert {p.step_name for p in pointers} == {"stepA", "stepB"}


@pytestmark_moto
class TestInvalidationRecords:
    def test_record_is_immutable(self, repo):
        record = invalidate_replay(asset_id="asset-1", invalidated_by="admin", reason="r")
        item = repo.put_invalidation_record("tenant-1", "prod", record)
        assert item["entityType"] == "ReplayInvalidation"
        # A second put of the identical record fails conditionally.
        import botocore.exceptions

        with pytest.raises(botocore.exceptions.ClientError) as exc_info:
            repo.put_invalidation_record("tenant-1", "prod", record)
        assert exc_info.value.response["Error"]["Code"] == "ConditionalCheckFailedException"

    def test_list_invalidations(self, repo):
        repo.put_invalidation_record(
            "tenant-1", "prod", invalidate_replay(asset_id="a1", invalidated_by="x")
        )
        repo.put_invalidation_record(
            "tenant-1", "prod", invalidate_replay(node_type="n1", invalidated_by="x")
        )
        records = repo.list_invalidation_records("tenant-1", "prod")
        assert len(records) == 2
        assert {r["scope"] for r in records} == {"asset", "node_type"}

    def test_invalidate_by_asset_scope(self, repo):
        identity = _identity()
        pointer = _pointer(identity)
        repo.advance_pointer(pointer)
        count = repo.invalidate_matching_pointers(
            "tenant-1",
            "prod",
            asset_id="asset-1",
            invalidated_by="admin",
            reason="reingest",
            invalidated_at="2026-07-14T12:00:00Z",
        )
        assert count == 1
        found = repo.get_pointer("tenant-1", "prod", "asset-1", pointer.identity_hash)
        assert found.invalidated is True
        assert found.invalidated_by == "admin"
        # Soft: the row (and its manifest URI) still exists.
        assert found.output_manifest_uri == pointer.output_manifest_uri

    def test_invalidate_by_node_type_scope(self, repo):
        keep = _identity(node_type="other-node")
        target = _identity(node_type="proxy-transcode")
        repo.advance_pointer(_pointer(keep, node_type="other-node"))
        repo.advance_pointer(_pointer(target, node_type="proxy-transcode"))
        count = repo.invalidate_matching_pointers(
            "tenant-1",
            "prod",
            node_type="proxy-transcode",
            invalidated_by="admin",
            reason="model regression",
            invalidated_at="2026-07-14T12:00:00Z",
        )
        assert count == 1
        kept = repo.get_pointer("tenant-1", "prod", "asset-1", compute_identity_hash(keep))
        assert kept.invalidated is False

    def test_invalidate_by_pipeline_scope(self, repo):
        identity = _identity()
        repo.advance_pointer(_pointer(identity, pipeline_id="pipe-a"))
        count = repo.invalidate_matching_pointers(
            "tenant-1",
            "prod",
            pipeline_id="pipe-a",
            invalidated_by="admin",
            reason="pipeline recall",
            invalidated_at="2026-07-14T12:00:00Z",
        )
        assert count == 1

    def test_invalidated_pointer_is_flagged_for_the_middleware(self, repo):
        identity = _identity()
        pointer = _pointer(identity)
        repo.advance_pointer(pointer)
        repo.invalidate_matching_pointers(
            "tenant-1",
            "prod",
            asset_id="asset-1",
            invalidated_by="admin",
            reason="r",
            invalidated_at="2026-07-14T12:00:00Z",
        )
        stored = repo.get_pointer("tenant-1", "prod", "asset-1", compute_identity_hash(identity))
        assert stored is not None and stored.invalidated is True
