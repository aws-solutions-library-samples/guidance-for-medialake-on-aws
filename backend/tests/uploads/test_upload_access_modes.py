"""Upload targets are open by default; an admin restricts or closes them.

``GET /uploads/targets`` lists what the caller may upload to, by each target's
mode, so the picker never offers a target the authorizer would refuse:

* open (default, no access row): listed for everyone;
* restricted: listed for the granted users and teams only;
* closed: listed for nobody, managers included (no role bypasses it).

``PUT /uploads/targets/{type}/{id}/access`` sets the mode. Real grants module
over moto; the alias and connector listings are stubbed at the handler.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

TABLE = "test-upload-access-modes"
T = "t-1"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": a, "AttributeType": "S"} for a in ("PK", "SK", "GSI1PK", "GSI1SK")
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "resource-index",
                    "KeySchema": [
                        {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        import importlib

        import grants as grants_mod
        from api import handler as mod

        importlib.reload(grants_mod)
        for name in ("get_upload_access", "get_upload_access_many", "set_upload_access"):
            monkeypatch.setattr(mod, name, getattr(grants_mod, name))
        monkeypatch.setattr(mod, "UPLOAD_ALIASES_TABLE", TABLE)
        yield mod, grants_mod
    os.environ.pop("UPLOAD_ALIASES_TABLE", None)


ALIASES = [
    {"aliasId": "a-open", "displayName": "Open"},
    {"aliasId": "a-restricted", "displayName": "Restricted"},
    {"aliasId": "a-closed", "displayName": "Closed"},
]
CONNECTORS = [{"id": "c-1", "name": "Bucket"}]


def _ctx(user="u-1", teams=(), permissions=("uploads:create", "uploads:list")):
    return SimpleNamespace(
        user_id=user, tenant_id=T, teams=list(teams), permissions=list(permissions)
    )


def _list(mod, ctx):
    with (
        patch.object(mod, "get_current_context", return_value=ctx),
        patch.object(mod, "list_aliases", return_value=ALIASES),
        patch.object(mod, "list_upload_connectors", return_value=CONNECTORS),
    ):
        response = mod.list_upload_targets()
    body = json.loads(response.body)
    return {(t["type"], t["id"]): t for t in body.get("data", body)["targets"]}


def _set(grants_mod, rid, mode, rtype="alias"):
    grants_mod.set_upload_access(
        TABLE, tenant_id=T, resource_type=rtype, resource_id=rid, mode=mode
    )


def _grant(grants_mod, rid, principal_type, principal_id):
    grants_mod.grant_upload(
        TABLE,
        tenant_id=T,
        resource_type="alias",
        resource_id=rid,
        principal_type=principal_type,
        principal_id=principal_id,
    )


class TestListByMode:
    def test_targets_are_open_by_default(self, env):
        mod, _ = env
        assert set(_list(mod, _ctx())) == {
            ("alias", "a-open"),
            ("alias", "a-restricted"),
            ("alias", "a-closed"),
            ("connector", "c-1"),
        }

    def test_restricted_and_closed_are_hidden_from_others(self, env):
        mod, grants_mod = env
        _set(grants_mod, "a-restricted", "restricted")
        _set(grants_mod, "a-closed", "closed")
        _set(grants_mod, "c-1", "closed", rtype="connector")
        assert set(_list(mod, _ctx())) == {("alias", "a-open")}

    def test_restricted_is_listed_for_granted_users_and_teams(self, env):
        mod, grants_mod = env
        _set(grants_mod, "a-restricted", "restricted")
        _grant(grants_mod, "a-restricted", "user", "u-granted")
        _grant(grants_mod, "a-restricted", "team", "team_ops")
        assert ("alias", "a-restricted") in _list(mod, _ctx(user="u-granted"))
        assert ("alias", "a-restricted") in _list(mod, _ctx(teams=["team_ops"]))
        assert ("alias", "a-restricted") not in _list(mod, _ctx(user="u-other"))

    def test_closed_is_closed_even_to_granted_users(self, env):
        mod, grants_mod = env
        _grant(grants_mod, "a-closed", "user", "u-granted")
        _set(grants_mod, "a-closed", "closed")
        assert ("alias", "a-closed") not in _list(mod, _ctx(user="u-granted"))

    def test_managers_get_no_bypass(self, env):
        mod, grants_mod = env
        _set(grants_mod, "a-closed", "closed")
        targets = _list(mod, _ctx(permissions=["uploads.aliases:manage", "*:*"]))
        assert ("alias", "a-closed") not in targets


class TestSetAccess:
    def _put(self, mod, mode, *, target=("alias", "a-open"), alias_exists=True):
        with (
            patch.object(mod, "get_current_context", return_value=_ctx()),
            patch.object(mod, "parse_request_body", return_value=SimpleNamespace(mode=mode)),
            patch.object(
                mod, "get_alias", return_value={"aliasId": target[1]} if alias_exists else None
            ),
        ):
            return mod.set_upload_target_access(*target)

    def test_set_then_read_back(self, env):
        mod, grants_mod = env
        self._put(mod, "closed")
        assert (
            grants_mod.get_upload_access(
                TABLE, tenant_id=T, resource_type="alias", resource_id="a-open"
            )["mode"]
            == "closed"
        )

    def test_unknown_alias_is_404(self, env):
        mod, _ = env
        assert self._put(mod, "closed", alias_exists=False).status_code == 404

    def test_unknown_target_type_is_400(self, env):
        mod, _ = env
        assert self._put(mod, "closed", target=("bucket", "x")).status_code == 400

    def test_the_request_accepts_only_the_three_modes(self):
        from api.models import UploadAccessRequest
        from pydantic import ValidationError

        for mode in ("open", "restricted", "closed"):
            assert UploadAccessRequest(mode=mode).mode == mode
        with pytest.raises(ValidationError):
            UploadAccessRequest(mode="everyone")
