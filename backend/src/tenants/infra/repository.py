"""Tenants Service repository — tenant and member DynamoDB operations.

TenantRepository operates on the Tenants/Config table.
MemberRepository operates on the Users table (membership is user-centric).

All business-attribute keys are stored as snake_case.
Structural keys (PK, SK, GSI{1..5}{PK,SK}) remain UPPERCASE.
"""

import base64
import json
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger

from shared_utilities.dynamo_utils import strip_dynamo_keys
from shared_utilities.membership import (
    MembershipNotFoundError,
    MembershipStatus,
    MembershipStore,
)

from domain.models import Tenant, TenantMember

logger = Logger(child=True)

# Domain-specific DynamoDB keys to strip from raw items before hydration.
# ``entity_type`` is the snake_case STD discriminator column written by this
# repository; the standard ``_DYNAMO_INTERNAL_KEYS`` set only covers the legacy
# camelCase ``entityType`` and the structural keys (PK, SK, GSI*PK/SK).
_TENANTS_EXTRA_KEYS: frozenset[str] = frozenset({"entity_type"})


class TenantRepository:
    """Repository for tenant CRUD operations in DynamoDB.

    Key patterns:
        PK: TENANT#{tenantId}    SK: CONFIG
    """

    def __init__(self, table_name: str) -> None:
        self._table_name = table_name
        if table_name:
            self._dynamodb = boto3.resource("dynamodb")
            self._table = self._dynamodb.Table(table_name)
        else:
            self._dynamodb = None
            self._table = None

    def get_tenant(self, tenant_id: str) -> Tenant | None:
        """Get tenant configuration."""
        if not self._table:
            return None
        try:
            response = self._table.get_item(Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"})
            item = response.get("Item")
            if not item:
                return None
            cleaned = strip_dynamo_keys(item)
            return Tenant.model_validate(cleaned)
        except Exception as e:
            logger.error("Failed to get tenant", extra={"tenant_id": tenant_id, "error": str(e)})
            return None

    def create_tenant(self, tenant_data: dict[str, Any]) -> Tenant:
        """Create a new tenant record.

        Forces is_default=False for manually created tenants.
        Only initialize_defaults() can create the default tenant.

        Accepts either snake_case keys (``tenant_id``, ``settings``) or
        camelCase keys (``tenantId``) in ``tenant_data``
        and normalizes them to snake_case for DynamoDB storage. This keeps the
        route handlers' ``CreateTenantRequest.model_dump()`` (which produces
        camelCase via ``BaseRequest``'s alias generator) compatible with the
        snake_case storage layer.
        """
        now = datetime.now(UTC).isoformat()
        tenant_id = tenant_data.get("tenant_id") or tenant_data["tenantId"]

        normalized = _normalize_tenant_input(tenant_data)

        item = {
            **normalized,
            "PK": f"TENANT#{tenant_id}",
            "SK": "CONFIG",
            "entity_type": "TENANT",
            "tenant_id": tenant_id,
            # Activated by ``workers/activate_tenant`` once every content index
            # is reconciled; until then writes for the tenant are parked.
            "status": "provisioning",
            "created_at": now,
            "updated_at": now,
        }

        # Force is_default=False unless this is the default tenant init
        if tenant_id != "default":
            item["is_default"] = False

        self._table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK)",
        )
        cleaned = strip_dynamo_keys(item)
        return Tenant.model_validate(cleaned)

    def list_tenants(self, status_filter: str | None = None) -> list[Tenant]:
        """List all tenants, optionally filtered by status."""
        if not self._table:
            return []
        try:
            # ``entity_type`` is a reserved-word-ish common column name — avoid the
            # small collision risk by always using ExpressionAttributeNames.
            filter_expr = "#entity_type = :et"
            expr_attr_names: dict[str, str] = {"#entity_type": "entity_type"}
            expr_values: dict[str, Any] = {":et": "TENANT"}

            if status_filter in ("active", "inactive", "suspended", "deleted"):
                filter_expr += " AND #status = :status"
                expr_attr_names["#status"] = "status"
                expr_values[":status"] = status_filter

            # Follow LastEvaluatedKey: a Scan page is capped at 1 MB and the
            # filter is applied after the page is read, so a single page silently
            # dropped every tenant past it from the admin list.
            kwargs: dict[str, Any] = {
                "FilterExpression": filter_expr,
                "ExpressionAttributeNames": expr_attr_names,
                "ExpressionAttributeValues": expr_values,
            }
            items: list[dict[str, Any]] = []
            while True:
                response = self._table.scan(**kwargs)
                items.extend(response.get("Items", []))
                last_key = response.get("LastEvaluatedKey")
                if not last_key:
                    break
                kwargs["ExclusiveStartKey"] = last_key
            return [Tenant.model_validate(strip_dynamo_keys(item)) for item in items]
        except Exception:
            # A read failure must not read as "no tenants": callers would
            # treat the empty list as the truth and, e.g., skip every tenant in a
            # fan-out. Log and propagate.
            logger.exception("Failed to list tenants")
            raise

    def update_tenant_name(self, tenant_id: str, name: str) -> Tenant | None:
        """Update a tenant's name."""
        now = datetime.now(UTC).isoformat()
        try:
            response = self._table.update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                UpdateExpression="SET #name = :name, updated_at = :now",
                ExpressionAttributeNames={"#name": "name"},
                ExpressionAttributeValues={":name": name, ":now": now},
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
            cleaned = strip_dynamo_keys(response["Attributes"])
            return Tenant.model_validate(cleaned)
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None

    def update_tenant_limits(self, tenant_id: str, limits_update: dict[str, Any]) -> Tenant | None:
        """Update tenant limits with partial merge.

        Accepts snake_case or camelCase keys in ``limits_update`` and normalizes
        to snake_case before writing nested dotted-path updates to DynamoDB.
        """
        now = datetime.now(UTC).isoformat()

        set_parts = ["updated_at = :now"]
        expr_values: dict[str, Any] = {":now": now}

        for key, value in _camel_to_snake_keys(limits_update).items():
            set_parts.append(f"limits.{key} = :lim_{key}")
            expr_values[f":lim_{key}"] = value

        try:
            response = self._table.update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                UpdateExpression=f"SET {', '.join(set_parts)}",
                ExpressionAttributeValues=expr_values,
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
            cleaned = strip_dynamo_keys(response["Attributes"])
            return Tenant.model_validate(cleaned)
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None

    def update_tenant_settings(
        self, tenant_id: str, settings_update: dict[str, Any]
    ) -> Tenant | None:
        """Update tenant settings with partial merge.

        Accepts snake_case or camelCase keys and normalizes to snake_case.
        Writes into the ``settings`` map attribute, which a row written before the rename
        (holding ``feature_flags``) does not have: the map is created if absent.
        """
        now = datetime.now(UTC).isoformat()

        set_parts = ["updated_at = :now"]
        expr_values: dict[str, Any] = {":now": now}
        expr_names: dict[str, str] = {"#settings": "settings"}

        for key, value in _camel_to_snake_keys(settings_update).items():
            set_parts.append(f"#settings.{key} = :ff_{key}")
            expr_values[f":ff_{key}"] = value

        # A nested SET fails when the parent map is missing, and a path may not appear twice
        # in one expression, so the map is created first. A row written before the rename
        # holds ``feature_flags`` and no ``settings``.
        try:
            self._table.update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                UpdateExpression="SET #settings = if_not_exists(#settings, :empty)",
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues={":empty": {}},
                ConditionExpression="attribute_exists(PK)",
            )
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None

        try:
            response = self._table.update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                UpdateExpression=f"SET {', '.join(set_parts)}",
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
            cleaned = strip_dynamo_keys(response["Attributes"])
            return Tenant.model_validate(cleaned)
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None

    def update_tenant_branding(
        self, tenant_id: str, branding_update: dict[str, Any]
    ) -> Tenant | None:
        """Update tenant branding with partial merge.

        Accepts snake_case or camelCase keys and normalizes to snake_case.
        """
        now = datetime.now(UTC).isoformat()

        set_parts = ["updated_at = :now"]
        expr_values: dict[str, Any] = {":now": now}

        for key, value in _camel_to_snake_keys(branding_update).items():
            set_parts.append(f"branding.{key} = :br_{key}")
            expr_values[f":br_{key}"] = value

        try:
            response = self._table.update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                UpdateExpression=f"SET {', '.join(set_parts)}",
                ExpressionAttributeValues=expr_values,
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
            cleaned = strip_dynamo_keys(response["Attributes"])
            return Tenant.model_validate(cleaned)
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None

    def set_tenant_status(self, tenant_id: str, status: str) -> Tenant | None:
        """Set the tenant lifecycle status (active / inactive / suspended / deleted)."""
        now = datetime.now(UTC).isoformat()
        try:
            response = self._table.update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                UpdateExpression="SET #status = :status, updated_at = :now",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":status": status, ":now": now},
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
            cleaned = strip_dynamo_keys(response["Attributes"])
            return Tenant.model_validate(cleaned)
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None

    def record_provisioning_step(self, tenant_id: str, step: str) -> Tenant | None:
        """Add ``step`` to the tenant's ``provisioning_done`` set; idempotent.

        ``None`` when the tenant does not exist. The set is a DynamoDB string set, so
        two concurrent acknowledgements both land and a repeat is a no-op.
        """
        try:
            response = self._table.update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                UpdateExpression="ADD provisioning_done :step SET updated_at = :now",
                ExpressionAttributeValues={
                    ":step": {step},
                    ":now": datetime.now(UTC).isoformat(),
                },
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return None
        return Tenant.model_validate(strip_dynamo_keys(response["Attributes"]))

    def activate_if_provisioned(self, tenant_id: str, steps: frozenset[str]) -> bool:
        """Move a ``provisioning`` tenant to ``active`` once every step is recorded.

        Conditional on the status and on each step, so exactly one caller wins and
        ``TenantActivated`` is published once. ``False`` when another caller won, the
        tenant is not provisioning, or a step is still missing.
        """
        names = {"#status": "status"}
        values: dict[str, Any] = {
            ":provisioning": "provisioning",
            ":active": "active",
            ":now": datetime.now(UTC).isoformat(),
        }
        conditions = ["#status = :provisioning"]
        for index, step in enumerate(sorted(steps)):
            values[f":s{index}"] = step
            conditions.append(f"contains(provisioning_done, :s{index})")
        try:
            self._table.update_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                UpdateExpression="SET #status = :active, updated_at = :now",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression=" AND ".join(conditions),
            )
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    # ------------------------------------------------------------------
    # Per-capability delegation posture
    #   PK = TENANT#{tenantId}   SK = DELEGATION#{capability}
    # ------------------------------------------------------------------

    @staticmethod
    def _delegation_sk(capability: str) -> str:
        return f"DELEGATION#{capability}"

    def set_delegation(
        self,
        tenant_id: str,
        capability: str,
        posture: str,
        forced_value: bool | None = None,
        updated_by: str = "",
    ) -> None:
        """Persist a capability's delegation posture (idempotent upsert).

        Business attrs are snake_case; ``forced_value`` is stored only when set.
        """
        now = datetime.now(UTC).isoformat()
        item: dict[str, Any] = {
            "PK": f"TENANT#{tenant_id}",
            "SK": self._delegation_sk(capability),
            "type": "DELEGATION_CONTROL",
            "tenant_id": tenant_id,
            "capability": capability,
            "posture": posture,
            "updated_by": updated_by,
            "updated_at": now,
        }
        if forced_value is not None:
            item["forced_value"] = forced_value
        self._table.put_item(Item=item)

    def get_delegation(self, tenant_id: str, capability: str) -> dict[str, Any] | None:
        """Read one capability's delegation posture record, or None if unset."""
        response = self._table.get_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": self._delegation_sk(capability)}
        )
        item = response.get("Item")
        return strip_dynamo_keys(item) if item else None

    def list_delegations(self, tenant_id: str) -> list[dict[str, Any]]:
        """List all explicit delegation posture records for a tenant."""
        from boto3.dynamodb.conditions import Key

        response = self._table.query(
            KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant_id}")
            & Key("SK").begins_with("DELEGATION#")
        )
        return [strip_dynamo_keys(i) for i in response.get("Items", [])]

    def delete_all_delegations(self, tenant_id: str) -> int:
        """Erase all delegation posture records for a tenant (tenant-deletion cascade).

        Part of the delegation-related erasure the cascade orchestrator performs
        directly. Returns the number of posture records deleted.
        """
        records = self.list_delegations(tenant_id)
        for record in records:
            self._table.delete_item(
                Key={
                    "PK": f"TENANT#{tenant_id}",
                    "SK": self._delegation_sk(record["capability"]),
                }
            )
        return len(records)

    def delete_tenant(self, tenant_id: str) -> bool:
        """Delete a tenant record."""
        try:
            self._table.delete_item(
                Key={"PK": f"TENANT#{tenant_id}", "SK": "CONFIG"},
                ConditionExpression="attribute_exists(PK)",
            )
            return True
        except self._dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
            return False


class MemberRepository:
    """Tenant membership reads and writes (users table).

    Writes go through :class:`shared_utilities.membership.MembershipStore`, the
    one implementation of membership and active-tenant writes. Reads that are
    tenant-centric (list, counts) stay here.

    DynamoDB key patterns:
        PK: USER#{userId}              SK: MEMBERSHIP#TENANT#{tenantId}
        GSI1PK: TENANT#{tenantId}      GSI1SK: MEMBER#{userId}
    """

    def __init__(self, table_name: str) -> None:
        self._table_name = table_name
        if table_name:
            self._dynamodb = boto3.resource("dynamodb")
            self._table = self._dynamodb.Table(table_name)
            self.store: MembershipStore | None = MembershipStore(self._table)
        else:
            self._dynamodb = None
            self._table = None
            self.store = None

    def add_member(
        self,
        tenant_id: str,
        user_id: str,
        role: str = "viewer",
        invited_by: str | None = None,
        projection: dict[str, Any] | None = None,
    ) -> TenantMember:
        """Add a user to a tenant.

        ``projection`` is the users-list row (see
        ``shared_utilities.membership_projection``), stored in the same write.

        Raises:
            MembershipExistsError: already a member (409 ``ALREADY_A_MEMBER``).
        """
        item = self.store.add(
            user_id, tenant_id, role=role, invited_by=invited_by, projection=projection
        )
        return TenantMember.model_validate(strip_dynamo_keys(item))

    def list_members(
        self,
        tenant_id: str,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[TenantMember], str | None]:
        """List members of a tenant using GSI.

        Args:
            tenant_id: Tenant ID
            limit: Max items per page
            cursor: Pagination cursor

        Returns:
            Tuple of (TenantMember domain models, next cursor)
        """
        from boto3.dynamodb.conditions import Key

        query_params: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(f"TENANT#{tenant_id}")
            & Key("GSI1SK").begins_with("MEMBER#"),
            "Limit": limit,
        }

        if cursor:
            query_params["ExclusiveStartKey"] = _decode_member_cursor(cursor, tenant_id)

        # Errors propagate. Returning ``[]`` on a throttle or a malformed row made
        # an outage read as "this tenant has no members".
        response = self._table.query(**query_params)
        items = response.get("Items", [])
        members = [TenantMember.model_validate(strip_dynamo_keys(item)) for item in items]

        next_cursor = None
        if response.get("LastEvaluatedKey"):
            next_cursor = base64.urlsafe_b64encode(
                json.dumps(response["LastEvaluatedKey"]).encode()
            ).decode()

        return members, next_cursor

    def get_member(self, tenant_id: str, user_id: str) -> TenantMember | None:
        """The membership, or None if absent. Read errors propagate."""
        item = self.store.get(user_id, tenant_id)
        return TenantMember.model_validate(strip_dynamo_keys(item)) if item else None

    def remove_member(self, tenant_id: str, user_id: str) -> bool:
        """Remove the membership (and a pointer naming this tenant). False if absent."""
        return self.store.remove(user_id, tenant_id)

    def update_member_role(self, tenant_id: str, user_id: str, role: str) -> TenantMember | None:
        """Change a member's role. None if not a member."""
        try:
            item = self.store.set_role(user_id, tenant_id, role)
        except MembershipNotFoundError:
            return None
        return TenantMember.model_validate(strip_dynamo_keys(item))

    def set_member_status(
        self,
        tenant_id: str,
        user_id: str,
        status: MembershipStatus,
        *,
        expected: set[MembershipStatus],
    ) -> TenantMember:
        """Move a membership between statuses (see MembershipStore.set_status)."""
        item = self.store.set_status(user_id, tenant_id, status, expected=expected)
        return TenantMember.model_validate(strip_dynamo_keys(item))

    def count_admins(self, tenant_id: str) -> int:
        """Count admin members in a tenant (for last-admin protection).

        Paginates: with a ``FilterExpression`` DynamoDB counts only the items it
        read in each 1 MB page, so a single call undercounts large tenants.
        Errors propagate; a ``0`` on throttle would read as "no admins".
        """
        # Only ACTIVE admins count: a suspended admin cannot administer.
        return self._count_members(
            tenant_id,
            FilterExpression="#role = :admin AND (attribute_not_exists(#st) OR #st = :active)",
            ExpressionAttributeNames={"#role": "role", "#st": "status"},
            ExpressionAttributeValues={":admin": "admin", ":active": "active"},
        )

    def _count_members(self, tenant_id: str, **extra: Any) -> int:
        from boto3.dynamodb.conditions import Key

        params: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(f"TENANT#{tenant_id}")
            & Key("GSI1SK").begins_with("MEMBER#"),
            "Select": "COUNT",
            **extra,
        }
        total = 0
        while True:
            response = self._table.query(**params)
            total += response.get("Count", 0)
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return total
            params["ExclusiveStartKey"] = last_key

    def set_active_tenant(self, user_id: str, tenant_id: str) -> None:
        """Point the user at ``tenant_id``; requires an active membership."""
        self.store.set_active_tenant(user_id, tenant_id)

    def set_active_tenant_if_absent(self, user_id: str, tenant_id: str) -> bool:
        """Point the user at ``tenant_id`` only if they have no active tenant yet."""
        return self.store.set_active_tenant_if_absent(user_id, tenant_id)

    def get_active_tenant(self, user_id: str) -> str | None:
        """The user's active tenant id, or None. Read errors propagate."""
        return self.store.get_active_tenant(user_id)

    def clear_active_tenant_if(self, user_id: str, tenant_id: str) -> bool:
        """Delete the pointer only while it names ``tenant_id``."""
        return self.store.clear_active_tenant_if(user_id, tenant_id)

    def count_members(self, tenant_id: str) -> int:
        """Count all members in a tenant using GSI.

        Uses ``Select='COUNT'`` to avoid transferring item data, and follows
        ``LastEvaluatedKey`` so tenants larger than one page count correctly.
        Errors propagate.
        """
        if not self._table:
            return 0
        return self._count_members(tenant_id)


class TeamsCountRepository:
    """Lightweight repository for counting teams in the Teams DynamoDB table.

    Used by the tenant summary endpoint to report team counts without
    requiring the full TeamsRepository from the teams service.

    Key pattern (GSI1):
        GSI1PK: TENANT#{tenantId}#TEAMS    GSI1SK: TEAM#{teamId}
    """

    def __init__(self, table_name: str) -> None:
        self._table_name = table_name
        if table_name:
            self._dynamodb = boto3.resource("dynamodb")
            self._table = self._dynamodb.Table(table_name)
        else:
            self._dynamodb = None
            self._table = None

    def count_teams(self, tenant_id: str) -> int:
        """Count active teams for a tenant using GSI1.

        Uses ``Select='COUNT'`` to avoid transferring item data.
        Filters out soft-deleted teams (status != 'active').

        Args:
            tenant_id: Tenant ID to count teams for.

        Returns:
            Number of active teams in the tenant.
        """
        from boto3.dynamodb.conditions import Key

        if not self._table:
            return 0
        try:
            response = self._table.query(
                IndexName="GSI1",
                KeyConditionExpression=Key("GSI1PK").eq(f"TENANT#{tenant_id}#TEAMS"),
                FilterExpression="#status = :active",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":active": "active"},
                Select="COUNT",
            )
            return response.get("Count", 0)
        except Exception as e:
            logger.error(
                "Failed to count teams",
                extra={"tenant_id": tenant_id, "error": str(e)},
            )
            return 0


# ---------------------------------------------------------------------------
# Internal helpers — input normalization
# ---------------------------------------------------------------------------


_CAMEL_TO_SNAKE = {
    "tenantId": "tenant_id",
    "entityType": "entity_type",
    "isDefault": "is_default",
    "createdAt": "created_at",
    "updatedAt": "updated_at",
    "createdBy": "created_by",
    "userId": "user_id",
    "joinedAt": "joined_at",
    "invitedBy": "invited_by",
}


def _camel_to_snake_keys(d: dict[str, Any]) -> dict[str, Any]:
    """Convert top-level camelCase keys in a dict to snake_case.

    Used by partial-update paths (limits, feature flags, branding) where the
    handler's Pydantic request model dumps with ``by_alias=True`` and yields
    camelCase keys while DynamoDB storage expects snake_case.

    Falls back to an inline camelCase→snake_case splitter for any key not in
    the explicit rename table so nested map attributes (``maxUsers`` under
    ``limits``, ``logoUrl`` under ``branding``, etc.) are covered without
    duplicating every field name here.
    """
    out: dict[str, Any] = {}
    for key, value in d.items():
        if key in _CAMEL_TO_SNAKE:
            out[_CAMEL_TO_SNAKE[key]] = value
        else:
            out[_split_camel(key)] = value
    return out


def _split_camel(name: str) -> str:
    """Convert a camelCase identifier to snake_case.

    Pure ASCII splitter; leaves already-snake_case names unchanged.
    """
    if "_" in name or name.islower():
        return name
    out: list[str] = []
    for i, ch in enumerate(name):
        if ch.isupper() and i > 0:
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def _normalize_tenant_input(tenant_data: dict[str, Any]) -> dict[str, Any]:
    """Normalize a create_tenant input payload to snake_case storage shape.

    Top-level camelCase keys (``tenantId``, ``isDefault``) are
    renamed to their snake_case equivalents. Nested map attributes (``limits``,
    ``settings``, ``branding``) are recursively snake_cased so values like
    ``{"maxUsers": 50}`` become ``{"max_users": 50}`` before landing in DynamoDB.
    """
    out: dict[str, Any] = {}
    for key, value in tenant_data.items():
        snake_key = _CAMEL_TO_SNAKE.get(key, _split_camel(key))
        if isinstance(value, dict) and snake_key in ("limits", "settings", "branding"):
            out[snake_key] = _camel_to_snake_keys(value)
        else:
            out[snake_key] = value
    return out


class InvitationRepository:
    """Tenant invitation operations.

    Operates on the Tenants/Config table. Two item shapes:

      * tenant-scoped record — ``PK=TENANT#{tenantId}``, ``SK=INVITE#{email}`` —
        listed per tenant via a ``begins_with(SK, "INVITE#")`` query;
      * token pointer — ``PK=INVITE_TOKEN#{token}``, ``SK=INVITE`` — a
        ``tenant_id`` + ``email`` pointer so the invite-accept link
        resolves the invitation in one GetItem.

    Both rows carry a numeric ``ttl`` (epoch seconds) so DynamoDB TTL sweeps
    expired invitations. Status is derived ``expired`` past ``expires_at`` even
    before the sweep.
    """

    INVITE_TTL_DAYS = 7

    def __init__(self, table_name: str) -> None:
        self._table_name = table_name
        if table_name:
            self._dynamodb = boto3.resource("dynamodb")
            self._table = self._dynamodb.Table(table_name)
        else:
            self._dynamodb = None
            self._table = None

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    def create_invitation(
        self,
        tenant_id: str,
        email: str,
        role: str,
        token: str,
        invited_by: str | None = None,
    ) -> dict[str, Any]:
        """Create (or replace) a pending invitation with a 7-day TTL."""
        from datetime import timedelta

        now = self._now()
        expires = now + timedelta(days=self.INVITE_TTL_DAYS)
        ttl_epoch = int(expires.timestamp())
        email_norm = email.strip().lower()

        common = {
            "tenant_id": tenant_id,
            "email": email_norm,
            "role": role,
            "status": "pending",
            "token": token,
            "invited_by": invited_by,
            "created_at": now.isoformat(),
            "expires_at": expires.isoformat(),
            "ttl": ttl_epoch,
            "entity_type": "INVITATION",
        }
        # Tenant-scoped record.
        self._table.put_item(
            Item={"PK": f"TENANT#{tenant_id}", "SK": f"INVITE#{email_norm}", **common}
        )
        # Token pointer for accept lookup.
        self._table.put_item(Item={"PK": f"INVITE_TOKEN#{token}", "SK": "INVITE", **common})
        return common

    def _derive_status(self, item: dict[str, Any]) -> str:
        status = item.get("status", "pending")
        if status == "pending":
            expires_at = item.get("expires_at")
            if expires_at and expires_at < self._now().isoformat():
                return "expired"
        return status

    def list_invitations(self, tenant_id: str) -> list[dict[str, Any]]:
        """List a tenant's invitations (status derived; expired if past TTL)."""
        from boto3.dynamodb.conditions import Key

        items: list[dict[str, Any]] = []
        last_key = None
        while True:
            params: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}")
                & Key("SK").begins_with("INVITE#"),
            }
            if last_key:
                params["ExclusiveStartKey"] = last_key
            response = self._table.query(**params)
            for raw in response.get("Items", []):
                raw["status"] = self._derive_status(raw)
                items.append(strip_dynamo_keys(raw, extra_keys=_TENANTS_EXTRA_KEYS))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
        return items

    def get_by_token(self, token: str) -> dict[str, Any] | None:
        """Resolve an invitation by its accept-link token."""
        response = self._table.get_item(Key={"PK": f"INVITE_TOKEN#{token}", "SK": "INVITE"})
        item = response.get("Item")
        if not item:
            return None
        item["status"] = self._derive_status(item)
        return strip_dynamo_keys(item, extra_keys=_TENANTS_EXTRA_KEYS)

    def get_invitation(self, tenant_id: str, email: str) -> dict[str, Any] | None:
        email_norm = email.strip().lower()
        response = self._table.get_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": f"INVITE#{email_norm}"}
        )
        item = response.get("Item")
        if not item:
            return None
        item["status"] = self._derive_status(item)
        return strip_dynamo_keys(item, extra_keys=_TENANTS_EXTRA_KEYS)

    def set_status(self, tenant_id: str, email: str, token: str, status: str) -> None:
        """Update an invitation's status on BOTH rows (revoke / accept)."""
        email_norm = email.strip().lower()
        now = self._now().isoformat()
        for key in (
            {"PK": f"TENANT#{tenant_id}", "SK": f"INVITE#{email_norm}"},
            {"PK": f"INVITE_TOKEN#{token}", "SK": "INVITE"},
        ):
            try:
                self._table.update_item(
                    Key=key,
                    UpdateExpression="SET #s = :s, updated_at = :u"
                    + (", accepted_at = :a" if status == "accepted" else ""),
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues=(
                        {":s": status, ":u": now, ":a": now}
                        if status == "accepted"
                        else {":s": status, ":u": now}
                    ),
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("Failed to set invitation status", extra={"error": str(e)})


def _decode_member_cursor(cursor: str, tenant_id: str) -> dict[str, str]:
    """Decode a member-list cursor and check it belongs to ``tenant_id``.

    The cursor is client-supplied. Without the check, a crafted cursor could
    start the GSI1 query at another key, and an undecodable one was silently
    dropped so the client got page one again and could loop forever.
    """
    try:
        key = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Invalid pagination cursor") from exc
    if (
        not isinstance(key, dict)
        or not all(isinstance(v, str) for v in key.values())
        or key.get("GSI1PK") != f"TENANT#{tenant_id}"
        or not str(key.get("GSI1SK", "")).startswith("MEMBER#")
    ):
        raise ValueError("Invalid pagination cursor")
    return key
