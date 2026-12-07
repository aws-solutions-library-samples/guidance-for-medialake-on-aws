"""Route + service tests for system/platform permission-set management.

Drives the **real** resolver chain (route → ``PermissionsService`` →
``_enforce_system_set_modify_guard`` → ``permission_granted`` → serializer →
``register_exception_handlers``) via ``app.resolve``, backed by an in-memory fake
repository (a real object honouring the repo contract — A-3 discipline, NOT a
logic-reimplementing mock). The three system sets are seeded into the fake repo
from the **real** ``SYSTEM_PERMISSION_SETS`` seed definitions (A-3), so the guard
fires against the exact shapes deployed.

Covers:

* AC #2 — the modify guard (the security core):
    - tenant ``*:*`` actor → 403 FORBIDDEN on update / delete / restore of EACH
      system set (incl. the ``*:*``-does-not-satisfy-``platform.permissions:manage``
      carve-out case);
    - platform-authority actor (``platform.*:*``) → success on the same routes;
    - a NON-system custom set is unaffected — a tenant admin still edits it
      (no regression);
    - a test-of-the-test: the guard actually fires (control-reachability, A2-2).
* AC #1 — the catalog ``isSystem`` flag on list + detail (+ a custom set → false).
* AC #6 — the ``PermissionSetUpdated`` / ``PermissionSetDeleted`` events still
  publish on a successful platform-admin mutation.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.models import PermissionSet, PermissionSetStatus, SystemPermissionSetIds

# Derive the seeded system-set shapes from the REAL seed definitions (A-3): the
# guard must fire against exactly what is deployed, not a hand-copied stub.
from tests.guardrails.test_system_set_seed_domain_registry_integrity import _seed as _load_seed

T = "tenant-ctx"
U = "actor-1"

_SYSTEM_SETS = _load_seed()
_SYSTEM_IDS = sorted(_SYSTEM_SETS.keys())

# Scope personas.
_TENANT_WILDCARD = ["*:*"]  # tenant super-admin — must NOT satisfy platform.*
_PLATFORM_ADMIN = ["*:*", "platform.*:*"]  # the seeded tenant-administrators grant
_TENANT_EDITOR = ["permissions:update", "permissions:delete", "permissions:restore"]


# ---------------------------------------------------------------------------
# In-memory fake repository (real object honouring the repo contract)
# ---------------------------------------------------------------------------


class FakePermissionsRepository:
    """In-memory store honouring the slice of ``PermissionsRepository`` the
    update/delete/restore + list/get routes exercise.
    """

    def __init__(self) -> None:
        self.by_id: dict[str, PermissionSet] = {}

    def get_permission_set_by_name(
        self, tenant_id: str, name: str, *, exclude_id: str | None = None
    ) -> PermissionSet | None:
        for ps in self.by_id.values():
            if ps.permission_set_id == exclude_id:
                continue
            if ps.tenant_id == tenant_id and ps.name == name:
                return ps
        return None

    def get_permission_set(self, tenant_id: str, ps_id: str) -> PermissionSet | None:
        ps = self.by_id.get(ps_id)
        if ps is None or ps.tenant_id != tenant_id:
            return None
        return ps

    def create_permission_set(self, ps: PermissionSet) -> None:
        self.by_id[ps.permission_set_id] = ps

    def update_permission_set(self, ps: PermissionSet) -> None:
        ps.version += 1
        self.by_id[ps.permission_set_id] = ps

    def list_permission_sets(self, tenant_id, include_archived, cursor, page_size):
        items = [
            ps
            for ps in self.by_id.values()
            if ps.tenant_id == tenant_id
            and (include_archived or ps.status == PermissionSetStatus.ACTIVE)
        ]
        return items, None

    def archive_permission_set(
        self, tenant_id, ps_id, archived_at, scheduled_purge_at, updated_by, updated_at
    ) -> None:
        ps = self.by_id[ps_id]
        ps.status = PermissionSetStatus.ARCHIVED
        ps.archived_at = archived_at
        ps.scheduled_purge_at = scheduled_purge_at
        ps.updated_by = updated_by
        ps.updated_at = updated_at
        ps.version += 1

    def restore_permission_set(self, tenant_id, ps_id, updated_by, updated_at) -> None:
        ps = self.by_id[ps_id]
        ps.status = PermissionSetStatus.ACTIVE
        ps.archived_at = None
        ps.scheduled_purge_at = None
        ps.updated_by = updated_by
        ps.updated_at = updated_at
        ps.version += 1


def _seed_system_sets(repo: FakePermissionsRepository) -> None:
    """Seed the three system sets from the REAL SYSTEM_PERMISSION_SETS defs."""
    for ps_id, definition in _SYSTEM_SETS.items():
        repo.by_id[ps_id] = PermissionSet(
            permission_set_id=ps_id,
            tenant_id=T,
            name=definition["name"],
            description=definition["description"],
            permissions=dict(definition["permissions"]),
            status=PermissionSetStatus.ACTIVE,
        )


def _seed_custom_set(
    repo: FakePermissionsRepository,
    ps_id: str = "ps-custom",
    permissions: dict | None = None,
    status: PermissionSetStatus = PermissionSetStatus.ACTIVE,
) -> None:
    repo.by_id[ps_id] = PermissionSet(
        permission_set_id=ps_id,
        tenant_id=T,
        name=ps_id,
        description="",
        permissions=permissions or {"assets:read": True},
        status=status,
    )


# ---------------------------------------------------------------------------
# Resolver harness — patches route modules' repo + context (actor scopes)
# ---------------------------------------------------------------------------


@pytest.fixture
def repo() -> FakePermissionsRepository:
    return FakePermissionsRepository()


@pytest.fixture
def make_app(repo: FakePermissionsRepository):
    """Factory: mount the handler app with the fake repo + a context carrying
    the supplied actor scopes.
    """
    import importlib

    import handler as handler_module

    route_modules = [
        "routes.update_permission_set",
        "routes.delete_permission_set",
        "routes.restore_permission_set",
        "routes.get_permission_set",
        "routes.list_permission_sets",
    ]

    created: list[list] = []

    def _factory(actor_scopes: list[str]):
        ctx = MagicMock()
        ctx.tenant_id = T
        ctx.user_id = U
        ctx.permissions = actor_scopes

        patchers = []
        for mod_name in route_modules:
            mod = importlib.import_module(mod_name)
            if hasattr(mod, "PermissionsRepository"):
                patchers.append(patch.object(mod, "PermissionsRepository", lambda: repo))
            if hasattr(mod, "get_current_context"):
                patchers.append(patch.object(mod, "get_current_context", return_value=ctx))
        for p in patchers:
            p.start()
        created.append(patchers)
        return handler_module.app

    yield _factory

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
# AC #2 — the modify guard: tenant denied, platform allowed
# ---------------------------------------------------------------------------


class TestTenantActorCannotModifySystemSets:
    @pytest.mark.parametrize("ps_id", _SYSTEM_IDS)
    def test_tenant_wildcard_cannot_update(self, make_app, repo, ps_id):
        _seed_system_sets(repo)
        app = make_app(_TENANT_WILDCARD)
        status, body = _resolve(app, "PATCH", f"/permissions/{ps_id}", {"description": "hijack"})
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        assert ps_id in body["error"]["message"]

    @pytest.mark.parametrize("ps_id", _SYSTEM_IDS)
    def test_tenant_wildcard_cannot_delete(self, make_app, repo, ps_id):
        _seed_system_sets(repo)
        app = make_app(_TENANT_WILDCARD)
        status, body = _resolve(app, "DELETE", f"/permissions/{ps_id}")
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        # Nothing archived — the guard fired before the write.
        assert repo.by_id[ps_id].status == PermissionSetStatus.ACTIVE

    @pytest.mark.parametrize("ps_id", _SYSTEM_IDS)
    def test_tenant_wildcard_cannot_restore(self, make_app, repo, ps_id):
        _seed_system_sets(repo)
        # Put the set into an archived state so restore is otherwise valid.
        repo.by_id[ps_id].status = PermissionSetStatus.ARCHIVED
        app = make_app(_TENANT_WILDCARD)
        status, body = _resolve(app, "PUT", f"/permissions/{ps_id}/restore")
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"
        assert repo.by_id[ps_id].status == PermissionSetStatus.ARCHIVED

    def test_wildcard_does_not_satisfy_platform_manage_capability(self, make_app, repo):
        """Explicit carve-out case: a tenant ``*:*`` is denied precisely because
        it does not satisfy ``platform.permissions:manage``. Mirrors the
        intent of ``test_no_wildcard_platform_bypass.py``.
        """
        _seed_system_sets(repo)
        app = make_app(_TENANT_WILDCARD)
        status, _ = _resolve(
            app, "PATCH", f"/permissions/{SystemPermissionSetIds.VIEWER}", {"name": "X"}
        )
        assert status == 403


class TestPlatformActorCanModifySystemSets:
    @pytest.mark.parametrize("ps_id", _SYSTEM_IDS)
    def test_platform_admin_can_update(self, make_app, repo, ps_id):
        _seed_system_sets(repo)
        app = make_app(_PLATFORM_ADMIN)
        status, body = _resolve(
            app, "PATCH", f"/permissions/{ps_id}", {"description": "platform-managed"}
        )
        assert status == 200
        assert body["data"]["description"] == "platform-managed"

    @pytest.mark.parametrize("ps_id", _SYSTEM_IDS)
    def test_platform_admin_can_delete(self, make_app, repo, ps_id):
        _seed_system_sets(repo)
        app = make_app(_PLATFORM_ADMIN)
        status, _ = _resolve(app, "DELETE", f"/permissions/{ps_id}")
        assert status == 204
        assert repo.by_id[ps_id].status == PermissionSetStatus.ARCHIVED

    @pytest.mark.parametrize("ps_id", _SYSTEM_IDS)
    def test_platform_admin_can_restore(self, make_app, repo, ps_id):
        _seed_system_sets(repo)
        repo.by_id[ps_id].status = PermissionSetStatus.ARCHIVED
        app = make_app(_PLATFORM_ADMIN)
        status, body = _resolve(app, "PUT", f"/permissions/{ps_id}/restore")
        assert status == 200
        assert body["data"]["status"] == PermissionSetStatus.ACTIVE.value
        assert repo.by_id[ps_id].status == PermissionSetStatus.ACTIVE
        # The response version is the AUTHORITATIVE persisted value (read back
        # after the write), not a value synthesized from a pre-write snapshot
        # The fake repo owns the increment, so the response must
        # match the stored version exactly.
        assert body["data"]["version"] == repo.by_id[ps_id].version


class TestNonSystemSetUnaffected:
    def test_tenant_admin_still_updates_custom_set(self, make_app, repo):
        """No regression: a tenant admin editing their OWN custom set is untouched
        by the guard (the guard only fires on system/platform sets).
        """
        _seed_custom_set(repo)
        app = make_app(_TENANT_EDITOR)
        status, body = _resolve(app, "PATCH", "/permissions/ps-custom", {"description": "mine"})
        assert status == 200
        assert body["data"]["description"] == "mine"
        assert body["data"]["isSystem"] is False

    def test_tenant_admin_still_archives_custom_set(self, make_app, repo):
        _seed_custom_set(repo)
        app = make_app(_TENANT_EDITOR)
        status, _ = _resolve(app, "DELETE", "/permissions/ps-custom")
        assert status == 204
        assert repo.by_id["ps-custom"].status == PermissionSetStatus.ARCHIVED

    def test_actor_with_no_scopes_still_edits_custom_set(self, make_app, repo):
        # The route-level capability (permissions:update) is enforced at the edge;
        # the domain guard is only about system-vs-non-system. A non-system set is
        # never blocked by the domain guard regardless of scopes.
        _seed_custom_set(repo)
        app = make_app([])
        status, _ = _resolve(app, "PATCH", "/permissions/ps-custom", {"description": "d"})
        assert status == 200


class TestOfTheTestGuardFires:
    def test_guard_denies_when_actor_holds_nothing(self, make_app, repo):
        """Control-reachability (A2-2): an actor with zero scopes is denied on a
        real seeded system set. If the guard were a no-op this would 200.
        """
        _seed_system_sets(repo)
        app = make_app([])
        status, _ = _resolve(
            app, "PATCH", f"/permissions/{SystemPermissionSetIds.EDITOR}", {"name": "x"}
        )
        assert status == 403

    def test_guard_is_bypassed_for_platform_holder_proving_it_is_reachable(self, make_app, repo):
        """The same set the tenant is denied on succeeds for a platform holder —
        proving the 403 above is the guard, not an unrelated failure.
        """
        _seed_system_sets(repo)
        app = make_app(_PLATFORM_ADMIN)
        status, _ = _resolve(
            app, "PATCH", f"/permissions/{SystemPermissionSetIds.EDITOR}", {"name": "x"}
        )
        assert status == 200


# ---------------------------------------------------------------------------
# AC #1 — catalog isSystem flag on list + detail
# ---------------------------------------------------------------------------


class TestCatalogIsSystemFlag:
    @pytest.mark.parametrize("ps_id", _SYSTEM_IDS)
    def test_detail_returns_is_system_true(self, make_app, repo, ps_id):
        _seed_system_sets(repo)
        app = make_app(_TENANT_WILDCARD)
        status, body = _resolve(app, "GET", f"/permissions/{ps_id}")
        assert status == 200
        assert body["data"]["isSystem"] is True

    def test_detail_returns_is_system_false_for_custom(self, make_app, repo):
        _seed_custom_set(repo)
        app = make_app(_TENANT_WILDCARD)
        status, body = _resolve(app, "GET", "/permissions/ps-custom")
        assert status == 200
        assert body["data"]["isSystem"] is False

    def test_list_flags_system_and_custom_sets(self, make_app, repo):
        _seed_system_sets(repo)
        _seed_custom_set(repo)
        app = make_app(_TENANT_WILDCARD)
        status, body = _resolve(app, "GET", "/permissions")
        assert status == 200
        by_id = {item["permissionSetId"]: item["isSystem"] for item in body["data"]["items"]}
        for ps_id in _SYSTEM_IDS:
            assert by_id[ps_id] is True, f"{ps_id} should be flagged isSystem=true in the catalog"
        assert by_id["ps-custom"] is False


# ---------------------------------------------------------------------------
# AC #6 — change-propagation events still fire on platform-admin mutation
# ---------------------------------------------------------------------------


class TestEventsStillFireForPlatformMutation:
    def test_update_publishes_permission_set_updated(self, make_app, repo):
        _seed_system_sets(repo)
        app = make_app(_PLATFORM_ADMIN)
        with patch("domain.services.publish_event") as pub:
            status, _ = _resolve(
                app,
                "PATCH",
                f"/permissions/{SystemPermissionSetIds.VIEWER}",
                {"description": "x"},
            )
        assert status == 200
        published = [type(c.args[0]).__name__ for c in pub.call_args_list]
        assert "PermissionSetUpdated" in published

    def test_delete_publishes_permission_set_deleted(self, make_app, repo):
        _seed_system_sets(repo)
        app = make_app(_PLATFORM_ADMIN)
        with patch("domain.services.publish_event") as pub:
            status, _ = _resolve(app, "DELETE", f"/permissions/{SystemPermissionSetIds.VIEWER}")
        assert status == 204
        published = [type(c.args[0]).__name__ for c in pub.call_args_list]
        assert "PermissionSetDeleted" in published
