"""``shared_utilities.collection_membership``: item events reduced to a local membership copy."""

from __future__ import annotations

import pytest
from shared_utilities.collection_membership import (
    ASSET_KINDS,
    ENTITY_KINDS,
    ITEM_ADDED,
    ITEM_REMOVED,
    collection_ids_of,
    entry_key,
    parse_change,
)


def _asset_detail(**over):
    detail = {
        "event_id": "evt-1",
        "tenant_id": "t-1",
        "collection_id": "col-1",
        "ref": {"kind": "asset", "assetId": "ast-1"},
        "ref_key": "ASSET#ast-1",
        "kind": "asset",
        "asset_id": "ast-1",
        "itemVersion": 3,
    }
    detail.update(over)
    return detail


def test_an_added_asset_item_is_a_present_entry_under_the_owning_asset():
    change = parse_change(ITEM_ADDED, _asset_detail(), kinds=ASSET_KINDS)
    assert change is not None
    assert (change.owner_id, change.collection_id, change.version, change.present) == (
        "ast-1",
        "col-1",
        3,
        True,
    )
    assert change.key == "col-1|ASSET#ast-1"
    assert change.entry == {"c": "col-1", "v": 3, "p": True}


def test_a_removed_item_keeps_its_version_as_an_absent_entry():
    change = parse_change(ITEM_REMOVED, _asset_detail(itemVersion=4), kinds=ASSET_KINDS)
    assert change is not None
    assert change.entry == {"c": "col-1", "v": 4, "p": False}


def test_a_segment_item_counts_for_its_owning_asset():
    detail = _asset_detail(
        kind="asset_segment",
        ref_key="SEGMENT#ast-1#0-5000",
        ref={"kind": "asset_segment", "assetId": "ast-1"},
    )
    change = parse_change(ITEM_ADDED, detail, kinds=ASSET_KINDS)
    assert change is not None
    assert change.owner_id == "ast-1"
    assert change.key == "col-1|SEGMENT#ast-1#0-5000"


def test_the_owner_falls_back_to_the_ref_when_asset_id_is_absent():
    detail = _asset_detail()
    del detail["asset_id"]
    change = parse_change(ITEM_ADDED, detail, kinds=ASSET_KINDS)
    assert change is not None and change.owner_id == "ast-1"


def test_an_entity_item_belongs_to_the_entity_domain_only():
    detail = {
        "tenant_id": "t-1",
        "collection_id": "col-1",
        "ref": {"kind": "entity", "entityId": "ent-1"},
        "ref_key": "ENTITY#ent-1",
        "kind": "entity",
        "itemVersion": 1,
    }
    assert parse_change(ITEM_ADDED, detail, kinds=ASSET_KINDS) is None
    change = parse_change(ITEM_ADDED, detail, kinds=ENTITY_KINDS)
    assert change is not None and change.owner_id == "ent-1"
    assert parse_change(ITEM_ADDED, _asset_detail(), kinds=ENTITY_KINDS) is None


def test_another_detail_type_is_not_ours():
    assert parse_change("CollectionUpdated", _asset_detail(), kinds=ASSET_KINDS) is None


@pytest.mark.parametrize(
    "missing", ["tenant_id", "collection_id", "ref_key", "itemVersion", "asset_id"]
)
def test_a_malformed_event_raises_so_it_is_retried_not_skipped(missing):
    detail = _asset_detail()
    del detail[missing]
    if missing == "asset_id":
        del detail["ref"]
    with pytest.raises(ValueError):
        parse_change(ITEM_ADDED, detail, kinds=ASSET_KINDS)


def test_a_boolean_version_is_refused():
    with pytest.raises(ValueError):
        parse_change(ITEM_ADDED, _asset_detail(itemVersion=True), kinds=ASSET_KINDS)


def test_unknown_fields_are_ignored():
    change = parse_change(ITEM_ADDED, _asset_detail(x_future_field="?"), kinds=ASSET_KINDS)
    assert change is not None


def test_collection_ids_are_the_distinct_collections_with_a_present_item():
    items = {
        entry_key("col-b", "ASSET#a"): {"c": "col-b", "v": 1, "p": True},
        entry_key("col-a", "ASSET#a"): {"c": "col-a", "v": 2, "p": True},
        entry_key("col-a", "SEGMENT#a#0-1"): {"c": "col-a", "v": 1, "p": True},
        entry_key("col-c", "ASSET#a"): {"c": "col-c", "v": 5, "p": False},
    }
    assert collection_ids_of(items) == ["col-a", "col-b"]


def test_a_collection_stays_while_any_item_of_the_asset_is_present():
    items = {
        entry_key("col-a", "ASSET#a"): {"c": "col-a", "v": 2, "p": False},
        entry_key("col-a", "SEGMENT#a#0-1"): {"c": "col-a", "v": 1, "p": True},
    }
    assert collection_ids_of(items) == ["col-a"]


@pytest.mark.parametrize("empty", [None, {}])
def test_no_items_is_no_collections(empty):
    assert collection_ids_of(empty) == []
