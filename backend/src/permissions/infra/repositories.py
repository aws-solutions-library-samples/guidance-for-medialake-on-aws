"""Permissions Service repository — DynamoDB operations for permission sets,
team assignments, and resolved permissions.

Key patterns:
    Permission Set:       PK=TENANT#{t}#PS#{id}          SK=METADATA
    Team→PS Assignment:   PK=TENANT#{t}#TEAM#{name}      SK=PS_ASSIGNMENT#{psId}
    Resolved Permissions: PK=TENANT#{t}#TEAM#{name}      SK=RESOLVED_PERMISSIONS

GSI1 (list PS per tenant):
    GSI1PK=TENANT#{t}#PERMISSION_SETS   GSI1SK=PS#{id}

GSI2 (teams per PS):
    GSI2PK=TENANT#{t}#PS#{psId}         GSI2SK=TEAM#{name}

All business-attribute keys are stored as snake_case per the snake_case backend
refactor spec.
Structural keys (PK, SK, GSI{1..5}{PK,SK}) remain UPPERCASE.
"""

import base64
import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from domain.models import PermissionSet, PermissionSetStatus

from shared_utilities.dynamo_utils import strip_dynamo_keys

logger = Logger(child=True)

_BATCH_GET_MAX = 100

# Domain-specific DynamoDB keys to strip from raw items before hydration.
# ``type`` is a snake_case entity-type discriminator written by this
# repository; the standard ``_DYNAMO_INTERNAL_KEYS`` set only covers the
# legacy camelCase ``entityType`` and the structural keys (PK, SK, GSI*).
_PERMISSIONS_EXTRA_KEYS: frozenset[str] = frozenset({"type"})

# Module-level singleton — initialized once per cold start, reused across
# all warm invocations.  Avoids re-creating the boto3 DynamoDB resource
# (and its underlying HTTP session) on every request.
_dynamodb = boto3.resource("dynamodb")


class PermissionsRepository:
    """DynamoDB repository for the Permissions Service."""

    def __init__(self, table_name: str | None = None) -> None:
        self._table_name = table_name or os.environ.get("PERMISSIONS_TABLE_NAME", "")
        self._dynamodb = _dynamodb
        self._table = _dynamodb.Table(self._table_name)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _ps_pk(tenant_id: str, ps_id: str) -> str:
        return f"TENANT#{tenant_id}#PS#{ps_id}"

    @staticmethod
    def _team_pk(tenant_id: str, team_name: str) -> str:
        return f"TENANT#{tenant_id}#TEAM#{team_name}"

    @staticmethod
    def _principal_pk(tenant_id: str, principal_type: str, principal_id: str) -> str:
        """Partition key for a principal's assignments / resolved permissions.

        Subject-type-agnostic. ``principal_type`` is the
        UPPERCASE token (``TEAM``/``USER``) and ``principal_id`` is the team name
        or the user's Cognito ``sub``. This reproduces the historical TEAM bytes
        exactly (``TENANT#{t}#TEAM#{name}``) so existing team data/behaviour is
        untouched, and yields ``TENANT#{t}#USER#{userId}`` for the new USER
        binding.
        """
        return f"TENANT#{tenant_id}#{principal_type}#{principal_id}"

    def _ps_to_item(self, ps: PermissionSet) -> dict[str, Any]:
        """Serialize a PermissionSet to a DynamoDB item (snake_case keys)."""
        item: dict[str, Any] = {
            "PK": self._ps_pk(ps.tenant_id, ps.permission_set_id),
            "SK": "METADATA",
            "GSI1PK": f"TENANT#{ps.tenant_id}#PERMISSION_SETS",
            "GSI1SK": f"PS#{ps.permission_set_id}",
            "type": "PERMISSION_SET",
            "permission_set_id": ps.permission_set_id,
            "tenant_id": ps.tenant_id,
            "name": ps.name,
            "description": ps.description,
            "permissions": ps.permissions,
            "status": ps.status.value,
            "version": ps.version,
            "created_by": ps.created_by,
            "updated_by": ps.updated_by,
            "created_at": ps.created_at,
            "updated_at": ps.updated_at,
        }
        # Pipeline grants — only emitted when present so legacy
        # items stay byte-identical; hydration defaults to [] via the model.
        if ps.pipeline_grants:
            item["pipeline_grants"] = [g.model_dump() for g in ps.pipeline_grants]
        # Metadata grants — only emitted when present, mirroring
        # pipeline_grants so legacy items stay byte-identical; hydration defaults
        # to [] via the model.
        if ps.metadata_grants:
            item["metadata_grants"] = [g.model_dump() for g in ps.metadata_grants]
        if ps.archived_at is not None:
            item["archived_at"] = ps.archived_at
        if ps.scheduled_purge_at is not None:
            item["scheduled_purge_at"] = ps.scheduled_purge_at
        return item

    def _item_to_ps(self, item: dict[str, Any]) -> PermissionSet:
        """Deserialize a DynamoDB item to a PermissionSet via ``model_validate``.

        Relies on ``InternalModel.extra="ignore"`` to drop ``PK``/``SK``/GSI
        attributes; strips the ``type`` discriminator explicitly for hygiene.
        """
        cleaned = strip_dynamo_keys(item, extra_keys=_PERMISSIONS_EXTRA_KEYS)
        return PermissionSet.model_validate(cleaned)

    @staticmethod
    def _encode_cursor(last_key: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(last_key).encode()).decode()

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())

    # ------------------------------------------------------------------
    # Permission Set CRUD
    # ------------------------------------------------------------------

    def create_permission_set(self, ps: PermissionSet) -> None:
        """PutItem with condition that PK does not exist (prevent duplicates)."""
        item = self._ps_to_item(ps)
        self._table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK)",
        )

    def get_permission_set(self, tenant_id: str, ps_id: str) -> PermissionSet | None:
        """GetItem by PK/SK."""
        response = self._table.get_item(
            Key={
                "PK": self._ps_pk(tenant_id, ps_id),
                "SK": "METADATA",
            },
        )
        item = response.get("Item")
        if not item:
            return None
        return self._item_to_ps(item)

    def list_permission_sets(
        self,
        tenant_id: str,
        *,
        include_archived: bool = False,
        cursor: str | None = None,
        page_size: int = 20,
    ) -> tuple[list[PermissionSet], str | None]:
        """GSI1 query for all permission sets within a tenant.

        Filters out archived sets unless *include_archived* is True.
        Uses opaque cursor-based pagination (base64-encoded LastEvaluatedKey).
        """
        query_params: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(f"TENANT#{tenant_id}#PERMISSION_SETS"),
            "Limit": page_size,
        }

        if not include_archived:
            query_params["FilterExpression"] = Attr("status").eq("active")

        if cursor:
            try:
                query_params["ExclusiveStartKey"] = self._decode_cursor(cursor)
            except Exception:
                logger.warning("Invalid pagination cursor, ignoring")

        response = self._table.query(**query_params)
        items = response.get("Items", [])
        permission_sets = [self._item_to_ps(item) for item in items]

        next_cursor: str | None = None
        if response.get("LastEvaluatedKey"):
            next_cursor = self._encode_cursor(response["LastEvaluatedKey"])

        return permission_sets, next_cursor

    def update_permission_set(self, ps: PermissionSet) -> None:
        """UpdateItem with version increment and optimistic concurrency check.

        The caller must pass the PermissionSet with the *current* version.
        The update increments the version by 1 and fails if the stored
        version does not match (ConditionalCheckFailedException).

        On success, ``ps.version`` is advanced in-memory to the value that was
        persisted, so the returned object is the single source of truth for the
        new version/ETag — callers must NOT re-add ``+1`` (the response ``version``/``ETag`` must equal the stored version).
        """
        new_version = ps.version + 1
        self._table.update_item(
            Key={
                "PK": self._ps_pk(ps.tenant_id, ps.permission_set_id),
                "SK": "METADATA",
            },
            UpdateExpression=(
                "SET #name = :name, "
                "#description = :desc, "
                "#permissions = :perms, "
                "pipeline_grants = :pipeline_grants, "
                "metadata_grants = :metadata_grants, "
                "#status = :status, "
                "#version = :new_ver, "
                "updated_by = :updated_by, "
                "updated_at = :updated_at"
            ),
            # ``description``, ``permissions``, and ``version`` are DynamoDB
            # reserved keywords — like ``name``/``status`` they MUST be aliased
            # via ExpressionAttributeNames or the UpdateItem raises
            # ValidationException ("Attribute name is a reserved keyword").
            # (Surfaced by the real-chain propagation E2E — the update
            # write is on the critical path for restore and fan-out.)
            ExpressionAttributeNames={
                "#name": "name",
                "#description": "description",
                "#permissions": "permissions",
                "#status": "status",
                "#version": "version",
            },
            ExpressionAttributeValues={
                ":name": ps.name,
                ":desc": ps.description,
                ":perms": ps.permissions,
                ":pipeline_grants": [g.model_dump() for g in ps.pipeline_grants],
                ":metadata_grants": [g.model_dump() for g in ps.metadata_grants],
                ":status": ps.status.value,
                ":new_ver": new_version,
                ":updated_by": ps.updated_by,
                ":updated_at": ps.updated_at,
                ":cur_ver": ps.version,
            },
            ConditionExpression="attribute_exists(PK) AND #version = :cur_ver",
        )
        # The conditional write succeeded — reflect the persisted version on the
        # in-memory object so the service/route return the stored value.
        ps.version = new_version

    def archive_permission_set(
        self,
        tenant_id: str,
        ps_id: str,
        archived_at: str,
        scheduled_purge_at: str,
        updated_by: str,
        updated_at: str,
    ) -> None:
        """Soft-delete: set status to archived with timestamps.

        Records ``updated_by``/``updated_at`` — a soft-delete is a mutation, so
        AC #3 (every mutation records ``updated_by``) applies here too.
        """
        self._table.update_item(
            Key={
                "PK": self._ps_pk(tenant_id, ps_id),
                "SK": "METADATA",
            },
            UpdateExpression=(
                "SET #status = :archived, "
                "archived_at = :archived_at, "
                "scheduled_purge_at = :purge_at, "
                "updated_by = :updated_by, "
                "updated_at = :updated_at, "
                "#version = #version + :one"
            ),
            # ``status`` and ``version`` are DynamoDB reserved keywords (must be
            # aliased or UpdateItem raises ValidationException against real
            # DynamoDB — moto happens not to enforce ``version``).
            ExpressionAttributeNames={"#status": "status", "#version": "version"},
            ExpressionAttributeValues={
                ":archived": PermissionSetStatus.ARCHIVED.value,
                ":archived_at": archived_at,
                ":purge_at": scheduled_purge_at,
                ":updated_by": updated_by,
                ":updated_at": updated_at,
                ":one": 1,
            },
            ConditionExpression="attribute_exists(PK)",
        )

    def restore_permission_set(
        self,
        tenant_id: str,
        ps_id: str,
        updated_by: str,
        updated_at: str,
    ) -> None:
        """Restore an archived permission set to active status.

        Records ``updated_by``/``updated_at`` — restore is a mutation (AC #3).
        """
        self._table.update_item(
            Key={
                "PK": self._ps_pk(tenant_id, ps_id),
                "SK": "METADATA",
            },
            UpdateExpression=(
                "SET #status = :active, "
                "updated_by = :updated_by, "
                "updated_at = :updated_at, "
                "#version = #version + :one "
                "REMOVE archived_at, scheduled_purge_at"
            ),
            # ``status`` and ``version`` are DynamoDB reserved keywords (see
            # ``archive_permission_set``) — alias both.
            ExpressionAttributeNames={"#status": "status", "#version": "version"},
            ExpressionAttributeValues={
                ":active": PermissionSetStatus.ACTIVE.value,
                ":updated_by": updated_by,
                ":updated_at": updated_at,
                ":one": 1,
            },
            ConditionExpression="attribute_exists(PK)",
        )

    def get_permission_set_by_name(
        self, tenant_id: str, name: str, *, exclude_id: str | None = None
    ) -> PermissionSet | None:
        """Find a permission set by name for the duplicate-name check.

        Reads every page (``Limit`` and the 1 MB page apply before the name
        filter) and prefers an ACTIVE match: the caller's question is "may this
        name be taken?", and returning an archived duplicate first used to answer
        "yes" while an active one existed. ``exclude_id`` lets a rename ignore the
        set being renamed.
        """
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(f"TENANT#{tenant_id}#PERMISSION_SETS"),
            "FilterExpression": Attr("name").eq(name),
        }
        matches: list[PermissionSet] = []
        while True:
            response = self._table.query(**kwargs)
            for item in response.get("Items", []):
                if exclude_id and item.get("permission_set_id") == exclude_id:
                    continue
                matches.append(self._item_to_ps(item))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        if not matches:
            return None
        active = [m for m in matches if m.status == PermissionSetStatus.ACTIVE]
        return active[0] if active else matches[0]

    # ------------------------------------------------------------------
    # Principal ↔ Permission Set Assignments (subject-type-agnostic)
    #
    # AC #3: assignment is keyed on ``(principal_type, principal_id)``
    # so USER (implemented now) and TEAM (preserved) — and any future subject —
    # flow through ONE code path. The historical TEAM key bytes are reproduced
    # exactly; the team-specific methods below are thin wrappers so existing
    # callers keep working unchanged.
    # ------------------------------------------------------------------

    def assign_principal_permission_set(
        self,
        tenant_id: str,
        principal_type: str,
        principal_id: str,
        ps_id: str,
        assigned_by: str,
        assigned_at: str,
    ) -> None:
        """Create a principal → permission set assignment record.

        PK     = TENANT#{t}#{PRINCIPAL_TYPE}#{principal_id}
        SK     = PS_ASSIGNMENT#{psId}
        GSI2PK = TENANT#{t}#PS#{psId}
        GSI2SK = {PRINCIPAL_TYPE}#{principal_id}

        For ``principal_type == "TEAM"`` this is byte-identical to the legacy
        team-assignment item (``type`` stays ``TEAM_PS_ASSIGNMENT`` and the
        ``team_name`` attribute is preserved) so existing team data and the GSI2
        reverse query are untouched. The ``principal_type`` / ``principal_id``
        attributes are added on every item so the reverse query can distinguish
        subjects. Business attributes are snake_case; structural keys UPPERCASE.
        """
        item: dict[str, Any] = {
            "PK": self._principal_pk(tenant_id, principal_type, principal_id),
            "SK": f"PS_ASSIGNMENT#{ps_id}",
            "GSI2PK": f"TENANT#{tenant_id}#PS#{ps_id}",
            "GSI2SK": f"{principal_type}#{principal_id}",
            "type": f"{principal_type}_PS_ASSIGNMENT",
            "tenant_id": tenant_id,
            "principal_type": principal_type,
            "principal_id": principal_id,
            "permission_set_id": ps_id,
            "assigned_by": assigned_by,
            "assigned_at": assigned_at,
        }
        # Preserve the legacy ``team_name`` attribute for TEAM assignments so any
        # reader that projects it (and the team-assignment property tests) keep
        # seeing byte-identical items.
        if principal_type == "TEAM":
            item["team_name"] = principal_id
        self._table.put_item(Item=item)

    def unassign_principal_permission_set(
        self,
        tenant_id: str,
        principal_type: str,
        principal_id: str,
        ps_id: str,
    ) -> None:
        """Delete a principal → permission set assignment record."""
        self._table.delete_item(
            Key={
                "PK": self._principal_pk(tenant_id, principal_type, principal_id),
                "SK": f"PS_ASSIGNMENT#{ps_id}",
            },
        )

    def query_principals_for_permission_set(
        self, tenant_id: str, ps_id: str, principal_type: str
    ) -> list[str]:
        """GSI2 query for all principals of a given type assigned a permission set.

        Filters the reverse (GSI2) index rows to the requested ``principal_type``
        via the ``{TYPE}#`` prefix on ``GSI2SK`` and returns the bare principal
        ids (team names / user subs).
        """
        prefix = f"{principal_type}#"
        principals: list[str] = []
        params: dict[str, Any] = {
            "IndexName": "GSI2",
            "KeyConditionExpression": Key("GSI2PK").eq(f"TENANT#{tenant_id}#PS#{ps_id}"),
        }
        while True:
            response = self._table.query(**params)
            for item in response.get("Items", []):
                gsi2sk: str = item.get("GSI2SK", "")
                if gsi2sk.startswith(prefix):
                    principals.append(gsi2sk[len(prefix) :])
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            params["ExclusiveStartKey"] = last_key
        return principals

    def query_principal_assignments(
        self, tenant_id: str, principal_type: str, principal_id: str
    ) -> list[str]:
        """Query all PS IDs assigned to a principal.

        PK = TENANT#{t}#{TYPE}#{id}, SK begins_with PS_ASSIGNMENT#
        """
        ps_ids: list[str] = []
        params: dict[str, Any] = {
            "KeyConditionExpression": (
                Key("PK").eq(self._principal_pk(tenant_id, principal_type, principal_id))
                & Key("SK").begins_with("PS_ASSIGNMENT#")
            ),
        }
        while True:
            response = self._table.query(**params)
            for item in response.get("Items", []):
                sk: str = item.get("SK", "")
                prefix = "PS_ASSIGNMENT#"
                if sk.startswith(prefix):
                    ps_ids.append(sk[len(prefix) :])
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            params["ExclusiveStartKey"] = last_key
        return ps_ids

    # -- Team-specific wrappers (unchanged public contract) --------------

    def assign_team_permission_set(
        self,
        tenant_id: str,
        team_name: str,
        ps_id: str,
        assigned_by: str,
        assigned_at: str,
    ) -> None:
        """Create a team → permission set assignment record.

        Thin wrapper over :meth:`assign_principal_permission_set` with
        ``principal_type="TEAM"`` — produces the byte-identical legacy TEAM item
        (PK ``TENANT#{t}#TEAM#{name}``, SK ``PS_ASSIGNMENT#{psId}``, GSI2SK
        ``TEAM#{name}``, ``type="TEAM_PS_ASSIGNMENT"``, ``team_name`` attribute).
        """
        self.assign_principal_permission_set(
            tenant_id, "TEAM", team_name, ps_id, assigned_by, assigned_at
        )

    def unassign_team_permission_set(
        self,
        tenant_id: str,
        team_name: str,
        ps_id: str,
    ) -> None:
        """Delete a team → permission set assignment record."""
        self.unassign_principal_permission_set(tenant_id, "TEAM", team_name, ps_id)

    def query_teams_for_permission_set(self, tenant_id: str, ps_id: str) -> list[str]:
        """GSI2 query to find all teams assigned a given permission set."""
        return self.query_principals_for_permission_set(tenant_id, ps_id, "TEAM")

    def query_team_assignments(self, tenant_id: str, team_name: str) -> list[str]:
        """Query all PS IDs assigned to a team.

        PK = TENANT#{t}#TEAM#{name}, SK begins_with PS_ASSIGNMENT#
        """
        return self.query_principal_assignments(tenant_id, "TEAM", team_name)

    # ------------------------------------------------------------------
    # Batch operations
    # ------------------------------------------------------------------

    def batch_get_permission_sets(self, tenant_id: str, ps_ids: list[str]) -> list[PermissionSet]:
        """BatchGetItem for multiple permission set records."""
        if not ps_ids:
            return []

        results: list[PermissionSet] = []
        # DynamoDB BatchGetItem supports max 100 keys per call
        for i in range(0, len(ps_ids), _BATCH_GET_MAX):
            chunk = ps_ids[i : i + _BATCH_GET_MAX]
            keys = [{"PK": self._ps_pk(tenant_id, ps_id), "SK": "METADATA"} for ps_id in chunk]
            response = self._dynamodb.batch_get_item(
                RequestItems={self._table_name: {"Keys": keys}}
            )
            for item in response.get("Responses", {}).get(self._table_name, []):
                results.append(self._item_to_ps(item))

            # Handle unprocessed keys with retry
            unprocessed = response.get("UnprocessedKeys", {})
            while unprocessed.get(self._table_name):
                response = self._dynamodb.batch_get_item(RequestItems=unprocessed)
                for item in response.get("Responses", {}).get(self._table_name, []):
                    results.append(self._item_to_ps(item))
                unprocessed = response.get("UnprocessedKeys", {})

        return results

    # ------------------------------------------------------------------
    # Resolved Permissions
    # ------------------------------------------------------------------

    def put_principal_resolved_permissions(
        self,
        tenant_id: str,
        principal_type: str,
        principal_id: str,
        permissions: list[str],
        source_ps_ids: list[str],
        ttl: int | None = None,
    ) -> None:
        """Write a principal's RESOLVED_PERMISSIONS record (durable projection).

        PK = TENANT#{t}#{TYPE}#{id}, SK = RESOLVED_PERMISSIONS. For TEAM this is
        byte-identical to the legacy team resolved item (``team_name`` attribute
        preserved) so ``pre_token_gen``'s existing team read is unaffected; for
        USER it materializes ``TENANT#{t}#USER#{userId}`` — the item the token
        path unions in for direct user assignments.

        ``ttl`` is None by default and the attribute is OMITTED: the resolved
        item is a durable projection recomputed event-driven on permission-set /
        assignment / team changes, NOT a cache. The pre-token Lambda has no
        recompute fallback, so an expiring item silently strips
        ``custom:permissions`` from every subsequent token — the principal is
        locked out until the next unrelated permission event. (The bootstrap /
        tenant-provision seed writes the same item shape TTL-less for exactly
        this reason.) The parameter is retained for tests/tooling that need an
        explicit expiry on synthetic rows.
        """
        from datetime import UTC, datetime

        item: dict[str, Any] = {
            "PK": self._principal_pk(tenant_id, principal_type, principal_id),
            "SK": "RESOLVED_PERMISSIONS",
            "type": "RESOLVED_PERMISSIONS",
            "tenant_id": tenant_id,
            "principal_type": principal_type,
            "principal_id": principal_id,
            "permissions": permissions,
            "source_permission_sets": source_ps_ids,
            "resolved_at": datetime.now(UTC).isoformat(),
        }
        if ttl is not None:
            item["ttl"] = ttl
        if principal_type == "TEAM":
            item["team_name"] = principal_id
        self._table.put_item(Item=item)

    def get_principal_resolved_permissions(
        self, tenant_id: str, principal_type: str, principal_id: str
    ) -> list[str] | None:
        """GetItem for a principal's RESOLVED_PERMISSIONS. Returns list or None."""
        response = self._table.get_item(
            Key={
                "PK": self._principal_pk(tenant_id, principal_type, principal_id),
                "SK": "RESOLVED_PERMISSIONS",
            },
        )
        item = response.get("Item")
        if not item:
            return None
        return item.get("permissions", [])

    # -- Team-specific wrappers (unchanged public contract) --------------

    def put_resolved_permissions(
        self,
        tenant_id: str,
        team_name: str,
        permissions: list[str],
        source_ps_ids: list[str],
        ttl: int | None = None,
    ) -> None:
        """Write a team RESOLVED_PERMISSIONS record (durable; see principal put)."""
        self.put_principal_resolved_permissions(
            tenant_id, "TEAM", team_name, permissions, source_ps_ids, ttl
        )

    def get_resolved_permissions(self, tenant_id: str, team_name: str) -> list[str] | None:
        """GetItem for RESOLVED_PERMISSIONS. Returns permissions list or None."""
        return self.get_principal_resolved_permissions(tenant_id, "TEAM", team_name)

    def batch_get_resolved_permissions(
        self, tenant_id: str, team_names: list[str]
    ) -> dict[str, list[str]]:
        """BatchGetItem for multiple teams' RESOLVED_PERMISSIONS.

        Returns a dict mapping team_name → permissions list.
        Teams with no record are omitted from the result.
        """
        if not team_names:
            return {}

        result: dict[str, list[str]] = {}
        for i in range(0, len(team_names), _BATCH_GET_MAX):
            chunk = team_names[i : i + _BATCH_GET_MAX]
            keys = [
                {
                    "PK": self._team_pk(tenant_id, name),
                    "SK": "RESOLVED_PERMISSIONS",
                }
                for name in chunk
            ]
            response = self._dynamodb.batch_get_item(
                RequestItems={self._table_name: {"Keys": keys}}
            )
            for item in response.get("Responses", {}).get(self._table_name, []):
                team = item.get("team_name", "")
                result[team] = item.get("permissions", [])

            # Handle unprocessed keys with retry
            unprocessed = response.get("UnprocessedKeys", {})
            while unprocessed.get(self._table_name):
                response = self._dynamodb.batch_get_item(RequestItems=unprocessed)
                for item in response.get("Responses", {}).get(self._table_name, []):
                    team = item.get("team_name", "")
                    result[team] = item.get("permissions", [])
                unprocessed = response.get("UnprocessedKeys", {})

        return result
