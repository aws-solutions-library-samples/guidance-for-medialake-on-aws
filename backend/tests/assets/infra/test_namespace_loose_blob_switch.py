"""``AssetRepository.set_namespace_loose_blob_index``: the switch moves in place, in order."""

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

TABLE = "test-assets-table"
TENANT = "t-1"
NAMESPACE = "acme.editorial"


@pytest.fixture
def repo():
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        yield AssetRepository(TABLE)


def _row(**extra):
    return {"namespace": NAMESPACE, "revision": 3, "loose_blob_index": False, **extra}


def _stored(repo):
    rows = [r for r in repo.list_namespace_eligibility(TENANT) if r["namespace"] == NAMESPACE]
    return rows[0]


def test_a_newer_settings_event_moves_the_switch_and_the_revision(repo):
    repo.put_namespace_eligibility(TENANT, _row())
    assert repo.set_namespace_loose_blob_index(TENANT, NAMESPACE, enabled=True, revision=4)
    row = _stored(repo)
    assert row["loose_blob_index"] is True and row["revision"] == 4


def test_an_older_settings_event_is_a_no_op(repo):
    repo.put_namespace_eligibility(TENANT, _row(revision=5, loose_blob_index=True))
    assert not repo.set_namespace_loose_blob_index(TENANT, NAMESPACE, enabled=False, revision=4)
    assert _stored(repo)["loose_blob_index"] is True


def test_a_settings_event_that_outruns_the_publish_raises_so_it_is_redelivered(repo):
    with pytest.raises(ClientError):
        repo.set_namespace_loose_blob_index(TENANT, NAMESPACE, enabled=True, revision=4)
    assert not [r for r in repo.list_namespace_eligibility(TENANT) if r["namespace"] == NAMESPACE]


def test_a_redelivered_publish_after_the_settings_event_loses(repo):
    repo.put_namespace_eligibility(TENANT, _row())
    repo.set_namespace_loose_blob_index(TENANT, NAMESPACE, enabled=True, revision=4)
    assert not repo.put_namespace_eligibility(TENANT, _row(revision=3))
    assert _stored(repo)["loose_blob_index"] is True
