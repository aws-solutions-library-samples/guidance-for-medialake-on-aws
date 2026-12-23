"""The reconcile router: every trigger becomes FIFO messages (design 7.4).

EventBridge FIFO targets accept only a static ``MessageGroupId``, so this Lambda sets one per
tenant: ``{family}#{tenant}`` makes runs for one (family, tenant) strictly serial, and
``MessageDeduplicationId = {eventId}#{tenant}`` dedupes per event, never per time bucket.

What it routes:

* ``TenantCreated``, ``TenantReactivated`` -> that tenant; these create the row.
* ``TenantDeletionRequested`` -> that tenant; it tombstones the row. A family with no
  owning domain (vectors) erases its indexes now.
* ``TenantDataErased`` of the family's owning domain (assets, entities) -> that tenant; it
  erases the indexes. They are deleted only after the owner has acknowledged, so a write
  still in flight never meets a missing index before the owner's erasure signal exists.
* ``BlockVersionPublished`` of a block this family maps -> that tenant, or, for a system
  block (``tenant_id: SYSTEM``), one message per ``CONTENTINDEX`` row.
* ``BlockSettingsUpdated`` of a block this family maps (asset scope: the assets family; entity
  scope: the entities family) -> the same messages and triggers as a publish: an index flag or
  the loose-blob switch changed in place, so the mapping moved without a new version.
* A sweep tick (``{"mode": "sweep"}``) -> one message per ``CONTENTINDEX`` row.

Every message carries ``trigger``, why the run happens, and ``ContentIndexReconciled`` repeats
it so a consumer can tell a run that follows a platform publish from a periodic one:
``publish`` (a tenant's own block publish), ``platform-publish`` (the fan-out of a block
published under the reserved platform tenant), ``lifecycle`` (a tenant lifecycle or erasure
event), ``sweep`` (the periodic tick) and ``deploy`` (the deploy fan-out).

The fan-out's tenant list comes from the family's own rows and nowhere else, so a sweep
cannot be stopped by another domain being down, and a tombstoned tenant is never reconciled
again. It needs no OpenSearch access.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.content_mapping import FAMILY_BY_KIND, Family
from shared_utilities.event_constants import EventTypes
from shared_utilities.reserved_tenants import SYSTEM_TENANT_ID
from shared_utilities.sqs_send import PLATFORM_TENANT, send_message_batch
from shared_utilities.tenant_index import (
    CREATE_TRIGGERS,
    ERASURE_ACK_TRIGGER,
    ERASURE_OWNERS,
    SWEEP_MODE,
    TOMBSTONE_TRIGGERS,
    ReconcileMessage,
)

try:  # Lambda runtime: the handler's directory is the import root
    import wiring
except ModuleNotFoundError:  # tests import the worker as a package
    from workers.content_index_reconcile import wiring

logger = Logger()
tracer = Tracer()
metrics = Metrics()

__all__ = ["block_kind", "handler", "messages_for", "reset", "settings_kind"]

_TENANT_TRIGGERS: frozenset[str] = CREATE_TRIGGERS | TOMBSTONE_TRIGGERS | {ERASURE_ACK_TRIGGER}
_QUEUE_ENV = "RECONCILE_QUEUE_URL"

_sqs: Any | None = None


def _client() -> Any:
    global _sqs
    if _sqs is None:
        import boto3

        _sqs = boto3.client("sqs", region_name=os.environ.get("AWS_REGION"))
    return _sqs


def reset() -> None:
    """Drop the cached adapters. For tests."""
    global _sqs
    _sqs = None


def block_kind(detail: dict[str, Any]) -> str | None:
    """The document kind a published block's fields are written on, or ``None``.

    The same rule as Schema's ``GET /schemas/mappings`` (``routes/mappings.py``): entity
    scope maps onto entity documents, asset scope onto asset or segment documents by plane.
    Every other scope maps nothing.
    """
    scope = str(detail.get("scope") or "")
    if scope == "entity":
        return "entity"
    if scope == "asset":
        return "segment" if str(detail.get("plane") or "") == "segment" else "asset"
    return None


def settings_kind(detail: dict[str, Any]) -> str | None:
    """The document kind a settings change reaches, or ``None``.

    ``BlockSettingsUpdated`` carries a scope and no plane (an asset block's plane picks the
    asset or the segment document kind, and both live in the assets family), so the scope is
    enough to pick the family. Every scope that maps nothing returns ``None``.
    """
    scope = str(detail.get("scope") or "")
    if scope == "entity":
        return "entity"
    if scope == "asset":
        return "asset"
    return None


def _fan_out(
    family: Family, event_id: str, trigger: str, tenants: Iterable[str]
) -> Iterator[ReconcileMessage]:
    """One message per row. A fan-out message never creates a row or tombstones one."""
    for tenant in tenants:
        yield ReconcileMessage(
            family=family.value, tenant=tenant, event_id=event_id, trigger=trigger
        )


def _is_owner_ack(family: Family, event: dict[str, Any], detail: dict[str, Any]) -> bool:
    """Whether the ack comes from the domain that owns this family's documents."""
    owner = ERASURE_OWNERS.get(family)
    return (
        owner is not None
        and event.get("source") == owner[0]
        and str(detail.get("domain") or "") == owner[1]
    )


def messages_for(
    event: dict[str, Any], *, tenants: Iterable[str] | None = None
) -> list[ReconcileMessage]:
    """The messages one trigger produces; possibly none.

    Args:
        event: The EventBridge event, or the sweep's ``{"mode": "sweep"}`` target input.
        tenants: Injectable row list; read from the ``CONTENTINDEX`` rows otherwise.
    """
    family = wiring.family()

    def rows() -> Iterable[str]:
        return tenants if tenants is not None else wiring.row_store(family).tenants()

    if str(event.get("mode") or "") == SWEEP_MODE:
        return list(_fan_out(family, f"sweep-{event.get('time') or ''}", SWEEP_MODE, rows()))

    detail_type = str(event.get("detail-type") or event.get("detail_type") or "")
    detail = event.get("detail") or {}
    event_id = str(event.get("id") or detail.get("event_id") or "")
    tenant = str(detail.get("tenant_id") or "")

    if detail_type == ERASURE_ACK_TRIGGER and not _is_owner_ack(family, event, detail):
        # The rule names the owner; this guards a rule that is wider than it should be.
        return []

    if detail_type in _TENANT_TRIGGERS:
        if not tenant or tenant == SYSTEM_TENANT_ID:
            logger.warning(
                "A tenant lifecycle event carries no tenant; nothing to reconcile",
                extra={"detail_type": detail_type, "event_id": event_id},
            )
            return []
        return [
            ReconcileMessage(
                family=family.value,
                tenant=tenant,
                detail_type=detail_type,
                event_id=event_id,
                trigger="lifecycle",
            )
        ]

    if detail_type in (EventTypes.BLOCK_VERSION_PUBLISHED, EventTypes.BLOCK_SETTINGS_UPDATED):
        kind = (
            block_kind(detail)
            if detail_type == EventTypes.BLOCK_VERSION_PUBLISHED
            else settings_kind(detail)
        )
        if not wiring.reads_catalog(family) or FAMILY_BY_KIND.get(kind or "") is not family:
            return []
        if not tenant or tenant == SYSTEM_TENANT_ID:
            return list(_fan_out(family, event_id, "platform-publish", rows()))
        return [
            ReconcileMessage(
                family=family.value, tenant=tenant, event_id=event_id, trigger="publish"
            )
        ]

    logger.warning(
        "Unrouted trigger on the reconcile rule",
        extra={"family": family.value, "detail_type": detail_type, "source": event.get("source")},
    )
    return []


def send(messages: list[ReconcileMessage]) -> int:
    """Send the messages ten at a time with their group and deduplication ids.

    A refused entry raises, which redelivers the whole trigger. The reconciler is
    idempotent and deduplication is per event, so the messages that landed are not
    duplicated, whereas a swallowed failure is a tenant whose index stops converging.
    """
    if not messages:
        return 0
    url = os.environ.get(_QUEUE_ENV, "")
    if not url:
        raise RuntimeError(f"{_QUEUE_ENV} is not configured; the router has no queue")
    client = _client()
    by_tenant: dict[str, list[ReconcileMessage]] = {}
    for message in messages:
        by_tenant.setdefault(message.tenant or PLATFORM_TENANT, []).append(message)
    sent = 0
    for tenant, group in by_tenant.items():
        responses = send_message_batch(
            url,
            [
                {
                    "body": json.dumps(message.body()),
                    "group_id": message.group_id,
                    "deduplication_id": message.dedupe_id,
                }
                for message in group
            ],
            tenant_id=tenant,
            client=client,
        )
        failed = [entry for response in responses for entry in response.get("Failed") or []]
        if failed:
            raise RuntimeError(
                f"{len(failed)} reconcile messages were refused by the queue: "
                f"{[entry.get('Code') for entry in failed]}"
            )
        sent += len(group)
    return sent


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Lambda handler: one EventBridge trigger or sweep tick into FIFO messages."""
    sent = send(messages_for(event))
    logger.info(
        "Routed a reconcile trigger",
        extra={
            "family": wiring.family().value,
            "detail_type": event.get("detail-type"),
            "messages": sent,
        },
    )
    return {"messages": sent}
