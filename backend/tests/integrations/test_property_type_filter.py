"""Property-based tests for type filter correctness.

**Type Filter Correctness** — For any type filter, every
integration in the result set has a type matching the filter value.

"""

from __future__ import annotations

from datetime import datetime

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

TABLE_NAME = "test-type-filter"
TENANT_ID = "tenant-filter-001"

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

INTEGRATION_TYPES = [
    "inference_provider",
    "search_provider",
    "storage_connector",
    "pipeline_node",
    "notification_channel",
    "custom",
]

type_filter_strategy = st.sampled_from(INTEGRATION_TYPES)

# Generate a list of (type, name) pairs for creating integrations
integration_batch_strategy = st.lists(
    st.tuples(
        st.sampled_from(INTEGRATION_TYPES),
        st.text(
            min_size=1,
            max_size=30,
            alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="-_"),
        ).filter(lambda s: len(s.strip()) > 0),
    ),
    min_size=1,
    max_size=10,
    unique_by=lambda pair: pair[1],  # unique names
)


# ---------------------------------------------------------------------------
# Table creation helper
# ---------------------------------------------------------------------------


def _create_integrations_table():
    """Create the integrations DynamoDB table with PK/SK + 3 GSIs."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    gsi_attr_defs = []
    gsis = []
    for i in range(1, 4):
        pk_name = f"GSI{i}PK"
        sk_name = f"GSI{i}SK"
        gsi_attr_defs.extend(
            [
                {"AttributeName": pk_name, "AttributeType": "S"},
                {"AttributeName": sk_name, "AttributeType": "S"},
            ]
        )
        gsis.append(
            {
                "IndexName": f"GSI{i}",
                "KeySchema": [
                    {"AttributeName": pk_name, "KeyType": "HASH"},
                    {"AttributeName": sk_name, "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        )

    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            *gsi_attr_defs,
        ],
        GlobalSecondaryIndexes=gsis,
        BillingMode="PAY_PER_REQUEST",
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _env_vars(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("INTEGRATIONS_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "test")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_integration(integration_id: str, name: str, integration_type: str):
    from integrations.domain.models import (
        AuthMethod,
        Integration,
        IntegrationStatus,
        IntegrationType,
    )

    now = datetime.now(tz=None)
    return Integration(
        tenant_id=TENANT_ID,
        integration_id=integration_id,
        name=name,
        display_name=f"Display {name}",
        description="Test integration",
        type=IntegrationType(integration_type),
        provider="test-provider",
        auth_method=AuthMethod.API_KEY,
        secret_arn=f"arn:aws:secretsmanager:us-east-1:123456789012:secret:{integration_id}",
        secret_version="v1",
        tags=[],
        status=IntegrationStatus.ACTIVE,
        owner="user-001",
        created_by="user-001",
        version=1,
        created_at=now,
        updated_at=now,
    )


# ---------------------------------------------------------------------------
# Property Tests
# ---------------------------------------------------------------------------


class TestTypeFilterCorrectness:
    """Type Filter Correctness."""

    @settings(max_examples=30, deadline=10000)
    @given(
        integrations=integration_batch_strategy,
        filter_type=type_filter_strategy,
    )
    def test_filtered_results_match_type(
        self,
        integrations: list[tuple[str, str]],
        filter_type: str,
    ) -> None:
        """For any type filter, every integration in the result set has a type
        matching the filter value.

        """
        with mock_aws():
            _create_integrations_table()
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            table = dynamodb.Table(TABLE_NAME)

            from integrations.infra.repositories import IntegrationRepository

            repo = IntegrationRepository(table=table)

            # Create all integrations
            for idx, (int_type, name) in enumerate(integrations):
                repo.create(_make_integration(f"int-{idx}", name, int_type))

            # Apply type filter
            filtered_items, _ = repo.list_by_tenant(TENANT_ID, type_filter=filter_type)

            # Every returned item must match the filter type
            for item in filtered_items:
                assert item["type"] == filter_type, (
                    f"Expected type '{filter_type}', got '{item['type']}'"
                )

            # Count expected matches
            expected_count = sum(1 for t, _ in integrations if t == filter_type)
            assert len(filtered_items) == expected_count

    @settings(max_examples=20, deadline=10000)
    @given(integrations=integration_batch_strategy)
    def test_no_filter_returns_all(
        self,
        integrations: list[tuple[str, str]],
    ) -> None:
        """Without a type filter, all integrations are returned."""
        with mock_aws():
            _create_integrations_table()
            dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
            table = dynamodb.Table(TABLE_NAME)

            from integrations.infra.repositories import IntegrationRepository

            repo = IntegrationRepository(table=table)

            for idx, (int_type, name) in enumerate(integrations):
                repo.create(_make_integration(f"int-{idx}", name, int_type))

            all_items, _ = repo.list_by_tenant(TENANT_ID)
            assert len(all_items) == len(integrations)
