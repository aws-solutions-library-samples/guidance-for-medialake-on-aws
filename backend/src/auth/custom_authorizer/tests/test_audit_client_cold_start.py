"""The audit EventBridge client exists before the first request and never races the
first grants read on a cold container.

The audit runs on ``handler._AUDIT_EXECUTOR`` beside the request's first DynamoDB read
(``grants_resolver._resource``). Building both lazily on two threads at once from the
default ``boto3`` session is not thread-safe, so the audit client is built at import on
its own session, with a locked lazy fallback.
"""

from __future__ import annotations

import importlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import boto3
import pytest

import audit_emitter
import grants_resolver
import handler as handler_mod


class _Events:
    def put_events(self, **_kwargs):
        return {"FailedEntryCount": 0, "Entries": [{"EventId": "e"}]}


class _CountingSession:
    """``boto3.session.Session`` stand-in: counts clients and records their thread."""

    built: list[tuple[str, threading.Thread]] = []
    lock = threading.Lock()

    def client(self, service, **_kwargs):
        time.sleep(0.05)  # widen the window a race would need
        with _CountingSession.lock:
            _CountingSession.built.append((service, threading.current_thread()))
        return _Events()


@pytest.fixture
def counting_session(monkeypatch):
    _CountingSession.built = []
    monkeypatch.setattr(boto3.session, "Session", _CountingSession)
    return _CountingSession


@pytest.fixture
def restore_client():
    original = audit_emitter._events_client
    yield
    audit_emitter._events_client = original


def test_the_events_client_is_built_at_import_on_the_importing_thread(
    counting_session, restore_client
):
    # A reload runs the module body again in the same module object, as the Lambda init
    # runs it once; the handler's imported function keeps reading these globals.
    module = importlib.reload(audit_emitter)
    assert isinstance(module._events_client, _Events)
    assert counting_session.built == [("events", threading.main_thread())]


def test_the_first_audit_and_the_first_grants_read_on_a_cold_container_each_build_once(
    counting_session, restore_client, monkeypatch
):
    resources: list[threading.Thread] = []

    def resource(service, **_kwargs):
        time.sleep(0.05)
        resources.append(threading.current_thread())
        return object()

    def default_session_client(*_args, **_kwargs):
        raise AssertionError("the audit must not build a client on the default session")

    monkeypatch.setattr(grants_resolver.boto3, "resource", resource)
    monkeypatch.setattr(boto3, "client", default_session_client)
    monkeypatch.setattr(grants_resolver, "_dynamodb", None)
    monkeypatch.setattr(audit_emitter, "_events_client", None)
    monkeypatch.setenv("EVENT_BUS_NAME", "bus")

    detail = {"decision": "permit", "correlation_id": "c"}
    others = ThreadPoolExecutor(max_workers=4)
    try:
        futures = [
            handler_mod._AUDIT_EXECUTOR.submit(audit_emitter.emit_authorization_decision, detail)
        ]
        futures += [
            others.submit(audit_emitter.emit_authorization_decision, detail) for _ in range(4)
        ]
        grants_resolver._resource()
        event_ids = [future.result(timeout=5) for future in futures]
    finally:
        others.shutdown(wait=True)

    assert all(event_ids), event_ids
    assert [service for service, _ in counting_session.built] == ["events"]
    assert resources == [threading.main_thread()]


def test_an_import_without_a_region_still_audits_later(monkeypatch, restore_client):
    def no_region():
        raise RuntimeError("You must specify a region.")

    monkeypatch.setattr(audit_emitter, "_new_client", no_region)
    assert audit_emitter._import_client() is None

    events = _Events()
    monkeypatch.setattr(audit_emitter, "_new_client", lambda: events)
    monkeypatch.setattr(audit_emitter, "_events_client", None)
    assert audit_emitter._get_client() is events
    assert audit_emitter._get_client() is events
