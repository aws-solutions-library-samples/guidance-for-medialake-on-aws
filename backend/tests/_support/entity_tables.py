"""The two entity tables, for moto-backed tests — one definition for every suite.

Before the two-table layout, each test module created its own single entities table
with its own idea of the indexes. That is how a test suite ends up green against a
table shape production never had. This module builds both tables from the index
definitions in :mod:`shared_utilities.entity_keys`, which the CDK stack also reads,
so a test table is the production table by construction.

Usage::

    with mock_aws():
        tables = create_entity_tables(monkeypatch)
        tables.data.put_item(...)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import boto3

from shared_utilities import entity_keys

DATA_TABLE_NAME = "test-entities-data"
CONTROL_TABLE_NAME = "test-entities-control"


@dataclass(frozen=True)
class EntityTables:
    data: Any
    control: Any


def _create(
    dynamodb: Any, name: str, indexes: tuple[tuple[str, str, str], ...], *, ttl: bool
) -> Any:
    attributes = {"PK", "SK"}
    gsis = []
    for index_name, pk_attr, sk_attr in indexes:
        attributes.update((pk_attr, sk_attr))
        gsis.append(
            {
                "IndexName": index_name,
                "KeySchema": [
                    {"AttributeName": pk_attr, "KeyType": "HASH"},
                    {"AttributeName": sk_attr, "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        )
    table = dynamodb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": a, "AttributeType": "S"} for a in sorted(attributes)
        ],
        GlobalSecondaryIndexes=gsis,
        BillingMode="PAY_PER_REQUEST",
    )
    if ttl:
        boto3.client("dynamodb", region_name="us-east-1").update_time_to_live(
            TableName=name, TimeToLiveSpecification={"Enabled": True, "AttributeName": "ttl"}
        )
    return table


def create_entity_tables(monkeypatch: Any) -> EntityTables:
    """Create both tables inside an active ``mock_aws()`` and point the env at them."""
    monkeypatch.setenv(entity_keys.DATA_TABLE_ENV, DATA_TABLE_NAME)
    monkeypatch.setenv(entity_keys.CONTROL_TABLE_ENV, CONTROL_TABLE_NAME)
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    data = _create(dynamodb, DATA_TABLE_NAME, entity_keys.DATA_INDEXES, ttl=False)
    control = _create(dynamodb, CONTROL_TABLE_NAME, entity_keys.CONTROL_INDEXES, ttl=True)
    return EntityTables(data=data, control=control)


def partition(table: Any, pk: str) -> list[dict[str, Any]]:
    """Every row in one partition, in sort-key order — the usual test assertion."""
    from boto3.dynamodb.conditions import Key

    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("PK").eq(pk), "ConsistentRead": True}
    while True:
        page = table.query(**kwargs)
        items.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def seed_core(table_name: str, tenant_id: str, entity_id: str, **fields: Any) -> None:
    """Make *entity_id* exist (an active ``CORE`` row), for tests that write to it.

    Every entity write checks the entity's lifecycle, so a test that attaches a
    face or evidence to an entity it never created now has to create it.
    """
    from shared_utilities import entity_keys

    boto3.resource("dynamodb", region_name="us-east-1").Table(table_name).put_item(
        Item={
            "PK": entity_keys.entity_pk(tenant_id, entity_id),
            "SK": entity_keys.CORE,
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "status": "active",
            "core_version": 1,
            **fields,
        }
    )
