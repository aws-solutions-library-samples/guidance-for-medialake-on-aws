"""``DocumentIndexed`` and ``DocumentDeleted``: shape, source, grouping and batching."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from shared_utilities import events
from shared_utilities.document_events import (
    DocumentDeleted,
    DocumentIndexed,
    document_deleted,
    document_indexed,
    publish_document_events,
)
from shared_utilities.event_constants import EventSources, EventTypes

T = "tnt_3f9c2a71b0d84e6a"


@pytest.fixture()
def sent(monkeypatch):
    """Every entry the publisher hands to the transport, as (source, type, detail)."""
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.delenv("EVENT_BUS_ARN", raising=False)
    out: list[tuple[str, str, dict]] = []

    def fake_send(items, **_):
        out.extend((i.source, i.detail_type, json.loads(i.detail_json)) for i in items)
        return [True] * len(items)

    with patch.object(events, "_send", fake_send):
        yield out


def test_an_asset_document_is_announced_under_the_assets_source(sent):
    publish_document_events([document_indexed(T, "asset", "a1", 7)])
    source, detail_type, detail = sent[0]
    assert (source, detail_type) == (EventSources.ASSETS, EventTypes.DOCUMENT_INDEXED)
    assert (detail["tenant_id"], detail["kind"], detail["id"], detail["docSeq"]) == (
        T,
        "asset",
        "a1",
        7,
    )
    assert {"source", "detail_type", "event_group_by"}.isdisjoint(detail)


def test_an_entity_delete_is_announced_under_the_entities_source(sent):
    publish_document_events([document_deleted(T, "entity", "e1", 3)])
    source, detail_type, detail = sent[0]
    assert (source, detail_type) == (EventSources.ENTITIES, EventTypes.DOCUMENT_DELETED)
    assert detail["docSeq"] == 3


@pytest.mark.parametrize("kind", ["segment", "relationship"])
def test_kinds_that_carry_no_document_events_are_refused(kind):
    with pytest.raises(ValueError):
        document_indexed(T, kind, "x", 1)


def test_a_document_is_its_own_event_group():
    assert DocumentIndexed.event_group_by == DocumentDeleted.event_group_by == "id"


def test_a_large_batch_is_split_to_the_bus_limit(monkeypatch):
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.delenv("EVENT_BUS_ARN", raising=False)
    calls: list[int] = []

    class Client:
        def put_events(self, Entries, **_):  # noqa: N803 - boto3 keyword
            calls.append(len(Entries))
            return {"FailedEntryCount": 0, "Entries": [{"EventId": "x"}] * len(Entries)}

    with patch.object(events, "_get_client", return_value=Client()):
        batch = [document_indexed(T, "asset", f"a{i}", i) for i in range(25)]
        assert publish_document_events(batch) == 25
    assert calls == [10, 10, 5]


def test_a_failed_publish_is_logged_not_raised(monkeypatch, caplog):
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
    monkeypatch.delenv("EVENT_BUS_ARN", raising=False)
    assert publish_document_events([document_indexed(T, "asset", "a1", 1)]) == 0
    assert "Document events were not published" in caplog.text


def test_nothing_to_publish_makes_no_call(sent):
    assert publish_document_events([]) == 0
    assert sent == []
