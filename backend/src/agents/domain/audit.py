"""The audit outbox, event shape, actor separation and ``run_content_read``.

A state change and its audit record are written **together**: the
:class:`AuditWriter` builds an :class:`~domain.models.OutboxRecord` and hands it,
with the caller's state change, to an injected transactional outbox port, which
writes both in one transaction. :func:`relay_outbox` publishes outbox records at
least once and a consumer-side ``seen`` set drops duplicates by ``event_id``.

Every event follows one shape: source ``media-lake.agents``, the
PascalCase past-tense detail-type ``AgentAuditRecorded``, and snake_case detail
fields with ``tenant_id`` (``SYSTEM`` when there is none), ``event_id``,
``correlation_id``, ``performed_by``, ``schema_version`` and ``occurred_at``.
The real actor (``performed_by``) and the acting service (``acting_service``) are
recorded separately, and the writer never overwrites ``performed_by``.
Agent work is audited without sampling, including ``run_content_read``.

An audit record carries ids, codes and references only — never content; large detail goes by ``payload_ref`` (a reference), never inline.

The clock, id minting and the outbox transaction are injected; there is no boto3.
Every emitted event validates against
``contracts/events/agent-audit-recorded.schema.json``.

Pure Python, zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from .models import OutboxRecord

__all__ = [
    "AUDIT_DETAIL_TYPE",
    "EVENT_SOURCE",
    "SCHEMA_VERSION",
    "SYSTEM_TENANT",
    "AuditType",
    "AuditWriter",
    "build_audit_event",
    "build_audit_record",
    "relay_outbox",
]

#: Every agents event is signed media-lake.agents.
EVENT_SOURCE = "media-lake.agents"

#: The one envelope every unsampled audit record uses.
AUDIT_DETAIL_TYPE = "AgentAuditRecorded"

#: The audit envelope's schema version (matches the valid contract fixture).
SCHEMA_VERSION = "2"

#: The tenant placeholder for a platform change with no tenant.
SYSTEM_TENANT = "SYSTEM"


class AuditType(str, Enum):
    """The ``audit_type`` values (including ``run_content_read``).

    Mirrors ``agent-audit-recorded.schema.json#/properties/detail/properties/
    audit_type/enum`` one for one; ``test_audit.py`` checks each value against
    the contract enum.
    """

    RUN_STARTED = "run_started"
    RUN_START_REFUSED = "run_start_refused"
    RUN_ENDED = "run_ended"
    DELEGATION_STARTED = "delegation_started"
    DELEGATION_ENDED = "delegation_ended"
    MODEL_INVOKED = "model_invoked"
    TOOL_DISCOVERED = "tool_discovered"
    TOOL_CALLED = "tool_called"
    SKILL_RESOLVED = "skill_resolved"
    # Amendment 2026-11-10: the model loaded a skill's instructions.
    SKILL_ACTIVATED = "skill_activated"
    POLICY_DECIDED = "policy_decided"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_DECIDED = "approval_decided"
    INTERRUPT_OPENED = "interrupt_opened"
    INTERRUPT_RESOLVED = "interrupt_resolved"
    ACTION_STARTED = "action_started"
    ACTION_ENDED = "action_ended"
    DATA_CHANGED = "data_changed"
    REGISTRY_CHANGED = "registry_changed"
    OAUTH_ATTEMPT_STARTED = "oauth_attempt_started"
    OAUTH_ATTEMPT_COMPLETED = "oauth_attempt_completed"
    OAUTH_CONNECTION_REVOKED = "oauth_connection_revoked"
    # Every read of ANOTHER user's recorded run content.
    RUN_CONTENT_READ = "run_content_read"


#: The optional id/reference fields an audit record may carry. Each is a
#: reference, never content; only the ones the caller supplies appear in the
#: detail, so the envelope stays open-content and minimal.
_OPTIONAL_DETAIL_FIELDS = (
    "causation_id",
    "acting_service",
    "trace_id",
    "session_id",
    "run_id",
    "parent_run_id",
    "invocation_id",
    "action_id",
    "idempotency_key",
    "actor_id",
    "subject_id",
    "policy_decision_id",
    "registry_snapshot_id",
    "agent_version",
    "skill_versions",
    "deployment_id",
    "resource",
    "payload_ref",
    # The MCP server a tool call or registry change is about,
    # so the server's activity can be projected from these records.
    "server_id",
)


class OutboxPort(Protocol):
    """Writes a state change and its outbox record in one transaction."""

    def write_in_transaction(self, *, state_change: Any, outbox_record: OutboxRecord) -> None: ...


class Clock(Protocol):
    def now_iso(self) -> str: ...


class Ids(Protocol):
    def new_id(self, prefix: str = ...) -> str: ...


@dataclass
class AuditWriter:
    """Writes an audit record and its state change together."""

    clock: Clock
    ids: Ids
    outbox: OutboxPort

    def record(
        self,
        *,
        audit_type: AuditType,
        outcome: str,
        tenant_id: str | None,
        performed_by: str,
        correlation_id: str,
        state_change: Any,
        acting_service: str | None = None,
        causation_id: str | None = None,
        **ids_and_refs: Any,
    ) -> OutboxRecord:
        """Build the outbox record and write it with ``state_change`` in one txn.

        ``ids_and_refs`` are the optional id/reference fields in
        ``_OPTIONAL_DETAIL_FIELDS`` (run_id, action_id, actor_id, resource,
        payload_ref, ...). Unknown keys are ignored so a caller cannot smuggle
        content into the detail.
        """
        record = build_audit_record(
            audit_type=audit_type,
            outcome=outcome,
            tenant_id=tenant_id,
            performed_by=performed_by,
            correlation_id=correlation_id,
            event_id=self.ids.new_id("evt"),
            occurred_at=self.clock.now_iso(),
            acting_service=acting_service,
            causation_id=causation_id,
            **ids_and_refs,
        )
        self.outbox.write_in_transaction(state_change=state_change, outbox_record=record)
        return record


def build_audit_record(
    *,
    audit_type: AuditType,
    outcome: str,
    tenant_id: str | None,
    performed_by: str,
    correlation_id: str,
    event_id: str,
    occurred_at: str,
    acting_service: str | None = None,
    causation_id: str | None = None,
    **ids_and_refs: Any,
) -> OutboxRecord:
    """The ``AgentAuditRecorded`` outbox record, written by no one.

    ``ids_and_refs`` are the optional id/reference fields in
    ``_OPTIONAL_DETAIL_FIELDS``. Unknown keys are ignored so a caller cannot
    smuggle content into the detail.
    """
    resolved_tenant = tenant_id or SYSTEM_TENANT
    detail: dict[str, Any] = {
        "tenant_id": resolved_tenant,
        "event_id": event_id,
        "correlation_id": correlation_id,
        "performed_by": performed_by,  # Never overwritten.
        "schema_version": SCHEMA_VERSION,
        "occurred_at": occurred_at,
        "audit_type": audit_type.value,
        "outcome": outcome,
    }
    if acting_service is not None:
        detail["acting_service"] = acting_service
    if causation_id is not None:
        detail["causation_id"] = causation_id
    for key in _OPTIONAL_DETAIL_FIELDS:
        if key in ids_and_refs and ids_and_refs[key] is not None:
            detail[key] = ids_and_refs[key]
    return OutboxRecord(
        event_id=event_id,
        tenant_id=resolved_tenant,
        detail_type=AUDIT_DETAIL_TYPE,
        detail=detail,
        correlation_ids={"correlation_id": correlation_id}
        | ({"causation_id": causation_id} if causation_id is not None else {}),
        performed_by=performed_by,
        acting_service=acting_service,
        created_at=occurred_at,
    )


def build_audit_event(record: OutboxRecord) -> dict[str, Any]:
    """The EventBridge-shaped event for an ``AgentAuditRecorded`` outbox record.

    Validates against ``contracts/events/agent-audit-recorded.schema.json``.
    """
    return {
        "detail-type": record.detail_type,
        "source": EVENT_SOURCE,
        "detail": dict(record.detail),
    }


def relay_outbox(
    records: list[OutboxRecord],
    *,
    publish: Callable[[dict[str, Any]], None],
    seen: set[str],
) -> None:
    """Publish each record at least once, dropping duplicates by ``event_id``.

    The relay delivers at least once; ``seen`` is the consumer-side dedup set, so
    a redelivered record is published once per distinct ``event_id``.
    """
    for record in records:
        if record.event_id in seen:
            continue
        seen.add(record.event_id)
        publish(build_audit_event(record))
