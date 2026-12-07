"""Scope-owner grants-resolution seam (escape hatch).

Pins: a non-empty injected field is trusted verbatim (no store read); an empty
field (budget-truncated OR genuinely no grants) triggers the direct
permissions-store fallback read.
"""

from __future__ import annotations

from shared_utilities.metadata_grants import MetadataGrant
from shared_utilities.metadata_grants_resolution import resolve_effective_grants
from shared_utilities.request_context import RequestContext


class _FakeReader:
    def __init__(self, grants):
        self._grants = grants
        self.calls = 0

    def read(self, tenant_id, principal_id, teams, role=None):
        self.calls += 1
        return list(self._grants)


def test_injected_field_trusted_no_fallback_read():
    ctx = RequestContext(
        tenant_id="t1",
        user_id="u1",
        metadata_grants_json='[{"actions":["write"],"namespaces":["dc"]}]',
    )
    reader = _FakeReader([])
    grants = resolve_effective_grants(ctx, fallback_reader=reader)
    assert reader.calls == 0  # authorizer field trusted verbatim
    assert len(grants) == 1
    assert grants[0].actions == ["write"]
    assert grants[0].namespaces == ["dc"]


def test_empty_field_triggers_fallback_read():
    ctx = RequestContext(tenant_id="t1", user_id="u1", metadata_grants_json="")
    reader = _FakeReader([MetadataGrant(actions=["write"], namespaces=["*"])])
    grants = resolve_effective_grants(ctx, fallback_reader=reader)
    assert reader.calls == 1  # budget-truncation escape hatch
    assert len(grants) == 1


def test_fallback_no_grants_stays_denied():
    ctx = RequestContext(tenant_id="t1", user_id="u1", metadata_grants_json="")
    reader = _FakeReader([])  # genuinely grant-less principal
    grants = resolve_effective_grants(ctx, fallback_reader=reader)
    assert reader.calls == 1
    assert grants == []  # deny-by-default preserved


def test_whitespace_only_field_treated_as_empty():
    ctx = RequestContext(tenant_id="t1", user_id="u1", metadata_grants_json="   ")
    reader = _FakeReader([MetadataGrant(actions=["promote"], namespaces=["dc"])])
    grants = resolve_effective_grants(ctx, fallback_reader=reader)
    assert reader.calls == 1
    assert grants[0].actions == ["promote"]


def test_fallback_reader_receives_member_role():
    """The truncation fallback reads the role's set too (ROLE assignment)."""
    seen = {}

    class _Reader:
        def read(self, tenant_id, principal_id, teams, role=None):
            seen["role"] = role
            return []

    from shared_utilities.metadata_grants_resolution import resolve_effective_grants
    from shared_utilities.request_context import RequestContext

    ctx = RequestContext(tenant_id="t-1", user_id="u-1", member_role="editor")
    resolve_effective_grants(ctx, fallback_reader=_Reader())
    assert seen["role"] == "editor"


def test_permissions_table_reader_reads_role_assignment():
    """The real fallback reader adds the role's set (moto)."""
    import boto3
    from moto import mock_aws
    from shared_utilities.metadata_grants_resolution import PermissionsTableGrantsReader

    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="perms",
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
        table.put_item(
            Item={
                "PK": "TENANT#t-1#PS#ps-ed",
                "SK": "METADATA",
                "status": "active",
                "metadata_grants": [{"actions": ["write"], "namespaces": ["*"]}],
            }
        )
        table.put_item(Item={"PK": "TENANT#t-1#ROLE#editor", "SK": "PS_ASSIGNMENT#ps-ed"})

        reader = PermissionsTableGrantsReader("perms", table=table)
        assert reader.read("t-1", "u-1", []) == []
        grants = reader.read("t-1", "u-1", [], role="editor")
        assert [g.actions for g in grants] == [["write"]]
