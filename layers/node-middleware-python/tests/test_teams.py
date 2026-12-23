"""Team members client: pages to the end, at most 500 members, email only when asked."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core import service_urls
from medialake_node_core.errors import NodePermanentError
from medialake_node_core.service_errors import ServiceDeniedError, ServiceFailedError
from medialake_node_core.service_urls import ServicePaths
from medialake_node_core.teams import (
    MAX_TEAM_MEMBERS,
    TeamTooLargeError,
    list_team_members,
)

BASE = "https://api.example.com/v1"


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _resp(status: int, body=None) -> MagicMock:
    return MagicMock(status_code=status, json=MagicMock(return_value=body))


def _page(start: int, count: int, cursor: str | None) -> MagicMock:
    items = [
        {
            "userId": f"u-{i}",
            "email": f"u{i}@example.com",
            "givenName": "Given",
            "familyName": "Family",
            "addedAt": "2026-01-01T00:00:00Z",
            "addedBy": "admin",
        }
        for i in range(start, start + count)
    ]
    return _resp(
        200,
        {
            "data": {
                "items": items,
                "pagination": {"nextCursor": cursor, "hasMore": cursor is not None},
            }
        },
    )


def test_teams_path_is_on_the_service_paths():
    assert ServicePaths.TEAMS == "/teams"


def test_one_page_returns_user_ids_only_by_default():
    http = MagicMock()
    http.get.return_value = _page(0, 2, None)
    members = list_team_members(http, "team-1")
    assert members == [{"user_id": "u-0"}, {"user_id": "u-1"}]
    http.get.assert_called_once_with(f"{BASE}/teams/team-1/members", params={"pageSize": 100})


def test_email_is_returned_only_when_asked():
    http = MagicMock()
    http.get.return_value = _page(0, 1, None)
    assert list_team_members(http, "team-1", include_email=True) == [
        {"user_id": "u-0", "email": "u0@example.com"}
    ]


def test_pages_are_followed_with_the_cursor():
    http = MagicMock()
    http.get.side_effect = [_page(0, 100, "c1"), _page(100, 100, "c2"), _page(200, 5, None)]
    members = list_team_members(http, "team-1")
    assert len(members) == 205
    assert members[-1] == {"user_id": "u-204"}
    calls = http.get.call_args_list
    assert calls[1].kwargs["params"] == {"pageSize": 100, "cursor": "c1"}
    assert calls[2].kwargs["params"] == {"pageSize": 100, "cursor": "c2"}


def test_exactly_500_members_is_allowed():
    http = MagicMock()
    http.get.side_effect = [_page(i * 100, 100, f"c{i}" if i < 4 else None) for i in range(5)]
    assert len(list_team_members(http, "team-1")) == MAX_TEAM_MEMBERS == 500


def test_more_than_500_members_fails_and_stops_reading():
    http = MagicMock()
    http.get.side_effect = [_page(i * 100, 100, f"c{i}") for i in range(6)]
    with pytest.raises(TeamTooLargeError) as excinfo:
        list_team_members(http, "team-1")
    assert isinstance(excinfo.value, NodePermanentError)
    assert excinfo.value.team_id == "team-1"
    assert http.get.call_count == 6


def test_a_lower_cap_is_honoured():
    http = MagicMock()
    http.get.return_value = _page(0, 3, None)
    with pytest.raises(TeamTooLargeError):
        list_team_members(http, "team-1", max_members=2)


def test_the_cap_cannot_be_raised_above_500():
    with pytest.raises(NodePermanentError):
        list_team_members(MagicMock(), "team-1", max_members=501)


def test_a_missing_team_is_none():
    http = MagicMock()
    http.get.return_value = _resp(404, {"error": {"code": "NOT_FOUND", "message": "no team"}})
    assert list_team_members(http, "team-x") is None


def test_the_team_id_is_quoted():
    http = MagicMock()
    http.get.return_value = _page(0, 0, None)
    assert list_team_members(http, "a/b") == []
    assert http.get.call_args.args[0] == f"{BASE}/teams/a%2Fb/members"


def test_a_member_row_without_a_user_id_is_skipped():
    http = MagicMock()
    http.get.return_value = _resp(
        200, {"data": {"items": [{"email": "x@example.com"}, {"userId": "u-1"}]}}
    )
    assert list_team_members(http, "team-1") == [{"user_id": "u-1"}]


def test_refusals_keep_their_classes():
    http = MagicMock()
    http.get.return_value = _resp(403, {"error": {"code": "FORBIDDEN"}})
    with pytest.raises(ServiceDeniedError):
        list_team_members(http, "team-1")
    http.get.return_value = _resp(500, {})
    with pytest.raises(ServiceFailedError):
        list_team_members(http, "team-1")
