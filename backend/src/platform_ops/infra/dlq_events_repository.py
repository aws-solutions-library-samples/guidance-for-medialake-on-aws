"""DynamoDB persistence for the platform failed-message store.

Two methods carry the whole design, and both are ported from
``connectors/api/repository.py`` where they were proven before this store existed.
Neither is obvious, and getting either wrong turns a recovery tool into a hazard:

**Converging upsert.** Two writers reach the same item — the escalator seeing a
redelivery, and (later) a worker recording a terminal failure directly. A plain
``put_item`` would clobber ``first_seen_at``, reset ``status`` to pending after an
operator discarded it, and throw away ``retry_history``. The connectors redrive
worker did exactly that. So identity and creation fields are written with
``if_not_exists``, mutable fields refresh, and ``attempt_count`` /
``retry_history`` accumulate. The result is one row per real problem with an honest
attempt count.

**Guarded transition.** The status change is conditional on the *current* stored
status being one from which the target is legal. That is what stops a replay racing
a discard, and stops one item being replayed twice concurrently — the two failure
modes that make a bulk replay button dangerous. A lost race returns ``None`` rather
than raising, because to the caller it is not an error: somebody else got there
first, and the right response is to report "skipped", not to fail the batch.

**One thing this store must do that the connectors original did not.** ``GSI1PK``
embeds the status (``STATUS#pending``) so the inbox can query one status without a
filter scan. That means a status transition has to *rewrite* ``GSI1PK`` in the
same update, or the index keeps serving the item under its old status forever —
and a discarded item would keep appearing in the pending inbox with no error
anywhere. :meth:`transition` does both writes atomically.

**The status index spans tenants.** The inbox is the platform plane's view, so its
default query is "everything pending, oldest first", whatever tenant it belongs to.
A tenant scope is a filter on that, never the partition: when it was the partition,
the default (tenant-less) view resolved to the unattributed ``PLATFORM`` scope and
every tenant-attributed failure was invisible.
"""

from __future__ import annotations

import base64
import json
import threading
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from shared_utilities.dlq_events import (
    PLATFORM_SCOPE,
    DlqEventState,
    can_transition,
    dlq_event_pk,
    group_key,
    status_index_pk,
)

logger = Logger(child=True)

__all__ = ["DlqEventsRepository"]

# DynamoDB reserved words that appear in this item shape.
_RESERVED = {"status": "#status", "ttl": "#ttl", "domain": "#domain"}

# Written once at creation and preserved on convergence. ``status`` is here
# deliberately: a redelivery arriving after an operator discarded the item must not
# resurrect it as pending.
_SET_ONCE = (
    "GSI2PK",
    "GSI2SK",
    "GSI3PK",
    "GSI3SK",
    "tenant_id",
    "domain",
    "dedupe_key",
    "failure_class",
    "first_seen_at",
    "ttl",
    # Which failure mechanism produced this queue: ``redrive`` or
    # ``lambda-failure``. Set once because it is a property of the queue, not of
    # this delivery, and the inbox uses it to decide whether replay is even an
    # available action.
    "dlq_kind",
)

# Refreshed on every write — the most recent failure's details are the useful ones.
_SET_ALWAYS = (
    "error_code",
    "retryability",
    "severity",
    "queue_name",
    "source_dlq_arn",
    "replay_target_url",
    "taxonomy_version",
    "last_seen_at",
    "original_message",
    "message_attributes",
    # Refreshed alongside the payload it describes. A later delivery may be small
    # enough to store whole where an earlier one was not, and the flag has to track
    # the payload actually stored or the inbox will offer replay on a partial one.
    "payload_truncated",
    # Which path the LATEST delivery came down: ``transport`` means
    # EventBridge could not hand the event to the consumer's queue and it is
    # always safe to replay; ``processing`` means the consumer tried and failed.
    # Refreshed with the delivery it describes, like the payload.
    "failure_path",
    "rule_arn",
    "target_arn",
    # The SQS FIFO message group the dead-lettered message belonged to, so a replay
    # to a FIFO queue rejoins that group. Absent for a standard queue.
    "message_group_id",
)


# Upper bound on ``retry_history`` entries kept on one converged row. The history used
# to grow by one entry per redelivery with no limit; a failure redelivered a few
# thousand times pushed its row past DynamoDB's 400 KB item cap, after which every
# further write for that row raised ``ValidationException`` and the poison batch
# pinned the escalator's reserved concurrency. ``attempt_count`` stays exact; only
# the per-attempt detail is bounded (100 entries is ~10 KB).
RETRY_HISTORY_LIMIT = 100


def _name(attribute: str) -> str:
    """Expression-safe reference for an attribute, aliasing reserved words."""
    return _RESERVED.get(attribute, attribute)


def _encode_cursor(key: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(key, default=str).encode()).decode()


def _decode_cursor(cursor: str) -> dict[str, Any] | None:
    """Decode a pagination cursor, returning ``None`` if it is unusable.

    A corrupt cursor restarts from the beginning rather than erroring. The cursor is
    an opaque implementation detail the client only ever echoes back, so a bad one
    means our own encoding changed, and restarting a list is a better outcome than a
    500 on a read-only inbox.
    """
    try:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, TypeError):
        logger.warning("Discarding unreadable inbox cursor")
        return None


class DlqEventsRepository:
    """Persistence for the failed-message store.

    Args:
        table_name: The ``{prefix}-{env}-platform-dlq-events`` table.
        dynamodb_resource: Injectable for tests; defaults to a per-thread resource.

    One instance may be shared across threads — the health composer fans its
    per-domain pending counts out over a thread pool. boto3 resources and sessions
    are documented as **not** thread-safe, so when no resource is injected the
    default is built lazily per thread (session and all) rather than once per
    instance. An injected resource is trusted as-is: it is the test seam, and test
    fakes are plain objects.
    """

    def __init__(self, table_name: str, dynamodb_resource: Any = None) -> None:
        self._table_name = table_name
        self._injected_table = dynamodb_resource.Table(table_name) if dynamodb_resource else None
        self._thread_local = threading.local()

    @property
    def _table(self) -> Any:
        if self._injected_table is not None:
            return self._injected_table
        table = getattr(self._thread_local, "table", None)
        if table is None:
            # A Session per thread, per boto3's own threading guidance — the shared
            # default session is exactly what must not be touched concurrently.
            session = boto3.session.Session()
            table = session.resource("dynamodb").Table(self._table_name)
            self._thread_local.table = table
        return table

    # -----------------------------------------------------------------
    # Write path
    # -----------------------------------------------------------------

    def upsert(self, item: dict[str, Any]) -> None:
        """Converge an item on its deterministic natural key.

        Idempotent by construction: the same failure escalated twice produces one
        row with ``attempt_count == 2``, not two rows. See the module docstring for
        why this is an update expression rather than a ``put_item``.

        Args:
            item: A fully built item from
                :func:`shared_utilities.dlq_events.build_dlq_event_item`.
        """
        history_entry = (item.get("retry_history") or [{}])[-1]

        # Fields the escalator supplies but ``build_dlq_event_item`` does not, so a
        # caller that omits them stores a usable value rather than a DynamoDB NULL
        # the inbox would have to special-case on read.
        item.setdefault("dlq_kind", "")
        item.setdefault("payload_truncated", False)
        item.setdefault("failure_path", "processing")
        item.setdefault("rule_arn", "")
        item.setdefault("target_arn", "")

        # Aliases are collected as they are used, not filtered out of the full set
        # afterwards: DynamoDB rejects an ExpressionAttributeNames entry that the
        # expression does not reference, so an unused alias is a hard error rather
        # than dead weight.
        aliases: dict[str, str] = {}

        def field_ref(attribute: str) -> str:
            reference = _name(attribute)
            if reference != attribute:
                aliases[reference] = attribute
            return reference

        set_parts = [
            f"{field_ref(field)} = if_not_exists({field_ref(field)}, :{field})"
            for field in _SET_ONCE
        ]
        # GSI1PK carries the status, so it is set-once for the same reason status is:
        # a redelivery must not move a resolved item back into the pending index.
        set_parts.append("GSI1PK = if_not_exists(GSI1PK, :GSI1PK)")
        set_parts.append("GSI1SK = if_not_exists(GSI1SK, :GSI1SK)")
        status_ref = field_ref("status")
        set_parts.append(f"{status_ref} = if_not_exists({status_ref}, :status)")
        set_parts += [f"{field_ref(field)} = :{field}" for field in _SET_ALWAYS]
        set_parts.append("attempt_count = if_not_exists(attempt_count, :zero) + :one")
        set_parts.append(
            "retry_history = list_append(if_not_exists(retry_history, :empty), :entry)"
        )

        values: dict[str, Any] = {
            f":{field}": item.get(field)
            for field in (*_SET_ONCE, *_SET_ALWAYS, "GSI1PK", "GSI1SK", "status")
        }
        values.update({":zero": 0, ":one": 1, ":empty": [], ":entry": [history_entry]})

        key = {"PK": item["PK"], "SK": item["SK"]}

        # Append only while the history is under its bound. DynamoDB cannot drop the
        # oldest entry and append in one expression (overlapping paths), so a full
        # history restarts from this delivery instead. That second write also heals
        # rows that grew past the bound before it existed.
        try:
            self._table.update_item(
                Key=key,
                UpdateExpression="SET " + ", ".join(set_parts),
                ConditionExpression=(
                    "attribute_not_exists(retry_history) OR size(retry_history) < :history_limit"
                ),
                ExpressionAttributeNames=aliases,
                ExpressionAttributeValues={**values, ":history_limit": RETRY_HISTORY_LIMIT},
            )
            return
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
        set_parts[-1] = "retry_history = :entry"
        restart_values = {name: value for name, value in values.items() if name != ":empty"}
        self._table.update_item(
            Key=key,
            UpdateExpression="SET " + ", ".join(set_parts),
            ExpressionAttributeNames=aliases,
            ExpressionAttributeValues=restart_values,
        )

    def transition(
        self,
        *,
        pk: str,
        sk: str,
        target: str,
        actor: str,
        reason: str | None = None,
    ) -> dict[str, Any] | None:
        """Move an item to ``target`` if the transition is legal from its stored state.

        Also rewrites ``GSI1PK`` so the status index stays truthful — without that,
        a discarded item keeps appearing in the pending inbox.

        Args:
            pk: Item partition key.
            sk: Item sort key.
            target: Desired :class:`DlqEventState` value.
            actor: User id recorded against the transition.
            reason: Required by the caller for a discard; recorded verbatim.

        Returns:
            The updated item, or ``None`` when the transition is illegal, the item
            is gone, or a concurrent actor won the race. All three are "somebody
            else already handled this", which a bulk action reports as skipped.
        """
        legal_from = [state.value for state in DlqEventState if can_transition(state.value, target)]
        if not legal_from:
            # Nothing can reach the target — a terminal state or an unknown value.
            logger.warning("Rejected illegal DLQ event transition", extra={"target": target})
            return None

        now = datetime.now(UTC).isoformat()

        update = "SET #status = :target, GSI1PK = :gsi1pk, resolved_at = :now, resolved_by = :actor"
        values: dict[str, Any] = {
            ":target": target,
            ":gsi1pk": status_index_pk(target),
            ":now": now,
            ":actor": actor,
        }
        if reason:
            update += ", discard_reason = :reason"
            values[":reason"] = reason
        for index, state in enumerate(legal_from):
            values[f":from{index}"] = state

        condition = (
            "attribute_exists(PK) AND #status IN ("
            + ", ".join(f":from{index}" for index in range(len(legal_from)))
            + ")"
        )

        try:
            response = self._table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression=update,
                ConditionExpression=condition,
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues=values,
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                logger.info(
                    "DLQ event transition lost its race or was illegal",
                    extra={"target": target, "sk": sk},
                )
                return None
            raise
        return response.get("Attributes")

    # -----------------------------------------------------------------
    # Read path
    # -----------------------------------------------------------------

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        """Fetch one item by its exact key."""
        response = self._table.get_item(Key={"PK": pk, "SK": sk})
        return response.get("Item")

    def list_by_status(
        self,
        *,
        tenant_id: str | None,
        status: str = DlqEventState.PENDING.value,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """The default inbox query: one status across every tenant, oldest first.

        Oldest first because the inbox is a work queue, not a feed — the item that
        has been waiting longest is the one closest to its TTL and to being lost for
        good. ``tenant_id`` narrows to one partition as a filter; ``None`` means every
        tenant, which is the inbox's default. ``PLATFORM`` selects the unattributed
        partition (see :func:`dlq_event_pk`).
        """
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(status_index_pk(status)),
            "ScanIndexForward": True,
            "Limit": limit,
        }
        if tenant_id:
            scope = PLATFORM_SCOPE if tenant_id == PLATFORM_SCOPE else dlq_event_pk(tenant_id)
            kwargs["FilterExpression"] = Attr("PK").eq(scope)
        return self._paged_query(kwargs, cursor)

    def list_by_domain(
        self,
        *,
        domain: str,
        limit: int = 50,
        cursor: str | None = None,
        status: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Platform-wide per-domain triage, across tenants.

        This is the query that answers "is this one tenant or is that domain broken
        for everyone", which the per-tenant inbox cannot express. Status is a filter
        rather than part of the key here because the domain view's primary axis is
        time, not state.
        """
        kwargs: dict[str, Any] = {
            "IndexName": "GSI2",
            "KeyConditionExpression": Key("GSI2PK").eq(f"DOMAIN#{domain}"),
            "ScanIndexForward": False,
            "Limit": limit,
        }
        if status:
            kwargs["FilterExpression"] = Attr("status").eq(status)
        return self._paged_query(kwargs, cursor)

    def list_by_group(
        self,
        *,
        domain: str,
        error_code: str,
        limit: int = 50,
        cursor: str | None = None,
        status: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """The members of one collapsed failure group.

        ``status`` narrows to one lifecycle state, as a filter rather than a key —
        GSI3 partitions by signature, and the drill-down from a status-filtered
        inbox has to show the same population the group row counted.
        """
        kwargs: dict[str, Any] = {
            "IndexName": "GSI3",
            "KeyConditionExpression": Key("GSI3PK").eq(group_key(domain, error_code)),
            "ScanIndexForward": True,
            "Limit": limit,
        }
        if status:
            kwargs["FilterExpression"] = Attr("status").eq(status)
        return self._paged_query(kwargs, cursor)

    #: Ceiling on pages one :meth:`collect` call will read. ``Limit`` bounds items
    #: *evaluated* per page, not items matched — a domain query filtered to a sparse
    #: status can return near-empty pages while still holding a cursor, and without
    #: a page bound a large resolved history would be walked serially to its end.
    MAX_COLLECT_PAGES = 40

    def collect(
        self,
        *,
        tenant_id: str | None = None,
        domain: str | None = None,
        status: str | None = DlqEventState.PENDING.value,
        cap: int,
    ) -> list[dict[str, Any]]:
        """Page a scope internally for server-side select-all, bounded by ``cap``.

        The cap exists so a bulk action against a 40,000-item backlog does not try to
        load all of it. The caller reports whether the cap was hit, because an
        operator who asked to act on "everything matching" needs to know they got
        the first 500 of it rather than all of it.

        ``status=None`` means every lifecycle state, and is only meaningful with a
        ``domain``: GSI2 partitions by domain and carries all statuses, whereas GSI1
        embeds the status in its partition key, so a status-less tenant scope has no
        single index to walk. The caller fans that case out per status instead.
        """
        if status is None and not domain:
            raise ValueError("collect() without a status requires a domain scope")

        items: list[dict[str, Any]] = []
        cursor: str | None = None

        for _ in range(self.MAX_COLLECT_PAGES):
            if len(items) >= cap:
                break
            page_size = min(200, cap - len(items))
            if domain:
                page, cursor = self.list_by_domain(
                    domain=domain, limit=page_size, cursor=cursor, status=status
                )
            else:
                page, cursor = self.list_by_status(
                    tenant_id=tenant_id, status=status, limit=page_size, cursor=cursor
                )
            items.extend(page)
            if not cursor:
                break

        return items[:cap]

    def _paged_query(
        self, kwargs: dict[str, Any], cursor: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        if cursor:
            start_key = _decode_cursor(cursor)
            if start_key:
                kwargs["ExclusiveStartKey"] = start_key

        response = self._table.query(**kwargs)
        last_key = response.get("LastEvaluatedKey")
        return response.get("Items", []), _encode_cursor(last_key) if last_key else None
