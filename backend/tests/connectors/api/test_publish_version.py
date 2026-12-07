"""Version Catalog publish path.

Publishing records an immutable `{type}#{semver}` entry; re-publishing the same version is
rejected; a published version is available to connectors of that type (get_latest_version).
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from connectors.api.models import PublishVersionRequest, VersionCatalogEntry
from connectors.api.repository import ConnectorRepository, VersionAlreadyPublished

TABLE = "test-versions"


def _create_version_table(ddb):
    ddb.create_table(
        TableName=TABLE,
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
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _entry(version: str = "3.0.0", breaking: bool = False) -> VersionCatalogEntry:
    return VersionCatalogEntry(
        connector_type="s3",
        version=version,
        release_date=f"2026-07-09T00:00:0{version[0]}Z",
        status="available",
        s3_location=f"s3://b/connectors/s3/{version}/handler.zip",
        s3_bucket="b",
        s3_key=f"connectors/s3/{version}/handler.zip",
        s3_hash="sha256:abc",
        breaking=breaking,
        deployment_count=0,
        release_notes="release notes",
    )


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_version_table(ddb)
        yield ConnectorRepository(connectors_table_name="test-connectors", version_table_name=TABLE)


def test_publish_version_records_the_full_immutable_entry(repo):
    repo.publish_version(_entry("3.0.0", breaking=True))
    got = repo.get_version_from_catalog("s3", "3.0.0")
    assert got is not None
    assert got.version == "3.0.0"
    assert got.breaking is True
    assert got.release_notes == "release notes"
    # immutable artifact reference recorded
    assert got.s3_bucket == "b"
    assert got.s3_key == "connectors/s3/3.0.0/handler.zip"
    assert got.status == "available"


def test_republishing_the_same_version_is_rejected(repo):
    repo.publish_version(_entry("3.0.0", breaking=False))
    with pytest.raises(VersionAlreadyPublished):
        repo.publish_version(_entry("3.0.0", breaking=True))
    # the original entry is unchanged — a published version is immutable
    assert repo.get_version_from_catalog("s3", "3.0.0").breaking is False


def test_published_version_is_available_for_provisioning(repo):
    repo.publish_version(_entry("2.0.0"))
    repo.publish_version(_entry("3.0.0"))
    latest = repo.get_latest_version("s3")
    assert latest is not None
    assert latest.version == "3.0.0"  # available to connectors of this type
    assert repo.get_version_from_catalog("s3", "2.0.0") is not None


def test_publish_version_request_parses_camel_wire():
    req = PublishVersionRequest.model_validate(
        {
            "connectorType": "s3",
            "version": "3.1.0",
            "releaseNotes": "notes",
            "releasedAt": "2026-09-06",
            "breaking": True,
            "s3Bucket": "b",
            "s3Key": "connectors/s3/3.1.0/handler.zip",
            "s3Hash": "sha256:x",
        }
    )
    assert req.connectorType == "s3"
    assert req.version == "3.1.0"
    assert req.breaking is True
    assert req.s3Bucket == "b"
