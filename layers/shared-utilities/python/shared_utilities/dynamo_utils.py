"""DynamoDB utilities for Media Lake Lambda functions.

Provides common DynamoDB operations that every repository needs:
update expression building, batch operations, atomic counters, and key
stripping for defense-in-depth.

Usage:
    from shared_utilities.dynamo_utils import build_update_expression, batch_get
    from shared_utilities.dynamo_utils import strip_dynamo_keys

    expr, names, values = build_update_expression({"name": "New Name", "status": "active"})
    cleaned = strip_dynamo_keys(raw_item)
"""

import time
from decimal import Decimal
from typing import Any

import boto3

# DynamoDB single-table-design internal keys that must never reach API responses.
_DYNAMO_INTERNAL_KEYS: frozenset[str] = frozenset(
    {
        "PK",
        "SK",
        "GSI1PK",
        "GSI1SK",
        "GSI2PK",
        "GSI2SK",
        "GSI3PK",
        "GSI3SK",
        "GSI4PK",
        "GSI4SK",
        "GSI5PK",
        "GSI5SK",
        "entityType",
    }
)


def strip_dynamo_keys(
    item: dict[str, Any],
    extra_keys: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Remove DynamoDB internal keys from an item dict.

    Returns a new dict — original is not mutated.

    Args:
        item: Raw DynamoDB item dict.
        extra_keys: Additional keys to strip beyond the standard set.

    Returns:
        New dict with internal keys removed.
    """
    exclude = _DYNAMO_INTERNAL_KEYS | extra_keys if extra_keys else _DYNAMO_INTERNAL_KEYS
    return {k: v for k, v in item.items() if k not in exclude}


# Module-level DynamoDB resource, created on first use.
_dynamodb_resource: Any = None


def _get_dynamodb_resource() -> Any:
    """Get or create the module-level DynamoDB resource."""
    global _dynamodb_resource
    if _dynamodb_resource is None:
        _dynamodb_resource = boto3.resource("dynamodb")
    return _dynamodb_resource


def build_update_expression(
    updates: dict[str, Any],
    *,
    timestamp_field: str | None = "updatedAt",
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Build a DynamoDB UpdateExpression from a dict of field updates.

    Automatically handles reserved word conflicts with ExpressionAttributeNames
    and optionally adds an updatedAt timestamp.

    Args:
        updates: Dict of {field_name: value} to update.
        timestamp_field: Name of the timestamp field to auto-set, or None to skip.

    Returns:
        Tuple of (UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues).

    Example:
        expr, names, values = build_update_expression({"name": "New", "status": "active"})
        table.update_item(
            Key={"PK": pk, "SK": sk},
            UpdateExpression=expr,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    """
    from shared_utilities.time_utils import utc_iso

    if timestamp_field and timestamp_field not in updates:
        updates = {**updates, timestamp_field: utc_iso()}

    set_parts = []
    names: dict[str, str] = {}
    values: dict[str, Any] = {}

    for i, (field, value) in enumerate(updates.items()):
        name_key = f"#f{i}"
        value_key = f":v{i}"
        names[name_key] = field
        values[value_key] = safe_decimal(value) if isinstance(value, float) else value
        set_parts.append(f"{name_key} = {value_key}")

    expression = f"SET {', '.join(set_parts)}"
    return expression, names, values


def build_condition_not_exists(pk_name: str = "PK") -> dict[str, Any]:
    """Build a condition expression for create-if-not-exists.

    Args:
        pk_name: Partition key attribute name.

    Returns:
        Dict with ConditionExpression for use in put_item.
    """
    return {"ConditionExpression": f"attribute_not_exists({pk_name})"}


def conditional_put(
    table: Any,
    item: dict[str, Any],
    pk_name: str = "PK",
) -> bool:
    """Put an item only if it doesn't already exist.

    Args:
        table: DynamoDB Table resource.
        item: Item to put.
        pk_name: Partition key attribute name.

    Returns:
        True if item was created, False if it already existed.
    """
    try:
        table.put_item(
            Item=item,
            ConditionExpression=f"attribute_not_exists({pk_name})",
        )
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return False


def increment_counter(
    table: Any,
    pk: str,
    sk: str,
    field: str,
    amount: int = 1,
) -> int:
    """Atomically increment a counter field.

    Args:
        table: DynamoDB Table resource.
        pk: Partition key value.
        sk: Sort key value.
        field: Counter field name.
        amount: Amount to increment by.

    Returns:
        New counter value after increment.
    """
    response = table.update_item(
        Key={"PK": pk, "SK": sk},
        UpdateExpression="SET #field = if_not_exists(#field, :zero) + :amount",
        ExpressionAttributeNames={"#field": field},
        ExpressionAttributeValues={":amount": amount, ":zero": 0},
        ReturnValues="UPDATED_NEW",
    )
    return int(response["Attributes"][field])


def batch_get(
    table: Any,
    keys: list[dict[str, Any]],
    *,
    max_batch: int = 100,
    projection: str | None = None,
) -> list[dict[str, Any]]:
    """Batch get items with automatic chunking and retry for unprocessed keys.

    DynamoDB limits BatchGetItem to 100 keys per request.

    Args:
        table: DynamoDB Table resource.
        keys: List of key dicts (e.g., [{"PK": "...", "SK": "..."}]).
        max_batch: Maximum keys per batch (default 100, DynamoDB limit).
        projection: Optional ProjectionExpression.

    Returns:
        List of all retrieved items.
    """
    all_items: list[dict[str, Any]] = []
    table_name = table.table_name
    dynamodb = _get_dynamodb_resource()

    for i in range(0, len(keys), max_batch):
        chunk = keys[i : i + max_batch]
        request: dict[str, Any] = {"Keys": chunk}
        if projection:
            request["ProjectionExpression"] = projection

        response = dynamodb.batch_get_item(RequestItems={table_name: request})
        all_items.extend(response.get("Responses", {}).get(table_name, []))

        # Retry unprocessed keys with exponential backoff
        unprocessed = response.get("UnprocessedKeys", {}).get(table_name)
        retries = 0
        while unprocessed and retries < 3:
            time.sleep(0.1 * (2**retries))
            response = dynamodb.batch_get_item(RequestItems={table_name: unprocessed})
            all_items.extend(response.get("Responses", {}).get(table_name, []))
            unprocessed = response.get("UnprocessedKeys", {}).get(table_name)
            retries += 1

    return all_items


def batch_write(
    table: Any,
    items: list[dict[str, Any]],
    *,
    max_batch: int = 25,
) -> int:
    """Batch write items with automatic chunking and retry.

    DynamoDB limits BatchWriteItem to 25 items per request.

    Args:
        table: DynamoDB Table resource.
        items: List of items to put.
        max_batch: Maximum items per batch (default 25, DynamoDB limit).

    Returns:
        Total number of items written.
    """
    table_name = table.table_name
    dynamodb = _get_dynamodb_resource()
    written = 0

    for i in range(0, len(items), max_batch):
        chunk = items[i : i + max_batch]
        put_requests = [{"PutRequest": {"Item": item}} for item in chunk]

        response = dynamodb.batch_write_item(RequestItems={table_name: put_requests})
        written += len(chunk)

        # Retry unprocessed items
        unprocessed = response.get("UnprocessedItems", {}).get(table_name)
        retries = 0
        while unprocessed and retries < 3:
            time.sleep(0.1 * (2**retries))
            response = dynamodb.batch_write_item(RequestItems={table_name: unprocessed})
            unprocessed = response.get("UnprocessedItems", {}).get(table_name)
            retries += 1

    return written


def safe_decimal(value: int | float) -> Decimal:
    """Convert a number to Decimal for DynamoDB storage.

    Python floats can't be stored directly in DynamoDB. This converts
    them to Decimal with appropriate precision.

    Args:
        value: Number to convert.

    Returns:
        Decimal value safe for DynamoDB.
    """
    if isinstance(value, int):
        return Decimal(value)
    # Use string conversion to avoid float precision issues
    return Decimal(str(value))


def floats_to_decimal(value: Any) -> Any:
    """Recursively convert every ``float`` in a nested structure to ``Decimal``.

    boto3 refuses to serialize Python floats ("Float types are not supported"),
    and it raises on the FIRST one it meets — arbitrarily deep inside a list of
    maps. Anything assembled from external JSON (node manifests, config schemas,
    field defaults) can therefore blow up a ``put_item`` on a single fractional
    default, so pass the whole item through this before writing.

    ``bool`` is deliberately left alone: it is a subclass of ``int`` and must
    stay a DynamoDB BOOL.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return safe_decimal(value)
    if isinstance(value, dict):
        return {k: floats_to_decimal(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [floats_to_decimal(v) for v in value]
    return value
