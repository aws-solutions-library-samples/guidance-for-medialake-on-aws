"""Agent Fabric — tenant deprovision subscriber, pure decision.

The tenant deletion cascade fans ``TenantDeletionRequested`` to every tenant-scoped
domain. The agents domain erases its tenant data and acks with
``TenantDataErased(domain="agents")``. The subscriber has two
triggers — the ``TenantDeletionRequested`` EventBridge rule and the deprovision
final-pass queue (an ``ERASED#`` marker REMOVE the dispatcher forwards) — and
this decision resolves the tenant id from either.

Erasure order is load-bearing: the ``ERASED#`` marker lands **first** so the run
archiver stops accepting the tenant's runs, then the partition, the run
store prefix, the invocation cold-export rows, the cost cold-tier rows and the AgentCore
Memory events/records for the tenant's actors are deleted. Each step is
idempotent, so a redelivery repeats them harmlessly. The decision then builds the
single ack event.

Pure: the ordered steps are driven through one injected ``eraser`` port; no
boto3, no clock. The handler owns the real adapters and the publish.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

#: The agents event source and the ack detail-type.
EVENT_SOURCE = "media-lake.agents"
ERASED_DETAIL_TYPE = "TenantDataErased"

#: The erasure contract version carried on the ack (mirrors the entities ack).
ERASURE_CONTRACT_VERSION = "1"

#: The tenant key prefix the final-pass marker row carries.
_TENANT_PREFIX = "TENANT#"


class EraserPort(Protocol):
    """The ordered, idempotent erasure steps for one tenant."""

    def put_marker(self, tenant_id: str) -> None: ...
    def delete_partition(self, tenant_id: str) -> int: ...
    def delete_run_store(self, tenant_id: str) -> int: ...
    def delete_invocation_archive(self, tenant_id: str) -> int: ...
    def delete_cost_cold_tier(self, tenant_id: str) -> int: ...
    def delete_memory(self, tenant_id: str) -> int: ...


@dataclass
class ErasureResult:
    """The outcome of erasing one tenant: per-store counts and the ack event."""

    tenant_id: str
    counts: dict[str, int]
    event: dict[str, Any]


def tenant_id_from_trigger(event: dict[str, Any]) -> str:
    """Resolve the tenant id from either trigger.

    - ``TenantDeletionRequested`` (EventBridge): ``detail.tenant_id``.
    - Final-pass queue: an ``ERASED#`` marker REMOVE whose ``PK`` is
      ``TENANT#{tenantId}``, forwarded as the SQS body.
    Raises ``ValueError`` if neither shape carries a tenant id.
    """
    detail = event.get("detail")
    if isinstance(detail, dict) and detail.get("tenant_id"):
        return str(detail["tenant_id"])

    body = event.get("body")
    if body is not None:
        parsed = json.loads(body) if isinstance(body, str) else body
        inner_detail = parsed.get("detail") if isinstance(parsed, dict) else None
        if isinstance(inner_detail, dict) and inner_detail.get("tenant_id"):
            return str(inner_detail["tenant_id"])
        keys = (parsed.get("dynamodb") or {}).get("Keys") or {}
        pk = (keys.get("PK") or {}).get("S", "")
        if pk.startswith(_TENANT_PREFIX):
            # PK is TENANT#{tenantId}[#...]; the id is the first segment.
            return pk[len(_TENANT_PREFIX) :].split("#", 1)[0]
    raise ValueError("deprovision trigger carried no tenant id")


def build_erased_event(tenant_id: str, counts: dict[str, int]) -> dict[str, Any]:
    """Build the single ``TenantDataErased(domain="agents")`` ack.

    Carries the canonical erasure activity (critical, the erased tenant) like every
    other domain's ack, so one tenant deletion lists as one kind of row per domain.
    """
    from shared_utilities.tenant_erasure import erasure_ack_activity

    event = {
        "detail-type": ERASED_DETAIL_TYPE,
        "source": EVENT_SOURCE,
        "detail": {
            "tenant_id": tenant_id,
            "domain": "agents",
            "erasure_contract_version": ERASURE_CONTRACT_VERSION,
            "runs_deleted": counts.get("partition", 0),
            "run_objects_deleted": counts.get("run_store", 0),
            "archive_rows_deleted": counts.get("invocation_archive", 0),
            "cost_rows_deleted": counts.get("cost_cold", 0),
            "memory_records_deleted": counts.get("memory", 0),
        },
    }
    event["detail"]["activity"] = erasure_ack_activity(event["detail"])
    return event


def erase_tenant(tenant_id: str, *, eraser: EraserPort) -> ErasureResult:
    """Erase one tenant's agents data in order, then build the ack.

    The ``ERASED#`` marker is written FIRST so the run archiver stops
    accepting the tenant's runs; the five data stores follow. Every step is
    idempotent, so a redelivered request repeats them harmlessly.
    """
    eraser.put_marker(tenant_id)
    counts = {
        "partition": eraser.delete_partition(tenant_id),
        "run_store": eraser.delete_run_store(tenant_id),
        "invocation_archive": eraser.delete_invocation_archive(tenant_id),
        "cost_cold": eraser.delete_cost_cold_tier(tenant_id),
        "memory": eraser.delete_memory(tenant_id),
    }
    event = build_erased_event(tenant_id, counts)
    return ErasureResult(tenant_id=tenant_id, counts=counts, event=event)
