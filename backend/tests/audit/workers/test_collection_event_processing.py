"""The audit indexers record every Collections event (collections redesign, T4.3).

Each golden fixture of ``contracts/events`` is fed through both indexers' activity-document
builders (the live indexer and the retry worker). The document must name the collection as the
resource, carry the right action and the person who acted, and keep the event's own fields as
metadata.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from audit.workers.index_audit_events import search_gateway as live
from audit.workers.index_audit_events.models import IntegrationAuditRecord as LiveRecord
from audit.workers.retry_index import search_gateway as retry
from audit.workers.retry_index.models import IntegrationAuditRecord as RetryRecord

_FIXTURES = Path(__file__).resolve().parents[4] / "contracts" / "events" / "fixtures"

#: fixture name -> (action, who acted: the detail key holding the actor, or None for the system)
_EXPECTED = {
    "collection-created": ("created", "performed_by"),
    "collection-updated": ("updated", "performed_by"),
    "collection-moved": ("moved", "performed_by"),
    "collection-deleted": ("deleted", "performed_by"),
    "collection-recovered": ("recovered", "performed_by"),
    "collection-purged": ("purged", None),
    "collection-access-changed": ("changed", None),
    "collection-granted": ("granted", "granted_by"),
    "collection-grant-revoked": ("revoked", "revoked_by"),
    "collection-owner-changed": ("changed", "performed_by"),
    "collection-item-added": ("added", "added_by"),
    "collection-item-removed": ("removed", "removed_by"),
    "collection-rule-state-changed": ("changed", None),
}


def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / f"{name}.valid.json").read_text(encoding="utf-8"))


def _record(record_cls, envelope: dict):
    detail = envelope["detail"]
    return record_cls(
        event_id=detail["event_id"],
        tenant_id=detail["tenant_id"],
        source=envelope["source"],
        detail_type=envelope["detail-type"],
        detail=detail,
        timestamp=detail.get("timestamp", "2026-12-08T10:00:00Z"),
        expires_at=1_900_000_000,
    )


def test_every_collections_fixture_is_covered() -> None:
    on_disk = {
        p.name.removesuffix(".valid.json") for p in _FIXTURES.glob("collection-*.valid.json")
    }
    assert on_disk == set(_EXPECTED)


@pytest.mark.parametrize("gateway,record_cls", [(live, LiveRecord), (retry, RetryRecord)])
@pytest.mark.parametrize("name", sorted(_EXPECTED))
def test_collections_event_becomes_an_activity_document(name, gateway, record_cls) -> None:
    envelope = _fixture(name)
    action, actor_key = _EXPECTED[name]
    detail = envelope["detail"]

    doc = gateway._build_activity_document(_record(record_cls, envelope))

    assert doc["resource_type"] == "collection"
    assert doc["resource_id"] == detail["collection_id"]
    assert doc["action_type"] == action
    assert doc["detail_type"] == envelope["detail-type"]
    assert doc["source"] == "media-lake.collections"
    assert doc["tenant_id"] == detail["tenant_id"]
    assert doc["actor_id"] == (detail.get(actor_key) or "system")
    # The collection id is a first-class field, so it is not repeated as metadata, and the
    # actor key is not either.
    assert "collection_id" not in doc["metadata"]
    if actor_key:
        assert actor_key not in doc["metadata"]
