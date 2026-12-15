"""Managed connectors — the ingest path for a system Media Lake deployed itself.

A connector normally watches someone else's system (a bucket reached with a role they
granted). ``ownership="managed"`` describes the other case — the Uploads intake bucket
Media Lake deploys itself. It is a platform field, not a setting: only the
managed-intake seeder writes it, the API cannot create one, and a managed connector
cannot be deleted. Provisioning reads it to leave CORS to the CDK construct.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# The API modules import their siblings by bare name (``from models import ...``), as
# they do in the Lambda bundle.
_API = Path(__file__).resolve().parents[2] / "src" / "connectors" / "api"
if str(_API) not in sys.path:
    sys.path.insert(0, str(_API))

from connectors.api.models import CreateConnectorRequest  # noqa: E402
from connectors.api.repository import ConnectorRepository  # noqa: E402
from tests.connectors.api.test_managed_intake import seeding  # noqa: E402, F401


def _repository() -> ConnectorRepository:
    repository = object.__new__(ConnectorRepository)
    repository._connectors_table = MagicMock()
    return repository


class TestOwnershipIsAPlatformField:
    def test_the_api_cannot_ask_for_a_managed_connector(self):
        """Nothing a caller sends sets ownership: an undeletable connector is the
        platform's to make, not the API's."""
        assert "ownership" not in CreateConnectorRequest.model_fields
        assert "bucketOwnership" not in CreateConnectorRequest.model_fields

    def test_a_connector_is_customer_owned_unless_the_platform_says_otherwise(self):
        repository = _repository()
        item = repository.create_connector(
            "t-1", {"name": "n", "connector_type": "s3", "config": {}}, "u-1"
        )
        assert item["ownership"] == "customer"

    @pytest.mark.parametrize("ownership", ["managed", "customer"])
    def test_an_internal_caller_may_record_who_owns_it(self, ownership):
        repository = _repository()
        item = repository.create_connector(
            "t-1",
            {"name": "n", "connector_type": "s3", "config": {}, "ownership": ownership},
            "u-1",
        )
        assert item["ownership"] == ownership


class TestTheSeederWritesTheDeclaredModel:
    """The connectors domain seeds the intake connector (``managed_intake``); the uploads
    custom resource only seeds its alias and never writes the connectors table."""

    def test_the_intake_record_carries_settings_and_ownership(self, seeding):  # noqa: F811
        managed_intake, repository, _outbox = seeding

        item = managed_intake.seed_managed_connector(
            tenant_id="default",
            bucket_name="ml-dev-uploads-123456789012-us-east-1",
            bucket_region="us-east-1",
            revision="2",
        )

        stored = repository.get_connector(item["connector_id"], "default")
        assert stored["ownership"] == "managed"
        assert stored["config"] == {
            "bucketName": "ml-dev-uploads-123456789012-us-east-1",
            "bucketRegion": "us-east-1",
            "uploadPermission": "read_write",
            "prefixFilter": {"include": [], "exclude": ["scratch/"]},
        }
        assert not {"bucket_name", "bucket_ownership", "upload_permission"} & set(stored)
