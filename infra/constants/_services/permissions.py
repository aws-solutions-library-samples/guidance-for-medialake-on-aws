"""Permissions service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Permissions Service Constants
# =============================================================================


class PermissionsService:
    """Permissions Service constants — permission sets and change propagation."""

    # DynamoDB table name
    PERMISSIONS_TABLE = "permissions"

    # EventBridge event source (the change-propagation contract)
    EVENT_SOURCE = "media-lake.permissions"

    # Resolution-worker EventBridge → Lambda durable-delivery config (the
    # / AC #4). The worker's targets get retry + a dead-letter queue so a
    # dropped event does not silently strand a principal in a stale state until
    # its 1 h resolved-item TTL expires — turning best-effort delivery into
    # at-least-once (the delivery half of the bounded-window guarantee).
    RESOLVE_WORKER_DLQ = "permissions-resolve-worker-dlq"
    # Async-invocation retries EventBridge attempts before routing to the DLQ.
    RESOLVE_WORKER_RETRY_ATTEMPTS = 2

    # Tenant-provisioning worker — event-driven per-tenant seeding of
    # system permission sets + first tenant admin, triggered off the tenants
    # domain's ``TenantCreated`` event. Owned by the permissions/platform domain
    # (it holds the permissions-table IAM); it also writes the users table
    # (membership + active-tenant) and calls Cognito (admin_create_user) with
    # least-privilege IAM. New tenants get the non-default carve-out (``*:*``
    # only, never ``platform.*:*`` — AC #4).
    PROVISION_WORKER_FUNCTION = "permissions-provision-tenant-worker"
    PROVISION_WORKER_DLQ = "permissions-provision-tenant-worker-dlq"
    # Tenant erasure worker (TenantDeletionRequested -> queue -> worker -> TenantDataErased).
    TENANT_ERASURE_FUNCTION = "permissions-tenant-erasure"
    # Async-invocation retries EventBridge attempts before routing to the DLQ.
    PROVISION_WORKER_RETRY_ATTEMPTS = 2

    # EventBridge source/detail-type of the tenants domain's create event that
    # the provisioning worker subscribes to (the cross-domain contract). The
    # canonical home is ``constants.Tenants``; these aliases are kept for callers.
    TENANTS_EVENT_SOURCE = "media-lake.tenants"
    TENANT_CREATED_DETAIL_TYPE = "TenantCreated"
