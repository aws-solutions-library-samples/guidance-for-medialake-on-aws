"""The caller's content indexes on ``GET /indexes/search-indexes`` (design 8, indexes row)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import boto3
import pytest
from infra import content_index_listing as listing
from moto import mock_aws

from shared_utilities.content_index_store import DynamoContentIndexStore
from shared_utilities.content_mapping import Family
from shared_utilities.tenant_index import ContentIndexRow, IndexState

TABLE = "test-config-table"
TENANT = "tnt_0123456789abcdef"
OTHER = "tnt_fedcba9876543210"


def _table() -> None:
    boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName=TABLE,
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


def _row(family: Family, tenant: str, state: IndexState) -> None:
    DynamoContentIndexStore(TABLE, family).put(
        ContentIndexRow(
            tenant=tenant,
            state=state,
            physical_index=f"{family.value}_{tenant}_r001",
            last_run_at="2026-12-01T00:00:00Z",
        )
    )


def _ctx(tenant: str = TENANT) -> MagicMock:
    ctx = MagicMock()
    ctx.tenant_id = tenant
    ctx.user_id = "u-test"
    return ctx


@mock_aws
class TestListing:
    def test_lists_only_the_callers_rows_in_family_order(self) -> None:
        _table()
        _row(Family.VECTORS, TENANT, IndexState.ACTIVE)
        _row(Family.ASSETS, TENANT, IndexState.PENDING_SCHEMAS)
        _row(Family.ENTITIES, OTHER, IndexState.ACTIVE)

        records = listing.list_content_indexes(TABLE, TENANT)

        assert [r.id for r in records] == [
            f"assets_{TENANT}_r001",
            f"vectors_{TENANT}_r001",
        ]
        assets = records[0]
        assert (assets.status, assets.state, assets.family) == (
            "pending",
            "pending-schemas",
            "assets",
        )
        assert assets.is_system and assets.index_type == "keyword"
        assert records[1].index_type == "vector"

    def test_a_caller_that_is_not_a_tenant_id_has_none(self) -> None:
        _table()
        assert listing.list_content_indexes(TABLE, "t-test") == []

    @pytest.mark.parametrize(
        ("state", "status"),
        [
            (IndexState.PROVISIONING, "creating"),
            (IndexState.ACTIVE, "active"),
            (IndexState.REFUSED_CAPACITY, "failed"),
            (IndexState.TOMBSTONED, "deleting"),
        ],
    )
    def test_state_maps_onto_the_registry_status(self, state: IndexState, status: str) -> None:
        record = listing.to_search_index(
            Family.ENTITIES, ContentIndexRow(tenant=TENANT, state=state)
        )
        assert record.status == status
        assert record.id == f"entities_{TENANT}_r001"

    def test_get_returns_the_callers_index_and_never_another_tenants(self) -> None:
        _table()
        _row(Family.ENTITIES, TENANT, IndexState.ACTIVE)
        _row(Family.ENTITIES, OTHER, IndexState.ACTIVE)

        own = listing.get_content_index(TABLE, TENANT, f"entities_{TENANT}_r001")
        assert own is not None and own.state == "active"
        assert listing.get_content_index(TABLE, TENANT, f"entities_{OTHER}_r001") is None
        assert listing.get_content_index(TABLE, TENANT, f"entities_{TENANT}_read") is None
        assert listing.get_content_index(TABLE, TENANT, "sidx-001") is None


@mock_aws
class TestRoutes:
    def test_the_first_page_carries_the_content_indexes(self) -> None:
        _table()
        _row(Family.ASSETS, TENANT, IndexState.ACTIVE)
        import api.routes.list_search_indexes as m

        m.app.current_event = MagicMock(query_string_parameters={})
        with patch.object(m, "get_current_context", return_value=_ctx()):
            response = m.list_search_indexes()

        body = response if isinstance(response, dict) else response.body
        text = str(body)
        assert f"assets_{TENANT}_r001" in text
        assert "'state': 'active'" in text or '"state": "active"' in text

    def test_a_later_page_and_a_mismatched_filter_carry_none(self) -> None:
        _table()
        _row(Family.ASSETS, TENANT, IndexState.ACTIVE)
        import api.routes.list_search_indexes as m

        for params in ({"cursor": "e30="}, {"indexType": "vector"}):
            m.app.current_event = MagicMock(query_string_parameters=params)
            with (
                patch.object(m, "get_current_context", return_value=_ctx()),
                patch.object(m._repository, "list_indexes", return_value=([], None)),
            ):
                response = m.list_search_indexes()
            body = response if isinstance(response, dict) else response.body
            assert f"assets_{TENANT}_r001" not in str(body), params

    def test_get_falls_back_to_the_content_index(self) -> None:
        _table()
        _row(Family.ASSETS, TENANT, IndexState.ACTIVE)
        import api.routes.get_search_index as m

        with patch.object(m, "get_current_context", return_value=_ctx()):
            response = m.get_search_index(f"assets_{TENANT}_r001")
        body = response if isinstance(response, dict) else response.body
        assert "pending" not in str(body)
        assert f"assets_{TENANT}_r001" in str(body)
