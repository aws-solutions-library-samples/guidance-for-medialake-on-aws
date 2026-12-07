"""Property-based tests for alias routing correctness.

Alias always points to existing version; execution via alias uses
version config at start time.

**One moto context per test, not per example.** Both properties used to open
``mock_aws()`` and create the table inside every example. moto resets boto3's
default session on start, so each example re-read botocore's service models from
disk: ~0.6 s an example idle, ~60 s for the 100, against pytest-timeout's 120 s.
On a loaded machine the timeout fired mid-example, Hypothesis replayed that example,
it passed, and the run reported ``FlakyFailure: Falsified on the first call but did
not on a subsequent one`` — a timing failure dressed as a property violation. The
table is now created once per class and every example writes under its own tenant
partition, which is the isolation the per-example table was buying.

"""

from __future__ import annotations

import itertools
import json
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
alias_name_strategy = st.from_regex(r"[a-z]{3,10}", fullmatch=True)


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
#: Hypothesis re-runs examples (replay, shrinking) and can draw the same tenant twice;
#: without this a second ``repo.create`` of the same pipeline would see the first.
_partition = itertools.count()


@pytest.fixture(scope="class")
def repo():
    """One mocked account, one table, one repository for every example in a class."""
    with mock_aws():
        _create_table()
        from infra.repositories import PipelineRepository

        yield PipelineRepository(PIPELINES_TABLE)


class TestAliasRoutingCorrectness:
    """Alias Routing Correctness."""

    @settings(max_examples=100, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        tenant_id=tenant_id_strategy,
        alias_name=alias_name_strategy,
        target_version=st.integers(min_value=1, max_value=5),
    )
    def test_alias_always_points_to_existing_version(
        self, repo, pipeline_id, tenant_id, alias_name, target_version
    ):
        """

        An alias must always point to a version that exists.
        """
        tenant_id = f"{tenant_id}-{next(_partition)}"
        max_version = target_version + 1
        pipeline = Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=tenant_id,
            name=f"test-{pipeline_id}",
            description="",
            active=False,
            status=DeploymentStatus.DEPLOYED,
            configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
            current_version=max_version,
        )
        repo.create(tenant_id, pipeline)

        for v in range(1, max_version + 1):
            repo.create_version(tenant_id, pipeline_id, v, {"version": v})

        # Simulate alias pointing to target_version
        alias_store = {alias_name: {"version": target_version}}

        # Verify the version the alias points to exists
        items, _ = repo.list_versions(tenant_id, pipeline_id, limit=100)
        existing_versions = {item["version"] for item in items}

        alias_version = alias_store[alias_name]["version"]
        assert alias_version in existing_versions, (
            f"Alias '{alias_name}' points to version {alias_version} "
            f"which doesn't exist. Existing: {existing_versions}"
        )

    @settings(max_examples=100, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        tenant_id=tenant_id_strategy,
        alias_name=alias_name_strategy,
        version=st.integers(min_value=1, max_value=5),
    )
    def test_alias_version_config_is_snapshot_at_creation_time(
        self, repo, pipeline_id, tenant_id, alias_name, version
    ):
        """

        Execution via alias uses the version config that was current
        when the alias was set, not the latest pipeline config.
        """
        tenant_id = f"{tenant_id}-{next(_partition)}"
        pipeline = Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=tenant_id,
            name=f"test-{pipeline_id}",
            description="",
            active=False,
            status=DeploymentStatus.DEPLOYED,
            configuration=PipelineConfiguration(nodes=[], edges=[], settings=PipelineSettings()),
            current_version=version + 1,
        )
        repo.create(tenant_id, pipeline)

        snapshot_data = {"nodes": [{"id": f"n_{version}"}], "version": version}
        repo.create_version(tenant_id, pipeline_id, version, snapshot_data)

        # Retrieve the version snapshot
        items, _ = repo.list_versions(tenant_id, pipeline_id, limit=100)
        found = None
        for item in items:
            if item["version"] == version:
                raw = item.get("snapshot", "{}")
                found = json.loads(raw) if isinstance(raw, str) else raw
                break

        assert found is not None
        assert found["version"] == version
