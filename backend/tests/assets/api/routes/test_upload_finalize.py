"""A multipart upload registered from its first part, then completed — through the real route.

The S3 GetPart intake registers an asset while its upload is still in progress, with a
``receiving`` Location and no size or hash. The completion registration of the same uri
must land the bytes on that Location: one asset, no version, pipelines never started by
the part-time registration. Every step goes through ``POST /assets`` with the real
repository on moto.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from api.routes import create_asset
from domain.events import EffectiveStorageClassChanged
from domain.register_request import RegisterAssetRequest
from moto import mock_aws

from tests.assets.location_helpers import wire_loc

TABLE = "test-assets-table"
URI = "s3://getpart-bucket/incoming/feed.mp4"
CTX = SimpleNamespace(
    tenant_id="t1",
    user_id="connector-worker",
    correlation_id="corr-1",
    is_service=True,
    # The connector worker cannot opt out of triggers itself; the platform decides
    # for an in-progress upload.
    has_permission=lambda _permission: False,
)


def _create_table():
    boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
def env():
    with mock_aws():
        _create_table()
        import infra.repositories as repo_module

        repo_module._dynamodb = None
        repository = repo_module.AssetRepository(TABLE)
        published: list = []
        with (
            patch.object(create_asset, "_repository", repository),
            patch.object(create_asset, "publish_event", side_effect=published.append),
            patch.object(create_asset, "get_current_context", return_value=CTX),
        ):
            yield SimpleNamespace(repo=repository, published=published)


def _register(**extra) -> dict:
    body = {
        "source": "connector",
        "storageLocation": wire_loc(URI, "conn-1", storageClass="STANDARD"),
        "classification": {"mediaType": "video", "format": "mp4"},
        "connectorId": "conn-1",
        **extra,
    }
    req = RegisterAssetRequest.model_validate(body)
    with patch.object(create_asset, "parse_request_body", return_value=req):
        response = create_asset.register_asset.__wrapped__()  # type: ignore[attr-defined]
    return json.loads(response.body)["data"]


def _part_time() -> dict:
    return _register(uploadId="up-1", uploadStatus="in_progress")


def _state(repo) -> dict:
    location = repo.find_by_location("t1", "s3", URI)
    asset_id = location["PK"].split("#ASSET#", 1)[1]
    rep_id = location["representation_id"]
    component = repo.get_component("t1", asset_id, rep_id, location["component_id"])
    core = repo.find_meta_core("t1", asset_id)
    return {
        "status": location.get("storage_status"),
        "asset_status": core.get("effective_storage_status"),
        "upload_id": location.get("upload_id"),
        "location_hash": location.get("content_hash"),
        "pointer_hash": repo.find_locptr("t1", "s3", URI).get("content_hash"),
        "component_size": component.get("size_bytes"),
        "versions": len(repo.list_representation_versions("t1", asset_id, rep_id)),
    }


def test_first_part_mints_a_receiving_asset_without_starting_pipelines(env):
    minted = _part_time()
    assert minted["decision"] == "new_asset"
    state = _state(env.repo)
    assert state["status"] == "receiving"
    assert state["asset_status"] == "receiving"
    assert state["upload_id"] == "up-1"
    assert state["component_size"] is None
    # Every asset-domain event of the part-time registration opts out of triggers,
    # though the worker holds no pipelines:update — the object does not exist yet.
    assert env.published
    assert all(getattr(e, "suppress_triggers", False) for e in env.published)


def test_the_same_part_announced_again_changes_nothing(env):
    _part_time()
    env.published.clear()
    assert _part_time()["decision"] == "no_op"
    assert _state(env.repo)["status"] == "receiving"
    assert env.published == []


def test_completion_lands_the_bytes_on_the_same_asset(env):
    minted = _part_time()
    env.published.clear()

    done = _register(size=52_428_800, checksum={"algorithm": "CRC64NVME", "value": "h-final"})
    assert done["decision"] == "upload_finalized"
    assert done["assetId"] == minted["assetId"]

    assert _state(env.repo) == {
        "status": "available",
        "asset_status": "available",
        "upload_id": "up-1",
        "location_hash": "h-final",
        "pointer_hash": "h-final",
        "component_size": 52_428_800,
        # The asset's first version, minted with it; the completion adds none.
        "versions": 1,
    }
    rollups = [e for e in env.published if isinstance(e, EffectiveStorageClassChanged)]
    assert len(rollups) == 1
    assert rollups[0].asset_effective_storage_status == "available"
    assert rollups[0].suppress_triggers is False
    # by-checksum dedup now finds the component under its real bytes.
    assert len(env.repo.find_components_by_hash("t1", "CRC64NVME", "h-final")) == 1


def test_a_redelivered_completion_adds_no_version(env):
    _part_time()
    _register(size=100, checksum={"algorithm": "CRC64NVME", "value": "h-final"})
    again = _register(size=100, checksum={"algorithm": "CRC64NVME", "value": "h-final"})
    # Same bytes at the same Location: only the last-seen fields move.
    assert again["decision"] == "touched"
    assert _state(env.repo)["versions"] == 1


def test_a_hashless_completion_finalizes_and_a_later_hash_attaches(env):
    _part_time()
    assert _register(size=100)["decision"] == "upload_finalized"
    assert _state(env.repo)["location_hash"] is None
    # The async CRC64NVME compute re-registers the same bytes with their digest.
    attached = _register(size=100, checksum={"algorithm": "CRC64NVME", "value": "h-late"})
    assert attached["decision"] == "no_op"
    assert attached["hashAttached"] is True
    assert _state(env.repo)["versions"] == 1


def test_a_new_upload_over_an_existing_object_leaves_it_available(env):
    _register(size=100, checksum={"algorithm": "CRC64NVME", "value": "h-old"})
    assert _part_time()["decision"] == "no_op"
    state = _state(env.repo)
    assert state["status"] == "available"
    assert state["location_hash"] == "h-old"
    # When that upload completes with other bytes it is the ordinary new version.
    done = _register(size=200, checksum={"algorithm": "CRC64NVME", "value": "h-new"})
    assert done["decision"] == "new_version"
