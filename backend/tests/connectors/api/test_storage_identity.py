"""Connector storage identity: fixed at creation, and no overlap within a tenant.

Against moto: the storage registry makes overlapping creates in one tenant fail (also
when two creates race), the same bucket in another tenant is fine, a deleted
connector's storage can be watched again, and ``config_rev`` starts at 1 and moves only
for operator changes.
"""

from __future__ import annotations

import boto3
import pytest
from domain.storage_identity import StorageOverlap, prefixes_overlap
from moto import mock_aws

from connectors.api.models import UpdateConnectorRequest
from connectors.api.repository import ConnectorRepository

TABLE = "test-connectors"


@pytest.fixture
def repo():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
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
        yield ConnectorRepository(connectors_table_name=TABLE, version_table_name="v")


def _create(repo, tenant="t1", bucket="media", prefix=None, name="c"):
    # The declared settings model: a type and its settings under ``config``, verbatim.
    config = {"bucketName": bucket, "bucketRegion": "us-east-1"}
    if prefix is not None:
        config["prefix"] = prefix
    return repo.create_connector(
        tenant, {"name": name, "connector_type": "s3", "config": config}, "u1"
    )


@pytest.mark.parametrize(
    ("a", "b", "overlap"),
    [
        (None, "anything/", True),
        ("media/", "media/raw/", True),
        ("media/raw/", "media/", True),
        ("media/", "media/", True),
        ("media/", "mediaX/", False),
        ("a/", "b/", False),
    ],
)
def test_prefix_overlap(a, b, overlap):
    assert prefixes_overlap(a, b) is overlap


def test_disjoint_prefixes_coexist_and_overlapping_ones_are_refused(repo):
    first = _create(repo, prefix="news/")
    _create(repo, prefix="sport/")
    with pytest.raises(StorageOverlap) as exc:
        _create(repo, prefix="news/2026/")
    assert exc.value.existing_connector_id == first["connector_id"]
    with pytest.raises(StorageOverlap):
        _create(repo)  # the whole bucket covers both


def test_the_same_bucket_in_another_tenant_is_allowed(repo):
    _create(repo, tenant="t1")
    _create(repo, tenant="t2")


def test_a_create_that_lost_a_race_is_refused(repo, monkeypatch):
    """The overlap check read an empty registry; another create registered before the
    transaction. The registry's rev no longer matches, so this create fails."""
    real = repo.storage_registered
    calls = {"n": 0}

    def stale_then_real(tenant_id, bucket):
        calls["n"] += 1
        if calls["n"] == 1:
            _create_behind_the_check()
            return {}, 0
        return real(tenant_id, bucket)

    def _create_behind_the_check():
        monkeypatch.setattr(repo, "storage_registered", real)
        _create(repo, prefix="news/", name="winner")
        monkeypatch.setattr(repo, "storage_registered", stale_then_real)

    monkeypatch.setattr(repo, "storage_registered", stale_then_real)
    with pytest.raises(StorageOverlap):
        _create(repo, prefix="news/", name="loser")
    registered, _rev = real("t1", "media")
    assert len(registered) == 1


def test_a_deleted_connectors_storage_can_be_watched_again(repo):
    first = _create(repo, prefix="news/")
    repo.soft_delete_connector("t1", first["connector_id"], "u1")
    repo.release_storage("t1", "media", first["connector_id"])
    repo.release_storage("t1", "media", first["connector_id"])  # idempotent
    second = _create(repo, prefix="news/")
    assert second["connector_id"] != first["connector_id"]


def test_config_rev_moves_only_for_operator_changes(repo):
    item = _create(repo, prefix="news/")
    cid = item["connector_id"]
    assert item["config_rev"] == 1
    repo.update_connector("t1", cid, {"status_message": "health"}, "svc")
    assert repo.get_connector(cid, "t1")["config_rev"] == 1
    repo.update_connector("t1", cid, {"status": "inactive"}, "u1", bump_config_rev=True)
    assert repo.get_connector(cid, "t1")["config_rev"] == 2
    deleted = repo.soft_delete_connector("t1", cid, "u1")
    assert deleted["config_rev"] == 3


@pytest.mark.parametrize("field", ["prefix", "iamRoleArn", "bucketName"])
def test_storage_identity_cannot_be_patched(field):
    with pytest.raises(ValueError):
        UpdateConnectorRequest.model_validate({field: "x"})
