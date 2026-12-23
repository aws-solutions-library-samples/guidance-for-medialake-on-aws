"""Standardized audit-event emission envelope.

`publish_event` is the ONE standardized way every domain emits a security-relevant
event onto the EventBridge audit bus (source `media-lake.{domain}`, typed
detail-type, envelope metadata). The audit service's AllDomainEvents rule ingests
`media-lake.*` into the audit store. Attribution (`performed_by`)
identifies the actor — a human `user_id` OR a machine principal as
`service:{id}` / `api_key:{id}`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import MagicMock

import shared_utilities.events as events


@dataclass
class _AdminActionEvent:
    """A representative admin-action domain event (typed detail, source)."""

    tenant_id: str
    action: str
    target: str
    source: str = field(default="media-lake.tenants", init=False)
    detail_type: str = field(default="TenantUpdated", init=False)


def _capture(monkeypatch, ctx) -> dict:
    """Publish an event with a stubbed EventBridge client + request context and
    return the parsed Entry (Source/DetailType/Detail)."""
    client = MagicMock()
    monkeypatch.setattr(events, "_get_client", lambda: client)
    monkeypatch.setattr(events, "get_request_context", lambda: ctx)
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")

    eid = events.publish_event(_AdminActionEvent(tenant_id="t1", action="update", target="t1"))
    assert eid is not None
    entry = client.put_events.call_args.kwargs["Entries"][0]
    entry["_detail"] = json.loads(entry["Detail"])
    return entry


def test_envelope_uses_standard_source_and_detail_type(monkeypatch):
    ctx = SimpleNamespace(
        tenant_id="t1", correlation_id="c1", user_id="u1", principal_type="user", principal_id="u1"
    )
    entry = _capture(monkeypatch, ctx)
    assert entry["Source"] == "media-lake.tenants"
    assert entry["DetailType"] == "TenantUpdated"
    assert entry["EventBusName"] == "test-bus"
    # Envelope metadata present; routing fields stripped from Detail.
    d = entry["_detail"]
    assert d["event_id"] and d["timestamp"]
    assert "source" not in d and "detail_type" not in d
    assert d["tenant_id"] == "t1" and d["correlation_id"] == "c1"
    assert d["action"] == "update" and d["target"] == "t1"


def test_performed_by_human_user(monkeypatch):
    ctx = SimpleNamespace(
        tenant_id="t1", correlation_id="c1", user_id="u1", principal_type="user", principal_id="u1"
    )
    assert _capture(monkeypatch, ctx)["_detail"]["performed_by"] == "u1"


def test_performed_by_service_principal_identified(monkeypatch):
    """8.2 AC #2 — a non-human (service) principal is identifiable in the audit."""
    ctx = SimpleNamespace(
        tenant_id="t1",
        correlation_id="c1",
        user_id="",
        principal_type="service",
        principal_id="teams-service",
    )
    assert _capture(monkeypatch, ctx)["_detail"]["performed_by"] == "service:teams-service"


def test_performed_by_api_key_principal_identified(monkeypatch):
    ctx = SimpleNamespace(
        tenant_id="t1",
        correlation_id="c1",
        user_id="",
        principal_type="api_key",
        principal_id="key-123",
    )
    assert _capture(monkeypatch, ctx)["_detail"]["performed_by"] == "api_key:key-123"


def test_no_bus_suppresses_emission(monkeypatch):
    monkeypatch.delenv("EVENT_BUS_NAME", raising=False)
    monkeypatch.setattr(
        events,
        "get_request_context",
        lambda: SimpleNamespace(
            tenant_id="t1",
            correlation_id=None,
            user_id="u1",
            principal_type="user",
            principal_id="u1",
        ),
    )
    assert events.publish_event(_AdminActionEvent(tenant_id="t1", action="x", target="y")) is None
