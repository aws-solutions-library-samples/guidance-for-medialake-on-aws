"""Contract-first tests for the three teams agents read routes.

These are the teams-owned, service-only read routes the agents service calls in
place of direct table reads:

  * check team admin        — GET  /teams/<team_id>/admin-check?tenantId&userId
  * keep the existing teams — POST /teams/keep-existing  {tenantId, teamIds}
  * list a team's members   — GET  /teams/<team_id>/member-ids?tenantId[&cursor&pageSize]

They are served by ``/teams/{proxy+}`` and authorized by the shared custom
authorizer's IAM strategy (the caller's seeded ceiling must hold the route's
capability). The shared middleware installs the authorizer's context, and the
teams guard then requires an agents service identity from the IAM strategy and a
tenant equal to the declared ``tenantId`` parameter BEFORE any route code runs. Only
``agents-api`` may call all three; ``collections-service`` and ``pipelines-api`` may
call admin-check alone. The ``agents-interceptor`` principal was removed and is
refused everywhere.

Order: contract-first. These tests fail before ``agents_team_keys.py`` and the
``agents_service_guard`` helper exist (ModuleNotFoundError at import), then pass.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import jsonschema
import pytest

# Fail-fast env the teams route modules expect.
os.environ.setdefault("TEAMS_TABLE_NAME", "test-teams-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_REPO_ROOT = Path(__file__).resolve().parents[3]
_src = str(_REPO_ROOT / "backend" / "src")
_teams_src = str(_REPO_ROOT / "backend" / "src" / "teams")
_teams_api = str(_REPO_ROOT / "backend" / "src" / "teams" / "api")
for _p in (_src, _teams_src, _teams_api):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Reproduce the Lambda bare-import layout (mirrors conftest.py / test_api_routes.py).
import teams.api.models  # noqa: E402,F401
import teams.domain.events  # noqa: E402,F401
import teams.domain.models  # noqa: E402,F401
import teams.domain.validation  # noqa: E402,F401
import teams.infra.repositories  # noqa: E402,F401
import teams.infra.users_client  # noqa: E402,F401

for _a, _f in [
    ("domain", "teams.domain"),
    ("domain.models", "teams.domain.models"),
    ("domain.events", "teams.domain.events"),
    ("domain.validation", "teams.domain.validation"),
    ("infra", "teams.infra"),
    ("infra.repositories", "teams.infra.repositories"),
    ("infra.users_client", "teams.infra.users_client"),
    ("models", "teams.api.models"),
]:
    sys.modules.setdefault(_a, sys.modules[_f])

import teams.domain.services  # noqa: E402,F401

sys.modules.setdefault("domain.services", sys.modules["teams.domain.services"])

from teams.domain.models import TeamMember, TeamMetadata  # noqa: E402

# ---------------------------------------------------------------------------
# team-keys schema — the key shapes the three answers are derived from.
# ---------------------------------------------------------------------------
_C15_SCHEMA_PATH = _REPO_ROOT / "contracts" / "teams" / "team-keys.schema.json"
_C15_SCHEMA = json.loads(_C15_SCHEMA_PATH.read_text(encoding="utf-8"))

TENANT = "t-aaa"
OTHER_TENANT = "t-bbb"
TEAM = "tm-1"


#: The authorizer context the custom authorizer's IAM strategy emits for a service.
def _service(principal_id: str, tenant_id: str = TENANT, strategy: str = "iam") -> dict:
    return {
        "principalType": "service",
        "principalId": principal_id,
        "tenantId": tenant_id,
        "authStrategy": strategy,
    }


AGENTS_API = _service("agents-api")
STRANGER = _service("connector-worker")
COLLECTIONS = _service("collections-service")


def _team(**kw) -> TeamMetadata:
    d = {
        "tenant_id": TENANT,
        "team_id": TEAM,
        "name": "Platform",
        "description": "d",
        "department": "Eng",
        "visibility": "public",
        "assigned_permission_sets": [],
        "member_count": 2,
        "status": "active",
        "is_system": False,
        "created_at": "2026-01-01T00:00:00Z",
        "created_by": "u",
        "updated_at": "2026-01-01T00:00:00Z",
        "updated_by": "u",
        "version": 1,
    }
    d.update(kw)
    return TeamMetadata(**d)


def _member(user_id: str) -> TeamMember:
    return TeamMember(
        tenant_id=TENANT,
        team_id=TEAM,
        user_id=user_id,
        added_at="2026-01-01T00:00:00Z",
        added_by="u",
    )


def _routes_module():
    """Import the (not-yet-existing) route module fresh with the handler app."""
    # The routes register on the shared app via ``from handler import app``.
    import api.handler  # noqa: F401

    return importlib.import_module("api.routes.agents_team_keys")


def _guard_module():
    return importlib.import_module("agents_service_guard")


def _event(method: str, path: str, *, authorizer: dict | None, query=None, body=None) -> dict:
    """An API Gateway proxy event for the ``/teams/{proxy+}`` CUSTOM method.

    ``authorizer`` is the custom authorizer's context. The current request
    context is installed from the event exactly as the shared middleware does.
    """
    from shared_utilities.middleware import _build_request_context
    from shared_utilities.request_context import set_request_context

    event = {
        "httpMethod": method,
        "path": path,
        "resource": "/teams/{proxy+}",
        "pathParameters": {"proxy": path.removeprefix("/teams/")},
        "queryStringParameters": query,
        "multiValueQueryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "multiValueHeaders": {},
        "requestContext": {
            "accountId": "123456789012",
            "apiId": "t",
            "httpMethod": method,
            "identity": {"sourceIp": "127.0.0.1"},
            "path": path,
            "resourcePath": "/teams/{proxy+}",
            "stage": "v1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "stageVariables": None,
    }
    if authorizer is not None:
        event["requestContext"]["authorizer"] = authorizer
    set_request_context(_build_request_context(event))
    return event


def _resolve(event: dict) -> dict:
    import api.handler as h

    return h.app.resolve(event, MagicMock())


# ---------------------------------------------------------------------------
# 1. Responses conform to the team-keys contract.
# ---------------------------------------------------------------------------
class TestRoutesMatchTeamKeysSchemaC15:
    def test_routes_match_team_keys_schema_C15(self):
        mod = _routes_module()

        # --- check team admin: derived from the team_admin_row key shape ---
        repo = MagicMock()
        repo.is_team_admin.return_value = True
        with (
            patch.object(mod, "_repo", return_value=repo),
            patch.object(mod, "get_current_context", return_value=_ctx(TENANT)),
        ):
            resp = mod.check_team_admin(TEAM)
        body = _body(resp)
        assert body["isAdmin"] is True
        assert body["teamId"] == TEAM
        # The answer is the existence of TENANT#..#TEAM#..  /  ADMIN#user key.
        admin_key = {
            "PK": f"TENANT#{TENANT}#TEAM#{TEAM}",
            "SK": f"ADMIN#{body['userId']}",
        }
        jsonschema.validate(admin_key, _C15_SCHEMA["$defs"]["team_admin_row"])

        # --- keep existing teams: derived from the team_row key shape ---
        repo2 = MagicMock()
        repo2.get_team.side_effect = lambda tid: _team(team_id=tid) if tid == TEAM else None
        with (
            patch.object(mod, "_repo", return_value=repo2),
            patch.object(mod, "get_current_context", return_value=_ctx(TENANT)),
            patch.object(
                mod,
                "parse_request_body",
                return_value=mod.KeepExistingTeamsRequest(
                    tenant_id=TENANT, team_ids=[TEAM, "ghost"]
                ),
            ),
        ):
            resp = mod.keep_existing_teams()
        body = _body(resp)
        kept = {t["teamId"]: t for t in body["teams"]}
        assert set(kept) == {TEAM}  # ghost dropped (no team row → not kept)
        assert kept[TEAM]["teamName"] == "Platform"
        for team_id in kept:
            jsonschema.validate(
                {"PK": f"TENANT#{TENANT}#TEAM#{team_id}", "SK": "METADATA"},
                _C15_SCHEMA["$defs"]["team_row"],
            )

        # --- list member ids: paged member user ids ---
        repo3 = MagicMock()
        repo3.list_members.return_value = ([_member("u1"), _member("u2")], None)
        with (
            patch.object(mod, "_repo", return_value=repo3),
            patch.object(mod, "get_current_context", return_value=_ctx(TENANT)),
        ):
            resp = mod.list_member_ids(TEAM)
        body = _body(resp)
        assert body["items"] == ["u1", "u2"]
        assert "pagination" in body


# ---------------------------------------------------------------------------
# 2. Only the agents service identities may call.
# ---------------------------------------------------------------------------
class TestOnlyAgentsServiceMayCallBR21:
    def test_only_agents_service_may_call_BR21(self):
        guard = _guard_module()

        # agents-api → principal, for all three routes.
        for method, path, kw in (
            ("GET", f"/teams/{TEAM}/admin-check", {"query": {"tenantId": TENANT, "userId": "u1"}}),
            ("GET", f"/teams/{TEAM}/member-ids", {"query": {"tenantId": TENANT}}),
            ("POST", "/teams/keep-existing", {"body": {"tenantId": TENANT, "teamIds": [TEAM]}}),
        ):
            api_ctx = guard.build_service_context(_event(method, path, authorizer=AGENTS_API, **kw))
            assert api_ctx.is_service is True
            assert api_ctx.principal_id == "agents-api"
            assert api_ctx.tenant_id == TENANT

        from shared_utilities.exceptions import ForbiddenError

        # A user token (Cognito claims or the custom authorizer's user context),
        # an API key, a gateway call and another service are refused.
        refused = (
            {"claims": {"sub": "u1", "custom:tenant_id": TENANT}},
            {
                "principalType": "user",
                "principalId": "u1",
                "tenantId": TENANT,
                "authStrategy": "jwt",
            },
            {
                "principalType": "api_key",
                "principalId": "k1",
                "tenantId": TENANT,
                "authStrategy": "api_key",
            },
            _service("agents-api", strategy="gateway"),
            STRANGER,
            None,
        )
        for authorizer in refused:
            with pytest.raises(ForbiddenError):
                guard.build_service_context(
                    _event(
                        "POST",
                        "/teams/keep-existing",
                        authorizer=authorizer,
                        body={"tenantId": TENANT, "teamIds": [TEAM]},
                    )
                )

    def test_the_retired_interceptor_principal_is_refused_on_every_route(self):
        """The agents-interceptor principal is gone: no route admits it, whatever the env."""
        guard = _guard_module()
        from shared_utilities.exceptions import ForbiddenError

        interceptor = _service("agents-interceptor")
        with patch.dict(os.environ, {"AGENTS_INTERCEPTOR_ROLE_NAME": "x-agents-interceptor"}):
            for method, path, query, body in (
                ("POST", "/teams/keep-existing", None, {"tenantId": TENANT, "teamIds": [TEAM]}),
                ("GET", f"/teams/{TEAM}/admin-check", {"tenantId": TENANT, "userId": "u1"}, None),
                ("GET", f"/teams/{TEAM}/member-ids", {"tenantId": TENANT}, None),
            ):
                with pytest.raises(ForbiddenError):
                    guard.build_service_context(
                        _event(method, path, authorizer=interceptor, query=query, body=body)
                    )

    def test_pipelines_api_may_call_admin_check_only(self):
        """Pipelines asks who may run a pipeline as a team, with admin-check and nothing else."""
        guard = _guard_module()
        from shared_utilities.exceptions import ForbiddenError

        pipelines = _service("pipelines-api")
        ctx = guard.build_service_context(
            _event(
                "GET",
                f"/teams/{TEAM}/admin-check",
                authorizer=pipelines,
                query={"tenantId": TENANT, "userId": "u1"},
            )
        )
        assert ctx.principal_id == "pipelines-api"
        for method, path, query, body in (
            ("GET", f"/teams/{TEAM}/member-ids", {"tenantId": TENANT}, None),
            ("POST", "/teams/keep-existing", None, {"tenantId": TENANT, "teamIds": [TEAM]}),
            ("POST", f"/teams/{TEAM}/admin-check", {"tenantId": TENANT}, None),
        ):
            with pytest.raises(ForbiddenError):
                guard.build_service_context(
                    _event(method, path, authorizer=pipelines, query=query, body=body)
                )
        with pytest.raises(ForbiddenError):
            guard.build_service_context(
                _event(
                    "GET",
                    f"/teams/{TEAM}/admin-check",
                    authorizer=pipelines,
                    query={"tenantId": "another-tenant", "userId": "u1"},
                )
            )

    def test_collections_service_may_call_admin_check_only(self):
        """Collections resolves a caller's team role with admin-check and nothing else."""
        guard = _guard_module()
        from shared_utilities.exceptions import ForbiddenError

        ctx = guard.build_service_context(
            _event(
                "GET",
                f"/teams/{TEAM}/admin-check",
                authorizer=COLLECTIONS,
                query={"tenantId": TENANT, "userId": "u1"},
            )
        )
        assert ctx.principal_id == "collections-service"
        for method, path, query, body in (
            ("GET", f"/teams/{TEAM}/member-ids", {"tenantId": TENANT}, None),
            ("POST", "/teams/keep-existing", None, {"tenantId": TENANT, "teamIds": [TEAM]}),
            ("POST", f"/teams/{TEAM}/admin-check", {"tenantId": TENANT}, None),
        ):
            with pytest.raises(ForbiddenError):
                guard.build_service_context(
                    _event(method, path, authorizer=COLLECTIONS, query=query, body=body)
                )
        # A tenant that differs from the signed one is still refused.
        with pytest.raises(ForbiddenError):
            guard.build_service_context(
                _event(
                    "GET",
                    f"/teams/{TEAM}/admin-check",
                    authorizer=COLLECTIONS,
                    query={"tenantId": "other", "userId": "u1"},
                )
            )


# ---------------------------------------------------------------------------
# 2b. teams:read on a service-route caller opens admin-check and nothing else.
# ---------------------------------------------------------------------------
#: The teams:read routes in the authorizer's table. A new one must be reviewed
#: against the scoped service callers before this list grows.
_TEAMS_READ_ROUTES = {
    ("GET", "teams/*"),
    ("GET", "teams/*/admins"),
    ("GET", "teams/*/admin-check"),
}


class TestScopedServiceCallersReachAdminCheckOnly:
    """agents-api, collections-service and pipelines-api hold ``teams:read`` for
    admin-check. The authorizer maps the same capability to GET /teams/{id} and
    GET /teams/{id}/admins, so the Teams Lambda refuses them there."""

    @pytest.fixture(autouse=True)
    def _clear_context(self):
        """The service context these tests install must not reach a later test."""
        from shared_utilities.request_context import clear_request_context

        yield
        clear_request_context()

    @pytest.mark.parametrize("principal", ["agents-api", "collections-service", "pipelines-api"])
    @pytest.mark.parametrize("path", [f"/teams/{TEAM}", f"/teams/{TEAM}/admins"])
    def test_a_scoped_service_caller_is_refused_on_the_other_teams_read_routes(
        self, principal, path
    ):
        import api.handler  # noqa: F401

        from shared_utilities.exceptions import ForbiddenError

        if path.endswith("/admins"):
            route = importlib.import_module("api.routes.manage_team_admins").list_team_admins
        else:
            route = importlib.import_module("api.routes.get_team").get_team
        _event("GET", path, authorizer=_service(principal))
        with pytest.raises(ForbiddenError):
            route(TEAM)

    def test_a_user_and_another_service_are_not_refused_by_this_check(self):
        guard = _guard_module()
        for authorizer in (
            {
                "principalType": "user",
                "principalId": "u1",
                "tenantId": TENANT,
                "authStrategy": "jwt",
            },
            _service("users-service"),
            _service("nodes-api"),
        ):
            _event("GET", f"/teams/{TEAM}", authorizer=authorizer)
            guard.refuse_scoped_service_callers()

    def test_the_teams_read_routes_are_the_reviewed_set(self):
        source = (
            _REPO_ROOT / "backend" / "src" / "auth" / "custom_authorizer" / "route_permissions.py"
        ).read_text(encoding="utf-8")
        import re

        found = {
            (m.group(1), m.group(2))
            for m in re.finditer(r'\("([A-Z]+)",\s*"([^"]+)"\):\s*"teams:read"', source)
        }
        assert found == _TEAMS_READ_ROUTES


# ---------------------------------------------------------------------------
# 3. The handler answers for the tenant named in the request parameter.
# ---------------------------------------------------------------------------
class TestAnswersForNamedTenant:
    def test_answers_for_named_tenant(self):
        guard = _guard_module()

        # The context tenant is the authorizer's (X-Tenant-ID), and the declared
        # tenantId parameter must name the same tenant.
        ctx = guard.build_service_context(
            _event(
                "GET",
                f"/teams/{TEAM}/admin-check",
                authorizer=_service("agents-api", OTHER_TENANT),
                query={"tenantId": OTHER_TENANT, "userId": "u1"},
            )
        )
        assert ctx.tenant_id == OTHER_TENANT

        from shared_utilities.exceptions import ForbiddenError, ValidationError

        # A declared tenant that is not the caller's is refused.
        with pytest.raises(ForbiddenError):
            guard.build_service_context(
                _event(
                    "GET",
                    f"/teams/{TEAM}/admin-check",
                    authorizer=AGENTS_API,
                    query={"tenantId": OTHER_TENANT, "userId": "u1"},
                )
            )

        # A caller with no tenant is refused.
        with pytest.raises(ForbiddenError):
            guard.build_service_context(
                _event(
                    "GET",
                    f"/teams/{TEAM}/admin-check",
                    authorizer=_service("agents-api", ""),
                    query={"tenantId": TENANT, "userId": "u1"},
                )
            )

        # A missing tenantId parameter fails closed (no reserved/default tenant).
        with pytest.raises((ForbiddenError, ValidationError)):
            guard.build_service_context(
                _event(
                    "GET",
                    f"/teams/{TEAM}/admin-check",
                    authorizer=AGENTS_API,
                    query={"userId": "u1"},
                )
            )

    def test_repo_is_scoped_to_the_named_tenant(self):
        """The route builds its repository on the context tenant, never a body field."""
        mod = _routes_module()
        captured = {}

        def _fake_repo():
            captured["tenant"] = mod.get_current_context().tenant_id
            repo = MagicMock()
            repo.is_team_admin.return_value = False
            return repo

        with (
            patch.object(mod, "get_current_context", return_value=_ctx(OTHER_TENANT)),
            patch.object(mod, "_repo", side_effect=_fake_repo),
        ):
            resp = mod.check_team_admin(TEAM)
        assert captured["tenant"] == OTHER_TENANT
        assert _body(resp)["isAdmin"] is False


# ---------------------------------------------------------------------------
# 4. Failure handling: a tenant mismatch finds nothing.
# ---------------------------------------------------------------------------
class TestFailureHandling:
    def test_failure_handling(self):
        mod = _routes_module()

        # Unknown team → not an admin, not kept (the answer, not an error —).
        repo = MagicMock()
        repo.is_team_admin.return_value = False
        repo.get_team.return_value = None
        with (
            patch.object(mod, "_repo", return_value=repo),
            patch.object(mod, "get_current_context", return_value=_ctx(TENANT)),
        ):
            resp = mod.check_team_admin("ghost")
            assert _body(resp)["isAdmin"] is False

            with patch.object(
                mod,
                "parse_request_body",
                return_value=mod.KeepExistingTeamsRequest(tenant_id=TENANT, team_ids=["ghost"]),
            ):
                resp = mod.keep_existing_teams()
            assert _body(resp)["teams"] == []

    def test_member_ids_page_capped_at_50(self):
        """List a team's members, paged, at most 50 per call."""
        mod = _routes_module()
        repo = MagicMock()
        repo.list_members.return_value = ([], None)
        with (
            patch.object(mod, "_repo", return_value=repo),
            patch.object(mod, "get_current_context", return_value=_ctx(TENANT)),
        ):
            mod.list_member_ids(TEAM, page_size=1000)
        _, kwargs = repo.list_members.call_args
        limit = kwargs.get(
            "limit",
            repo.list_members.call_args[0][1] if len(repo.list_members.call_args[0]) > 1 else None,
        )
        assert limit is not None and limit <= 50


# ---------------------------------------------------------------------------
# 5. The guard reads only the authorizer's identity.
# ---------------------------------------------------------------------------
class TestAuthorizerIdentityBinding:
    def test_a_signer_arn_on_the_event_grants_nothing(self):
        """The old AWS_IAM signal (``identity.userArn``) never arrives on a CUSTOM
        method; if an event carried one it must not stand in for the authorizer."""
        guard = _guard_module()
        from shared_utilities.exceptions import ForbiddenError

        event = _event(
            "POST",
            "/teams/keep-existing",
            authorizer=None,
            body={"tenantId": TENANT, "teamIds": [TEAM]},
        )
        event["requestContext"]["identity"]["userArn"] = (
            "arn:aws:sts::123456789012:assumed-role/ml2-dev-agents-api/s"
        )
        with pytest.raises(ForbiddenError):
            guard.build_service_context(event)

    def test_the_guard_runs_even_when_the_middleware_built_a_service_context(self):
        """A service context from the middleware is not trusted as-is: another
        service, or a tenant mismatch, is still refused."""
        guard = _guard_module()
        from shared_utilities.exceptions import ForbiddenError

        event = _event(
            "POST",
            "/teams/keep-existing",
            authorizer=STRANGER,
            body={"tenantId": TENANT, "teamIds": [TEAM]},
        )
        with pytest.raises(ForbiddenError):
            guard.require_agents_service_principal(event)
        event = _event(
            "POST",
            "/teams/keep-existing",
            authorizer=AGENTS_API,
            body={"tenantId": OTHER_TENANT, "teamIds": [TEAM]},
        )
        with pytest.raises(ForbiddenError):
            guard.require_agents_service_principal(event)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _ctx(tenant_id: str):
    c = MagicMock()
    c.tenant_id = tenant_id
    c.user_id = ""
    c.is_service = True
    c.principal_type = "service"
    c.principal_id = "agents-api"
    return c


def _body(resp) -> dict:
    """Unwrap a Powertools Response / dict into the response data envelope's data."""
    raw = resp.body if hasattr(resp, "body") else resp["body"]
    payload = json.loads(raw) if isinstance(raw, str) else raw
    # json_response / paginated_response wrap in {"data": ..., "meta": ...}
    data = payload.get("data", payload)
    return data
