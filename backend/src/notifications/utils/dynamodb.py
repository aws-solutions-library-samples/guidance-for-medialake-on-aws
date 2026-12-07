"""
DynamoDB Repository Classes

Repository classes for notification entities. Writes and reads use pure
snake_case business-attribute keys — DynamoDB structural keys (``PK``,
``SK``, ``GSI1PK``, ``GSI1SK``) remain UPPERCASE per the standard
single-table pattern.

, Properties 1-5**
"""

import base64
import contextlib
import json
import logging
from datetime import datetime, timedelta
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer

from config import Config
from models import Notification, NotificationPreferences, Subscription, SubscriptionTopic

logger = logging.getLogger(__name__)


def _serializer():
    """Serialize a plain item for the low-level client (TransactWriteItems)."""
    ts = TypeSerializer()
    return lambda item: {k: ts.serialize(v) for k, v in item.items()}


def _scoped_user_pk(tenant_id: str, user_id: str) -> str:
    """Tenant-scoped user partition key: ``TENANT#{tenant}#USER#{user}``.

    The partition key for every persistent per-user row (notifications,
    preferences, subscriptions) carries the tenant so one user id can never
    address another tenant's partition (ML-001). Fail CLOSED: a missing tenant
    or user is a programming error (a write/read that forgot to thread tenant),
    never a silently unscoped ``USER#{id}`` row.
    """
    if not tenant_id:
        raise ValueError("tenant_id is required to build a user partition key")
    if not user_id:
        raise ValueError("user_id is required to build a user partition key")
    return f"TENANT#{tenant_id}#USER#{user_id}"


def generate_notification_keys(
    tenant_id: str, user_id: str, timestamp: str, notification_id: str
) -> tuple[str, str]:
    return (_scoped_user_pk(tenant_id, user_id), f"NOTIF#{timestamp}#{notification_id}")


def generate_claim_keys(tenant_id: str, user_id: str, notification_id: str) -> tuple[str, str]:
    """PK/SK for the idempotency claim that shadows a notification row.

    The claim lives in the SAME partition as the row and is keyed by the
    deterministic notification id. It does two jobs: (1) it is the row's
    id→SK index, so a lookup by id is one GetItem instead of a filtered scan;
    (2) it outlives the visible row — a hard dismiss deletes the ``NOTIF#`` row
    but NOT the claim, so a late redrive inside the claim's TTL cannot recreate
    a notification the user already removed.
    """
    return (_scoped_user_pk(tenant_id, user_id), f"CLAIM#{notification_id}")


def generate_preferences_keys(tenant_id: str, user_id: str) -> tuple[str, str]:
    return (_scoped_user_pk(tenant_id, user_id), "PREF#notifications")


def generate_subscription_keys(tenant_id: str, user_id: str, topic: str) -> tuple[str, str]:
    return (_scoped_user_pk(tenant_id, user_id), f"SUB#{topic}")


def generate_subscription_gsi1_keys(tenant_id: str, topic: str, user_id: str) -> tuple[str, str]:
    """Generate GSI1 keys for a subscription row.

    GSI1 is overloaded across the notifications table; subscriptions use
    a tenant-scoped topic partition so a single ``Query`` returns every
    subscriber for a topic broadcast.

    Args:
        tenant_id: Tenant ID (scopes the topic broadcast)
        topic: Subscription topic value
        user_id: Subscribed user ID

    Returns:
        Tuple of (GSI1PK, GSI1SK)
    """
    return (f"TENANT#{tenant_id}#TOPIC#{topic}", f"USER#{user_id}")


class NotificationRepository:
    """Repository for notification CRUD operations."""

    def __init__(self, table_name: str | None = None):
        self.table_name = table_name or Config.TABLE_NAME
        self._table = None

    @property
    def table(self):
        if self._table is None:
            self._table = boto3.resource("dynamodb").Table(self.table_name)
        return self._table

    @property
    def _client(self):
        """Low-level client for TransactWriteItems (no resource type-transform)."""
        if getattr(self, "_raw_client", None) is None:
            self._raw_client = boto3.client("dynamodb")
        return self._raw_client

    def create(self, notification: Notification) -> bool:
        """Create a notification exactly once.

        Writes the ``NOTIF#`` row and its ``CLAIM#`` shadow in ONE transaction,
        both conditioned on ``attribute_not_exists``. Because the notification id
        is deterministic (``models.effect_key``), a retry, redrive or replay of the
        same source event for the same recipient hits the condition and is a
        no-op — the caller gets ``False`` and must NOT push a second realtime
        toast. A concurrent duplicate loses the transaction the same way.

        Returns:
            ``True`` if this call created the notification, ``False`` if an
            identical effect already existed (including a dismissed one whose
            claim is still live).

        **Notification TTL Calculation**
        """
        pk, sk = generate_notification_keys(
            notification.tenant_id,
            notification.user_id,
            notification.timestamp,
            notification.notification_id,
        )
        claim_pk, claim_sk = generate_claim_keys(
            notification.tenant_id, notification.user_id, notification.notification_id
        )

        now = datetime.utcnow()
        ttl = int((now + timedelta(days=Config.TTL_DAYS)).timestamp())
        # The claim must outlive every path that could re-deliver the source
        # event: main-queue retention, DLQ retention and any replay window. It is
        # therefore kept longer than the visible row.
        claim_ttl = int((now + timedelta(days=Config.CLAIM_TTL_DAYS)).timestamp())

        item: dict[str, Any] = {
            "PK": pk,
            "SK": sk,
            "GSI1PK": f"TYPE#{notification.type.value}",
            "GSI1SK": f"TS#{notification.timestamp}",
            "notification_id": notification.notification_id,
            "tenant_id": notification.tenant_id,
            "user_id": notification.user_id,
            "type": notification.type.value,
            "title": notification.title,
            "body": notification.body,
            "read": notification.read,
            "priority": notification.priority.value,
            "timestamp": notification.timestamp,
            "ttl": ttl,
        }

        if notification.action_url:
            item["action_url"] = notification.action_url
        if notification.metadata:
            item["metadata"] = notification.metadata
        if notification.group_key:
            item["group_key"] = notification.group_key
        if notification.severity:
            item["severity"] = (
                notification.severity.value
                if hasattr(notification.severity, "value")
                else notification.severity
            )
        if notification.actions:
            item["actions"] = [
                a.model_dump(mode="json", exclude_none=True) for a in notification.actions
            ]

        claim: dict[str, Any] = {
            "PK": claim_pk,
            "SK": claim_sk,
            "notification_id": notification.notification_id,
            # The row's SK, so get_notification is a GetItem on the claim then
            # a GetItem on the row — no filtered scan.
            "row_sk": sk,
            "ttl": claim_ttl,
        }

        # A plain low-level client: ``table.meta.client`` applies the resource's
        # type-transform layer and would double-wrap the pre-serialized items.
        client = self._client
        serializer = _serializer()
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self.table_name,
                            "Item": serializer(claim),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": self.table_name,
                            "Item": serializer(item),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            reasons = [r.get("Code") for r in (exc.response.get("CancellationReasons") or [])]
            if "ConditionalCheckFailed" in reasons:
                logger.info(
                    "Notification effect already applied; skipping duplicate",
                    extra={"PK": pk, "notification_id": notification.notification_id},
                )
                return False
            raise
        return True

    def list_notifications(
        self, tenant_id: str, user_id: str, filters: dict[str, Any]
    ) -> dict[str, Any]:
        """List notifications for a user with filtering and pagination.

        **Notification List Ordering**

        Returns a dict with ``items`` (list of notification dicts with
        snake_case keys) and ``next_cursor``. Callers at the API boundary
        are responsible for emitting camelCase on the wire.
        """
        pk = _scoped_user_pk(tenant_id, user_id)
        page_size = filters.get("limit", 50)

        filter_expressions = []
        if filters.get("read") is not None:
            filter_expressions.append(Attr("read").eq(filters["read"]))
        if filters.get("type"):
            filter_expressions.append(Attr("type").eq(filters["type"]))
        # Exclude soft-dismissed rows (WST-5). ``attribute_not_exists`` keeps
        # already-stored items (no ``dismissed`` attribute) visible; only rows
        # explicitly marked ``dismissed = true`` are hidden.
        filter_expressions.append(Attr("dismissed").not_exists() | Attr("dismissed").eq(False))
        combined = filter_expressions[0]
        for expr in filter_expressions[1:]:
            combined = combined & expr

        start_key: dict[str, Any] | None = None
        if filters.get("cursor"):
            start_key = json.loads(base64.b64decode(filters["cursor"]))

        # DynamoDB applies ``Limit`` BEFORE the ``FilterExpression``, so a single
        # query can return FEWER than ``page_size`` matches (or zero) even when
        # many matching rows exist deeper in the partition — e.g. when the newest
        # rows are all dismissed. Accumulate matches across pages until we have a
        # full page or run out of rows, bounded so one request can never scan an
        # unbounded partition.
        #
        # The continuation cursor is set to the keys of the LAST ITEM WE RETURN,
        # not to the final query's ``LastEvaluatedKey``. The old code returned the
        # evaluated-position key, which sat PAST any rows trimmed off the end of
        # an over-filled accumulator — so those trimmed-but-visible rows were
        # skipped on the next page (and lost entirely when the partition happened
        # to end on that query). Cutting the cursor at an item boundary makes
        # paging exact: every visible row is returned once.
        matched: list[dict[str, Any]] = []
        next_cursor: str | None = None
        iterations = 0
        max_iterations = 50
        while len(matched) < page_size:
            iterations += 1
            query_params: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("NOTIF#"),
                "ScanIndexForward": False,  # Newest first
                # Ask only for what is still needed so a full accumulator never
                # over-reads; the item-boundary cursor below stays correct either way.
                "Limit": page_size - len(matched),
                "FilterExpression": combined,
            }
            if start_key:
                query_params["ExclusiveStartKey"] = start_key
            response = self.table.query(**query_params)
            matched.extend(response.get("Items", []))
            start_key = response.get("LastEvaluatedKey")
            if not start_key:
                break
            if iterations >= max_iterations:
                # Bound the work per request. More rows may remain; the cursor
                # below (the query's resume key) lets the client continue.
                break

        if len(matched) >= page_size:
            # Full page: trim and resume just past the last item actually returned.
            matched = matched[:page_size]
            last = matched[-1]
            next_cursor = base64.b64encode(
                json.dumps({"PK": last["PK"], "SK": last["SK"]}).encode()
            ).decode()
        elif start_key:
            # Short page because the iteration bound was hit, not because the
            # partition ended — resume from the query cursor so no row is skipped.
            next_cursor = base64.b64encode(json.dumps(start_key).encode()).decode()

        # Deserialize row-by-row and skip anything that fails validation rather
        # than failing the WHOLE list (one malformed row — e.g. a partial "ghost"
        # row, or a future notification type an older reader does not know — used
        # to 400 the entire endpoint for that user). Log the structural keys only,
        # never the row contents.
        notifications: list[dict[str, Any]] = []
        for item in matched:
            try:
                notifications.append(
                    Notification.model_validate(item).model_dump(mode="json", exclude_none=True)
                )
            except Exception:  # noqa: BLE001 — a bad row must not fail the page
                logger.warning(
                    "Skipping unreadable notification row",
                    extra={"PK": item.get("PK"), "SK": item.get("SK")},
                )

        result: dict[str, Any] = {
            "items": notifications,
            "next_cursor": next_cursor,
        }
        return result

    def get_unread_count(self, tenant_id: str, user_id: str) -> int:
        """Get count of unread notifications."""
        pk = _scoped_user_pk(tenant_id, user_id)

        # Paginate: a single Query page is capped at 1 MB of EVALUATED
        # items, so a long history silently under-counted the badge.
        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("NOTIF#"),
            "FilterExpression": (
                Attr("read").eq(False)
                & (Attr("dismissed").not_exists() | Attr("dismissed").eq(False))
            ),
            "Select": "COUNT",
        }
        total = 0
        while True:
            response = self.table.query(**params)
            total += int(response.get("Count", 0) or 0)
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return total
            params["ExclusiveStartKey"] = last_key

    def get_summary(self, tenant_id: str, user_id: str) -> dict[str, Any]:
        """Return counts for the notification-center tabs.

        Scans the user's non-dismissed notifications and tallies total + unread
        overall and per severity (deriving severity for legacy rows). Feeds the
        All / Critical / Warnings / Success tab counts. Paginates so a large
        history is fully counted.
        """
        from models import derive_severity  # local import to avoid cycles

        pk = _scoped_user_pk(tenant_id, user_id)
        by_severity: dict[str, int] = {"critical": 0, "warning": 0, "success": 0, "info": 0}
        by_severity_unread: dict[str, int] = {"critical": 0, "warning": 0, "success": 0, "info": 0}
        total = 0
        unread = 0

        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("NOTIF#"),
            "FilterExpression": Attr("dismissed").not_exists() | Attr("dismissed").eq(False),
            "ProjectionExpression": "severity, #t, priority, #r",
            "ExpressionAttributeNames": {"#t": "type", "#r": "read"},
        }
        while True:
            resp = self.table.query(**params)
            for item in resp.get("Items", []):
                sev = item.get("severity") or str(
                    derive_severity(item.get("type", ""), item.get("priority", "normal"))
                )
                if sev not in by_severity:
                    sev = "info"
                total += 1
                by_severity[sev] += 1
                if item.get("read") is False:
                    unread += 1
                    by_severity_unread[sev] += 1
            if "LastEvaluatedKey" in resp:
                params["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
            else:
                break

        return {
            "total": total,
            "unread": unread,
            "by_severity": by_severity,
            "by_severity_unread": by_severity_unread,
        }

    def mark_as_read(self, tenant_id: str, user_id: str, notification_id: str) -> bool:
        """Mark a single notification as read.

        Returns ``True`` when the caller's notification exists (already-read counts:
        marking it read again is an idempotent success) and ``False`` when there is
        no such notification in the caller's inbox — unknown id, another user's
        notification, or one dismissed (hard or soft) — so the route can say so
        instead of reporting a write that did not happen.

        **Mark As Read Decrements Count**
        """
        # Find the notification via the paginated lookup (a Limit=1 query would
        # miss any non-newest row and silently fail to mark it read).
        item = self.get_notification(tenant_id, user_id, notification_id)
        if not item or item.get("dismissed"):
            return False

        # Condition on existence so a row deleted between the lookup above and
        # this write is NOT re-created as a partial "ghost" item (an UpdateItem
        # with no condition inserts when the key is absent). A failed condition
        # means the row went away under us: not found.
        try:
            self.table.update_item(
                Key={"PK": item["PK"], "SK": item["SK"]},
                UpdateExpression="SET #read = :read",
                ExpressionAttributeNames={"#read": "read"},
                ExpressionAttributeValues={":read": True},
                ConditionExpression="attribute_exists(PK)",
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def mark_all_as_read(self, tenant_id: str, user_id: str) -> None:
        """Mark all notifications as read for a user."""
        pk = _scoped_user_pk(tenant_id, user_id)

        # Paginate: one page left every unread row past 1 MB untouched,
        # so "mark all" was not "all". Collect keys first, then update, so the
        # updates never race the cursor.
        params: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("NOTIF#"),
            "FilterExpression": Attr("read").eq(False),
            "ProjectionExpression": "PK, SK",
        }
        keys: list[dict[str, Any]] = []
        while True:
            response = self.table.query(**params)
            keys.extend({"PK": item["PK"], "SK": item["SK"]} for item in response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            params["ExclusiveStartKey"] = last_key

        for key in keys:
            # Existence-conditioned so a row deleted during this serial sweep is
            # not resurrected as a ghost item (see mark_as_read).
            with contextlib.suppress(
                self.table.meta.client.exceptions.ConditionalCheckFailedException
            ):
                self.table.update_item(
                    Key=key,
                    UpdateExpression="SET #read = :read",
                    ExpressionAttributeNames={"#read": "read"},
                    ExpressionAttributeValues={":read": True},
                    ConditionExpression="attribute_exists(PK)",
                )

    def get_notification(
        self, tenant_id: str, user_id: str, notification_id: str
    ) -> dict[str, Any] | None:
        """Fetch a single notification for a user by id (raw item dict), or None.

        Two point reads: the ``CLAIM#`` shadow gives the row's SK, then the row
        itself. No filtered range scan (ML-010). A claim whose row is gone (hard
        dismissed) correctly resolves to ``None``.
        """
        claim_pk, claim_sk = generate_claim_keys(tenant_id, user_id, notification_id)
        claim = self.table.get_item(Key={"PK": claim_pk, "SK": claim_sk}).get("Item")
        if not claim or not claim.get("row_sk"):
            return None
        return self.table.get_item(Key={"PK": claim_pk, "SK": claim["row_sk"]}).get("Item")

    def dismiss(self, tenant_id: str, user_id: str, notification_id: str) -> bool:
        """Dismiss a notification.

        Returns ``True`` when a notification in the caller's inbox was dismissed and
        ``False`` when there was none to dismiss — unknown id, another user's, or
        already dismissed — so the route can answer 404 rather than a 204 for a
        delete that did not happen.

        Hard delete by default. When ``Config.SOFT_DISMISS`` is enabled, mark the
        row ``dismissed`` with a ``dismissed_at`` timestamp instead (retained for
        audit); list/unread-count exclude dismissed rows.

        **Dismiss Removes Notification**
        """

        # Locate the row via the paginated lookup — a Limit=1 query here would
        # only see the newest row and silently fail to dismiss older ones.
        item = self.get_notification(tenant_id, user_id, notification_id)
        if not item or item.get("dismissed"):
            return False

        key = {"PK": item["PK"], "SK": item["SK"]}
        failed = self.table.meta.client.exceptions.ConditionalCheckFailedException
        try:
            if Config.SOFT_DISMISS:
                # Conditioned on the row existing and not yet dismissed, so a
                # concurrently deleted row is not recreated as a ghost item and two
                # racing dismisses report one success, not two.
                self.table.update_item(
                    Key=key,
                    UpdateExpression="SET dismissed = :d, dismissed_at = :ts",
                    ExpressionAttributeValues={
                        ":d": True,
                        ":ts": datetime.utcnow().isoformat(),
                        ":false": False,
                    },
                    ConditionExpression=(
                        "attribute_exists(PK) AND "
                        "(attribute_not_exists(dismissed) OR dismissed = :false)"
                    ),
                )
            else:
                # Conditioned so the second of two racing deletes reports not-found.
                self.table.delete_item(Key=key, ConditionExpression="attribute_exists(PK)")
        except failed:
            return False
        return True

    def dismiss_all(self, tenant_id: str, user_id: str, through: str | None = None) -> int:
        """Dismiss all of a user's notifications (Clear All).

        Applies the same per-row semantics as :meth:`dismiss`: hard delete by
        default, or mark ``dismissed`` when ``Config.SOFT_DISMISS`` is enabled.
        Already soft-dismissed rows are skipped so the sweep is idempotent.
        Returns the number of rows affected.

        ``through`` (an ISO-8601 timestamp) bounds the sweep to notifications at or
        before it. The UI clears what the user saw and commits after an undo
        window, so without a bound a notification arriving in that window would be
        cleared unseen.

        **Dismiss Removes Notification**
        """
        pk = _scoped_user_pk(tenant_id, user_id)
        # SK is NOTIF#{timestamp}#{id}: a range bound on the key, not a filter. "~"
        # sorts after every id character, so the bound includes the given instant.
        key_condition = (
            Key("PK").eq(pk) & Key("SK").between("NOTIF#", f"NOTIF#{through}#~")
            if through
            else Key("PK").eq(pk) & Key("SK").begins_with("NOTIF#")
        )

        # Exclude rows already soft-dismissed so repeated Clear All is a no-op
        # for them (hard-delete mode has nothing left to skip).
        response = self.table.query(
            KeyConditionExpression=key_condition,
            FilterExpression=Attr("dismissed").ne(True),
            ProjectionExpression="PK, SK",
        )

        items = response.get("Items", [])
        # Paginate through all matching rows (a user can accumulate many).
        while "LastEvaluatedKey" in response:
            response = self.table.query(
                KeyConditionExpression=key_condition,
                FilterExpression=Attr("dismissed").ne(True),
                ProjectionExpression="PK, SK",
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            items.extend(response.get("Items", []))

        count = 0
        for item in items:
            if Config.SOFT_DISMISS:
                # Existence-conditioned so a concurrently hard-deleted row is not
                # recreated as a ghost item (see mark_as_read).
                with contextlib.suppress(
                    self.table.meta.client.exceptions.ConditionalCheckFailedException
                ):
                    self.table.update_item(
                        Key={"PK": item["PK"], "SK": item["SK"]},
                        UpdateExpression="SET dismissed = :d, dismissed_at = :ts",
                        ExpressionAttributeValues={
                            ":d": True,
                            ":ts": datetime.utcnow().isoformat(),
                        },
                        ConditionExpression="attribute_exists(PK)",
                    )
            else:
                self.table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
            count += 1

        return count


class PreferencesRepository:
    """Repository for user notification preferences."""

    def __init__(self, table_name: str | None = None):
        self.table_name = table_name or Config.TABLE_NAME
        self._table = None

    @property
    def table(self):
        if self._table is None:
            self._table = boto3.resource("dynamodb").Table(self.table_name)
        return self._table

    def get_preferences(self, tenant_id: str, user_id: str) -> NotificationPreferences:
        """Get user notification preferences.

        Returns default preferences if none exist.

        **User Preference Filtering**
        """
        pk, sk = generate_preferences_keys(tenant_id, user_id)

        response = self.table.get_item(Key={"PK": pk, "SK": sk})

        if "Item" in response:
            return NotificationPreferences.model_validate(response["Item"])

        # Return default preferences (all enabled)
        return NotificationPreferences.default(tenant_id, user_id)

    def save_preferences(self, preferences: NotificationPreferences) -> None:
        """Save user notification preferences."""
        pk, sk = generate_preferences_keys(preferences.tenant_id, preferences.user_id)

        # model_dump emits snake_case keys verbatim; InternalModel has no
        # alias generator, so there is no camelCase leakage.
        item: dict[str, Any] = {
            "PK": pk,
            "SK": sk,
            **preferences.model_dump(mode="json"),
        }

        self.table.put_item(Item=item)


class SubscriptionRepository:
    """Repository for user → topic subscriptions.

    Subscriptions are stored alongside notifications in the same DDB
    table using ``USER#{user_id}`` partitions and ``SUB#{topic}`` sort
    keys. ``GSI1`` is overloaded for the reverse lookup
    (``TENANT#{tid}#TOPIC#{topic}`` → list of subscribers) which the
    pipeline-notifications bridge queries on every fan-out.

    """

    def __init__(self, table_name: str | None = None):
        self.table_name = table_name or Config.TABLE_NAME
        self._table = None

    @property
    def table(self):
        if self._table is None:
            self._table = boto3.resource("dynamodb").Table(self.table_name)
        return self._table

    def subscribe(
        self, user_id: str, tenant_id: str, topic: SubscriptionTopic | str
    ) -> Subscription:
        """Idempotently create a subscription.

        Re-subscribing leaves the existing row's ``created_at`` intact
        and is a no-op from the caller's point of view.
        """
        topic_value = topic.value if isinstance(topic, SubscriptionTopic) else str(topic)
        pk, sk = generate_subscription_keys(tenant_id, user_id, topic_value)
        gsi1pk, gsi1sk = generate_subscription_gsi1_keys(tenant_id, topic_value, user_id)
        now = datetime.utcnow().isoformat()

        # Conditional put preserves the original created_at on re-subscribe;
        # ConditionalCheckFailed means the row already exists, which is
        # the idempotent no-op we want.
        with contextlib.suppress(self.table.meta.client.exceptions.ConditionalCheckFailedException):
            self.table.put_item(
                Item={
                    "PK": pk,
                    "SK": sk,
                    "GSI1PK": gsi1pk,
                    "GSI1SK": gsi1sk,
                    "user_id": user_id,
                    "tenant_id": tenant_id,
                    "topic": topic_value,
                    "created_at": now,
                },
                ConditionExpression="attribute_not_exists(PK)",
            )

        # Always re-read so callers see the canonical row (with the
        # original created_at on a re-subscribe).
        return self.get(tenant_id, user_id, topic_value) or Subscription(
            user_id=user_id,
            tenant_id=tenant_id,
            topic=SubscriptionTopic(topic_value),
            created_at=now,
        )

    def unsubscribe(self, tenant_id: str, user_id: str, topic: SubscriptionTopic | str) -> bool:
        """Remove a subscription. Returns True when a row was deleted."""
        topic_value = topic.value if isinstance(topic, SubscriptionTopic) else str(topic)
        pk, sk = generate_subscription_keys(tenant_id, user_id, topic_value)
        response = self.table.delete_item(
            Key={"PK": pk, "SK": sk},
            ReturnValues="ALL_OLD",
        )
        return bool(response.get("Attributes"))

    def get(
        self, tenant_id: str, user_id: str, topic: SubscriptionTopic | str
    ) -> Subscription | None:
        """Return a single subscription, or None when absent."""
        topic_value = topic.value if isinstance(topic, SubscriptionTopic) else str(topic)
        pk, sk = generate_subscription_keys(tenant_id, user_id, topic_value)
        response = self.table.get_item(Key={"PK": pk, "SK": sk})
        item = response.get("Item")
        if not item:
            return None
        return Subscription.model_validate(item)

    def list_for_user(self, tenant_id: str, user_id: str) -> list[Subscription]:
        """Return every subscription for a user."""
        pk = _scoped_user_pk(tenant_id, user_id)
        response = self.table.query(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("SUB#"),
        )
        return [Subscription.model_validate(item) for item in response.get("Items", [])]

    def list_subscribers(self, tenant_id: str, topic: SubscriptionTopic | str) -> list[str]:
        """Return user IDs subscribed to a topic within a tenant.

        Used by the pipeline-notifications bridge on every fan-out.
        Pages through GSI1 transparently and returns deduplicated user
        IDs in insertion order.
        """
        topic_value = topic.value if isinstance(topic, SubscriptionTopic) else str(topic)
        pk = f"TENANT#{tenant_id}#TOPIC#{topic_value}"

        user_ids: list[str] = []
        seen: set[str] = set()
        last_evaluated_key: dict[str, Any] | None = None

        while True:
            kwargs: dict[str, Any] = {
                "IndexName": "TypeIndex",
                "KeyConditionExpression": Key("GSI1PK").eq(pk),
                "ProjectionExpression": "user_id",
            }
            if last_evaluated_key:
                kwargs["ExclusiveStartKey"] = last_evaluated_key

            response = self.table.query(**kwargs)
            for item in response.get("Items", []):
                uid = item.get("user_id")
                if uid and uid not in seen:
                    seen.add(uid)
                    user_ids.append(uid)

            last_evaluated_key = response.get("LastEvaluatedKey")
            if not last_evaluated_key:
                break

        return user_ids
