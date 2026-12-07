"""CloudFormation Custom Resource handler for seeding the initial admin's tenant records.

Seeds the bootstrap platform administrator's ``ACTIVE_TENANT`` pointer and
``MEMBERSHIP#TENANT#{tenant}`` row (role ``admin``) into the Users DynamoDB
table, keyed by the user's Cognito **sub**.

Why a dedicated Lambda instead of AwsCustomResource SDK calls (OQ #2):
``AdminGetUser`` returns ``UserAttributes`` in NO guaranteed order, and the
previous ``AwsCustomResource`` seed read the sub via the flattened path
``UserAttributes.0.Value`` — in the deployed pool index 0 is the **email**, so
the seed wrote ``USER#{email}`` rows the pre-token-generation Lambda (which
reads ``USER#{sub}``) can never find. The initial user then carried no
``custom:tenant_id`` claim and was locked out of the default tenant. This
handler extracts the sub by attribute NAME, which cannot mis-key.

Behaviors:
- Runs on Create AND Update so already-deployed environments heal on the next
  deploy (the old AwsCustomResource seed was Create-only, so fixes to it never
  re-executed).
- Seed writes are conditional (``attribute_not_exists``) — a re-run is a no-op
  on already-seeded data. Existing rows are never mutated.
- Writes through the shared membership store, the one writer of membership
  and active-tenant rows.
- Grants the initial user ``platform-operators`` directly in the Permissions
  table (``PermissionsTableName``). The admin role covers the ``default``
  tenant; the platform plane is a separate, direct grant.
- Skips gracefully (no deploy failure) if the initial user does not exist in
  Cognito — mirrors the "skip if not configured" intent of the original seed.
- ``DefaultTenantId`` is immutable: an Update that changes it fails loudly.
  Reconciling would require mutating/deleting rows the admin may have
  legitimately changed at runtime (e.g. switching active tenant via the Me
  API), which this seed must never do — its writes are strictly additive.

Called by the CDK Provider framework — the Provider handles CloudFormation
response lifecycle.

"""

import logging

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def _get_user(cognito_client, user_pool_id: str, email: str) -> dict | None:
    """The ``AdminGetUser`` response, or None when the user does not exist."""
    try:
        return cognito_client.admin_get_user(
            UserPoolId=user_pool_id,
            Username=email,
        )
    except cognito_client.exceptions.UserNotFoundException:
        logger.warning("Initial user %s not found in pool %s — skipping seed", email, user_pool_id)
        return None


def _sub_of(response: dict) -> str | None:
    """The sub from an ``AdminGetUser`` response, by attribute NAME (never by index)."""
    for attr in response.get("UserAttributes", []):
        if attr.get("Name") == "sub":
            return attr.get("Value") or None
    return None


def _get_user_sub(cognito_client, user_pool_id: str, email: str) -> str | None:
    """Resolve the user's Cognito sub by attribute NAME (never by index).

    Returns None when the user does not exist (graceful-skip signal).
    """
    response = _get_user(cognito_client, user_pool_id, email)
    if response is None:
        return None
    sub = _sub_of(response)
    if not sub:
        logger.error("AdminGetUser response for %s carries no 'sub' attribute", email)
    return sub


def _grant_platform_operator(permissions_table, user_sub: str) -> None:
    """Make the initial user a platform operator (a direct grant in ``default``).

    The admin role gives them full authority in ``default``; operating the
    platform takes the separate ``platform-operators`` set, which no role or
    team carries. Idempotent.
    """
    from shared_utilities.system_permission_sets import grant_platform_operator

    grant_platform_operator(permissions_table, user_sub)


def _seed_tenant_records(table, user_sub: str, tenant_id: str, identity=None) -> None:
    """Make the initial user an active admin of ``tenant_id`` and point them at it.

    Through the shared membership store, the one writer of membership and
    active-tenant rows. Idempotent: an existing membership and an existing
    pointer are left as they are (conditional writes never rewrite them).

    ``identity`` is the user's ``AdminGetUser`` response. A new membership
    stores the complete users-list row built from it, so the user is listed at
    once (the list hides a row without an email). An existing row is not
    rewritten; the users list's read-repair covers it.
    """
    from shared_utilities.membership import MemberRole, MembershipStore
    from shared_utilities.membership_projection import new_membership_projection_from_cognito

    projection = new_membership_projection_from_cognito(identity) if identity else {}
    store = MembershipStore(table)
    if not store.ensure(
        user_sub,
        tenant_id,
        role=MemberRole.ADMIN,
        invited_by="system",
        projection=projection,
    ):
        logger.info("Membership already exists — idempotent no-op: %s / %s", user_sub, tenant_id)
    if not store.set_active_tenant_if_absent(user_sub, tenant_id):
        logger.info("Active tenant already set — idempotent no-op: %s", user_sub)


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by CDK Provider framework."""
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})
    table_name = props.get("TableName", "")
    user_pool_id = props.get("UserPoolId", "")
    email = props.get("InitialUserEmail", "")
    tenant_id = props.get("DefaultTenantId", "default")
    permissions_table_name = props.get("PermissionsTableName", "")

    physical_resource_id = f"seed-initial-user-tenant-{tenant_id}"

    logger.info(
        "Handling %s for initial user %s (tenant %s) on table %s",
        request_type,
        email,
        tenant_id,
        table_name,
    )

    if request_type == "Update":
        old_tenant_id = event.get("OldResourceProperties", {}).get("DefaultTenantId", tenant_id)
        if old_tenant_id != tenant_id:
            # Changing the tenant would strand the previously seeded
            # ACTIVE_TENANT pointer (conditional writes never mutate it) and
            # orphan the old membership rows. Reconciling risks
            # clobbering legitimate runtime changes, so refuse instead.
            raise ValueError(
                f"DefaultTenantId is immutable: cannot change {old_tenant_id!r} "
                f"to {tenant_id!r} — seeded records are never rewritten"
            )

    if request_type in ("Create", "Update"):
        if not (table_name and user_pool_id and email):
            logger.warning("Missing TableName/UserPoolId/InitialUserEmail — skipping seed")
            return {"PhysicalResourceId": physical_resource_id}

        cognito = boto3.client("cognito-idp")
        table = boto3.resource("dynamodb").Table(table_name)

        user = _get_user(cognito, user_pool_id, email)
        user_sub = _sub_of(user) if user else None
        if user and not user_sub:
            logger.error("AdminGetUser response for %s carries no 'sub' attribute", email)
        if user_sub:
            _seed_tenant_records(table, user_sub, tenant_id, identity=user)
            if permissions_table_name:
                _grant_platform_operator(
                    boto3.resource("dynamodb").Table(permissions_table_name), user_sub
                )
            logger.info("Initial-user tenant seed complete for sub %s", user_sub)

    elif request_type == "Delete":
        logger.info("Delete request — seeded tenant records are retained")

    return {"PhysicalResourceId": physical_resource_id}
