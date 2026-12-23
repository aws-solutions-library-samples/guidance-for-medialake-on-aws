"""Names for activity actors that reach the audit service without one.

A worker or table-stream relay has no request context, so its events name the actor by
id only (found live: collection rows and deploy rows showed a bare user id). The ingest
worker asks the Users service for that person's name, once per tenant and user, and
caches it. An emitted label always wins; a failed lookup leaves the id.
"""

from __future__ import annotations

import pytest

from audit.workers.index_audit_events import actor_names


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from shared_utilities import service_urls

    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example/v1")
    service_urls.reset_cache()
    actor_names.reset_cache()
    yield
    actor_names.reset_cache()


def _detail(label: str = "", actor_type: str = "user", actor_id: str = "user:u-1") -> dict:
    return {
        "collection_id": "c1",
        "activity": {
            "actor": {"id": actor_id, "type": actor_type, "label": label},
            "action": "created",
            "resource": {"type": "collection", "id": "c1", "label": "Spring"},
            "severity": "info",
        },
    }


def test_a_labelless_user_gets_their_name(monkeypatch):
    calls = []

    def fake_get(url, tenant_id):
        calls.append((url, tenant_id))
        return {"data": {"userId": "u-1", "givenName": "Ann", "familyName": "Smith"}}

    monkeypatch.setattr(actor_names, "_get", fake_get)
    out = actor_names.with_actor_label("t-1", _detail())
    assert out["activity"]["actor"] == {"id": "user:u-1", "type": "user", "label": "Ann Smith"}
    assert calls == [("https://api.example/v1/users/u-1", "t-1")]


def test_the_name_is_cached_per_tenant_and_user(monkeypatch):
    calls = []

    def fake_get(url, tenant_id):
        calls.append(url)
        return {"data": {"givenName": "Ann", "familyName": "Smith"}}

    monkeypatch.setattr(actor_names, "_get", fake_get)
    actor_names.with_actor_label("t-1", _detail())
    actor_names.with_actor_label("t-1", _detail())
    assert len(calls) == 1


def test_no_name_falls_back_to_the_email(monkeypatch):
    monkeypatch.setattr(
        actor_names, "_get", lambda url, tenant_id: {"data": {"email": "ann@example.com"}}
    )
    out = actor_names.with_actor_label("t-1", _detail())
    assert out["activity"]["actor"]["label"] == "ann@example.com"


def test_an_emitted_label_is_never_replaced(monkeypatch):
    def boom(url, tenant_id):
        raise AssertionError("must not look up a labelled actor")

    monkeypatch.setattr(actor_names, "_get", boom)
    detail = _detail(label="Ann at emit time")
    assert actor_names.with_actor_label("t-1", detail) is detail


@pytest.mark.parametrize("actor_type", ["service", "api_key", "system"])
def test_only_people_are_looked_up(monkeypatch, actor_type):
    monkeypatch.setattr(actor_names, "_get", lambda *a: pytest.fail("looked up a non-user"))
    detail = _detail(actor_type=actor_type, actor_id=f"{actor_type}:x")
    assert actor_names.with_actor_label("t-1", detail) is detail


def test_a_failed_lookup_keeps_the_id_and_is_not_retried_at_once(monkeypatch):
    calls = []

    def failing(url, tenant_id):
        calls.append(url)
        raise OSError("unreachable")

    monkeypatch.setattr(actor_names, "_get", failing)
    detail = _detail()
    assert actor_names.with_actor_label("t-1", detail) is detail
    actor_names.with_actor_label("t-1", detail)
    assert len(calls) == 1


def test_without_an_api_url_nothing_is_looked_up(monkeypatch):
    from shared_utilities import service_urls

    monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
    service_urls.reset_cache()
    monkeypatch.setattr(actor_names, "_get", lambda *a: pytest.fail("looked up without a URL"))
    detail = _detail()
    assert actor_names.with_actor_label("t-1", detail) is detail


def test_an_event_without_an_activity_block_is_unchanged():
    detail = {"performed_by": "u-1"}
    assert actor_names.with_actor_label("t-1", detail) is detail
