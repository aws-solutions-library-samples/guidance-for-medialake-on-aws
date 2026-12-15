"""``content_index_store``: the ``CONTENTINDEX`` rows in the owner's table.

Covers the key (one Query per family, outside the tenant's partition), the round trip of
every attribute, the conditional write that makes the row a write counter, the tombstone
rule that lets an erasure repeat but never lets a stale run write over it, and the
sweep list that skips tombstoned tenants.

moto, because the conditional write IS the behaviour: a stubbed table would assert the
expression string rather than that the condition holds.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws
from shared_utilities.content_index_store import (
    ROW_ENTITY_TYPE,
    DynamoContentIndexStore,
    row_from_item,
    row_to_item,
)
from shared_utilities.content_mapping import Family
from shared_utilities.tenant_index import (
    ContentIndexRow,
    IndexState,
    PathState,
    RowConflictError,
    row_partition,
)

TABLE = "ml-test-assets"
T = "tnt_3f9c2a71b0d84e6a"
U = "tnt_00112233445566aa"


@pytest.fixture
def table():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
            TableName=TABLE,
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
        yield dynamodb.Table(TABLE)


@pytest.fixture
def store(table):
    return DynamoContentIndexStore(TABLE, Family.ASSETS, table=table)


# ---------------------------------------------------------------------------
# The key
# ---------------------------------------------------------------------------


def test_the_partition_is_the_family_and_the_sort_key_the_bare_tenant(store, table) -> None:
    store.put(ContentIndexRow(tenant=T))
    item = table.get_item(Key={"PK": row_partition(Family.ASSETS), "SK": T})["Item"]
    assert item["PK"] == "CONTENTINDEX#assets"
    assert item["SK"] == T
    assert item["entity_type"] == ROW_ENTITY_TYPE


def test_the_key_lies_outside_the_tenants_own_partition(store) -> None:
    """So a tenant erasure that deletes ``TENANT#{t}`` never removes the tombstone."""
    assert not row_partition(Family.ASSETS).startswith("TENANT#")
    assert T not in row_partition(Family.ASSETS)


def test_each_family_has_its_own_partition(table) -> None:
    assets = DynamoContentIndexStore(TABLE, Family.ASSETS, table=table)
    entities = DynamoContentIndexStore(TABLE, "entities", table=table)
    assets.put(ContentIndexRow(tenant=T, state=IndexState.ACTIVE))
    entities.put(ContentIndexRow(tenant=T, state=IndexState.TOMBSTONED))
    assert assets.get(T).state is IndexState.ACTIVE
    assert entities.get(T).state is IndexState.TOMBSTONED


# ---------------------------------------------------------------------------
# The round trip
# ---------------------------------------------------------------------------


def test_every_row_attribute_survives_the_round_trip(store) -> None:
    row = ContentIndexRow(
        tenant=T,
        state=IndexState.ACTIVE,
        physical_index="assets_tnt_3f9c2a71b0d84e6a_r001",
        rebuild_from="assets_tnt_3f9c2a71b0d84e6a_r001",
        ledger_revisions={"descriptive.base": 4},
        ext_versions={"descriptive.base": 2},
        paths={"metadata.descriptive.base.title": PathState.BACKFILLING},
        tasks={"descriptive.base": "node:1"},
        baseline_revision=1,
        last_run_at="2026-11-13T00:00:00Z",
        error="descriptive.base: refused",
    )
    written = store.put(row)
    read = store.get(T)
    assert read == written
    assert read.ledger_revisions == {"descriptive.base": 4}
    assert read.ext_versions == {"descriptive.base": 2}
    assert read.paths == {"metadata.descriptive.base.title": PathState.BACKFILLING}
    assert read.tasks == {"descriptive.base": "node:1"}
    assert read.rebuild_from == "assets_tnt_3f9c2a71b0d84e6a_r001"
    assert read.baseline_revision == 1
    assert read.error == "descriptive.base: refused"


def test_an_absent_rebuild_from_is_left_out_rather_than_written_null(store, table) -> None:
    store.put(ContentIndexRow(tenant=T))
    item = table.get_item(Key={"PK": row_partition(Family.ASSETS), "SK": T})["Item"]
    assert "rebuildFrom" not in item
    assert store.get(T).rebuild_from is None


def test_a_missing_row_reads_as_none(store) -> None:
    assert store.get(T) is None


def test_an_unknown_state_reads_as_provisioning_never_active() -> None:
    """Provisioning parks writes; reading an unknown state as active would let writes
    through as if the index were ready."""
    row = row_from_item({"SK": T, "state": "something-new"})
    assert row.state is IndexState.PROVISIONING


def test_an_unknown_path_state_is_dropped_rather_than_guessed() -> None:
    row = row_from_item({"SK": T, "paths": {"a": "ready", "b": "half-done"}})
    assert row.paths == {"a": PathState.READY}


def test_an_item_with_no_tenant_is_refused() -> None:
    with pytest.raises(RowConflictError):
        row_from_item({"PK": "CONTENTINDEX#assets"})


# ---------------------------------------------------------------------------
# The write counter
# ---------------------------------------------------------------------------


def test_the_revision_increases_on_every_write(store) -> None:
    first = store.put(ContentIndexRow(tenant=T))
    assert first.revision == 1
    second = store.put(first)
    assert second.revision == 2
    assert store.get(T).revision == 2


def test_a_write_at_a_stale_revision_is_refused(store) -> None:
    first = store.put(ContentIndexRow(tenant=T))
    store.put(first)  # another run moves it to revision 2
    with pytest.raises(RowConflictError):
        store.put(first)  # the stale run tries again from revision 1


def test_a_create_loses_to_an_existing_row(store) -> None:
    store.put(ContentIndexRow(tenant=T))
    with pytest.raises(RowConflictError):
        store.put(ContentIndexRow(tenant=T))


def test_row_to_item_carries_the_next_revision_not_the_current_one() -> None:
    item = row_to_item(Family.ASSETS, ContentIndexRow(tenant=T, revision=7))
    assert item["revision"] == 8


# ---------------------------------------------------------------------------
# The tombstone
# ---------------------------------------------------------------------------


def test_a_run_that_read_the_row_before_the_tombstone_cannot_write_over_it(store) -> None:
    row = store.put(ContentIndexRow(tenant=T, state=IndexState.PROVISIONING))
    store.put(ContentIndexRow(tenant=T, state=IndexState.TOMBSTONED, revision=row.revision))
    # The queued run holds the pre-tombstone row and tries to finish step 9.
    with pytest.raises(RowConflictError):
        store.put(ContentIndexRow(tenant=T, state=IndexState.ACTIVE, revision=row.revision))
    assert store.get(T).state is IndexState.TOMBSTONED


def test_a_write_at_the_current_revision_is_still_refused_once_tombstoned(store) -> None:
    store.put(ContentIndexRow(tenant=T))
    tombstoned = store.put(ContentIndexRow(tenant=T, state=IndexState.TOMBSTONED, revision=1))
    with pytest.raises(RowConflictError):
        store.put(ContentIndexRow(tenant=T, state=IndexState.ACTIVE, revision=tombstoned.revision))


def test_a_repeated_erasure_succeeds(store) -> None:
    """``state <> tombstoned`` guards every write EXCEPT the tombstone itself, so erasure
    stays idempotent and a retried ``TenantDeletionRequested`` is not a dead letter."""
    first = store.put(ContentIndexRow(tenant=T, state=IndexState.TOMBSTONED))
    again = store.put(first)
    assert again.state is IndexState.TOMBSTONED
    assert again.revision == first.revision + 1


def test_a_tombstone_can_be_written_for_a_tenant_with_no_row(store) -> None:
    """Conditionally, creating it if absent — a ``TenantCreated`` that lands
    after the deletion request then has a tombstone to stop at."""
    row = store.put(ContentIndexRow(tenant=T, state=IndexState.TOMBSTONED))
    assert row.tombstoned
    assert store.get(T).tombstoned


# ---------------------------------------------------------------------------
# The sweep and fan-out list
# ---------------------------------------------------------------------------


def test_tenants_lists_the_family_and_skips_tombstoned_rows(store) -> None:
    store.put(ContentIndexRow(tenant=T, state=IndexState.ACTIVE))
    store.put(ContentIndexRow(tenant=U, state=IndexState.TOMBSTONED))
    store.put(ContentIndexRow(tenant="default", state=IndexState.PENDING_SCHEMAS))
    assert sorted(store.tenants()) == sorted(["default", T])


def test_suspended_and_inactive_tenants_are_still_listed(store) -> None:
    """Rows do not track suspension, so their indexes stay current for reactivation."""
    store.put(ContentIndexRow(tenant=T, state=IndexState.REFUSED_CAPACITY))
    store.put(ContentIndexRow(tenant=U, state=IndexState.PROVISIONING))
    assert sorted(store.tenants()) == sorted([T, U])


def test_tenants_pages(store) -> None:
    for index in range(30):
        store.put(ContentIndexRow(tenant=f"tnt_{index:016x}"))
    assert len(list(store.tenants())) == 30


def test_another_familys_rows_are_not_listed(table) -> None:
    DynamoContentIndexStore(TABLE, Family.ENTITIES, table=table).put(ContentIndexRow(tenant=U))
    assets = DynamoContentIndexStore(TABLE, Family.ASSETS, table=table)
    assets.put(ContentIndexRow(tenant=T))
    assert list(assets.tenants()) == [T]


def test_a_store_without_a_table_name_is_refused() -> None:
    with pytest.raises(RowConflictError):
        DynamoContentIndexStore("", Family.ASSETS)


def test_a_deleted_row_is_gone_and_deleting_an_absent_row_is_success(store) -> None:
    store.put(ContentIndexRow(tenant="t1"))
    store.delete("t1")
    assert store.get("t1") is None
    store.delete("t1")
