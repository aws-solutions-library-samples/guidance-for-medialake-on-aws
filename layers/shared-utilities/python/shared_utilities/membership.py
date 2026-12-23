"""Tenant membership store: the only writer of membership and active-tenant rows.

A person's membership of a tenant, and the pointer saying which tenant their
next token is minted for, used to be written by six different code paths:

- the tenants API;
- the users API;
- federated sign-up (JIT);
- tenant provisioning;
- the initial-user seed;
- the me API.

Each had its own row shape, role vocabulary and conditions. This module is the
one implementation; a guardrail (``tests/guardrails``) refuses membership or
active-tenant writes anywhere else. Ownership belongs to the Tenants domain. It
lives in the shared layer because Lambdas in other domains (sign-up,
provisioning, user creation) must create memberships synchronously, and
cross-domain Lambda calls are not allowed.

Rows (users table)::

    PK = USER#{user_id}   SK = MEMBERSHIP#TENANT#{tenant_id}
        GSI1PK = TENANT#{tenant_id}   GSI1SK = MEMBER#{user_id}
        role, status, joined_at, invited_by, updated_at
        + identity projection fields (email, names, enabled, ...), written only
          through :meth:`MembershipStore.update_projection`
    PK = USER#{user_id}   SK = ACTIVE_TENANT
        tenant_id, updated_at

``status`` is ``invited``, ``active``, ``suspended`` or ``removing``. A row
without the attribute is ``active``: that is the model's default, and every
writer here sets it explicitly.

``role`` is ``none``, ``viewer``, ``editor`` or ``admin``. ``none`` means the
member's access comes only from teams and direct grants.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime
from typing import Any

from botocore.exceptions import ClientError

from shared_utilities.exceptions import ConflictError, NotFoundError
from shared_utilities.membership_types import (
    MemberRole,
    MembershipStatus,
)

MEMBERSHIP_SK_PREFIX = "MEMBERSHIP#TENANT#"
ACTIVE_TENANT_SK = "ACTIVE_TENANT"

#: Attributes the identity projection may set on a membership row. Authority
#: fields (role, status, keys, tenant/user ids) are not among them.
PROJECTION_FIELDS: frozenset[str] = frozenset(
    {
        "email",
        "given_name",
        "family_name",
        "enabled",
        "user_status",
        "search_text",
        "created_at",
        "mirror_version",
        "identity_synced_at",
    }
)


class MembershipExistsError(ConflictError):
    """409: the user is already a member of the tenant."""

    def __init__(self, user_id: str, tenant_id: str) -> None:
        super().__init__(f"User '{user_id}' is already a member of tenant '{tenant_id}'")
        self.error_code = "ALREADY_A_MEMBER"


class MembershipNotFoundError(NotFoundError):
    """404: no such membership."""

    def __init__(self, user_id: str, tenant_id: str) -> None:
        super().__init__(f"User '{user_id}' is not a member of tenant '{tenant_id}'")
        self.error_code = "NOT_A_MEMBER"


class MembershipNotActiveError(ConflictError):
    """409: the membership exists but is not active (invited, suspended, removing)."""

    def __init__(self, user_id: str, tenant_id: str) -> None:
        super().__init__(f"User '{user_id}' is not an active member of tenant '{tenant_id}'")
        self.error_code = "MEMBERSHIP_NOT_ACTIVE"


def membership_key(user_id: str, tenant_id: str) -> dict[str, str]:
    return {"PK": f"USER#{user_id}", "SK": f"{MEMBERSHIP_SK_PREFIX}{tenant_id}"}


def active_tenant_key(user_id: str) -> dict[str, str]:
    return {"PK": f"USER#{user_id}", "SK": ACTIVE_TENANT_SK}


def membership_status(item: dict[str, Any]) -> MembershipStatus:
    """The row's status; a row without one is active (the model's default)."""
    raw = item.get("status")
    return MembershipStatus(raw) if raw else MembershipStatus.ACTIVE


def is_active(item: dict[str, Any] | None) -> bool:
    return bool(item) and membership_status(item) is MembershipStatus.ACTIVE


#: Condition: the membership row exists and is active (or has no status).
_ACTIVE_CONDITION = "attribute_exists(PK) AND (attribute_not_exists(#st) OR #st = :active)"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


class MembershipStore:
    """Every read and write of membership and active-tenant rows.

    Args:
        table: a boto3 DynamoDB ``Table`` resource for the users table.
    """

    def __init__(self, table: Any) -> None:
        self._table = table

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def get(self, user_id: str, tenant_id: str) -> dict[str, Any] | None:
        """The membership row, or None. Strongly consistent: it gates writes."""
        response = self._table.get_item(Key=membership_key(user_id, tenant_id), ConsistentRead=True)
        return response.get("Item")

    def get_many(self, user_ids: Collection[str], tenant_id: str) -> dict[str, dict[str, Any]]:
        """Membership rows of many users in one tenant, by user id (absent users are left out).

        ``BatchGetItem``, 100 keys a call, strongly consistent; keys DynamoDB did not process
        are asked for again, so the answer is complete or the call raises.
        """
        found: dict[str, dict[str, Any]] = {}
        client = self._table.meta.client
        table_name = self._table.name
        ids = list(dict.fromkeys(user_ids))
        for start in range(0, len(ids), 100):
            pending: dict[str, Any] = {
                table_name: {
                    "Keys": [membership_key(uid, tenant_id) for uid in ids[start : start + 100]],
                    "ConsistentRead": True,
                }
            }
            for _attempt in range(5):
                response = client.batch_get_item(RequestItems=pending)
                for item in response.get("Responses", {}).get(table_name, []):
                    found[str(item["PK"])[len("USER#") :]] = item
                pending = response.get("UnprocessedKeys") or {}
                if not pending:
                    break
            else:
                raise RuntimeError("BatchGetItem left keys unprocessed after 5 attempts")
        return found

    def list_for_user(self, user_id: str) -> list[dict[str, Any]]:
        """Every membership row of the user, all statuses (paginated, consistent)."""
        from boto3.dynamodb.conditions import Key

        items: list[dict[str, Any]] = []
        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"USER#{user_id}")
            & Key("SK").begins_with(MEMBERSHIP_SK_PREFIX),
            "ConsistentRead": True,
        }
        while True:
            response = self._table.query(**params)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return items
            params["ExclusiveStartKey"] = last_key

    def tenant_ids_for_user(self, user_id: str) -> list[str]:
        """Tenant ids the user has a membership row in, from the sort key."""
        return [
            str(item["SK"])[len(MEMBERSHIP_SK_PREFIX) :] for item in self.list_for_user(user_id)
        ]

    def get_active_tenant(self, user_id: str) -> str | None:
        response = self._table.get_item(Key=active_tenant_key(user_id), ConsistentRead=True)
        item = response.get("Item")
        return str(item["tenant_id"]) if item and item.get("tenant_id") else None

    # ------------------------------------------------------------------
    # Membership writes
    # ------------------------------------------------------------------

    def add(
        self,
        user_id: str,
        tenant_id: str,
        *,
        role: MemberRole | str = MemberRole.VIEWER,
        invited_by: str | None = None,
        status: MembershipStatus | str = MembershipStatus.ACTIVE,
        projection: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a membership. Raises :class:`MembershipExistsError` if present."""
        role = MemberRole(role)
        status = MembershipStatus(status)
        now = _now()
        item: dict[str, Any] = {
            **membership_key(user_id, tenant_id),
            "GSI1PK": f"TENANT#{tenant_id}",
            "GSI1SK": f"MEMBER#{user_id}",
            "entity_type": "TENANT_MEMBERSHIP",
            "user_id": user_id,
            "tenant_id": tenant_id,
            "role": role.value,
            "status": status.value,
            "joined_at": now,
            "updated_at": now,
            "invited_by": invited_by,
        }
        for field, value in (projection or {}).items():
            self._require_projection_field(field)
            item[field] = value
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as e:
            if _code(e) == "ConditionalCheckFailedException":
                raise MembershipExistsError(user_id, tenant_id) from e
            raise
        return item

    def ensure(self, user_id: str, tenant_id: str, **kwargs: Any) -> bool:
        """Create the membership unless it exists. Returns True if created."""
        try:
            self.add(user_id, tenant_id, **kwargs)
            return True
        except MembershipExistsError:
            return False

    def set_role(self, user_id: str, tenant_id: str, role: MemberRole | str) -> dict[str, Any]:
        """Change the role. Raises :class:`MembershipNotFoundError` if absent."""
        return self._update(
            user_id,
            tenant_id,
            "SET #r = :r, updated_at = :now",
            {"#r": "role"},
            {":r": MemberRole(role).value},
        )

    def set_status(
        self,
        user_id: str,
        tenant_id: str,
        status: MembershipStatus | str,
        *,
        expected: set[MembershipStatus] | None = None,
    ) -> dict[str, Any]:
        """Move a membership to ``status``.

        ``expected``, when given, is the set of current statuses the move is
        allowed from; any other current status raises
        :class:`MembershipNotActiveError`. A missing row raises
        :class:`MembershipNotFoundError`.
        """
        status = MembershipStatus(status)
        names = {"#st": "status"}
        values: dict[str, Any] = {":s": status.value}
        condition = None
        if expected:
            allowed = []
            for i, value in enumerate(sorted(s.value for s in expected)):
                values[f":e{i}"] = value
                allowed.append(f"#st = :e{i}")
            if MembershipStatus.ACTIVE in expected:
                allowed.append("attribute_not_exists(#st)")
            condition = "(" + " OR ".join(allowed) + ")"
        try:
            return self._update(
                user_id,
                tenant_id,
                "SET #st = :s, updated_at = :now",
                names,
                values,
                extra_condition=condition,
            )
        except _ConditionFailedError:
            if self.get(user_id, tenant_id) is None:
                raise MembershipNotFoundError(user_id, tenant_id) from None
            raise MembershipNotActiveError(user_id, tenant_id) from None

    def update_projection(
        self,
        user_id: str,
        tenant_id: str,
        fields: dict[str, Any],
        *,
        if_absent: Collection[str] = (),
    ) -> bool:
        """Set identity-projection attributes on an existing membership.

        Returns False when there is no such membership (never creates one).
        Only :data:`PROJECTION_FIELDS` may be set here.

        A field named in ``if_absent`` is written only when the row has no value
        for it yet (``if_not_exists``, in the same atomic update). A writer that
        read the identity before a concurrent change uses it so it cannot put a
        stale value back. Every name in ``if_absent`` must be in ``fields``.
        """
        unknown = set(if_absent) - set(fields)
        if unknown:
            raise ValueError(f"if_absent names fields not being written: {sorted(unknown)}")
        if not fields:
            return True
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        sets = []
        for i, (field, value) in enumerate(fields.items()):
            self._require_projection_field(field)
            names[f"#p{i}"] = field
            values[f":p{i}"] = value
            if field in if_absent:
                sets.append(f"#p{i} = if_not_exists(#p{i}, :p{i})")
            else:
                sets.append(f"#p{i} = :p{i}")
        try:
            self._table.update_item(
                Key=membership_key(user_id, tenant_id),
                UpdateExpression="SET " + ", ".join(sets),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression="attribute_exists(PK)",
            )
            return True
        except ClientError as e:
            if _code(e) == "ConditionalCheckFailedException":
                return False
            raise

    def remove(self, user_id: str, tenant_id: str) -> bool:
        """Delete the membership and, if it names this tenant, the pointer.

        Returns False when there was no membership. The pointer delete is
        conditional on the tenant, so a concurrent switch elsewhere survives.
        """
        try:
            self._table.delete_item(
                Key=membership_key(user_id, tenant_id),
                ConditionExpression="attribute_exists(PK)",
            )
            removed = True
        except ClientError as e:
            if _code(e) != "ConditionalCheckFailedException":
                raise
            removed = False
        self.clear_active_tenant_if(user_id, tenant_id)
        return removed

    def purge_user(self, user_id: str) -> int:
        """Delete every membership and the pointer of a user whose identity is gone.

        Returns the number of rows deleted. Errors propagate.
        """
        from boto3.dynamodb.conditions import Key

        count = 0
        params: dict[str, Any] = {"KeyConditionExpression": Key("PK").eq(f"USER#{user_id}")}
        while True:
            response = self._table.query(**params)
            for item in response.get("Items", []):
                sk = str(item["SK"])
                if sk == ACTIVE_TENANT_SK or sk.startswith(MEMBERSHIP_SK_PREFIX):
                    self._table.delete_item(Key={"PK": item["PK"], "SK": sk})
                    count += 1
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return count
            params["ExclusiveStartKey"] = last_key

    # ------------------------------------------------------------------
    # Active-tenant pointer
    # ------------------------------------------------------------------

    def set_active_tenant(self, user_id: str, tenant_id: str) -> None:
        """Point the user at ``tenant_id``, atomically with an active-membership check.

        One transaction, so a member removed between "check" and "write" cannot
        end up pointed at the tenant. Raises :class:`MembershipNotFoundError` or
        :class:`MembershipNotActiveError`.
        """
        self._transact_pointer(user_id, tenant_id, only_if_absent=False)

    def set_active_tenant_if_absent(self, user_id: str, tenant_id: str) -> bool:
        """Like :meth:`set_active_tenant`, only when the user has no pointer yet.

        Returns False when a pointer already exists (it is left alone).
        """
        return self._transact_pointer(user_id, tenant_id, only_if_absent=True)

    def clear_active_tenant_if(self, user_id: str, tenant_id: str) -> bool:
        """Delete the pointer only while it names ``tenant_id``."""
        try:
            self._table.delete_item(
                Key=active_tenant_key(user_id),
                ConditionExpression="tenant_id = :t",
                ExpressionAttributeValues={":t": tenant_id},
            )
            return True
        except ClientError as e:
            if _code(e) == "ConditionalCheckFailedException":
                return False
            raise

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _transact_pointer(self, user_id: str, tenant_id: str, *, only_if_absent: bool) -> bool:
        put: dict[str, Any] = {
            "TableName": self._table.table_name,
            "Item": {
                **active_tenant_key(user_id),
                "entity_type": "ACTIVE_TENANT",
                "user_id": user_id,
                "tenant_id": tenant_id,
                "updated_at": _now(),
            },
        }
        if only_if_absent:
            put["ConditionExpression"] = "attribute_not_exists(PK)"
        try:
            self._table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "ConditionCheck": {
                            "TableName": self._table.table_name,
                            "Key": membership_key(user_id, tenant_id),
                            "ConditionExpression": _ACTIVE_CONDITION,
                            "ExpressionAttributeNames": {"#st": "status"},
                            "ExpressionAttributeValues": {":active": MembershipStatus.ACTIVE.value},
                        }
                    },
                    {"Put": put},
                ]
            )
            return True
        except ClientError as e:
            if _code(e) != "TransactionCanceledException":
                raise
            reasons = [r.get("Code") for r in e.response.get("CancellationReasons") or []]
            if not reasons:
                # Some clients (and moto) omit CancellationReasons; derive the
                # cause from current state instead of guessing.
                membership = self.get(user_id, tenant_id)
                if membership is None:
                    raise MembershipNotFoundError(user_id, tenant_id) from e
                if not is_active(membership):
                    raise MembershipNotActiveError(user_id, tenant_id) from e
                if only_if_absent and self.get_active_tenant(user_id) is not None:
                    return False
                raise
            if reasons[0] == "ConditionalCheckFailed":
                if self.get(user_id, tenant_id) is None:
                    raise MembershipNotFoundError(user_id, tenant_id) from e
                raise MembershipNotActiveError(user_id, tenant_id) from e
            if only_if_absent and len(reasons) > 1 and reasons[1] == "ConditionalCheckFailed":
                return False
            raise

    def _update(
        self,
        user_id: str,
        tenant_id: str,
        expression: str,
        names: dict[str, str],
        values: dict[str, Any],
        *,
        extra_condition: str | None = None,
    ) -> dict[str, Any]:
        condition = "attribute_exists(PK)"
        if extra_condition:
            condition += f" AND {extra_condition}"
        try:
            response = self._table.update_item(
                Key=membership_key(user_id, tenant_id),
                UpdateExpression=expression,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues={**values, ":now": _now()},
                ConditionExpression=condition,
                ReturnValues="ALL_NEW",
            )
        except ClientError as e:
            if _code(e) == "ConditionalCheckFailedException":
                if extra_condition is None:
                    raise MembershipNotFoundError(user_id, tenant_id) from e
                raise _ConditionFailedError() from e
            raise
        return response["Attributes"]

    @staticmethod
    def _require_projection_field(field: str) -> None:
        if field not in PROJECTION_FIELDS:
            raise ValueError(f"'{field}' is not an identity projection field")


class _ConditionFailedError(Exception):
    """Internal: a status precondition failed; the caller decides which error."""
