"""Directory client — envelope handling, name fallbacks, and safe degradation.

The picker is fed by a cross-service read, so the failures worth testing are the
ones that produce an *empty picker with no error*: an unreadable response envelope,
a directory that cannot be reached, or rows with nothing usable to display.
"""

from __future__ import annotations

import pytest
from infra import directory_client


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(directory_client, "base_url_configured", lambda: True)
    monkeypatch.setattr(directory_client, "service_url", lambda path, sub="": f"https://api{path}")


class TestEnvelopeShapes:
    """Both envelopes the platform's list routes return must be understood."""

    def test_paginated_envelope(self):
        payload = {"data": {"items": [{"userId": "u-1"}], "nextToken": None}}
        assert directory_client._items(payload) == [{"userId": "u-1"}]

    def test_bare_list_envelope(self):
        assert directory_client._items({"data": [{"userId": "u-1"}]}) == [{"userId": "u-1"}]

    def test_top_level_items(self):
        assert directory_client._items({"items": [{"userId": "u-1"}]}) == [{"userId": "u-1"}]

    def test_unreadable_payload_yields_nothing_rather_than_raising(self):
        assert directory_client._items(None) == []
        assert directory_client._items({}) == []
        assert directory_client._items({"data": "nonsense"}) == []


class TestDisplayName:
    def test_prefers_full_name(self):
        assert (
            directory_client._display_name(
                {"givenName": "Ana", "familyName": "Ng", "email": "a@x.com"}
            )
            == "Ana Ng"
        )

    def test_handles_a_partial_name(self):
        assert directory_client._display_name({"givenName": "Ana", "email": "a@x.com"}) == "Ana"

    def test_falls_back_to_email_never_a_bare_id(self):
        # An id-only label is the exact unusability this endpoint was added to fix.
        assert directory_client._display_name({"userId": "u-1", "email": "a@x.com"}) == "a@x.com"

    def test_ignores_whitespace_only_names(self):
        assert (
            directory_client._display_name(
                {"givenName": "  ", "familyName": " ", "email": "a@x.com"}
            )
            == "a@x.com"
        )


class TestListShareableUsers:
    def test_projects_only_what_a_picker_needs(self, configured, monkeypatch):
        monkeypatch.setattr(
            directory_client,
            "_signed_get",
            lambda url, tenant: {
                "data": {
                    "items": [
                        {
                            "userId": "u-1",
                            "email": "ana@x.com",
                            "givenName": "Ana",
                            "familyName": "Ng",
                            # Fields a picker must NOT leak onward.
                            "permissionSetId": "ps-admin",
                            "groups": ["admins"],
                        }
                    ]
                }
            },
        )
        users, truncated = directory_client.list_shareable_users("t-1")
        assert users == [{"id": "u-1", "name": "Ana Ng", "email": "ana@x.com"}]
        assert truncated is False
        assert set(users[0]) == {"id", "name", "email"}

    def test_drops_rows_with_no_id(self, configured, monkeypatch):
        # A row with no id yields a picker entry whose share call cannot succeed.
        monkeypatch.setattr(
            directory_client,
            "_signed_get",
            lambda url, tenant: {"data": {"items": [{"email": "ghost@x.com"}, {"userId": "u-2"}]}},
        )
        rows, _ = directory_client.list_shareable_users("t-1")
        assert [u["id"] for u in rows] == ["u-2"]

    def test_caps_the_response(self, configured, monkeypatch):
        many = [
            {"userId": f"u-{i}", "email": f"{i}@x.com"}
            for i in range(directory_client.MAX_PRINCIPALS + 50)
        ]
        monkeypatch.setattr(
            directory_client, "_signed_get", lambda url, tenant: {"data": {"items": many}}
        )
        # Fetched eagerly on every collection open, so it must be bounded.
        rows, truncated = directory_client.list_shareable_users("t-1")
        assert len(rows) == directory_client.MAX_PRINCIPALS
        # And the caller must be told the list is partial.
        assert truncated is True

    def test_unreachable_directory_degrades_to_empty(self, configured, monkeypatch):
        monkeypatch.setattr(directory_client, "_signed_get", lambda url, tenant: None)
        assert directory_client.list_shareable_users("t-1") == ([], False)

    def test_missing_base_url_does_not_raise(self, monkeypatch):
        # An unconfigured URL must leave the rest of the collection screen working.
        monkeypatch.setattr(directory_client, "base_url_configured", lambda: False)
        assert directory_client.list_shareable_users("t-1") == ([], False)


class TestListShareableTeams:
    def test_projects_id_and_name(self, configured, monkeypatch):
        monkeypatch.setattr(
            directory_client,
            "_signed_get",
            lambda url, tenant: {"data": [{"teamId": "t-a", "name": "Marketing"}]},
        )
        assert directory_client.list_shareable_teams("t-1") == (
            [{"id": "t-a", "name": "Marketing"}],
            False,
        )

    def test_falls_back_to_the_id_when_a_team_has_no_name(self, configured, monkeypatch):
        monkeypatch.setattr(
            directory_client, "_signed_get", lambda url, tenant: {"data": [{"teamId": "t-a"}]}
        )
        assert directory_client.list_shareable_teams("t-1") == (
            [{"id": "t-a", "name": "t-a"}],
            False,
        )

    def test_accepts_id_as_an_alias_for_team_id(self, configured, monkeypatch):
        monkeypatch.setattr(
            directory_client,
            "_signed_get",
            lambda url, tenant: {"data": [{"id": "t-b", "name": "Design"}]},
        )
        assert directory_client.list_shareable_teams("t-1") == (
            [{"id": "t-b", "name": "Design"}],
            False,
        )


class TestSourceServiceHeader:
    def test_identifies_itself_so_the_authorizer_can_resolve_it(self):
        # REQUEST authorizers do not receive the caller's IAM userArn; without this
        # header the signed call cannot be attributed and fails closed.
        assert directory_client._SOURCE_SERVICE == "CollectionsService"


class TestPagingAndPageSize:
    """The regression that made the picker unusable in a real tenant."""

    def test_requests_an_explicit_page_size(self, configured, monkeypatch):
        # GET /users defaults to pageSize=20. Sending nothing limited the picker to the
        # first 20 people in the tenant, and typeahead then searched only those 20.
        seen: list[str] = []

        def fake(url, tenant):
            seen.append(url)
            return {"data": {"items": [{"userId": "u-1", "email": "a@x.com"}]}}

        monkeypatch.setattr(directory_client, "_signed_get", fake)
        directory_client.list_shareable_users("t-1")
        assert "pageSize=" in seen[0]
        assert f"pageSize={directory_client._USERS_PAGE_SIZE}" in seen[0]

    def test_follows_the_cursor_across_pages(self, configured, monkeypatch):
        calls: list[str] = []

        def fake(url, tenant):
            calls.append(url)
            if len(calls) == 1:
                return {
                    "data": {
                        "items": [{"userId": "u-1", "email": "a@x.com"}],
                        "pagination": {"nextCursor": "page-2"},
                    }
                }
            return {"data": {"items": [{"userId": "u-2", "email": "b@x.com"}]}}

        monkeypatch.setattr(directory_client, "_signed_get", fake)
        rows, truncated = directory_client.list_shareable_users("t-1")
        assert [r["id"] for r in rows] == ["u-1", "u-2"]
        assert truncated is False
        assert len(calls) == 2

    def test_bounds_the_number_of_round_trips(self, configured, monkeypatch):
        # Eagerly fetched on every collection open, so an unbounded follow-the-cursor
        # loop would turn one navigation into arbitrarily many sequential calls.
        calls: list[str] = []

        def fake(url, tenant):
            calls.append(url)
            return {
                "data": {
                    "items": [{"userId": f"u-{len(calls)}", "email": "a@x.com"}],
                    "pagination": {"nextCursor": "more"},
                }
            }

        monkeypatch.setattr(directory_client, "_signed_get", fake)
        _, truncated = directory_client.list_shareable_users("t-1")
        assert len(calls) == directory_client._MAX_PAGES
        assert truncated is True

    def test_cursor_is_url_encoded(self, configured, monkeypatch):
        # An opaque cursor may contain characters that would otherwise break the query
        # string or inject another parameter.
        calls: list[str] = []

        def fake(url, tenant):
            calls.append(url)
            if len(calls) == 1:
                return {
                    "data": {
                        "items": [],
                        "pagination": {"nextCursor": "a b&c=d"},
                    }
                }
            return {"data": {"items": []}}

        monkeypatch.setattr(directory_client, "_signed_get", fake)
        directory_client.list_shareable_users("t-1")
        assert "a%20b%26c%3Dd" in calls[1]
        assert "&c=d" not in calls[1].replace("%26c%3Dd", "")


class TestMembership:
    """``has_user`` and ``has_team`` answer ``None`` unless the directory could say for sure."""

    def pages(self, monkeypatch, *pages):
        calls: list[str] = []

        def fake(url, tenant):
            calls.append(url)
            page = pages[min(len(calls), len(pages)) - 1]
            return page

        monkeypatch.setattr(directory_client, "_signed_get", fake)
        return calls

    def test_finds_a_user_on_a_later_page_and_stops(self, configured, monkeypatch):
        calls = self.pages(
            monkeypatch,
            {"data": {"items": [{"userId": "u-1"}], "pagination": {"nextCursor": "p2"}}},
            {"data": {"items": [{"userId": "u-2"}], "pagination": {"nextCursor": "p3"}}},
        )
        assert directory_client.SignedPrincipalDirectory().has_user("t-1", "u-2") is True
        assert len(calls) == 2

    def test_a_complete_listing_without_the_id_says_no(self, configured, monkeypatch):
        self.pages(monkeypatch, {"data": {"items": [{"teamId": "t-1"}]}})
        assert directory_client.SignedPrincipalDirectory().has_team("t-1", "t-9") is False

    def test_an_unreachable_directory_cannot_say(self, configured, monkeypatch):
        self.pages(monkeypatch, None)
        assert directory_client.SignedPrincipalDirectory().has_user("t-1", "u-1") is None

    def test_a_listing_cut_short_by_the_page_bound_cannot_say(self, configured, monkeypatch):
        self.pages(
            monkeypatch,
            {"data": {"items": [{"userId": "u-x"}], "pagination": {"nextCursor": "more"}}},
        )
        assert directory_client.SignedPrincipalDirectory().has_user("t-1", "u-9") is None

    def test_an_unconfigured_base_url_cannot_say(self, monkeypatch):
        monkeypatch.setattr(directory_client, "base_url_configured", lambda: False)
        assert directory_client.SignedPrincipalDirectory().has_user("t-1", "u-1") is None
