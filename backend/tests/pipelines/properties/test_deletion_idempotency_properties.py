"""Property-based tests for pipeline deletion idempotency.

Deleting an already-deleted pipeline or one with cleaned-up resources
does not produce an error.

"""

from __future__ import annotations

import itertools
import sys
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

pipeline_id_strategy = st.from_regex(r"pipe-[a-f0-9]{8,12}", fullmatch=True)
tenant_id_strategy = st.from_regex(r"tenant-[a-z0-9]{4,8}", fullmatch=True)
pipeline_name_strategy = st.from_regex(r"[A-Za-z][A-Za-z0-9_-]{0,63}", fullmatch=True)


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


def _make_pipeline(pipeline_id: str, name: str, tenant_id: str) -> Pipeline:
    """Build a minimal Pipeline domain object."""
    return Pipeline(
        pipeline_id=pipeline_id,
        tenant_id=tenant_id,
        name=name,
        description="Property test pipeline",
        active=False,
        status=DeploymentStatus.DEPLOYED,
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


class TestPipelineDeletionIdempotency:
    """Pipeline Deletion Idempotency."""

    @settings(max_examples=100, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        name=pipeline_name_strategy,
        tenant_id=tenant_id_strategy,
    )
    def test_double_delete_does_not_error(self, repo, pipeline_id, name, tenant_id):
        """

        Deleting a pipeline that has already been deleted should not
        produce an error. DynamoDB DeleteItem is idempotent by default.
        """
        tenant_id = f"{tenant_id}-{next(_partition)}"
        # Create and then delete the pipeline
        pipeline = _make_pipeline(pipeline_id, name, tenant_id)
        repo.create(tenant_id, pipeline)
        repo.delete(tenant_id, pipeline_id)

        # Verify it's gone
        assert repo.get(tenant_id, pipeline_id) is None

        # Second delete should NOT raise an error
        repo.delete(tenant_id, pipeline_id)

        # Still gone
        assert repo.get(tenant_id, pipeline_id) is None

    @settings(max_examples=100, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        tenant_id=tenant_id_strategy,
    )
    def test_delete_nonexistent_pipeline_does_not_error(self, repo, pipeline_id, tenant_id):
        """

        Deleting a pipeline that never existed should not produce an error.
        This covers the case where resources are already cleaned up.
        """
        tenant_id = f"{tenant_id}-{next(_partition)}"
        # Pipeline was never created — delete should not raise
        repo.delete(tenant_id, pipeline_id)

        # Confirm it doesn't exist
        assert repo.get(tenant_id, pipeline_id) is None

    @settings(max_examples=50, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        name=pipeline_name_strategy,
        tenant_id=tenant_id_strategy,
        delete_count=st.integers(min_value=2, max_value=5),
    )
    def test_multiple_deletes_all_idempotent(
        self, repo, pipeline_id, name, tenant_id, delete_count
    ):
        """

        Multiple consecutive deletes of the same pipeline should all
        succeed without error, regardless of how many times delete is called.
        """
        tenant_id = f"{tenant_id}-{next(_partition)}"
        # Create the pipeline
        pipeline = _make_pipeline(pipeline_id, name, tenant_id)
        repo.create(tenant_id, pipeline)

        # Delete N times — none should raise
        for _ in range(delete_count):
            repo.delete(tenant_id, pipeline_id)

        # Pipeline is gone
        assert repo.get(tenant_id, pipeline_id) is None
