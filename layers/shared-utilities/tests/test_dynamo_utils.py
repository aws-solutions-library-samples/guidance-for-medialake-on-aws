"""Tests for dynamo_utils module — update expression builder, lazy table, batch ops.

Uses moto for DynamoDB mocking.
"""

from __future__ import annotations

from decimal import Decimal

import boto3
import pytest
from moto import mock_aws
from shared_utilities.dynamo_utils import (
    batch_get,
    batch_write,
    build_condition_not_exists,
    build_update_expression,
    conditional_put,
    floats_to_decimal,
    increment_counter,
    safe_decimal,
)


@pytest.fixture(autouse=True)
def _reset_dynamo_cache():
    """Reset module-level caches between tests."""
    import shared_utilities.dynamo_utils as du

    du._dynamodb_resource = None
    yield
    du._dynamodb_resource = None


class TestBuildUpdateExpression:
    """Test DynamoDB update expression builder."""

    def test_single_field(self):
        expr, names, values = build_update_expression({"name": "New"}, timestamp_field=None)
        assert "SET" in expr
        assert "#f0" in names
        assert names["#f0"] == "name"
        assert values[":v0"] == "New"

    def test_multiple_fields(self):
        _expr, names, values = build_update_expression(
            {"name": "A", "status": "active"}, timestamp_field=None
        )
        assert len(names) == 2
        assert len(values) == 2

    def test_auto_timestamp(self):
        _expr, names, _values = build_update_expression({"name": "A"})
        field_names = list(names.values())
        assert "updatedAt" in field_names

    def test_no_timestamp(self):
        _expr, names, _values = build_update_expression({"name": "A"}, timestamp_field=None)
        field_names = list(names.values())
        assert "updatedAt" not in field_names

    def test_float_converted_to_decimal(self):
        _, _, values = build_update_expression({"score": 3.14}, timestamp_field=None)
        assert isinstance(values[":v0"], Decimal)


class TestBuildConditionNotExists:
    """Test condition expression builder."""

    def test_default_pk(self):
        result = build_condition_not_exists()
        assert result["ConditionExpression"] == "attribute_not_exists(PK)"

    def test_custom_pk(self):
        result = build_condition_not_exists("id")
        assert result["ConditionExpression"] == "attribute_not_exists(id)"


class TestFloatsToDecimal:
    """Recursive float -> Decimal coercion for DynamoDB writes.

    boto3 raises on the FIRST float it meets, arbitrarily deep in the item, so a
    single fractional default sourced from JSON (a node manifest field default)
    is enough to fail a whole put_item.
    """

    def test_bare_float(self):
        assert floats_to_decimal(8.9) == Decimal("8.9")

    def test_int_stays_int(self):
        result = floats_to_decimal(5)
        assert result == 5
        assert isinstance(result, int)

    def test_bool_is_not_treated_as_number(self):
        """bool subclasses int — it must stay a DynamoDB BOOL, not become 1/0."""
        result = floats_to_decimal({"a": True, "b": False})
        assert result == {"a": True, "b": False}
        assert isinstance(result["a"], bool)
        assert isinstance(result["b"], bool)

    def test_nested_list_of_maps(self):
        assert floats_to_decimal({"x": [1, 2.5, {"y": 3.25}]}) == {
            "x": [1, Decimal("2.5"), {"y": Decimal("3.25")}]
        }

    def test_strings_and_none_untouched(self):
        assert floats_to_decimal({"s": "text", "n": None}) == {"s": "text", "n": None}

    def test_precision_is_preserved_via_str(self):
        assert floats_to_decimal(0.1) == Decimal("0.1")

    def test_boto3_can_serialize_the_result(self):
        from boto3.dynamodb.types import TypeSerializer

        item = {"fields": [{"name": "max_deep_megapixels", "default_value": 8.9, "min": 0.1}]}
        with pytest.raises(TypeError, match="Float types are not supported"):
            TypeSerializer().serialize(item)
        # Converted, the same structure serializes cleanly.
        TypeSerializer().serialize(floats_to_decimal(item))


class TestSafeDecimal:
    """Test safe_decimal conversion."""

    def test_int_to_decimal(self):
        assert safe_decimal(42) == Decimal(42)

    def test_float_to_decimal(self):
        result = safe_decimal(3.14)
        assert isinstance(result, Decimal)
        assert result == Decimal("3.14")

    def test_zero(self):
        assert safe_decimal(0) == Decimal(0)


# ---------------------------------------------------------------------------
# Moto integration tests
# ---------------------------------------------------------------------------


def _create_test_table(table_name: str = "test-table"):
    """Create a DynamoDB table for testing."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.create_table(
        TableName=table_name,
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
    return table


@mock_aws
class TestConditionalPut:
    """Test conditional_put with moto."""

    def test_creates_new_item(self):
        table = _create_test_table()
        item = {"PK": "pk-1", "SK": "sk-1", "data": "hello"}
        assert conditional_put(table, item) is True

    def test_returns_false_for_existing(self):
        table = _create_test_table()
        item = {"PK": "pk-1", "SK": "sk-1", "data": "hello"}
        conditional_put(table, item)
        assert conditional_put(table, item) is False


@mock_aws
class TestIncrementCounter:
    """Test atomic counter increment with moto."""

    def test_increment_new_field(self):
        table = _create_test_table()
        table.put_item(Item={"PK": "pk-1", "SK": "sk-1"})
        result = increment_counter(table, "pk-1", "sk-1", "views")
        assert result == 1

    def test_increment_existing_field(self):
        table = _create_test_table()
        table.put_item(Item={"PK": "pk-1", "SK": "sk-1", "views": 5})
        result = increment_counter(table, "pk-1", "sk-1", "views", amount=3)
        assert result == 8


@mock_aws
class TestBatchWrite:
    """Test batch_write with moto."""

    def test_writes_items(self):
        table = _create_test_table()
        items = [{"PK": f"pk-{i}", "SK": "sk", "data": f"val-{i}"} for i in range(5)]
        written = batch_write(table, items)
        assert written == 5

    def test_empty_list(self):
        table = _create_test_table()
        assert batch_write(table, []) == 0


@mock_aws
class TestBatchGet:
    """Test batch_get with moto."""

    def test_gets_items(self):
        table = _create_test_table()
        for i in range(3):
            table.put_item(Item={"PK": f"pk-{i}", "SK": "sk", "val": f"v{i}"})
        keys = [{"PK": f"pk-{i}", "SK": "sk"} for i in range(3)]
        results = batch_get(table, keys)
        assert len(results) == 3

    def test_empty_keys(self):
        table = _create_test_table()
        assert batch_get(table, []) == []
