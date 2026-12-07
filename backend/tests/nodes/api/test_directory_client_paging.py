"""Node field option sources read every page of the teams and users lists.

The client sent ``limit=200``. The teams and users list routes read
``pageSize`` (max 100) and ``cursor``, so they ignored it and returned their
default first page of 50: larger tenants had teams and users missing from the
agent-trigger node's dropdowns.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from nodes.api import directory_client


def _page(ids, cursor=None):
    return {
        "data": {
            "items": [{"teamId": i, "name": i.upper()} for i in ids],
            "pagination": {"nextCursor": cursor, "hasMore": cursor is not None},
        }
    }


@pytest.fixture
def requests(monkeypatch):
    seen: list[dict] = []
    pages = {None: _page(["a", "b"], cursor="c/1"), "c/1": _page(["c"])}

    def fake_get(url, tenant_id):
        query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        seen.append(query)
        return pages[query.get("cursor")]

    monkeypatch.setattr(directory_client, "base_url_configured", lambda: True)
    monkeypatch.setattr(directory_client, "service_url", lambda path, sub="": f"https://api{path}")
    monkeypatch.setattr(directory_client, "_signed_get", fake_get)
    return seen


def test_team_options_follow_the_cursor(requests):
    options = directory_client.list_team_options("acme")
    assert [o["id"] for o in options] == ["a", "b", "c"]
    assert requests == [{"pageSize": "100"}, {"pageSize": "100", "cursor": "c/1"}]


def test_no_request_uses_the_ignored_limit_param(requests):
    directory_client.list_user_options("acme")
    assert all("limit" not in q for q in requests)


def test_page_bound_stops_a_cursor_that_never_ends(monkeypatch):
    calls = []

    def endless(url, tenant_id):
        calls.append(url)
        return _page([f"t{len(calls)}"], cursor=f"c{len(calls)}")

    monkeypatch.setattr(directory_client, "base_url_configured", lambda: True)
    monkeypatch.setattr(directory_client, "service_url", lambda path, sub="": f"https://api{path}")
    monkeypatch.setattr(directory_client, "_signed_get", endless)

    options = directory_client.list_team_options("acme")
    assert len(calls) == directory_client._MAX_PAGES
    assert len(options) == directory_client._MAX_PAGES


def test_queue_options_read_the_reviews_queue_list(monkeypatch):
    """The review nodes' Queue picker: ids and names from GET /reviews/queues."""
    seen = []

    def fake_get(url, tenant_id):
        seen.append((url, tenant_id))
        return {
            "data": {
                "items": [
                    {"queueId": "general", "name": "General", "isSystem": True},
                    {"queueId": "identity", "name": "Identity", "isSystem": True},
                    {"queueId": "legal", "name": "Legal", "isSystem": False},
                    {"name": "no id is skipped"},
                ]
            }
        }

    monkeypatch.setattr(directory_client, "base_url_configured", lambda: True)
    monkeypatch.setattr(directory_client, "service_url", lambda path, sub="": f"https://api{path}")
    monkeypatch.setattr(directory_client, "_signed_get", fake_get)

    options = directory_client.list_queue_options("acme")
    assert options == [
        {"id": "general", "name": "General"},
        {"id": "identity", "name": "Identity"},
        {"id": "legal", "name": "Legal"},
    ]
    assert seen[0][0].startswith("https://api/reviews/queues?") and seen[0][1] == "acme"
    assert len(seen) == 1, "an unpaginated answer is read once"


def test_queue_options_are_empty_rather_than_an_error_when_the_read_fails(monkeypatch):
    monkeypatch.setattr(directory_client, "base_url_configured", lambda: True)
    monkeypatch.setattr(directory_client, "service_url", lambda path, sub="": f"https://api{path}")
    monkeypatch.setattr(directory_client, "_signed_get", lambda url, tenant_id: {})
    assert directory_client.list_queue_options("acme") == []
