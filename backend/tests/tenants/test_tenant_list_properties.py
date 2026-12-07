"""Property-based tests for Tenant List Status Filtering.

Tenant List Status Filtering — for any set of tenants with mixed
statuses and a given status filter, ``list_tenants(status_filter)`` SHALL return
only tenants whose status matches the filter, and the returned set SHALL be a
subset of all tenants.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

tenant_id_strategy = st.from_regex(r"[a-z0-9][a-z0-9\-]{1,20}[a-z0-9]", fullmatch=True)

tenant_name_strategy = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "Zs")),
    min_size=2,
    max_size=50,
).filter(lambda s: len(s.strip()) >= 2)

status_strategy = st.sampled_from(["active", "inactive"])

# A single tenant entry: (id, name, status)
tenant_entry_strategy = st.tuples(tenant_id_strategy, tenant_name_strategy, status_strategy)

# A list of tenants with unique IDs (1-10 tenants)
tenant_list_strategy = (
    st.lists(tenant_entry_strategy, min_size=1, max_size=10)
    .map(lambda entries: {e[0]: e for e in entries})  # deduplicate by id
    .map(lambda d: list(d.values()))
)

TABLE_NAME = "test-tenants-table"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_dynamodb_table():
    """Create the mocked DynamoDB Tenants table."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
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


def _seed_tenants(repo, tenants: list[tuple[str, str, str]]) -> None:
    """Insert tenants into DynamoDB via the repository, then set their status."""
    for tenant_id, name, status in tenants:
        repo.create_tenant({"tenant_id": tenant_id, "name": name})
        # create_tenant always sets status="active", so flip if needed
        if status == "inactive":
            repo.set_tenant_status(tenant_id, "inactive")


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestTenantListStatusFiltering:
    """Tenant List Status Filtering.

    For any set of tenants with mixed statuses and a given status filter,
    ``list_tenants(status_filter)`` SHALL return only tenants whose status
    matches the filter, and the returned set SHALL be a subset of all tenants.

    """

    @settings(max_examples=30, deadline=None)
    @given(tenants=tenant_list_strategy, status_filter=status_strategy)
    @mock_aws
    def test_filtered_tenants_match_status(
        self,
        tenants: list[tuple[str, str, str]],
        status_filter: str,
    ):
        """

        All returned tenants have the matching status.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_dynamodb_table()

        from infra.repository import TenantRepository

        repo = TenantRepository(TABLE_NAME)
        _seed_tenants(repo, tenants)

        results = repo.list_tenants(status_filter=status_filter)

        for tenant in results:
            assert tenant.status == status_filter, (
                f"Tenant {tenant.tenant_id} has status '{tenant.status}' "
                f"but filter was '{status_filter}'"
            )

    @settings(max_examples=30, deadline=None)
    @given(tenants=tenant_list_strategy, status_filter=status_strategy)
    @mock_aws
    def test_filtered_tenants_are_subset_of_all(
        self,
        tenants: list[tuple[str, str, str]],
        status_filter: str,
    ):
        """

        The returned set is a subset of all tenants.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_dynamodb_table()

        from infra.repository import TenantRepository

        repo = TenantRepository(TABLE_NAME)
        _seed_tenants(repo, tenants)

        all_tenants = repo.list_tenants(status_filter=None)
        filtered = repo.list_tenants(status_filter=status_filter)

        all_ids = {t.tenant_id for t in all_tenants}
        filtered_ids = {t.tenant_id for t in filtered}

        assert filtered_ids.issubset(all_ids), (
            f"Filtered IDs {filtered_ids - all_ids} not found in all tenants"
        )

    @settings(max_examples=30, deadline=None)
    @given(tenants=tenant_list_strategy, status_filter=status_strategy)
    @mock_aws
    def test_no_non_matching_tenants_returned(
        self,
        tenants: list[tuple[str, str, str]],
        status_filter: str,
    ):
        """

        No tenants with non-matching status are returned — the filtered
        count plus the opposite-status count equals the total count.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_dynamodb_table()

        from infra.repository import TenantRepository

        repo = TenantRepository(TABLE_NAME)
        _seed_tenants(repo, tenants)

        all_tenants = repo.list_tenants(status_filter=None)
        filtered = repo.list_tenants(status_filter=status_filter)

        # Count how many of all tenants actually have the matching status
        expected_count = sum(1 for t in all_tenants if t.status == status_filter)
        assert len(filtered) == expected_count, (
            f"Expected {expected_count} tenants with status '{status_filter}', got {len(filtered)}"
        )
