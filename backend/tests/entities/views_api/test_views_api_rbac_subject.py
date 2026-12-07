"""The ``entity-views`` permission subject — registration, defaults, refusals.

The routes and the in-handler checks already existed before this
change; what did not exist was the subject being **registered**, which is
what makes it authorable at all — ``validate_permission_string`` rejects any
capability whose resource is absent from ``RESOURCES``, so before this story
``entity-views:create`` could not be put into a permission set and only a ``*:*``
wildcard holder ever satisfied one. Six ``test_registry_superset`` params were red.

These rows pin the four things the AC actually asks for that the pre-existing
route tests do not cover:

1. the subject is registered, in **both** copies of the catalog;
2. the default role mappings (admin all four, power user authors but cannot ship,
   read-only role holds none);
3. mid-session revocation is a SPECIFIC, WORK-PRESERVING refusal;
4. a principal holding none of the four reaches no management route.

"""

from __future__ import annotations

import json

import pytest

# The moto-backed tables fixture and the definition builder live in the sibling
# route suite; importing them re-registers `tables` as a fixture here rather than
# maintaining a second copy of the same seeded catalog.
from tests.entities.views_api.test_views_api_routes import (  # noqa: F401
    _definition,
    _env,
    tables,
)

_TENANT_A = "tenant-a"


def _event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    permissions: str = "*:*",
    query: dict | None = None,
) -> dict:
    claims = {"custom:tenant_id": _TENANT_A, "sub": "user-1"}
    if permissions:
        claims["custom:permissions"] = permissions
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {"authorizer": {"claims": claims}, "requestId": "req-1"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _body(response: dict) -> dict:
    return json.loads(response["body"])


# ---------------------------------------------------------------------------
# 1. Registration — the thing that was missing
# ---------------------------------------------------------------------------


class TestSubjectRegistration:
    def test_entity_views_is_a_registered_resource(self):
        from shared_utilities.permissions import RESOURCES

        assert "entity-views" in RESOURCES

    def test_the_capabilities_the_routes_require_are_now_authorable(self):
        """The real acceptance signal, asserted where this suite can see it.

        ``validate_permission_string`` (permissions domain) is what a
        ``POST /permissions`` body is checked against, and before this story it
        raised for every ``entity-views:*`` capability — so the subject was
        grantable only via a ``*:*`` wildcard. That validator cannot be imported
        HERE (this suite binds the bare ``domain`` package to the entities domain),
        so the end-to-end proof lives in
        ``tests/guardrails/test_registry_superset.py``, which is parametrized over
        every route capability and went from 6 red ``entity-views`` params to 0.
        What this row pins is the precondition that validator checks.
        """
        from shared_utilities.permissions import ACTIONS, RESOURCES

        assert "entity-views" in RESOURCES
        for action in ("create", "read", "list", "update", "publish", "delete"):
            assert action in ACTIONS

    def test_the_two_catalog_copies_agree_on_it(self):
        """The authorizer bundles its own copy and cannot import the layer.

        Registering in only one is the documented drift failure: the edge would
        keep working (the matcher never consults the catalog) while the
        permissions service refused to grant the capability, or vice versa.
        """
        import importlib.util
        import os

        authorizer_copy = os.path.normpath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "..",
                "..",
                "src",
                "auth",
                "custom_authorizer",
                "permissions.py",
            )
        )
        spec = importlib.util.spec_from_file_location("_authorizer_permissions", authorizer_copy)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        from shared_utilities.permissions import RESOURCES as layer_resources

        assert "entity-views" in module.RESOURCES
        assert layer_resources == module.RESOURCES


# ---------------------------------------------------------------------------
# 2. Default role mappings
# ---------------------------------------------------------------------------


class TestDefaultRoleMappings:
    """AC: admin roles hold all four; the power-user role authors but cannot ship."""

    @staticmethod
    def _sets(*, is_default: bool = True):
        from shared_utilities.system_permission_sets import build_system_permission_sets

        return build_system_permission_sets(is_default=is_default)

    @pytest.mark.parametrize("action", ["create", "update", "publish", "delete"])
    def test_admin_holds_every_action(self, action):
        from shared_utilities.permissions import permission_granted

        admin = self._sets()["tenant-administrators"]["permissions"]
        assert permission_granted(admin.keys(), f"entity-views:{action}")

    def test_admin_of_a_non_default_tenant_holds_them_too(self):
        """The platform carve-out must not accidentally withhold a tenant action."""
        from shared_utilities.permissions import permission_granted

        admin = self._sets(is_default=False)["tenant-administrators"]["permissions"]
        for action in ("create", "update", "publish", "delete"):
            assert permission_granted(admin.keys(), f"entity-views:{action}")

    @pytest.mark.parametrize("action", ["create", "read", "list", "update", "delete"])
    def test_editor_can_author_a_view(self, action):
        from shared_utilities.permissions import permission_granted

        editor = self._sets()["system-editor"]["permissions"]
        assert permission_granted(editor.keys(), f"entity-views:{action}")

    def test_editor_cannot_ship_one(self):
        """The whole point of the split: authoring is not publishing.

        ``publish`` also gates archive and rollback, so withholding it withholds
        the entire lifecycle — an Editor cannot change what consumers see.
        """
        from shared_utilities.permissions import permission_granted

        editor = self._sets()["system-editor"]["permissions"]
        assert not permission_granted(editor.keys(), "entity-views:publish")

    def test_editor_holds_the_edge_read_capabilities_too(self):
        """Not redundant with the handler's any-of: the EDGE gates on ``:list``.

        The authorizer requires ``entity-views:list`` for ``GET /entity-views``
        specifically, so an author holding only create+update would be refused at
        the edge before the handler's any-of ever ran — able to write a view they
        could not open.
        """
        from shared_utilities.permissions import permission_granted

        editor = self._sets()["system-editor"]["permissions"]
        assert permission_granted(editor.keys(), "entity-views:list")
        assert permission_granted(editor.keys(), "entity-views:read")

    @pytest.mark.parametrize("action", ["create", "read", "list", "update", "publish", "delete"])
    def test_viewer_holds_none_of_them(self, action):
        """AC: a principal with no Entity View permissions has no authoring route."""
        from shared_utilities.permissions import permission_granted

        viewer = self._sets()["system-viewer"]["permissions"]
        assert not permission_granted(viewer.keys(), f"entity-views:{action}")

    def test_viewer_can_still_resolve_an_entity_page(self):
        """Reading a page is an ENTITY read, deliberately not a view-management one."""
        from shared_utilities.permissions import permission_granted

        viewer = self._sets()["system-viewer"]["permissions"]
        assert permission_granted(viewer.keys(), "entities:read")

    def test_every_seeded_entity_view_capability_is_registered(self):
        """A seed naming an unregistered capability would be unassignable."""
        from shared_utilities.permissions import ACTIONS, RESOURCES

        for definition in self._sets().values():
            for capability in definition["permissions"]:
                resource, _, action = capability.partition(":")
                if resource != "entity-views":
                    continue
                assert resource in RESOURCES
                assert action in ACTIONS


# ---------------------------------------------------------------------------
# 3. Mid-session revocation
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("tables")
class TestRevocationIsSpecificAndWorkPreserving:
    """AC: revocation produces a specific, work-preserving rejection."""

    @staticmethod
    def _create_draft(views_handler, lambda_context, entity_type_id="person"):
        response = views_handler(
            _event("POST", "/entity-views", body=_definition(entity_type_id)),
            lambda_context,
        )
        assert response["statusCode"] == 201, response["body"]
        return response

    def test_the_refusal_names_the_missing_capability(self, views_handler, lambda_context):
        """A bare FORBIDDEN cannot tell the author which grant to ask for."""
        self._create_draft(views_handler, lambda_context)
        response = views_handler(
            _event(
                "POST",
                "/entity-views/person/publish",
                permissions="entity-views:create,entity-views:update",
            ),
            lambda_context,
        )

        assert response["statusCode"] == 403
        error = _body(response)["error"]
        assert error["code"] == "ENTITYVIEW-009"
        assert error["details"]["requiredPermissions"] == ["entity-views:publish"]

    def test_the_refusal_promises_the_draft_survived_and_it_did(
        self, views_handler, lambda_context
    ):
        """The promise and the fact, asserted together.

        Structurally the draft cannot be lost — permission is checked before any
        write — but the reader has no way to know that unless the refusal says so,
        which is the whole reason this error exists.
        """
        self._create_draft(views_handler, lambda_context)

        refused = views_handler(
            _event(
                "PUT",
                "/entity-views/person/draft",
                body={"revision": 1},
                permissions="entity-views:read",
            ),
            lambda_context,
        )
        assert refused["statusCode"] == 403
        assert _body(refused)["error"]["details"]["draftPreserved"] is True

        # The fact: the draft is still readable, and still actionable by a
        # principal who kept update.
        still_there = views_handler(_event("GET", "/entity-views/person"), lambda_context)
        assert still_there["statusCode"] == 200

    def test_a_revoked_publisher_can_still_edit_when_they_kept_update(
        self, views_handler, lambda_context
    ):
        """AC: drafts remain actionable by principals holding update/delete."""
        self._create_draft(views_handler, lambda_context)
        response = views_handler(
            _event("DELETE", "/entity-views/person/draft", permissions="entity-views:delete"),
            lambda_context,
        )
        assert response["statusCode"] == 204

    def test_an_any_of_refusal_reports_every_acceptable_capability(
        self, views_handler, lambda_context
    ):
        """Naming only the first would send the caller after the wrong grant."""
        response = views_handler(
            _event("GET", "/entity-views", permissions="entities:read"),
            lambda_context,
        )

        assert response["statusCode"] == 403
        details = _body(response)["error"]["details"]
        assert details["requiredPermissions"] == [
            "entity-views:create",
            "entity-views:update",
            "entity-views:publish",
            "entity-views:delete",
        ]

    def test_the_action_refusal_is_distinguishable_from_the_partition_refusal(
        self, views_handler, lambda_context
    ):
        """``009`` refuses the ACTION; ``005`` refuses the PARTITION.

        A client that cannot tell them apart cannot tell "you may not do this"
        from "you may not do this here".
        """
        platform_scoped = views_handler(
            _event(
                "POST",
                "/entity-views",
                body=_definition("person", scope="platform"),
                permissions="*:*",
            ),
            lambda_context,
        )
        assert platform_scoped["statusCode"] == 403
        assert _body(platform_scoped)["error"]["code"] == "ENTITYVIEW-005"

        action_refused = views_handler(
            _event(
                "POST", "/entity-views", body=_definition("person"), permissions="entities:read"
            ),
            lambda_context,
        )
        assert action_refused["statusCode"] == 403
        assert _body(action_refused)["error"]["code"] == "ENTITYVIEW-009"


# ---------------------------------------------------------------------------
# 4. No route without a grant
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("tables")
class TestNoRouteWithoutAGrant:
    """AC: a principal with no Entity View permissions has no route to authoring."""

    MANAGEMENT_REQUESTS = [
        ("GET", "/entity-views", None),
        ("POST", "/entity-views", {"entityTypeId": "person"}),
        ("GET", "/entity-views/person", None),
        ("PUT", "/entity-views/person/draft", {"revision": 1}),
        ("DELETE", "/entity-views/person/draft", None),
        ("POST", "/entity-views/person/publish", None),
        ("POST", "/entity-views/person/archive", None),
        ("POST", "/entity-views/person/rollback", {"version": 1}),
    ]

    @pytest.mark.parametrize("method,path,body", MANAGEMENT_REQUESTS)
    def test_an_entity_reader_reaches_no_management_route(
        self, views_handler, lambda_context, method, path, body
    ):
        """A Viewer's exact scope set: entity reads, zero view-management actions."""
        response = views_handler(
            _event(method, path, body=body, permissions="entities:read,entities:list"),
            lambda_context,
        )
        assert response["statusCode"] == 403
        assert _body(response)["error"]["code"] == "ENTITYVIEW-009"

    def test_but_that_same_principal_still_resolves_a_page(self, views_handler, lambda_context):
        """The refusal must be targeted, or it would break every entity page.

        Without a positive control the class above would pass just as well if the
        route table denied everything.
        """
        response = views_handler(
            _event(
                "GET",
                "/entity-views/resolve",
                permissions="entities:read",
                query={"entityType": "person"},
            ),
            lambda_context,
        )
        assert response["statusCode"] == 200
