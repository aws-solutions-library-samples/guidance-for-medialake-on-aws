"""``AssetRepository.attach_content_hash`` — the hash of a location registered without one.

A location registered hashless (no native checksum was readable) carried no
``content_hash`` on its Component, Location or LOCPTR, so the registration rule had
nothing to compare a later re-ingest against and every overwrite was a ``no_op``. The
attach writes the hash where a mint would have, once.
"""

import boto3
import pytest
from domain.register_request import RegisterAssetRequest
from domain.registration_service import register_new_asset
from moto import mock_aws

from tests.assets.location_helpers import wire_loc

TABLE = "test-assets-table"
URI = "s3://intake/shared/default/uploads/cut.edl"


def _create_table(ddb):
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


@pytest.fixture
def repo():
    with mock_aws():
        _create_table(boto3.resource("dynamodb", region_name="us-east-1"))
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        yield AssetRepository(TABLE)


def _hashless(repo):
    """Register an asset the way a connector does when it could not read a checksum."""
    req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc(URI),
            "classification": {"mediaType": "document", "format": "edl"},
            "connectorId": "conn-1",
            "size": 651,
        }
    )
    register_new_asset(repo, tenant_id="t1", req=req, user_id="u1")
    location = repo.find_by_location("t1", "s3", URI)
    assert location is not None and "content_hash" not in location
    return location


def _attach(repo, location, value="Y3JjNjQ="):
    return repo.attach_content_hash(
        "t1",
        asset_id=location["PK"].split("#ASSET#", 1)[1],
        rep_id=location["representation_id"],
        comp_id=location["component_id"],
        loc_id=location["location_id"],
        provider="s3",
        uri=URI,
        content_hash=value,
        checksum_algorithm="CRC64NVME",
    )


def test_the_hash_lands_on_the_location_the_component_and_the_pointer(repo):
    location = _hashless(repo)
    assert _attach(repo, location) is True

    # The pointer is what the next re-ingest is compared against.
    assert repo.find_locptr("t1", "s3", URI)["content_hash"] == "Y3JjNjQ="
    assert repo.find_by_location("t1", "s3", URI)["content_hash"] == "Y3JjNjQ="
    asset_id = location["PK"].split("#ASSET#", 1)[1]
    component = repo.get_component(
        "t1", asset_id, location["representation_id"], location["component_id"]
    )
    assert component["content_hash"] == "Y3JjNjQ="
    assert component["checksum_algorithm"] == "CRC64NVME"


def test_by_checksum_dedup_can_find_it(repo):
    location = _hashless(repo)
    _attach(repo, location)
    hits = repo.find_components_by_hash("t1", "CRC64NVME", "Y3JjNjQ=")
    assert [h["component_id"] for h in hits] == [location["component_id"]]


def test_a_second_attach_changes_nothing(repo):
    """Conditional on no hash yet: a racing registration that attached first wins, and
    a later different hash is never written over it."""
    location = _hashless(repo)
    assert _attach(repo, location, "first") is True
    assert _attach(repo, location, "second") is False
    assert repo.find_locptr("t1", "s3", URI)["content_hash"] == "first"


def test_no_content_claim_is_written(repo):
    """The per-connector HASHCLAIM guards a mint against a concurrent duplicate; an
    attach mints nothing, so it must not leave a claim a later mint would trip on."""
    location = _hashless(repo)
    _attach(repo, location)
    claims = [
        item
        for item in repo._table.scan()["Items"]  # noqa: SLF001 — the claim has no reader
        if str(item.get("PK", "")).find("HASHCLAIM") >= 0
    ]
    assert claims == []
