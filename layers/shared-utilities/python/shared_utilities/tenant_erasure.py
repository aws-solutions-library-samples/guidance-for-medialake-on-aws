"""Erase one tenant's rows from a single-table DynamoDB table, in resumable pages.

The tenant-deletion cascade asks every domain to erase its data. Most domains can address
a tenant's rows by key: a partition they can name, or a tenant index. A few tables hold
tenant data in partitions only the rows themselves name (``TENANT#{t}#ASSET#{id}``,
``TENANT#{t}#USER#{id}``) and have no tenant index. For those the sweep reads the table
once, a page at a time, and deletes the rows whose ``PK`` is ``TENANT#{tenant}`` or starts
with ``TENANT#{tenant}#``. The trailing ``#`` is what keeps tenant ``a`` from matching
tenant ``ab``.

This is a deliberately tenant-scoped scan: the filter is the tenant's key prefix, nothing
else is read into the result (``PK`` and ``SK`` only) and nothing else is deleted. A tenant
deletion is rare, so reading the table once beats a tenant index that every write would have
to maintain. The scan lives here, in one place, with its filter and its refusals pinned by
``layers/shared-utilities/tests/test_tenant_erasure.py``.

**Resumable.** The position (``LastEvaluatedKey``) is saved after every page in a
checkpoint row, ``PK = TENANTERASURE#{tenant}``, ``SK = SCAN``, in the same table. That key
is outside the tenant prefix, so the sweep never deletes its own checkpoint. When the time
left runs short the sweep returns ``complete=False``; the caller continues later, and the
next call starts at the saved position instead of the beginning. The checkpoint is deleted
when the sweep finishes. Deleting is idempotent, so a redelivery after the checkpoint is gone
simply reads the table again.

The sweep always processes at least one page per call, so a continuation always makes
progress.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from shared_utilities.sqs_send import PLATFORM_TENANT, send_message

logger = logging.getLogger(__name__)

__all__ = [
    "CHECKPOINT_PK_PREFIX",
    "CHECKPOINT_SK",
    "DEFAULT_TENANT_ID",
    "AckNotPublishedError",
    "DeletionRequest",
    "SweepResult",
    "deletion_request",
    "erase_tenant_rows",
    "publish_ack",
    "requeue_message",
    "run_batch",
    "tenant_pk_prefix",
]

#: The default tenant cannot be deleted; never erase it even if a malformed event names it.
DEFAULT_TENANT_ID = "default"

CHECKPOINT_PK_PREFIX = "TENANTERASURE#"
CHECKPOINT_SK = "SCAN"

#: Rows read per page. Small enough that one page (read, then batched deletes) is seconds.
DEFAULT_PAGE_LIMIT = 1000
#: Stop starting pages when fewer than this many seconds remain.
DEFAULT_MARGIN_SECONDS = 30.0


@dataclass(frozen=True)
class SweepResult:
    """What one call of :func:`erase_tenant_rows` did."""

    deleted: int
    pages: int
    complete: bool
    #: Rows deleted across every call of this erasure, earlier continuations included.
    total_deleted: int = 0


def tenant_pk_prefix(tenant_id: str) -> str:
    """``TENANT#{tenant}#``: the prefix every partition of the tenant starts with.

    Refuses an empty id or one containing ``#``: either would widen the prefix to rows
    that belong to another tenant.
    """
    if not tenant_id or "#" in tenant_id:
        raise ValueError(f"refusing to erase by key prefix for tenant id {tenant_id!r}")
    return f"TENANT#{tenant_id}#"


def _checkpoint_key(tenant_id: str, sk: str = CHECKPOINT_SK) -> dict[str, str]:
    return {"PK": f"{CHECKPOINT_PK_PREFIX}{tenant_id}", "SK": sk}


def _load_checkpoint(
    table: Any, tenant_id: str, sk: str = CHECKPOINT_SK
) -> tuple[dict[str, Any] | None, int]:
    item = table.get_item(Key=_checkpoint_key(tenant_id, sk), ConsistentRead=True).get("Item")
    if not item:
        return None, 0
    raw = item.get("last_key")
    return (json.loads(raw) if raw else None), int(item.get("deleted", 0))


def _save_checkpoint(
    table: Any, tenant_id: str, last_key: dict[str, Any], deleted: int, sk: str = CHECKPOINT_SK
) -> None:
    table.put_item(
        Item={
            **_checkpoint_key(tenant_id, sk),
            "last_key": json.dumps(last_key, sort_keys=True),
            "deleted": deleted,
        }
    )


def erase_tenant_rows(
    table: Any,
    tenant_id: str,
    *,
    time_left: Callable[[], float] | None = None,
    margin_seconds: float = DEFAULT_MARGIN_SECONDS,
    page_limit: int = DEFAULT_PAGE_LIMIT,
    checkpoint_sk: str = CHECKPOINT_SK,
) -> SweepResult:
    """Delete every row of ``tenant_id`` in ``table`` (a boto3 ``Table``), resumably.

    Args:
        table: DynamoDB table resource whose keys are ``PK`` and ``SK``.
        tenant_id: The deleted tenant. Never the ``default`` tenant: the caller refuses that.
        time_left: Seconds the invocation has left (``context.get_remaining_time_in_millis()
            / 1000``). ``None`` means no limit: the sweep runs to the end.
        margin_seconds: Stop before a page when less than this remains.
        page_limit: Rows read per page.
        checkpoint_sk: Sort key of the checkpoint row. A caller that sweeps one table twice
            in an erasure (a closing pass) gives each pass its own.

    Returns:
        ``complete=True`` when the whole table was read and the checkpoint removed;
        ``complete=False`` when time ran out. ``deleted`` counts only this call's rows;
        ``total_deleted`` adds the earlier calls of the same erasure.
    """
    from boto3.dynamodb.conditions import Attr

    prefix = tenant_pk_prefix(tenant_id)
    row_filter = Attr("PK").eq(f"TENANT#{tenant_id}") | Attr("PK").begins_with(prefix)

    start_key, deleted_before = _load_checkpoint(table, tenant_id, checkpoint_sk)
    deleted = 0
    pages = 0
    while True:
        if pages and time_left is not None and time_left() < margin_seconds:
            return SweepResult(
                deleted=deleted,
                pages=pages,
                complete=False,
                total_deleted=deleted_before + deleted,
            )
        kwargs: dict[str, Any] = {
            "FilterExpression": row_filter,
            "ProjectionExpression": "PK, SK",
            "ConsistentRead": True,
            "Limit": page_limit,
        }
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        page = table.scan(**kwargs)
        pages += 1
        items = page.get("Items", [])
        if items:
            with table.batch_writer() as batch:
                for item in items:
                    batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
            deleted += len(items)
        start_key = page.get("LastEvaluatedKey")
        if not start_key:
            table.delete_item(Key=_checkpoint_key(tenant_id, checkpoint_sk))
            logger.info(
                "Tenant rows erased",
                extra={"tenant_id": tenant_id, "deleted": deleted_before + deleted},
            )
            return SweepResult(
                deleted=deleted,
                pages=pages,
                complete=True,
                total_deleted=deleted_before + deleted,
            )
        _save_checkpoint(table, tenant_id, start_key, deleted_before + deleted, checkpoint_sk)


def requeue_message(
    queue_url: str, body: str, *, client: Any = None, delay_seconds: int = 0
) -> None:
    """Send ``body`` to ``queue_url`` again, so an erasure that ran out of time continues.

    A fresh message resets the receive count: a long erasure that makes progress is not
    dead-lettered, while one that raises still is. Raises if SQS refuses, so the caller's
    record fails and is redelivered instead of the erasure being forgotten.

    ``delay_seconds`` (SQS allows up to 900) holds the message back, for an erasure that
    waits on something running elsewhere instead of spinning on it.
    """
    if not queue_url:
        raise RuntimeError("no queue url to continue the erasure on")
    send_message(
        queue_url,
        body,
        tenant_id=_body_tenant(body),
        delay_seconds=delay_seconds,
        client=client or _sqs_client(),
    )


def _body_tenant(body: str) -> str:
    """The tenant a ``TenantDeletionRequested`` envelope names, for the message's stamp.

    The queue message is stamped with the tenant being erased so a dead-lettered
    continuation is filed under it. A body that names none is platform-scoped.
    """
    try:
        envelope = json.loads(body)
    except ValueError:
        return PLATFORM_TENANT
    detail = envelope.get("detail") if isinstance(envelope, dict) else None
    tenant_id = detail.get("tenant_id") if isinstance(detail, dict) else None
    return str(tenant_id) if tenant_id else PLATFORM_TENANT


def _sqs_client() -> Any:
    import boto3

    return boto3.client("sqs", region_name=os.environ.get("AWS_REGION", "us-east-1"))


@dataclass(frozen=True)
class DeletionRequest:
    """What an erasure worker reads from a ``TenantDeletionRequested`` event."""

    tenant_id: str
    contract_version: str


def deletion_request(envelope: dict[str, Any]) -> DeletionRequest | None:
    """The request in an EventBridge envelope, or ``None`` when there is nothing to erase.

    ``None`` for another event type, a missing tenant id, or the ``default`` tenant (which
    is logged: an event naming it is malformed).
    """
    if envelope.get("detail-type") != "TenantDeletionRequested":
        logger.warning("Ignoring an event that is not a deletion request")
        return None
    detail = envelope.get("detail") or {}
    tenant_id = str(detail.get("tenant_id") or "")
    if not tenant_id:
        logger.warning("TenantDeletionRequested without a tenant_id; nothing to erase")
        return None
    if tenant_id == DEFAULT_TENANT_ID:
        logger.error("Refusing to erase the default tenant")
        return None
    return DeletionRequest(
        tenant_id=tenant_id,
        contract_version=str(detail.get("erasure_contract_version") or "1"),
    )


#: The activity every ``TenantDataErased`` acknowledgement declares: one row per domain,
#: critical, about the erased tenant. Dataclass acks copy this literal (``domain/events.py``
#: stays import-free; ``backend/tests/guardrails/test_erasure_acks_declare_activity.py`` keeps
#: the copies equal); dict-shaped publishers call :func:`erasure_ack_activity`.
ERASURE_ACK_ACTIVITY: dict[str, str] = {
    "action": "erased",
    "resource_type": "tenant",
    "resource_id": "tenant_id",
    "severity": "critical",
}


def erasure_ack_activity(detail: dict[str, Any]) -> dict[str, Any] | None:
    """The activity block of a dict-shaped ``TenantDataErased`` ack."""
    from shared_utilities.activity import build_activity

    return build_activity(ERASURE_ACK_ACTIVITY, detail, prefer_field_actor=True)


class AckNotPublishedError(RuntimeError):
    """The bus did not accept a ``TenantDataErased`` acknowledgement."""


def publish_ack(ack: Any, *, publish: Callable[[Any], Any] | None = None) -> None:
    """Publish the ``TenantDataErased`` dataclass; raise when the bus does not accept it.

    ``publish_event`` reports a rejected or unconfigured publish by returning ``None``. An
    erasure whose acknowledgement is lost leaves the tenant unverified with nothing to say
    why, so the record must fail and be redelivered instead. ``publish`` is the caller's own
    reference to ``publish_event`` for a worker whose tests replace it in their module.
    """
    if publish is None:
        from shared_utilities.events import publish_event as publish

    if publish(ack) is None:
        raise AckNotPublishedError(
            f"{type(ack).__name__} (domain={getattr(ack, 'domain', '?')}) for tenant "
            f"{getattr(ack, 'tenant_id', '?')} was not accepted by the event bus"
        )


def run_batch(
    event: dict[str, Any],
    handle: Callable[[dict[str, Any], str], None],
    *,
    on_malformed: Callable[[], None] | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Apply ``handle(envelope, body)`` to each SQS record; answer ``batchItemFailures``.

    A record that is not JSON can never succeed, so it is logged, counted through
    ``on_malformed`` and dropped. Any other exception fails only that record, which is
    redelivered and then dead-lettered: no erasure is acknowledged with data left behind.
    """
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = str(record.get("messageId", ""))
        body = record.get("body") or ""
        try:
            envelope = json.loads(body)
        except (TypeError, ValueError):
            logger.error("Dropping a record that is not an event", extra={"message_id": message_id})
            if on_malformed is not None:
                on_malformed()
            continue
        try:
            handle(envelope, body)
        except Exception:
            logger.exception("Erasure failed; will retry", extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
