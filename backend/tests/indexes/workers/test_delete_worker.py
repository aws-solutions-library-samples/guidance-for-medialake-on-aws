"""Unit tests for the delete-search-index worker.

Tests the _process_event function directly with mocked DynamoDB (via moto),
mocked OpenSearch client, and mocked S3 Vectors client.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
from moto import mock_aws

# ---------------------------------------------------------------------------
# Path setup
# ---------------------------------------------------------------------------
_src = str(Path(__file__).resolve().parents[3] / "src")
_indexes_src = str(Path(__file__).resolve().parents[3] / "src" / "indexes")
for p in (_src, _indexes_src):
    if p not in sys.path:
        sys.path.insert(0, p)

# Set env vars before imports
os.environ.setdefault("CONFIG_TABLE_NAME", "test-config-table")
os.environ.setdefault("OPENSEARCH_ENDPOINT", "https://test-os.us-east-1.es.amazonaws.com")
os.environ.setdefault("EVENT_BUS_NAME", "test-event-bus")
os.environ.setdefault("S3_VECTOR_BUCKET_NAME", "test-vector-bucket")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "delete-worker-test")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
CONFIG_TABLE = "test-config-table"
TENANT_ID = "t-test"
USER_ID = "u-test"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_config_table():
    """Create a mocked DynamoDB Config table with GSI1."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=CONFIG_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _seed_index(table, index_id="sidx-001", status="deleting", **overrides):
    """Insert a search index record into the mocked table (snake_case storage keys)."""
    item = {
        "PK": f"TENANT#{TENANT_ID}#SYSTEM_SETTINGS",
        "SK": f"SEARCH_INDEX#{index_id}",
        "id": index_id,
        "tenant_id": TENANT_ID,
        "entity_type": "SEARCH_INDEX",
        "name": "Test Index",
        "index_type": "keyword",
        "status": status,
        "storage_backend": "opensearch",
        "physical_index_name": f"{TENANT_ID}-keyword-{index_id}",
        "provisioning_mode": "admin",
        "is_system": False,
        "is_default": False,
        "created_at": "2026-01-01T00:00:00Z",
        "created_by": USER_ID,
        "updated_at": "2026-01-01T00:00:00Z",
        "version": 3,
        "GSI1PK": f"TENANT#{TENANT_ID}#INDEX_TYPE#keyword",
        "GSI1SK": f"STATUS#{status}#{index_id}",
    }
    item.update(overrides)
    table.put_item(Item=item)
    return item


def _get_record(table, index_id):
    """Read a record back from the table."""
    resp = table.get_item(
        Key={
            "PK": f"TENANT#{TENANT_ID}#SYSTEM_SETTINGS",
            "SK": f"SEARCH_INDEX#{index_id}",
        }
    )
    return resp.get("Item")


# =========================================================================
# Delete Worker — OpenSearch Backend
# =========================================================================


class TestDeleteWorkerOpenSearch:
    @mock_aws
    def test_deletes_opensearch_index_and_transitions_to_deleted(self):
        """Worker deletes OpenSearch index, sets status to deleted with TTL."""
        table = _create_config_table()
        _seed_index(
            table,
            index_id="sidx-del-os",
            status="deleting",
            storage_backend="opensearch",
            physical_index_name=f"{TENANT_ID}-keyword-sidx-del-os",
        )

        mock_os_client = MagicMock()
        mock_os_client.indices.delete.return_value = {"acknowledged": True}
        publish_mock = MagicMock()

        import indexes.workers.delete_search_index.handler as m

        m._dynamodb = None

        with (
            patch.object(m, "_get_opensearch_client", return_value=mock_os_client),
            patch.object(m, "publish_event", publish_mock),
        ):
            m._process_event({"index_id": "sidx-del-os", "tenant_id": TENANT_ID})

        # Verify OpenSearch delete was called
        mock_os_client.indices.delete.assert_called_once_with(
            index=f"{TENANT_ID}-keyword-sidx-del-os", ignore=[404]
        )

        # Verify DynamoDB record is now deleted with TTL
        record = _get_record(table, "sidx-del-os")
        assert record["status"] == "deleted"
        assert "ttl" in record

        # Verify SearchIndexDeleted event published
        publish_mock.assert_called_once()
        assert publish_mock.call_args[0][0].detail_type == "SearchIndexDeleted"


# =========================================================================
# Delete Worker — S3 Vector Backend
# =========================================================================


class TestDeleteWorkerS3Vector:
    @mock_aws
    def test_deletes_s3_vector_index_and_transitions_to_deleted(self):
        """Worker deletes S3 Vector index, sets status to deleted with TTL."""
        table = _create_config_table()
        _seed_index(
            table,
            index_id="sidx-del-s3v",
            status="deleting",
            storage_backend="s3_vector",
            index_type="vector",
            physical_index_name=f"{TENANT_ID}-vector-sidx-del-s3v",
            GSI1PK=f"TENANT#{TENANT_ID}#INDEX_TYPE#vector",
        )

        mock_s3v = MagicMock()
        mock_s3v.delete_index.return_value = {}
        publish_mock = MagicMock()

        import indexes.workers.delete_search_index.handler as m

        m._dynamodb = None

        with (
            patch.object(m, "_get_s3v_client", return_value=mock_s3v),
            patch.object(m, "publish_event", publish_mock),
        ):
            m._process_event({"index_id": "sidx-del-s3v", "tenant_id": TENANT_ID})

        # Verify S3 Vectors delete_index was called
        mock_s3v.delete_index.assert_called_once_with(
            vectorBucketName="test-vector-bucket",
            indexName=f"{TENANT_ID}-vector-sidx-del-s3v",
        )

        # Verify DynamoDB record is now deleted with TTL
        record = _get_record(table, "sidx-del-s3v")
        assert record["status"] == "deleted"
        assert "ttl" in record

        # Verify event published
        publish_mock.assert_called_once()
        assert publish_mock.call_args[0][0].detail_type == "SearchIndexDeleted"


# =========================================================================
# Delete Worker — Stale Event Handling
# =========================================================================


class TestDeleteWorkerStaleEvent:
    @mock_aws
    def test_skips_if_status_not_deleting(self):
        """Worker logs warning and exits if index is not in deleting status."""
        table = _create_config_table()
        _seed_index(
            table,
            index_id="sidx-stale",
            status="active",
            physical_index_name=f"{TENANT_ID}-keyword-sidx-stale",
        )

        import indexes.workers.delete_search_index.handler as m

        m._dynamodb = None
        publish_mock = MagicMock()
        mock_os_client = MagicMock()

        with (
            patch.object(m, "_get_opensearch_client", return_value=mock_os_client),
            patch.object(m, "publish_event", publish_mock),
        ):
            m._process_event({"index_id": "sidx-stale", "tenant_id": TENANT_ID})

        # Should not delete anything or publish events
        mock_os_client.indices.delete.assert_not_called()
        publish_mock.assert_not_called()

        # Record should remain unchanged
        record = _get_record(table, "sidx-stale")
        assert record["status"] == "active"
        assert record["version"] == 3

    @mock_aws
    def test_skips_if_record_not_found(self):
        """Worker exits gracefully if index record does not exist."""
        _create_config_table()

        import indexes.workers.delete_search_index.handler as m

        m._dynamodb = None
        publish_mock = MagicMock()

        with patch.object(m, "publish_event", publish_mock):
            # Should not raise — just log and return
            m._process_event({"index_id": "sidx-nonexistent", "tenant_id": TENANT_ID})

        publish_mock.assert_not_called()
