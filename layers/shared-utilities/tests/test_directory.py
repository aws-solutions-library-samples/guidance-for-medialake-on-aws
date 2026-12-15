"""Tests for the shared mentionable-directory client + service mention validation."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from shared_utilities.directory import MentionCandidate, search_mentionable

_USERS = [
    {"userId": "u1", "email": "jane@x.com", "givenName": "Jane", "familyName": "Doe"},
    {"userId": "u2", "email": "john@x.com", "givenName": "John", "familyName": "Smith"},
    {"userId": "u3", "email": "amir@x.com", "givenName": "Amir", "familyName": "Khan"},
]


def _patch_users(users=_USERS):
    return patch("shared_utilities.directory.list_tenant_users", return_value=users)


def test_search_returns_sorted_user_candidates():
    with _patch_users():
        out = search_mentionable("t1", kind="user", source_service="AssetsService")
    assert [c.id for c in out] == ["u3", "u1", "u2"]  # Amir, Jane, John
    assert all(isinstance(c, MentionCandidate) and c.kind == "user" for c in out)


def test_search_filters_by_query_name_or_email():
    with _patch_users():
        by_name = search_mentionable("t1", query="jane", source_service="AssetsService")
        by_email = search_mentionable("t1", query="john@x", source_service="AssetsService")
    assert [c.id for c in by_name] == ["u1"]
    assert [c.id for c in by_email] == ["u2"]


def test_search_respects_limit():
    with _patch_users():
        out = search_mentionable("t1", limit=2, source_service="AssetsService")
    assert len(out) == 2


_TEAMS = [
    {"teamId": "t-eng", "name": "Engineering", "description": "Builders"},
    {"teamId": "t-design", "name": "Design"},
]


def test_search_team_kind_resolves_teams():
    with patch("shared_utilities.directory.list_tenant_teams", return_value=_TEAMS):
        out = search_mentionable("t1", kind="team", source_service="AssetsService")
    assert [(c.kind, c.id) for c in out] == [("team", "t-design"), ("team", "t-eng")]


def test_search_all_kind_merges_users_and_teams():
    with _patch_users(), patch("shared_utilities.directory.list_tenant_teams", return_value=_TEAMS):
        out = search_mentionable("t1", kind="all", source_service="AssetsService")
    kinds = {c.kind for c in out}
    assert kinds == {"user", "team"}


def test_list_team_member_ids_extracts_user_ids():
    from shared_utilities.directory import list_team_member_ids

    body = {"data": {"items": [{"userId": "m1"}, {"userId": "m2"}, {"memberId": "m3"}]}}
    with (
        patch(
            "shared_utilities.directory._service_url_or_none",
            return_value="https://x/teams/t/members",
        ),
        patch("shared_utilities.directory._signed_get", return_value=body),
    ):
        ids = list_team_member_ids("t1", "team-1", source_service="NotificationsService")
    assert ids == ["m1", "m2", "m3"]


class TestTenantAdminIds:
    def _call(self, body, url="https://x/permissions/tenant-admins"):
        from shared_utilities.directory import list_tenant_admin_ids

        with (
            patch("shared_utilities.directory._service_url_or_none", return_value=url),
            patch("shared_utilities.directory._signed_get", return_value=body) as signed,
        ):
            return list_tenant_admin_ids("t1", source_service="NotificationsService"), signed

    def test_returns_the_user_ids(self):
        ids, signed = self._call({"data": {"userIds": ["u1", "u2"]}})
        assert ids == ["u1", "u2"]
        assert signed.call_args.kwargs == {
            "tenant_id": "t1",
            "source_service": "NotificationsService",
        }

    def test_no_administrator_is_an_empty_list(self):
        assert self._call({"data": {"userIds": []}})[0] == []

    @pytest.mark.parametrize("body", [None, {}, {"data": {}}, {"data": {"userIds": "u1"}}])
    def test_a_failed_or_unreadable_lookup_is_none_not_empty(self, body):
        assert self._call(body)[0] is None

    def test_no_base_url_is_none(self):
        assert self._call({"data": {"userIds": ["u1"]}}, url=None)[0] is None


def test_candidate_to_dict_is_camel():
    c = MentionCandidate(kind="user", id="u1", display_name="Jane Doe", secondary="jane@x.com")
    assert c.to_dict() == {
        "kind": "user",
        "id": "u1",
        "displayName": "Jane Doe",
        "secondary": "jane@x.com",
    }


def _signed_get_failing_with(error):
    """Run ``_signed_get`` with credentials present and the HTTP call raising ``error``."""
    import logging

    from shared_utilities import directory

    class Creds:
        def get_frozen_credentials(self):
            return object()

    class Session:
        def get_credentials(self):
            return Creds()

    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    directory.logger.addHandler(handler)
    try:
        with (
            patch.object(directory, "base_url_configured", return_value=True),
            patch("botocore.session.Session", return_value=Session()),
            patch("shared_utilities.service_signing.sign_platform_request"),
            patch.object(directory.urllib.request, "urlopen", side_effect=error),
        ):
            result = directory._signed_get(
                "https://api.example/teams/t/members", tenant_id="t1", source_service="X"
            )
    finally:
        directory.logger.removeHandler(handler)
    return result, records


def test_a_missing_directory_entry_is_a_warning_not_an_error():
    import urllib.error

    error = urllib.error.HTTPError("https://api.example/x", 404, "Not Found", {}, None)
    result, records = _signed_get_failing_with(error)
    assert result is None
    assert [r.levelname for r in records] == ["WARNING"]


def test_a_failing_directory_call_is_still_an_error():
    import urllib.error

    error = urllib.error.HTTPError("https://api.example/x", 500, "Server Error", {}, None)
    result, records = _signed_get_failing_with(error)
    assert result is None
    assert [r.levelname for r in records] == ["ERROR"]
