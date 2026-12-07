"""Tenant membership lookup for Teams: who may be added to a tenant's teams.

Reads the membership store (owned by Tenants) read-only. Any membership status
counts: suspended members keep their teams, which grant nothing while the
membership is not active, because pre-token issues no tenant claims for it.
"""

from __future__ import annotations

import os
from typing import Any

import boto3

from shared_utilities.membership import MembershipStore

_dynamodb = boto3.resource("dynamodb")


class TenantMembers:
    """``is_member(user_id, tenant_id)`` over the Users table's membership rows."""

    def __init__(self, table_name: str | None = None, table: Any = None) -> None:
        self._table = (
            table
            if table is not None
            else _dynamodb.Table(table_name or os.environ["USERS_TABLE_NAME"])
        )
        self._store = MembershipStore(self._table)

    def is_member(self, user_id: str, tenant_id: str) -> bool:
        return self._store.get(user_id, tenant_id) is not None


def tenant_members_or_none() -> TenantMembers | None:
    """The lookup when the Users table is configured (always, when deployed)."""
    name = os.environ.get("USERS_TABLE_NAME", "")
    return TenantMembers(name) if name else None
