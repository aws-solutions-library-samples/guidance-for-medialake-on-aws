"""Dashboard repository — DynamoDB adapter for the dashboard table.

Key patterns:
    - Personal dashboard:         PK=TENANT#{t}#USER#{u}, SK=DASHBOARD#{id}
    - Personal-default pointer:   PK=TENANT#{t}#USER#{u}, SK=DEFAULT
    - Personal-default shadow:    PK=TENANT#{t}#USER#{u}, SK=DEFAULT#DASHBOARD
    - Tenant standard:            PK=TENANT#{t},          SK=DASHBOARD#standard
    - Platform default:           PK=PLATFORM,            SK=DASHBOARD#default

The DEFAULT#DASHBOARD shadow is a denormalized copy of the pointed-to
dashboard so ``resolve_batch`` can read pointer + content in one
BatchGetItem. Every write path that can move the pointer or change
the default dashboard's content maintains pointer and shadow in a single
TransactWriteItems, so they can never diverge.

Business attributes are stored in snake_case. Structural keys (``PK``/``SK``)
and ``entity_type`` are stripped before items leave the repository.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

from shared_utilities.dynamo_utils import batch_get, strip_dynamo_keys
from shared_utilities.pagination import decode_cursor, encode_cursor
from shared_utilities.tenant_keys import user_pk
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

TABLE_NAME = os.environ.get("DASHBOARD_TABLE_NAME", "")

_serializer = TypeSerializer()
_dynamodb_client = None


def _get_client():
    """Return a cached low-level DynamoDB client for hand-marshalled transactions.

    TransactWriteItems requires attribute-value maps (e.g. {"S": "..."}).
    Using a standalone client avoids double-serialization that would occur
    if pre-marshalled values were routed through resource.meta.client's
    type-transform handler.
    """
    global _dynamodb_client  # noqa: PLW0603
    if _dynamodb_client is None:
        _dynamodb_client = boto3.client("dynamodb")
    return _dynamodb_client


def _to_decimal(value):
    """Recursively convert floats to Decimal for DynamoDB compatibility."""
    if isinstance(value, float):
        from decimal import Decimal

        return Decimal(str(value))
    if isinstance(value, list):
        return [_to_decimal(v) for v in value]
    if isinstance(value, dict):
        return {k: _to_decimal(v) for k, v in value.items()}
    return value


def _marshal(item: dict) -> dict:
    """Marshal a plain Python dict into DynamoDB low-level attribute-value format."""
    return {k: _serializer.serialize(v) for k, v in _to_decimal(item).items()}


_DASHBOARD_SK_PREFIX = "DASHBOARD#"
_DEFAULT_SK = "DEFAULT"
_DEFAULT_SHADOW_SK = "DEFAULT#DASHBOARD"
_TENANT_STANDARD_SK = "DASHBOARD#standard"
_PLATFORM_DEFAULT_SK = "DASHBOARD#default"
_PLATFORM_PK = "PLATFORM"
_TENANT_STANDARD_HISTORY_PREFIX = "DASHBOARD#standard#v"
_PLATFORM_DEFAULT_HISTORY_PREFIX = "DASHBOARD#default#v"
_WIDGETDEF_SK_PREFIX = "WIDGETDEF#"
_GOVERNANCE_ENTITY_TYPE = "GOVERNANCE_DASHBOARD"
_HISTORY_ENTITY_TYPE = "GOVERNANCE_HISTORY"
_WIDGETDEF_ENTITY_TYPE = "WIDGET_DEFINITION"
_HISTORY_CAP = 5

_PERSONAL_ENTITY_TYPE = "PERSONAL_DASHBOARD"
_POINTER_ENTITY_TYPE = "DEFAULT_POINTER"
_SHADOW_ENTITY_TYPE = "DEFAULT_SHADOW"

# Bounded retries for pointer/shadow transactions that lose a benign race
# (the DEFAULT pointer moved between our read and the transaction commit).
_POINTER_TXN_RETRIES = 3

# Repository-specific attributes to strip in addition to PK/SK/GSI keys.
_EXTRA_KEYS: frozenset[str] = frozenset({"entity_type"})


class VersionConflictError(Exception):
    """Raised when an optimistic concurrency check fails."""


class PointerExistsError(Exception):
    """Raised when the COW pointer already exists (race condition)."""


def _dashboard_sk(dashboard_id: str) -> str:
    return f"{_DASHBOARD_SK_PREFIX}{dashboard_id}"


def _history_item(pk: str, history_prefix: str, version: int, item: dict) -> dict:
    """Build a versioned history record from a governance item."""
    history = {k: v for k, v in item.items() if k not in ("PK", "SK", "entity_type")}
    history["PK"] = pk
    history["SK"] = f"{history_prefix}{version}"
    history["entity_type"] = _HISTORY_ENTITY_TYPE
    history["snapshot_version"] = version
    history["snapshot_at"] = utc_iso()
    return history


def _tenant_pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}"


class DashboardRepository:
    """DynamoDB repository for personal dashboards, default pointers, and
    governing-tier (tenant standard / platform default) reads."""

    def __init__(self, table_name: str | None = None, dynamodb_resource: Any = None):
        self._dynamodb = dynamodb_resource or boto3.resource("dynamodb")
        self._table_name = table_name or TABLE_NAME
        self._table = self._dynamodb.Table(self._table_name)

    # ------------------------------------------------------------------
    # Personal dashboards
    # ------------------------------------------------------------------

    def list_dashboards(
        self,
        tenant_id: str,
        user_id: str,
        limit: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """List a user's personal dashboards with cursor pagination.

        Returns:
            Tuple of (items stripped of dynamo keys, opaque next cursor or None).
        """
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": (
                Key("PK").eq(user_pk(tenant_id, user_id))
                & Key("SK").begins_with(_DASHBOARD_SK_PREFIX)
            ),
            "Limit": limit,
        }
        if cursor:
            kwargs["ExclusiveStartKey"] = decode_cursor(cursor)

        response = self._table.query(**kwargs)
        items = [strip_dynamo_keys(item, _EXTRA_KEYS) for item in response.get("Items", [])]
        next_cursor = encode_cursor(response.get("LastEvaluatedKey"))
        return items, next_cursor

    def get_dashboard(
        self, tenant_id: str, user_id: str, dashboard_id: str
    ) -> dict[str, Any] | None:
        """Get a single personal dashboard, or None if it does not exist."""
        response = self._table.get_item(
            Key={"PK": user_pk(tenant_id, user_id), "SK": _dashboard_sk(dashboard_id)},
        )
        item = response.get("Item")
        if not item:
            return None
        return strip_dynamo_keys(item, _EXTRA_KEYS)

    def put_dashboard(
        self,
        tenant_id: str,
        user_id: str,
        dashboard: dict[str, Any],
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Write a personal dashboard with optimistic concurrency.

        When the dashboard is the current default, the write and the
        DEFAULT#DASHBOARD shadow refresh commit in one TransactWriteItems
        conditioned on the pointer still targeting this dashboard, so the
        shadow can never lag the dashboard content. When it is not the
        default, a pointer condition guards against a concurrent
        set-default racing this write past the shadow refresh.

        Args:
            tenant_id: Tenant identifier.
            user_id: User identifier (owner partition).
            dashboard: Business attributes; must include ``dashboard_id``.
            expected_version: For updates, the version the caller read. When
                None the write is treated as a create (item must not exist).

        Returns:
            The written item, stripped of dynamo keys (version incremented).

        Raises:
            VersionConflictError: Optimistic concurrency check failed — the
                item was modified concurrently (update) or already exists
                (create).
        """
        now = utc_iso()
        pk = user_pk(tenant_id, user_id)
        dashboard_id = dashboard["dashboard_id"]
        item: dict[str, Any] = {
            **dashboard,
            "PK": pk,
            "SK": _dashboard_sk(dashboard_id),
            "entity_type": _PERSONAL_ENTITY_TYPE,
            "updated_at": now,
        }

        dashboard_put: dict[str, Any] = {"TableName": self._table_name}
        if expected_version is not None:
            item["version"] = expected_version + 1
            # ``version`` is a DynamoDB reserved word.
            dashboard_put["ConditionExpression"] = "#v = :expected"
            dashboard_put["ExpressionAttributeNames"] = {"#v": "version"}
            dashboard_put["ExpressionAttributeValues"] = {":expected": {"N": str(expected_version)}}
        else:
            item["version"] = int(dashboard.get("version") or 1)
            item.setdefault("created_at", now)
            dashboard_put["ConditionExpression"] = "attribute_not_exists(PK)"
        dashboard_put["Item"] = _marshal(item)

        last_exc: ClientError | None = None
        for _ in range(_POINTER_TXN_RETRIES):
            pointer_id = self.get_default_pointer(tenant_id, user_id)
            transact_items: list[dict[str, Any]] = [{"Put": dashboard_put}]
            if pointer_id == dashboard_id:
                transact_items.append({"Put": self._shadow_put(pk, item)})
                transact_items.append(self._pointer_targets(pk, dashboard_id))
            else:
                transact_items.append(self._pointer_does_not_target(pk, dashboard_id))

            try:
                _get_client().transact_write_items(TransactItems=transact_items)
                return strip_dynamo_keys(item, _EXTRA_KEYS)
            except ClientError as exc:
                last_exc = exc
                if exc.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                reasons = exc.response.get("CancellationReasons", [])
                if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                    logger.info(
                        "Dashboard write version conflict",
                        extra={
                            "dashboard_id": dashboard_id,
                            "expected_version": expected_version,
                        },
                    )
                    raise VersionConflictError(
                        f"Version conflict writing dashboard {dashboard_id}"
                    ) from exc
                # The DEFAULT pointer moved between our read and the commit —
                # re-read it and retry so shadow maintenance follows the
                # current pointer.
        raise last_exc

    def delete_dashboard(self, tenant_id: str, user_id: str, dashboard_id: str) -> bool:
        """Delete a personal dashboard (owner-scoped).

        When the dashboard is the current default, the dashboard, DEFAULT
        pointer, and DEFAULT#DASHBOARD shadow are deleted in one
        TransactWriteItems (F1.4 — resolution falls back to the governing
        tiers). Otherwise a pointer condition guards against a concurrent
        set-default leaving a pointer/shadow pair for a deleted dashboard.

        Returns:
            True if deleted, False if the dashboard did not exist.
        """
        pk = user_pk(tenant_id, user_id)
        last_exc: ClientError | None = None
        for _ in range(_POINTER_TXN_RETRIES):
            pointer_id = self.get_default_pointer(tenant_id, user_id)
            dashboard_delete = {
                "TableName": self._table_name,
                "Key": self._dashboard_key(pk, dashboard_id),
                "ConditionExpression": "attribute_exists(PK)",
            }
            if pointer_id == dashboard_id:
                transact_items: list[dict[str, Any]] = [
                    {"Delete": dashboard_delete},
                    {
                        "Delete": {
                            "TableName": self._table_name,
                            "Key": self._pointer_key(pk),
                            "ConditionExpression": "dashboard_id = :did",
                            "ExpressionAttributeValues": {":did": {"S": dashboard_id}},
                        }
                    },
                    {"Delete": {"TableName": self._table_name, "Key": self._shadow_key(pk)}},
                ]
            else:
                transact_items = [
                    {"Delete": dashboard_delete},
                    self._pointer_does_not_target(pk, dashboard_id),
                ]

            try:
                _get_client().transact_write_items(TransactItems=transact_items)
                return True
            except ClientError as exc:
                last_exc = exc
                if exc.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                reasons = exc.response.get("CancellationReasons", [])
                if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                    return False
                # Pointer moved between read and commit — retry.
        raise last_exc

    def count_dashboards(self, tenant_id: str, user_id: str) -> int:
        """Count a user's personal dashboards (server-side COUNT query)."""
        total = 0
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": (
                Key("PK").eq(user_pk(tenant_id, user_id))
                & Key("SK").begins_with(_DASHBOARD_SK_PREFIX)
            ),
            "Select": "COUNT",
        }
        while True:
            response = self._table.query(**kwargs)
            total += int(response.get("Count", 0))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return total
            kwargs["ExclusiveStartKey"] = last_key

    # ------------------------------------------------------------------
    # Default pointer
    # ------------------------------------------------------------------

    def get_default_pointer(self, tenant_id: str, user_id: str) -> str | None:
        """Get the user's default-dashboard pointer, or None if unset."""
        response = self._table.get_item(
            Key={"PK": user_pk(tenant_id, user_id), "SK": _DEFAULT_SK},
        )
        item = response.get("Item")
        if not item:
            return None
        return item.get("dashboard_id")

    def set_default_pointer(self, tenant_id: str, user_id: str, dashboard_id: str) -> None:
        """Set (overwrite) the user's default-dashboard pointer and shadow.

        The pointer and the DEFAULT#DASHBOARD shadow commit in a single
        TransactWriteItems conditioned on the source dashboard still being at
        the version that was read, so a concurrent edit of the dashboard
        cannot leave the shadow holding stale content. If the dashboard does
        not exist (dangling pointer), the shadow is deleted in the same
        transaction instead — never left pointing at a previous default.
        """
        pk = user_pk(tenant_id, user_id)
        now = utc_iso()
        pointer_item = {
            "PK": pk,
            "SK": _DEFAULT_SK,
            "entity_type": _POINTER_ENTITY_TYPE,
            "dashboard_id": dashboard_id,
            "updated_at": now,
        }

        last_exc: ClientError | None = None
        for _ in range(_POINTER_TXN_RETRIES):
            dashboard = self.get_dashboard(tenant_id, user_id, dashboard_id)
            transact_items: list[dict[str, Any]] = [
                {"Put": {"TableName": self._table_name, "Item": _marshal(pointer_item)}}
            ]
            if dashboard is not None:
                transact_items.append({"Put": self._shadow_put(pk, dashboard)})
                transact_items.append(
                    {
                        "ConditionCheck": {
                            "TableName": self._table_name,
                            "Key": self._dashboard_key(pk, dashboard_id),
                            "ConditionExpression": "#v = :v",
                            "ExpressionAttributeNames": {"#v": "version"},
                            "ExpressionAttributeValues": {
                                ":v": {"N": str(int(dashboard.get("version") or 1))}
                            },
                        }
                    }
                )
            else:
                transact_items.append(
                    {"Delete": {"TableName": self._table_name, "Key": self._shadow_key(pk)}}
                )

            try:
                _get_client().transact_write_items(TransactItems=transact_items)
                return
            except ClientError as exc:
                last_exc = exc
                if exc.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                # The source dashboard changed (or appeared/disappeared)
                # between our read and the commit — re-read and retry so the
                # shadow captures the current content.
        raise last_exc

    def clear_default_pointer(self, tenant_id: str, user_id: str) -> None:
        """Atomically delete the user's default pointer and shadow (no-op if unset)."""
        pk = user_pk(tenant_id, user_id)
        _get_client().transact_write_items(
            TransactItems=[
                {"Delete": {"TableName": self._table_name, "Key": self._pointer_key(pk)}},
                {"Delete": {"TableName": self._table_name, "Key": self._shadow_key(pk)}},
            ],
        )

    # -- pointer/shadow transaction helpers ----------------------------------

    def _dashboard_key(self, pk: str, dashboard_id: str) -> dict[str, Any]:
        return {"PK": {"S": pk}, "SK": {"S": _dashboard_sk(dashboard_id)}}

    def _pointer_key(self, pk: str) -> dict[str, Any]:
        return {"PK": {"S": pk}, "SK": {"S": _DEFAULT_SK}}

    def _shadow_key(self, pk: str) -> dict[str, Any]:
        return {"PK": {"S": pk}, "SK": {"S": _DEFAULT_SHADOW_SK}}

    def _shadow_put(self, pk: str, dashboard: dict[str, Any]) -> dict[str, Any]:
        """Build a marshalled Put of the DEFAULT#DASHBOARD shadow record."""
        shadow_item = {k: v for k, v in dashboard.items() if k not in ("PK", "SK", "entity_type")}
        shadow_item["PK"] = pk
        shadow_item["SK"] = _DEFAULT_SHADOW_SK
        shadow_item["entity_type"] = _SHADOW_ENTITY_TYPE
        return {"TableName": self._table_name, "Item": _marshal(shadow_item)}

    def _pointer_targets(self, pk: str, dashboard_id: str) -> dict[str, Any]:
        """ConditionCheck: the DEFAULT pointer targets ``dashboard_id``."""
        return {
            "ConditionCheck": {
                "TableName": self._table_name,
                "Key": self._pointer_key(pk),
                "ConditionExpression": "dashboard_id = :did",
                "ExpressionAttributeValues": {":did": {"S": dashboard_id}},
            }
        }

    def _pointer_does_not_target(self, pk: str, dashboard_id: str) -> dict[str, Any]:
        """ConditionCheck: the DEFAULT pointer is absent or targets another dashboard."""
        return {
            "ConditionCheck": {
                "TableName": self._table_name,
                "Key": self._pointer_key(pk),
                "ConditionExpression": "attribute_not_exists(PK) OR dashboard_id <> :did",
                "ExpressionAttributeValues": {":did": {"S": dashboard_id}},
            }
        }

    def create_with_pointer(self, tenant_id: str, user_id: str, dashboard: dict[str, Any]) -> None:
        """Atomically create a dashboard AND its DEFAULT pointer (COW path).

        Used by the copy-on-write flow: the pointer Put carries an
        ``attribute_not_exists(PK)`` condition so a concurrent COW race
        fails the whole transaction instead of double-creating.

        Args:
            tenant_id: Tenant identifier.
            user_id: User identifier (owner partition).
            dashboard: Business attributes; must include ``dashboard_id``.

        Raises:
            PointerExistsError: The DEFAULT pointer already exists — another
                request won the COW race.
        """
        now = utc_iso()
        pk = user_pk(tenant_id, user_id)
        dashboard_item: dict[str, Any] = {
            **dashboard,
            "PK": pk,
            "SK": _dashboard_sk(dashboard["dashboard_id"]),
            "entity_type": _PERSONAL_ENTITY_TYPE,
        }
        dashboard_item.setdefault("version", 1)
        dashboard_item.setdefault("created_at", now)
        dashboard_item.setdefault("updated_at", now)

        pointer_item: dict[str, Any] = {
            "PK": pk,
            "SK": _DEFAULT_SK,
            "entity_type": _POINTER_ENTITY_TYPE,
            "dashboard_id": dashboard["dashboard_id"],
            "updated_at": now,
        }

        shadow_item: dict[str, Any] = {
            k: v for k, v in dashboard_item.items() if k not in ("PK", "SK", "entity_type")
        }
        shadow_item["PK"] = pk
        shadow_item["SK"] = _DEFAULT_SHADOW_SK
        shadow_item["entity_type"] = _SHADOW_ENTITY_TYPE

        try:
            _get_client().transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": _marshal(dashboard_item),
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": _marshal(pointer_item),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": _marshal(shadow_item),
                        }
                    },
                ],
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                reasons = exc.response.get("CancellationReasons", [])
                pointer_failed = (
                    len(reasons) > 1 and reasons[1].get("Code") == "ConditionalCheckFailed"
                )
                if pointer_failed:
                    logger.info(
                        "COW pointer already exists — lost create race",
                        extra={"dashboard_id": dashboard.get("dashboard_id")},
                    )
                    raise PointerExistsError("Default pointer already exists for user") from exc
            raise

    # ------------------------------------------------------------------
    # Governing-update dismissal
    # ------------------------------------------------------------------

    def dismiss_update(
        self, tenant_id: str, user_id: str, dashboard_id: str, governing_version: int
    ) -> None:
        """Persist the governing version the user dismissed the banner at.

        Deliberately does NOT touch ``version`` or ``updated_at``:
        dismissal is UI state, not a content edit, so it must not trigger
        optimistic-concurrency conflicts for other sessions.

        When the dashboard is the current default, the dashboard and the
        DEFAULT#DASHBOARD shadow are updated in one TransactWriteItems
        conditioned on the pointer still targeting this dashboard, so the
        shadow's dismissal state cannot lag the dashboard's.
        """
        pk = user_pk(tenant_id, user_id)
        dashboard_update = {
            "TableName": self._table_name,
            "Key": self._dashboard_key(pk, dashboard_id),
            "UpdateExpression": "SET dismissed_governing_version = :v",
            "ExpressionAttributeValues": {":v": {"N": str(governing_version)}},
            "ConditionExpression": "attribute_exists(PK)",
        }

        last_exc: ClientError | None = None
        for _ in range(_POINTER_TXN_RETRIES):
            pointer_id = self.get_default_pointer(tenant_id, user_id)
            transact_items: list[dict[str, Any]] = [{"Update": dashboard_update}]
            if pointer_id == dashboard_id:
                transact_items.append(
                    {
                        "Update": {
                            "TableName": self._table_name,
                            "Key": self._shadow_key(pk),
                            "UpdateExpression": "SET dismissed_governing_version = :v",
                            "ExpressionAttributeValues": {":v": {"N": str(governing_version)}},
                            "ConditionExpression": "attribute_exists(PK)",
                        }
                    }
                )
                transact_items.append(self._pointer_targets(pk, dashboard_id))
            else:
                transact_items.append(self._pointer_does_not_target(pk, dashboard_id))

            try:
                _get_client().transact_write_items(TransactItems=transact_items)
                return
            except ClientError as exc:
                last_exc = exc
                if exc.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                reasons = exc.response.get("CancellationReasons", [])
                if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                    # The dashboard itself does not exist — not a pointer race.
                    raise
                # Pointer moved between read and commit — retry.
        raise last_exc

    # ------------------------------------------------------------------
    # Governing tiers
    # ------------------------------------------------------------------

    def get_tenant_standard(self, tenant_id: str) -> dict[str, Any] | None:
        """Get the tenant standard dashboard record, or None."""
        response = self._table.get_item(
            Key={"PK": _tenant_pk(tenant_id), "SK": _TENANT_STANDARD_SK},
        )
        item = response.get("Item")
        if not item:
            return None
        return strip_dynamo_keys(item, _EXTRA_KEYS)

    def get_platform_default(self) -> dict[str, Any] | None:
        """Get the platform default dashboard record, or None."""
        response = self._table.get_item(
            Key={"PK": _PLATFORM_PK, "SK": _PLATFORM_DEFAULT_SK},
        )
        item = response.get("Item")
        if not item:
            return None
        return strip_dynamo_keys(item, _EXTRA_KEYS)

    def put_tenant_standard(
        self,
        tenant_id: str,
        record: dict[str, Any],
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Write the tenant standard dashboard with version-conditional concurrency.

        On update, snapshots prior content to DASHBOARD#standard#v{n} and
        prunes history to the last 5 versions.

        Args:
            tenant_id: Tenant identifier.
            record: Business attributes (widgets, layouts, enforcement, etc.).
            expected_version: Current version for updates (None/0 for create).

        Returns:
            The written item, stripped of dynamo keys.

        Raises:
            VersionConflictError: Stale version or item already exists.
        """
        now = utc_iso()
        pk = _tenant_pk(tenant_id)
        is_create = expected_version is None or expected_version == 0

        new_version = 1 if is_create else (expected_version + 1)
        item: dict[str, Any] = {
            **record,
            "PK": pk,
            "SK": _TENANT_STANDARD_SK,
            "entity_type": _GOVERNANCE_ENTITY_TYPE,
            "tenant_id": tenant_id,
            "version": new_version,
            "updated_at": now,
        }
        if is_create:
            item.setdefault("created_at", now)
            try:
                self._table.put_item(Item=item, ConditionExpression=Attr("PK").not_exists())
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    raise VersionConflictError(
                        f"Tenant standard version conflict (expected {expected_version})"
                    ) from exc
                raise
        else:
            existing = self._table.get_item(Key={"PK": pk, "SK": _TENANT_STANDARD_SK}).get("Item")
            self._conditional_update_with_history(
                item,
                existing,
                _TENANT_STANDARD_HISTORY_PREFIX,
                expected_version,
                conflict_message=(
                    f"Tenant standard version conflict (expected {expected_version})"
                ),
            )

        self._prune_history(pk, _TENANT_STANDARD_HISTORY_PREFIX)
        return strip_dynamo_keys(item, _EXTRA_KEYS)

    def delete_tenant_standard(
        self, tenant_id: str, expected_version: int | None = None
    ) -> dict[str, Any] | None:
        """Delete the tenant standard, snapshotting exactly the version removed.

        History snapshot and delete are ONE ``TransactWriteItems`` and the delete
        is conditioned on ``version`` still being the one that was read (or the
        caller's ``expected_version``). The previous get → put-history →
        unconditional delete let an update commit N+1 between the read and the
        delete, then erased N+1 while history held only N. A crash can no
        longer leave history-without-delete either.

        Returns:
            The deleted item (stripped), or None if it didn't exist.

        Raises:
            VersionConflictError: the record changed since it was read, or the
                caller's ``expected_version`` is stale.
        """
        pk = _tenant_pk(tenant_id)
        existing = self._table.get_item(
            Key={"PK": pk, "SK": _TENANT_STANDARD_SK}, ConsistentRead=True
        ).get("Item")
        if not existing:
            return None

        current_version = int(existing.get("version", 1))
        if expected_version is not None and expected_version != current_version:
            raise VersionConflictError(
                f"Tenant standard version conflict (expected {expected_version})"
            )

        history = _history_item(pk, _TENANT_STANDARD_HISTORY_PREFIX, current_version, existing)
        try:
            _get_client().transact_write_items(
                TransactItems=[
                    {
                        "Delete": {
                            "TableName": self._table_name,
                            "Key": _marshal({"PK": pk, "SK": _TENANT_STANDARD_SK}),
                            # ``version`` is a DynamoDB reserved word.
                            "ConditionExpression": "#v = :expected",
                            "ExpressionAttributeNames": {"#v": "version"},
                            "ExpressionAttributeValues": {":expected": {"N": str(current_version)}},
                        }
                    },
                    {"Put": {"TableName": self._table_name, "Item": _marshal(history)}},
                ],
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                reasons = exc.response.get("CancellationReasons", [])
                if any(r.get("Code") == "ConditionalCheckFailed" for r in reasons):
                    raise VersionConflictError(
                        f"Tenant standard version conflict (expected {current_version})"
                    ) from exc
            raise
        self._prune_history(pk, _TENANT_STANDARD_HISTORY_PREFIX)
        return strip_dynamo_keys(existing, _EXTRA_KEYS)

    def list_tenant_standard_versions(self, tenant_id: str) -> list[dict[str, Any]]:
        """List tenant standard history records, newest first (capped 5)."""
        items = self._query_history(_tenant_pk(tenant_id), _TENANT_STANDARD_HISTORY_PREFIX)
        return [strip_dynamo_keys(item, _EXTRA_KEYS) for item in items[:_HISTORY_CAP]]

    def put_platform_default(
        self,
        record: dict[str, Any],
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Write the platform default dashboard with version-conditional concurrency.

        On update, snapshots prior content to DASHBOARD#default#v{n} and
        prunes history to the last 5 versions.
        """
        now = utc_iso()
        is_create = expected_version is None or expected_version == 0

        new_version = 1 if is_create else (expected_version + 1)
        item: dict[str, Any] = {
            **record,
            "PK": _PLATFORM_PK,
            "SK": _PLATFORM_DEFAULT_SK,
            "entity_type": _GOVERNANCE_ENTITY_TYPE,
            "version": new_version,
            "updated_at": now,
        }
        if is_create:
            item.setdefault("created_at", now)
            try:
                self._table.put_item(Item=item, ConditionExpression=Attr("PK").not_exists())
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    raise VersionConflictError(
                        f"Platform default version conflict (expected {expected_version})"
                    ) from exc
                raise
        else:
            existing = self._table.get_item(
                Key={"PK": _PLATFORM_PK, "SK": _PLATFORM_DEFAULT_SK}
            ).get("Item")
            self._conditional_update_with_history(
                item,
                existing,
                _PLATFORM_DEFAULT_HISTORY_PREFIX,
                expected_version,
                conflict_message=(
                    f"Platform default version conflict (expected {expected_version})"
                ),
            )

        self._prune_history(_PLATFORM_PK, _PLATFORM_DEFAULT_HISTORY_PREFIX)
        return strip_dynamo_keys(item, _EXTRA_KEYS)

    def list_platform_default_versions(self) -> list[dict[str, Any]]:
        """List platform default history records, newest first (capped 5)."""
        items = self._query_history(_PLATFORM_PK, _PLATFORM_DEFAULT_HISTORY_PREFIX)
        return [strip_dynamo_keys(item, _EXTRA_KEYS) for item in items[:_HISTORY_CAP]]

    # ------------------------------------------------------------------
    # Widget definitions
    # ------------------------------------------------------------------

    def get_widget_definition(self, widget_type: str) -> dict[str, Any] | None:
        """Get a single widget definition, or None."""
        response = self._table.get_item(
            Key={"PK": _PLATFORM_PK, "SK": f"{_WIDGETDEF_SK_PREFIX}{widget_type}"},
        )
        item = response.get("Item")
        if not item:
            return None
        return strip_dynamo_keys(item, _EXTRA_KEYS)

    def list_widget_definitions(self) -> list[dict[str, Any]]:
        """List all widget definition records in the PLATFORM partition."""
        response = self._table.query(
            KeyConditionExpression=(
                Key("PK").eq(_PLATFORM_PK) & Key("SK").begins_with(_WIDGETDEF_SK_PREFIX)
            ),
        )
        return [strip_dynamo_keys(item, _EXTRA_KEYS) for item in response.get("Items", [])]

    def put_widget_definition(self, widget_type: str, record: dict[str, Any]) -> dict[str, Any]:
        """Write (create/replace) a widget definition."""
        now = utc_iso()
        item: dict[str, Any] = {
            **record,
            "PK": _PLATFORM_PK,
            "SK": f"{_WIDGETDEF_SK_PREFIX}{widget_type}",
            "entity_type": _WIDGETDEF_ENTITY_TYPE,
            "type": widget_type,
            "updated_at": now,
        }
        item.setdefault("created_at", now)
        self._table.put_item(Item=item)
        return strip_dynamo_keys(item, _EXTRA_KEYS)

    # ------------------------------------------------------------------
    # History internals
    # ------------------------------------------------------------------

    def _conditional_update_with_history(
        self,
        item: dict[str, Any],
        existing: dict[str, Any] | None,
        history_prefix: str,
        expected_version: int,
        conflict_message: str,
    ) -> None:
        """Atomically write a governance update and its history snapshot.

        The new record put and the history snapshot put run in a single
        TransactWriteItems conditioned on ``version = expected_version``, so
        a stale write fails the whole transaction — history is never
        mutated by a request that returns 409.

        Raises:
            VersionConflictError: The current version does not match
                ``expected_version`` (or the record does not exist).
        """
        if existing is None:
            raise VersionConflictError(conflict_message)

        history = _history_item(
            item["PK"], history_prefix, int(existing.get("version", 1)), existing
        )
        try:
            _get_client().transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": _marshal(item),
                            # ``version`` is a DynamoDB reserved word.
                            "ConditionExpression": "#v = :expected",
                            "ExpressionAttributeNames": {"#v": "version"},
                            "ExpressionAttributeValues": {
                                ":expected": {"N": str(expected_version)}
                            },
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": _marshal(history),
                        }
                    },
                ],
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                reasons = exc.response.get("CancellationReasons", [])
                if any(r.get("Code") == "ConditionalCheckFailed" for r in reasons):
                    raise VersionConflictError(conflict_message) from exc
            raise

    def _snapshot_history(
        self, pk: str, history_prefix: str, version: int, item: dict[str, Any]
    ) -> None:
        """Snapshot an item to a versioned history record."""
        self._table.put_item(Item=_history_item(pk, history_prefix, version, item))

    def _query_history(self, pk: str, history_prefix: str) -> list[dict[str, Any]]:
        """Return all history records for a governance item, newest first.

        The SK stores the version as ``...#v{n}`` so DynamoDB string ordering
        misplaces multi-digit versions (v9 > v10) — sort numerically by
        ``snapshot_version`` instead.
        """
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": (Key("PK").eq(pk) & Key("SK").begins_with(history_prefix)),
        }
        while True:
            response = self._table.query(**kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        items.sort(key=lambda i: int(i.get("snapshot_version", 0)), reverse=True)
        return items

    def _prune_history(self, pk: str, history_prefix: str) -> None:
        """Delete history records beyond the cap (keep the 5 highest versions)."""
        items = self._query_history(pk, history_prefix)
        for item in items[_HISTORY_CAP:]:
            self._table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})

    # ------------------------------------------------------------------
    # Active-dashboard resolution
    # ------------------------------------------------------------------

    def resolve_batch(self, tenant_id: str, user_id: str) -> dict[str, dict[str, Any] | None]:
        """Fetch everything needed to resolve the active dashboard (≤4 point reads).

        A single BatchGetItem fetches the pointer, the personal-default shadow
        (DEFAULT#DASHBOARD), tenant standard, and platform default — all in one
        round trip with no follow-up GetItem.

        Returns:
            Dict with keys ``pointer``, ``personal``, ``tenant_standard``,
            ``platform_default`` — each a stripped item dict or None.
        """
        pk = user_pk(tenant_id, user_id)
        keys = [
            {"PK": pk, "SK": _DEFAULT_SK},
            {"PK": pk, "SK": _DEFAULT_SHADOW_SK},
            {"PK": _tenant_pk(tenant_id), "SK": _TENANT_STANDARD_SK},
            {"PK": _PLATFORM_PK, "SK": _PLATFORM_DEFAULT_SK},
        ]
        items = batch_get(self._table, keys)

        by_key = {(item.get("PK"), item.get("SK")): item for item in items}
        pointer_raw = by_key.get((pk, _DEFAULT_SK))
        shadow_raw = by_key.get((pk, _DEFAULT_SHADOW_SK))
        tenant_standard = by_key.get((_tenant_pk(tenant_id), _TENANT_STANDARD_SK))
        platform_default = by_key.get((_PLATFORM_PK, _PLATFORM_DEFAULT_SK))

        return {
            "pointer": strip_dynamo_keys(pointer_raw, _EXTRA_KEYS) if pointer_raw else None,
            "personal": strip_dynamo_keys(shadow_raw, _EXTRA_KEYS) if shadow_raw else None,
            "tenant_standard": (
                strip_dynamo_keys(tenant_standard, _EXTRA_KEYS) if tenant_standard else None
            ),
            "platform_default": (
                strip_dynamo_keys(platform_default, _EXTRA_KEYS) if platform_default else None
            ),
        }
