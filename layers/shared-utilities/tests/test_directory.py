"""Tests for the shared mentionable-directory client + service mention validation."""

from __future__ import annotations

from unittest.mock import patch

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


def test_candidate_to_dict_is_camel():
    c = MentionCandidate(kind="user", id="u1", display_name="Jane Doe", secondary="jane@x.com")
    assert c.to_dict() == {
        "kind": "user",
        "id": "u1",
        "displayName": "Jane Doe",
        "secondary": "jane@x.com",
    }
