"""Contract: the embedding worker consumes the lifecycle events."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from tests._support import lifecycle_contract as contract

_MODULE = "workers.update_entity_embedding.handler"


def _feed(name: str):
    from workers.update_entity_embedding import handler as h

    event = contract.envelope(name)
    with (
        patch(f"{_MODULE}._delete_vector") as delete,
        patch(f"{_MODULE}._sync_entity", return_value="indexed") as sync,
    ):
        h._process_record({"body": json.dumps(event)})
    return event["detail"], delete, sync


@pytest.mark.parametrize("name", ["entity-trashed", "entity-purging", "entity-purged"])
def test_removal_events_delete_the_vector_and_never_re_embed(name):
    detail, delete, sync = _feed(name)
    delete.assert_called_once_with(detail["tenant_id"], detail["entity_id"])
    sync.assert_not_called()


def test_restored_re_syncs_from_the_row():
    detail, delete, sync = _feed("entity-restored")
    sync.assert_called_once_with(detail["tenant_id"], detail["entity_id"])
    delete.assert_not_called()


def test_merged_drops_the_loser_and_re_syncs_the_survivor():
    detail, delete, sync = _feed("entity-merged")
    delete.assert_called_once_with(detail["tenant_id"], detail["merged_entity_id"])
    sync.assert_called_once_with(detail["tenant_id"], detail["canonical_entity_id"])


def test_an_event_missing_its_entity_id_is_refused():
    from workers.update_entity_embedding import handler as h

    broken = contract.invalid("entity-purged")
    with pytest.raises(ValueError):
        h._process_record({"body": json.dumps({**broken, "id": "e"})})


def test_every_lifecycle_event_is_a_supported_type():
    from workers.update_entity_embedding.handler import SUPPORTED_EVENT_TYPES

    assert set(contract.LIFECYCLE.values()) <= SUPPORTED_EVENT_TYPES
