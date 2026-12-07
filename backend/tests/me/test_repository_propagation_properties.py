"""Property-based tests for Me Service internal tenant propagation.

Me Service Internal Tenant Propagation — for any call to
``remove_favorite()``, ``update_settings()``, or ``reset_settings()`` with a
given tenant_id, the Me_Service_Repository SHALL propagate that tenant_id to
all internal method calls (the favorite lookup, ``get_settings()``).

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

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

tenant_id_strategy = st.from_regex(r"t-[a-z0-9]{4,16}", fullmatch=True)
user_id_strategy = st.from_regex(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    fullmatch=True,
)

TABLE_NAME = "test-me-table"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_dynamodb_table():
    """Create the mocked DynamoDB Users table for Me Service."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.create_table(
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
    return table


def _get_repository(table_name: str):
    """Import and instantiate MeRepository."""
    from me.api.repository import MeRepository

    return MeRepository(table_name=table_name)


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestMeServiceInternalTenantPropagation:
    """Me Service Internal Tenant Propagation.

    For any call to ``remove_favorite()``, ``update_settings()``, or
    ``reset_settings()`` with a given tenant_id, the Me_Service_Repository
    SHALL propagate that tenant_id to all internal method calls
    (the favorite lookup, ``get_settings()``).

    """

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_remove_favorite_looks_up_the_tenant_scoped_marker(self, tenant_id: str, user_id: str):
        """

        remove_favorite reads the lookup marker under the tenant-scoped PK.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_dynamodb_table()
        repo = _get_repository(TABLE_NAME)

        with patch.object(repo._table, "get_item", wraps=repo._table.get_item) as spy:
            repo.remove_favorite(tenant_id, user_id, item_id="item-001", item_type="asset")

        spy.assert_called_once()
        assert spy.call_args.kwargs["Key"]["PK"] == f"TENANT#{tenant_id}#USER#{user_id}"

    @settings(max_examples=30, deadline=None)
    @given(tenant_id=tenant_id_strategy, user_id=user_id_strategy)
    @mock_aws
    def test_update_settings_propagates_tenant_id_to_get_settings(
        self, tenant_id: str, user_id: str
    ):
        """

        update_settings passes tenant_id as the first argument to get_settings.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_dynamodb_table()
        repo = _get_repository(TABLE_NAME)

        # The read that feeds the merge is keyed by THIS tenant.
        with patch.object(repo._table, "get_item", wraps=repo._table.get_item) as spy:
            repo.update_settings(tenant_id, user_id, {"onboarding": {"promptsDisabled": True}})

        keys = {c.kwargs["Key"]["PK"] for c in spy.call_args_list}
        # This tenant's item, plus the person's own (appearance, localization).
        assert f"TENANT#{tenant_id}#USER#{user_id}" in keys
        assert keys <= {f"TENANT#{tenant_id}#USER#{user_id}", f"USER#{user_id}"}
