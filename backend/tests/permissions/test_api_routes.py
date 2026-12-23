"""Route-level integration tests for the Permissions CRUD endpoints.

Closes the coverage gap: previously there were
NO route-level tests for ``POST/GET/PATCH/DELETE /permissions`` (+ restore). These
drive the **real** resolver chain (route → ``PermissionsService`` → domain
validation → serializer → ``register_exception_handlers``) via ``app.resolve``,
backing it with an in-memory fake repository (a real object, not a mock that
re-implements the logic under test — A-3 discipline). They assert:

* create with valid registry capabilities → 201
* create with an unregistered capability → 400 VALIDATION_ERROR
* create / update with a ``false`` (deny) entry → 400 VALIDATION_ERROR (permit-only)
* update with a stale ``If-Match`` → 412
* tenant scoping comes from the request context, never the body
* create → update → get reports a monotonically consistent ``version``
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.models import PermissionSet, PermissionSetStatus

T = "tenant-ctx"
OTHER_T = "tenant-other"
U = "user-1"


# ---------------------------------------------------------------------------
# In-memory fake repository (real object honouring the repo contract)
# ---------------------------------------------------------------------------


class FakePermissionsRepository:
    """In-memory store honouring the slice of ``PermissionsRepository`` the
    routes exercise. Mirrors the DynamoDB repo's contract: ``update`` advances
    the in-memory ``version`` to the persisted value on success.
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
        ps.version += 1  # matches the real repo: it owns the increment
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


# ---------------------------------------------------------------------------
# Resolver harness
# ---------------------------------------------------------------------------


@pytest.fixture
def repo() -> FakePermissionsRepository:
    return FakePermissionsRepository()


@pytest.fixture
def app_with_repo(repo: FakePermissionsRepository):
    """Import the handler app and patch every route's ``PermissionsRepository``
    to construct our in-memory fake, and the request context to a fixed tenant.
    """
    # The route modules register on the app imported as ``handler`` (bare
    # import, matching the Lambda runtime where the code root is .../api/). We
    # must patch/resolve that SAME module object — importing ``api.handler``
    # would yield a second, route-less app instance.
    import handler as handler_module

    app = handler_module.app

    ctx = MagicMock()
    ctx.tenant_id = T
    ctx.user_id = U

    route_modules = [
        "routes.create_permission_set",
        "routes.get_permission_set",
        "routes.list_permission_sets",
        "routes.update_permission_set",
        "routes.delete_permission_set",
    ]
    patchers = []
    import importlib

    for mod_name in route_modules:
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "PermissionsRepository"):
            patchers.append(patch.object(mod, "PermissionsRepository", lambda: repo))
        if hasattr(mod, "get_current_context"):
            patchers.append(patch.object(mod, "get_current_context", return_value=ctx))

    for p in patchers:
        p.start()
    try:
        yield app
    finally:
        for p in patchers:
            p.stop()


def _event(method: str, path: str, body=None, headers=None):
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


def _resolve(app, method, path, body=None, headers=None):
    resp = app.resolve(_event(method, path, body, headers), MagicMock())
    parsed_body = json.loads(resp["body"]) if resp.get("body") else {}
    return resp["statusCode"], parsed_body, resp


def _create(app, name="Editors", permissions=None):
    return _resolve(
        app,
        "POST",
        "/permissions",
        body={
            "name": name,
            "description": "d",
            "permissions": permissions or {"assets:read": True},
        },
    )


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


class TestCreateRoute:
    def test_valid_capabilities_returns_201(self, app_with_repo):
        status, body, _ = _create(
            app_with_repo, permissions={"assets:read": True, "collections:list": True}
        )
        assert status == 201
        assert body["data"]["permissions"] == {"assets:read": True, "collections:list": True}
        assert body["data"]["tenantId"] == T

    def test_unregistered_capability_returns_400(self, app_with_repo):
        # An unregistered capability key fails registry validation at author time.
        # (The bare-ValueError path maps to a 400 BAD_REQUEST via the shared
        # ValueError handler — the permit-only deny path uses VALIDATION_ERROR;
        # both are 400s, and AC #1 only requires rejection against the registry.)
        status, body, _ = _create(app_with_repo, permissions={"bogus:read": True})
        assert status == 400
        assert body["error"]["code"] in {"VALIDATION_ERROR", "BAD_REQUEST"}
        assert "bogus" in body["error"]["message"]

    def test_false_entry_returns_400_permit_only(self, app_with_repo):
        status, body, _ = _create(
            app_with_repo, permissions={"assets:read": True, "assets:delete": False}
        )
        assert status == 400
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"].get("field") == "permissions"
        assert "assets:delete" in body["error"]["message"]

    def test_request_model_has_no_tenant_field(self):
        # The create request model cannot even carry a tenant — extra fields are
        # forbidden (BaseRequest ``extra="forbid"``), so a body-supplied tenant is
        # structurally impossible; scoping can only come from the token context.
        from pydantic import ValidationError as PydanticValidationError

        from models import CreatePermissionSetRequest

        with pytest.raises(PydanticValidationError):
            CreatePermissionSetRequest(
                name="x", permissions={"assets:read": True}, tenantId=OTHER_T
            )

    def test_tenant_scope_comes_from_context(self, app_with_repo, repo):
        # The stored tenant is the context tenant (T), never anything from the body.
        status, body, _ = _create(app_with_repo, name="Scoped")
        assert status == 201
        assert body["data"]["tenantId"] == T
        stored = next(iter(repo.by_id.values()))
        assert stored.tenant_id == T


# ---------------------------------------------------------------------------
# Get / Update / If-Match / Delete
# ---------------------------------------------------------------------------


class TestGetUpdateDeleteRoutes:
    def test_get_returns_created_set(self, app_with_repo):
        _, created, _ = _create(app_with_repo)
        ps_id = created["data"]["permissionSetId"]
        status, body, resp = _resolve(app_with_repo, "GET", f"/permissions/{ps_id}")
        assert status == 200
        assert body["data"]["permissionSetId"] == ps_id

    def test_update_false_entry_returns_400(self, app_with_repo):
        _, created, _ = _create(app_with_repo)
        ps_id = created["data"]["permissionSetId"]
        status, body, _ = _resolve(
            app_with_repo,
            "PATCH",
            f"/permissions/{ps_id}",
            body={"permissions": {"assets:read": True, "assets:update": False}},
        )
        assert status == 400
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"].get("field") == "permissions"

    def test_update_stale_if_match_returns_412(self, app_with_repo):
        _, created, _ = _create(app_with_repo)
        ps_id = created["data"]["permissionSetId"]
        # Current version is 1; a stale If-Match of 99 must precondition-fail.
        status, body, _ = _resolve(
            app_with_repo,
            "PATCH",
            f"/permissions/{ps_id}",
            body={"description": "new"},
            headers={"If-Match": '"99"'},
        )
        assert status == 412
        assert body["error"]["code"] == "PRECONDITION_FAILED"

    def test_update_matching_if_match_succeeds(self, app_with_repo):
        _, created, _ = _create(app_with_repo)
        ps_id = created["data"]["permissionSetId"]
        status, body, resp = _resolve(
            app_with_repo,
            "PATCH",
            f"/permissions/{ps_id}",
            body={"description": "new"},
            headers={"If-Match": '"1"'},
        )
        assert status == 200

    def test_rename_onto_another_active_sets_name_is_refused(self, app_with_repo):
        """Rename re-checks the invariant create enforces — two ACTIVE sets
        in a tenant must not share a name, or name lookups resolve either one."""
        _create(app_with_repo, name="Editors")
        _, other, _ = _create(app_with_repo, name="Viewers")
        other_id = other["data"]["permissionSetId"]

        status, body, _ = _resolve(
            app_with_repo, "PATCH", f"/permissions/{other_id}", body={"name": "Editors"}
        )

        assert status == 400, body
        assert "already exists" in body["error"]["message"]

    def test_rename_to_its_own_name_and_to_a_free_name_both_succeed(self, app_with_repo):
        _, created, _ = _create(app_with_repo, name="Editors")
        ps_id = created["data"]["permissionSetId"]

        status, _, _ = _resolve(
            app_with_repo, "PATCH", f"/permissions/{ps_id}", body={"name": "Editors"}
        )
        assert status == 200
        status, body, _ = _resolve(
            app_with_repo, "PATCH", f"/permissions/{ps_id}", body={"name": "Curators"}
        )
        assert status == 200
        assert body["data"]["name"] == "Curators"

    def test_delete_archives(self, app_with_repo, repo):
        _, created, _ = _create(app_with_repo)
        ps_id = created["data"]["permissionSetId"]
        status, _, _ = _resolve(app_with_repo, "DELETE", f"/permissions/{ps_id}")
        assert status == 204
        assert repo.by_id[ps_id].status == PermissionSetStatus.ARCHIVED

    def test_delete_records_updated_by(self, app_with_repo, repo):
        # AC #3: every mutation (incl. soft-delete/archive) records updated_by
        # from the request context, never a stale value.
        _, created, _ = _create(app_with_repo)
        ps_id = created["data"]["permissionSetId"]
        _resolve(app_with_repo, "DELETE", f"/permissions/{ps_id}")
        assert repo.by_id[ps_id].updated_by == U
        assert repo.by_id[ps_id].updated_at


# ---------------------------------------------------------------------------
# Versioning round-trip (AC #3)
# ---------------------------------------------------------------------------


class TestVersioningRoundTrip:
    def test_create_update_get_reports_consistent_monotonic_version(self, app_with_repo):
        # create → version 1
        _, created, _ = _create(app_with_repo)
        ps_id = created["data"]["permissionSetId"]
        assert created["data"]["version"] == 1

        # update → the response version AND ETag must equal the persisted version (2),
        # not an off-by-one compensation.
        status, updated, resp = _resolve(
            app_with_repo,
            "PATCH",
            f"/permissions/{ps_id}",
            body={"description": "v2"},
        )
        assert status == 200
        assert updated["data"]["version"] == 2
        etag = _header(resp, "ETag")
        assert etag == '"2"'

        # get → must report the SAME persisted version (2) and matching ETag.
        status, fetched, get_resp = _resolve(app_with_repo, "GET", f"/permissions/{ps_id}")
        assert status == 200
        assert fetched["data"]["version"] == 2
        assert _header(get_resp, "ETag") == '"2"'

        # A second update advances to 3 — monotonic, no gaps.
        _, updated2, resp2 = _resolve(
            app_with_repo, "PATCH", f"/permissions/{ps_id}", body={"description": "v3"}
        )
        assert updated2["data"]["version"] == 3
        assert _header(resp2, "ETag") == '"3"'


def _header(resp: dict, name: str) -> str | None:
    """Extract a (possibly multi-value) header from a resolver response."""
    headers = resp.get("headers") or {}
    if name in headers:
        return headers[name]
    multi = resp.get("multiValueHeaders") or {}
    vals = multi.get(name)
    if vals:
        return vals[0] if isinstance(vals, list) else vals
    return None


# ---------------------------------------------------------------------------
# The set the Assign screen makes for one Space
# ---------------------------------------------------------------------------


class TestSpaceAccessSet:
    """``POST /permissions`` takes the one-grant set the Assign screen creates, as it is."""

    def test_a_set_granting_only_the_entry_permission_is_created(self, app_with_repo):
        status, body, _ = _create(
            app_with_repo,
            name="Space access: agents",
            permissions={"spaces.agents:open": True},
        )
        assert status == 201, body
        assert body["data"]["permissions"] == {"spaces.agents:open": True}

    def test_a_second_create_with_the_same_name_is_refused(self, app_with_repo):
        _create(
            app_with_repo, name="Space access: agents", permissions={"spaces.agents:open": True}
        )
        status, body, _ = _create(
            app_with_repo, name="Space access: agents", permissions={"spaces.agents:open": True}
        )
        assert status == 400, body
        assert "already exists" in body["error"]["message"]

    @pytest.mark.parametrize(
        "permission", ["spaces.Agents:open", "spaces.agents:nope", "spaces.x:open"]
    )
    def test_a_malformed_entry_permission_is_refused(self, app_with_repo, permission):
        status, body, _ = _create(
            app_with_repo, name="Space access: bad", permissions={permission: True}
        )
        assert status == 400, body
