"""Team-admin authority from the Teams row.

Team lookups go through the Teams service API (``infra.teams_client``), except
authorization decisions, which read the Teams rows directly. Team-admin
authority gates writes to team skills and team MCP servers, so it
is one point read of the ``ADMIN#{userId}`` row under ``TENANT#{tenantId}#TEAM#{teamId}``
through ``shared_utilities.access.is_team_admin``, the key shape.

Fail-closed: a DynamoDB fault, or no table configured, raises TeamsUnavailable
(503 with Retry-After); it never allows.
"""

from __future__ import annotations

import os
from typing import Any

from infra.teams_client import TeamsUnavailable

_TABLE_ENV = "TEAMS_TABLE_NAME"


class TeamRows:
    """The Teams table's rows, read for authorization decisions only."""

    def __init__(self, table_name: str | None = None) -> None:
        self._table_name = (table_name or os.environ.get(_TABLE_ENV, "")).strip()
        self._handle: Any = None

    def _table(self) -> Any:
        if not self._table_name:
            raise TeamsUnavailable("the teams table is not configured")
        if self._handle is None:
            from infra import dynamo

            self._handle = dynamo.table(self._table_name)
        return self._handle

    def is_team_admin(self, *, tenant_id: str, team_id: str, user_id: str) -> bool:
        """Whether *user_id* is an admin of *team_id* in *tenant_id*."""
        if not (tenant_id and team_id and user_id):
            return False
        from shared_utilities.access import is_team_admin

        table = self._table()

        def read(pk: str, sk: str) -> dict[str, Any] | None:
            try:
                resp = table.get_item(
                    Key={"PK": pk, "SK": sk},
                    ProjectionExpression="PK",
                    ConsistentRead=True,
                )
            except Exception as exc:  # noqa: BLE001 — any fault fails closed
                raise TeamsUnavailable("the team-admin read failed") from exc
            return resp.get("Item")

        return is_team_admin(tenant_id=tenant_id, team_id=team_id, user_id=user_id, read=read)
