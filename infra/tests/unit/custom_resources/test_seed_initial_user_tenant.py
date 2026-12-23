"""Unit tests for the seed_initial_user_tenant custom resource handler.

Locks the bootstrap contract: the initial admin's
ACTIVE_TENANT + MEMBERSHIP rows are keyed by the Cognito **sub resolved by
attribute NAME** — never by list index. The old AwsCustomResource seed read
``UserAttributes.0.Value`` and, because AdminGetUser returns attributes in no
guaranteed order (the deployed pool returns ``sub`` LAST), wrote ``USER#{email}``
rows the pre-token-generation Lambda can never find — locking the initial user
out of the ``default`` tenant. These tests pin the fix.

"""

import importlib.util
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

import pytest

# Load the handler under a UNIQUE module name (other custom-resource tests
# sys.path-import their own ``handler`` module — sharing the name would make
# whichever file imports first shadow the other).
_HANDLER_PATH = (
    Path(__file__).parent.parent.parent.parent
    / "custom_resources"
    / "seed_initial_user_tenant"
    / "handler.py"
)
_spec = importlib.util.spec_from_file_location("seed_initial_user_tenant_handler", _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
_handler_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_handler_module)

_get_user_sub = _handler_module._get_user_sub
_seed_tenant_records = _handler_module._seed_tenant_records
handler = _handler_module.handler

SUB = "9428c4f8-2041-70cf-6b7b-99fb169a032a"
EMAIL = "admin@example.com"


def _cognito_returning(attributes: list[dict]) -> MagicMock:
    cognito = MagicMock()
    cognito.admin_get_user.return_value = {"UserAttributes": attributes}
    cognito.exceptions.UserNotFoundException = type("UserNotFoundException", (Exception,), {})
    return cognito


def _mock_table() -> MagicMock:
    table = MagicMock()
    table.meta.client.exceptions.ConditionalCheckFailedException = type(
        "ConditionalCheckFailedException", (Exception,), {}
    )
    return table


class TestSubResolution:
    """The sub MUST be resolved by attribute name, never by index."""

    def test_sub_resolved_when_last(self) -> None:
        """REGRESSION: the deployed pool returns sub LAST — index 0 is the email."""
        cognito = _cognito_returning(
            [
                {"Name": "email", "Value": EMAIL},
                {"Name": "email_verified", "Value": "true"},
                {"Name": "family_name", "Value": "Lake"},
                {"Name": "given_name", "Value": "Media"},
                {"Name": "custom:tenant_id", "Value": "default"},
                {"Name": "sub", "Value": SUB},
            ]
        )
        assert _get_user_sub(cognito, "pool-1", EMAIL) == SUB

    def test_sub_resolved_when_first(self) -> None:
        cognito = _cognito_returning(
            [{"Name": "sub", "Value": SUB}, {"Name": "email", "Value": EMAIL}]
        )
        assert _get_user_sub(cognito, "pool-1", EMAIL) == SUB

    def test_missing_user_returns_none(self) -> None:
        """UserNotFound is a graceful skip, not a deploy failure."""
        cognito = MagicMock()
        cognito.exceptions.UserNotFoundException = type("UserNotFoundException", (Exception,), {})
        cognito.admin_get_user.side_effect = cognito.exceptions.UserNotFoundException()
        assert _get_user_sub(cognito, "pool-1", EMAIL) is None

    def test_missing_sub_attribute_returns_none(self) -> None:
        cognito = _cognito_returning([{"Name": "email", "Value": EMAIL}])
        assert _get_user_sub(cognito, "pool-1", EMAIL) is None


class TestSeedTenantRecords:
    """Both rows are sub-keyed, written through the membership store, idempotent."""

    @pytest.fixture
    def table(self):
        import os

        import boto3
        from moto import mock_aws

        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        with mock_aws():
            yield boto3.resource("dynamodb", region_name="us-east-1").create_table(
                TableName="users-seed",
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

    def _items(self, table) -> dict[str, dict]:
        return {item["SK"]: item for item in table.scan()["Items"]}

    def test_rows_keyed_by_sub_with_snake_case_attrs(self, table) -> None:
        _seed_tenant_records(table, SUB, "default")

        items = self._items(table)
        assert set(items) == {"ACTIVE_TENANT", "MEMBERSHIP#TENANT#default"}

        active = items["ACTIVE_TENANT"]
        assert active["PK"] == f"USER#{SUB}"
        assert active["entity_type"] == "ACTIVE_TENANT"
        assert active["tenant_id"] == "default"
        assert "entityType" not in active and "tenantId" not in active

        membership = items["MEMBERSHIP#TENANT#default"]
        assert membership["PK"] == f"USER#{SUB}"
        assert membership["GSI1PK"] == "TENANT#default"
        assert membership["GSI1SK"] == f"MEMBER#{SUB}"
        assert membership["entity_type"] == "TENANT_MEMBERSHIP"
        assert membership["role"] == "admin"
        assert membership["status"] == "active"
        assert membership["invited_by"] == "system"
        assert "joined_at" in membership

    def test_rows_carry_the_complete_list_projection(self, table) -> None:
        """The users list hides a row without an email; the seeded admin is listed at once."""
        from shared_utilities.membership_projection import MIRROR_VERSION

        identity = {
            "Username": SUB,
            "UserAttributes": [
                {"Name": "email", "Value": EMAIL},
                {"Name": "given_name", "Value": "Media"},
                {"Name": "family_name", "Value": "Lake"},
                {"Name": "sub", "Value": SUB},
            ],
            "UserStatus": "CONFIRMED",
            "Enabled": True,
        }

        _seed_tenant_records(table, SUB, "default", identity=identity)

        membership = self._items(table)["MEMBERSHIP#TENANT#default"]
        assert membership["email"] == EMAIL
        assert (membership["given_name"], membership["family_name"]) == ("Media", "Lake")
        assert membership["enabled"] is True
        assert membership["user_status"] == "CONFIRMED"
        assert membership["mirror_version"] == MIRROR_VERSION
        assert membership["search_text"] == f"media lake {EMAIL}"
        assert membership["created_at"] and membership["identity_synced_at"]
        assert membership["role"] == "admin"

    def test_a_replay_leaves_existing_rows_alone(self, table) -> None:
        """AC #2: re-running against seeded data must not raise or rewrite."""
        _seed_tenant_records(table, SUB, "default")
        first = self._items(table)
        _seed_tenant_records(table, SUB, "default")
        assert self._items(table) == first

    def test_an_existing_pointer_elsewhere_is_kept(self, table) -> None:
        from shared_utilities.membership import MembershipStore

        store = MembershipStore(table)
        store.add(SUB, "other")
        store.set_active_tenant(SUB, "other")
        _seed_tenant_records(table, SUB, "default")
        assert store.get_active_tenant(SUB) == "other"


class _MultiPatch:
    """Enter several patchers as one context manager."""

    def __init__(self, *patchers):
        self._patchers = patchers

    def __enter__(self):
        for p in self._patchers:
            p.__enter__()
        return self

    def __exit__(self, *exc):
        for p in reversed(self._patchers):
            p.__exit__(*exc)
        return False


class TestHandler:
    """Provider-framework lifecycle behavior."""

    def _event(self, request_type: str) -> dict:
        return {
            "RequestType": request_type,
            "ResourceProperties": {
                "TableName": "users-table",
                "UserPoolId": "pool-1",
                "InitialUserEmail": EMAIL,
                "DefaultTenantId": "default",
                "SeedVersion": "2",
            },
        }

    def _patched(self):
        """Patch boto3 and the seed in the handler module; returns (cognito, table, seed)."""
        cognito = _cognito_returning(
            [
                {"Name": "email", "Value": EMAIL},
                {"Name": "sub", "Value": SUB},
            ]
        )
        table = _mock_table()
        boto3_mock = MagicMock()
        boto3_mock.client.return_value = cognito
        boto3_mock.resource.return_value.Table.return_value = table
        self.seed = MagicMock()
        return (
            _MultiPatch(
                patch.object(_handler_module, "boto3", boto3_mock),
                patch.object(_handler_module, "_seed_tenant_records", self.seed),
            ),
            cognito,
            table,
        )

    def test_create_seeds_and_cleans_up(self) -> None:
        patcher, _cognito, table = self._patched()
        with patcher:
            result = handler(self._event("Create"), None)
        assert result["PhysicalResourceId"] == "seed-initial-user-tenant-default"
        self.seed.assert_called_once_with(table, SUB, "default", identity=ANY)

    def test_update_reruns_the_seed(self) -> None:
        """Update MUST re-run (the old Create-only seed could never self-heal)."""
        patcher, _cognito, table = self._patched()
        with patcher:
            handler(self._event("Update"), None)
        self.seed.assert_called_once_with(table, SUB, "default", identity=ANY)

    def test_update_rejects_tenant_id_change(self) -> None:
        """DefaultTenantId is immutable — changing it must fail the update loudly.

        A silent tenant switch would strand the old ACTIVE_TENANT pointer
        (conditional writes never mutate it) and orphan the old membership.
        """
        patcher, cognito, table = self._patched()
        event = self._event("Update")
        event["OldResourceProperties"] = {**event["ResourceProperties"], "DefaultTenantId": "old"}
        with patcher, pytest.raises(ValueError, match="immutable"):
            handler(event, None)
        cognito.admin_get_user.assert_not_called()
        self.seed.assert_not_called()

    def test_delete_is_a_no_op(self) -> None:
        patcher, cognito, table = self._patched()
        with patcher:
            handler(self._event("Delete"), None)
        cognito.admin_get_user.assert_not_called()
        self.seed.assert_not_called()
        table.delete_item.assert_not_called()

    def test_missing_user_skips_writes(self) -> None:
        cognito = MagicMock()
        cognito.exceptions.UserNotFoundException = type("UserNotFoundException", (Exception,), {})
        cognito.admin_get_user.side_effect = cognito.exceptions.UserNotFoundException()
        table = _mock_table()
        boto3_mock = MagicMock()
        boto3_mock.client.return_value = cognito
        boto3_mock.resource.return_value.Table.return_value = table

        with patch.object(_handler_module, "boto3", boto3_mock):
            result = handler(self._event("Create"), None)

        assert result["PhysicalResourceId"] == "seed-initial-user-tenant-default"
        table.put_item.assert_not_called()
        table.delete_item.assert_not_called()

    def test_missing_properties_skip_gracefully(self) -> None:
        event = {"RequestType": "Create", "ResourceProperties": {"TableName": ""}}
        boto3_mock = MagicMock()
        with patch.object(_handler_module, "boto3", boto3_mock):
            result = handler(event, None)
        assert "PhysicalResourceId" in result
        boto3_mock.client.assert_not_called()


class TestPlatformOperatorGrant:
    """The initial user is made a platform operator by a direct grant.

    The admin role covers the ``default`` tenant only (``*:*``); the platform
    plane is the separate ``platform-operators`` set, which no role or team
    carries.
    """

    def test_grant_writes_the_assignment_and_first_token_row(self) -> None:
        import os

        import boto3
        from moto import mock_aws

        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        with mock_aws():
            table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
                TableName="perms-seed",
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
            _handler_module._grant_platform_operator(table, SUB)
            pk = f"TENANT#default#USER#{SUB}"
            assert table.get_item(Key={"PK": pk, "SK": "PS_ASSIGNMENT#platform-operators"}).get(
                "Item"
            )
            resolved = table.get_item(Key={"PK": pk, "SK": "RESOLVED_PERMISSIONS"})["Item"]
            assert resolved["permissions"] == ["platform.*:*", "spaces.console:open"]

    def test_handler_grants_when_the_permissions_table_is_given(self) -> None:
        cognito = _cognito_returning(
            [{"Name": "email", "Value": EMAIL}, {"Name": "sub", "Value": SUB}]
        )
        boto3_mock = MagicMock()
        boto3_mock.client.return_value = cognito
        grant = MagicMock()
        event = {
            "RequestType": "Create",
            "ResourceProperties": {
                "TableName": "users-table",
                "UserPoolId": "pool-1",
                "InitialUserEmail": EMAIL,
                "DefaultTenantId": "default",
                "PermissionsTableName": "perms-table",
            },
        }
        with (
            patch.object(_handler_module, "boto3", boto3_mock),
            patch.object(_handler_module, "_seed_tenant_records", MagicMock()),
            patch.object(_handler_module, "_grant_platform_operator", grant),
        ):
            handler(event, None)
        boto3_mock.resource.return_value.Table.assert_any_call("perms-table")
        assert grant.call_args.args[1] == SUB
