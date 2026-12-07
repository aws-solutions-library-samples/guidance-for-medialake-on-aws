"""Lifecycle command routes against a moto-backed repository (end to end).

Pins the fixes for ML-AST-004 (a restore left the purge TTL armed) and ML-AST-005 (a
hold placed on a trashed asset left the TTL armed), plus revision conflicts, state
refusals and hold visibility.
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
    c = MagicMock(tenant_id=T, user_id="u1", principal_type="user", correlation_id="c")
    c.has_permission.side_effect = lambda p: p != "assets:hold"
    with patch(f"{_ROUTE}.get_current_context", return_value=c):
        yield c


@pytest.fixture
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


def _core(repo):
    return repo.find_meta_core(T, "a1")


def test_trash_then_restore_clears_the_purge_ttl(repo, ctx, published, lambda_context):
    """ML-AST-004: restore used to leave purge_at armed, so the TTL deleted a live asset."""
    status, body = _post("trash", {"expectedRev": 0, "reason": "dup"}, lambda_context)
    assert status == 200 and body["data"]["lifecycle"]["state"] == "trashed"
    assert _core(repo)["purge_at"]

    status, body = _post("restore", {"expectedRev": 1}, lambda_context)
    assert status == 200
    core = _core(repo)
    assert core["status"] == "active"
    assert "purge_at" not in core
    assert body["data"]["rev"] == 2


def test_a_hold_on_a_trashed_asset_disarms_purge(repo, ctx, published, lambda_context):
    """ML-AST-005: the legal hold flag used to leave purge_at armed."""
    _post("trash", {"expectedRev": 0}, lambda_context)
    status, body = _post(
        "holds",
        {"holdId": "case-42", "kind": "legal", "reason": "litigation", "expectedRev": 1},
        lambda_context,
    )
    assert status == 200
    assert body["data"]["purgeEligible"] is False
    assert "purge_at" not in _core(repo)
    # A caller without assets:hold sees the hold but not why.
    assert body["data"]["holds"] == [
        {"holdId": "case-42", "kind": "legal", "placedAt": body["data"]["holds"][0]["placedAt"]}
    ]


def test_releasing_the_last_hold_rearms_purge(repo, ctx, published, lambda_context):
    _post("trash", {"expectedRev": 0}, lambda_context)
    _post(
        "holds",
        {"holdId": "h1", "kind": "legal", "reason": "r", "expectedRev": 1},
        lambda_context,
    )
    status, body = _post("holds/h1/release", {"expectedRev": 2}, lambda_context)
    assert status == 200
    assert body["data"]["purgeEligible"] is True
    assert _core(repo)["purge_at"]
    assert repo.list_holds(T, "a1")[0]["released_by"] == "u1"


def test_hold_reasons_are_visible_with_assets_hold(repo, ctx, published, lambda_context):
    ctx.has_permission.side_effect = lambda _p: True
    _post(
        "holds",
        {
            "holdId": "h1",
            "kind": "legal",
            "reason": "litigation",
            "reference": "C-1",
            "expectedRev": 0,
        },
        lambda_context,
    )
    from api.handler import handler

    resp = handler(
        _event("GET", "/assets/a1/holds", path_params={"asset_id": "a1"}), lambda_context
    )
    data = json.loads(resp["body"])["data"]
    assert data["holds"][0]["reason"] == "litigation"
    assert data["history"][0]["reference"] == "C-1"


def test_a_stale_rev_is_409_and_writes_nothing(repo, ctx, published, lambda_context):
    _post("archive", {"expectedRev": 0}, lambda_context)
    status, body = _post("trash", {"expectedRev": 0}, lambda_context)
    assert status == 409
    assert body["error"]["code"] == "REVISION_CONFLICT"
    assert _core(repo)["status"] == "archived"


def test_expected_rev_is_required(repo, ctx, published, lambda_context):
    status, _ = _post("archive", {}, lambda_context)
    assert status in (400, 422)


def test_an_invalid_transition_is_409_invalid_state(repo, ctx, published, lambda_context):
    _post("trash", {"expectedRev": 0}, lambda_context)
    status, body = _post("archive", {"expectedRev": 1}, lambda_context)
    assert status == 409
    assert body["error"]["code"] == "INVALID_STATE"
    assert body["error"]["details"]["state"] == "trashed"


def test_repeating_a_command_is_an_idempotent_noop(repo, ctx, published, lambda_context):
    _post("archive", {"expectedRev": 0}, lambda_context)
    published.reset_mock()
    status, body = _post("archive", {"expectedRev": 1}, lambda_context)
    assert status == 200 and body["data"]["changed"] is False
    assert body["data"]["rev"] == 1
    published.assert_not_called()


def test_archive_unarchive_round_trip_emits_status_events(repo, ctx, published, lambda_context):
    _post("archive", {"expectedRev": 0}, lambda_context)
    _post("unarchive", {"expectedRev": 1}, lambda_context)
    events = [c.args[0] for c in published.call_args_list]
    assert [(e.detail_type, e.before, e.after, e.rev) for e in events] == [
        ("AssetStatusChanged", "active", "archived", 1),
        ("AssetStatusChanged", "archived", "active", 2),
    ]


def test_restore_returns_an_archived_asset_to_archived(repo, ctx, published, lambda_context):
    _post("archive", {"expectedRev": 0}, lambda_context)
    _post("trash", {"expectedRev": 1}, lambda_context)
    _status, body = _post("restore", {"expectedRev": 2}, lambda_context)
    assert body["data"]["lifecycle"]["state"] == "archived"


def test_an_unknown_asset_is_404(repo, ctx, published, lambda_context):
    from api.handler import handler

    resp = handler(
        _event(
            "POST", "/assets/nope/trash", body={"expectedRev": 0}, path_params={"asset_id": "nope"}
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 404


def test_hold_ids_are_validated(repo, ctx, published, lambda_context):
    status, _ = _post(
        "holds",
        {"holdId": "bad id!", "kind": "legal", "reason": "r", "expectedRev": 0},
        lambda_context,
    )
    assert status in (400, 422)
    status, _ = _post(
        "holds",
        {"holdId": "h1", "kind": "whim", "reason": "r", "expectedRev": 0},
        lambda_context,
    )
    assert status in (400, 422)
