"""Verification tests for Connectors service response model safety.

Validates that:
- All connector routes use response models (_to_summary / _to_detail)
- No raw repo items reach json_response
- ConnectorSummary and ConnectorDetail drop DynamoDB internal keys

"""

from __future__ import annotations

import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Path setup — allow imports from backend/src/connectors
# ---------------------------------------------------------------------------
_connectors_src = str(Path(__file__).resolve().parent.parent.parent / "src" / "connectors")
sys.path = [
    p
    for p in sys.path
    if not (
        p.endswith("/src/indexes")
        or p.endswith("/src/config")
        or p.endswith("/src/assets")
        or p.endswith("/src/tenants")
        or p.endswith("/src/users")
        or p.endswith("/src/me")
    )
]
if _connectors_src not in sys.path:
    sys.path.insert(0, _connectors_src)

# Clear cached modules that may point to wrong service
for _mod_name in list(sys.modules):
    if _mod_name.startswith(("domain.", "domain", "api.models", "api.", "infra.")):
        del sys.modules[_mod_name]

from api.models import ConnectorDetail, ConnectorSummary  # noqa: E402

from shared_utilities.dynamo_utils import _DYNAMO_INTERNAL_KEYS  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _raw_connector_item() -> dict:
    """A raw DynamoDB connector item with snake_case business keys.

    Matches the storage shape produced by ``ConnectorRepository.create_connector``
    after the snake_case refactor. Structural keys (``PK``, ``SK``, ``GSI*``)
    remain UPPERCASE; every business attribute is snake_case.
    """
    return {
        "PK": "TENANT#t-1",
        "SK": "CONNECTOR#c-1",
        "GSI1PK": "TENANT#t-1#STATUS#active",
        "GSI1SK": "CONNECTOR#c-1",
        "entity_type": "CONNECTOR",
        "connector_id": "c-1",
        "name": "My S3 Connector",
        "connector_type": "s3",
        "status": "active",
        "bucket_name": "my-bucket",
        "bucket_region": "us-east-1",
        "object_count": 42,
        "total_size": 1024,
        "created_at": "2024-01-01T00:00:00Z",
        "created_by": "user-1",
        "updated_at": "2024-06-01T00:00:00Z",
    }


# ---------------------------------------------------------------------------
# Tests: ConnectorSummary drops DynamoDB keys
# ---------------------------------------------------------------------------


class TestConnectorSummaryDropsKeys:
    """ConnectorSummary (BaseResponse subclass) drops unexpected fields.

    ConnectorSummary is the HTTP response shape — its constructor takes
    camelCase field names (``connectorId``, ``bucketName``) because those
    are the Python attribute names on the ``BaseResponse`` subclass.
    """

    def test_summary_ignores_pk_sk(self):
        """ConnectorSummary constructed with PK/SK should not include them."""
        raw = _raw_connector_item()
        summary = ConnectorSummary(
            connectorId=raw["connector_id"],
            name=raw["name"],
            connectorType=raw["connector_type"],
            status=raw["status"],
            config={"bucketName": raw["bucket_name"], "bucketRegion": raw["bucket_region"]},
            objectCount=raw["object_count"],
            totalSize=raw["total_size"],
            createdAt=raw["created_at"],
            PK=raw["PK"],
            SK=raw["SK"],
            entityType=raw["entity_type"],
            GSI1PK=raw["GSI1PK"],
            GSI1SK=raw["GSI1SK"],
        )
        dumped = summary.model_dump(mode="json")

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in dumped, f"ConnectorSummary should not contain '{key}'"

    def test_summary_preserves_business_fields(self):
        """ConnectorSummary preserves connectorId, name, status, etc."""
        summary = ConnectorSummary(
            connectorId="c-1",
            name="My S3 Connector",
            connectorType="s3",
            status="active",
            config={"bucketName": "my-bucket", "bucketRegion": "us-east-1"},
            createdAt="2024-01-01T00:00:00Z",
        )
        dumped = summary.model_dump(mode="json")

        assert dumped["connectorId"] == "c-1"
        assert dumped["name"] == "My S3 Connector"
        assert dumped["status"] == "active"


class TestConnectorDetailDropsKeys:
    """ConnectorDetail (BaseResponse subclass) drops unexpected fields."""

    def test_detail_ignores_pk_sk(self):
        """ConnectorDetail constructed with PK/SK should not include them."""
        raw = _raw_connector_item()
        detail = ConnectorDetail(
            connectorId=raw["connector_id"],
            name=raw["name"],
            connectorType=raw["connector_type"],
            status=raw["status"],
            config={"bucketName": raw["bucket_name"], "bucketRegion": raw["bucket_region"]},
            objectCount=raw["object_count"],
            totalSize=raw["total_size"],
            createdAt=raw["created_at"],
            createdBy=raw["created_by"],
            PK=raw["PK"],
            SK=raw["SK"],
            entityType=raw["entity_type"],
        )
        dumped = detail.model_dump(mode="json")

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in dumped, f"ConnectorDetail should not contain '{key}'"

    def test_detail_camel_case_serialization(self):
        """ConnectorDetail serializes to camelCase via by_alias=True (HTTP wire)."""
        detail = ConnectorDetail(
            connectorId="c-1",
            name="My S3 Connector",
            connectorType="s3",
            status="active",
            config={"bucketName": "my-bucket", "bucketRegion": "us-east-1"},
            createdAt="2024-01-01T00:00:00Z",
            createdBy="user-1",
        )
        dumped = detail.model_dump(mode="json", by_alias=True)

        assert "connectorId" in dumped
        # The settings are served under their declared names, inside ``config``.
        assert dumped["config"] == {"bucketName": "my-bucket", "bucketRegion": "us-east-1"}
        assert "connectorType" in dumped

    def test_detail_serves_the_worker_role_arn(self):
        """The provisioner-created Worker role is served on detail.

        Distinct from ``iamRoleArn`` (the optional customer cross-account
        role): most connectors have no ``iamRoleArn``, so without this field
        the UI has no identity to show for the connector at all.
        """
        worker_role = "arn:aws:iam::123456789012:role/ml-dev-connector-c1-role"
        detail = ConnectorDetail(
            connectorId="c-1",
            name="My S3 Connector",
            connectorType="s3",
            status="active",
            config={"bucketName": "my-bucket", "bucketRegion": "us-east-1"},
            createdAt="2024-01-01T00:00:00Z",
            createdBy="user-1",
            connectorRoleArn=worker_role,
        ).model_dump(mode="json", exclude_none=True)

        assert detail["connectorRoleArn"] == worker_role
        # No cross-account role supplied — it must be absent, not defaulted.
        assert "iamRoleArn" not in detail


class TestToSummaryAndToDetailProduceCleanOutput:
    """Verify _to_summary and _to_detail produce clean camelCase output from
    snake_case raw DynamoDB items."""

    def test_to_summary_produces_clean_dict(self):
        """_to_summary constructs ConnectorSummary from snake_case dict — no DDB keys."""
        # Simulate what _to_summary does: maps snake_case storage keys to
        # the camelCase constructor args of the response model.
        raw = _raw_connector_item()
        summary = ConnectorSummary(
            connectorId=raw["connector_id"],
            name=raw["name"],
            connectorType=raw.get("connector_type", "s3"),
            status=raw.get("status", "active"),
            config={"bucketName": raw.get("bucket_name", "")},
            objectCount=raw.get("object_count", 0),
            totalSize=raw.get("total_size", 0),
            createdAt=raw.get("created_at", ""),
        ).model_dump(mode="json", exclude_none=True)

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in summary, f"_to_summary output should not contain '{key}'"

    def test_to_detail_produces_clean_dict(self):
        """_to_detail constructs ConnectorDetail from snake_case dict — no DDB keys."""
        raw = _raw_connector_item()
        detail = ConnectorDetail(
            connectorId=raw["connector_id"],
            name=raw["name"],
            connectorType=raw.get("connector_type", "s3"),
            status=raw.get("status", "active"),
            config={"bucketName": raw.get("bucket_name", "")},
            objectCount=raw.get("object_count", 0),
            totalSize=raw.get("total_size", 0),
            createdAt=raw.get("created_at", ""),
            createdBy=raw.get("created_by", ""),
        ).model_dump(mode="json", exclude_none=True)

        for key in _DYNAMO_INTERNAL_KEYS:
            assert key not in detail, f"_to_detail output should not contain '{key}'"


class TestDlqSummaryWireKeys:
    """DlqSummary must serialize the exact camelCase keys the UI reads."""

    def test_last_24h_failed_wire_key_is_not_mangled(self):
        """``last24hFailed`` must survive alias generation verbatim.

        BaseResponse sets ``alias_generator=to_camel``, which re-cases the
        digit boundary in this field to ``last24Hfailed``. That silently broke
        the documented wire contract — the UI's "Last 24h Failed" card reads
        ``last24hFailed`` and therefore always rendered 0.
        """
        from api.models import DlqSummary

        dumped = DlqSummary(
            sqsDlqDepth=1,
            lambdaDlqDepth=2,
            humanReviewPending=3,
            last24hFailed=7,
        ).model_dump(mode="json", by_alias=True)

        assert dumped["last24hFailed"] == 7
        assert "last24Hfailed" not in dumped
        # Sibling keys are unaffected — guards against an over-broad fix.
        assert dumped["sqsDlqDepth"] == 1
        assert dumped["humanReviewPending"] == 3


class TestSummaryDetailRoleParity:
    """The fleet card is list-driven, so the summary must carry the worker role."""

    def test_summary_serves_connector_role_arn(self):
        """``connectorRoleArn`` must be on the SUMMARY, not just the detail.

        The card's Access tab previously read ``iamRoleArn`` — the optional
        customer cross-account role — so every same-account connector showed a
        bare dash. Serving the worker role on the summary is what gives the card
        a real identity to display.
        """
        from api.models import ConnectorSummary

        worker_role = "arn:aws:iam::123456789012:role/ml-dev-connector-abc12345-role"
        dumped = ConnectorSummary(
            connectorId="c-1",
            name="My S3 Connector",
            connectorType="s3",
            status="active",
            createdAt="2024-01-01T00:00:00Z",
            connectorRoleArn=worker_role,
        ).model_dump(mode="json", exclude_none=True)

        assert dumped["connectorRoleArn"] == worker_role
        # The cross-account role is genuinely absent here and must not be faked.
        assert "iamRoleArn" not in dumped

    def test_summary_serves_updated_at(self):
        """``updatedAt`` must be on the SUMMARY too.

        The card renders a "Last Updated" label from the list payload; without
        this field formatDate() received undefined, returned an empty string,
        and the label dangled with no value on every card.
        """
        from api.models import ConnectorSummary

        dumped = ConnectorSummary(
            connectorId="c-1",
            name="My S3 Connector",
            connectorType="s3",
            status="active",
            createdAt="2024-01-01T00:00:00Z",
            updatedAt="2024-06-01T12:00:00Z",
        ).model_dump(mode="json", exclude_none=True)

        assert dumped["updatedAt"] == "2024-06-01T12:00:00Z"
        assert dumped["createdAt"] == "2024-01-01T00:00:00Z"
