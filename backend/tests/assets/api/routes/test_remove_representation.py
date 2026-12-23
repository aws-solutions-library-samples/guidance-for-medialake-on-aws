"""``POST /assets/{id}/representations/{repId}/remove`` end to end on a moto table.

A good removal deletes the rows, bumps ``rev`` and publishes one ``RepresentationRemoved``
that names the managed files. The route deletes no file: the trash purge worker does, from
the event (``tests/assets/workers/test_trash_purge_removed_representation.py``). Every refusal changes nothing: rows, ``rev``, files and events
stay as they were.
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
BUCKET = "derived-bucket"
_ROUTE = "api.routes.remove_representation"

_MANAGED = "managed:derived"
_CONNECTOR_ROOT = "conn-1"


def _put_rep(repo, asset_id, rep_id, purposes, locations):
    """A representation with one component, one location per ``(root_id, key)`` and a
    version row snapshotting them."""
    repo.put_representation(
        T,
        asset_id,
        {"representation_id": rep_id, "purposes": purposes, "structure": "single_file"},
    )
    snapshot = []
    for n, (root_id, key) in enumerate(locations):
        comp_id = f"c{n}"
        repo.put_component(T, asset_id, rep_id, {"component_id": comp_id, "kind": "video"})
        loc = {
            "location_id": f"l{n}",
            "component_id": comp_id,
            "root_id": root_id,
            "key": key,
            "uri": f"s3://{BUCKET if root_id == _MANAGED else 'cust'}/{key}",
            "origin": "managed" if root_id == _MANAGED else "connector",
        }
        repo.put_location(T, asset_id, rep_id, comp_id, loc)
        snapshot.append({k: loc[k] for k in ("component_id", "root_id", "key", "uri", "origin")})
    repo.put_representation_version(
        T,
        asset_id,
        rep_id,
        {"version_id": f"{rep_id}-v1", "order_key": "2026-01-01", "component_locations": snapshot},
    )


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("DERIVED_BUCKET_NAME", BUCKET)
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
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        from infra.repositories import AssetRepository

        r = AssetRepository(TABLE)
        for asset_id in ("a1", "a2"):
            r._table.put_item(
                Item={
                    "PK": f"TENANT#{T}#ASSET#{asset_id}",
                    "SK": "META#CORE",
                    "entity_type": "asset_core",
                    "asset_id": asset_id,
                    "tenant_id": T,
                    "title": "Clip",
                    "status": "active",
                    "rev": 4,
                }
            )
        asset_prefix = f"tenant/{T}/assets/a1/"
        _put_rep(r, "a1", "rep-src", ["source/original"], [(_CONNECTOR_ROOT, "in/clip.mxf")])
        _put_rep(r, "a1", "rep-mezz", ["master/mezzanine"], [(_MANAGED, asset_prefix + "mezz.mov")])
        _put_rep(
            r,
            "a1",
            "rep-proxy",
            ["proxy/editing"],
            [(_MANAGED, asset_prefix + "proxy.mp4"), (_MANAGED, asset_prefix + "proxy.m4a")],
        )
        # Its second file sits in a customer's bucket.
        _put_rep(
            r,
            "a1",
            "rep-mixed",
            ["proxy/viewing"],
            [(_MANAGED, asset_prefix + "mixed.mp4"), (_CONNECTOR_ROOT, "out/mixed.mp4")],
        )
        _put_rep(r, "a2", "rep-other", ["proxy/web"], [(_MANAGED, f"tenant/{T}/assets/a2/w.mp4")])
        with patch(f"{_ROUTE}._repository", r):
            yield r


@pytest.fixture
def ctx():
    c = MagicMock(tenant_id=T, user_id="u1", principal_type="user", correlation_id="c")
    with patch(f"{_ROUTE}.get_current_context", return_value=c):
        yield c


@pytest.fixture
def published():
    with capture_committed(f"{_ROUTE}.publish_committed") as pub:
        yield pub


@pytest.fixture
def s3():
    """Any S3 client the route might make. It must make none: deleting is the worker's job."""
    client = MagicMock()
    with patch("boto3.client", return_value=client):
        yield client


def _remove(rep_id, body, lambda_context, asset_id="a1"):
    from api.handler import handler

    resp = handler(
        _event(
            "POST",
            f"/assets/{asset_id}/representations/{rep_id}/remove",
            body=body,
            path_params={"asset_id": asset_id, "rep_id": rep_id},
        ),
        lambda_context,
    )
    return resp["statusCode"], json.loads(resp["body"])


def _rows(repo, asset_id, rep_id):
    return (
        repo.get_representation(T, asset_id, rep_id),
        repo.get_representation_subtree(T, asset_id, rep_id),
        repo.list_representation_versions(T, asset_id, rep_id),
    )


def _untouched(repo, s3, published, rep_id="rep-proxy", asset_id="a1", rev=4):
    meta, subtree, versions = _rows(repo, asset_id, rep_id)
    assert meta is not None and subtree and versions
    assert repo.find_meta_core(T, asset_id)["rev"] == rev
    s3.delete_object.assert_not_called()
    published.assert_not_called()


def test_a_good_removal_deletes_the_rows_and_files_bumps_rev_and_publishes_once(
    repo, ctx, published, s3, lambda_context
):
    status, body = _remove("rep-proxy", {"expectedRev": 4, "reason": "superseded"}, lambda_context)

    assert status == 200
    assert body["data"] == {"assetId": "a1", "representationId": "rep-proxy", "rev": 5}
    assert _rows(repo, "a1", "rep-proxy") == (None, [], [])
    assert repo.find_meta_core(T, "a1")["rev"] == 5
    s3.delete_object.assert_not_called()
    s3.delete_objects.assert_not_called()
    published.assert_called_once()
    event = published.call_args.args[0]
    # The delete is handed over: the commit wrote a removal record for rev 5 with the files.
    assert repo.get_representation_removal(T, "a1", "rep-proxy", 5)["managed_files"] == [
        f"s3://{BUCKET}/tenant/{T}/assets/a1/proxy.m4a",
        f"s3://{BUCKET}/tenant/{T}/assets/a1/proxy.mp4",
    ]
    assert (event.detail_type, event.asset_id, event.representation_id) == (
        "RepresentationRemoved",
        "a1",
        "rep-proxy",
    )
    assert (event.purposes, event.removed_by, event.reason, event.rev) == (
        ["proxy/editing"],
        "u1",
        "superseded",
        5,
    )
    # The asset's other representations are untouched.
    assert repo.get_representation(T, "a1", "rep-mezz") is not None
    assert repo.get_representation(T, "a1", "rep-src") is not None


def test_a_mezzanine_can_be_removed(repo, ctx, published, s3, lambda_context):
    status, body = _remove("rep-mezz", {"expectedRev": 4}, lambda_context)

    assert status == 200 and body["data"]["rev"] == 5
    assert repo.get_representation(T, "a1", "rep-mezz") is None
    s3.delete_object.assert_not_called()
    published.assert_called_once()
    assert repo.get_representation_removal(T, "a1", "rep-mezz", 5)["managed_files"] == [
        f"s3://{BUCKET}/tenant/{T}/assets/a1/mezz.mov"
    ]


def test_source_original_is_refused(repo, ctx, published, s3, lambda_context):
    status, body = _remove("rep-src", {"expectedRev": 4}, lambda_context)

    assert status == 409
    assert body["error"]["code"] == "REPRESENTATION_NOT_REMOVABLE"
    assert body["error"]["details"]["reason"] == "source_original"
    _untouched(repo, s3, published, rep_id="rep-src")


def test_a_representation_in_connector_storage_is_refused(repo, ctx, published, s3, lambda_context):
    status, body = _remove("rep-mixed", {"expectedRev": 4}, lambda_context)

    assert status == 409
    assert body["error"]["code"] == "REPRESENTATION_NOT_REMOVABLE"
    assert body["error"]["details"]["reason"] == "connector_storage"
    # Its managed file is not deleted either: nothing changed.
    _untouched(repo, s3, published, rep_id="rep-mixed")


@pytest.mark.parametrize("state", ["trashed", "purging", "archived"])
def test_an_asset_that_is_not_active_is_refused(repo, ctx, published, s3, lambda_context, state):
    repo._table.update_item(
        Key={"PK": f"TENANT#{T}#ASSET#a1", "SK": "META#CORE"},
        UpdateExpression="SET #s = :s",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":s": state},
    )
    status, body = _remove("rep-proxy", {"expectedRev": 4}, lambda_context)

    assert status == 409
    assert body["error"]["code"] == "REPRESENTATION_NOT_REMOVABLE"
    assert body["error"]["details"]["reason"] == "asset_state"
    assert body["error"]["details"]["state"] == state
    _untouched(repo, s3, published)


def test_an_asset_under_a_hold_is_refused(repo, ctx, published, s3, lambda_context):
    repo._table.update_item(
        Key={"PK": f"TENANT#{T}#ASSET#a1", "SK": "META#CORE"},
        UpdateExpression="SET holds = :h",
        ExpressionAttributeValues={":h": {"case-42": {"kind": "legal", "placed_at": "t"}}},
    )
    status, body = _remove("rep-proxy", {"expectedRev": 4}, lambda_context)

    assert status == 409
    assert body["error"]["code"] == "INVALID_STATE"
    assert body["error"]["details"]["state"] == "held"
    _untouched(repo, s3, published)


def test_a_stale_rev_is_a_revision_conflict(repo, ctx, published, s3, lambda_context):
    status, body = _remove("rep-proxy", {"expectedRev": 3}, lambda_context)

    assert status == 409
    assert body["error"]["code"] == "REVISION_CONFLICT"
    _untouched(repo, s3, published)


def test_a_missing_rev_is_a_bad_request(repo, ctx, published, s3, lambda_context):
    status, _ = _remove("rep-proxy", {"reason": "no rev"}, lambda_context)

    assert status == 400
    _untouched(repo, s3, published)


def test_an_unknown_representation_is_not_found(repo, ctx, published, s3, lambda_context):
    status, _ = _remove("rep-nope", {"expectedRev": 4}, lambda_context)

    assert status == 404
    assert repo.find_meta_core(T, "a1")["rev"] == 4
    published.assert_not_called()


def test_another_assets_representation_id_is_not_found(repo, ctx, published, s3, lambda_context):
    status, _ = _remove("rep-other", {"expectedRev": 4}, lambda_context)

    assert status == 404
    assert repo.get_representation(T, "a2", "rep-other") is not None
    assert repo.find_meta_core(T, "a1")["rev"] == 4
    assert repo.find_meta_core(T, "a2")["rev"] == 4
    s3.delete_object.assert_not_called()
    published.assert_not_called()


def test_a_second_removal_of_the_same_id_is_not_found(repo, ctx, published, s3, lambda_context):
    assert _remove("rep-proxy", {"expectedRev": 4}, lambda_context)[0] == 200
    published.reset_mock()
    s3.delete_object.reset_mock()

    # The caller's old rev is now stale; one that read the new rev finds nothing to remove.
    assert _remove("rep-proxy", {"expectedRev": 4}, lambda_context)[0] == 409
    status, _ = _remove("rep-proxy", {"expectedRev": 5}, lambda_context)

    assert status == 404
    assert repo.find_meta_core(T, "a1")["rev"] == 5
    s3.delete_object.assert_not_called()
    published.assert_not_called()


def test_a_removal_that_loses_the_race_for_meta_is_not_found(
    repo, ctx, published, s3, lambda_context
):
    """The other removal deleted META between this one's read and its transaction."""
    real = repo.apply_lifecycle

    def _lose(*args, **kwargs):
        repo._table.delete_item(Key={"PK": f"TENANT#{T}#ASSET#a1", "SK": "REP#rep-proxy#META"})
        return real(*args, **kwargs)

    with patch.object(repo, "apply_lifecycle", side_effect=_lose):
        status, _ = _remove("rep-proxy", {"expectedRev": 4}, lambda_context)

    assert status == 404
    assert repo.find_meta_core(T, "a1")["rev"] == 4
    published.assert_not_called()


def test_only_a_holder_of_the_capability_may_remove():
    """The route is gated on ``assets.representations:remove``. Admin holds it through
    ``*:*``; no other system set does, and ``assets:update`` / ``assets:delete`` do not
    imply it."""
    from shared_utilities.permissions import permission_granted
    from shared_utilities.system_permission_sets import build_system_permission_sets

    # The authorizer's route table maps the route to this (test_route_permissions.py).
    required = "assets.representations:remove"
    sets = build_system_permission_sets(is_default=False)
    held = {
        set_id: permission_granted(
            [scope for scope, on in definition["permissions"].items() if on], required
        )
        for set_id, definition in sets.items()
    }
    assert held["tenant-administrators"] is True
    assert held["system-editor"] is False
    assert held["system-viewer"] is False
    assert permission_granted(["assets:update", "assets:delete", "assets:tier"], required) is False


@pytest.mark.parametrize(
    "conflicts", [1, 2], ids=["one-conflict", "a-second-conflict-on-the-retry"]
)
def test_a_retry_after_a_conflict_still_names_every_file(
    repo, ctx, published, s3, lambda_context, conflicts
):
    """The child rows go before the rev check; the file list must survive a conflict."""
    from domain.lifecycle import RevisionConflict

    real = repo.apply_lifecycle
    calls = {"n": 0}

    def _conflict_then_commit(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= conflicts:
            raise RevisionConflict("a1", kwargs.get("expected_rev", 4))
        return real(*args, **kwargs)

    with patch.object(repo, "apply_lifecycle", side_effect=_conflict_then_commit):
        for _ in range(conflicts):
            assert _remove("rep-proxy", {"expectedRev": 4}, lambda_context)[0] == 409
            published.assert_not_called()
        status, _ = _remove("rep-proxy", {"expectedRev": 4}, lambda_context)

    assert status == 200
    assert repo.get_representation(T, "a1", "rep-proxy") is None
    assert repo.get_representation_removal(T, "a1", "rep-proxy", 5)["managed_files"] == [
        f"s3://{BUCKET}/tenant/{T}/assets/a1/proxy.m4a",
        f"s3://{BUCKET}/tenant/{T}/assets/a1/proxy.mp4",
    ]
