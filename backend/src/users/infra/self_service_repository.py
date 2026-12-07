"""Data access for the signed-in user's own identity routes (``/me`` profile,
account and tenant membership), served by the Users Lambda.

Rows (users table):
    Profile:       PK=TENANT#{t}#USER#{u}  SK=PROFILE      display name
    Membership:    PK=USER#{u}             SK=MEMBERSHIP#TENANT#{t}   (MembershipStore)
    Active tenant: PK=USER#{u}             SK=ACTIVE_TENANT           (MembershipStore)

Tenant names and logos come from the tenants domain over the signed API
(``infra.tenant_display_client``), never from its table.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import boto3

from infra.tenant_display_client import get_tenant_display_client
from shared_utilities.dynamo_utils import strip_dynamo_keys
from shared_utilities.membership import MembershipStore, is_active
from shared_utilities.tenant_keys import user_pk

_EXTRA_KEYS: frozenset[str] = frozenset({"entity_type"})


class SelfServiceRepository:
    def __init__(self, table_name: str | None = None):
        self._table = boto3.resource("dynamodb").Table(
            table_name or os.environ.get("USERS_TABLE_NAME", "")
        )
        self._memberships = MembershipStore(self._table)

    # -- profile ------------------------------------------------------------

    def get_profile(self, tenant_id: str, user_id: str) -> dict[str, Any] | None:
        item = self._table.get_item(Key={"PK": user_pk(tenant_id, user_id), "SK": "PROFILE"}).get(
            "Item"
        )
        return strip_dynamo_keys(item, _EXTRA_KEYS) if item else None

    def update_display_name(self, tenant_id: str, user_id: str, display_name: str) -> dict:
        """Set the display name, creating the profile row if it does not exist."""
        now = datetime.now(UTC).isoformat()
        response = self._table.update_item(
            Key={"PK": user_pk(tenant_id, user_id), "SK": "PROFILE"},
            UpdateExpression="SET display_name = :dn, updated_at = :now, "
            "user_id = if_not_exists(user_id, :uid), "
            "tenant_id = if_not_exists(tenant_id, :tid), "
            "created_at = if_not_exists(created_at, :now), "
            "entity_type = :et",
            ExpressionAttributeValues={
                ":dn": display_name,
                ":now": now,
                ":uid": user_id,
                ":tid": tenant_id,
                ":et": "USER_PROFILE",
            },
            ReturnValues="ALL_NEW",
        )
        return strip_dynamo_keys(response.get("Attributes", {}), _EXTRA_KEYS)

    # -- memberships --------------------------------------------------------

    def get_user_memberships(self, user_id: str) -> list[dict[str, Any]]:
        """Every ACTIVE membership of the user. Read errors propagate."""
        return [m for m in self._memberships.list_for_user(user_id) if is_active(m)]

    def get_active_tenant(self, user_id: str) -> dict[str, Any] | None:
        tenant_id = self._memberships.get_active_tenant(user_id)
        return {"tenant_id": tenant_id} if tenant_id else None

    def set_active_tenant(self, user_id: str, tenant_id: str) -> None:
        """One transaction with an active-membership check. Raises
        MembershipNotFoundError / MembershipNotActiveError."""
        self._memberships.set_active_tenant(user_id, tenant_id)

    def get_membership(self, user_id: str, tenant_id: str) -> dict[str, Any] | None:
        """The user's ACTIVE membership in ``tenant_id``, or None."""
        item = self._memberships.get(user_id, tenant_id)
        return strip_dynamo_keys(item, _EXTRA_KEYS) if is_active(item) else None

    # -- tenant display -----------------------------------------------------

    def prime_tenant_displays(self, tenant_ids: list[str]) -> None:
        """Resolve several tenants' display records in one request (best effort)."""
        if tenant_ids:
            get_tenant_display_client().prime(tenant_ids)

    def get_tenant(self, tenant_id: str | None) -> dict[str, Any] | None:
        """A tenant's display info, or None when it cannot be read.

        Callers must have established that the user is a member of ``tenant_id``:
        the display route answers for any tenant id.
        """
        if not tenant_id:
            return None
        record = get_tenant_display_client().get_tenant_display(tenant_id)
        if not record:
            return None
        branding = record.get("branding") or {}
        return {
            "id": tenant_id,
            "name": record.get("name", tenant_id),
            "isDefault": record.get("isDefault", False),
            # False for a suspended or inactive tenant (the token gives it no claims).
            "available": record.get("available", True) is not False,
            "branding": {
                "logoUrl": branding.get("logoUrl"),
                "primaryColor": branding.get("primaryColor"),
                "appName": branding.get("appName"),
            },
        }
