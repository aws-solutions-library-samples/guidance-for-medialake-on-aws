"""Capture the document events a writer publishes and check them against their contract.

``capture`` stands in for the EventBridge transport, so the real envelope code runs and the
detail asserted on is the detail a consumer receives. ``conforming`` validates each captured
event against ``contracts/events/*.schema.json``, so a producer that drifts from the
contract fails here and not in Search.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from tests._support import lifecycle_contract as contract

SCHEMA_OF = {
    "DocumentIndexed": "document-indexed",
    "DocumentDeleted": "document-deleted",
    "EntityDeleted": "entity-deleted",
    "EntityMerged": "entity-merged",
    "SavedMatchHit": "saved-match-hit",
    "SavedMatchMiss": "saved-match-miss",
    "SavedMatchBackfillCompleted": "saved-match-backfill-completed",
}


def conforming(envelope: dict[str, Any]) -> dict[str, Any]:
    """Assert the envelope validates against its schema; return it."""
    validator = contract.validator(SCHEMA_OF[envelope["detail-type"]])
    errors = [e.message for e in validator.iter_errors(envelope)]
    assert not errors, errors
    return envelope


@pytest.fixture()
def published(monkeypatch):
    """The events published through ``shared_utilities.events``, validated as they arrive."""
    from shared_utilities import events

    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.delenv("EVENT_BUS_ARN", raising=False)
    out: list[dict[str, Any]] = []

    def fake_send(items, **_):
        for item in items:
            envelope = {
                "source": item.source,
                "detail-type": item.detail_type,
                "detail": json.loads(item.detail_json),
            }
            out.append(conforming(envelope) if item.detail_type in SCHEMA_OF else envelope)
        return [True] * len(items)

    with patch.object(events, "_send", fake_send):
        yield out


def as_published(event: Any, *, tenant_id: str) -> dict[str, Any]:
    """A producer's event as the relay would publish it, validated against its contract.

    Runs the real envelope code (``shared_utilities.events.outbox_entry``), so the detail
    checked is the detail a consumer receives.
    """
    from shared_utilities.events import outbox_entry

    entry = outbox_entry(event, event_id="evt-contract-check", tenant_id=tenant_id)
    return conforming(
        {
            "source": entry["source"],
            "detail-type": entry["detail_type"],
            "detail": json.loads(entry["detail"]),
        }
    )
