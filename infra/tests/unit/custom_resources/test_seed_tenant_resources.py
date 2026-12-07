"""Unit tests for the tenant-resources deploy seed custom resource handler.

Drives the REAL handler (``infra/custom_resources/seed_tenant_resources``)
against moto DynamoDB, proving:

* Create seeds the ``default`` tenant's CONFIG row (with the required ``name``),
  collection types, and records the applied definitions-hash marker.
* Update with a CHANGED hash reconciles every OTHER provisioned tenant
  (force-overwriting the platform SYSTEM rows) WITHOUT clobbering an
  authoritative tenant name, and records the per-tenant marker so an unchanged
  tenant is a no-op next time.
* Delete is a safe no-op.

The seeded DATA shape is owned by the shared registry
(``shared_utilities.system_config_seeds``); this test proves the deploy-time
orchestration around it.
"""

import importlib.util
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_SHARED_UTILS = (
    Path(__file__).parent.parent.parent.parent.parent / "layers" / "shared-utilities" / "python"
)
if str(_SHARED_UTILS) not in sys.path:
    sys.path.insert(0, str(_SHARED_UTILS))

_HANDLER = (
    Path(__file__).parent.parent.parent.parent
    / "custom_resources"
    / "seed_tenant_resources"
    / "handler.py"
)


def _load_handler():
    spec = importlib.util.spec_from_file_location("_seed_tenant_resources_handler", _HANDLER)
    module = importlib.util.module_from_spec(spec)
    sys.modules["_seed_tenant_resources_handler"] = module
    spec.loader.exec_module(module)
    return module


def _create_table(name: str = "cfg"):
    # Use a region-less resource so the table is created in the SAME ambient
    # region the handler's region-less ``boto3.resource("dynamodb")`` resolves to
    # (the deploy Lambda inherits AWS_REGION at runtime; the ambient region here
    # may be us-west-2, not us-east-1). Pinning a region here would create the
    # table where the handler never looks → spurious ResourceNotFound.
    ddb = boto3.resource("dynamodb")
    return ddb.create_table(
        TableName=name,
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


def _props(hash_="h1"):
    return {"DefaultTenantId": "default", "DefinitionsHash": hash_, "CONFIG_TABLE_NAME": "cfg"}


@mock_aws
def test_create_seeds_default_tenant_and_marker():
    table = _create_table()
    handler = _load_handler()

    handler.handler({"RequestType": "Create", "ResourceProperties": _props()}, None)

    row = table.get_item(Key={"PK": "TENANT#default", "SK": "CONFIG"}).get("Item")
    assert row is not None
    assert row["name"] == "Default Organization"
    assert row["is_default"] is True
    marker = table.get_item(Key={"PK": "TENANT#default#RESOURCE_SEED", "SK": "MARKER"}).get("Item")
    assert marker["applied_hash"] == "h1"
    ct = table.get_item(
        Key={"PK": "TENANT#default#SYSTEM", "SK": "COLLTYPE#ct-system-general"}
    ).get("Item")
    assert ct is not None and ct["is_system"] is True


@mock_aws
def test_update_reconciles_existing_tenant_without_clobbering_name():
    table = _create_table()
    handler = _load_handler()
    handler.handler({"RequestType": "Create", "ResourceProperties": _props("h1")}, None)

    # A tenant provisioned before a definitions change (authoritative name, no
    # collection types yet).
    table.put_item(
        Item={
            "PK": "TENANT#t-old",
            "SK": "CONFIG",
            "entity_type": "TENANT",
            "tenant_id": "t-old",
            "name": "Old Co",
        }
    )

    handler.handler({"RequestType": "Update", "ResourceProperties": _props("h2")}, None)

    old = table.get_item(Key={"PK": "TENANT#t-old", "SK": "CONFIG"}).get("Item")
    assert old["name"] == "Old Co", "reconcile clobbered the tenant's authoritative name"
    assert "feature_flags" in old, "default flags not backfilled on reconcile"
    ct = table.get_item(Key={"PK": "TENANT#t-old#SYSTEM", "SK": "COLLTYPE#ct-system-general"}).get(
        "Item"
    )
    assert ct is not None, "collection types not reconciled onto pre-existing tenant"
    marker = table.get_item(Key={"PK": "TENANT#t-old#RESOURCE_SEED", "SK": "MARKER"}).get("Item")
    assert marker["applied_hash"] == "h2"


@mock_aws
def test_reconcile_is_noop_when_hash_unchanged():
    table = _create_table()
    handler = _load_handler()
    handler.handler({"RequestType": "Create", "ResourceProperties": _props("h1")}, None)
    table.put_item(
        Item={
            "PK": "TENANT#t-old",
            "SK": "CONFIG",
            "entity_type": "TENANT",
            "tenant_id": "t-old",
            "name": "Old Co",
        }
    )
    # Mark t-old already at h2, then Update at h2 → must skip it.
    table.put_item(
        Item={
            "PK": "TENANT#t-old#RESOURCE_SEED",
            "SK": "MARKER",
            "applied_hash": "h2",
        }
    )
    handler.handler({"RequestType": "Update", "ResourceProperties": _props("h2")}, None)

    # Skipped → no collection types written for t-old.
    ct = table.get_item(Key={"PK": "TENANT#t-old#SYSTEM", "SK": "COLLTYPE#ct-system-general"}).get(
        "Item"
    )
    assert ct is None


@mock_aws
def test_missing_config_table_raises():
    _create_table()
    handler = _load_handler()
    with pytest.raises(RuntimeError):
        handler.handler(
            {"RequestType": "Create", "ResourceProperties": {"DefaultTenantId": "default"}},
            None,
        )


@mock_aws
def test_delete_is_noop():
    _create_table()
    handler = _load_handler()
    result = handler.handler({"RequestType": "Delete", "ResourceProperties": _props()}, None)
    assert result["PhysicalResourceId"] == "seed-tenant-resources-default"
