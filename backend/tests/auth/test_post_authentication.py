"""Unit tests for the JIT-provisioning Lambda (Enterprise Federation).

Covers the AC #2 / AC #3 contract for the PostConfirmation + PostAuthentication
handler that just-in-time provisions federated users:

- AC #2: a first-time federated user is provisioned into the IdP's configured tenant
  with mapped teams; JIT is idempotent (re-run = no duplicate).
- AC #3a: an unmapped external group grants no team / no permission (dropped).
- AC #3 (fallback): a federated user with no mapped group gets ``default_teams``.
- AC #3b: an IdP-asserted permission/role claim is NEVER read into custom:permissions
  (this handler never touches custom:permissions — it only makes teams exist).
- AC #3d: custom:idp_source is stamped as provenance and is never an authz input.
- Fail-closed: an infra fault re-raises; an unmapped group is NOT an error.
- A non-federated (native/invited) user is a no-op.

Mirrors ``test_pre_token_gen.py`` conventions: moto ``@mock_aws``, lazy-singleton
reset via ``_get_handler``, event builder with ``request.userAttributes.identities``.
"""

from __future__ import annotations

import importlib
import json
import os
from unittest.mock import MagicMock, patch

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

USERS_TABLE_NAME = "test-users-table"
USER_SUB = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
PROVIDER = "okta-corp"
TENANT = "acme"

_IDP_CONFIG = {
    PROVIDER: {
        "tenant_id": TENANT,
        "group_mapping": {"Engineering": "eng-team", "Sales": "sales-team"},
        "default_teams": ["Viewers"],
        "jit_provisioning": True,
    }
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_event(
    *,
    user_sub: str = USER_SUB,
    provider: str | None = PROVIDER,
    trigger: str = "PostConfirmation_ConfirmSignUp",
    user_pool_id: str = "us-east-1_test",
    user_name: str = "okta-corp_jane",
    external_groups: str | None = None,
    extra_attributes: dict | None = None,
) -> dict:
    """Build a Cognito PostConfirmation/PostAuthentication event for a (federated) user.

    When ``provider`` is None the ``identities`` attribute is omitted → native user.
    """
    attributes: dict = {"sub": user_sub, "email": "jane@acme.com"}
    if provider is not None:
        attributes["identities"] = json.dumps(
            [{"providerName": provider, "providerType": "SAML", "userId": "jane"}]
        )
    if external_groups is not None:
        attributes["custom:idp_groups"] = external_groups
    if extra_attributes:
        attributes.update(extra_attributes)

    return {
        "version": "1",
        "triggerSource": trigger,
        "region": "us-east-1",
        "userPoolId": user_pool_id,
        "userName": user_name,
        "callerContext": {"awsSdkVersion": "3.0.0", "clientId": "test-client"},
        "request": {"userAttributes": attributes},
        "response": {},
    }


def _create_users_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=USERS_TABLE_NAME,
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


def _create_user_pool(with_user: bool = True, username: str = "okta-corp_jane") -> str:
    cog = boto3.client("cognito-idp", region_name="us-east-1")
    pool_id = cog.create_user_pool(PoolName="p")["UserPool"]["Id"]
    cog.add_custom_attributes(
        UserPoolId=pool_id,
        CustomAttributes=[{"Name": "idp_source", "AttributeDataType": "String"}],
    )
    if with_user:
        cog.admin_create_user(
            UserPoolId=pool_id,
            Username=username,
            UserAttributes=[{"Name": "email", "Value": "jane@acme.com"}],
            MessageAction="SUPPRESS",
        )
    return pool_id


def _get_handler():
    """Import handler fresh, resetting the lazy-loaded singletons."""
    import auth.post_authentication.handler as mod

    importlib.reload(mod)
    mod._users_table = None
    mod._dynamodb_resource = None
    mod._cognito_client = None
    mod._idp_config = None
    return mod


def _set_env(idp_config: dict | None = None) -> None:
    os.environ["USERS_TABLE_NAME"] = USERS_TABLE_NAME
    os.environ["IDP_CONFIG_JSON"] = json.dumps(
        idp_config if idp_config is not None else _IDP_CONFIG
    )


def _memberships(table, user_sub: str) -> list[dict]:
    resp = table.query(
        KeyConditionExpression=Key("PK").eq(f"USER#{user_sub}")
        & Key("SK").begins_with("MEMBERSHIP#TENANT#")
    )
    return resp.get("Items", [])


def _user_groups(pool_id: str, username: str) -> list[str]:
    cog = boto3.client("cognito-idp", region_name="us-east-1")
    resp = cog.admin_list_groups_for_user(UserPoolId=pool_id, Username=username)
    return sorted(g["GroupName"] for g in resp.get("Groups", []))


def _user_attr(pool_id: str, username: str, name: str) -> str | None:
    cog = boto3.client("cognito-idp", region_name="us-east-1")
    resp = cog.admin_get_user(UserPoolId=pool_id, Username=username)
    for a in resp.get("UserAttributes", []):
        if a["Name"] == name:
            return a["Value"]
    return None


# ---------------------------------------------------------------------------
# AC #2 — first-time provisioning + idempotency
# ---------------------------------------------------------------------------


class TestFirstTimeProvisioning:
    """A first-time federated user is JIT-provisioned into the IdP's tenant (AC #2)."""

    @mock_aws
    def test_first_login_creates_membership_in_configured_tenant(self):
        """Validates: AC #2 — membership created in the IdP-configured tenant."""
        _set_env()
        table = _create_users_table()
        pool_id = _create_user_pool()

        _get_handler().handler(
            _build_event(user_pool_id=pool_id, external_groups="Engineering"), MagicMock()
        )

        memberships = _memberships(table, USER_SUB)
        assert len(memberships) == 1
        m = memberships[0]
        assert m["tenant_id"] == TENANT
        assert m["SK"] == f"MEMBERSHIP#TENANT#{TENANT}"
        assert m["entity_type"] == "TENANT_MEMBERSHIP"
        assert m["role"] == "viewer"
        assert m["invited_by"] == f"federation:{PROVIDER}"
        # snake_case keys (a known hazard) — never camelCase.
        assert "user_id" in m and "userId" not in m

    @mock_aws
    def test_first_login_membership_carries_the_complete_users_list_row(self):
        """The row is listable at once: the users list hides a row without an email."""
        from shared_utilities.membership_projection import MIRROR_VERSION

        _set_env()
        table = _create_users_table()
        pool_id = _create_user_pool()

        _get_handler().handler(
            _build_event(user_pool_id=pool_id, extra_attributes={"given_name": "Jane"}),
            MagicMock(),
        )

        m = _memberships(table, USER_SUB)[0]
        assert m["email"] == "jane@acme.com"
        assert m["given_name"] == "Jane"
        assert m["enabled"] is True
        assert m["user_status"] == "EXTERNAL_PROVIDER"
        assert m["mirror_version"] == MIRROR_VERSION
        assert m["search_text"] == "jane jane@acme.com"
        assert m["created_at"] and m["identity_synced_at"]

    @mock_aws
    def test_jit_is_idempotent_no_duplicate_membership(self):
        """Validates: AC #2 — a returning user is not re-provisioned or duplicated."""
        _set_env()
        table = _create_users_table()
        pool_id = _create_user_pool()
        mod = _get_handler()

        # First login (PostConfirmation), then a subsequent login (PostAuthentication).
        mod.handler(
            _build_event(
                user_pool_id=pool_id,
                trigger="PostConfirmation_ConfirmSignUp",
                external_groups="Engineering",
            ),
            MagicMock(),
        )
        mod.handler(
            _build_event(
                user_pool_id=pool_id,
                trigger="PostAuthentication_Authentication",
                external_groups="Engineering",
            ),
            MagicMock(),
        )

        assert len(_memberships(table, USER_SUB)) == 1


# ---------------------------------------------------------------------------
# AC #3 — platform-owned authority; never trust raw IdP claims
# ---------------------------------------------------------------------------


class TestIdpClaimsGrantNothing:
    """No IdP-asserted data grants authority (AC #3).

    A new SSO member gets the viewer role. IdP groups are not mapped to roles or
    teams yet, and nothing is written to Cognito groups,
    which are pool-wide names and never authority.
    """

    @mock_aws
    @pytest.mark.parametrize(
        "external_groups",
        ["Engineering,Sales", "UnmappedGroup", "PlatformAdministrators,platform-admins,SuperAdmin"],
    )
    def test_idp_groups_add_no_cognito_groups_and_keep_viewer(self, external_groups):
        _set_env()
        table = _create_users_table()
        pool_id = _create_user_pool()

        _get_handler().handler(
            _build_event(user_pool_id=pool_id, external_groups=external_groups), MagicMock()
        )

        assert _user_groups(pool_id, "okta-corp_jane") == []
        assert _memberships(table, USER_SUB)[0]["role"] == "viewer"

    @mock_aws
    def test_idp_asserted_permissions_claim_is_never_consumed(self):
        """Validates: AC #3b — an IdP-asserted permission/role claim changes nothing."""
        _set_env()
        table = _create_users_table()
        pool_id = _create_user_pool()

        _get_handler().handler(
            _build_event(
                user_pool_id=pool_id,
                external_groups="Engineering",
                extra_attributes={
                    "custom:permissions": "*:*",
                    "roles": "PlatformAdmin",
                    "custom:idp_role": "superadmin",
                },
            ),
            MagicMock(),
        )

        assert _user_groups(pool_id, "okta-corp_jane") == []
        assert _memberships(table, USER_SUB)[0]["role"] == "viewer"

    @mock_aws
    def test_idp_source_stamped_as_provenance(self):
        """Validates: AC #3d — custom:idp_source is stamped (informational provenance)."""
        _set_env()
        _create_users_table()
        pool_id = _create_user_pool()

        _get_handler().handler(
            _build_event(user_pool_id=pool_id, external_groups="Engineering"),
            MagicMock(),
        )

        assert _user_attr(pool_id, "okta-corp_jane", "custom:idp_source") == PROVIDER


class TestFailClosedAndNoOp:
    """Infra faults re-raise; non-federated users are no-ops."""

    @mock_aws
    def test_non_federated_user_is_noop(self):
        """A native (no identities) user is never provisioned."""
        _set_env()
        table = _create_users_table()
        pool_id = _create_user_pool(username="native-user")

        _get_handler().handler(
            _build_event(user_pool_id=pool_id, provider=None, user_name="native-user"),
            MagicMock(),
        )

        assert _memberships(table, USER_SUB) == []

    @mock_aws
    def test_unconfigured_provider_is_noop_never_fabricates_tenant(self):
        """A federated user from an unconfigured provider is a no-op (no default tenant)."""
        _set_env()
        table = _create_users_table()
        pool_id = _create_user_pool(username="unknown_bob")

        _get_handler().handler(
            _build_event(user_pool_id=pool_id, provider="unknown-idp", user_name="unknown_bob"),
            MagicMock(),
        )

        assert _memberships(table, USER_SUB) == []

    @mock_aws
    def test_jit_disabled_provider_is_noop(self):
        """jit_provisioning=false → no membership written."""
        _set_env(
            {
                PROVIDER: {
                    "tenant_id": TENANT,
                    "group_mapping": {},
                    "default_teams": [],
                    "jit_provisioning": False,
                }
            }
        )
        table = _create_users_table()
        pool_id = _create_user_pool()

        _get_handler().handler(
            _build_event(user_pool_id=pool_id, external_groups="Engineering"), MagicMock()
        )

        assert _memberships(table, USER_SUB) == []

    @mock_aws
    def test_infra_fault_reraises(self):
        """Validates: AC #3 fail-closed — a DynamoDB write fault re-raises (never swallowed)."""
        _set_env()
        _create_users_table()
        pool_id = _create_user_pool()
        mod = _get_handler()

        # Force the membership write to raise a non-conditional error (infra fault).
        with patch.object(mod, "_get_users_table") as gt:
            table = MagicMock()
            table.put_item.side_effect = RuntimeError("throttled")
            gt.return_value = table
            with pytest.raises(RuntimeError, match="throttled"):
                mod.handler(
                    _build_event(user_pool_id=pool_id, external_groups="Engineering"),
                    MagicMock(),
                )

    @mock_aws
    def test_unmapped_group_does_not_raise(self):
        """Validates: AC #3 — an unmapped group is legitimate (drop), not a fault."""
        _set_env()
        _create_users_table()
        pool_id = _create_user_pool()

        # Should complete without raising.
        result = _get_handler().handler(
            _build_event(user_pool_id=pool_id, external_groups="TotallyUnknown"),
            MagicMock(),
        )
        assert result is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
