"""Tests for the aliases + reverse-indexed upload-grants repositories (moto-backed).

Pins the two load-bearing properties:
- LIST visibility (what a caller may upload to) unions user + team grants.
- WRITE allow-list (resolve_allowed_principals) reads the SAME grants back by
  resource — so list-visibility == upload-eligibility (no drift).
"""

from __future__ import annotations

import os

import boto3
import pytest
from moto import mock_aws

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"
os.environ.setdefault("S3_BUCKET", "test-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-uploads-table")

TABLE = "test-upload-aliases"
TENANT = "t-1"


@pytest.fixture
def aliases_table():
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
        # Import inside the mock so the module's module-level boto3 resource is
        # created against moto.
        import importlib

        import uploads.aliases as aliases_mod
        import uploads.grants as grants_mod

        importlib.reload(grants_mod)
        importlib.reload(aliases_mod)
        yield aliases_mod, grants_mod


class TestAliasRepository:
    def test_create_get_delete_roundtrip(self, aliases_table):
        aliases, _ = aliases_table
        created = aliases.create_alias(
            TABLE,
            tenant_id=TENANT,
            connector_id="c-1",
            destination_prefix="incoming/posters/",
            display_name="Poster Drop",
            allowed_types=["image/*"],
            max_size=1024,
            created_by="admin-1",
        )
        alias_id = created["aliasId"]
        fetched = aliases.get_alias(TABLE, TENANT, alias_id)
        assert fetched is not None
        assert fetched["connectorId"] == "c-1"
        assert fetched["destinationPrefix"] == "incoming/posters/"
        assert fetched["displayName"] == "Poster Drop"

        aliases.delete_alias(TABLE, TENANT, alias_id)
        assert aliases.get_alias(TABLE, TENANT, alias_id) is None

    def test_cross_tenant_get_misses(self, aliases_table):
        aliases, _ = aliases_table
        created = aliases.create_alias(
            TABLE,
            tenant_id=TENANT,
            connector_id="c-1",
            destination_prefix="p/",
            display_name="A",
        )
        # A different tenant cannot read it (tenant is in the PK).
        assert aliases.get_alias(TABLE, "t-OTHER", created["aliasId"]) is None


class TestGrantsRepository:
    def test_list_unions_user_and_team_grants(self, aliases_table):
        _, grants = aliases_table
        # user u-1 directly granted alias a-1; team team-x granted alias a-2 + a-1.
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-1",
            principal_type="user",
            principal_id="u-1",
        )
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-2",
            principal_type="team",
            principal_id="team-x",
        )
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-1",
            principal_type="team",
            principal_id="team-x",
        )

        ids = grants.list_grantable_resource_ids(
            TABLE, tenant_id=TENANT, user_id="u-1", teams=["team-x"], resource_type="alias"
        )
        assert set(ids) == {"a-1", "a-2"}  # union, deduped

    def test_list_excludes_other_principals(self, aliases_table):
        _, grants = aliases_table
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id="c-9",
            principal_type="user",
            principal_id="someone-else",
        )
        ids = grants.list_grantable_resource_ids(
            TABLE, tenant_id=TENANT, user_id="u-1", teams=[], resource_type="connector"
        )
        assert ids == []

    def test_resource_type_is_isolated(self, aliases_table):
        _, grants = aliases_table
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-1",
            principal_type="user",
            principal_id="u-1",
        )
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id="c-1",
            principal_type="user",
            principal_id="u-1",
        )
        alias_ids = grants.list_grantable_resource_ids(
            TABLE, tenant_id=TENANT, user_id="u-1", teams=[], resource_type="alias"
        )
        conn_ids = grants.list_grantable_resource_ids(
            TABLE, tenant_id=TENANT, user_id="u-1", teams=[], resource_type="connector"
        )
        assert alias_ids == ["a-1"] and conn_ids == ["c-1"]

    def test_allow_list_reads_the_same_grants_back(self, aliases_table):
        _, grants = aliases_table
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id="c-1",
            principal_type="user",
            principal_id="u-1",
        )
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id="c-1",
            principal_type="team",
            principal_id="team-x",
        )
        allowed = grants.resolve_allowed_principals(
            TABLE, tenant_id=TENANT, resource_type="connector", resource_id="c-1"
        )
        assert set(allowed["users"]) == {"u-1"}
        assert set(allowed["teams"]) == {"team-x"}

    def test_revoke_removes_from_both_directions(self, aliases_table):
        _, grants = aliases_table
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-1",
            principal_type="user",
            principal_id="u-1",
        )
        grants.revoke_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-1",
            principal_type="user",
            principal_id="u-1",
        )
        assert (
            grants.list_grantable_resource_ids(
                TABLE, tenant_id=TENANT, user_id="u-1", teams=[], resource_type="alias"
            )
            == []
        )
        allowed = grants.resolve_allowed_principals(
            TABLE, tenant_id=TENANT, resource_type="alias", resource_id="a-1"
        )
        assert allowed == {"users": [], "teams": []}

    def test_unknown_types_rejected(self, aliases_table):
        _, grants = aliases_table
        with pytest.raises(ValueError):
            grants.grant_upload(
                TABLE,
                tenant_id=TENANT,
                resource_type="bogus",
                resource_id="x",
                principal_type="user",
                principal_id="u-1",
            )
        with pytest.raises(ValueError):
            grants.grant_upload(
                TABLE,
                tenant_id=TENANT,
                resource_type="alias",
                resource_id="x",
                principal_type="robot",
                principal_id="u-1",
            )


class TestAllowlistDenormalization:
    """The authorizer-facing ALLOWLIST row stays in lockstep with grants."""

    def _allowlist(self, tenant, rtype, rid):
        import boto3 as b3

        table = b3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        resp = table.get_item(
            Key={"PK": f"TENANT#{tenant}#UPLOAD_TARGET#{rtype.upper()}#{rid}", "SK": "ALLOWLIST"}
        )
        return resp.get("Item")

    def test_grant_writes_the_allowlist_row(self, aliases_table):
        _, grants = aliases_table
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id="c-1",
            principal_type="user",
            principal_id="u-1",
        )
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id="c-1",
            principal_type="team",
            principal_id="team-x",
        )
        row = self._allowlist(TENANT, "connector", "c-1")
        assert row is not None
        assert row["tenantId"] == TENANT
        assert set(row["uploadAllowedUsers"]) == {"u-1"}
        assert set(row["uploadAllowedTeams"]) == {"team-x"}

    def test_last_revoke_empties_the_allow_lists(self, aliases_table):
        _, grants = aliases_table
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-1",
            principal_type="user",
            principal_id="u-1",
        )
        assert self._allowlist(TENANT, "alias", "a-1") is not None
        grants.revoke_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-1",
            principal_type="user",
            principal_id="u-1",
        )
        # Delta semantics (atomic ADD/DELETE — the concurrent-revoke fix): the
        # row survives but its allow-list attributes are gone; Cedar's permit is
        # guarded by `resource has upload_allowed_*`, so this is deny-equivalent.
        row = self._allowlist(TENANT, "alias", "a-1")
        assert row is not None
        assert "uploadAllowedUsers" not in row
        assert "uploadAllowedTeams" not in row

    def test_partial_revoke_keeps_remaining_principals(self, aliases_table):
        _, grants = aliases_table
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-2",
            principal_type="user",
            principal_id="u-1",
        )
        grants.grant_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-2",
            principal_type="team",
            principal_id="team-x",
        )
        grants.revoke_upload(
            TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-2",
            principal_type="user",
            principal_id="u-1",
        )
        row = self._allowlist(TENANT, "alias", "a-2")
        assert row is not None
        # DynamoDB removes an emptied string set entirely.
        assert list(row.get("uploadAllowedUsers", [])) == []
        assert set(row["uploadAllowedTeams"]) == {"team-x"}


class TestSystemAliasProtection:
    """A platform-provisioned alias stays visible and usable, but undeletable."""

    def test_system_alias_refuses_deletion(self, aliases_table):
        from aliases import SystemAliasProtected, create_alias, delete_alias, get_alias

        item = create_alias(
            TABLE,
            tenant_id=TENANT,
            connector_id="c-1",
            destination_prefix="shared/",
            display_name="Generated media",
            system=True,
        )
        with pytest.raises(SystemAliasProtected):
            delete_alias(TABLE, TENANT, item["aliasId"])
        # Still there: refusing must not partially remove it.
        assert get_alias(TABLE, TENANT, item["aliasId"]) is not None

    def test_user_alias_still_deletes(self, aliases_table):
        from aliases import create_alias, delete_alias, get_alias

        item = create_alias(
            TABLE,
            tenant_id=TENANT,
            connector_id="c-1",
            destination_prefix="p/",
            display_name="Mine",
        )
        delete_alias(TABLE, TENANT, item["aliasId"])
        assert get_alias(TABLE, TENANT, item["aliasId"]) is None

    def test_system_alias_is_still_listable(self, aliases_table):
        # Protection must not mean invisibility: a destination nobody can see is a
        # destination nobody can debug, which is why this is a delete guard rather
        # than a hidden record.
        from aliases import create_alias, list_aliases

        create_alias(
            TABLE,
            tenant_id=TENANT,
            connector_id="c-1",
            destination_prefix="shared/",
            display_name="Generated media",
            system=True,
        )
        listed = list_aliases(TABLE, TENANT)
        assert any(a.get("system") for a in listed)
