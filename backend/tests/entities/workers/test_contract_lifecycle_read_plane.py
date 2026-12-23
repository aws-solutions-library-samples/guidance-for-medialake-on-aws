"""Contract: the read-plane projector consumes the lifecycle events."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from tests._support import lifecycle_contract as contract
from tests._support.activity import make_test_ctx


@pytest.fixture()
def plane(moto_repo, monkeypatch):
    from workers.project_read_plane import logic

    gateway = MagicMock()
    monkeypatch.setattr(logic, "_repository", moto_repo)
    monkeypatch.setattr(logic, "search_gateway", gateway)
    return logic, gateway, moto_repo


def _seed(repo, tenant: str, entity_id: str) -> None:
    repo.create(
        {"tenant_id": tenant, "entity_id": entity_id, "name": "Maria", "entity_type_id": "person"},
        ctx=make_test_ctx(),
    )


def _status(gateway) -> str:
    """The endpoint status the projector wrote: a refreshed display, or a tombstone."""
    if gateway.update_endpoint_display.call_args is not None:
        statuses = {c.args[3]["status"] for c in gateway.update_endpoint_display.call_args_list}
        assert len(statuses) == 1
        return statuses.pop()
    return gateway.tombstone_endpoint.call_args.kwargs["status"]


def test_trashed_reads_in_trash(plane):
    logic, gateway, repo = plane
    event = contract.envelope("entity-trashed")
    detail = event["detail"]
    _seed(repo, detail["tenant_id"], detail["entity_id"])
    repo.soft_delete(detail["tenant_id"], detail["entity_id"], ctx=make_test_ctx())
    logic.process_event("e", detail["tenant_id"], event["detail-type"], detail)
    assert _status(gateway) == "trashed"


def test_restored_clears_it(plane):
    logic, gateway, repo = plane
    event = contract.envelope("entity-restored")
    detail = event["detail"]
    _seed(repo, detail["tenant_id"], detail["entity_id"])
    logic.process_event("e", detail["tenant_id"], event["detail-type"], detail)
    assert _status(gateway) == "active"


def test_purging_reads_gone(plane):
    logic, gateway, _repo = plane
    event = contract.envelope("entity-purging")
    detail = event["detail"]
    logic.process_event("e", detail["tenant_id"], event["detail-type"], detail)
    assert _status(gateway) == "gone"


def test_merged_tombstones_the_loser(plane):
    logic, gateway, _repo = plane
    event = contract.envelope("entity-merged")
    detail = event["detail"]
    logic.process_event("e", detail["tenant_id"], event["detail-type"], detail)
    sides = [c.args[2] for c in gateway.tombstone_endpoint.call_args_list]
    assert sides == ["source", "target"]
    assert gateway.tombstone_endpoint.call_args.args[1] == detail["merged_entity_id"]


def test_an_event_without_an_entity_id_is_refused(plane):
    logic, _gateway, _repo = plane
    broken = contract.invalid("entity-trashed")["detail"]
    with pytest.raises(ValueError):
        logic.process_event("e", broken["tenant_id"], "EntityTrashed", broken)
