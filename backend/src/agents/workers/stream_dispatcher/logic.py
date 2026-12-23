"""Agent Fabric — stream dispatcher worker, pure decision.

The dispatcher is the one fan-out point off the agents table stream (ISPEC
"Stream readers"): it reads each stream record and decides which consumer queues
it belongs on, forwarding the record UNCHANGED. Two coarse rules, and nothing
else — it reads no table and transforms nothing:

* an **INSERT of an OutboxRecord** (``record_type == "fabric_outbox"``)
  goes to the outbox **relay** queue;
* a **TTL REMOVE** (a service-expiry REMOVE, ``userIdentity.principalId ==
  "dynamodb.amazonaws.com"``) goes to the **cost-fact**, **run-archiver** and
  **deprovision** final-pass queues. Each consumer filters again, so the
  dispatcher sends the full TTL REMOVE to all three;
* an **INSERT or MODIFY of an agent's run row** goes to the **invocation
  projector** and **indexer** queues (one run is one invocation). The stream
  keeps two readers, this one and the index worker.

Keeping the rules this coarse is deliberate: a bug that drops or misroutes a
record loses audit events, archive rows or the erasure final pass, so the logic
is small enough to read at a glance and tested exhaustively here.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.sqs_send import PLATFORM_TENANT

#: Partition keys of tenant-owned rows start with this.
_TENANT_PARTITION_PREFIX = "TENANT#"

#: Logical queue names (the handler maps each to a queue URL from the env).
RELAY = "relay"
COST_FACT = "cost_fact"
RUN_ARCHIVER = "run_archiver"
DEPROVISION = "deprovision"
#: The invocation tiers, fed by Fabric runs.
INVOCATIONS_PROJECTOR = "invocations_projector"
INVOCATIONS_INDEXER = "invocations_indexer"

#: The three queues a TTL REMOVE fans out to.
_TTL_REMOVE_ROUTES: tuple[str, ...] = (COST_FACT, RUN_ARCHIVER, DEPROVISION)

#: Outbox rows carry this record type.
_OUTBOX_RECORD_TYPE = "fabric_outbox"
#: The run row (``SK = META``).
_RUN_RECORD_TYPE = "fabric_run"

#: A REMOVE with this principal is a TTL expiry, not a user delete.
_TTL_PRINCIPAL = "dynamodb.amazonaws.com"


def _record_type(record: dict[str, Any]) -> str:
    """The ``record_type`` of the NEW_IMAGE, as a plain string (stream shape)."""
    new_image = (record.get("dynamodb") or {}).get("NewImage") or {}
    attr = new_image.get("record_type") or {}
    return attr.get("S", "") if isinstance(attr, dict) else str(attr)


def _is_ttl_remove(record: dict[str, Any]) -> bool:
    """True iff this REMOVE was caused by TTL expiry (service principal)."""
    if record.get("eventName") != "REMOVE":
        return False
    principal = (record.get("userIdentity") or {}).get("principalId", "")
    return principal == _TTL_PRINCIPAL


def route_record(record: dict[str, Any]) -> list[str]:
    """Decide which consumer queues one stream record belongs on.

    Returns the logical queue names, or an empty list for a record that is
    neither an outbox INSERT nor a TTL REMOVE (a user write, a MODIFY, a user
    DeleteItem). Reads only the record — never a table.
    """
    if record.get("eventName") == "INSERT" and _record_type(record) == _OUTBOX_RECORD_TYPE:
        return [RELAY]
    if _is_ttl_remove(record):
        return list(_TTL_REMOVE_ROUTES)
    if _is_agent_run_write(record):
        return [INVOCATIONS_PROJECTOR, INVOCATIONS_INDEXER]
    return []


def _is_agent_run_write(record: dict[str, Any]) -> bool:
    """An INSERT or MODIFY of a run row that names its agent (one invocation)."""
    if record.get("eventName") not in ("INSERT", "MODIFY"):
        return False
    if _record_type(record) != _RUN_RECORD_TYPE:
        return False
    agent = ((record.get("dynamodb") or {}).get("NewImage") or {}).get("agent_id") or {}
    return bool(agent.get("S") if isinstance(agent, dict) else agent)


def record_tenant(record: dict[str, Any]) -> str:
    """The tenant a stream record belongs to, for the queue message's envelope.

    The partition key of every agents-table row is ``TENANT#<id>``; a record whose
    keys carry no tenant partition is platform-scoped and returns
    :data:`PLATFORM_TENANT`.
    """
    keys = (record.get("dynamodb") or {}).get("Keys") or {}
    partition = keys.get("PK") or {}
    value = partition.get("S", "") if isinstance(partition, dict) else ""
    if value.startswith(_TENANT_PARTITION_PREFIX):
        tenant = value[len(_TENANT_PARTITION_PREFIX) :].split("#", 1)[0]
        if tenant:
            return tenant
    return PLATFORM_TENANT


def message_body(record: dict[str, Any]) -> dict[str, Any]:
    """The queue message body for a record: the record itself, unchanged.

    The dispatcher transforms nothing: each consumer re-reads the raw
    stream record and applies its own filter.
    """
    return record
