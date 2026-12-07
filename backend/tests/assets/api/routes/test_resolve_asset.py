import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from domain.register_request import RegisterAssetRequest
from domain.registration_service import register_new_asset
from domain.representation_request import RegisterRepresentationRequest
from domain.representation_service import register_representation
from infra.repositories import AssetRepository
from moto import mock_aws

from tests.assets.location_helpers import resolve_synthetic, wire_loc

_TABLE = "test-assets-table"

# TODO(auth): add a 403 RESOLVE_DENIED route test once authorize_resolution
# (currently a permissive v1 seam) enforces real per-representation Cedar policy.


def _event(asset_id, body):
    return {
        "httpMethod": "POST",
        "path": f"/assets/{asset_id}/resolve",
        "resource": "/assets/{asset_id}/resolve",
        "pathParameters": {"asset_id": asset_id},
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


@patch("api.routes.resolve_asset._repository")
@patch("api.routes.resolve_asset.get_current_context")
@patch("api.routes.resolve_asset.resolve")
def test_resolve_200(mock_resolve, mock_ctx, mock_repo, lambda_context):
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True
    )
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_resolve.return_value = {
        "decision": "resolved",
        "representation_id": "rep-1",
        "purpose": "proxy/viewing",
        "purpose_requested": ["proxy/viewing"],
        "structure": "single_file",
        "primary_component_id": "comp-1",
        "component_count": 1,
        "components": [
            {
                "component_id": "comp-1",
                "role": "primary",
                "availability": "immediate",
                "location": {"signed_url": "https://signed/x", "uri": "s3://b/k"},
            }
        ],
        "availability": "immediate",
    }

    resp = h.handler(_event("a1", {"accepts": ["proxy/viewing"]}), lambda_context)
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["representationId"] == "rep-1"
    assert data["purpose"] == "proxy/viewing"
    # A LIST even for a single file, so no consumer branches on structure to read it.
    assert data["primaryComponentId"] == "comp-1"
    assert [c["component_id"] for c in data["components"]] == ["comp-1"]
    assert data["components"][0]["location"]["signed_url"] == "https://signed/x"


@patch("api.routes.resolve_asset._repository")
@patch("api.routes.resolve_asset.get_current_context")
@patch("api.routes.resolve_asset.resolve")
def test_resolve_404_no_match(mock_resolve, mock_ctx, mock_repo, lambda_context):
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True
    )
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_resolve.return_value = {"decision": "no_match", "reason": "absent"}

    resp = h.handler(_event("a1", {"accepts": ["still/thumbnail"]}), lambda_context)
    assert resp["statusCode"] == 404
    body = json.loads(resp["body"])
    assert body["data"] is None
    assert body["error"]["code"] == "REPRESENTATION_UNAVAILABLE"
    assert body["error"]["reason"] == "absent"


@patch("api.routes.resolve_asset._repository")
@patch("api.routes.resolve_asset.get_current_context")
@patch("api.routes.resolve_asset.resolve")
def test_resolve_409_archived_tells_the_caller_to_retrieve(
    mock_resolve, mock_ctx, mock_repo, lambda_context
):
    """Offline essence answers 409 ``ASSET_RESOLVE_ARCHIVED`` naming the fix in the
    glossary's words (openwiki/GLOSSARY.md): bringing offline bytes back is a
    *retrieval*, and the response names the route that does it. "Restore" means version
    restore or restore from trash, so the old wording sent callers to the wrong action."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True
    )
    mock_repo.find_meta_core.return_value = {"asset_id": "a1"}
    mock_resolve.return_value = {
        "decision": "archived",
        "representation_id": "rep-1",
        "archived_component_ids": ["comp-1"],
    }

    resp = h.handler(_event("a1", {"accepts": ["source/original"]}), lambda_context)

    assert resp["statusCode"] == 409
    error = json.loads(resp["body"])["error"]
    assert error["code"] == "ASSET_RESOLVE_ARCHIVED"
    assert error["representationId"] == "rep-1"
    assert error["archivedComponentIds"] == ["comp-1"]
    assert "retrieved" in error["message"] and "restored" not in error["message"]
    assert error["retrievePath"] == "assets/a1/representations/rep-1/retrieve"


@patch("api.routes.resolve_asset._repository")
@patch("api.routes.resolve_asset.get_current_context")
def test_resolve_404_when_asset_missing(mock_ctx, mock_repo, lambda_context):
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True
    )
    mock_repo.find_meta_core.return_value = None

    resp = h.handler(_event("missing", {"accepts": ["master/preservation"]}), lambda_context)
    assert resp["statusCode"] == 404


# ---------------------------------------------------------------------------
# Moto-backed integration test
# ---------------------------------------------------------------------------


@pytest.fixture
def _real_table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=_TABLE,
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
        yield ddb.Table(_TABLE)


def _ctx():
    return MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True)


def test_resolve_integration_master_and_proxy(_real_table):
    """End-to-end: register master (source) + proxy → resolve both + confirm no-match."""
    # _real_table fixture creates the moto-backed table within an active mock_aws() context.
    import infra.repositories as _repo_mod

    _repo_mod._dynamodb = None

    repo = AssetRepository(_TABLE)

    # 1. Register the ingested original (untagged → purpose = "source/original")
    master_req = RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/master.mxf"),
            "classification": {
                "mediaType": "video",
                "format": "mxf",
                "grouping": "standalone",
            },
            "checksum": {"algorithm": "CRC64NVME", "value": "h1"},
            "connectorId": "conn-1",
            "title": "Master Clip",
        }
    )
    resolve_synthetic(master_req.storage_location, "t1")
    ids = register_new_asset(repo, tenant_id="t1", req=master_req, user_id="u1")
    asset_id = ids["asset_id"]

    # 2. Register proxy representation (purpose = "proxy/viewing")
    proxy_req = RegisterRepresentationRequest.model_validate(
        {
            "purposes": ["proxy/viewing"],
            "structure": "single_file",
            "components": [
                {
                    "kind": "video",
                    "format": "mp4",
                    "locations": [wire_loc("s3://b/proxy.mp4")],
                }
            ],
        }
    )
    for comp in proxy_req.components:
        for location in comp.locations:
            resolve_synthetic(location, "t1")
    register_representation(repo, tenant_id="t1", asset_id=asset_id, req=proxy_req, user_id="u1")

    import api.handler as h
    import api.routes.resolve_asset as mod

    # Patch the route's repository to the moto-backed one
    original_repo = mod._repository
    mod._repository = repo
    try:
        with patch("api.routes.resolve_asset.get_current_context", _ctx):
            with patch(
                "domain.resolve_service.generate_presigned_url",
                lambda bucket, key, expires_in=3600: f"https://signed/{key}",
            ):

                def _signed(data):
                    return data["components"][0]["location"]["signed_url"]

                # 3. Resolve proxy/viewing → 200, signed URL ends with proxy.mp4
                resp = h.handler(_event(asset_id, {"accepts": ["proxy/viewing"]}), MagicMock())
                assert resp["statusCode"] == 200, f"proxy resolve failed: {resp['body']}"
                data = json.loads(resp["body"])["data"]
                assert data["representationId"]
                assert _signed(data).endswith("proxy.mp4"), (
                    f"expected proxy.mp4 in URL, got: {_signed(data)}"
                )

                # 4. Resolve source/original → 200, signed URL ends with master.mxf
                resp = h.handler(_event(asset_id, {"accepts": ["source/original"]}), MagicMock())
                assert resp["statusCode"] == 200, f"source resolve failed: {resp['body']}"
                data = json.loads(resp["body"])["data"]
                assert _signed(data).endswith("master.mxf"), (
                    f"expected master.mxf in URL, got: {_signed(data)}"
                )

                # 5. A proxy request must NOT be satisfied by the source bytes. This
                #    needs no guard code any more: the types differ, so it cannot match.
                resp = h.handler(_event(asset_id, {"accepts": ["proxy/editing"]}), MagicMock())
                assert resp["statusCode"] == 404
                body = json.loads(resp["body"])
                assert body["error"]["code"] == "REPRESENTATION_UNAVAILABLE"
                assert body["error"]["reason"] == "absent"

                # 6. A purpose outside the registry is the CALLER's error, not a
                #    missing representation — 400, so a typo does not send someone
                #    looking at their asset.
                resp = h.handler(_event(asset_id, {"accepts": ["viewing_proxy"]}), MagicMock())
                assert resp["statusCode"] == 400, resp["body"]
    finally:
        mod._repository = original_repo
