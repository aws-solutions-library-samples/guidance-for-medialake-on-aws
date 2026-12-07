"""Tenant-Provisioning Worker — seeds a new tenant on ``TenantCreated``.

When the tenants domain publishes ``TenantCreated`` (source
``media-lake.tenants``) for a brand-new tenant, this event-driven worker
provisions everything that makes the tenant immediately usable and never
permissionless:

  1. the system permission sets (``system-viewer``, ``system-editor``,
     ``tenant-administrators``), the role and default team → permission-set
     assignments, and their pre-computed RESOLVED_PERMISSIONS — via the single
     source of truth ``shared_utilities.system_permission_sets``. No
     ``platform-operators`` set: that exists only in ``default``;
  2. a first tenant admin — a Cognito user (``admin_create_user`` invite email,
     ``custom:tenant_id={newTenant}``), a ``MEMBERSHIP#TENANT#{newTenant}`` with
     ``role="admin"``, and an ``ACTIVE_TENANT`` pointer. The ``admin`` role's
     pre-written role row gives the FIRST token ``*:*`` (AC #3).

**Domain ownership / packaging.** This worker lives in the permissions domain
because that domain holds the permissions-table IAM and its domain layer exposes
``infra.repositories.PermissionsRepository``. Per-domain Lambda layers package
each domain's ``domain``/``infra`` as bare top-level packages, so this worker
CANNOT import the tenants- or users-domain packages at runtime (they would
collide on the bare ``domain`` name). It therefore writes the users-table
membership + active-tenant items and calls Cognito DIRECTLY here, reproducing
``MemberRepository.add_member`` / ``set_active_tenant`` and
``CognitoUsersClient.create_user`` byte-for-byte. Cross-domain wiring stays
EventBridge-only (no Lambda-to-Lambda); the tenants API Lambda keeps its
single-owner IAM.

**Idempotency + resilience (AC #5).** Every DynamoDB write is conditional
(``attribute_not_exists``) or a safe upsert; Cognito ``UsernameExistsException``
is swallowed. The worker's EventBridge target has retry + a DLQ (mirrors the
resolve-worker). A permanent failure raises so the invocation is retried and,
after retries, DLQ'd — a tenant is never SILENTLY left permissionless.
"""

import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError

from shared_utilities import background_middleware
from shared_utilities.membership import MemberRole, MembershipStore
from shared_utilities.membership_projection import new_membership_projection_from_cognito
from shared_utilities.system_config_seeds import register_all_providers  # noqa: F401
from shared_utilities.system_permission_sets import (
    seed_role_assignments,
    seed_role_resolved_permissions,
    seed_system_sets,
)
from shared_utilities.system_seed_registry import SeedContext, iter_seed_providers, seed_tenant

logger = Logger()
tracer = Tracer()
metrics = Metrics()

PERMISSIONS_TABLE_NAME = os.environ.get("PERMISSIONS_TABLE_NAME", "")
USERS_TABLE_NAME = os.environ.get("USERS_TABLE_NAME", "")
CONFIG_TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
COGNITO_USER_POOL_ID = os.environ.get("COGNITO_USER_POOL_ID", "")

# The default tenant is bootstrap-seeded at deploy time and is the
# ONLY tenant that carries ``platform.*:*``. Runtime provisioning must never run
# for it (a ``TenantCreated`` for ``default`` never occurs at runtime, but guard
# it so the carve-out cannot regress).
DEFAULT_TENANT_ID = "default"

_SYSTEM_ACTOR = "system"


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """EventBridge-triggered handler: provision a new tenant on ``TenantCreated``."""
    detail = event.get("detail", {})
    tenant_id = detail.get("tenant_id", "")

    if not tenant_id:
        logger.warning("Missing tenant_id in TenantCreated detail — nothing to provision")
        metrics.add_metric(name="TenantProvisioningSkipped", unit=MetricUnit.Count, value=1)
        return

    # Never provision the default tenant through the runtime path (the
    # deploy-seed owns it, and it is the only tenant that keeps platform.*:*).
    if tenant_id == DEFAULT_TENANT_ID:
        logger.info("TenantCreated for the default tenant — no-op (deploy-seeded)")
        metrics.add_metric(name="TenantProvisioningSkipped", unit=MetricUnit.Count, value=1)
        return

    try:
        provision_tenant(tenant_id, detail)
    except Exception:
        # Fail loudly: raising lets EventBridge retry and, after retries, route to
        # the DLQ. A permanent failure must be observable — never a silent
        # permissionless tenant (AC #5).
        metrics.add_metric(name="TenantProvisioningFailed", unit=MetricUnit.Count, value=1)
        logger.exception("Tenant provisioning failed", extra={"tenant_id": tenant_id})
        raise

    metrics.add_metric(name="TenantProvisioned", unit=MetricUnit.Count, value=1)


@tracer.capture_method
def provision_tenant(tenant_id: str, detail: dict[str, Any]) -> None:
    """Seed the new tenant's system sets and its first admin (idempotent)."""
    perms_table = _permissions_table()

    # 1. System permission sets, role assignments and role resolved rows (no
    #    platform-operators set: that exists only in ``default``).
    seed_system_sets(perms_table, tenant_id, is_default=False)
    seed_role_assignments(perms_table, tenant_id)
    seed_role_resolved_permissions(perms_table, tenant_id, is_default=False)
    logger.info("Seeded system sets for tenant", extra={"tenant_id": tenant_id})

    # 1b. Seed every OTHER registered tenant resource (config row + collection
    #     types + shared-system governance postures) via the seed registry — the
    #     SAME single source of truth the deploy-time seed uses for the default
    #     tenant, so a new tenant receives identical data. Create-only
    #     (force=False) so re-delivery is idempotent and tenant customizations are
    #     never clobbered. Delegation postures are written through the local
    #     writer (the worker owns the config-table write; it must not import the
    #     tenants domain — see module docstring).
    _seed_tenant_resources(tenant_id)
    logger.info("Seeded tenant resources", extra={"tenant_id": tenant_id})

    # 2. First tenant admin identity (from the event — never fabricated).
    first_admin = _extract_first_admin(detail)
    if not first_admin:
        logger.warning(
            "TenantCreated carried no firstAdmin block — sets seeded but no admin provisioned",
            extra={"tenant_id": tenant_id},
        )
        metrics.add_metric(name="TenantProvisionedWithoutAdmin", unit=MetricUnit.Count, value=1)
        return

    admin_sub = _create_first_admin(tenant_id, first_admin)
    if not admin_sub:
        logger.warning(
            "First admin exists but sub could not be resolved — skipping grant",
            extra={"tenant_id": tenant_id},
        )
        return

    # The admin role is the first admin's access (the tenant's role rows are
    # seeded above), so no direct grant is needed.
    _bind_admin_membership(tenant_id, admin_sub, _first_admin_projection(first_admin["email"]))
    logger.info(
        "Provisioned first tenant admin", extra={"tenant_id": tenant_id, "admin_sub": admin_sub}
    )


# ---------------------------------------------------------------------------
# First-admin identity + Cognito
# ---------------------------------------------------------------------------


def _extract_first_admin(detail: dict[str, Any]) -> dict[str, str] | None:
    """Pull the first-admin identity from the ``TenantCreated`` detail.

    The tenants domain threads a ``firstAdmin`` block onto ``TenantCreated`` from
    the validated ``CreateTenantRequest``. Fields are
    snake_case in the event detail (dataclass ``asdict``).
    """
    email = detail.get("first_admin_email")
    if not email:
        return None
    return {
        "email": email,
        "given_name": detail.get("first_admin_given_name") or "",
        "family_name": detail.get("first_admin_family_name") or "",
    }


def _create_first_admin(tenant_id: str, first_admin: dict[str, str]) -> str | None:
    """Create the Cognito first admin (idempotent). Returns the user's ``sub``.

    Reproduces ``CognitoUsersClient.create_user``: ``admin_create_user`` with
    ``custom:tenant_id`` + ``DesiredDeliveryMediums=["EMAIL"]`` (the built-in
    invite email — NOT the pending-invitation surface). Swallows
    ``UsernameExistsException`` and resolves the existing user's ``sub`` so a
    redelivered event is a safe no-op (AC #5).
    """
    client = _cognito_client()
    email = first_admin["email"]
    attrs = [
        {"Name": "email", "Value": email},
        {"Name": "email_verified", "Value": "true"},
        {"Name": "custom:tenant_id", "Value": tenant_id},
    ]
    if first_admin.get("given_name"):
        attrs.append({"Name": "given_name", "Value": first_admin["given_name"]})
    if first_admin.get("family_name"):
        attrs.append({"Name": "family_name", "Value": first_admin["family_name"]})

    try:
        result = client.admin_create_user(
            UserPoolId=COGNITO_USER_POOL_ID,
            Username=email,
            UserAttributes=attrs,
            DesiredDeliveryMediums=["EMAIL"],
        )
        return _sub_from_attributes(result.get("User", {}).get("Attributes", []))
    except client.exceptions.UsernameExistsException:
        logger.info("First admin already exists — resolving sub", extra={"tenant_id": tenant_id})
        return _lookup_sub(client, email)


def _lookup_sub(client: Any, email: str) -> str | None:
    """Resolve an existing Cognito user's ``sub`` by username (idempotency path)."""
    try:
        result = client.admin_get_user(UserPoolId=COGNITO_USER_POOL_ID, Username=email)
        return _sub_from_attributes(result.get("UserAttributes", []))
    except ClientError as exc:
        logger.warning("Failed to resolve existing admin sub", extra={"error": str(exc)})
        return None


def _first_admin_projection(email: str) -> dict[str, Any]:
    """The users-list row for the first admin's membership, read from Cognito.

    Best-effort: a read that fails gives ``{}``, the membership is still
    written, and the users list's read-repair fills the row in later.
    """
    try:
        user = _cognito_client().admin_get_user(UserPoolId=COGNITO_USER_POOL_ID, Username=email)
    except ClientError as exc:
        logger.warning(
            "Could not read the first admin's identity for the users-list row",
            extra={"error_code": exc.response.get("Error", {}).get("Code", "")},
        )
        return {}
    return new_membership_projection_from_cognito(user)


def _sub_from_attributes(attributes: list[dict[str, str]]) -> str | None:
    for attr in attributes:
        if attr.get("Name") == "sub":
            return attr.get("Value")
    return None


# ---------------------------------------------------------------------------
# Users table (membership + active tenant), through the membership store
# ---------------------------------------------------------------------------


def _bind_admin_membership(
    tenant_id: str, admin_sub: str, projection: dict[str, Any] | None = None
) -> None:
    """Make the first admin an active ``admin`` member, and point them at the tenant.

    ``projection`` is the users-list row, stored in the same write.

    Idempotent: a redelivery leaves an existing membership as is. The pointer
    is set only if the admin has none. The first admin of a new tenant can be an
    existing user of another tenant, and must not be moved out of the tenant
    they are working in.
    """
    store = MembershipStore(_users_table())
    if not store.ensure(
        admin_sub,
        tenant_id,
        role=MemberRole.ADMIN,
        invited_by=_SYSTEM_ACTOR,
        projection=projection or {},
    ):
        logger.info("Admin membership already exists", extra={"tenant_id": tenant_id})
    if not store.set_active_tenant_if_absent(admin_sub, tenant_id):
        logger.info(
            "Admin already has an active tenant; leaving it", extra={"tenant_id": tenant_id}
        )


# ---------------------------------------------------------------------------
# Tenant resource seeding (config row + collection types + governance postures)
# via the shared seed registry.
# ---------------------------------------------------------------------------


def _write_delegation(
    tenant_id: str, capability: str, posture: str, forced_value: bool | None = None
) -> None:
    """Persist a capability's default delegation posture for the new tenant.

    Byte-compatible with ``tenants.infra.repository.TenantRepository.set_delegation``
    (``PK=TENANT#{tenant}``, ``SK=DELEGATION#{capability}``,
    ``type=DELEGATION_CONTROL``). Written DIRECTLY here rather than through the
    tenants repository because per-domain Lambda layers package ``domain`` as a
    bare top-level package (a cross-domain import would collide) — the same reason
    this worker writes the users-table membership items directly. Idempotent
    upsert: a redelivered ``TenantCreated`` simply rewrites the same posture.

    Assumes ``CONFIG_TABLE_NAME`` is set — :func:`_seed_tenant_resources`
    validates it up front and raises when unset, so a misconfigured worker fails
    loudly (retry → DLQ) rather than silently marking a tenant provisioned with
    no config, collection types, or postures.
    """
    now = datetime.now(UTC).isoformat()
    item: dict[str, Any] = {
        "PK": f"TENANT#{tenant_id}",
        "SK": f"DELEGATION#{capability}",
        "type": "DELEGATION_CONTROL",
        "tenant_id": tenant_id,
        "capability": capability,
        "posture": posture,
        "updated_by": _SYSTEM_ACTOR,
        "updated_at": now,
    }
    if forced_value is not None:
        item["forced_value"] = forced_value
    _config_table().put_item(Item=item)


@tracer.capture_method
def _seed_tenant_resources(tenant_id: str) -> None:
    """Drive the seed registry for a new (non-default) tenant.

    Resolves the concrete DynamoDB tables each registered provider needs from the
    worker's own env vars, then runs every provider create-only. Providers that
    need a table this worker has no access to are skipped by the registry driver
    (their ``ctx.tables`` entry is absent), so extending the worker's table grants
    later widens what it seeds without any code change here.

    Fails loud when ``CONFIG_TABLE_NAME`` is unset: the config table backs every
    PER_TENANT provider and the delegation postures, so seeding without it would
    leave the tenant with no config row, no collection types, and no governance
    postures. Raising here propagates to the handler's ``except`` (retry → DLQ)
    and prevents a misleading ``TenantProvisioned`` metric for an incompletely
    seeded tenant (AC #5 fail-loud contract).
    """
    if not CONFIG_TABLE_NAME:
        raise RuntimeError(
            "CONFIG_TABLE_NAME is not configured — cannot seed tenant resources "
            f"for tenant {tenant_id}"
        )
    ctx = SeedContext(
        tenant_id=tenant_id,
        is_default=False,
        force=False,
        tables=_resolve_provider_tables(),
        delegation_writer=_write_delegation,
        actor=_SYSTEM_ACTOR,
    )
    seed_tenant(ctx)


def _resolve_provider_tables() -> dict[str, Any]:
    """Map provider table env vars this worker can reach to boto3 Tables."""
    env_to_name = {"CONFIG_TABLE_NAME": CONFIG_TABLE_NAME}
    tables: dict[str, Any] = {}
    needed: set[str] = set()
    for provider in iter_seed_providers():
        needed.update(provider.table_env_vars)
    for env_var in needed:
        name = env_to_name.get(env_var, "")
        if name:
            tables[env_var] = _resource().Table(name)
    return tables


# ---------------------------------------------------------------------------
# Lazy AWS adapters (kept out of import time so tests can patch/mock cleanly)
# ---------------------------------------------------------------------------

_dynamodb = None
_cognito = None


def _resource() -> Any:
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def _config_table() -> Any:
    return _resource().Table(CONFIG_TABLE_NAME)


def _permissions_table() -> Any:
    return _resource().Table(PERMISSIONS_TABLE_NAME)


def _users_table() -> Any:
    return _resource().Table(USERS_TABLE_NAME)


def _cognito_client() -> Any:
    global _cognito
    if _cognito is None:
        _cognito = boto3.client("cognito-idp")
    return _cognito
