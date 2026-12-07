"""The reconcile loop reads Schema's block mappings through this adapter (design 7.3)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from workers.content_index_reconcile.catalog_adapter import (
    BlockMappingItem,
    catalog_reader,
    kinds_for,
)

from shared_utilities.content_mapping import Family
from shared_utilities.schema_client import SchemaUnavailableError

TENANT = "tnt_0123456789abcdef"

ITEM = {
    "namespace": "custom.rights",
    "blockId": "blk-1",
    "kind": "asset",
    "revision": 2,
    "mapping": {
        "type": "object",
        "dynamic": False,
        "properties": {
            "licensor": {"type": "keyword"},
            "owner": {
                "type": "object",
                "properties": {"targetBlockId": {"type": "keyword"}},
            },
        },
    },
    "introducedAt": {"licensor": "2026-12-01T00:00:00Z", "owner": "2026-12-02T00:00:00Z"},
    "flaggedPaths": {"custom.rights.licensor": {"kind": "asset", "filterable": True}},
}


def test_each_family_reads_only_its_own_kinds() -> None:
    assert set(kinds_for(Family.ASSETS)) == {"asset", "segment"}
    assert set(kinds_for(Family.ENTITIES)) == {"entity"}
    assert kinds_for(Family.VECTORS) == {}


def test_an_item_answers_the_loops_three_questions() -> None:
    item = BlockMappingItem.from_wire(ITEM)
    derivation = item.derivation()
    assert derivation.family is Family.ASSETS
    assert set(derivation.paths) == {"licensor", "owner.targetBlockId"}
    assert item.introduced_at() == {
        "licensor": "2026-12-01T00:00:00Z",
        "owner.targetBlockId": "2026-12-02T00:00:00Z",
    }
    assert item.flagged_paths()["custom.rights.licensor"]["filterable"] is True
    assert (item.revision, item.ext_version) == (2, 0)


def test_the_read_passes_the_familys_kinds() -> None:
    client = MagicMock()
    client.list_mappings.return_value = [ITEM]
    read = catalog_reader(TENANT, Family.ASSETS, client=client)(True)
    assert read.error is None and [i.namespace for i in read.items] == ["custom.rights"]
    assert set(client.list_mappings.call_args.kwargs["kinds"]) == {"asset", "segment"}


@pytest.mark.parametrize(
    "failure", [SchemaUnavailableError("down"), None], ids=["outage", "malformed"]
)
def test_a_failed_or_unreadable_read_is_an_error_never_an_empty_catalog(failure) -> None:
    client = MagicMock()
    if failure is None:
        client.list_mappings.return_value = [{"kind": "asset"}]
    else:
        client.list_mappings.side_effect = failure
    read = catalog_reader(TENANT, Family.ASSETS, client=client)(True)
    assert read.error and read.items == ()
