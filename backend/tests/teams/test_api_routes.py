"""Unit tests for Teams API routes.

Tests route handler logic by calling route functions directly with mocked
service layer, and testing redirects via the resolver.

4.3, 4.6, 4.7, 5.1, 5.7, 6.1, 6.4, 8.1, 8.2, 8.3**
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Set TEAMS_TABLE_NAME before any route module imports (fail-fast pattern)
os.environ.setdefault("TEAMS_TABLE_NAME", "test-teams-table")

_src = str(Path(__file__).resolve().parents[2] / "src")
_teams_src = str(Path(__file__).resolve().parents[2] / "src" / "teams")
for p in (_src, _teams_src):
    if p not in sys.path:
        sys.path.insert(0, p)
import teams.domain.events  # noqa: F401
import teams.domain.validation  # noqa: F401
import teams.infra.users_client  # noqa: F401
from teams.domain.models import *  # noqa: F401,F403
from teams.domain.services import TeamsService  # noqa: F401
from teams.infra.repositories import TeamsRepository  # noqa: F401

for a, f in [
    ("domain", "teams.domain"),
    ("domain.models", "teams.domain.models"),
    ("domain.services", "teams.domain.services"),
    ("domain.events", "teams.domain.events"),
    ("domain.validation", "teams.domain.validation"),
    ("infra", "teams.infra"),
    ("infra.repositories", "teams.infra.repositories"),
    ("infra.users_client", "teams.infra.users_client"),
]:
    sys.modules.setdefault(a, sys.modules[f])
from api.handler import app  # noqa: E402

from teams.api.models import (
    CreateTeamRequest,  # noqa: E402
    UpdateTeamRequest,
)
from teams.domain.models import (
    TeamMember,  # noqa: E402
    TeamMetadata,
)

T, U = "t-test", "u-test"


def _team(**kw):
    d = {
        "tenant_id": T,
        "team_id": "tm-1",
        "name": "Test",
        "description": "d",
        "department": "Eng",
        "visibility": "public",
        "assigned_permission_sets": [],
        "member_count": 1,
        "status": "active",
        "created_at": "2026-01-01T00:00:00Z",
        "created_by": U,
        "updated_at": "2026-01-01T00:00:00Z",
        "updated_by": U,
        "version": 1,
    }
    d.update(kw)
    return TeamMetadata(**d)


def _member(**kw):
    d = {
        "tenant_id": T,
        "team_id": "tm-1",
        "user_id": "u-m1",
        "added_at": "2026-01-01T00:00:00Z",
        "added_by": U,
    }
    d.update(kw)
    return TeamMember(**d)


def _ctx():
    c = MagicMock()
    c.tenant_id = T
    c.user_id = U
    return c


def _svc():
    return MagicMock(spec=TeamsService)


def _evt(m, p, b=None, q=None):
    return {
        "httpMethod": m,
        "path": p,
        "resource": p,
        "pathParameters": None,
        "queryStringParameters": q,
        "multiValueQueryStringParameters": None,
        "headers": {
            "Content-Type": "application/json",
            "Host": "t.execute-api.us-east-1.amazonaws.com",
        },
        "multiValueHeaders": {},
        "requestContext": {
            "accountId": "1",
            "apiId": "t",
            "httpMethod": m,
            "identity": {"sourceIp": "127.0.0.1"},
            "path": p,
            "protocol": "HTTP/1.1",
            "requestId": "r",
            "requestTime": "01/Jan/2026:00:00:00 +0000",
            "requestTimeEpoch": 0,
            "resourceId": "r",
            "resourcePath": p,
            "stage": "test",
        },
        "body": json.dumps(b) if b else None,
        "isBase64Encoded": False,
        "stageVariables": None,
    }


def _resolve(m, p):
    r = app.resolve(_evt(m, p), MagicMock())
    h = {
        k: (v[0] if isinstance(v, list) and len(v) == 1 else v)
        for k, v in r.get("multiValueHeaders", {}).items()
    }
    r["headers"] = h
    return r


class TestCreateTeam:
    def test_success(self):
        s = _svc()
        s.create_team.return_value = _team(name="New")
        import api.routes.create_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "parse_request_body", return_value=CreateTeamRequest(name="New")),
        ):
            m.create_team()
        s.create_team.assert_called_once()
        req, uid = s.create_team.call_args[0]
        assert isinstance(req, CreateTeamRequest) and uid == U

    def test_no_id_field(self):
        assert not hasattr(CreateTeamRequest(name="X"), "id")

    def test_creator_passed(self):
        s = _svc()
        s.create_team.return_value = _team()
        import api.routes.create_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "parse_request_body", return_value=CreateTeamRequest(name="T")),
        ):
            m.create_team()
        _, uid = s.create_team.call_args[0]
        assert uid == U

    def test_name_validation(self):
        assert CreateTeamRequest(name="A" * 255).name == "A" * 255


class TestListTeams:
    def _run(self, s, **kw):
        import api.routes.list_teams as m

        d = {
            "page_size": 50,
            "cursor": None,
            "include_deleted": None,
            "visibility": None,
            "member_id": None,
        }
        d.update(kw)
        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            return m.list_teams(**d)

    def test_member_id_lists_that_users_teams(self):
        s = _svc()
        s.list_member_teams.return_value = [_team().to_api_response()]
        self._run(s, member_id="u-9")
        s.list_member_teams.assert_called_once_with("u-9")
        s.list_teams.assert_not_called()

    def test_success(self):
        s = _svc()
        s.list_teams.return_value = {
            "items": [_team().to_api_response()],
            "pagination": {"limit": 50, "nextToken": None, "hasMore": False},
        }
        self._run(s)
        s.list_teams.assert_called_once()

    def test_visibility_filter(self):
        s = _svc()
        s.list_teams.return_value = {
            "items": [],
            "pagination": {"limit": 50, "nextToken": None, "hasMore": False},
        }
        self._run(s, visibility="private")
        s.list_teams.assert_called_once()

    def test_reads_the_cursor_param_the_standard_hook_sends(self):
        """`createResourceHooks().useInfiniteList` sends `cursor`.

        Reading only `nextToken` meant a grid on the standard hook re-requested
        page one forever: duplicate rows, `hasMore` never clearing.
        """
        s = _svc()
        s.list_teams.return_value = {
            "items": [],
            "pagination": {"limit": 50, "nextToken": None, "hasMore": False},
        }
        self._run(s, cursor="tok-abc")
        assert s.list_teams.call_args.args[1] == "tok-abc"

    def test_include_deleted(self):
        s = _svc()
        s.list_teams.return_value = {
            "items": [],
            "pagination": {"limit": 50, "nextToken": None, "hasMore": False},
        }
        self._run(s, include_deleted="true")
        s.list_teams.assert_called_once()

    def test_pagination(self):
        s = _svc()
        s.list_teams.return_value = {
            "items": [_team().to_api_response()],
            "pagination": {"limit": 10, "nextToken": "abc", "hasMore": True},
        }
        self._run(s, page_size=10, cursor="prev")
        s.list_teams.assert_called_once()
        # Page size and cursor reach the service positionally, in that order.
        assert s.list_teams.call_args.args[:2] == (10, "prev")


class TestGetTeam:
    def test_success(self):
        s = _svc()
        s.get_team.return_value = _team()
        import api.routes.get_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            m.get_team("tm-1")
        s.get_team.assert_called_once_with("tm-1")

    def test_not_found(self):
        from shared_utilities.exceptions import NotFoundError

        s = _svc()
        s.get_team.side_effect = NotFoundError("not found")
        import api.routes.get_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            with pytest.raises(NotFoundError):
                m.get_team("tm-x")


class TestUpdateTeam:
    def test_success(self):
        s = _svc()
        s.update_team.return_value = _team(name="Up", version=2)
        import api.routes.update_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "parse_request_body", return_value=UpdateTeamRequest(name="Up")),
        ):
            m.update_team("tm-1")
            s.update_team.assert_called_once()

    def test_optimistic_locking(self):
        from shared_utilities.exceptions import NotFoundError

        s = _svc()
        s.update_team.side_effect = NotFoundError("version mismatch")
        import api.routes.update_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "parse_request_body", return_value=UpdateTeamRequest(name="N")),
        ):
            with pytest.raises(NotFoundError):
                m.update_team("tm-1")


class TestDeleteTeam:
    def test_soft_delete(self):
        s = _svc()
        s.delete_team.return_value = _team(
            status="deleted",
            deleted_at="2026-01-01T00:00:00Z",
            deleted_by=U,
            scheduled_purge_at="2026-04-01T00:00:00Z",
        )
        import api.routes.delete_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            m.delete_team("tm-1")
            s.delete_team.assert_called_once()

    def test_idempotent(self):
        s = _svc()
        s.delete_team.return_value = _team(
            status="deleted",
            deleted_at="2026-01-01T00:00:00Z",
            deleted_by=U,
            scheduled_purge_at="2026-04-01T00:00:00Z",
        )
        import api.routes.delete_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            m.delete_team("tm-1")
            s.delete_team.assert_called_once()


class TestRestoreTeam:
    def test_success(self):
        s = _svc()
        s.restore_team.return_value = _team(status="active")
        import api.routes.restore_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            m.restore_team("tm-1")
            s.restore_team.assert_called_once()

    def test_non_deleted_raises(self):
        from shared_utilities.exceptions import ValidationError

        s = _svc()
        s.restore_team.side_effect = ValidationError("not deleted", field="status")
        import api.routes.restore_team as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            with pytest.raises(ValidationError):
                m.restore_team("tm-active")


class TestManageMembers:
    def test_add_member(self):
        s = _svc()
        s.add_member.return_value = _member(user_id="u-new")
        import api.routes.manage_members as m

        ma = MagicMock()
        ma.current_event.json_body = {"userId": "u-new"}
        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "app", ma),
        ):
            m.add_member("tm-1")
        s.add_member.assert_called_once_with(
            "tm-1", "u-new", U, email="", given_name="", family_name=""
        )
        assert "role" not in _member().to_api_response()

    def test_add_member_with_no_name_in_the_users_list(self):
        """The users list answers null for a member with no given/family name. That
        null used to reach the member model as a 400, so such a member could not be
        added to any team."""
        s = _svc()
        s.add_member.return_value = _member(user_id="u-new")
        import api.routes.manage_members as m

        ma = MagicMock()
        ma.current_event.json_body = {"userId": "u-new"}
        listed = [{"userId": "u-new", "email": "n@x.test", "givenName": None, "familyName": None}]
        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "app", ma),
            patch("teams.infra.users_client.list_tenant_users", return_value=listed),
            patch("infra.users_client.list_tenant_users", return_value=listed, create=True),
        ):
            m.add_member("tm-1")
        s.add_member.assert_called_once_with(
            "tm-1", "u-new", U, email="n@x.test", given_name="", family_name=""
        )

    def test_add_member_missing_userid(self):
        import api.routes.manage_members as m
        from aws_lambda_powertools.event_handler.exceptions import BadRequestError

        ma = MagicMock()
        ma.current_event.json_body = {}
        with (
            patch.object(m, "_create_service", return_value=_svc()),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "app", ma),
        ):
            with pytest.raises(BadRequestError):
                m.add_member("tm-1")

    def test_remove_member(self):
        s = _svc()
        import api.routes.manage_members as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            m.remove_member("tm-1", "u-m1")
            s.remove_member.assert_called_once()

    def test_list_members(self):
        s = _svc()
        s.list_members.return_value = {
            "items": [_member().to_api_response()],
            "pagination": {"limit": 50, "nextToken": None, "hasMore": False},
        }
        import api.routes.manage_members as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            m.list_members("tm-1", page_size=50, cursor=None)
            s.list_members.assert_called_once()

    def test_list_members_pagination(self):
        s = _svc()
        s.list_members.return_value = {
            "items": [],
            "pagination": {"limit": 10, "nextToken": "n", "hasMore": True},
        }
        import api.routes.manage_members as m

        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
        ):
            m.list_members("tm-1", page_size=10, cursor="p")
            s.list_members.assert_called_once()

    def test_list_members_enriches_blank_profile(self):
        """A member row with blank email/name is backfilled from the
        Users Service so the UI shows a friendly name, not a raw UID."""
        s = _svc()
        # Regular-path member dict is snake_case with blank profile fields.
        s.list_members.return_value = {
            "items": [
                {
                    "user_id": "u-blank",
                    "team_id": "tm-1",
                    "email": "",
                    "given_name": "",
                    "family_name": "",
                    "added_at": "2026-01-01T00:00:00Z",
                }
            ],
            "pagination": {"limit": 50, "nextToken": None, "hasMore": False},
        }
        import api.routes.manage_members as m

        fake_users = [
            {
                "userId": "u-blank",
                "email": "blank@example.com",
                "givenName": "Real",
                "familyName": "Name",
            }
        ]
        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch(
                "teams.infra.users_client.list_tenant_users",
                return_value=fake_users,
            ),
        ):
            items: list[dict] = []
            m._enrich_member_profiles(T, s.list_members.return_value["items"])
            items = s.list_members.return_value["items"]

        assert items[0]["email"] == "blank@example.com"
        assert items[0]["given_name"] == "Real"
        assert items[0]["family_name"] == "Name"

    def test_list_members_no_enrichment_when_populated(self):
        """A fully denormalized list triggers no Users-Service lookup."""
        import api.routes.manage_members as m

        populated = [
            {
                "user_id": "u-ok",
                "email": "ok@example.com",
                "given_name": "OK",
                "family_name": "User",
            }
        ]
        with patch(
            "teams.infra.users_client.list_tenant_users",
            side_effect=AssertionError("should not be called"),
        ):
            m._enrich_member_profiles(T, populated)
        # Unchanged, and no lookup was attempted.
        assert populated[0]["email"] == "ok@example.com"


class TestUpdatePermissionSets:
    def test_success(self):
        s = _svc()
        s.update_permission_sets.return_value = _team(assigned_permission_sets=["ps-e", "ps-v"])
        import api.routes.update_permission_sets as m

        ma = MagicMock()
        ma.current_event.json_body = {"permissionSetIds": ["ps-e", "ps-v"]}
        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "app", ma),
        ):
            m.update_permission_sets("tm-1")
        s.update_permission_sets.assert_called_once_with("tm-1", ["ps-e", "ps-v"], U)

    def test_validation_error(self):
        from shared_utilities.exceptions import ValidationError

        s = _svc()
        s.update_permission_sets.side_effect = ValidationError("too many", field="ps")
        import api.routes.update_permission_sets as m

        ma = MagicMock()
        ma.current_event.json_body = {"permissionSetIds": ["ps-" + str(i) for i in range(100)]}
        with (
            patch.object(m, "_create_service", return_value=s),
            patch.object(m, "get_current_context", return_value=_ctx()),
            patch.object(m, "app", ma),
        ):
            with pytest.raises(ValidationError):
                m.update_permission_sets("tm-1")


# ===========================================================================
# Fail-fast on missing TEAMS_TABLE_NAME
# ===========================================================================

import importlib


class TestFailFastMissingTeamsTableName:
    """Fail-fast on missing TEAMS_TABLE_NAME.

    For each of the eight route files, importing the module without
    TEAMS_TABLE_NAME set raises KeyError at module load time.

    """

    ROUTE_MODULES = [
        "api.routes.create_team",
        "api.routes.get_team",
        "api.routes.list_teams",
        "api.routes.update_team",
        "api.routes.delete_team",
        "api.routes.restore_team",
        "api.routes.update_permission_sets",
        "api.routes.manage_members",
    ]

    @pytest.mark.parametrize("module_name", ROUTE_MODULES)
    def test_import_without_env_var_raises_key_error(self, module_name: str):
        """

        Importing a route module without TEAMS_TABLE_NAME in the environment
        must raise KeyError at module load time (fail-fast).
        """
        # Remove the module from sys.modules so importlib reloads it
        saved_modules = {}
        for key in list(sys.modules.keys()):
            if key == module_name or key.startswith(module_name + "."):
                saved_modules[key] = sys.modules.pop(key)

        # Remove TEAMS_TABLE_NAME from env
        saved_val = os.environ.pop("TEAMS_TABLE_NAME", None)
        try:
            with pytest.raises(KeyError, match="TEAMS_TABLE_NAME"):
                importlib.import_module(module_name)
        finally:
            # Restore env var and cached modules
            if saved_val is not None:
                os.environ["TEAMS_TABLE_NAME"] = saved_val
            sys.modules.update(saved_modules)
