"""A copying connector is registered on its target, and the target outlives it.

Against moto: the create registers the copier on the target's ``COPY_TARGETS`` row in
the same transaction (refused for an overlapping path or a deleted target), the target's
delete is refused while a copier exists, and the copier's delete frees its path.
"""

from __future__ import annotations

import boto3
import pytest
from domain.copy_target import ConnectorTargeted, CopyTargetGone, CopyTargetOverlap
from moto import mock_aws

from connectors.api.repository import ConnectorRepository

TABLE = "test-connectors"
TENANT = "t1"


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


def _target(repo):
    return repo.create_connector(
        TENANT,
        {
            "name": "store",
            "connector_type": "s3",
            "config": {"bucketName": "media", "bucketRegion": "us-east-1", "prefix": "in/"},
        },
        "u1",
    )


def _copier(repo, target_id, prefix, name="box"):
    return repo.create_connector(
        TENANT,
        {"name": name, "connector_type": "box", "config": {"destinationPrefix": prefix}},
        "u1",
        extra_fields={"copy_target_connector_id": target_id, "copy_target_prefix": prefix},
    )


def _delete(repo, item):
    return repo.apply_change(
        TENANT,
        item["connector_id"],
        {"status": "deleted"},
        "u1",
        current=item,
        record_events=lambda _after: [],
        release_storage=True,
    )


def test_a_copier_is_registered_on_its_target(repo):
    target = _target(repo)
    copier = _copier(repo, target["connector_id"], "in/box/a/")
    roots, rev = repo.copy_targets_registered(TENANT, target["connector_id"])
    assert roots == {copier["connector_id"]: "in/box/a/"}
    assert rev == 1


def test_two_copiers_may_not_write_overlapping_paths(repo):
    target = _target(repo)
    _copier(repo, target["connector_id"], "in/box/a/")
    with pytest.raises(CopyTargetOverlap):
        _copier(repo, target["connector_id"], "in/box/", name="second")
    _copier(repo, target["connector_id"], "in/box/b/", name="third")
    roots, _rev = repo.copy_targets_registered(TENANT, target["connector_id"])
    assert sorted(roots.values()) == ["in/box/a/", "in/box/b/"]


def test_the_target_cannot_be_deleted_while_a_copier_exists(repo):
    target = _target(repo)
    copier = _copier(repo, target["connector_id"], "in/box/a/")
    with pytest.raises(ConnectorTargeted) as info:
        _delete(repo, target)
    assert info.value.copier_ids == [copier["connector_id"]]
    assert repo.get_connector(target["connector_id"], TENANT)["status"] == "active"


def test_deleting_the_copier_frees_its_path_and_then_the_target_may_go(repo):
    target = _target(repo)
    copier = _copier(repo, target["connector_id"], "in/box/a/")
    _delete(repo, copier)
    roots, _rev = repo.copy_targets_registered(TENANT, target["connector_id"])
    assert roots == {}
    _copier(repo, target["connector_id"], "in/box/", name="again")
    other = _target_on_other_bucket(repo)
    _delete(repo, other)


def _target_on_other_bucket(repo):
    return repo.create_connector(
        TENANT,
        {
            "name": "other",
            "connector_type": "s3",
            "config": {"bucketName": "other", "bucketRegion": "us-east-1"},
        },
        "u1",
    )


def test_a_connector_nothing_copies_into_deletes_as_before(repo):
    target = _target(repo)
    assert _delete(repo, target)["status"] == "deleted"


def test_a_copier_of_a_deleted_target_is_refused(repo):
    target = _target(repo)
    _delete(repo, target)
    with pytest.raises(CopyTargetGone):
        _copier(repo, target["connector_id"], "in/box/a/")
    roots, _rev = repo.copy_targets_registered(TENANT, target["connector_id"])
    assert roots == {}
