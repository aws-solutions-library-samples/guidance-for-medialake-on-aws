"""Holds: a pipeline may place a hold but never release one; references fit a run link.

* ``POST /assets/{id}/holds/{holdId}/release`` from a service caller is 403
  ``HOLD_RELEASE_HUMAN_ONLY`` and the hold stays. A person releases as before.
* ``reference`` takes up to 512 characters (a UI run link can pass 128).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from tests.assets.api.test_handler import _event
from tests.assets.outbox_helpers import capture_committed

TABLE = "test-assets-table"
T = "tenant-1"
_ROUTE = "api.routes.manage_lifecycle"


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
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
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        r = AssetRepository(TABLE)
        r._table.put_item(
            Item={
                "PK": f"TENANT#{T}#ASSET#a1",
                "SK": "META#CORE",
                "entity_type": "asset_core",
                "asset_id": "a1",
                "tenant_id": T,
                "title": "Clip",
                "status": "active",
            }
        )
        with patch(f"{_ROUTE}._repository", r):
            yield r


@pytest.fixture
def ctx():
    c = MagicMock(tenant_id=T, user_id="u1", principal_type="user", is_service=False)
    c.has_permission.side_effect = lambda _p: True
    with patch(f"{_ROUTE}.get_current_context", return_value=c):
        yield c


@pytest.fixture(autouse=True)
def published():
    with capture_committed(f"{_ROUTE}.publish_committed") as pub:
        yield pub


def _post(path, body, lambda_context):
    from api.handler import handler

    resp = handler(
        _event("POST", f"/assets/a1/{path}", body=body, path_params={"asset_id": "a1"}),
        lambda_context,
    )
    return resp["statusCode"], json.loads(resp["body"])


def _place(lambda_context, reference=None, rev=0):
    body = {"holdId": "h1", "kind": "retention", "reason": "keep", "expectedRev": rev}
    if reference is not None:
        body["reference"] = reference
    return _post("holds", body, lambda_context)


def _as_service(ctx):
    ctx.is_service = True
    ctx.principal_type = "service"
    ctx.user_id = "pipeline-node"


def test_service_can_place_a_hold(repo, ctx, lambda_context):
    _as_service(ctx)
    status, body = _place(lambda_context)
    assert status == 200
    assert [h["holdId"] for h in body["data"]["holds"]] == ["h1"]


def test_service_release_is_403_and_the_hold_stays(repo, ctx, lambda_context):
    _place(lambda_context)
    _as_service(ctx)

    status, body = _post("holds/h1/release", {"expectedRev": 1}, lambda_context)

    assert status == 403
    assert "HOLD_RELEASE_HUMAN_ONLY" in json.dumps(body)
    rows = repo.list_holds(T, "a1")
    assert rows[0].get("released_by") is None
    assert repo.find_meta_core(T, "a1").get("rev") == 1


def test_service_release_is_refused_before_the_body_is_read(repo, ctx, lambda_context):
    _place(lambda_context)
    _as_service(ctx)
    status, body = _post("holds/h1/release", {}, lambda_context)
    assert status == 403
    assert "HOLD_RELEASE_HUMAN_ONLY" in json.dumps(body)


def test_a_person_releases_the_hold(repo, ctx, lambda_context):
    _place(lambda_context)
    status, body = _post("holds/h1/release", {"expectedRev": 1}, lambda_context)
    assert status == 200
    assert body["data"]["holds"] == []
    assert repo.list_holds(T, "a1")[0]["released_by"] == "u1"


def test_a_512_character_reference_is_accepted(repo, ctx, lambda_context):
    ref = "https://ui.example/pipelines/p1/runs/" + "e" * (512 - 37)
    assert len(ref) == 512
    status, _ = _place(lambda_context, reference=ref)
    assert status == 200
    assert repo.list_holds(T, "a1")[0]["reference"] == ref


def test_a_513_character_reference_is_400(repo, ctx, lambda_context):
    status, _ = _place(lambda_context, reference="r" * 513)
    assert status == 400
    assert repo.list_holds(T, "a1") == []
