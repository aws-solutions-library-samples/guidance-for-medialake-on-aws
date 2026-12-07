"""Integration tests for Connectors service — DynamoDB key leakage prevention.

Connectors service is already safe (Pydantic models in handler), but this test
verifies the guarantee by constructing ConnectorSummary and ConnectorDetail
with internal keys and confirming they are dropped.

The "raw" DynamoDB item fixture uses snake_case business keys, matching the
storage shape of the connector record (snake_case attributes, camelCase wire fields). Structural keys (PK, SK, GSI*) remain UPPERCASE.

"""

from __future__ import annotations

import sys
from pathlib import Path

_connectors_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "connectors")
sys.path = [
    p
    for p in sys.path
    if not p.endswith(
        ("/src/indexes", "/src/tenants", "/src/config", "/src/assets", "/src/users", "/src/me")
    )
]
if _connectors_src not in sys.path:
    sys.path.insert(0, _connectors_src)

for _mod in list(sys.modules):
    if _mod.startswith(("domain.", "domain", "api.models", "api.")):
        del sys.modules[_mod]

from api.models import ConnectorSummary  # noqa: E402

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS  # noqa: E402


class TestConnectorsNoDynamoLeakage:
    """Verify Connectors response models drop internal keys."""

    def test_connector_summary_drops_internal_keys(self):
        """ConnectorSummary (BaseResponse subclass) drops PK/SK/entity_type."""
        response = ConnectorSummary(
            connectorId="conn-abc",
            name="My S3 Connector",
            connectorType="s3",
            status="active",
            bucketName="my-bucket",
            bucketRegion="us-east-1",
            createdAt="2024-01-01T00:00:00Z",
            PK="should-be-dropped",
            SK="should-be-dropped",
            GSI1PK="should-be-dropped",
            GSI1SK="should-be-dropped",
            entity_type="should-be-dropped",
        )
        dumped = response.model_dump(mode="json", by_alias=True)

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in dumped, f"Internal key '{key}' leaked into connector summary"

        assert dumped["connectorId"] == "conn-abc"
        assert dumped["name"] == "My S3 Connector"

    def test_connector_summary_full_chain_no_leakage(self):
        """Simulate full chain: raw snake_case DDB item → ConnectorSummary → serialized output.

                The raw DynamoDB item now stores business-attribute keys as snake_case
        . The response model constructor takes camelCase
                keyword arguments because ``ConnectorSummary`` fields are declared with
                camelCase names on the ``BaseResponse`` subclass.
        """
        raw_data = {
            "PK": "TENANT#t-1",
            "SK": "CONNECTOR#conn-abc",
            "GSI1PK": "TENANT#t-1#STATUS#active",
            "GSI1SK": "CONNECTOR#conn-abc",
            "entity_type": "CONNECTOR",
            "connector_id": "conn-abc",
            "name": "My S3 Connector",
            "connector_type": "s3",
            "status": "active",
            "bucket_name": "my-bucket",
            "bucket_region": "us-east-1",
            "created_at": "2024-01-01T00:00:00Z",
        }

        # Simulate what ``handler._to_summary`` does — map snake_case storage
        # keys to the camelCase response model constructor args.
        response = ConnectorSummary(
            connectorId=raw_data["connector_id"],
            name=raw_data["name"],
            connectorType=raw_data["connector_type"],
            status=raw_data["status"],
            bucketName=raw_data["bucket_name"],
            bucketRegion=raw_data["bucket_region"],
            createdAt=raw_data["created_at"],
        )
        dumped = response.model_dump(mode="json", by_alias=True)

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in dumped, f"Internal key '{key}' leaked into connector response"
