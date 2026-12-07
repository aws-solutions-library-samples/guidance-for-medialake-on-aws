"""Unit tests for the tenant seed registry framework and built-in providers.

Uses moto DynamoDB so the PER_TENANT providers' real DynamoDB writes are
exercised (item shapes, conditional idempotency, force overwrite), and asserts
the registry orchestration + delegation posture seeding.
"""

from __future__ import annotations

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

from shared_utilities import system_config_seeds as scs
from shared_utilities.system_seed_registry import (
    SeedContext,
    SeedStrategy,
    iter_seed_providers,
    registered_seed_resources,
    registry_definitions_hash,
    seed_tenant,
)

CONFIG_TABLE = "test-seed-config"


def _create_table(name: str):
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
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


class _RecordingDelegationWriter:
    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, tenant_id, capability, posture, forced_value=None):
        self.calls.append((tenant_id, capability, posture))


def _noop_writer(tenant_id, capability, posture, forced_value=None):
    """Default writer for create-path tests: production always supplies one."""


def _ctx(
    table, *, tenant_id="t-new", is_default=False, force=False, writer=_noop_writer
):
    return SeedContext(
        tenant_id=tenant_id,
        is_default=is_default,
        force=force,
        tables={"CONFIG_TABLE_NAME": table},
        delegation_writer=writer,
    )


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def test_all_builtin_providers_registered():
    resources = registered_seed_resources()
    for expected in (
        "tenant-config",
        "collection-types",
        "schemas",
        "prompts",
        "templates",
        "node-presets",
    ):
        assert expected in resources, f"{expected} provider not registered"


def test_definitions_hash_is_stable_and_changes_with_data(monkeypatch):
    first = registry_definitions_hash()
    assert first == registry_definitions_hash()  # deterministic

    # Mutating a provider's shipped data changes the hash.
    original = scs.SYSTEM_COLLECTION_TYPES
    monkeypatch.setattr(scs, "SYSTEM_COLLECTION_TYPES", (*original, {"id": "ct-x", "name": "X"}))
    # The provider reads the module-level tuple at fingerprint time.
    assert registry_definitions_hash() != first


def test_strategies_are_valid():
    for provider in iter_seed_providers():
        assert isinstance(provider.strategy, SeedStrategy)


# ---------------------------------------------------------------------------
# PER_TENANT providers (real writes)
# ---------------------------------------------------------------------------


@mock_aws
def test_seed_tenant_writes_config_and_collection_types():
    table = _create_table(CONFIG_TABLE)
    writer = _RecordingDelegationWriter()

    written = seed_tenant(_ctx(table, writer=writer))

    assert written["tenant-config"] == ["TENANT#t-new/CONFIG"]
    assert set(written["collection-types"]) == {
        "ct-system-general",
        "ct-system-project",
        "ct-system-archive",
    }

    cfg = table.get_item(Key={"PK": "TENANT#t-new", "SK": "CONFIG"}).get("Item")
    assert cfg["feature_flags"]["semantic_search"] is True
    assert cfg["is_default"] is False
    # ``Tenant.name`` is a required model field — the seed must always write one.
    assert cfg.get("name"), "seeded CONFIG row is missing the required 'name' field"

    ct = table.get_item(
        Key={"PK": "TENANT#t-new#SYSTEM", "SK": "COLLTYPE#ct-system-general"}
    ).get("Item")
    assert ct["is_system"] is True
    assert ct["allowed_item_types"] == ["image", "video", "audio", "document", "other"]


@mock_aws
def test_default_tenant_seed_carries_required_name():
    """Regression: the default tenant is seeded ONLY here, so the required
    ``Tenant.name`` field must be present or ``get_tenant('default')`` fails
    model validation (create path and reconcile path)."""
    table = _create_table(CONFIG_TABLE)

    # Create path.
    seed_tenant(_ctx(table, tenant_id="default", is_default=True))
    row = table.get_item(Key={"PK": "TENANT#default", "SK": "CONFIG"}).get("Item")
    assert row["name"] == "Default Organization"
    assert row["is_default"] is True

    # Reconcile path on a wiped table must also produce a named row.
    table2 = _create_table(CONFIG_TABLE + "-2")
    seed_tenant(_ctx(table2, tenant_id="default", is_default=True, force=True))
    row2 = table2.get_item(Key={"PK": "TENANT#default", "SK": "CONFIG"}).get("Item")
    assert row2["name"] == "Default Organization"


@mock_aws
def test_reconcile_does_not_clobber_existing_name():
    """A tenant/admin-set name must survive a force reconcile."""
    table = _create_table(CONFIG_TABLE)
    seed_tenant(_ctx(table, tenant_id="t-named"))
    table.update_item(
        Key={"PK": "TENANT#t-named", "SK": "CONFIG"},
        UpdateExpression="SET #n = :n",
        ExpressionAttributeNames={"#n": "name"},
        ExpressionAttributeValues={":n": "Acme Corp"},
    )

    seed_tenant(_ctx(table, tenant_id="t-named", force=True))

    row = table.get_item(Key={"PK": "TENANT#t-named", "SK": "CONFIG"}).get("Item")
    assert row["name"] == "Acme Corp", "reconcile clobbered an authoritative tenant name"


@mock_aws
def test_seed_is_create_only_and_idempotent():
    table = _create_table(CONFIG_TABLE)
    seed_tenant(_ctx(table))

    # A tenant edit that must NOT be clobbered by a re-seed.
    table.update_item(
        Key={"PK": "TENANT#t-new", "SK": "CONFIG"},
        UpdateExpression="SET feature_flags.semantic_search = :v",
        ExpressionAttributeValues={":v": False},
    )
    seed_tenant(_ctx(table))  # redelivery

    cfg = table.get_item(Key={"PK": "TENANT#t-new", "SK": "CONFIG"}).get("Item")
    assert cfg["feature_flags"]["semantic_search"] is False, "re-seed clobbered a tenant edit"


@mock_aws
def test_delegation_postures_written_for_non_default():
    table = _create_table(CONFIG_TABLE)
    writer = _RecordingDelegationWriter()

    seed_tenant(_ctx(table, writer=writer))

    caps = {c[1]: c[2] for c in writer.calls}
    assert caps["features"] == "delegated"
    assert caps["collection_types"] == "delegated"
    assert caps["schemas"] == "reserved"
    assert caps["prompts"] == "reserved"


@mock_aws
def test_default_tenant_gets_no_delegation_postures():
    table = _create_table(CONFIG_TABLE)
    writer = _RecordingDelegationWriter()

    seed_tenant(_ctx(table, tenant_id="default", is_default=True, writer=writer))

    assert writer.calls == [], "default tenant must not get delegation postures"
    cfg = table.get_item(Key={"PK": "TENANT#default", "SK": "CONFIG"}).get("Item")
    assert cfg["is_default"] is True


@mock_aws
def test_reconcile_requires_force():
    from shared_utilities.system_seed_registry import reconcile_tenant

    table = _create_table(CONFIG_TABLE)
    with pytest.raises(ValueError):
        reconcile_tenant(_ctx(table, force=False))


@mock_aws
def test_create_path_non_default_without_writer_fails_loud():
    """A NEW non-default tenant must not be seeded without a delegation writer:
    it would be left ungoverned (no postures). Raise rather than silently skip,
    so the provisioning worker's retry/DLQ contract applies."""
    table = _create_table(CONFIG_TABLE)
    with pytest.raises(RuntimeError, match="delegation_writer is required"):
        seed_tenant(_ctx(table, tenant_id="t-nowriter", force=False, writer=None))


@mock_aws
def test_reconcile_without_writer_is_intentional_noop_for_postures():
    """Reconcile (force=True) deliberately does NOT write postures — they are
    admin-authored governance and the writer is an upsert that would clobber
    them. A missing writer on reconcile must therefore be a silent no-op, and
    the resource rows must still be re-applied."""
    table = _create_table(CONFIG_TABLE)
    # Simulate a platform admin having reserved 'features' after provisioning.
    table.put_item(
        Item={
            "PK": "TENANT#t-gov",
            "SK": "DELEGATION#features",
            "type": "DELEGATION_CONTROL",
            "tenant_id": "t-gov",
            "capability": "features",
            "posture": "reserved",
        }
    )

    seed_tenant(_ctx(table, tenant_id="t-gov", force=True, writer=None))  # must not raise

    # Admin-set posture preserved (not clobbered back to 'delegated').
    row = table.get_item(Key={"PK": "TENANT#t-gov", "SK": "DELEGATION#features"}).get("Item")
    assert row["posture"] == "reserved"
    # Resource rows still reconciled.
    ct = table.get_item(
        Key={"PK": "TENANT#t-gov#SYSTEM", "SK": "COLLTYPE#ct-system-general"}
    ).get("Item")
    assert ct is not None


@mock_aws
def test_default_tenant_without_writer_is_fine():
    """The default tenant never gets postures, so no writer is needed for it
    (this is the deploy CR's Create path)."""
    table = _create_table(CONFIG_TABLE)
    seed_tenant(_ctx(table, tenant_id="default", is_default=True, force=False, writer=None))
    assert table.get_item(Key={"PK": "TENANT#default", "SK": "CONFIG"}).get("Item") is not None


@mock_aws
def test_create_path_backfills_missing_default_members_on_existing_row():
    """Create-path (force=False) must backfill default flag/limit MEMBERS that
    the tenants-service create request did not carry, while preserving any
    value it did set — same per-member semantics as reconcile.

    Regression: the old create path used a whole-map ``if_not_exists`` which
    was a no-op whenever the tenants service had already written the map
    (which it always does), so a new tenant never received defaults absent
    from the create request.
    """
    table = _create_table(CONFIG_TABLE)
    # Simulate the tenants service having written the CONFIG row FIRST with a
    # PARTIAL feature_flags map (only one flag, set to a non-default value).
    table.put_item(
        Item={
            "PK": "TENANT#t-partial",
            "SK": "CONFIG",
            "entity_type": "TENANT",
            "tenant_id": "t-partial",
            "name": "Partial Co",
            "status": "active",
            "is_default": False,
            "feature_flags": {"api_keys": False},
            "limits": {"max_users": 7},
            "branding": {},
        }
    )

    seed_tenant(_ctx(table, tenant_id="t-partial", force=False))

    row = table.get_item(Key={"PK": "TENANT#t-partial", "SK": "CONFIG"}).get("Item")
    # Missing defaults backfilled.
    assert row["feature_flags"]["semantic_search"] is True
    assert row["feature_flags"]["workflow_canvas"] is True
    assert row["limits"]["max_storage_gb"] == 100
    # Tenant-supplied values preserved (not clobbered back to defaults).
    assert row["feature_flags"]["api_keys"] is False
    assert row["limits"]["max_users"] == 7
    # Authoritative name preserved.
    assert row["name"] == "Partial Co"


@mock_aws
def test_all_three_collection_types_created(monkeypatch):
    """Create-only guard must allow every distinct COLLTYPE# under the shared
    tenant SYSTEM partition (not just the first)."""
    table = _create_table(CONFIG_TABLE)
    seed_tenant(_ctx(table))

    items = table.query(
        KeyConditionExpression=Key("PK").eq("TENANT#t-new#SYSTEM")
    )["Items"]
    ct_ids = sorted(i["id"] for i in items)
    assert ct_ids == ["ct-system-archive", "ct-system-general", "ct-system-project"]


@mock_aws
def test_reconcile_backfills_new_default_members_without_clobbering(monkeypatch):
    """A force reconcile must add newly shipped default flags/limits to an
    existing tenant while preserving any tenant-set member value (Finding 1)."""
    table = _create_table(CONFIG_TABLE)
    seed_tenant(_ctx(table, tenant_id="t-recon"))

    # Tenant turns OFF an existing default flag — this edit must survive reconcile.
    table.update_item(
        Key={"PK": "TENANT#t-recon", "SK": "CONFIG"},
        UpdateExpression="SET feature_flags.semantic_search = :v",
        ExpressionAttributeValues={":v": False},
    )

    # Ship a NEW default flag and a NEW default limit, then force reconcile.
    monkeypatch.setattr(
        scs, "DEFAULT_FEATURE_FLAGS", {**scs.DEFAULT_FEATURE_FLAGS, "new_capability": True}
    )
    monkeypatch.setattr(scs, "DEFAULT_LIMITS", {**scs.DEFAULT_LIMITS, "max_widgets": 5})

    seed_tenant(_ctx(table, tenant_id="t-recon", force=True))

    row = table.get_item(Key={"PK": "TENANT#t-recon", "SK": "CONFIG"}).get("Item")
    # New defaults backfilled.
    assert row["feature_flags"]["new_capability"] is True
    assert row["limits"]["max_widgets"] == 5
    # Tenant edit preserved (not clobbered back to the default True).
    assert row["feature_flags"]["semantic_search"] is False
