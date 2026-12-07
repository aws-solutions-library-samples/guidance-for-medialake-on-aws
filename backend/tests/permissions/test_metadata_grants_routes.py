"""Route + domain tests for the ``metadata_grants`` plane.

Drives the real resolver chain (route → ``PermissionsService`` → domain
validation → serializer → ``register_exception_handlers``) via ``app.resolve``,
backed by an in-memory fake repository. Pins:

* the escalation guard: ``permissions:update`` is NOT sufficient to
  mutate ``metadata_grants``; ``permissions:manage_metadata_grants`` is required;
  the same guard-lacking principal CAN still update other fields;
* CRUD/effective surfaces expose ``metadata_grants``;
* serializer round-trip (scopes present + absent);
* the injectable namespace-existence seam — permissive default vs.
  a strict lookup that denies an unknown namespace;
* the audit flag on the emitted event.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.models import PermissionSet
from domain.services import PermissionsService
from infra import namespace_lookup as svc_mod

T = "tenant-ctx"
U = "user-1"

# A principal holding manage_metadata_grants (delegated) vs. one holding only
# bare update authority.
SCOPES_WITH_MANAGE = ["permissions:update", "permissions:manage_metadata_grants"]
SCOPES_WITHOUT_MANAGE = ["permissions:update", "permissions:create"]


class FakeRepo:
    def __init__(self) -> None:
        self.by_id: dict[str, PermissionSet] = {}

    def get_permission_set_by_name(self, tenant_id, name, *, exclude_id=None):
        for ps in self.by_id.values():
            if ps.permission_set_id == exclude_id:
                continue
            if ps.tenant_id == tenant_id and ps.name == name:
                return ps
        return None

    def get_permission_set(self, tenant_id, ps_id):
        ps = self.by_id.get(ps_id)
        if ps is None or ps.tenant_id != tenant_id:
            return None
        return ps

    def create_permission_set(self, ps: PermissionSet) -> None:
        self.by_id[ps.permission_set_id] = ps

    def update_permission_set(self, ps: PermissionSet) -> None:
        ps.version += 1
        self.by_id[ps.permission_set_id] = ps


# ---------------------------------------------------------------------------
# Resolver harness (mirrors test_api_routes but with configurable ctx.permissions)
# ---------------------------------------------------------------------------


@pytest.fixture
def repo() -> FakeRepo:
    return FakeRepo()


@pytest.fixture(autouse=True)
def _namespaces_exist_by_default(monkeypatch):
    """Make the namespace-existence lookup succeed unless a test says otherwise.

    The default lookup calls the Schema service and fails closed, so without this
    every route test that names a namespace would 400 on an unconfigured base URL
    rather than on the behaviour it is actually asserting. Tests that exercise the
    deny path override ``namespace_exists`` themselves.
    """

    monkeypatch.setattr(svc_mod, "namespace_exists", lambda _tenant, _name: True)
    yield


@pytest.fixture
def make_app(repo):
    import importlib

    import handler as handler_module

    app = handler_module.app
    ctx = MagicMock()
    ctx.tenant_id = T
    ctx.user_id = U
    ctx.permissions = []  # tests set this before resolving

    route_modules = [
        "routes.create_permission_set",
        "routes.get_permission_set",
        "routes.update_permission_set",
        "routes.get_effective_permissions",
    ]
    patchers = []
    for mod_name in route_modules:
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "PermissionsRepository"):
            patchers.append(patch.object(mod, "PermissionsRepository", lambda: repo))
        if hasattr(mod, "get_current_context"):
            patchers.append(patch.object(mod, "get_current_context", return_value=ctx))
    for p in patchers:
        p.start()
    try:
        yield app, ctx
    finally:
        for p in patchers:
            p.stop()


def _event(method, path, body=None, headers=None):
    hdrs = {"Content-Type": "application/json", "Host": "t.execute-api.us-east-1.amazonaws.com"}
    if headers:
        hdrs.update(headers)
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": None,
        "multiValueQueryStringParameters": None,
        "headers": hdrs,
        "multiValueHeaders": {},
        "requestContext": {"identity": {"sourceIp": "127.0.0.1"}, "requestId": "r"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "stageVariables": None,
    }


def _resolve(app, method, path, body=None, headers=None):
    resp = app.resolve(_event(method, path, body, headers), MagicMock())
    parsed = json.loads(resp["body"]) if resp.get("body") else {}
    return resp["statusCode"], parsed


def _create(app, ctx, *, name="Custom", permissions=None, metadata_grants=None, scopes=None):
    ctx.permissions = scopes if scopes is not None else []
    body = {
        "name": name,
        "description": "d",
        "permissions": permissions or {"assets:read": True},
    }
    if metadata_grants is not None:
        body["metadataGrants"] = metadata_grants
    return _resolve(app, "POST", "/permissions", body=body)


# ---------------------------------------------------------------------------
# Escalation guard
# ---------------------------------------------------------------------------


class TestEscalationGuardOnCreate:
    def test_create_with_grants_requires_manage_action(self, make_app):
        app, ctx = make_app
        status, body = _create(
            app,
            ctx,
            metadata_grants=[{"actions": ["write"], "namespaces": ["*"]}],
            scopes=SCOPES_WITHOUT_MANAGE,
        )
        assert status == 403
        assert "manage_metadata_grants" in body["error"]["message"]

    def test_create_with_grants_allowed_with_manage_action(self, make_app):
        app, ctx = make_app
        status, body = _create(
            app,
            ctx,
            metadata_grants=[{"actions": ["write", "promote"], "namespaces": ["*"]}],
            scopes=SCOPES_WITH_MANAGE,
        )
        assert status == 201
        assert body["data"]["metadataGrants"] == [
            {"actions": ["write", "promote"], "namespaces": ["*"]}
        ]

    def test_create_without_grants_needs_no_manage_action(self, make_app):
        # Omitting metadata_grants entirely must NOT trigger the guard.
        app, ctx = make_app
        status, _ = _create(app, ctx, scopes=SCOPES_WITHOUT_MANAGE)
        assert status == 201


class TestEscalationGuardOnUpdate:
    def _seed(self, app, ctx) -> str:
        status, body = _create(app, ctx, scopes=SCOPES_WITH_MANAGE)
        assert status == 201
        return body["data"]["permissionSetId"]

    def test_update_touching_grants_denied_without_manage(self, make_app):
        app, ctx = make_app
        ps_id = self._seed(app, ctx)
        ctx.permissions = SCOPES_WITHOUT_MANAGE
        status, body = _resolve(
            app,
            "PATCH",
            f"/permissions/{ps_id}",
            body={"metadataGrants": [{"actions": ["write"], "namespaces": ["*"]}]},
        )
        assert status == 403
        assert "manage_metadata_grants" in body["error"]["message"]

    def test_same_principal_can_update_other_fields(self, make_app):
        # The guard-lacking principal CAN still update non-grant fields.
        app, ctx = make_app
        ps_id = self._seed(app, ctx)
        ctx.permissions = SCOPES_WITHOUT_MANAGE
        status, _ = _resolve(app, "PATCH", f"/permissions/{ps_id}", body={"description": "changed"})
        assert status == 200

    def test_update_touching_grants_allowed_with_manage(self, make_app):
        app, ctx = make_app
        ps_id = self._seed(app, ctx)
        ctx.permissions = SCOPES_WITH_MANAGE
        status, body = _resolve(
            app,
            "PATCH",
            f"/permissions/{ps_id}",
            body={"metadataGrants": [{"actions": ["rollback"], "namespaces": ["rights"]}]},
        )
        assert status == 200
        assert body["data"]["metadataGrants"] == [
            {"actions": ["rollback"], "namespaces": ["rights"]}
        ]


# ---------------------------------------------------------------------------
# CRUD / effective surfaces + serializer round-trip
# ---------------------------------------------------------------------------


class TestSurfaces:
    def test_get_exposes_metadata_grants(self, make_app):
        app, ctx = make_app
        _, created = _create(
            app,
            ctx,
            metadata_grants=[
                {"actions": ["write"], "namespaces": ["descriptive"], "scopes": ["asset"]}
            ],
            scopes=SCOPES_WITH_MANAGE,
        )
        ps_id = created["data"]["permissionSetId"]
        status, body = _resolve(app, "GET", f"/permissions/{ps_id}")
        assert status == 200
        assert body["data"]["metadataGrants"] == [
            {"actions": ["write"], "namespaces": ["descriptive"], "scopes": ["asset"]}
        ]

    def test_effective_surface_includes_metadata_grants(self, make_app):
        app, ctx = make_app
        _, created = _create(
            app,
            ctx,
            metadata_grants=[{"actions": ["promote"], "namespaces": ["*"]}],
            scopes=SCOPES_WITH_MANAGE,
        )
        ps_id = created["data"]["permissionSetId"]
        status, body = _resolve(app, "GET", f"/permissions/{ps_id}/effective")
        assert status == 200
        assert body["data"]["metadataGrants"] == [{"actions": ["promote"], "namespaces": ["*"]}]

    def test_serializer_omits_scopes_when_absent(self, make_app):
        # scopes=None round-trips as an omitted key (not null / not empty list).
        app, ctx = make_app
        _, created = _create(
            app,
            ctx,
            metadata_grants=[{"actions": ["write"], "namespaces": ["*"]}],
            scopes=SCOPES_WITH_MANAGE,
        )
        grant = created["data"]["metadataGrants"][0]
        assert "scopes" not in grant


# ---------------------------------------------------------------------------
# Namespace-existence check — domain-level. The default lookup calls
# the Schema service (``test_namespace_lookup_http.py`` pins the HTTP contract);
# these drive the permission-set write through ``existing_namespaces`` with the
# per-name answer stubbed.
# ---------------------------------------------------------------------------


class TestNamespaceExistenceDefault:
    """The default lookup refuses a namespace it cannot show to exist."""

    def _create(self, repo, namespaces):
        return PermissionsService(
            repository=repo, existing_namespaces=svc_mod.existing_namespaces
        ).create_permission_set(
            tenant_id=T,
            name="Perm",
            description="",
            permissions={"assets:read": True},
            user_id=U,
            metadata_grants=[{"actions": ["write"], "namespaces": namespaces}],
            actor_scopes=SCOPES_WITH_MANAGE,
        )

    def test_default_rejects_a_namespace_that_does_not_exist(self, repo, monkeypatch):
        monkeypatch.setattr(svc_mod, "namespace_exists", lambda _t, _n: False)
        with pytest.raises(Exception) as exc:
            self._create(repo, ["ghost"])
        assert "does not exist" in str(exc.value)

    def test_default_accepts_a_namespace_that_exists(self, repo, monkeypatch):
        monkeypatch.setattr(svc_mod, "namespace_exists", lambda _t, n: n == "descriptive.base")
        ps = self._create(repo, ["descriptive.base"])
        assert ps.metadata_grants[0].namespaces == ["descriptive.base"]

    def test_it_asks_for_the_writing_tenant(self, repo, monkeypatch):
        asked: list[tuple[str, str]] = []

        def _exists(tenant_id, name):
            asked.append((tenant_id, name))
            return True

        monkeypatch.setattr(svc_mod, "namespace_exists", _exists)
        self._create(repo, ["descriptive.base"])
        assert asked == [(T, "descriptive.base")]

    def test_the_wildcard_is_never_looked_up(self, repo, monkeypatch):
        asked: list[str] = []
        monkeypatch.setattr(svc_mod, "namespace_exists", lambda _t, n: asked.append(n) or True)
        self._create(repo, ["*"])
        assert asked == []


class TestNamespaceExistenceSeam:
    def test_strict_lookup_rejects_unknown_namespace(self, repo):
        # A strict lookup returning False for an unknown namespace → 400
        # (ValidationError). This is the behavior B3.4's client wires.
        def lookup(tenant_id: str, namespace: str) -> bool:
            return namespace == "descriptive"

        svc = PermissionsService(repository=repo, namespace_lookup=lookup)
        with pytest.raises(Exception) as exc:  # ValidationError → 400
            svc.create_permission_set(
                tenant_id=T,
                name="Perm",
                description="",
                permissions={"assets:read": True},
                user_id=U,
                metadata_grants=[{"actions": ["write"], "namespaces": ["ghost"]}],
                actor_scopes=SCOPES_WITH_MANAGE,
            )
        assert "does not exist" in str(exc.value)

    def test_strict_lookup_accepts_existing_and_never_checks_wildcard(self, repo):
        calls: list[str] = []

        def lookup(tenant_id: str, namespace: str) -> bool:
            calls.append(namespace)
            return True

        svc = PermissionsService(repository=repo, namespace_lookup=lookup)
        svc.create_permission_set(
            tenant_id=T,
            name="Perm",
            description="",
            permissions={"assets:read": True},
            user_id=U,
            metadata_grants=[{"actions": ["write"], "namespaces": ["*", "descriptive"]}],
            actor_scopes=SCOPES_WITH_MANAGE,
        )
        # The "*" wildcard is never passed to the existence lookup.
        assert calls == ["descriptive"]


class TestNamespaceValidationBoundsAndBatching:
    def test_duplicate_namespaces_are_looked_up_once(self, repo):
        calls: list[str] = []

        def lookup(_tenant_id: str, namespace: str) -> bool:
            calls.append(namespace)
            return True

        PermissionsService(repository=repo, namespace_lookup=lookup).create_permission_set(
            tenant_id=T,
            name="Deduplicated",
            description="",
            permissions={"assets:read": True},
            user_id=U,
            metadata_grants=[
                {"actions": ["write"], "namespaces": ["descriptive", "descriptive"]},
                {"actions": ["promote"], "namespaces": ["descriptive"]},
            ],
            actor_scopes=SCOPES_WITH_MANAGE,
        )
        assert calls == ["descriptive"]

    def test_large_but_finite_grant_limit_is_enforced(self, repo):
        from shared_utilities.exceptions import ValidationError
        from shared_utilities.metadata_grants import MAX_METADATA_GRANTS

        grants = [
            {"actions": ["write"], "namespaces": ["*"]} for _ in range(MAX_METADATA_GRANTS + 1)
        ]
        with pytest.raises(ValidationError, match="at most"):
            PermissionsService(
                repository=repo, existing_namespaces=svc_mod.existing_namespaces
            ).create_permission_set(
                tenant_id=T,
                name="Too many",
                description="",
                permissions={"assets:read": True},
                user_id=U,
                metadata_grants=grants,
                actor_scopes=SCOPES_WITH_MANAGE,
            )

    def test_production_lookup_asks_once_per_unique_namespace(self, repo, monkeypatch):
        asked: list[str] = []
        monkeypatch.setattr(svc_mod, "namespace_exists", lambda _t, n: asked.append(n) or True)

        PermissionsService(
            repository=repo, existing_namespaces=svc_mod.existing_namespaces
        ).create_permission_set(
            tenant_id=T,
            name="Deduplicated",
            description="",
            permissions={"assets:read": True},
            user_id=U,
            metadata_grants=[
                {
                    "actions": ["write"],
                    "namespaces": ["technical.general", "descriptive.base", "technical.general"],
                }
            ],
            actor_scopes=SCOPES_WITH_MANAGE,
        )
        assert asked == ["descriptive.base", "technical.general"]

    def test_one_unconfirmed_namespace_fails_the_grant_closed(self, repo, monkeypatch):
        from shared_utilities.exceptions import ValidationError

        monkeypatch.setattr(svc_mod, "namespace_exists", lambda _t, n: n != "descriptive.base")
        with pytest.raises(ValidationError, match="descriptive.base"):
            PermissionsService(
                repository=repo, existing_namespaces=svc_mod.existing_namespaces
            ).create_permission_set(
                tenant_id=T,
                name="Unresolved",
                description="",
                permissions={"assets:read": True},
                user_id=U,
                metadata_grants=[
                    {"actions": ["write"], "namespaces": ["descriptive.base", "technical.general"]}
                ],
                actor_scopes=SCOPES_WITH_MANAGE,
            )


# ---------------------------------------------------------------------------
# Audit flag on the emitted event
# ---------------------------------------------------------------------------


class TestAuditFlag:
    def test_event_flags_metadata_grants_mutation(self, repo):
        svc = PermissionsService(repository=repo, existing_namespaces=svc_mod.existing_namespaces)
        published: list = []
        with patch.object(svc, "_publish_event", side_effect=published.append):
            svc.create_permission_set(
                tenant_id=T,
                name="A",
                description="",
                permissions={"assets:read": True},
                user_id=U,
                metadata_grants=[{"actions": ["write"], "namespaces": ["*"]}],
                actor_scopes=SCOPES_WITH_MANAGE,
            )
        assert published[0].metadata_grants_mutated is True

    def test_event_not_flagged_when_grants_absent(self, repo):
        svc = PermissionsService(repository=repo, existing_namespaces=svc_mod.existing_namespaces)
        published: list = []
        with patch.object(svc, "_publish_event", side_effect=published.append):
            svc.create_permission_set(
                tenant_id=T,
                name="B",
                description="",
                permissions={"assets:read": True},
                user_id=U,
            )
        assert published[0].metadata_grants_mutated is False
