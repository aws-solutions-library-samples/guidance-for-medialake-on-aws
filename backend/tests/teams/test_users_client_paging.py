"""The teams service reads every page of the tenant's users.

``list_tenant_users`` sent no page parameters, so the users API answered with
its default first page of 50. Larger tenants had users missing from the
team-member picker, and members added beyond the first page were stored with
blank names.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import teams.infra.users_client as users_client


def _page(ids, cursor=None):
    return {
        "data": {
            "items": [{"userId": i, "email": f"{i}@x.com", "givenName": i} for i in ids],
            "pagination": {"nextCursor": cursor, "hasMore": cursor is not None},
        }
    }


def _configure(monkeypatch, pages):
    seen = []

    def fake_get(url, tenant_id):
        query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        seen.append(query)
        return pages[query.get("cursor")]

    monkeypatch.setattr(users_client, "base_url_configured", lambda: True)
    monkeypatch.setattr(users_client, "service_url", lambda path, sub="": f"https://api{path}")
    monkeypatch.setattr(users_client, "_signed_get", fake_get)
    return seen


def test_follows_the_cursor_and_sends_page_size(monkeypatch):
    seen = _configure(monkeypatch, {None: _page(["b", "a"], "n1"), "n1": _page(["c"])})

    users = users_client.list_tenant_users("acme")

    assert [u["userId"] for u in users] == ["a", "b", "c"]
    assert seen == [{"pageSize": "100"}, {"pageSize": "100", "cursor": "n1"}]


def test_a_failed_page_returns_nothing_rather_than_a_partial_list(monkeypatch):
    def boom(url, tenant_id):
        raise TimeoutError("slow")

    monkeypatch.setattr(users_client, "base_url_configured", lambda: True)
    monkeypatch.setattr(users_client, "service_url", lambda path, sub="": f"https://api{path}")
    monkeypatch.setattr(users_client, "_signed_get", boom)

    assert users_client.list_tenant_users("acme") == []


def test_missing_credentials_return_an_empty_list(monkeypatch):
    _configure(monkeypatch, {})
    monkeypatch.setattr(users_client, "_signed_get", lambda url, tenant_id: None)
    assert users_client.list_tenant_users("acme") == []
