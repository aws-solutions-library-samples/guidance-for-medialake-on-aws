"""Builds the shared tenant-admin directory from this Lambda's environment.

Read-only access to the three tables that decide who holds ``*:*``: Users
(memberships), Permissions (sets and assignments) and Teams (team members).
Used by the last-admin rule.
"""

from __future__ import annotations

import os

import boto3

from shared_utilities.tenant_admins import TenantAdmins

_dynamodb = boto3.resource("dynamodb")


def tenant_admins_or_none() -> TenantAdmins | None:
    """The directory when all three tables are configured (always, when deployed)."""
    names = [
        os.environ.get(k, "")
        for k in ("USERS_TABLE_NAME", "PERMISSIONS_TABLE_NAME", "TEAMS_TABLE_NAME")
    ]
    if not all(names):
        return None
    users, permissions, teams = (_dynamodb.Table(n) for n in names)
    return TenantAdmins(users_table=users, permissions_table=permissions, teams_table=teams)
