"""POST/DELETE /assets/{id}/share-links — retry keys, pipeline callers and lost writes.

* ``idempotencyKey``: the same key on the same asset returns the first link (200);
  a new link is 201.
* A service caller must send ``expiresInHours`` (400 ``SHARE_LINK_EXPIRY_REQUIRED``).
* ``pipelineId`` is accepted only from a service caller (a user gets 400); it is stored
  on the link and returned.
* Create and revoke write the ``share_links`` list only if the core did not change since
  the read; one conflict is retried, so two concurrent creates keep both links. Any
  other ``ValueError`` is not caught.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from tests.assets.api.test_handler import _event

TABLE = "test-assets-table"
T = "tenant-1"
_ROUTE = "api.routes.manage_share_links"
_PATH = "/assets/a1/share-links"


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
                "updated_at": "2026-12-22T00:00:00Z",
            }
        )
        with patch(f"{_ROUTE}._repository", r):
            yield r


def _ctx(service: bool) -> MagicMock:
    return MagicMock(
        tenant_id=T,
        user_id="pipeline-node" if service else "u1",
        principal_type="service" if service else "user",
        is_service=service,
    )


@pytest.fixture
def service():
    with patch(f"{_ROUTE}.get_current_context", return_value=_ctx(True)) as p:
        yield p


@pytest.fixture
def user():
    with patch(f"{_ROUTE}.get_current_context", return_value=_ctx(False)) as p:
        yield p


def _call(method, body, lambda_context, path=_PATH, link_id=None):
    from api.handler import handler

    params = {"asset_id": "a1"}
    if link_id:
        params["link_id"] = link_id
    resp = handler(_event(method, path, body=body, path_params=params), lambda_context)
    return resp["statusCode"], json.loads(resp["body"])


def _links(repo):
    return repo.find_meta_core(T, "a1").get("share_links", [])


def _code(body):
    return json.dumps(body)


# -- idempotencyKey ---------------------------------------------------------------------


def test_same_key_returns_the_first_link_with_200(repo, service, lambda_context):
    body = {"expiresInHours": 24, "idempotencyKey": "run-1:a1", "pipelineId": "p1"}
    status1, first = _call("POST", body, lambda_context)
    status2, second = _call("POST", body, lambda_context)

    assert status1 == 201
    assert status2 == 200
    assert second["data"]["linkId"] == first["data"]["linkId"]
    assert len(_links(repo)) == 1


def test_a_new_key_makes_a_new_link(repo, service, lambda_context):
    s1, a = _call("POST", {"expiresInHours": 24, "idempotencyKey": "k1"}, lambda_context)
    s2, b = _call("POST", {"expiresInHours": 24, "idempotencyKey": "k2"}, lambda_context)
    assert (s1, s2) == (201, 201)
    assert a["data"]["linkId"] != b["data"]["linkId"]
    assert len(_links(repo)) == 2


def test_no_key_always_makes_a_new_link(repo, user, lambda_context):
    s1, _ = _call("POST", {"expiresInHours": 1}, lambda_context)
    s2, _ = _call("POST", {"expiresInHours": 1}, lambda_context)
    assert (s1, s2) == (201, 201)
    assert len(_links(repo)) == 2


@pytest.mark.parametrize("key", ["", "x" * 129])
def test_key_length_is_bounded(key, repo, service, lambda_context):
    status, _ = _call("POST", {"expiresInHours": 1, "idempotencyKey": key}, lambda_context)
    assert status == 400
    assert _links(repo) == []


def test_key_of_128_chars_is_accepted(repo, service, lambda_context):
    status, _ = _call("POST", {"expiresInHours": 1, "idempotencyKey": "k" * 128}, lambda_context)
    assert status == 201


# -- service callers --------------------------------------------------------------------


def test_service_create_without_expiry_is_400(repo, service, lambda_context):
    status, body = _call("POST", {"pipelineId": "p1"}, lambda_context)
    assert status == 400
    assert "SHARE_LINK_EXPIRY_REQUIRED" in _code(body)
    assert _links(repo) == []


@pytest.mark.parametrize("hours", [-5, 0])
@pytest.mark.parametrize("caller", ["service", "user"])
def test_an_expiry_below_one_hour_is_400(hours, caller, repo, request, lambda_context):
    request.getfixturevalue(caller)
    status, _ = _call("POST", {"expiresInHours": hours}, lambda_context)
    assert status == 400
    assert _links(repo) == []


def test_user_create_without_expiry_still_works(repo, user, lambda_context):
    status, body = _call("POST", {}, lambda_context)
    assert status == 201
    assert body["data"]["expiresAt"] is None


def test_user_sending_pipeline_id_is_400(repo, user, lambda_context):
    status, body = _call("POST", {"expiresInHours": 1, "pipelineId": "p1"}, lambda_context)
    assert status == 400
    assert "PIPELINE_ID_SERVICE_ONLY" in _code(body)
    assert _links(repo) == []


def test_pipeline_id_is_stored_and_returned(repo, service, lambda_context):
    status, body = _call("POST", {"expiresInHours": 2, "pipelineId": "p1"}, lambda_context)
    assert status == 201
    assert body["data"]["pipelineId"] == "p1"
    assert _links(repo)[0]["pipeline_id"] == "p1"

    status, listed = _call("GET", None, lambda_context)
    assert status == 200
    assert listed["data"]["items"][0]["pipelineId"] == "p1"


def test_user_link_has_no_pipeline_id(repo, user, lambda_context):
    _, body = _call("POST", {"expiresInHours": 1}, lambda_context)
    assert body["data"]["pipelineId"] is None


# -- conditional write ------------------------------------------------------------------


def _race_once(repo, other_link_id="other"):
    """Make the next read stale: after the route reads, another create lands first."""
    real_find = repo.find_meta_core
    calls = {"n": 0}

    def find(tenant_id, asset_id):
        core = real_find(tenant_id, asset_id)
        calls["n"] += 1
        if calls["n"] == 1:
            theirs = list(core.get("share_links", []) or [])
            theirs.append({"link_id": other_link_id, "asset_id": "a1", "active": True})
            repo.update_meta_core(
                T, "a1", {"share_links": theirs, "updated_at": "2026-12-22T00:00:01Z"}
            )
        return core

    return find, calls


def test_two_concurrent_creates_keep_both_links(repo, service, lambda_context):
    find, calls = _race_once(repo)
    with patch.object(repo, "find_meta_core", side_effect=find):
        status, body = _call("POST", {"expiresInHours": 1}, lambda_context)

    assert status == 201
    assert calls["n"] == 2  # read, conflict, one re-read
    ids = {link["link_id"] for link in _links(repo)}
    assert ids == {"other", body["data"]["linkId"]}


def test_a_retried_create_still_honours_the_key(repo, service, lambda_context):
    """The racing write was the same key: the retry returns that link, not a second one."""
    real_find = repo.find_meta_core
    calls = {"n": 0}

    def find(tenant_id, asset_id):
        core = real_find(tenant_id, asset_id)
        calls["n"] += 1
        if calls["n"] == 1:
            repo.update_meta_core(
                T,
                "a1",
                {
                    "share_links": [
                        {
                            "link_id": "first",
                            "asset_id": "a1",
                            "subject": {"kind": "asset", "assetId": "a1"},
                            "subject_key": "ASSET#a1",
                            "idempotency_key": "k1",
                            "active": True,
                        }
                    ],
                    "updated_at": "2026-12-22T00:00:01Z",
                },
            )
        return core

    with patch.object(repo, "find_meta_core", side_effect=find):
        status, body = _call("POST", {"expiresInHours": 1, "idempotencyKey": "k1"}, lambda_context)

    assert status == 200
    assert body["data"]["linkId"] == "first"
    assert len(_links(repo)) == 1


def test_a_second_conflict_is_409(repo, service, lambda_context):
    from infra.repositories import WriteConflict

    with patch.object(repo, "update_meta_core", side_effect=WriteConflict("lost")) as upd:
        status, body = _call("POST", {"expiresInHours": 1}, lambda_context)
    assert status == 409
    assert "CONFLICT" in _code(body)
    assert upd.call_count == 2


def test_the_write_names_the_read_updated_at(repo, service, lambda_context):
    with patch.object(repo, "update_meta_core", wraps=repo.update_meta_core) as upd:
        _call("POST", {"expiresInHours": 1}, lambda_context)
    assert upd.call_args.kwargs["expected_updated_at"] == "2026-12-22T00:00:00Z"


def test_other_value_errors_are_not_caught(repo, service, lambda_context):
    """Only the lost-race conflict is retried; a plain ValueError reaches the app's
    shared handler (400), unretried and not dressed up as a 409."""
    with patch.object(repo, "update_meta_core", side_effect=ValueError("bad value")) as upd:
        status, body = _call("POST", {"expiresInHours": 1}, lambda_context)
    assert status == 400
    assert "CONFLICT" not in _code(body)
    assert upd.call_count == 1


def test_concurrent_revoke_keeps_the_other_create(repo, service, lambda_context):
    _, made = _call("POST", {"expiresInHours": 1}, lambda_context)
    link_id = made["data"]["linkId"]

    find, calls = _race_once(repo)
    with patch.object(repo, "find_meta_core", side_effect=find):
        status, _ = _call(
            "DELETE", None, lambda_context, path=f"{_PATH}/{link_id}", link_id=link_id
        )

    assert status == 200
    assert calls["n"] == 2
    by_id = {link["link_id"]: link for link in _links(repo)}
    assert by_id[link_id]["active"] is False
    assert by_id["other"]["active"] is True


def test_revoke_second_conflict_is_409(repo, service, lambda_context):
    from infra.repositories import WriteConflict

    _, made = _call("POST", {"expiresInHours": 1}, lambda_context)
    link_id = made["data"]["linkId"]
    with patch.object(repo, "update_meta_core", side_effect=WriteConflict("lost")) as upd:
        status, _ = _call(
            "DELETE", None, lambda_context, path=f"{_PATH}/{link_id}", link_id=link_id
        )
    assert status == 409
    assert upd.call_count == 2
