"""Route-to-permission mapping for the Schema API.

Every route requires authentication via the unified Lambda authorizer.
Context is injected via get_current_context() (tenant_id, user_id).
No Lambda-to-Lambda calls; all inter-service communication goes through
API Gateway + the shared SDK.

"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from shared_utilities.request_context import RequestContext

# ---------------------------------------------------------------------------
# Platform plane: the system catalog partition PK=SYSTEM#SCHEMAS is
# readable cross-tenant but WRITABLE only from the platform plane. A write to a
# system record requires platform-operator authority — expressed via the
# ``platform.schemas:admin`` scope, which (by the permission_granted platform
# carve-out) is satisfied ONLY by ``platform.*:*`` (the ``platform-operators``
# set, a direct grant in ``default``) and NEVER by a tenant-wide ``*:*``. So a
# tenant-plane principal is rejected regardless of the permission strings it
# holds. ``schemas:admin`` is the human-facing vocabulary label for this action.
# ---------------------------------------------------------------------------

DEFAULT_TENANT_ID = "default"

# The platform-plane scope actually enforced in-handler for SYSTEM#SCHEMAS
# writes. Distinct from the tenant-plane ``schemas:admin`` vocabulary label.
PLATFORM_SCHEMA_ADMIN_SCOPE = "platform.schemas:admin"


def has_platform_schema_authority(context: RequestContext) -> bool:
    """Whether *context* may write the system catalog (PK=SYSTEM#SCHEMAS).

    True only for a ``default``-tenant principal holding platform authority
    (``platform.*:*`` → ``platform.schemas:admin``). A tenant-plane principal —
    even a tenant super-admin (``*:*``) — is denied by the platform carve-out
    baked into ``permission_granted``.
    """
    return context.tenant_id == DEFAULT_TENANT_ID and context.has_permission(
        PLATFORM_SCHEMA_ADMIN_SCOPE
    )


def read_tenant_for_record(definition: Any, caller_tenant_id: str) -> str:
    """Tenancy a system-catalog record's own rows and events belong to.

    A seeded (``origin == "system"``) record lives in the shared
    ``SYSTEM#SCHEMAS`` partition, so BOTH sides of its lifecycle must be scoped
    to the ``SYSTEM`` sentinel rather than to whoever is acting:

    - **Reads** of its related rows (versions) — under the caller's tenant they
      simply miss, so a seeded schema resolved with no fields.
    - **Events** it emits — a platform-plane edit scoped to the editing admin's
      tenant rebuilt only that admin's capabilities projection, leaving the
      catalog and every other tenant's document silently divergent, with the
      SYSTEM projection unmoved so the catalog stamp could not detect it either.

    Tenant records are unaffected: the caller's tenant is returned unchanged.
    This is a tenancy question only — the authority to write a system record is
    still gated by :func:`require_platform_schema_authority`.
    """
    from infra.constants import SYSTEM_TENANT_ID

    origin = getattr(definition, "origin", None)
    return SYSTEM_TENANT_ID if origin == "system" else caller_tenant_id


def require_platform_schema_authority(context: RequestContext) -> None:
    """Reject a system-catalog write attempted from the tenant plane.

    Raises :class:`SystemDefinedImmutableError` (403 SCHEMA-007) when the caller
    lacks the platform-plane authority required to write PK=SYSTEM#SCHEMAS. The
    Schema Service is the single writer of the seeded system catalog; tenants may
    only shadow system records with their own tenant-partition overrides.
    """
    if not has_platform_schema_authority(context):
        from domain.errors import SystemDefinedImmutableError

        raise SystemDefinedImmutableError(
            "System (seeded) schema records are writable only from the platform "
            "plane; tenants may create overrides but cannot modify system records"
        )


# ---------------------------------------------------------------------------
# Tenant-plane admin authority
# ---------------------------------------------------------------------------
# Transitioning a block config's ``versioningEnabled`` / ``promotionPolicy.writeMode``
# is a tenant-admin action — governance-shaping, not routine schema editing. It
# requires the **tenant-plane** ``schemas:admin`` authority (the human-facing
# vocabulary label), which a tenant super-admin (``*:*``) satisfies but a bare
# ``schemas:update`` holder does NOT. This is distinct from the platform
# carve-out (:data:`PLATFORM_SCHEMA_ADMIN_SCOPE`): it governs a tenant's OWN
# namespace policy, not the seeded system catalog.
#
# Enforced in-handler by ``PATCH /v1/schemas/blocks/{blockId}/config``, whose route
# grant is ``schemas:update``: the same request can also carry routine edits
# (``aliasPolicy``, ``confidenceThreshold``, ``requireCompliant``,
# ``requireDistinctPromoter``) that must NOT require admin, so the distinction is
# which attribute changed rather than which route was called. That is why this scope
# appears in no route table and is the documented exception to the
# one-grant-per-route rule.

TENANT_SCHEMA_ADMIN_SCOPE = "schemas:admin"


def has_tenant_schema_admin_authority(context: RequestContext) -> bool:
    """Whether *context* holds tenant-plane schema-admin authority.

    True when the principal is granted the tenant-plane ``schemas:admin`` scope
    (a tenant super-admin's ``*:*`` satisfies it; bare ``schemas:update`` does
    not). Deliberately NOT the platform carve-out — this governs the tenant's
    own namespace policy.
    """
    return context.has_permission(TENANT_SCHEMA_ADMIN_SCOPE)


def require_tenant_schema_admin_authority(context: RequestContext) -> None:
    """Reject a namespace policy transition attempted without tenant-admin.

    Raises :class:`SchemaValidationError`-family Forbidden (SCHEMA-007) when the
    caller lacks tenant-plane ``schemas:admin``. Used to gate
    ``versioningEnabled`` / ``promotionPolicy.writeMode`` transitions on
    ``PATCH /v1/schemas/blocks/{blockId}/config`` — bare ``schemas:update``,
    which is that route's grant, is insufficient for those two attributes.
    """
    if not has_tenant_schema_admin_authority(context):
        from domain.errors import SystemDefinedImmutableError

        raise SystemDefinedImmutableError(
            "Transitioning a namespace's versioningEnabled/writeMode requires "
            "tenant-admin authority (schemas:admin); bare schemas:update is "
            "insufficient."
        )


# ---------------------------------------------------------------------------
# Permission set
# ---------------------------------------------------------------------------
# No schemas:delete exists (no destructive deletes).

PERMISSIONS: set[str] = {
    # Schema CRUD & lifecycle
    "schemas:read",  # list/search/get/resolve/dry-run validate/impact/migration status
    "schemas:create",  # create new schema (POST /schemas/{typedSchema})
    "schemas:update",  # update draft / new draft version / delete unpublished draft
    "schemas:publish",  # publish a version
    "schemas:deprecate",  # deprecate a schema
    "schemas:archive",  # archive a schema
    # Platform-plane system-catalog action. Writes to PK=SYSTEM#SCHEMAS
    # require platform-operator authority (``platform-operators``); a
    # tenant-plane principal is rejected regardless of the strings it holds
    # (enforced in-handler by require_platform_authority, not the route map).
    "schemas:admin",
    # NOTE: the retired ``namespace:read_config`` / ``namespace:edit_config``
    # vocabulary is GONE. Namespace routes now use the unified
    # ``schemas:read`` / ``schemas:create`` / ``schemas:update`` actions below.
}

# ---------------------------------------------------------------------------
# Route → required permission mapping
# ---------------------------------------------------------------------------
# Routes match the actual handlers registered in api/routes/*.py.

ROUTE_PERMISSIONS: dict[str, str] = {
    # -----------------------------------------------------------------------
    # Field registry (fields.py)
    #
    # `create` rather than `update` on POST because a
    # supplied id is still a create; the platform-partition case needs
    # `platform.schemas:admin` ON TOP, checked in the handler rather than
    # expressed here — this table is one permission per route, and a route with
    # two requirements cannot be stated in it without the second silently
    # becoming an alternative to the first.
    # -----------------------------------------------------------------------
    "GET /v1/schemas/fields": "schemas:read",
    "POST /v1/schemas/fields": "schemas:create",
    "GET /v1/schemas/fields/{fieldId}": "schemas:read",
    "PATCH /v1/schemas/fields/{fieldId}": "schemas:update",
    # -----------------------------------------------------------------------
    # Blocks (blocks.py)
    #
    # The config PATCH is `schemas:update` like any other mutation; the
    # contract's extra requirement — `schemas:admin` for a `versioningEnabled`
    # or `writeMode` transition — is a SECOND requirement on the same route and
    # is checked in the handler. Stating it here instead would make it look like
    # an alternative to `schemas:update` rather than an addition to it.
    # -----------------------------------------------------------------------
    "GET /v1/schemas/blocks": "schemas:read",
    "POST /v1/schemas/blocks": "schemas:create",
    "GET /v1/schemas/blocks/{blockId}": "schemas:read",
    "PATCH /v1/schemas/blocks/{blockId}": "schemas:update",
    "GET /v1/schemas/blocks/{blockId}/name-history": "schemas:read",
    "POST /v1/schemas/blocks/{blockId}/copy": "schemas:create",
    "GET /v1/schemas/blocks/{blockId}/config": "schemas:read",
    # Namespace-addressed resolution + config. These replace the retired model's
    # `GET /v1/schemas/namespaces/{ns}` pair: every consumer of the metadata write gate holds
    # a namespace string, not an opaque block id.
    "GET /v1/schemas/blocks/by-namespace/{ns}": "schemas:read",
    "GET /v1/schemas/blocks/by-namespace/{ns}/config": "schemas:read",
    "PATCH /v1/schemas/blocks/{blockId}/config": "schemas:update",
    # -----------------------------------------------------------------------
    # Block versions (block_versions.py)
    #
    # The four lifecycle endpoints each name their own capability, following the
    # frozen contract's transition table rather than a shared `schemas:update`.
    # That separation is what lets an operator hold `schemas:publish` without
    # `schemas:archive` — publishing is routine and archiving is irreversible.
    #
    # `schemas:deprecate` IS NOT A GRANTABLE PERMISSION, and this table names it
    # anyway — deliberately, and it is worth knowing why before "fixing" either
    # side. `deprecate` is absent from
    # `shared_utilities.permissions.LIFECYCLE_ACTIONS` (which has `publish`,
    # `archive`, `restore`, `promote`, `rollback`, `transition`), so
    # `validate_permission_string` refuses it and no permission set can carry it.
    # This table is a REFERENCE table — that edge was established earlier
    # enforcement uses the authorizer's own wildcard table, which correctly maps
    # both deprecate routes to `schemas:update` — so the value here documents the
    # capability the contract *describes* rather than one anything checks. The retired model
    # deprecate route above has said `schemas:deprecate` since it was written, for
    # the same reason. Changing this to `schemas:update` would make the table agree
    # with the authorizer and disagree with the contract; registering `deprecate`
    # as an action is the real fix and is a permissions-model decision, not a
    # drive-by inside a route story.
    # -----------------------------------------------------------------------
    "GET /v1/schemas/blocks/{blockId}/versions": "schemas:read",
    "POST /v1/schemas/blocks/{blockId}/versions": "schemas:create",
    "GET /v1/schemas/blocks/{blockId}/versions/{major}": "schemas:read",
    # The compiled standalone artifact for one major — what a metadata validator reads.
    "GET /v1/schemas/blocks/{blockId}/versions/{major}/artifact": "schemas:read",
    "POST /v1/schemas/blocks/{blockId}/versions/{major}/publish": "schemas:publish",
    "POST /v1/schemas/blocks/{blockId}/versions/{major}/deprecate": "schemas:deprecate",
    "POST /v1/schemas/blocks/{blockId}/versions/{major}/archive": "schemas:archive",
    # -----------------------------------------------------------------------
    # Axes, profiles and mounts (profiles.py)
    #
    # Every mutating profile/mount operation is `schemas:update` rather than a
    # per-shape capability, because they are all one authority in practice: a
    # caller who can add a mount can change the compiled artifact, and one who
    # can delete a mount can do the same thing by subtraction. Splitting them
    # would suggest a meaningful boundary that does not exist.
    # -----------------------------------------------------------------------
    "GET /v1/schemas/axes": "schemas:read",
    "POST /v1/schemas/axes": "schemas:create",
    "GET /v1/schemas/axes/{axisId}": "schemas:read",
    "GET /v1/schemas/profiles": "schemas:read",
    "POST /v1/schemas/profiles": "schemas:create",
    "GET /v1/schemas/profiles/{profileId}": "schemas:read",
    "PATCH /v1/schemas/profiles/{profileId}": "schemas:update",
    "GET /v1/schemas/profiles/{profileId}/mounts": "schemas:read",
    "POST /v1/schemas/profiles/{profileId}/mounts": "schemas:update",
    "GET /v1/schemas/profiles/{profileId}/mounts/{mountId}": "schemas:read",
    "PATCH /v1/schemas/profiles/{profileId}/mounts/{mountId}": "schemas:update",
    "DELETE /v1/schemas/profiles/{profileId}/mounts/{mountId}": "schemas:update",
    # -----------------------------------------------------------------------
    # Composition + impact (compositions.py)
    #
    # Both composition routes are `schemas:read` despite being POSTs: the profile
    # set is a request BODY because a set of ids does not fit a path segment, and
    # neither persists anything. Mapping them to `schemas:create` because of the
    # verb would require every reader to hold a write capability.
    # -----------------------------------------------------------------------
    "POST /v1/schemas/compositions/resolve": "schemas:read",
    "POST /v1/schemas/compositions/validate": "schemas:read",
    "GET /v1/schemas/blocks/{blockId}/dependents": "schemas:read",
    # -----------------------------------------------------------------------
    # Capabilities contract (capabilities.py)
    # -----------------------------------------------------------------------
    "GET /v1/schemas/capabilities": "schemas:read",
    # The content-index mappings the indexes reconciler applies (design 7.3).
    "GET /v1/schemas/mappings": "schemas:read",
    # -----------------------------------------------------------------------
    # Namespace CRUD + config (namespaces.py)
    # -----------------------------------------------------------------------
}


#: Schema routes gated by ANOTHER domain's action, listed apart so the schema vocabulary
#: stays closed and every exception is visible in one place.
#:
#: ``POST /v1/schemas/reframe-crop-lanes`` ensures the crop lane for a ratio exists. It is
#: part of saving a crop plan, which is an asset edit, and it can only ever create the one
#: fixed lane shape under ``reframe.crop.`` — so it requires the editor's ``assets:update``
#: rather than turning every editor into a schema author with ``schemas:create``.
CROSS_DOMAIN_ROUTE_PERMISSIONS: dict[str, str] = {
    "POST /v1/schemas/reframe-crop-lanes": "assets:update",
}
ROUTE_PERMISSIONS.update(CROSS_DOMAIN_ROUTE_PERMISSIONS)


def get_permission_for_route(method: str, path: str) -> str | None:
    """Look up the required permission for a given HTTP method + path.

    Returns the permission string if found, None otherwise.
    This is used by the unified authorizer to enforce RBAC.
    """
    key = f"{method.upper()} {path}"
    return ROUTE_PERMISSIONS.get(key)
