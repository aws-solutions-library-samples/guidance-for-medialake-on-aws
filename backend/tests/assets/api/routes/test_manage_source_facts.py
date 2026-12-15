"""``PUT /assets/{id}/source-facts`` against a moto-backed repository.

The connector that copied a file reports what the source knows; the Assets service
records it and applies name-follow, trash and restore itself.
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
_ROUTE = "api.routes.manage_source_facts"
BOX = "box-conn"

IDENTITY = {
    "system": "box",
    "connector_id": BOX,
    "file_id": "f-1",
    "version_id": "v-1",
}


def _core(**extra) -> dict:
    return {
        "PK": f"TENANT#{T}#ASSET#a1",
        "SK": "META#CORE",
        "entity_type": "asset_core",
        "asset_id": "a1",
        "tenant_id": T,
        "title": "clip.mp4",
        "status": "active",
        "connector_id": "s3-conn",
        "source_facts": dict(IDENTITY),
        **extra,
    }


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
        r._table.put_item(Item=_core())
        with patch(f"{_ROUTE}._repository", r):
            yield r


def _ctx(connector: str | None = BOX, *, service: bool = True, permitted: bool = True):
    c = MagicMock(
        tenant_id=T,
        user_id="",
        principal_type="service" if service else "user",
        is_service=service,
        correlation_id="c",
        raw_claims={"callerConnectorId": connector} if connector else {},
    )
    c.has_permission.side_effect = lambda p: permitted and p == "assets.source-facts:write"
    return c


@pytest.fixture
def ctx():
    c = _ctx()
    with patch(f"{_ROUTE}.get_current_context", return_value=c):
        yield c


@pytest.fixture
def lifecycle_events():
    with capture_committed(f"{_ROUTE}.publish_committed") as pub:
        yield pub


@pytest.fixture
def announced():
    with patch(f"{_ROUTE}.publish_event") as pub:
        yield pub


def _put(body, lambda_context):
    from api.handler import handler

    resp = handler(
        _event("PUT", "/assets/a1/source-facts", body=body, path_params={"asset_id": "a1"}),
        lambda_context,
    )
    return resp["statusCode"], json.loads(resp["body"])


def _stored(repo) -> dict:
    return repo.find_meta_core(T, "a1")


FACTS = {
    "name": "Interview.mp4",
    "path": "/Projects/Example/Interview.mp4",
    "owner": "owner@example.test",
    "sourceCreatedAt": "2026-01-02T03:04:05Z",
    "sourceModifiedAt": "2026-02-03T04:05:06Z",
    "description": "First cut",
}


def test_records_the_reported_facts_and_announces_the_change(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    status, body = _put(FACTS, lambda_context)
    assert status == 200, body
    facts = body["data"]["sourceFacts"]
    assert facts["path"] == "/Projects/Example/Interview.mp4"
    assert facts["owner"] == "owner@example.test"
    assert facts["modifiedAt"] == "2026-02-03T04:05:06Z"
    assert facts["removedAtSource"] is False
    stored = _stored(repo)["source_facts"]
    assert stored["file_id"] == "f-1" and stored["description"] == "First cut"
    assert stored["connector_id"] == BOX
    # Name is not followed unless asked.
    assert _stored(repo)["title"] == "clip.mp4"
    event = announced.call_args.args[0]
    assert event.updated_fields == ["source_facts"] and event.asset_id == "a1"


def test_a_repeat_changes_nothing_and_announces_nothing(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    _put(FACTS, lambda_context)
    announced.reset_mock()
    status, body = _put(FACTS, lambda_context)
    assert status == 200 and body["data"]["changed"] is False
    announced.assert_not_called()


def test_follow_name_renames_through_the_existing_rename(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    status, body = _put({**FACTS, "followName": True}, lambda_context)
    assert status == 200 and "renamed" in body["data"]["applied"]
    assert _stored(repo)["title"] == "Interview.mp4"
    assert any(c.args[0].updated_fields == ["title"] for c in lifecycle_events.call_args_list)
    # The source renames again: the title follows.
    _put({"name": "Final.mp4", "sourceModifiedAt": "2026-03-01T00:00:00Z"}, lambda_context)
    assert _stored(repo)["title"] == "Final.mp4"


def test_without_follow_name_a_later_rename_at_the_source_leaves_the_title(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    _put({"name": "Renamed.mp4", "followName": False}, lambda_context)
    assert _stored(repo)["title"] == "clip.mp4"
    assert _stored(repo)["source_facts"]["name"] == "Renamed.mp4"


def test_removed_with_keep_only_marks_the_asset(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    status, body = _put({"removedAtSource": True, "onRemoved": "keep"}, lambda_context)
    assert status == 200
    assert body["data"]["sourceFacts"]["removedAtSource"] is True
    assert body["data"]["sourceFacts"]["removedAt"]
    assert _stored(repo)["status"] == "active"


def test_removed_with_trash_moves_the_asset_to_trash_without_a_purge_date(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    status, body = _put({"removedAtSource": True, "onRemoved": "trash"}, lambda_context)
    assert status == 200 and body["data"]["applied"] == ["trashed"]
    core = _stored(repo)
    assert core["status"] == "trashed"
    assert core["lifecycle"]["cause"] == "source_removed"
    assert "purge_at" not in core
    assert any(
        c.args[0].detail_type == "AssetMovedToTrash" for c in lifecycle_events.call_args_list
    )
    # Idempotent: the same report again trashes nothing more.
    status, body = _put({"removedAtSource": True, "onRemoved": "trash"}, lambda_context)
    assert status == 200 and body["data"]["applied"] == [] and body["data"]["changed"] is False


def test_restored_at_source_restores_what_this_route_trashed(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    _put({"removedAtSource": True, "onRemoved": "trash"}, lambda_context)
    status, body = _put({"removedAtSource": False}, lambda_context)
    assert status == 200 and body["data"]["applied"] == ["restored"]
    core = _stored(repo)
    assert core["status"] == "active"
    assert body["data"]["sourceFacts"]["removedAtSource"] is False
    assert "removedAt" not in body["data"]["sourceFacts"]


def test_restored_at_source_leaves_a_persons_trash_alone(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    from domain.services import move_to_trash

    _put({"removedAtSource": True, "onRemoved": "keep"}, lambda_context)
    move_to_trash(repo, T, "a1", "person-1")
    status, body = _put({"removedAtSource": False}, lambda_context)
    assert status == 200 and body["data"]["applied"] == []
    assert _stored(repo)["status"] == "trashed"
    assert _stored(repo)["source_facts"]["removed_at_source"] is False


def test_a_person_trashing_after_the_source_removal_keeps_the_trash_on_restore(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    from domain.services import move_to_trash

    _put({"removedAtSource": True, "onRemoved": "trash"}, lambda_context)
    move_to_trash(repo, T, "a1", "person-1")
    _put({"removedAtSource": False}, lambda_context)
    assert _stored(repo)["status"] == "trashed"


def test_a_report_older_than_the_stored_facts_is_refused(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    _put(FACTS, lambda_context)
    status, body = _put(
        {"name": "Old.mp4", "sourceModifiedAt": "2026-01-01T00:00:00Z"}, lambda_context
    )
    assert status == 409 and body["error"]["code"] == "SOURCE_FACTS_STALE"
    assert _stored(repo)["source_facts"]["name"] == "Interview.mp4"


def test_a_sequence_orders_reports_when_both_sides_have_one(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    _put({"name": "A.mp4", "sequence": 5}, lambda_context)
    status, _ = _put({"name": "B.mp4", "sequence": 4}, lambda_context)
    assert status == 409
    status, _ = _put({"name": "C.mp4", "sequence": 5}, lambda_context)
    assert status == 200 and _stored(repo)["source_facts"]["name"] == "C.mp4"


def test_a_report_for_another_file_is_refused(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    status, body = _put({"fileId": "f-other", "name": "x.mp4"}, lambda_context)
    assert status == 409 and body["error"]["code"] == "SOURCE_FACTS_IDENTITY_MISMATCH"


def test_a_new_source_version_is_recorded(repo, ctx, lifecycle_events, announced, lambda_context):
    status, body = _put({"fileId": "f-1", "versionId": "v-2"}, lambda_context)
    assert status == 200
    assert _stored(repo)["source_facts"]["version_id"] == "v-2"


def test_another_connectors_worker_is_refused_and_nothing_is_written(
    repo, lifecycle_events, announced, lambda_context
):
    with patch(f"{_ROUTE}.get_current_context", return_value=_ctx("s3-conn")):
        status, _ = _put({**FACTS, "removedAtSource": True, "onRemoved": "trash"}, lambda_context)
    assert status == 403
    core = _stored(repo)
    assert core["status"] == "active" and "path" not in core["source_facts"]


def test_a_caller_that_is_not_a_connector_worker_is_refused(
    repo, lifecycle_events, announced, lambda_context
):
    for c in (_ctx(None), _ctx(service=False), _ctx(permitted=False)):
        with patch(f"{_ROUTE}.get_current_context", return_value=c):
            status, _ = _put(FACTS, lambda_context)
        assert status == 403


def test_an_asset_with_no_recorded_source_refuses_every_worker(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    repo._table.put_item(Item=_core(source_facts=None))
    repo._table.update_item(
        Key={"PK": f"TENANT#{T}#ASSET#a1", "SK": "META#CORE"},
        UpdateExpression="REMOVE source_facts",
    )
    status, _ = _put(FACTS, lambda_context)
    assert status == 403


def test_an_unknown_or_purging_asset_is_not_found(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    repo._table.update_item(
        Key={"PK": f"TENANT#{T}#ASSET#a1", "SK": "META#CORE"},
        UpdateExpression="SET #s = :p",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":p": "purging"},
    )
    status, _ = _put(FACTS, lambda_context)
    assert status == 404


def test_an_empty_or_unknown_body_is_a_validation_error(
    repo, ctx, lifecycle_events, announced, lambda_context
):
    assert _put({}, lambda_context)[0] == 400
    assert _put({"nope": 1}, lambda_context)[0] == 400
    assert _put({"onRemoved": "delete"}, lambda_context)[0] == 400


def test_the_asset_read_returns_the_facts(repo, ctx, lifecycle_events, announced, lambda_context):
    from api.handler import handler

    _put(FACTS, lambda_context)
    with (
        patch("api.routes.get_asset._repository", repo),
        patch(
            "api.routes.get_asset.get_current_context",
            return_value=MagicMock(tenant_id=T, user_id="u1", permissions=["assets:*"]),
        ),
    ):
        resp = handler(
            _event(
                "GET",
                "/assets/a1",
                query_params={"fields": "core"},
                path_params={"asset_id": "a1"},
            ),
            lambda_context,
        )
    data = json.loads(resp["body"])["data"]
    assert data["sourceFacts"]["system"] == "box"
    assert data["sourceFacts"]["path"] == "/Projects/Example/Interview.mp4"
