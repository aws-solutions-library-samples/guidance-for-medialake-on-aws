"""Contract: the Activity purge handler consumes EntityPurged."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from tests._support import lifecycle_contract as contract


def _run(event: dict):
    from workers.activity_relay import purge

    return purge.handler(event, MagicMock(get_remaining_time_in_millis=lambda: 60_000))


def test_the_purged_fixture_deletes_the_entitys_activity_documents():
    event = contract.envelope("entity-purged")
    with patch("infra.activity_index.delete_entity_documents", return_value=7) as delete:
        result = _run(event)
    delete.assert_called_once_with(event["detail"]["tenant_id"], event["detail"]["entity_id"])
    assert result == {"entityId": event["detail"]["entity_id"], "deleted": 7}


@pytest.mark.parametrize("name", ["entity-trashed", "entity-restored", "entity-purging"])
def test_no_other_lifecycle_event_deletes_anything(name):
    with patch("infra.activity_index.delete_entity_documents") as delete:
        with pytest.raises(ValueError):
            _run(contract.envelope(name))
    delete.assert_not_called()


def test_a_detail_without_ids_is_refused():
    broken = contract.invalid("entity-purged")
    with patch("infra.activity_index.delete_entity_documents") as delete:
        with pytest.raises(ValueError):
            _run({**broken, "detail-type": "EntityPurged"})
    delete.assert_not_called()
