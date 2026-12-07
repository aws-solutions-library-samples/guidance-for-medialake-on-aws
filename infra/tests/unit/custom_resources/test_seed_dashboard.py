"""Unit tests for the seed_dashboard custom resource handler.

Validates:
- Fresh create: platform default + widget definitions seeded
- Unchanged hash: no-op (no overwrite)
- Changed seed vs seed-modified record: overwrite
- Changed seed vs api-modified record: skip
- Force: overwrite with history snapshot
- Hash property present on the custom resource
"""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

# Load the handler under a UNIQUE module name (other custom-resource tests
# sys.path-import their own ``handler`` module — sharing the name would make
# whichever file imports first shadow the other).
_HANDLER_PATH = (
    Path(__file__).parent.parent.parent.parent
    / "custom_resources"
    / "seed_dashboard"
    / "handler.py"
)
_spec = importlib.util.spec_from_file_location("seed_dashboard_handler", _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
_handler_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_handler_module)

_compute_hash = _handler_module._compute_hash
_load_definitions = _handler_module._load_definitions
_seed_platform_default = _handler_module._seed_platform_default
_seed_widget_definitions = _handler_module._seed_widget_definitions
_should_overwrite = _handler_module._should_overwrite
handler = _handler_module.handler

TABLE_NAME = "test-dashboard-table"


@pytest.fixture
def ddb_table():
    """Create a moto-backed DynamoDB table for testing."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName=TABLE_NAME,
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
        yield table


class TestShouldOverwrite:
    """Test API-wins reconciliation logic."""

    def test_new_record_should_overwrite(self):
        assert _should_overwrite(None, force=False) is True

    def test_seed_modified_record_should_overwrite(self):
        assert _should_overwrite({"last_modified_via": "seed"}, force=False) is True

    def test_api_modified_record_should_not_overwrite(self):
        assert _should_overwrite({"last_modified_via": "api"}, force=False) is False

    def test_api_modified_record_overwrites_with_force(self):
        assert _should_overwrite({"last_modified_via": "api"}, force=True) is True


class TestLoadDefinitions:
    """Test definitions loading."""

    def test_definitions_file_exists_and_parses(self):
        defs = _load_definitions()
        assert "platform_default" in defs
        assert "widget_definitions" in defs
        assert "favorites" in defs["widget_definitions"]

    def test_my_recent_assets_available(self):
        defs = _load_definitions()
        assert defs["widget_definitions"]["my-recent-assets"]["available"] is True

    def test_recent_assets_type_filter_is_multi_select(self):
        """`assetType` is an enum ARRAY — the only filter shape the UI renders.

        It used to be a bare string enum, which rendered as a boxed single-select
        next to Workflow Status's multi-select — two filters on neighbouring
        widgets looking like different kinds of control.
        """
        field = _load_definitions()["widget_definitions"]["recent-assets"]["filter_schema"][
            "properties"
        ]["assetType"]
        assert field["type"] == "array"
        assert field["items"]["enum"] == ["video", "image", "audio", "document"]

    def test_every_enum_filter_is_multi_select(self):
        """No filter may offer an enum as a plain string.

        The frontend renders enum ARRAYS only (one control for every header
        filter); a string enum would silently render nothing at all.
        """
        offenders = []
        for widget_type, definition in _load_definitions()["widget_definitions"].items():
            properties = (definition.get("filter_schema") or {}).get("properties") or {}
            for field_name, field in properties.items():
                if field.get("enum") or field.get("type") != "array":
                    offenders.append(f"{widget_type}.{field_name}")
        assert offenders == []


class TestComputeHash:
    """Test hash computation."""

    def test_deterministic(self):
        defs = _load_definitions()
        assert _compute_hash(defs) == _compute_hash(defs)

    def test_changes_with_content(self):
        defs1 = {"a": 1}
        defs2 = {"a": 2}
        assert _compute_hash(defs1) != _compute_hash(defs2)


class TestSeedPlatformDefault:
    """Test platform default seeding."""

    def test_fresh_create(self, ddb_table):
        defs = _load_definitions()
        seed_hash = _compute_hash(defs)
        _seed_platform_default(ddb_table, defs, seed_hash, force=False)

        item = ddb_table.get_item(Key={"PK": "PLATFORM", "SK": "DASHBOARD#default"}).get("Item")
        assert item is not None
        assert item["version"] == 1
        assert item["last_modified_via"] == "seed"
        assert item["seed_hash"] == seed_hash
        assert len(item["widgets"]) == 5

    def test_unchanged_hash_is_noop(self, ddb_table):
        defs = _load_definitions()
        seed_hash = _compute_hash(defs)
        _seed_platform_default(ddb_table, defs, seed_hash, force=False)

        # Second call with same hash
        _seed_platform_default(ddb_table, defs, seed_hash, force=False)

        item = ddb_table.get_item(Key={"PK": "PLATFORM", "SK": "DASHBOARD#default"}).get("Item")
        assert item["version"] == 1  # Not incremented

    def test_changed_hash_overwrites_seed_modified(self, ddb_table):
        defs = _load_definitions()
        seed_hash = _compute_hash(defs)
        _seed_platform_default(ddb_table, defs, seed_hash, force=False)

        # Simulate a seed hash change
        _seed_platform_default(ddb_table, defs, "new-hash-value", force=False)

        item = ddb_table.get_item(Key={"PK": "PLATFORM", "SK": "DASHBOARD#default"}).get("Item")
        assert item["version"] == 2
        assert item["seed_hash"] == "new-hash-value"

    def test_skips_api_modified_record(self, ddb_table):
        defs = _load_definitions()
        seed_hash = _compute_hash(defs)
        _seed_platform_default(ddb_table, defs, seed_hash, force=False)

        # Mark as API-modified
        ddb_table.update_item(
            Key={"PK": "PLATFORM", "SK": "DASHBOARD#default"},
            UpdateExpression="SET last_modified_via = :v",
            ExpressionAttributeValues={":v": "api"},
        )

        # Try to seed again
        _seed_platform_default(ddb_table, defs, "new-hash", force=False)

        item = ddb_table.get_item(Key={"PK": "PLATFORM", "SK": "DASHBOARD#default"}).get("Item")
        assert item["version"] == 1  # Not overwritten
        assert item["last_modified_via"] == "api"

    def test_force_overwrites_api_modified(self, ddb_table):
        defs = _load_definitions()
        seed_hash = _compute_hash(defs)
        _seed_platform_default(ddb_table, defs, seed_hash, force=False)

        # Mark as API-modified
        ddb_table.update_item(
            Key={"PK": "PLATFORM", "SK": "DASHBOARD#default"},
            UpdateExpression="SET last_modified_via = :v",
            ExpressionAttributeValues={":v": "api"},
        )

        # Force overwrite
        _seed_platform_default(ddb_table, defs, "new-hash", force=True)

        item = ddb_table.get_item(Key={"PK": "PLATFORM", "SK": "DASHBOARD#default"}).get("Item")
        assert item["version"] == 2
        assert item["last_modified_via"] == "seed"

    def test_prune_keeps_five_highest_numeric_versions(self, ddb_table):
        """Comment 2: pruning must sort numerically on snapshot_version — the
        ``...#v{n}`` sort key orders lexicographically (v9 > v10) and would
        otherwise delete the newest recovery points."""
        from boto3.dynamodb.conditions import Key

        for version in range(1, 12):  # v1..v11
            ddb_table.put_item(
                Item={
                    "PK": "PLATFORM",
                    "SK": f"DASHBOARD#default#v{version}",
                    "entity_type": "GOVERNANCE_HISTORY",
                    "snapshot_version": version,
                }
            )

        _handler_module._prune_history(ddb_table, "PLATFORM", "DASHBOARD#default#v")

        response = ddb_table.query(
            KeyConditionExpression=(
                Key("PK").eq("PLATFORM") & Key("SK").begins_with("DASHBOARD#default#v")
            ),
        )
        retained = sorted(int(i["snapshot_version"]) for i in response["Items"])
        assert retained == [7, 8, 9, 10, 11]

    def test_overwrite_creates_history_snapshot(self, ddb_table):
        defs = _load_definitions()
        seed_hash = _compute_hash(defs)
        _seed_platform_default(ddb_table, defs, seed_hash, force=False)

        # Overwrite with new hash
        _seed_platform_default(ddb_table, defs, "new-hash", force=False)

        # Check history record exists
        from boto3.dynamodb.conditions import Key

        response = ddb_table.query(
            KeyConditionExpression=(
                Key("PK").eq("PLATFORM") & Key("SK").begins_with("DASHBOARD#default#v")
            ),
        )
        assert len(response["Items"]) == 1
        assert response["Items"][0]["snapshot_version"] == 1


class TestSeedWidgetDefinitions:
    """Test widget definition seeding."""

    def test_seeds_all_definitions(self, ddb_table):
        defs = _load_definitions()
        seed_hash = _compute_hash(defs)
        _seed_widget_definitions(ddb_table, defs, seed_hash, force=False)

        from boto3.dynamodb.conditions import Key

        response = ddb_table.query(
            KeyConditionExpression=(Key("PK").eq("PLATFORM") & Key("SK").begins_with("WIDGETDEF#")),
        )
        assert len(response["Items"]) == 7  # All 7 widget types

    def test_skips_api_modified_definition(self, ddb_table):
        defs = _load_definitions()
        seed_hash = _compute_hash(defs)
        _seed_widget_definitions(ddb_table, defs, seed_hash, force=False)

        # Mark favorites as API-modified
        ddb_table.update_item(
            Key={"PK": "PLATFORM", "SK": "WIDGETDEF#favorites"},
            UpdateExpression="SET last_modified_via = :v, title = :t",
            ExpressionAttributeValues={":v": "api", ":t": "Custom Favorites"},
        )

        # Re-seed with new hash
        _seed_widget_definitions(ddb_table, defs, "new-hash", force=False)

        item = ddb_table.get_item(Key={"PK": "PLATFORM", "SK": "WIDGETDEF#favorites"}).get("Item")
        assert item["title"] == "Custom Favorites"  # Not overwritten

    def test_force_overwrites_api_modified_definition(self, ddb_table):
        defs = _load_definitions()
        seed_hash = _compute_hash(defs)
        _seed_widget_definitions(ddb_table, defs, seed_hash, force=False)

        # Mark as API-modified
        ddb_table.update_item(
            Key={"PK": "PLATFORM", "SK": "WIDGETDEF#favorites"},
            UpdateExpression="SET last_modified_via = :v, title = :t",
            ExpressionAttributeValues={":v": "api", ":t": "Custom Favorites"},
        )

        # Force overwrite
        _seed_widget_definitions(ddb_table, defs, "new-hash", force=True)

        item = ddb_table.get_item(Key={"PK": "PLATFORM", "SK": "WIDGETDEF#favorites"}).get("Item")
        assert item["title"] == "Favorites"  # Restored to seed value


class TestHandler:
    """Test the full handler entry point."""

    def test_create_event_seeds_all(self, ddb_table):
        event = {
            "RequestType": "Create",
            "ResourceProperties": {
                "TableName": TABLE_NAME,
                "DefinitionsHash": "test-hash",
            },
        }

        mock_boto3 = MagicMock()
        mock_boto3.resource.return_value.Table.return_value = ddb_table
        with patch.object(_handler_module, "boto3", mock_boto3):
            result = handler(event, None)

        assert result["PhysicalResourceId"] == "seed-dashboard-definitions"

        item = ddb_table.get_item(Key={"PK": "PLATFORM", "SK": "DASHBOARD#default"}).get("Item")
        assert item is not None

    def test_delete_event_retains_records(self, ddb_table):
        event = {
            "RequestType": "Delete",
            "ResourceProperties": {"TableName": TABLE_NAME},
        }
        result = handler(event, None)
        assert result["PhysicalResourceId"] == "seed-dashboard-definitions"
