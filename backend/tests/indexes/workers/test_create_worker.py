"""Unit tests for the create-search-index worker.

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
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "create-worker-test")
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


def _seed_index(table, index_id="sidx-001", status="pending", **overrides):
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
        "provisioning_mode": "admin",
        "is_system": False,
        "is_default": False,
        "created_at": "2026-01-01T00:00:00Z",
        "created_by": USER_ID,
        "updated_at": "2026-01-01T00:00:00Z",
        "version": 1,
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
# Create Worker — OpenSearch Keyword Path
# =========================================================================


class TestCreateWorkerOpenSearchKeyword:
    @mock_aws
    def test_creates_opensearch_keyword_index_and_transitions_to_active(self):
        """Worker provisions an OpenSearch keyword index and sets status to active."""
        table = _create_config_table()
        _seed_index(
            table,
            index_id="sidx-kw-001",
            status="pending",
            index_type="keyword",
            storage_backend="opensearch",
            keyword_config={"schema_id": "schema-abc"},
        )

        mock_os_client = MagicMock()
        mock_os_client.indices.create.return_value = {"acknowledged": True}
        publish_mock = MagicMock()

        import indexes.workers.create_search_index.handler as m

        # Reset the module-level cached table so moto picks up
        m._dynamodb = None

        with (
            patch.object(m, "_get_opensearch_client", return_value=mock_os_client),
            patch.object(m, "publish_event", publish_mock),
        ):
            m._process_event({"index_id": "sidx-kw-001", "tenant_id": TENANT_ID})

        # Verify OpenSearch index was created
        mock_os_client.indices.create.assert_called_once()
        call_kwargs = mock_os_client.indices.create.call_args
        assert "keyword" in call_kwargs[1]["index"]

        # Verify DynamoDB record is now active
        record = _get_record(table, "sidx-kw-001")
        assert record["status"] == "active"
        assert "physical_index_name" in record
        assert "provisioned_at" in record

        # Verify SearchIndexCreated event published
        publish_mock.assert_called_once()
        event_arg = publish_mock.call_args[0][0]
        assert event_arg.detail_type == "SearchIndexCreated"


# =========================================================================
# Create Worker — OpenSearch Vector Path
# =========================================================================


class TestCreateWorkerOpenSearchVector:
    @mock_aws
    def test_creates_opensearch_vector_index_and_transitions_to_active(self):
        """Worker provisions an OpenSearch KNN vector index and sets status to active."""
        table = _create_config_table()
        _seed_index(
            table,
            index_id="sidx-vec-001",
            status="pending",
            index_type="vector",
            storage_backend="opensearch",
            vector_config={
                "dimensions": 768,
                "similarityMetric": "cosine",
                "modality": "video",
            },
            GSI1PK=f"TENANT#{TENANT_ID}#INDEX_TYPE#vector",
        )

        mock_os_client = MagicMock()
        mock_os_client.indices.create.return_value = {"acknowledged": True}
        publish_mock = MagicMock()

        import indexes.workers.create_search_index.handler as m

        m._dynamodb = None

        with (
            patch.object(m, "_get_opensearch_client", return_value=mock_os_client),
            patch.object(m, "publish_event", publish_mock),
        ):
            m._process_event({"index_id": "sidx-vec-001", "tenant_id": TENANT_ID})

        # Verify KNN index was created with correct body
        mock_os_client.indices.create.assert_called_once()
        call_kwargs = mock_os_client.indices.create.call_args[1]
        body = call_kwargs["body"]
        assert body["settings"]["index"]["knn"] is True
        assert body["mappings"]["properties"]["embedding"]["dimension"] == 768

        # Verify DynamoDB record is now active
        record = _get_record(table, "sidx-vec-001")
        assert record["status"] == "active"

        # Verify event published
        publish_mock.assert_called_once()
        assert publish_mock.call_args[0][0].detail_type == "SearchIndexCreated"

    @mock_aws
    def test_the_prefilter_surface_is_declared_not_left_to_dynamic_mapping(self):
        """The vector channel filters lifecycle and version BEFORE
        retrieval, because KNN returns a fixed top-K: dropping a trashed or
        superseded row afterwards shrinks the page instead of deepening it.

        Declared explicitly because dynamic mapping would make `status` analysed
        `text`, which a `term` filter matches none of the tokens of, and would
        infer `is_latest_version` from whatever the first document happened to
        carry — so a producer writing `"true"` and one writing `true` would be two
        values one filter cannot both match. Either failure returns an empty
        neighbour list with no error anywhere.
        """
        table = _create_config_table()
        _seed_index(
            table,
            index_id="sidx-vec-002",
            status="pending",
            index_type="vector",
            storage_backend="opensearch",
            vector_config={"dimensions": 768, "modality": "video"},
            GSI1PK=f"TENANT#{TENANT_ID}#INDEX_TYPE#vector",
        )

        mock_os_client = MagicMock()
        mock_os_client.indices.create.return_value = {"acknowledged": True}

        import indexes.workers.create_search_index.handler as m

        m._dynamodb = None

        with (
            patch.object(m, "_get_opensearch_client", return_value=mock_os_client),
            patch.object(m, "publish_event", MagicMock()),
        ):
            m._process_event({"index_id": "sidx-vec-002", "tenant_id": TENANT_ID})

        properties = mock_os_client.indices.create.call_args[1]["body"]["mappings"]["properties"]
        assert properties["status"] == {"type": "keyword"}
        assert properties["is_latest_version"] == {"type": "boolean"}
        assert properties["segment_id"] == {"type": "keyword"}


# =========================================================================
# Create Worker — S3 Vector Path
# =========================================================================


class TestCreateWorkerS3Vector:
    @mock_aws
    def test_creates_s3_vector_index_and_transitions_to_active(self):
        """Worker provisions an S3 Vector index and sets status to active."""
        table = _create_config_table()
        _seed_index(
            table,
            index_id="sidx-s3v-001",
            status="pending",
            index_type="vector",
            storage_backend="s3_vector",
            vector_config={
                "dimensions": 1024,
                "similarityMetric": "cosine",
                "modality": "image",
            },
            GSI1PK=f"TENANT#{TENANT_ID}#INDEX_TYPE#vector",
        )

        mock_s3v = MagicMock()
        mock_s3v.create_index.return_value = {}
        publish_mock = MagicMock()

        import indexes.workers.create_search_index.handler as m

        m._dynamodb = None

        with (
            patch.object(m, "_get_s3v_client", return_value=mock_s3v),
            patch.object(m, "publish_event", publish_mock),
        ):
            m._process_event({"index_id": "sidx-s3v-001", "tenant_id": TENANT_ID})

        # Verify S3 Vectors create_index was called
        mock_s3v.create_index.assert_called_once()
        call_kwargs = mock_s3v.create_index.call_args[1]
        assert call_kwargs["dimension"] == 1024
        assert call_kwargs["distanceMetric"] == "cosine"
        assert call_kwargs["dataType"] == "float32"
        assert call_kwargs["vectorBucketName"] == "test-vector-bucket"

        # Verify DynamoDB record is now active
        record = _get_record(table, "sidx-s3v-001")
        assert record["status"] == "active"

        # Verify event published
        publish_mock.assert_called_once()
        assert publish_mock.call_args[0][0].detail_type == "SearchIndexCreated"


# =========================================================================
# Create Worker — Failure Path
# =========================================================================


class TestCreateWorkerFailure:
    @mock_aws
    def test_provisioning_failure_sets_status_failed_and_error_message(self):
        """When provisioning fails, worker sets status to failed with error_message."""
        table = _create_config_table()
        _seed_index(
            table,
            index_id="sidx-fail-001",
            status="pending",
            index_type="keyword",
            storage_backend="opensearch",
            keyword_config={"schema_id": "schema-abc"},
        )

        mock_os_client = MagicMock()
        mock_os_client.indices.create.side_effect = Exception("Connection refused")
        publish_mock = MagicMock()

        import indexes.workers.create_search_index.handler as m

        m._dynamodb = None

        with (
            patch.object(m, "_get_opensearch_client", return_value=mock_os_client),
            patch.object(m, "publish_event", publish_mock),
        ):
            m._process_event({"index_id": "sidx-fail-001", "tenant_id": TENANT_ID})

        # Verify DynamoDB record is now failed with error message
        record = _get_record(table, "sidx-fail-001")
        assert record["status"] == "failed"
        assert "Connection refused" in record["error_message"]

        # Verify SearchIndexFailed event published
        publish_mock.assert_called_once()
        event_arg = publish_mock.call_args[0][0]
        assert event_arg.detail_type == "SearchIndexFailed"
        assert "Connection refused" in event_arg.error_message

    @mock_aws
    def test_skips_if_status_not_pending(self):
        """Worker skips processing if index is not in pending status."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-skip-001", status="active")

        import indexes.workers.create_search_index.handler as m

        m._dynamodb = None
        publish_mock = MagicMock()

        with patch.object(m, "publish_event", publish_mock):
            m._process_event({"index_id": "sidx-skip-001", "tenant_id": TENANT_ID})

        # Should not publish any event — skipped
        publish_mock.assert_not_called()

        # Record should remain unchanged
        record = _get_record(table, "sidx-skip-001")
        assert record["status"] == "active"
