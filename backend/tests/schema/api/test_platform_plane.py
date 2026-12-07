"""Platform-plane authority + capability-floor-under-shadowing tests.

Pins the platform-plane boundary and the shadowing rules for the Schema
Service:

- Writes to the system catalog (PK=SYSTEM#SCHEMAS — records with
  ``origin=="system"``) require the ``default`` tenant's
  ``tenant-administrators`` authority (``platform.schemas:admin``, satisfied
  only by ``platform.*:*``). A tenant-plane principal — even a tenant
  super-admin holding ``*:*`` — is rejected with 403 SCHEMA-007 regardless of
  the permission strings it holds.
- The permission vocabulary no longer carries ``namespace:*`` strings; namespace
  routes use ``schemas:read`` / ``schemas:create`` / ``schemas:update``.
- Tenant ``(name, layer)`` overrides resolve ahead of system with fallback
  (shadowing resolution) — this test runs now.
- The V1 capability-floor-under-shadowing tests went with ``FieldDefinition``; the block field's own ``capability_floor``
  carries that rule now.

"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from domain.errors import SystemDefinedImmutableError

from permissions import (
    DEFAULT_TENANT_ID,
    PERMISSIONS,
    PLATFORM_SCHEMA_ADMIN_SCOPE,
    ROUTE_PERMISSIONS,
    has_platform_schema_authority,
    require_platform_schema_authority,
)

# ---------------------------------------------------------------------------
# Context builder — a real-enough RequestContext for the matcher
# ---------------------------------------------------------------------------


def _context(tenant_id: str, permissions: list[str]):
    """Build a RequestContext with real permission-matching semantics.

    Uses the actual RequestContext so ``has_permission`` runs the shared
    ``permission_granted`` matcher (including the platform carve-out) — a
    MagicMock would make the guard vacuously pass.
    """
    from shared_utilities.request_context import RequestContext

    return RequestContext(tenant_id=tenant_id, user_id="u-1", permissions=permissions)


# ---------------------------------------------------------------------------
# Platform-plane authority
# ---------------------------------------------------------------------------


class TestPlatformSchemaAuthority:
    """PK=SYSTEM#SCHEMAS writes require default-tenant platform authority."""

    def test_default_tenant_platform_admin_allowed(self):
        ctx = _context(DEFAULT_TENANT_ID, ["platform.*:*"])
        assert has_platform_schema_authority(ctx) is True
        # Does not raise.
        require_platform_schema_authority(ctx)

    def test_tenant_superadmin_rejected(self):
        """A tenant super-admin (*:*) is denied by the platform carve-out."""
        ctx = _context("t-123", ["*:*"])
        assert has_platform_schema_authority(ctx) is False
        with pytest.raises(SystemDefinedImmutableError) as exc:
            require_platform_schema_authority(ctx)
        assert exc.value.error_code == "SCHEMA-007"

    def test_default_tenant_without_platform_scope_rejected(self):
        """Even the default tenant needs the platform scope, not just tenant *:*."""
        ctx = _context(DEFAULT_TENANT_ID, ["*:*"])
        assert has_platform_schema_authority(ctx) is False
        with pytest.raises(SystemDefinedImmutableError):
            require_platform_schema_authority(ctx)

    def test_platform_admin_in_non_default_tenant_rejected(self):
        """Platform authority is reserved to the default tenant."""
        ctx = _context("t-other", ["platform.*:*"])
        assert has_platform_schema_authority(ctx) is False
        with pytest.raises(SystemDefinedImmutableError):
            require_platform_schema_authority(ctx)

    def test_holding_bare_schemas_admin_string_is_insufficient(self):
        """The tenant-plane ``schemas:admin`` label never satisfies the
        platform-plane action — strings alone can't cross the plane boundary."""
        ctx = _context(DEFAULT_TENANT_ID, ["schemas:admin"])
        assert has_platform_schema_authority(ctx) is False

    def test_platform_scope_constant_is_carve_out_gated(self):
        assert PLATFORM_SCHEMA_ADMIN_SCOPE == "platform.schemas:admin"


# ---------------------------------------------------------------------------
# Permission vocabulary
# ---------------------------------------------------------------------------


class TestNamespaceVocabulary:
    """namespace:* strings are gone; namespace routes use schemas:* actions."""

    def test_no_namespace_strings_in_vocabulary(self):
        assert "namespace:read_config" not in PERMISSIONS
        assert "namespace:edit_config" not in PERMISSIONS

    def test_no_namespace_strings_in_route_map(self):
        assert not any(perm.startswith("namespace:") for perm in ROUTE_PERMISSIONS.values())

    def test_schemas_admin_is_platform_plane_action(self):
        assert "schemas:admin" in PERMISSIONS

    #: The namespace control plane is now the BLOCK control plane — a namespace IS a block,
    #: so these are the routes that replaced V1's `/schemas/namespaces` pair. The
    #: claim is unchanged and is what this class exists for: governance routes are gated by
    #: `schemas:*` actions, never by a `namespace:*` vocabulary of their own.
    @pytest.mark.parametrize(
        ("route", "expected"),
        [
            ("POST /v1/schemas/blocks", "schemas:create"),
            ("GET /v1/schemas/blocks", "schemas:read"),
            ("GET /v1/schemas/blocks/{blockId}", "schemas:read"),
            ("PATCH /v1/schemas/blocks/{blockId}", "schemas:update"),
            ("GET /v1/schemas/blocks/by-namespace/{ns}", "schemas:read"),
            ("GET /v1/schemas/blocks/by-namespace/{ns}/config", "schemas:read"),
            ("GET /v1/schemas/blocks/{blockId}/config", "schemas:read"),
            ("PATCH /v1/schemas/blocks/{blockId}/config", "schemas:update"),
        ],
    )
    def test_the_block_control_plane_uses_schemas_actions(self, route, expected):
        assert ROUTE_PERMISSIONS[route] == expected


# ---------------------------------------------------------------------------
# System-record write guard is applied at the mutating routes
# ---------------------------------------------------------------------------


class TestTenantModificationOfSeededRecordRejected:
    """A tenant principal resolving a system record cannot mutate it.

    Ported from V1's `PATCH /schemas/entity-types/{id}` to V2's `PATCH /schemas/blocks/{id}`.
    The claim is unchanged and is the point of the platform plane: a SYSTEM-origin record is
    readable by every tenant and writable by none of them, so the refusal has to come from the
    ORIGIN on the stored record rather than from the caller's permissions — the caller here
    holds `*:*` and is still refused.
    """

    def test_the_block_patch_route_rejects_a_system_record_for_a_tenant(self, monkeypatch):
        from api.routes import blocks
        from domain.records import Block
        from domain.vocabulary import BlockStatus, Origin, Plane

        ctx = _context("t-123", ["schemas:update", "*:*"])
        monkeypatch.setattr(blocks, "get_current_context", lambda: ctx)

        system_block = Block(
            block_id="blk-system-person",
            namespace="entity.person",
            plane=Plane.ASSET,
            origin=Origin.SYSTEM,
            owner_tenant_id=None,
            status=BlockStatus.ACTIVE,
            display_name="Person",
        )
        repo = MagicMock()
        repo.get_block.return_value = system_block
        monkeypatch.setattr(blocks, "_repository", repo)

        event = {
            "httpMethod": "PATCH",
            "path": "/schemas/blocks/blk-system-person",
            "resource": "/schemas/blocks/blk-system-person",
            "headers": {"Content-Type": "application/json", "If-Match": "anything"},
            "queryStringParameters": {},
            "pathParameters": None,
            "body": '{"displayName": "Hijacked"}',
            "isBase64Encoded": False,
            "requestContext": {"stage": "test", "requestId": "r-1", "identity": {}},
            "stageVariables": None,
        }

        from api.app import app

        result = app.resolve(event, MagicMock())
        assert result["statusCode"] == 403, (
            "a tenant patched a SYSTEM-origin block. The fence is the record's origin, not the "
            f"caller's permissions — this caller holds `*:*`. Got {result['statusCode']}."
        )
        repo.put_block.assert_not_called()


# ---------------------------------------------------------------------------
# Shadowing resolution — runs now
# ---------------------------------------------------------------------------


# (TestShadowingResolution deleted - the by-layer segment resolution and
# the name==kind convention are gone, timeline-metadata-model. Tenant
# shadowing of SYSTEM records is pinned by the get_definition_by_id tests.)
