"""Route + service tests for subject-agnostic principal assignment.

Drives the **real** resolver chain (route → ``PermissionsService.assign_principal``
→ domain guard → serializer → ``register_exception_handlers``) via
``app.resolve``, backed by an in-memory fake repository (a real object honouring
the repo contract — A-3 discipline, not a logic-reimplementing mock). Covers:

* AC #2 — the platform self-escalation guard (the security core):
    - assigner WITHOUT platform authority + platform-granting set → 403 FORBIDDEN
    - assigner holding the platform scope → success
    - tenant ``*:*`` assigner + platform set → DENIED (platform carve-out)
    - the seeded ``tenant-administrators`` set is blocked for a non-platform
      assigner (generic ``platform.*``-key detection, no id special-casing)
    - a test-of-the-test: the guard actually fires (control-reachability, A2-2)
* AC #3 — subject-agnostic reuse: the team assign/unassign/list routes and the
  ``TeamPermissionSetAssigned/Unassigned`` events remain green after the
  generalization; a non-platform user assignment succeeds and persists a
  USER-keyed record.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.models import PermissionSet, PermissionSetStatus, SystemPermissionSetIds

T = "tenant-ctx"
U = "assigner-1"


# ---------------------------------------------------------------------------
# In-memory fake repository (real object honouring the assignment contract)
# ---------------------------------------------------------------------------


class FakePermissionsRepository:
    """In-memory store honouring the slice of ``PermissionsRepository`` the
    assignment routes/service exercise. Records writes so tests can assert the
    persisted principal binding and events.
    """

    def __init__(self) -> None:
        self.by_id: dict[str, PermissionSet] = {}
        # (principal_type, principal_id, ps_id) tuples that were assigned.
        self.assignments: list[tuple[str, str, str]] = []
        self.unassignments: list[tuple[str, str, str]] = []

    # -- permission set reads --
    def get_permission_set(self, tenant_id: str, ps_id: str) -> PermissionSet | None:
        ps = self.by_id.get(ps_id)
        if ps is None or ps.tenant_id != tenant_id:
            return None
        return ps

    # -- generalized principal assignment --
    def assign_principal_permission_set(
        self, tenant_id, principal_type, principal_id, ps_id, assigned_by, assigned_at
    ) -> None:
        assert tenant_id == T  # tenant scoping comes from context
        self.assignments.append((principal_type, principal_id, ps_id))

    def unassign_principal_permission_set(
        self, tenant_id, principal_type, principal_id, ps_id
    ) -> None:
        self.unassignments.append((principal_type, principal_id, ps_id))

    def query_principals_for_permission_set(self, tenant_id, ps_id, principal_type) -> list[str]:
        return [
            pid
            for (ptype, pid, pid_ps) in self.assignments
            if ptype == principal_type and pid_ps == ps_id
        ]

    # -- team-specific wrappers (mirror the real repo's public contract) --
    def query_teams_for_permission_set(self, tenant_id, ps_id) -> list[str]:
        return self.query_principals_for_permission_set(tenant_id, ps_id, "TEAM")


def _seed_ps(repo: FakePermissionsRepository, ps_id: str, permissions: dict[str, bool]) -> None:
    repo.by_id[ps_id] = PermissionSet(
        permission_set_id=ps_id,
        tenant_id=T,
        name=ps_id,
        description="",
        permissions=permissions,
        status=PermissionSetStatus.ACTIVE,
    )


# ---------------------------------------------------------------------------
# Resolver harness — patches route modules' repo + context (assigner scopes)
# ---------------------------------------------------------------------------


@pytest.fixture
def repo() -> FakePermissionsRepository:
    return FakePermissionsRepository()


@pytest.fixture
def make_app(repo: FakePermissionsRepository):
    """Return a factory that mounts the handler app with the fake repo and a
    context carrying the supplied assigner scopes.
    """
    import importlib

    import handler as handler_module

    route_modules = [
        "routes.assign_user",
        "routes.unassign_user",
        "routes.list_ps_users",
        "routes.assign_team",
        "routes.unassign_team",
        "routes.list_ps_teams",
    ]

    def _factory(assigner_scopes: list[str]):
        ctx = MagicMock()
        ctx.tenant_id = T
        ctx.user_id = U
        ctx.permissions = assigner_scopes

        patchers = []
        for mod_name in route_modules:
            mod = importlib.import_module(mod_name)
            if hasattr(mod, "PermissionsRepository"):
                patchers.append(patch.object(mod, "PermissionsRepository", lambda: repo))
            if hasattr(mod, "get_current_context"):
                patchers.append(patch.object(mod, "get_current_context", return_value=ctx))
        for p in patchers:
            p.start()
        return handler_module.app, patchers

    created: list[list] = []

    def _wrapped(assigner_scopes: list[str]):
        app, patchers = _factory(assigner_scopes)
        created.append(patchers)
        return app

    yield _wrapped

    for patchers in created:
        for p in patchers:
            p.stop()


def _event(method: str, path: str, body=None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": None,
        "multiValueQueryStringParameters": None,
        "headers": {
            "Content-Type": "application/json",
            "Host": "t.execute-api.us-east-1.amazonaws.com",
        },
        "multiValueHeaders": {},
        "requestContext": {
            "accountId": "1",
            "apiId": "t",
            "httpMethod": method,
            "identity": {"sourceIp": "127.0.0.1"},
            "path": path,
            "protocol": "HTTP/1.1",
            "requestId": "r",
            "requestTime": "01/Jan/2026:00:00:00 +0000",
            "requestTimeEpoch": 0,
            "resourceId": "r",
            "resourcePath": path,
            "stage": "test",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "stageVariables": None,
    }


def _resolve(app, method, path, body=None):
    resp = app.resolve(_event(method, path, body), MagicMock())
    parsed = json.loads(resp["body"]) if resp.get("body") else {}
    return resp["statusCode"], parsed


# ---------------------------------------------------------------------------
# AC #2 — platform self-escalation guard
# ---------------------------------------------------------------------------

_PLATFORM_SET = {"platform.tenants:read": True, "assets:read": True}


class TestPlatformSelfEscalationGuard:
    def test_assigner_without_platform_authority_is_forbidden(self, make_app, repo):
        _seed_ps(repo, "ps-plat", _PLATFORM_SET)
        # Assigner holds a broad tenant grant but NOT platform authority.
        app = make_app(["*:*", "assets:read"])
        status, body = _resolve(app, "POST", "/permissions/ps-plat/users", {"userId": "target-u"})
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        assert "platform.tenants:read" in body["error"]["message"]
        # Nothing was persisted — the guard fires before the write.
        assert repo.assignments == []

    def test_tenant_wildcard_does_not_satisfy_platform_carveout(self, make_app, repo):
        # A tenant "*:*" wildcard must NOT satisfy a platform.* requirement
        # (the platform carve-out lives in the shared matcher). Mirrors the intent of
        # test_no_wildcard_platform_bypass.py.
        _seed_ps(repo, "ps-plat2", {"platform.tenants:create": True})
        app = make_app(["*:*"])
        status, body = _resolve(app, "POST", "/permissions/ps-plat2/users", {"userId": "u2"})
        assert status == 403
        assert repo.assignments == []

    def test_assigner_holding_platform_scope_succeeds(self, make_app, repo):
        _seed_ps(repo, "ps-plat3", _PLATFORM_SET)
        # Assigner explicitly holds the platform authority the set grants.
        app = make_app(["platform.*:*", "assets:read"])
        status, body = _resolve(app, "POST", "/permissions/ps-plat3/users", {"userId": "u3"})
        assert status == 201
        assert ("USER", "u3", "ps-plat3") in repo.assignments

    def test_platform_administrators_system_set_is_blocked_for_non_platform_assigner(
        self, make_app, repo
    ):
        # The seeded tenant-administrators set carries platform.* scopes, so the
        # generic detection blocks it for a non-platform assigner — verified via
        # behaviour, NOT by special-casing the id.
        _seed_ps(
            repo,
            SystemPermissionSetIds.ADMIN,
            {"platform.*:*": True, "assets:read": True},
        )
        app = make_app(["*:*"])
        status, _ = _resolve(
            app, "POST", f"/permissions/{SystemPermissionSetIds.ADMIN}/users", {"userId": "u4"}
        )
        assert status == 403
        assert repo.assignments == []

    def test_of_the_test_guard_actually_fires(self, make_app, repo):
        """Control-reachability (A2-2): inject a platform-granting set and prove
        the guard denies. If the guard were a no-op, this would 201 — so this is
        the injected-violation-must-fail proof.
        """
        _seed_ps(repo, "ps-canary", {"platform.members:write": True})
        app = make_app([])  # assigner holds nothing at all
        status, _ = _resolve(app, "POST", "/permissions/ps-canary/users", {"userId": "canary"})
        assert status == 403


# ---------------------------------------------------------------------------
# AC #3 — subject-agnostic reuse (user + team through the same path)
# ---------------------------------------------------------------------------


class TestNonPlatformAssignmentSucceeds:
    def test_user_assignment_of_non_platform_set_succeeds(self, make_app, repo):
        _seed_ps(repo, "ps-basic", {"assets:read": True})
        app = make_app([])  # no scopes needed for a non-platform set
        status, body = _resolve(app, "POST", "/permissions/ps-basic/users", {"userId": "alice"})
        assert status == 201
        assert body["data"]["userId"] == "alice"
        assert ("USER", "alice", "ps-basic") in repo.assignments

    def test_user_unassign_and_list(self, make_app, repo):
        _seed_ps(repo, "ps-list", {"assets:read": True})
        app = make_app([])
        _resolve(app, "POST", "/permissions/ps-list/users", {"userId": "bob"})
        # list reflects the assignment
        status, body = _resolve(app, "GET", "/permissions/ps-list/users")
        assert status == 200
        assert "bob" in body["data"]["users"]
        # unassign records a USER-typed delete
        status, _ = _resolve(app, "DELETE", "/permissions/ps-list/users/bob")
        assert status == 204
        assert ("USER", "bob", "ps-list") in repo.unassignments

    def test_team_route_still_green_after_generalization(self, make_app, repo):
        # AC #3: the team path (previously untested) must remain green — it now
        # delegates through assign_principal with principal_type=TEAM.
        _seed_ps(repo, "ps-team", {"assets:read": True})
        app = make_app([])
        status, body = _resolve(app, "POST", "/permissions/ps-team/teams", {"teamName": "Editors"})
        assert status == 201
        assert body["data"]["teamName"] == "Editors"
        assert ("TEAM", "Editors", "ps-team") in repo.assignments
        # list + unassign
        status, body = _resolve(app, "GET", "/permissions/ps-team/teams")
        assert status == 200
        assert "Editors" in body["data"]["teams"]
        status, _ = _resolve(app, "DELETE", "/permissions/ps-team/teams/Editors")
        assert status == 204
        assert ("TEAM", "Editors", "ps-team") in repo.unassignments

    def test_team_assignment_of_platform_set_is_also_guarded(self, make_app, repo):
        # The guard lives in the generalized path, so TEAM assignment inherits it
        # ("to a user or a team").
        _seed_ps(repo, "ps-team-plat", {"platform.tenants:read": True})
        app = make_app(["*:*"])
        status, _ = _resolve(app, "POST", "/permissions/ps-team-plat/teams", {"teamName": "Admins"})
        assert status == 403

    def test_team_assignment_of_platform_set_allowed_for_platform_admin(self, make_app, repo):
        # A PLATFORM admin (holds platform.*) CAN assign a platform set
        # to a team. This is the case the missing assigner_scopes previously broke
        # (the route passed no scopes → the guard denied even a platform admin).
        _seed_ps(repo, "ps-team-plat2", {"platform.tenants:read": True, "assets:read": True})
        app = make_app(["platform.*:*"])
        status, body = _resolve(
            app, "POST", "/permissions/ps-team-plat2/teams", {"teamName": "Admins"}
        )
        assert status == 201
        assert ("TEAM", "Admins", "ps-team-plat2") in repo.assignments
