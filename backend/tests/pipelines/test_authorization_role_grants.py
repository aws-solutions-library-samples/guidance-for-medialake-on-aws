"""The member's role is a pipeline-grant source (the role baseline).

Since member roles replaced Cognito groups, a member's baseline access is their role's permission set, held as a
ROLE assignment (``TENANT#{t}#ROLE#{role}``), not a USER or TEAM one. Before this
fix ``load_pipeline_grants`` walked only USER and TEAM assignments, so every
role-based member (every admin) held zero pipeline grants and ``GET /pipelines``
returned an empty list. These tests drive the real loader against moto.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.real_authz

from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)

TENANT_ID = "tenant-a"
USER_ID = "user-1"
TABLE = "test-permissions-roles"


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("PERMISSIONS_TABLE_NAME", TABLE)
    monkeypatch.delenv("ENABLE_AVP_AUTHORIZATION", raising=False)
    import infra.authorization as authz

    monkeypatch.setattr(authz, "_dynamodb", None)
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
        t = ddb.Table(TABLE)
        t.put_item(
            Item={
                "PK": f"TENANT#{TENANT_ID}#PS#ps-admin",
                "SK": "METADATA",
                "status": "active",
                "pipeline_grants": [{"actions": ["*"], "pipeline_ids": ["*"]}],
            }
        )
        t.put_item(Item={"PK": f"TENANT#{TENANT_ID}#ROLE#admin", "SK": "PS_ASSIGNMENT#ps-admin"})
        yield t
    monkeypatch.setattr(authz, "_dynamodb", None)


class _Pipeline:
    pipeline_id = "pipe-1"
    tenant_id = TENANT_ID
    tags: list[str] = []
    team_id = None


def test_role_assignment_grants_load(table):
    from infra.authorization import load_pipeline_grants

    grants = load_pipeline_grants(TENANT_ID, USER_ID, [], role="admin")
    assert len(grants) == 1
    assert grants[0].actions == ["*"]


def test_without_role_nothing_loads(table):
    from infra.authorization import load_pipeline_grants

    assert load_pipeline_grants(TENANT_ID, USER_ID, []) == []
    assert load_pipeline_grants(TENANT_ID, USER_ID, [], role="viewer") == []


def test_is_authorized_uses_context_role(table):
    from infra.authorization import is_authorized

    set_request_context(
        RequestContext(tenant_id=TENANT_ID, user_id=USER_ID, teams=[], member_role="admin")
    )
    try:
        assert is_authorized("view", _Pipeline()) is True
    finally:
        clear_request_context()

    set_request_context(RequestContext(tenant_id=TENANT_ID, user_id=USER_ID, teams=[]))
    try:
        assert is_authorized("view", _Pipeline()) is False
    finally:
        clear_request_context()


def test_visibility_filter_includes_role(table):
    from infra.filter_compiler import MATCH_NOTHING, visibility_filter_for_current_user

    with_role = visibility_filter_for_current_user(TENANT_ID, USER_ID, [], "view", role="admin")
    without = visibility_filter_for_current_user(TENANT_ID, USER_ID, [], "view")
    assert with_role is not MATCH_NOTHING and with_role != without
