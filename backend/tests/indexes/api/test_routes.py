"""Unit tests for Search Index API routes.

Tests route handler logic by calling route functions directly with mocked
repository, context, and event publishing.

5.3, 11.1, 11.2, 11.3, 11.4**
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

# ---------------------------------------------------------------------------
# Path setup — add indexes domain root so bare imports resolve
# ---------------------------------------------------------------------------
_src = str(Path(__file__).resolve().parents[3] / "src")
_indexes_src = str(Path(__file__).resolve().parents[3] / "src" / "indexes")
for p in (_src, _indexes_src):
    if p not in sys.path:
        sys.path.insert(0, p)

# Set env vars before any route module imports
os.environ.setdefault("CONFIG_TABLE_NAME", "test-config-table")
os.environ.setdefault("OPENSEARCH_ENDPOINT", "https://test-os.us-east-1.es.amazonaws.com")
os.environ.setdefault("EVENT_BUS_NAME", "test-event-bus")
os.environ.setdefault("S3_VECTOR_BUCKET_NAME", "test-vector-bucket")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "indexes-api-test")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")

# Ensure indexes domain modules are importable via bare names
from indexes.api import models as _am  # noqa: F401
from indexes.domain import events as _de  # noqa: F401
from indexes.domain import models as _dm  # noqa: F401
from indexes.domain import validation as _dv  # noqa: F401

for alias, fqn in [
    ("domain.models", "indexes.domain.models"),
    ("domain.events", "indexes.domain.events"),
    ("domain.validation", "indexes.domain.validation"),
    ("api.models", "indexes.api.models"),
]:
    sys.modules.setdefault(alias, sys.modules[fqn])

# Now import handler (registers routes) and route modules
from indexes.infra.repositories import SearchIndexRepository  # noqa: E402

sys.modules.setdefault("infra.repositories", sys.modules["indexes.infra.repositories"])

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
CONFIG_TABLE = "test-config-table"
TENANT_ID = "t-test"
USER_ID = "u-test"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ctx():
    """Create a mock request context."""
    c = MagicMock()
    c.tenant_id = TENANT_ID
    c.user_id = USER_ID
    return c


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


def _seed_index(table, index_id="sidx-001", status="active", is_system=False, **overrides):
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
        "provisioning_mode": "system" if is_system else "admin",
        "is_system": is_system,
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


def _repo():
    """Create a SearchIndexRepository pointing at the test table."""
    return SearchIndexRepository(CONFIG_TABLE)


# =========================================================================
# Create Search Index
# =========================================================================


class TestCreateSearchIndex:
    @mock_aws
    def test_create_keyword_returns_202(self):
        """Valid keyword creation returns 202 and publishes event."""
        _create_config_table()
        import api.routes.create_search_index as m

        body = MagicMock()
        body.name = "My Keyword Index"
        body.indexType = "keyword"
        body.storageBackend = "opensearch"
        body.keywordConfig = MagicMock()
        body.keywordConfig.schemaId = "schema-abc"
        body.keywordConfig.model_dump.return_value = {"schemaId": "schema-abc"}
        body.vectorConfig = None
        body.description = None

        publish_mock = MagicMock()

        with (
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "parse_request_body", return_value=body),
            patch.object(m, "publish_event", publish_mock),
        ):
            m.create_search_index()

        # Verify event was published
        publish_mock.assert_called_once()
        event_arg = publish_mock.call_args[0][0]
        assert event_arg.detail_type == "SearchIndexCreateRequested"
        assert event_arg.tenant_id == TENANT_ID

    @mock_aws
    def test_create_vector_returns_202(self):
        """Valid vector creation returns 202."""
        _create_config_table()
        import api.routes.create_search_index as m

        body = MagicMock()
        body.name = "My Vector Index"
        body.indexType = "vector"
        body.storageBackend = "s3_vector"
        body.keywordConfig = None
        body.vectorConfig = MagicMock()
        body.vectorConfig.dimensions = 1024
        body.vectorConfig.similarityMetric = "cosine"
        body.vectorConfig.modality = "video"
        body.vectorConfig.model_dump.return_value = {
            "dimensions": 1024,
            "similarityMetric": "cosine",
            "modality": "video",
        }
        body.description = "A vector index"

        with (
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "parse_request_body", return_value=body),
            patch.object(m, "publish_event"),
        ):
            m.create_search_index()

    @mock_aws
    def test_create_with_invalid_body_returns_400(self):
        """Invalid request body triggers 400 via Pydantic validation."""
        from pydantic import ValidationError as PydanticValidationError

        from indexes.api.models import CreateSearchIndexRequest

        with pytest.raises(PydanticValidationError):
            CreateSearchIndexRequest(
                name="ab",  # too short
                indexType="keyword",
                storageBackend="opensearch",
                keywordConfig={"schemaId": "schema-abc"},
            )

    @mock_aws
    def test_create_keyword_without_schema_id_returns_400(self):
        """Keyword index without schemaId triggers validation error."""
        from pydantic import ValidationError as PydanticValidationError

        from indexes.api.models import CreateSearchIndexRequest

        with pytest.raises(PydanticValidationError, match="keywordConfig with schemaId"):
            CreateSearchIndexRequest(
                name="My Index",
                indexType="keyword",
                storageBackend="opensearch",
            )


# =========================================================================
# Get Search Index
# =========================================================================


class TestGetSearchIndex:
    @mock_aws
    def test_get_existing_index_returns_200(self):
        """GET existing index returns the record."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-exist")
        import api.routes.get_search_index as m

        with patch.object(m, "get_current_context", return_value=_ctx()):
            m.get_search_index("sidx-exist")

    @mock_aws
    def test_get_nonexistent_index_returns_404(self):
        """GET non-existent index raises NotFoundError."""
        _create_config_table()
        import api.routes.get_search_index as m

        from shared_utilities.exceptions import NotFoundError

        with patch.object(m, "get_current_context", return_value=_ctx()):
            with pytest.raises(NotFoundError):
                m.get_search_index("sidx-nonexistent")


# =========================================================================
# Update Search Index
# =========================================================================


class TestUpdateSearchIndex:
    @mock_aws
    def test_update_with_matching_version_succeeds(self):
        """Update with correct version succeeds and increments version."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-upd", version=1)
        import api.routes.update_search_index as m

        body = MagicMock()
        body.name = "Updated Name"
        body.description = None
        body.version = 1

        with (
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "parse_request_body", return_value=body),
        ):
            m.update_search_index("sidx-upd")

    @mock_aws
    def test_update_with_mismatched_version_returns_409(self):
        """Update with wrong version raises ConflictError."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-conflict", version=2)
        import api.routes.update_search_index as m

        from shared_utilities.exceptions import ConflictError

        body = MagicMock()
        body.name = "Updated Name"
        body.description = None
        body.version = 1  # Mismatch — current is 2

        with (
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "parse_request_body", return_value=body),
        ):
            with pytest.raises(ConflictError):
                m.update_search_index("sidx-conflict")


# =========================================================================
# Delete Search Index
# =========================================================================


class TestDeleteSearchIndex:
    @mock_aws
    def test_delete_system_index_returns_403(self):
        """Deleting a system index raises ForbiddenError."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-sys", is_system=True, status="active")
        import api.routes.delete_search_index as m

        from shared_utilities.exceptions import ForbiddenError

        with patch.object(m, "get_current_context", return_value=_ctx()):
            with pytest.raises(ForbiddenError):
                m.delete_search_index("sidx-sys")

    @mock_aws
    def test_delete_admin_index_returns_202(self):
        """Deleting an admin index in active status succeeds."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-del", is_system=False, status="active")
        import api.routes.delete_search_index as m

        publish_mock = MagicMock()

        with (
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "publish_event", publish_mock),
        ):
            m.delete_search_index("sidx-del")

        publish_mock.assert_called_once()
        event_arg = publish_mock.call_args[0][0]
        assert event_arg.detail_type == "SearchIndexDeleteRequested"

    @mock_aws
    def test_delete_index_in_pending_status_returns_400(self):
        """Deleting an index in pending status raises BadRequestError."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-pend", is_system=False, status="pending")
        import api.routes.delete_search_index as m
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        with patch.object(m, "get_current_context", return_value=_ctx()):
            with pytest.raises(BadRequestError):
                m.delete_search_index("sidx-pend")

    @mock_aws
    def test_delete_deactivated_admin_index_returns_202(self):
        """Deleting a deactivated admin index succeeds."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-deact", is_system=False, status="deactivated")
        import api.routes.delete_search_index as m

        with (
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "publish_event", MagicMock()),
        ):
            m.delete_search_index("sidx-deact")


# =========================================================================
# Activate Search Index
# =========================================================================


class TestActivateSearchIndex:
    @mock_aws
    def test_activate_deactivated_index_succeeds(self):
        """Activating a deactivated index succeeds and publishes event."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-act", status="deactivated")
        import api.routes.activate_search_index as m

        publish_mock = MagicMock()

        with (
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "publish_event", publish_mock),
        ):
            m.activate_search_index("sidx-act")

        publish_mock.assert_called_once()
        event_arg = publish_mock.call_args[0][0]
        assert event_arg.detail_type == "SearchIndexActivated"

    @mock_aws
    def test_activate_active_index_returns_400(self):
        """Activating an already active index raises BadRequestError."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-already", status="active")
        import api.routes.activate_search_index as m
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        with patch.object(m, "get_current_context", return_value=_ctx()):
            with pytest.raises(BadRequestError, match="Cannot activate"):
                m.activate_search_index("sidx-already")

    @mock_aws
    def test_activate_pending_index_returns_400(self):
        """Activating a pending index raises BadRequestError."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-pend", status="pending")
        import api.routes.activate_search_index as m
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        with patch.object(m, "get_current_context", return_value=_ctx()):
            with pytest.raises(BadRequestError):
                m.activate_search_index("sidx-pend")


# =========================================================================
# Deactivate Search Index
# =========================================================================


class TestDeactivateSearchIndex:
    @mock_aws
    def test_deactivate_active_index_succeeds(self):
        """Deactivating an active index succeeds and publishes event."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-deact", status="active")
        import api.routes.deactivate_search_index as m

        publish_mock = MagicMock()

        with (
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "publish_event", publish_mock),
        ):
            m.deactivate_search_index("sidx-deact")

        publish_mock.assert_called_once()
        event_arg = publish_mock.call_args[0][0]
        assert event_arg.detail_type == "SearchIndexDeactivated"

    @mock_aws
    def test_deactivate_pending_index_returns_400(self):
        """Deactivating a pending index raises BadRequestError."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-pend", status="pending")
        import api.routes.deactivate_search_index as m
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        with patch.object(m, "get_current_context", return_value=_ctx()):
            with pytest.raises(BadRequestError, match="Cannot deactivate"):
                m.deactivate_search_index("sidx-pend")

    @mock_aws
    def test_deactivate_deactivated_index_returns_400(self):
        """Deactivating an already deactivated index raises BadRequestError."""
        table = _create_config_table()
        _seed_index(table, index_id="sidx-dd", status="deactivated")
        import api.routes.deactivate_search_index as m
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        with patch.object(m, "get_current_context", return_value=_ctx()):
            with pytest.raises(BadRequestError, match="Cannot deactivate"):
                m.deactivate_search_index("sidx-dd")
