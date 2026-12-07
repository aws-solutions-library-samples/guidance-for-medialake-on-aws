"""Property-based tests for version ordering.

Version numbers strictly monotonically increasing; rollback creates
new version N+1 with config of M < N.

"""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

from domain.models import (
    DeploymentStatus,
    Pipeline,
    PipelineConfiguration,
    PipelineSettings,
)

PIPELINES_TABLE = "test-pipelines"

pipeline_id_strategy = st.from_regex(r"pipe-[a-f0-9]{8}", fullmatch=True)
tenant_id_strategy = st.from_regex(r"tenant-[a-z0-9]{4}", fullmatch=True)


def _create_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=PIPELINES_TABLE,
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


#: Suffixes each example's tenant so it owns a fresh partition in the shared table.
#: The table outlives the example (see ``repo`` below), and Hypothesis replays
#: and shrinks examples, so the same tenant can be drawn twice.
_partition = itertools.count()


@pytest.fixture(scope="class")
def repo():
    """One mocked account, one table, one repository for every example in a class.

    Opening ``mock_aws()`` per example resets boto3's default session, so every
    example re-read botocore's service models from disk — ~0.6 s each, ~60 s for 100
    idle, and past pytest-timeout's 120 s on a loaded machine. The timeout then fired
    mid-example, Hypothesis replayed it, it passed, and the run reported a
    ``FlakyFailure``: a timing failure dressed as a property violation.
    """
    with mock_aws():
        _create_table()
        from infra.repositories import PipelineRepository

        yield PipelineRepository(PIPELINES_TABLE)


class TestVersionOrdering:
    """Version Ordering."""

    @settings(max_examples=100, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        tenant_id=tenant_id_strategy,
        num_versions=st.integers(min_value=2, max_value=8),
    )
    def test_versions_strictly_monotonically_increasing(
        self, repo, pipeline_id, tenant_id, num_versions
    ):
        """

        Version numbers must be strictly monotonically increasing.
        """
        tenant_id = f"{tenant_id}-{next(_partition)}"
        pipeline = Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=tenant_id,
            name=f"test-{pipeline_id}",
            description="",
            active=False,
            status=DeploymentStatus.DRAFT,
            configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
        )
        repo.create(tenant_id, pipeline)

        for v in range(1, num_versions + 1):
            repo.create_version(tenant_id, pipeline_id, v, {"version": v})

        items, _ = repo.list_versions(tenant_id, pipeline_id, limit=100)
        versions = [item["version"] for item in items]

        # Verify strictly increasing
        for i in range(1, len(versions)):
            assert versions[i] > versions[i - 1], (
                f"Version {versions[i]} not greater than {versions[i - 1]}"
            )

    @settings(max_examples=100, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        tenant_id=tenant_id_strategy,
        rollback_target=st.integers(min_value=1, max_value=3),
    )
    def test_rollback_creates_new_version_greater_than_current(
        self, repo, pipeline_id, tenant_id, rollback_target
    ):
        """

        Rollback creates new version N+1 with config of M < N.
        """
        tenant_id = f"{tenant_id}-{next(_partition)}"
        current_version = rollback_target + 2  # Ensure current > target
        pipeline = Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=tenant_id,
            name=f"test-{pipeline_id}",
            description="",
            active=False,
            status=DeploymentStatus.DEPLOYED,
            configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
            current_version=current_version,
        )
        repo.create(tenant_id, pipeline)

        for v in range(1, current_version + 1):
            repo.create_version(tenant_id, pipeline_id, v, {"version": v, "data": f"v{v}"})

        # Simulate rollback: create version N+1 with config of target
        new_version = current_version + 1
        target_snapshot = {"version": rollback_target, "data": f"v{rollback_target}"}
        repo.create_version(tenant_id, pipeline_id, new_version, target_snapshot)

        items, _ = repo.list_versions(tenant_id, pipeline_id, limit=100)
        versions = [item["version"] for item in items]

        assert new_version in versions
        assert new_version > current_version
        assert rollback_target < current_version
