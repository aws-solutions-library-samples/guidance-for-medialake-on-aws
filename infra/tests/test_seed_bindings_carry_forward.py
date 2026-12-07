"""Seeded system bindings reach a projection that already has activated revisions."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_HANDLER = (
    Path(__file__).resolve().parents[1] / "custom_resources" / "seed_search_profile" / "handler.py"
)


@pytest.fixture(scope="module")
def seed_module():
    spec = importlib.util.spec_from_file_location("seed_search_profile_carry", _HANDLER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        yield ddb.create_table(
            TableName="search-config",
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


def _activated(table, revision: int, bindings: list[dict]) -> None:
    table.put_item(
        Item={
            "PK": "TENANT#t1",
            "SK": f"BINDINGPROJECTION#asset#{revision:06d}",
            "projection": "asset",
            "revision": revision,
            "manifest_hash": f"block-publish:x-{revision}",
            "bindings": bindings,
        }
    )


def _latest(table) -> dict:
    items = table.query(
        KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
        ExpressionAttributeValues={":pk": "TENANT#t1", ":sk": "BINDINGPROJECTION#asset#"},
        ScanIndexForward=False,
        Limit=1,
    )["Items"]
    return items[0]


def test_missing_system_bindings_are_appended_as_a_new_revision(seed_module, table):
    tenant_field = {"field_id": "fld-tenant-x", "operations": {"filter": "metadata.x"}}
    # An activation re-binds a system field differently; it must keep its version.
    overridden = {"field_id": "asset.status", "operations": {"filter": "status_override"}}
    _activated(table, 5, [tenant_field, overridden])

    status = seed_module._carry_seed_bindings_forward(table, "t1", "asset")

    assert status.startswith("carried_")
    latest = _latest(table)
    assert int(latest["revision"]) == 6
    by_id = {b["field_id"]: b for b in latest["bindings"]}
    assert "asset.generatedByProvider" in by_id and "asset.origin" in by_id
    assert by_id["fld-tenant-x"] == tenant_field
    assert by_id["asset.status"]["operations"] == {"filter": "status_override"}
    # Revision 5 is untouched.
    rev5 = table.get_item(Key={"PK": "TENANT#t1", "SK": "BINDINGPROJECTION#asset#000005"})["Item"]
    assert [b["field_id"] for b in rev5["bindings"]] == ["fld-tenant-x", "asset.status"]


def test_a_current_projection_gets_no_new_revision(seed_module, table):
    _activated(table, 2, seed_module._bindings_item("t1", "asset")["bindings"])
    assert seed_module._carry_seed_bindings_forward(table, "t1", "asset") == "current"
    assert int(_latest(table)["revision"]) == 2


def test_a_seed_only_projection_is_left_to_the_seed_refresh(seed_module, table):
    table.put_item(Item=seed_module._bindings_item("t1", "asset"))
    assert seed_module._carry_seed_bindings_forward(table, "t1", "asset") == "seed_is_latest"


def test_a_binding_on_a_retired_physical_field_is_retargeted(seed_module, table):
    """`asset.entities` once pointed at `linked_entity_ids`, which nothing writes now. Carrying
    it forward unchanged would keep answering every entity filter with nothing."""
    stale = {
        "field_id": "asset.entities",
        "mapping_type": "keyword",
        "logical_name": "Entities",
        "operations": {"facet": "linked_entity_ids", "filter": "linked_entity_ids"},
    }
    # An activation that rebinds a system field ELSEWHERE on purpose is not retargeted.
    overridden = {"field_id": "asset.status", "operations": {"filter": "status_override"}}
    _activated(table, 3, [stale, overridden])

    status = seed_module._carry_seed_bindings_forward(table, "t1", "asset")

    assert status.endswith("_retargeted_1"), status
    by_id = {b["field_id"]: b for b in _latest(table)["bindings"]}
    assert by_id["asset.entities"]["operations"]["filter"] == "entity_ids"
    assert by_id["asset.status"]["operations"] == {"filter": "status_override"}
    # Position is kept: the retargeted binding did not move to the end.
    assert [b["field_id"] for b in _latest(table)["bindings"]][:2] == [
        "asset.entities",
        "asset.status",
    ]
