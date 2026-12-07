"""Property-based tests for pipeline name uniqueness.

Duplicate name within tenant → check_name_unique returns False;
same name in different tenants → both unique;
after deletion, name becomes available again.

"""

from __future__ import annotations

import itertools
import sys
import uuid
from pathlib import Path

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

from domain.models import (
    DeploymentStatus,
    Pipeline,
    PipelineConfiguration,
    PipelineSettings,
)

PIPELINES_TABLE = "test-pipelines"

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Pipeline names: 1–64 alphanumeric with hyphens/underscores
pipeline_name_strategy = st.from_regex(r"[A-Za-z][A-Za-z0-9_-]{0,63}", fullmatch=True)

# Tenant IDs: realistic tenant identifiers
tenant_id_strategy = st.from_regex(r"tenant-[a-z0-9]{4,8}", fullmatch=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_pipelines_table():
    """Create the pipelines DynamoDB table with PK/SK + GSI2."""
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


def _make_pipeline(name: str, tenant_id: str) -> Pipeline:
    """Build a minimal Pipeline domain object with a unique ID."""
    return Pipeline(
        pipeline_id=f"pipe-{uuid.uuid4().hex[:12]}",
        tenant_id=tenant_id,
        name=name,
        description="Property test pipeline",
        active=False,
        status=DeploymentStatus.DRAFT,
        configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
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
        _create_pipelines_table()
        from infra.repositories import PipelineRepository

        yield PipelineRepository(PIPELINES_TABLE)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestPipelineNameUniqueness:
    """Pipeline Name Uniqueness."""

    @settings(max_examples=100, deadline=None)
    @given(name=pipeline_name_strategy, tenant_id=tenant_id_strategy)
    def test_duplicate_name_within_tenant_not_unique(self, repo, name, tenant_id):
        """

        For any two pipelines with the same name in the same tenant,
        check_name_unique() returns False after the first is created.
        """
        tenant_id = f"{tenant_id}-{next(_partition)}"
        # Name should be unique before any pipeline exists
        assert repo.check_name_unique(tenant_id, name) is True

        # Create the first pipeline
        pipeline = _make_pipeline(name, tenant_id)
        repo.create(tenant_id, pipeline)

        # Same name in same tenant should now be NOT unique
        assert repo.check_name_unique(tenant_id, name) is False

    @settings(max_examples=100, deadline=None)
    @given(
        name=pipeline_name_strategy,
        tenant_a=tenant_id_strategy,
        tenant_b=tenant_id_strategy,
    )
    def test_cross_tenant_name_independence(self, repo, name, tenant_a, tenant_b):
        """

        The same pipeline name in different tenants should both be
        considered unique — check_name_unique returns True for each
        tenant independently.
        """
        # Ensure tenants are actually different
        if tenant_a == tenant_b:
            return

        # One suffix for both, so the equality check above still means what it says.
        partition = next(_partition)
        tenant_a, tenant_b = f"{tenant_a}-{partition}", f"{tenant_b}-{partition}"
        # Create pipeline with the name in tenant A
        pipeline_a = _make_pipeline(name, tenant_a)
        repo.create(tenant_a, pipeline_a)

        # Name should still be unique in tenant B
        assert repo.check_name_unique(tenant_b, name) is True

        # And not unique in tenant A
        assert repo.check_name_unique(tenant_a, name) is False

    @settings(max_examples=100, deadline=None)
    @given(name=pipeline_name_strategy, tenant_id=tenant_id_strategy)
    def test_after_deletion_name_becomes_available(self, repo, name, tenant_id):
        """

        After deleting a pipeline, its name should be available again
        for the same tenant.
        """
        tenant_id = f"{tenant_id}-{next(_partition)}"
        # Create a pipeline
        pipeline = _make_pipeline(name, tenant_id)
        repo.create(tenant_id, pipeline)

        # Name is taken
        assert repo.check_name_unique(tenant_id, name) is False

        # Delete the pipeline
        repo.delete(tenant_id, pipeline.pipeline_id)

        # Name should be available again
        assert repo.check_name_unique(tenant_id, name) is True
